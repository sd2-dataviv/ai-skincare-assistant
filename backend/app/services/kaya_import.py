"""Import past records from the Kaya app into this app (docs/10-kaya-import.md).

Optional and off by default (KAYA_IMPORT_ENABLED). Kaya is only read (app/integrations/kaya.py); running the import
again brings in what is new or changed and never duplicates anything (kaya_links).

How Kaya's records land here:
- Patient -> Client, matched by mobile (so a client the clinic already has, or one Kaya registered twice under two
  doctors, becomes one client). New clients get source "kaya". A patient without a valid mobile is skipped.
- Kaya has no visit record, so each day with something recorded for a patient (session service, questionnaires,
  pictures, notes) becomes one Visit with source "kaya", status completed, filed under a service from its concerns.
- Questionnaires -> the visit's Assessment (skin type, safety flags; completed=False, so the app never reuses Kaya
  answers as its own questionnaire) and, as asked, in visit.source_info.
- The doctor's recommendations (PatientServiceProduct) -> an approved Prescription with an Approval in the Kaya
  doctor's name. Kaya does not date them; they are paired with the visits that have a questionnaire, in order.
- Doctor notes -> Notes tagged kaya_app. Pictures -> copied into this app's storage as a Photo and model pictures that
  doctors see; clients never see Kaya pictures (Kaya did not record what its models found).
- Kaya doctors are matched to doctor accounts here by email. No account is ever created by the import.

Kaya's numbers are not this app's 0-100 scores, so nothing imported is used for this app's skin comparisons.
"""
import ast
import hashlib
import io
import json
import logging
import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from PIL import Image, UnidentifiedImageError
from sqlalchemy import any_, delete, func, literal, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import sessionmaker
from app.integrations.kaya import KayaSnapshot, KayaSource
from app.integrations.storage import get_storage
from app.knowledge import rules
from app.models import (Analysis, Approval, Assessment, Client, KayaImportRun, KayaLink, ModelImage, Note, Photo,
                        Prescription, User, Visit)
from app.services import DomainError
from app.services.clients import normalise_mobile
from app.services.model_images import OVERLAY, PREVIEW
from app.services.visits import canonical, detect_concerns, programme_for

log = logging.getLogger(__name__)

SOURCE = "kaya"
MODEL = "kaya-app"
# Part of every visit's change digest: raise it when the importer maps Kaya differently, so the next run rebuilds
# visits imported by an older version.
IMPORT_VERSION = 2
NOTE_TAG = "kaya_app"
CHART = "kaya_chart"
IMPROVEMENT = "kaya_improvement"
MAX_PROBLEMS = 500

