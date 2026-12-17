"""The optional import of past records from the Kaya app (docs/10-kaya-import.md), against an in-memory Kaya."""
import copy
from datetime import date

import pytest
from sqlalchemy import func, select

from app.config import get_settings
from app.db import sessionmaker
from app.models import Assessment, Client, KayaImportRun, KayaLink, ModelImage, Note, Prescription, Visit
from app.services import DomainError, model_images
from app.services.kaya_import import parse_list, parse_when, remark_text, run_import
from tests.conftest import Session, face_like_jpeg


class FakeKaya:
    """Stands in for KayaDatabase: a snapshot of Kaya's tables plus its pictures."""
    media_configured = True

    def __init__(self, snap, files: dict[str, bytes]):
        self.snap = snap
        self.files = files
        self.media_calls = 0

    async def snapshot(self):
        return copy.deepcopy(self.snap)

    async def media(self, key: str):
        self.media_calls += 1
        return self.files.get(key)

    async def close(self):
        pass


def kaya(**over):
    from app.integrations.kaya import KayaSnapshot

    jpg = face_like_jpeg(3, size=200)
    snap = KayaSnapshot(
        doctors=[
            {"id": 1, "fname": "Kavya", "lname": "Rao", "email": "DOCTOR@clinic.local", "clinic_name": "Kaya Bandra"},
            {"id": 2, "fname": "Arjun", "lname": "Iyer", "email": "arjun@kaya.example", "clinic_name": "Kaya Koramangala"},
        ],
        patients=[
            {"id": 10, "patient_name": "Priya Sharma", "phone": "9876543210", "dob": date(1994, 3, 2), "gender": "Female",
             "medication": "None", "dust_allergy": "No", "bp": "120/80", "heartbeat": "72", "guest_code": "D365-1",
             "doctor_id": 1, "age": 31},
            # The same person registered twice in Kaya (another spelling, same mobile)
            {"id": 11, "patient_name": "Priya  Sharma", "phone": "+91 98765 43210", "dob": None, "gender": "F",
             "medication": "Isotretinoin 20mg", "dust_allergy": "Salicylic acid", "doctor_id": 2, "age": 31},
            {"id": 12, "patient_name": "Test Patient", "phone": "98765", "doctor_id": 1},
        ],
        sessions=[
            {"id": 1, "patient_id": 10, "service_name": "Acne Clear Peel", "created_date": date(2024, 1, 5)},
            {"id": 2, "patient_id": 10, "service_name": "Acne Clear Peel", "created_date": date(2024, 2, 9)},
            {"id": 3, "patient_id": 11, "service_name": "Pigmentation Peel", "created_date": date(2024, 3, 1)},
        ],
        form1=[{"id": 1, "patient_id": 10, "question": "['Are you pregnant?', 'Any skin disease?']",
                "answer": "['No', 'No']", "created_date": date(2024, 1, 5)}],
        form2=[
            {"id": 1, "patient_id": 10, "question": "['What bothers you most?']", "answer": "['Acne on my cheeks']",
             "skin_type": "['Oily']", "answer_type": "['acne']", "created_date": date(2024, 1, 5)},
            {"id": 2, "patient_id": 10, "question": "['What bothers you most?']", "answer": "['Still some acne']",
             "skin_type": "['Oily']", "answer_type": "['acne']", "created_date": date(2024, 2, 9)},
        ],
        diagnoses=[{"id": 1, "patient_id": 10, "d_image": "kayaApp/d/raw1.jpg", "process_image": "kayaApp/d/proc1.jpg",
                    "d_plot": "kayaApp/d/plot1.jpg", "created_date": "05-01-2024 11:30"}],
        before_after=[{"id": 1, "patient_id": 10, "image": "kayaApp/d/raw1.jpg", "process_image": "kayaApp/b/after1.jpg",
                       "concern_type": "acne", "created_date": "05-01-2024 11:40"}],
        improvements=[{"id": 1, "patient_id": 10, "image": "kayaApp/m/raw2.jpg", "process_image": "kayaApp/m/proc2.jpg",
                       "skin_score": 78, "remark": "Fewer active spots", "created_date": "09-02-2024 10:00"}],
        service_products=[
            {"id": 1, "patient_id": 10, "service": "['Acne']", "doctor_service": "['Acne Clear Peel']",
             "product": "['Salicylic face wash']"},
            {"id": 2, "patient_id": 10, "service": "['Acne']", "doctor_service": "['Acne Clear Peel']",
             "product": "['Oil-free moisturiser']"},
        ],
        notes=[{"id": 1, "patient_id": 10, "title": "Review", "notes": "Responding well", "created_date": "09-02-2024 10:15"},
               {"id": 2, "patient_id": 10, "title": "Background", "notes": "Prefers mornings", "created_date": None}],
    )
    for k, v in over.items():
        setattr(snap, k, v)
    files = {k: jpg for k in ("kayaApp/d/raw1.jpg", "kayaApp/d/proc1.jpg", "kayaApp/d/plot1.jpg",
                              "kayaApp/b/after1.jpg", "kayaApp/m/raw2.jpg", "kayaApp/m/proc2.jpg")}
    return FakeKaya(snap, files)


