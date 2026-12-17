"""Reading the Kaya app's records (docs/10-kaya-import.md).

Kaya keeps its data in a Django/PostgreSQL database (tables "kayaApp_*") and its pictures in an S3 bucket under keys
such as kayaApp/diagnose_image/images/<name>.jpg. This module only reads: the database connection is opened read-only
and nothing is ever written back. The mapping onto this app's records is in app/services/kaya_import.py.

Rows come back as plain dicts with every column the table has (SELECT *), so a Kaya database whose schema is a little
older or newer than the code (its migrations were not all kept in its repository) still reads; a missing table reads
as empty and is reported.
"""
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings

log = logging.getLogger(__name__)

# Our name -> Kaya's table.
TABLES = {
    "doctors": "kayaApp_userregister",
    "patients": "kayaApp_patientdetails",
    "sessions": "kayaApp_sessionservice",
    "form1": "kayaApp_patientform1",
    "form2": "kayaApp_patientform2",
    "patient_images": "kayaApp_patientimage",
    "diagnoses": "kayaApp_diagnoseimage",
    "before_after": "kayaApp_patientbeforeafter",
    "improvements": "kayaApp_patientmeasureimprovement",
    "service_products": "kayaApp_patientserviceproduct",
    "notes": "kayaApp_doctornotes",
}
# Columns we never read: passwords and the like stay in Kaya.
NEVER_READ = {"password", "last_login", "is_superuser"}


@dataclass
class KayaSnapshot:
    """Everything the import needs, read in one go. Per-patient tables are lists of row dicts with a patient_id."""
    doctors: list[dict] = field(default_factory=list)
    patients: list[dict] = field(default_factory=list)
    sessions: list[dict] = field(default_factory=list)
    form1: list[dict] = field(default_factory=list)
    form2: list[dict] = field(default_factory=list)
    patient_images: list[dict] = field(default_factory=list)
    diagnoses: list[dict] = field(default_factory=list)
    before_after: list[dict] = field(default_factory=list)
    improvements: list[dict] = field(default_factory=list)
    service_products: list[dict] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    missing_tables: list[str] = field(default_factory=list)


class KayaSource(Protocol):
    async def snapshot(self) -> KayaSnapshot: ...

    async def media(self, key: str) -> bytes | None: ...

    async def close(self) -> None: ...


def _async_url(url: str) -> str:
    for plain in ("postgresql://", "postgres://"):
        if url.startswith(plain):
            return "postgresql+asyncpg://" + url[len(plain):]
    return url


class KayaMedia:
    """Kaya's pictures from a folder (a copy of the bucket) or over HTTP(S) from the bucket's base URL."""

    def __init__(self, base: str | None, timeout_s: float):
        self.base = (base or "").strip()
        self.timeout_s = timeout_s
        self._http: httpx.AsyncClient | None = None

    @property
    def configured(self) -> bool:
        return bool(self.base)

    @staticmethod
    def _clean_key(key: str) -> str | None:
        key = (key or "").strip().lstrip("/")
        if not key or ".." in key.split("/") or "://" in key or "\\" in key:
            return None  # only plain relative keys; never a URL or path from the data itself
        return key

    async def get(self, key: str) -> bytes | None:
        clean = self._clean_key(key)
        if not clean or not self.base:
            return None
        if self.base.startswith(("http://", "https://")):
            if self._http is None:
                self._http = httpx.AsyncClient(timeout=self.timeout_s, follow_redirects=False)
            try:
                r = await self._http.get(f"{self.base.rstrip('/')}/{quote(clean)}")
            except httpx.HTTPError as e:
                log.warning("[kaya] picture %s not fetched: %s", clean, type(e).__name__)
                return None
            return r.content if r.status_code == 200 and r.content else None
        root = Path(self.base).resolve()
        path = (root / clean).resolve()
        if root not in path.parents or not path.is_file():
            return None
        return path.read_bytes()

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None


class KayaDatabase:
    """The live Kaya database (read-only) plus its pictures."""

    def __init__(self, url: str, media_base: str | None, media_timeout_s: float = 20.0):
        self.engine = create_async_engine(
            _async_url(url), pool_pre_ping=True, hide_parameters=True,
            connect_args={"server_settings": {"default_transaction_read_only": "on",
                                              "application_name": "skincare-kaya-import"}})
        self._media = KayaMedia(media_base, media_timeout_s)

    @property
    def media_configured(self) -> bool:
        return self._media.configured

    async def snapshot(self) -> KayaSnapshot:
        snap = KayaSnapshot()
        async with self.engine.connect() as conn:
            existing = set((await conn.execute(text(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()"))).scalars())
            for name, table in TABLES.items():
                if table not in existing:
                    snap.missing_tables.append(table)
                    continue
                rows = (await conn.execute(text(f'SELECT * FROM "{table}" ORDER BY id'))).mappings().all()
                setattr(snap, name, [{k: v for k, v in r.items() if k not in NEVER_READ} for r in rows])
        return snap

    async def media(self, key: str) -> bytes | None:
        return await self._media.get(key)

    async def close(self) -> None:
        await self._media.close()
        await self.engine.dispose()


def get_kaya_source() -> KayaDatabase:
    s = get_settings()
    if not s.kaya_database_url:
        raise RuntimeError("KAYA_DATABASE_URL is not set")
    return KayaDatabase(s.kaya_database_url, s.kaya_media_url, s.kaya_media_timeout_s)
