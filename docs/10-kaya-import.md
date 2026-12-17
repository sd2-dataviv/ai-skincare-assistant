# 10. Importing past records from the Kaya app (optional)

Clinics that used the Kaya app (Django, `kaya-app-backend`) can copy their past patients and visits into this app,
so doctors see the full history and returning clients are greeted with it. The import is **off by default**,
**reads Kaya only** and can be **run again** at any time: it adds what is new, rebuilds what changed in Kaya and
leaves everything else alone.

> Real patient records: import only with the clinic's go-ahead and under its consent terms. Try it first on the demo
> Kaya database (`kaya-app-backend/demo`, see its README).

## Switching it on

| Setting | Meaning |
|---|---|
| `KAYA_IMPORT_ENABLED` | `true` to allow imports (the admin API answers 404 otherwise). |
| `KAYA_DATABASE_URL` | Kaya's PostgreSQL, e.g. `postgresql+asyncpg://kaya_reader:…@host:5432/kayadb`. Every transaction is opened read-only; a database user with `SELECT` only is recommended. |
| `KAYA_MEDIA_URL` | Where Kaya's pictures are: a folder holding a copy of the bucket (keys like `kayaApp/diagnose_image/…`) or the bucket's `https://` base URL. Without it the records are imported without pictures; run again later to add them. |
| `KAYA_MEDIA_TIMEOUT_S` | Per-picture download timeout (default 20). |

Apply the migration (`alembic upgrade head`, revision `b3d7e9a1c524`) before the first run.

## Running it

From `backend/`:

```bash
python -m scripts.kaya_import            # dry run: reports what would happen, keeps nothing
python -m scripts.kaya_import --apply    # import
python -m scripts.kaya_import --apply --show 50   # also print the first 50 notes
```

Or as an admin: `GET /api/admin/kaya-import` (settings and the last runs), `POST /api/admin/kaya-import`
with `{"dry_run": true|false}`. Each run is recorded in `kaya_import_runs` with its counts and notes. Two runs never
overlap (a PostgreSQL advisory lock; the second gets 409 `import_running`).

## What is copied, and how

| Kaya | Here |
|---|---|
| `UserRegister` (doctors) | Matched to an existing **doctor** account by email. No accounts are ever created; an unmatched doctor's name and clinic are kept on the records. |
| `PatientRegister` | `Client`, matched by mobile (normalised to +91…). Kaya duplicates with the same mobile merge into one client. A patient whose phone is not a valid mobile is skipped and reported. Existing clients only get blanks filled (date of birth, gender, email, guest code). |
| Everything of one patient on one day (sessions, questionnaires, diagnosis, before/after, improvement, notes) | One completed `Visit` with `source = "kaya"`, dated from Kaya (clinic time zone). The raw Kaya details (doctor, vitals, medication, allergy, both questionnaires, skin types, concerns, services, recommendations, improvement scores) are kept in `visit.source_info`. |
| Form1 / Form2 answers | An `Assessment` with `completed = false`, so the AI **never reuses** Kaya answers: a returning client answers the questionnaire again. Medication, allergy and pregnancy answers become the usual safety flags. |
| `PatientServiceProduct` | An **approved** plan in the Kaya doctor's name (items are not catalogue items here, so nothing is booked into treatment rooms) plus safety notes for the doctor. Kaya doesn't date these; they are paired, in order, with the visits that have a questionnaire. |
| `DoctorNotes` | Notes tagged `kaya_app` on the visit (undated notes go on the client). |
| Pictures (diagnosis, chart, before/after, improvement) | Copied into this app's storage as model images marked `source: kaya`. **Doctors only**: Kaya didn't record what its models found, so clients never see them. |

Never read: passwords, `last_login`, `is_superuser`. Each picture key is checked to be a plain relative key before it
is fetched.

## Re-running

`kaya_links` maps each Kaya patient and patient-day to what was created here, with a digest of the Kaya data.
On the next run an unchanged visit is skipped, a changed one is rebuilt in place (same visit id), and new ones are
added. Session numbers are recomputed per client and programme so imported and new visits count up together.
Each patient is imported in its own savepoint: one bad record is reported and the rest continue.

## Where it shows

- **Doctor console, Records**: Kaya visits are listed with the outcome "From the Kaya app" (filter `kaya`).
- **Visit page**: a banner (Kaya doctor and clinic), the Kaya record (vitals, questionnaires, recommendations,
  improvement checks) and the Kaya pictures.
- **Client history** (clinic device and `/me`) and the AI's memory of past visits: "Seen by Dr … at … (Kaya app)",
  with the approved plan.
- **Visit summary**: "Recommended by Dr … (Kaya app)".