async def count(model, *where) -> int:
    async with sessionmaker()() as db:
        return await db.scalar(select(func.count()).select_from(model).where(*where)) or 0


def test_parsers():
    assert parse_list("['a', 'b']") == ["a", "b"]
    assert parse_list("not a list") == ["not a list"]  # plain text is kept as one answer
    assert parse_list("__import__('os')") == ["__import__('os')"]  # never evaluated
    assert parse_when("05-01-2024 11:30")[0].hour == 11 and parse_when("05-01-2024 11:30")[1]
    assert parse_when(date(2024, 1, 5)) == (parse_when(date(2024, 1, 5))[0], False)
    assert parse_when("rubbish") == (None, False)
    assert remark_text(True) is None and remark_text("true") is None and remark_text(" Fewer spots ") == "Fewer spots"


async def test_import_creates_merges_and_skips():
    out = await run_import(kaya(), dry_run=False)
    c = out["counts"]
    assert out["status"] == "ok"
    assert c["clients_created"] == 1 and c["clients_matched"] == 1  # two Kaya records, one person
    assert c["patients_skipped"] == 1  # "98765" is no mobile number
    assert c["doctors_matched"] == 1 and c["doctors_not_matched"] == 1
    assert any("not a valid mobile" in p["message"] for p in out["problems"])

    async with sessionmaker()() as db:
        client = (await db.execute(select(Client).where(Client.mobile == "+919876543210"))).scalar_one()
        assert client.full_name == "Priya Sharma" and client.source == "kaya" and client.external_ref == "D365-1"
        visits = (await db.execute(select(Visit).where(Visit.client_id == client.id).order_by(Visit.created_at))).scalars().all()
        assert [v.created_at.date() for v in visits] == [date(2024, 1, 5), date(2024, 2, 9), date(2024, 3, 1)]
        assert all(v.source == "kaya" and v.status == "completed" for v in visits)
        first = visits[0]
        assert first.source_info["doctor"]["name"] == "Dr Kavya Rao"
        assert first.source_info["form1"][0] == {"question": "Are you pregnant?", "answer": "No"}
        assert "acne" in first.concerns
        assert [v.session_number for v in visits if v.programme == first.programme][:2] == [1, 2]

        # Plans are approved in the Kaya doctor's name; nothing goes to the OT calendar (no catalogue ids)
        rx = (await db.execute(select(Prescription).where(Prescription.visit_id == first.id))).scalar_one()
        assert rx.status == "approved" and rx.items[0]["name"] == "Acne Clear Peel" and rx.items[0]["catalogue_id"] is None

        # Kaya answers are kept but never reused by the AI as a finished questionnaire
        a = (await db.execute(select(Assessment).where(Assessment.visit_id == first.id))).scalar_one()
        assert a.completed is False

        # The second Kaya record's medication and allergy become safety flags on its own visit
        third = (await db.execute(select(Assessment).where(Assessment.visit_id == visits[2].id))).scalar_one()
        assert third.flags.get("medication_tags") and third.flags.get("allergy_tags")

        notes = (await db.execute(select(Note).where(Note.client_id == client.id))).scalars().all()
        assert len(notes) == 2 and all("kaya_app" in n.tags for n in notes)

        pics = (await db.execute(select(ModelImage).where(ModelImage.visit_id == first.id))).scalars().all()
        assert {p.kind for p in pics} == {"diagnosis_overlay", "kaya_chart", "post_treatment_preview"}
        # Pictures are for doctors only
        assert await model_images.client_list(db, first.id) == []
        with pytest.raises(DomainError):
            await model_images.read_file(db, pics[0].id, for_client=True)
        assert (await model_images.read_file(db, pics[0].id, for_client=False))[0]