# Kaya's concern answer types -> this app's concerns.
KAYA_CONCERNS = {
    "acne": "acne", "pimples": "acne", "breakouts": "acne", "open_pores": "pores", "pores": "pores",
    "pigmentation": "pigmentation", "tanning": "pigmentation", "tan": "pigmentation", "melasma": "pigmentation",
    "dullness": "dullness", "fine_lines": "wrinkles", "wrinkles": "wrinkles", "ageing": "wrinkles",
    "dark_circles": "dark_circles", "redness": "redness", "sensitivity": "redness", "dryness": "dryness",
    "acne_scars": "acne_scars", "scars": "acne_scars",
}
SKIN_TYPES = {"oily", "dry", "combination", "normal"}
NO_WORDS = {"", "no", "none", "nil", "na", "n/a", "-", "nothing", "not applicable"}
DATE_FORMATS = ("%d-%m-%Y %H:%M", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%d", "%d/%m/%Y %H:%M", "%d/%m/%Y")


# ── Parsing Kaya's storage formats ───────────────────────────────────────────
def parse_list(value) -> list:
    """Kaya keeps lists as Python literals in text columns ("['Yes', 'No']", "[(1, 'None')]")."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    s = str(value).strip()
    if not s:
        return []
    if len(s) > 20000:
        return [s[:2000]]
    try:
        v = ast.literal_eval(s)  # literals only: never runs code
    except (ValueError, SyntaxError, MemoryError, RecursionError, TypeError):
        return [s]
    return list(v) if isinstance(v, (list, tuple, set)) else [v]


def parse_when(value) -> tuple[datetime | None, bool]:
    """(naive clinic-local datetime, whether it carried a time). Kaya mixes date columns and "dd-mm-YYYY HH:MM" text."""
    if value is None:
        return None, False
    if isinstance(value, datetime):
        return value.replace(tzinfo=None), True
    if isinstance(value, date):
        return datetime.combine(value, time(12, 0)), False
    s = str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return dt, ("%H" in fmt)
    try:
        dt = datetime.fromisoformat(s)
        return dt.replace(tzinfo=None), True
    except ValueError:
        return None, False


def clean_text(value, limit: int = 500) -> str:
    return " ".join(str(value or "").split())[:limit]


def strip_quotes(v) -> str:
    return clean_text(v).strip("'\"").strip()


def is_no(value) -> bool:
    return clean_text(value).lower() in NO_WORDS


def gender_of(value) -> str | None:
    g = clean_text(value).lower()
    if g in ("f", "female", "woman"):
        return "female"
    if g in ("m", "male", "man"):
        return "male"
    return "other" if g else None


def doctor_name(d: dict | None) -> str:
    if not d:
        return "a Kaya doctor"
    name = clean_text(f"{d.get('fname') or ''} {d.get('lname') or ''}", 200)
    if not name:
        return clean_text(d.get("email"), 200) or "a Kaya doctor"
    return name if name.lower().startswith("dr") else f"Dr {name}"


def remark_text(value) -> str | None:
    """Kaya's improvement `remark` is a bare yes/no flag its own app never shows; keep it only if it is real text."""
    if value is None or isinstance(value, bool):
        return None
    text_ = clean_text(value, 300)
    return None if text_.lower() in ("", "true", "false", "1", "0", "none", "null") else text_


def digest(payload) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


# ── Report ───────────────────────────────────────────────────────────────────
@dataclass
class Report:
    counts: dict = field(default_factory=lambda: defaultdict(int))
    problems: list = field(default_factory=list)

    def add(self, key: str, n: int = 1) -> None:
        self.counts[key] += n

    def problem(self, level: str, patient: str | None, message: str) -> None:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append({"level": level, "patient": patient, "message": message[:500]})
        else:
            self.counts["problems_not_listed"] += 1


@dataclass
class Day:
    """Everything Kaya recorded for one patient on one day: it becomes one visit."""
    day: date
    times: list = field(default_factory=list)
    sessions: list = field(default_factory=list)
    form1: list = field(default_factory=list)
    form2: list = field(default_factory=list)
    images: list = field(default_factory=list)
    diagnoses: list = field(default_factory=list)
    before_after: list = field(default_factory=list)
    improvements: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    plans: list = field(default_factory=list)

    def when(self) -> datetime:
        timed = sorted(self.times)
        return timed[0] if timed else datetime.combine(self.day, time(12, 0))


# ── The importer ─────────────────────────────────────────────────────────────
class Importer:
    def __init__(self, db: AsyncSession, source: KayaSource, report: Report, *, dry_run: bool, copy_media: bool):
        self.db = db
        self.source = source
        self.report = report
        self.dry_run = dry_run
        self.copy_media = copy_media and not dry_run
        self.tz = ZoneInfo(get_settings().clinic_timezone)
        self.doctors: dict[int, dict] = {}
        self.media_keys: dict[str, tuple[str, str, int, int] | None] = {}  # Kaya key -> stored (key, type, w, h)
        self.touched_clients: set[uuid.UUID] = set()

    def utc(self, local: datetime) -> datetime:
        return local.replace(tzinfo=self.tz).astimezone(timezone.utc)

    async def run(self, snap: KayaSnapshot) -> None:
        for t in snap.missing_tables:
            self.report.problem("warning", None, f"Kaya table {t} was not found; nothing was read from it.")
        if not self.dry_run and not self.copy_media:
            self.report.problem("warning", None, "KAYA_MEDIA_URL is not set, so no pictures were copied. Set it and "
                                                 "run the import again to add them.")
        await self._load_doctors(snap.doctors)
        by_patient = self._index(snap)
        for p in snap.patients:
            label = f"Kaya patient #{p.get('id')}"
            self.report.add("patients_read")
            try:
                async with self.db.begin_nested():
                    await self._patient(p, by_patient, label)
            except Exception as e:  # one bad record must not stop the rest
                log.exception("[kaya] patient %s failed", p.get("id"))
                self.report.add("patients_failed")
                self.report.problem("error", label, f"Not imported: {type(e).__name__}: {str(e)[:200]}")
        for client_id in self.touched_clients:
            await self._renumber(client_id)
        await self.db.flush()

    # Doctors: matched to doctor accounts here by email; never created.
    async def _load_doctors(self, rows: list[dict]) -> None:
        for d in rows:
            email = clean_text(d.get("email"), 255).lower()
            user = None
            if email:
                user = (await self.db.execute(select(User).where(func.lower(User.email) == email, User.role == "doctor"))
                        ).scalar_one_or_none()
            self.doctors[d["id"]] = {"name": doctor_name(d), "email": email or None,
                                     "clinic": clean_text(d.get("clinic_name"), 200) or None,
                                     "location": clean_text(d.get("clinic_location"), 200) or None,
                                     "user_id": user.id if user else None}
            self.report.add("doctors_matched" if user else "doctors_not_matched")
            if not user:
                self.report.problem("info", None, f"{doctor_name(d)} ({email or 'no email'}) has no doctor account "
                                                  "here; their name is kept on the imported records.")

    @staticmethod
    def _index(snap: KayaSnapshot) -> dict[str, dict[int, list[dict]]]:
        out: dict[str, dict[int, list[dict]]] = {}
        for name in ("sessions", "form1", "form2", "patient_images", "diagnoses", "before_after", "improvements",
                     "service_products", "notes"):
            idx: dict[int, list[dict]] = defaultdict(list)
            for row in getattr(snap, name):
                idx[row.get("patient_id")].append(row)
            out[name] = idx
        return out

    def _days(self, pid: int, idx: dict, label: str) -> tuple[dict[date, Day], list[dict]]:
        days: dict[date, Day] = {}
        undated_notes: list[dict] = []

        def put(attr: str, row: dict, when_value) -> bool:
            when, timed = parse_when(when_value)
            if when is None:
                return False
            d = days.setdefault(when.date(), Day(when.date()))
            getattr(d, attr).append(row)
            if timed:
                d.times.append(when)
            return True

        for attr, table in (("sessions", "sessions"), ("form1", "form1"), ("form2", "form2"),
                            ("images", "patient_images"), ("diagnoses", "diagnoses"),
                            ("before_after", "before_after"), ("improvements", "improvements")):
            for row in idx[table].get(pid, []):
                if not put(attr, row, row.get("created_date")):
                    self.report.problem("warning", label, f"A {table.replace('_', ' ')} record (#{row.get('id')}) "
                                                          "has no readable date and was left out.")
        for row in idx["notes"].get(pid, []):
            if not put("notes", row, row.get("created_date")):
                undated_notes.append(row)

        # Recommendations carry no date: pair them, in order, with the days that have a questionnaire.
        plans = sorted(idx["service_products"].get(pid, []), key=lambda r: r.get("id") or 0)
        if plans:
            targets = [d for d in sorted(days) if days[d].form2] or sorted(days)
            if not targets:
                self.report.problem("warning", label, f"{len(plans)} recommendation(s) with no visit to attach to "
                                                      "were left out.")
            elif len(plans) == len(targets):
                for d, row in zip(targets, plans):
                    days[d].plans.append(row)
            else:
                days[targets[-1]].plans.append(plans[-1])
                if len(plans) > 1:
                    self.report.problem("warning", label, f"Kaya doesn't date recommendations and {len(plans)} don't "
                                                          f"pair with {len(targets)} visits; only the latest was "
                                                          "imported, on the last visit.")
        return days, undated_notes

    async def _patient(self, p: dict, idx: dict, label: str) -> None:
        pid = p["id"]
        try:
            mobile = normalise_mobile(str(p.get("phone") or ""))
        except DomainError:
            self.report.add("patients_skipped")
            self.report.problem("warning", label, f"Skipped: '{clean_text(p.get('phone'), 30)}' is not a valid "
                                                  "mobile number, so the patient can't be matched or verified by OTP.")
            return
        client = await self._client(p, mobile, label)
        self.touched_clients.add(client.id)
        days, undated_notes = self._days(pid, idx, label)
        doctor = self.doctors.get(p.get("doctor_id"))
        for day in sorted(days):
            await self._visit(p, client, days[day], doctor, label)
        await self._client_notes(client, pid, undated_notes, doctor)

    async def _client(self, p: dict, mobile: str, label: str) -> Client:
        key = str(p["id"])
        link = await self.db.get(KayaLink, ("patient", key))
        client = await self.db.get(Client, link.target_id) if link else None
        name = clean_text(p.get("patient_name"), 200) or "Kaya client"
        dob = p.get("dob") if isinstance(p.get("dob"), date) else None
        gender = gender_of(p.get("gender"))
        email = clean_text(p.get("patient_email"), 255) or None
        guest = clean_text(p.get("guest_code"), 64) or None
        how = "linked"
        if client is None:
            client = (await self.db.execute(select(Client).where(Client.mobile == mobile))).scalar_one_or_none()
            how = "matched"
        if client is None:
            client = Client(mobile=mobile, full_name=name, dob=dob, gender=gender, email=email, external_ref=guest,
                            source=SOURCE)
            self.db.add(client)
            await self.db.flush()
            self.report.add("clients_created")
        else:
            if how == "matched":
                self.report.add("clients_matched")
                if client.source == SOURCE:
                    self.report.problem("info", label, "Same mobile as another Kaya patient: merged into one client.")
                elif name.casefold() != clean_text(client.full_name).casefold():
                    self.report.problem("info", label, "Matched by mobile to an existing client whose name is "
                                                       "written differently; the existing name was kept.")
            else:
                self.report.add("clients_already_linked")
            if client.mobile != mobile:
                self.report.problem("warning", label, "Kaya now has a different mobile for this patient; the "
                                                      "client keeps the mobile they were imported with.")
            if dob and client.dob and client.dob != dob:
                self.report.problem("warning", label, "Kaya has a different date of birth; the existing one was kept.")
            client.dob = client.dob or dob
            client.gender = client.gender or gender
            client.email = client.email or email
            client.external_ref = client.external_ref or guest
        if not dob and not client.dob:
            self.report.problem("info", label, f"No date of birth in Kaya (age {p.get('age')} when registered); "
                                               "the assistant will ask for it at the next visit.")
        if link is None:
            self.db.add(KayaLink(kind="patient", key=key, target_id=client.id, digest=""))
        elif link.target_id != client.id:
            link.target_id = client.id
        await self.db.flush()
        return client

    # ── One visit ────────────────────────────────────────────────────────────
    async def _visit(self, p: dict, client: Client, day: Day, doctor: dict | None, label: str) -> None:
        key = f"{p['id']}:{day.day.isoformat()}"
        payload = {"patient": {k: p.get(k) for k in ("patient_name", "phone", "dob", "gender", "medication",
                                                     "dust_allergy", "bp", "heartbeat", "guest_code", "doctor_id")},
                   "doctor": doctor and {k: doctor[k] for k in ("name", "email", "clinic")},
                   "day": {k: v for k, v in day.__dict__.items() if k != "times"}, "importer": IMPORT_VERSION}
        dg = digest(payload)
        link = await self.db.get(KayaLink, ("visit", key))
        visit = await self.db.get(Visit, link.target_id) if link else None
        if visit is not None and link.digest == dg and visit.client_id == client.id:
            self.report.add("visits_unchanged")
            return
        when_local = day.when()
        when = self.utc(when_local)
        info = self._source_info(p, day, doctor, key)
        concerns = info["concerns"]
        text_for_service = " ".join([info["concern_text"]] + info["services"])
        programme = programme_for(concerns, text_for_service) or rules()["default_programme"]

        if visit is None:
            visit = Visit(client_id=client.id, programme=programme, session_number=1, status="completed",
                          source=SOURCE, created_at=when)
            self.db.add(visit)
            self.report.add("visits_created")
        else:
            await self._clear(visit)
            self.report.add("visits_updated")
        visit.client_id = client.id
        visit.programme = programme
        visit.status = "completed"
        visit.concern_text = info["concern_text"][:2000]
        visit.concerns = [c[:40] for c in concerns]
        visit.created_at = when
        visit.completed_at = when
        visit.source = SOURCE
        visit.source_info = info
        await self.db.flush()

        self._assessment(visit, info, when)
        await self._plan(visit, info, doctor, when, label)
        for n in day.notes:
            self._note(client, visit, n, doctor)
        await self._pictures(visit, day, info, when, label)

        if link is None:
            self.db.add(KayaLink(kind="visit", key=key, target_id=visit.id, digest=dg))
        else:
            link.target_id, link.digest = visit.id, dg
        await self.db.flush()

    async def _clear(self, visit: Visit) -> None:
        """An imported visit is rebuilt from Kaya when Kaya's record changes (imported visits are read-only here)."""
        for model in (Note, ModelImage, Analysis, Approval, Prescription, Assessment):
            await self.db.execute(delete(model).where(model.visit_id == visit.id))
        await self.db.execute(delete(Photo).where(Photo.visit_id == visit.id))

    def _source_info(self, p: dict, day: Day, doctor: dict | None, key: str) -> dict:
        form1 = self._qa(day.form1[-1]) if day.form1 else []
        form2 = self._qa(day.form2[-1]) if day.form2 else []
        skin_types: list[str] = []
        kaya_types: list[str] = []
        for row in day.form2[-1:]:
            skin_types += [strip_quotes(s).lower() for s in parse_list(row.get("skin_type")) if strip_quotes(s)]
            kaya_types += [strip_quotes(s).lower() for s in parse_list(row.get("answer_type")) if strip_quotes(s)]
        for row in day.before_after:
            if row.get("concern_type"):
                kaya_types.append(clean_text(row["concern_type"]).lower())
        services = [clean_text(s.get("service_name"), 200) for s in day.sessions if clean_text(s.get("service_name"))]
        concerns = []
        for t in kaya_types:
            c = KAYA_CONCERNS.get(t.replace(" ", "_"))
            if c and c not in concerns:
                concerns.append(c)
        answers = [qa["answer"] for qa in form2]
        concern_text = ("Kaya app: " + "; ".join(answers)) if answers else (
            "Kaya app: " + "; ".join(services) if services else "Kaya app visit")
        if not concerns:
            concerns = detect_concerns(" ".join(answers + services))
        rec = {"concerns": [], "services": [], "products": []}
        for row in day.plans:
            rec["concerns"] += [clean_text(x, 200) for x in parse_list(row.get("service")) if clean_text(x)]
            rec["services"] += [clean_text(x, 200) for x in parse_list(row.get("doctor_service")) if clean_text(x)]
            rec["products"] += [clean_text(x, 200) for x in parse_list(row.get("product")) if clean_text(x)]
        improvements = []
        for row in day.improvements:
            when, _ = parse_when(row.get("created_date"))
            improvements.append({"at": when.isoformat() if when else None, "skin_score": row.get("skin_score"),
                                 "remark": remark_text(row.get("remark"))})
        return {
            "source": SOURCE, "kaya_key": key, "kaya_patient_id": p["id"],
            "guest_code": clean_text(p.get("guest_code"), 64) or None,
            "doctor": doctor and {k: doctor[k] for k in ("name", "email", "clinic", "location")},
            "vitals": {"bp": clean_text(p.get("bp"), 20) or None, "heartbeat": p.get("heartbeat")},
            "medication": clean_text(p.get("medication"), 300) or None,
            "allergy": None if is_no(p.get("dust_allergy")) else clean_text(p.get("dust_allergy"), 300),
            "age_at_registration": p.get("age"),
            "form1": form1, "form2": form2, "skin_types": skin_types, "concern_types": kaya_types,
            "concerns": concerns, "concern_text": concern_text, "services": services,
            "recommended": rec, "improvement": improvements,
            "imported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }

    @staticmethod
    def _qa(row: dict) -> list[dict]:
        qs = [clean_text(q, 300) for q in parse_list(row.get("question"))]
        ans = [clean_text(a, 300) for a in parse_list(row.get("answer"))]
        out = [{"question": q, "answer": a} for q, a in zip(qs, ans)]
        out += [{"question": "Other answer", "answer": a} for a in ans[len(qs):]]
        return out

    def _flags(self, info: dict) -> dict:
        r = rules()
        flags: dict = {"source": SOURCE}
        for qa in info["form1"]:
            q, a = qa["question"].lower(), qa["answer"].lower()
            if "pregnan" in q and a.startswith("yes"):
                flags["pregnancy"] = True
            if re.search(r"breast[\s-]?feed", q) and a.startswith("yes"):
                flags["breastfeeding"] = True
            if "medical condition" in q and not is_no(qa["answer"]):
                flags.setdefault("medical_conditions", []).append(qa["answer"])
        meds = (info["medication"] or "").lower()
        tags = [t for t, words in r["medication_conflicts"].items() if any(w in meds for w in words)]
        if tags:
            flags["medication_tags"] = tags
        allergy = (info["allergy"] or "").lower()
        if allergy:
            flags["allergy_text"] = allergy
            atags = [t for t, words in r["allergy_tags"].items() if any(w in allergy for w in words)]
            if atags:
                flags["allergy_tags"] = atags
        return flags

    def _assessment(self, visit: Visit, info: dict, when: datetime) -> None:
        types = info["skin_types"]
        skin = next((t for t in types if t in SKIN_TYPES), None)
        # completed=False: the app never reuses Kaya's answers as its own questionnaire's.
        self.db.add(Assessment(visit_id=visit.id, answers={}, skipped={}, skin_type=skin, sensitive="sensitive" in types,
                               flags=self._flags(info), completed=False, updated_at=when))

    async def _plan(self, visit: Visit, info: dict, doctor: dict | None, when: datetime, label: str) -> None:
        rec = info["recommended"]
        items = []
        for name in dict.fromkeys(rec["services"] or info["services"]):
            items.append({"catalogue_id": None, "kind": "service", "name": name, "sessions": None, "instructions": None,
                          "reason": "Chosen by the doctor in the Kaya app." if rec["services"]
                          else "Session service recorded in the Kaya app.", "price_inr": None, "source": SOURCE})
        for name in dict.fromkeys(rec["products"]):
            items.append({"catalogue_id": None, "kind": "product", "name": name, "sessions": None, "instructions": None,
                          "reason": "Home care recommended in the Kaya app.", "price_inr": None, "source": SOURCE})
        if not items:
            return
        warnings = []
        flags = self._flags(info)
        services = [i for i in items if i["kind"] == "service"]
        if services and flags.get("medication_tags"):
            warnings.append(f"Kaya's profile records {info['medication']} "
                            f"({', '.join(t.replace('_', ' ') for t in flags['medication_tags'])}); check these "
                            "treatments against it.")
        if services and (flags.get("pregnancy") or flags.get("breastfeeding")):
            warnings.append("Pregnancy or breast-feeding was recorded at this visit; check these treatments.")
        if services and flags.get("allergy_tags"):
            warnings.append(f"Allergy recorded in Kaya: {info['allergy']}.")
        for w in warnings:
            self.report.problem("info", label, f"{visit.created_at.date().isoformat()}: {w}")
        rationale = ("Kaya app recommendation: " + "; ".join(dict.fromkeys(rec["concerns"]))) if rec["concerns"] else \
            "Imported from the Kaya app."
        self.db.add(Prescription(visit_id=visit.id, status="approved", items=items, rationale=rationale[:2000],
                                 safety={"warnings": warnings, "excluded": []}, version=1, updated_at=when))
        by = doctor_name(None) if doctor is None else doctor["name"]
        where = f" ({doctor['clinic']})" if doctor and doctor.get("clinic") else ""
        self.db.add(Approval(visit_id=visit.id, prescription_version=1, status="approved", decided_at=when,
                             created_at=when, doctor_id=doctor["user_id"] if doctor else None,
                             notes=f"Recommended by {by} in the Kaya app{where}; imported from Kaya."))
        self.report.add("plans")

    def _note(self, client: Client, visit: Visit | None, row: dict, doctor: dict | None) -> None:
        body = clean_text(row.get("notes"), 3500)
        title = clean_text(row.get("title"), 64)
        if not body and not title:
            return
        when, _ = parse_when(row.get("created_date"))
        tags = [NOTE_TAG] + [clean_text(t, 40).lower().replace(" ", "_") for t in parse_list(row.get("tags"))
                             if clean_text(t)]
        by = doctor["name"] if doctor else "Kaya doctor"
        self.db.add(Note(client_id=client.id, visit_id=visit.id if visit else None, author_type="staff",
                         author_user_id=doctor["user_id"] if doctor else None,
                         text=f"{by} (Kaya app){' - ' + title if title else ''}: {body}"[:4000],
                         tags=sorted(set(tags))[:12], created_at=self.utc(when) if when else visit.created_at
                         if visit else datetime.now(timezone.utc)))
        self.report.add("notes")

    async def _client_notes(self, client: Client, pid: int, rows: list[dict], doctor: dict | None) -> None:
        """Notes Kaya didn't date: kept on the client, not on a visit (replaced on every run)."""
        if not rows:
            return
        await self.db.execute(delete(Note).where(Note.client_id == client.id, Note.visit_id.is_(None),
                                                 literal(NOTE_TAG) == any_(Note.tags), Note.text.like(f"%[kaya #{pid}]%")))
        for row in rows:
            row = dict(row, notes=f"{clean_text(row.get('notes'), 3400)} [kaya #{pid}]")
            self._note(client, None, row, doctor)

    # ── Pictures ─────────────────────────────────────────────────────────────
    async def _store(self, key: str | None, label: str) -> tuple[str, str, int, int] | None:
        """Copy one Kaya picture into this app's storage (once per run per key)."""
        key = (key or "").strip()
        if not key:
            return None
        if not self.copy_media:
            self.report.add("pictures_to_copy" if self.dry_run else "pictures_not_copied")
            return None
        if key in self.media_keys:
            return self.media_keys[key]
        data = await self.source.media(key)
        stored = None
        if data is None:
            self.report.add("pictures_missing")
            self.report.problem("warning", label, f"Picture not found: {key[:200]}")
        else:
            try:
                with Image.open(io.BytesIO(data)) as im:
                    fmt, (w, h) = (im.format or "").upper(), im.size
            except (UnidentifiedImageError, OSError):
                fmt, w, h = "", 0, 0
            if fmt not in ("JPEG", "PNG"):
                self.report.add("pictures_missing")
                self.report.problem("warning", label, f"Not a JPEG or PNG picture: {key[:200]}")
            else:
                ctype, suffix = ("image/png", ".png") if fmt == "PNG" else ("image/jpeg", ".jpg")
                stored = (await get_storage().put(data, suffix), ctype, w, h)
                self.report.add("pictures_copied")
        self.media_keys[key] = stored
        return stored

    async def _pictures(self, visit: Visit, day: Day, info: dict, when: datetime, label: str) -> None:
        details = {"source": SOURCE, "findings_sent": False}
        photo = None
        raw_key = next((k for k in ([d.get("d_image") for d in day.diagnoses] + [b.get("image") for b in day.before_after]
                                    + [i.get("image") for i in day.images]) if k), None)
        raw = await self._store(raw_key, label)
        if raw:
            photo = Photo(visit_id=visit.id, pose="front", storage_key=raw[0], content_type=raw[1], width=raw[2],
                          height=raw[3], quality={"source": SOURCE, "kaya_key": raw_key}, accepted=True, created_at=when)
            self.db.add(photo)
            await self.db.flush()
            self.report.add("photos")

        def image(kind: str, stored, kaya_key: str, before=None, extra: dict | None = None) -> None:
            self.db.add(ModelImage(visit_id=visit.id, photo_id=photo.id if photo else None, kind=kind, pose="front",
                                   status="ready", model=MODEL, storage_key=stored[0], content_type=stored[1],
                                   before_storage_key=before[0] if before else None,
                                   details={**details, "kaya_key": kaya_key, **(extra or {})}, created_at=when))

        for d in day.diagnoses:
            if not (d.get("process_image") or d.get("d_plot")):
                self.report.problem("info", label, f"{day.day.isoformat()}: a Kaya diagnosis has no result "
                                                   "pictures (the AI job never finished).")
            if (s := await self._store(d.get("process_image"), label)):
                image(OVERLAY, s, d["process_image"])
            if (s := await self._store(d.get("d_plot"), label)):
                image(CHART, s, d["d_plot"])
        for b in day.before_after:
            if (s := await self._store(b.get("process_image"), label)):
                image(PREVIEW, s, b["process_image"], await self._store(b.get("image"), label),
                      {"concern": b.get("concern_type")})
        for m in day.improvements:
            if (s := await self._store(m.get("process_image"), label)):
                image(IMPROVEMENT, s, m["process_image"], await self._store(m.get("image"), label),
                      {"skin_score": m.get("skin_score"), "remark": remark_text(m.get("remark"))})

    async def _renumber(self, client_id: uuid.UUID) -> None:
        """Imported visits take their session number from their place among the client's visits of that service."""
        visits = (await self.db.execute(select(Visit).where(Visit.client_id == client_id)
                                        .order_by(Visit.created_at))).scalars().all()
        seen: dict[str, int] = defaultdict(int)
        for v in visits:
            seen[canonical(v.programme)] += 1
            if v.source == SOURCE:
                v.session_number = seen[canonical(v.programme)]


# ── Running it ───────────────────────────────────────────────────────────────
def run_view(run: KayaImportRun) -> dict:
    return {"id": str(run.id), "dry_run": run.dry_run, "status": run.status, "started_at": run.created_at.isoformat(),
            "finished_at": run.finished_at.isoformat() if run.finished_at else None, "counts": run.counts,
            "problems": run.problems}


async def run_import(source: KayaSource, *, dry_run: bool, started_by: uuid.UUID | None = None,
                     copy_media: bool = True) -> dict:
    """Read Kaya and import. A dry run does everything except keep it (and copies no pictures)."""
    sm = sessionmaker()
    async with sm() as meta:
        run = KayaImportRun(dry_run=dry_run, started_by_user_id=started_by, status="running", counts={}, problems=[])
        meta.add(run)
        await meta.commit()
        run_id = run.id
    report = Report()
    status = "failed"
    try:
        snap = await source.snapshot()
        async with sm() as db:
            if not await db.scalar(text("SELECT pg_try_advisory_xact_lock(hashtext('kaya_import'))")):
                raise DomainError("import_running", "Another Kaya import is running; try again when it has finished.", 409)
            await Importer(db, source, report, dry_run=dry_run, copy_media=copy_media).run(snap)
            if dry_run:
                await db.rollback()
            else:
                await db.commit()
        status = "ok"
    except DomainError as e:
        report.problem("error", None, e.message)
        raise
    except Exception as e:
        log.exception("[kaya] import failed")
        report.problem("error", None, f"The import stopped: {type(e).__name__}: {str(e)[:300]}")
    finally:
        async with sm() as meta:
            row = await meta.get(KayaImportRun, run_id)
            row.status, row.finished_at = status, datetime.now(timezone.utc)
            row.counts, row.problems = dict(report.counts), report.problems
            await meta.commit()
            out = run_view(row)
    return out


async def recent_runs(db: AsyncSession, limit: int = 5) -> list[dict]:
    rows = (await db.execute(select(KayaImportRun).order_by(KayaImportRun.created_at.desc()).limit(limit))).scalars()
    return [run_view(r) for r in rows]
