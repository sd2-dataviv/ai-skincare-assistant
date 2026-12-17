"""Admin: the optional import of past records from the Kaya app (docs/10-kaya-import.md)."""
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import get_db
from app.integrations.kaya import get_kaya_source
from app.models import User
from app.security import admin_only
from app.services import DomainError
from app.services.kaya_import import recent_runs, run_import

router = APIRouter(prefix="/admin/kaya-import", tags=["kaya"])


class KayaImportIn(BaseModel):
    dry_run: bool = True  # look first: a dry run reports what would happen and keeps nothing


def _require_on() -> None:
    s = get_settings()
    if not s.kaya_import_enabled:
        raise DomainError("kaya_import_off", "The Kaya import is switched off (KAYA_IMPORT_ENABLED).", 404)
    if not s.kaya_database_url:
        raise DomainError("kaya_not_configured", "KAYA_DATABASE_URL is not set.", 409)


@router.get("")
async def status(_: User = Depends(admin_only), db: AsyncSession = Depends(get_db)):
    s = get_settings()
    return {"enabled": s.kaya_import_enabled, "database_configured": bool(s.kaya_database_url),
            "media_configured": bool(s.kaya_media_url),
            "runs": await recent_runs(db) if s.kaya_import_enabled else []}


@router.post("")
async def start(body: KayaImportIn, user: User = Depends(admin_only)):
    _require_on()
    source = get_kaya_source()
    try:
        return await run_import(source, dry_run=body.dry_run, started_by=user.id,
                                copy_media=source.media_configured)
    finally:
        await source.close()
