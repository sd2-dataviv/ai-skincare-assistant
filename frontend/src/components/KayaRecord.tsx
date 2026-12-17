// A past visit imported from the Kaya app (docs/10-kaya-import.md). Doctors only: Kaya didn't record what its
// models found, so these pictures are never shown to the client.
import type { ModelImageStaff } from "../lib/types";
import { BlobImage, formatDate } from "./Chrome";

export interface KayaInfo {
  kaya_patient_id?: number;
  guest_code?: string | null;
  doctor?: { name: string | null; email: string | null; clinic: string | null; location?: string | null } | null;
  vitals?: { bp: string | null; heartbeat: string | number | null };
  medication?: string | null;
  allergy?: string | null;
  form1?: { question: string; answer: string }[];
  form2?: { question: string; answer: string }[];
  skin_types?: string[];
  concern_types?: string[];
  services?: string[];
  recommended?: { concerns: string[]; services: string[]; products: string[] };
  improvement?: { at: string | null; skin_score: number | string | null; remark: string | null }[];
  imported_at?: string;
}

const src = (id: string, before = false) => `/model-images/${id}/file${before ? "?variant=before" : ""}`;

function QA({ title, rows }: { title: string; rows?: { question: string; answer: string }[] }) {
  if (!rows?.length) return null;
  return (
    <div>
      <h3>{title}</h3>
      <dl className="kv">
        {rows.map((r, i) => (<span key={i} style={{ display: "contents" }}><dt>{r.question}</dt><dd>{r.answer || "—"}</dd></span>))}
      </dl>
    </div>
  );
}

export function KayaBanner({ info }: { info: KayaInfo }) {
  const d = info.doctor;
  return (
    <div className="alert amber kaya-banner">
      <p>
        <strong>Imported from the Kaya app.</strong>{" "}
        {d?.name ? `Seen by ${d.name}${d.clinic ? ` at ${d.clinic}` : ""}.` : "The Kaya doctor has no account here."}{" "}
        This record is read-only; the AI doesn't reuse its answers.
      </p>
      {(info.guest_code || info.kaya_patient_id) && (
        <p className="tiny">
          {info.guest_code ? `Guest code ${info.guest_code}. ` : ""}
          {info.kaya_patient_id ? `Kaya patient #${info.kaya_patient_id}. ` : ""}
          {info.imported_at ? `Imported ${formatDate(info.imported_at)}.` : ""}
        </p>
      )}
    </div>
  );
}

export function KayaRecord({ info, images }: { info: KayaInfo; images: ModelImageStaff[] }) {
  const rec = info.recommended;
  const ready = images.filter((i) => i.status === "ready");
  const single = ready.filter((i) => !i.has_before);
  const paired = ready.filter((i) => i.has_before);
  return (
    <section className="section kaya-record" aria-labelledby="kaya-h">
      <h2 id="kaya-h">Kaya app record</h2>
      <dl className="kv">
        {info.vitals?.bp && (<><dt>Blood pressure</dt><dd>{info.vitals.bp}</dd></>)}
        {info.vitals?.heartbeat != null && info.vitals.heartbeat !== "" && (<><dt>Heart rate</dt><dd>{info.vitals.heartbeat}</dd></>)}
        {!!info.skin_types?.length && (<><dt>Skin type (Kaya)</dt><dd style={{ textTransform: "capitalize" }}>{info.skin_types.join(", ")}</dd></>)}
        {!!info.concern_types?.length && (<><dt>Concerns (Kaya)</dt><dd style={{ textTransform: "capitalize" }}>{[...new Set(info.concern_types)].join(", ").replace(/_/g, " ")}</dd></>)}
        {!!info.services?.length && (<><dt>Services that day</dt><dd>{info.services.join("; ")}</dd></>)}
        {!!rec?.concerns.length && (<><dt>Doctor's concerns</dt><dd>{rec.concerns.join("; ")}</dd></>)}
        {!!rec?.services.length && (<><dt>Recommended services</dt><dd>{rec.services.join("; ")}</dd></>)}
        {!!rec?.products.length && (<><dt>Recommended products</dt><dd>{rec.products.join("; ")}</dd></>)}
      </dl>

      {!!info.improvement?.length && (
        <div>
          <h3>Improvement checks</h3>
          <ul className="note-list">
            {info.improvement.map((m, i) => (
              <li key={i}>{m.at ? `${formatDate(m.at)}: ` : ""}skin score {m.skin_score ?? "—"}{m.remark ? `. ${m.remark}` : ""}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="cols">
        <QA title="Medical questionnaire" rows={info.form1} />
        <QA title="Skin questionnaire" rows={info.form2} />
      </div>

      {ready.length > 0 && (
        <div className="model-pics">
          <h3>Kaya pictures</h3>
          <p className="tiny">Kaya didn't record what its models found, so only doctors see these pictures.</p>
          {single.length > 0 && (
            <div className="mp-grid">
              {single.map((i) => (
                <figure key={i.id}>
                  <BlobImage path={src(i.id)} alt={i.caption} />
                  <figcaption>{i.caption}</figcaption>
                </figure>
              ))}
            </div>
          )}
          {paired.map((i) => (
            <div key={i.id}>
              <p className="tiny">
                {i.caption}
                {i.kaya?.concern ? `: ${i.kaya.concern.replace(/_/g, " ")}` : ""}
                {i.kaya?.skin_score != null ? `, skin score ${i.kaya.skin_score}` : ""}
                {i.kaya?.remark ? `. ${i.kaya.remark}` : ""}
              </p>
              <div className="ba">
                {/* The before/after pair is a photo and Kaya's painted-out illustration; the improvement check is a
                    follow-up photo and Kaya's analysis of it. */}
                {i.kind === "kaya_improvement" ? (
                  <>
                    <figure><BlobImage path={src(i.id, true)} alt="Follow-up photo" /><figcaption>Follow-up photo</figcaption></figure>
                    <figure><BlobImage path={src(i.id)} alt="Kaya's analysis of the follow-up photo" /><figcaption>Kaya's analysis</figcaption></figure>
                  </>
                ) : (
                  <>
                    <figure><BlobImage path={src(i.id, true)} alt="Before" /><figcaption>Before</figcaption></figure>
                    <figure><BlobImage path={src(i.id)} alt="After (Kaya illustration)" /><figcaption>After (Kaya illustration)</figcaption></figure>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