async def test_rerun_is_idempotent_and_picks_up_changes():
    src = kaya()
    await run_import(src, dry_run=False)
    visits, links = await count(Visit), await count(KayaLink)

    again = await run_import(src, dry_run=False)
    assert again["counts"].get("visits_created", 0) == 0 and again["counts"]["visits_unchanged"] == 3
    assert await count(Visit) == visits and await count(KayaLink) == links
    assert await count(ModelImage) == 4  # first visit: overlay, chart, before/after; second: improvement check

    src.snap.form2[1]["answer"] = "['Acne almost gone']"
    changed = await run_import(src, dry_run=False)
    assert changed["counts"]["visits_updated"] == 1 and changed["counts"]["visits_unchanged"] == 2
    assert await count(Visit) == visits
    async with sessionmaker()() as db:
        v = (await db.execute(select(Visit).where(Visit.concern_text.like("%almost gone%")))).scalar_one()
        assert await db.scalar(select(func.count()).select_from(Prescription).where(Prescription.visit_id == v.id)) == 1


async def test_dry_run_keeps_nothing():
    src = kaya()
    out = await run_import(src, dry_run=True)
    assert out["dry_run"] and out["status"] == "ok" and out["counts"]["visits_created"] == 3
    assert out["counts"]["pictures_to_copy"] > 0 and src.media_calls == 0
    assert await count(Visit) == 0 and await count(Client) == 0 and await count(KayaLink) == 0
    assert await count(KayaImportRun) == 1


async def test_missing_picture_is_reported_not_fatal():
    src = kaya()
    del src.files["kayaApp/d/plot1.jpg"]
    src.files["kayaApp/d/proc1.jpg"] = b"not an image"
    out = await run_import(src, dry_run=False)
    assert out["status"] == "ok" and out["counts"]["pictures_missing"] == 2
    assert await count(Visit) == 3


async def test_doctor_records_and_visit_detail(client, doctor):
    await run_import(kaya(), dry_run=False)
    r = await client.get("/api/doctor/records?outcome=kaya", headers=doctor)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 3 and all(i["source"] == "kaya" and i["conversation_id"] is None for i in body["items"])
    assert body["items"][0]["outcome_label"] == "From the Kaya app"

    allrec = (await client.get("/api/doctor/records", headers=doctor)).json()
    assert allrec["total"] == 3
    assert (await client.get("/api/doctor/records?outcome=completed", headers=doctor)).json()["total"] == 0

    vid = body["items"][-1]["visit_id"]
    d = (await client.get(f"/api/visits/{vid}", headers=doctor)).json()
    assert d["kaya"]["doctor"]["clinic"] == "Kaya Bandra" and d["visit"]["source"] == "kaya"
    assert all(i["source"] == "kaya" and i["warning"] for i in d["model_images"])

    s = await client.get(f"/api/visits/{vid}/summary", headers=doctor)
    assert s.status_code == 200, s.text
    assert s.json()["kaya"]["name"] == "Dr Kavya Rao" and "Kaya app" in s.json()["disclaimer"]


async def test_returning_kaya_client_sees_history_and_answers_again(client, operator):
    await run_import(kaya(), dry_run=False)
    s = Session(client, operator)
    await s.start()
    await s.identify("98765 43210")
    assert "Welcome back" in s.last() and s.ui["history_count"] == 3

    h = (await client.get(f"/api/conversations/{s.id}/history", headers=operator)).json()
    assert h["visits"][0]["source"] == "kaya" and "Kaya app" in h["visits"][0]["kaya"]
    assert h["visits"][0]["approved"] and h["visits"][0]["plan"]

    # The new visit asks the full questionnaire again: Kaya answers are not reused
    await s.say("I have acne on my forehead")
    assert s.ui["stage"] == "assess"
    await s.answer_all()
    assert s.ui["stage"] != "assess"


async def test_admin_endpoint_is_off_by_default_and_admin_only(client, admin, doctor, monkeypatch):
    assert (await client.post("/api/admin/kaya-import", json={}, headers=doctor)).status_code == 403
    r = await client.post("/api/admin/kaya-import", json={}, headers=admin)
    assert r.status_code == 404 and r.json()["code"] == "kaya_import_off"
    assert (await client.get("/api/admin/kaya-import", headers=admin)).json()["enabled"] is False

    s = get_settings()
    monkeypatch.setattr(s, "kaya_import_enabled", True)
    assert (await client.post("/api/admin/kaya-import", json={}, headers=admin)).status_code == 409  # no database URL
    monkeypatch.setattr(s, "kaya_database_url", "postgresql://kaya@127.0.0.1:1/kayadb")
    monkeypatch.setattr("app.api.kaya.get_kaya_source", lambda: kaya())
    r = await client.post("/api/admin/kaya-import", json={}, headers=admin)
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["counts"]["visits_created"] == 3
    assert await count(Visit) == 0
    runs = (await client.get("/api/admin/kaya-import", headers=admin)).json()["runs"]
    assert runs and runs[0]["status"] == "ok"
