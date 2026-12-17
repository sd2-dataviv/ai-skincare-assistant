// Records the doctors' demo video of the Kaya import (docs/10-kaya-import.md), with voiceover, as JPEG frames from
// Chrome's screencast plus a cue list of when each narration segment starts; make_kaya_video.py mixes them into an MP4.
//
// Prereqs: the Kaya demo data imported into the dev database, the API on BASE's proxy target with
// LLM_PROVIDER=scripted (predictable replies) and no avatar, the web app at BASE.
// Voice: make_kaya_voice.ps1 writes one WAV per segment of kaya-demo-narration.json; DURATIONS is a JSON of their
// lengths in seconds ({"intro": 15.4, ...}).
//   CHROME_PATH=<chrome or chrome-headless-shell> FRAMES=<empty dir> DURATIONS=<durations.json> //   BASE_URL=http://localhost:5174 node kaya-demo-video.mjs
import { chromium } from "playwright-core";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

const BASE = process.env.BASE_URL ?? "http://localhost:5174";
const FRAMES = process.env.FRAMES;
const PW = "Demo@12345";
const DUR = JSON.parse(readFileSync(process.env.DURATIONS, "utf8"));
mkdirSync(FRAMES, { recursive: true });

// ── Overlays: title cards, captions, a visible cursor and highlights (injected into every page) ───────────────
const OVERLAY = () => {
  const css = `
  #demo-cursor{position:fixed;left:0;top:0;width:22px;height:22px;margin:-11px 0 0 -11px;border-radius:50%;
    background:rgba(255,255,255,.55);border:2px solid #1e2a2e;box-shadow:0 1px 6px rgba(0,0,0,.35);z-index:2147483647;
    pointer-events:none;transition:transform .12s}
  #demo-cursor.down{transform:scale(.7);background:rgba(185,122,34,.7)}
  #demo-caption{position:fixed;left:50%;bottom:28px;transform:translateX(-50%) translateY(20px);max-width:1040px;
    padding:14px 26px;border-radius:14px;background:rgba(20,32,30,.92);color:#fff;font:500 21px/1.4 "Atkinson Hyperlegible",system-ui,sans-serif;
    box-shadow:0 8px 30px rgba(0,0,0,.3);z-index:2147483646;opacity:0;transition:opacity .35s,transform .35s;pointer-events:none;text-align:center}
  #demo-caption.on{opacity:1;transform:translateX(-50%) translateY(0)}
  #demo-caption b{color:#f5c77e;font-weight:700}
  #demo-card{position:fixed;inset:0;z-index:2147483645;display:flex;flex-direction:column;justify-content:center;padding:0 120px;
    background:radial-gradient(1200px 600px at 80% 10%,#2e6b5e 0%,#1f4d43 45%,#14302a 100%);color:#fff;opacity:0;transition:opacity .5s;
    font-family:"Atkinson Hyperlegible",system-ui,sans-serif}
  #demo-card.on{opacity:1}
  #demo-card .kicker{font:700 16px/1 system-ui;letter-spacing:.18em;text-transform:uppercase;color:#f5c77e;margin-bottom:22px}
  #demo-card h1{font:700 54px/1.1 "Bricolage Grotesque Variable","Bricolage Grotesque",system-ui;margin:0 0 22px;max-width:980px}
  #demo-card p{font-size:24px;line-height:1.5;margin:0 0 10px;max-width:960px;color:#dfece8}
  #demo-card ul{margin:10px 0 0;padding:0;list-style:none;display:grid;gap:14px;max-width:1000px}
  #demo-card li{font-size:23px;line-height:1.4;padding-left:34px;position:relative;color:#eef5f3}
  #demo-card li:before{content:"";position:absolute;left:4px;top:11px;width:12px;height:12px;border-radius:50%;background:#e9b79c}
  #demo-card .term{margin-top:8px;background:#0d1715;border:1px solid #2c4a43;border-radius:12px;padding:18px 24px;
    font:15.5px/1.55 Consolas,"Cascadia Mono",monospace;color:#cfe3dd;white-space:pre;max-width:1040px;box-shadow:0 12px 40px rgba(0,0,0,.35)}
  #demo-card .term .c{color:#f5c77e}#demo-card .term .g{color:#8fd3b5}#demo-card .term .m{color:#7f9b94}
  #demo-card .foot{position:absolute;left:120px;bottom:44px;font-size:16px;color:#9fbdb5}
  .demo-spot{position:fixed;border-radius:12px;box-shadow:0 0 0 4px #e0a33a,0 0 0 9999px rgba(15,25,23,.38);z-index:2147483640;
    pointer-events:none;opacity:0;transition:opacity .35s}
  .demo-spot.on{opacity:1}`;
  const ensure = () => {
    if (document.getElementById("demo-style")) return;
    const s = document.createElement("style"); s.id = "demo-style"; s.textContent = css; document.head.appendChild(s);
    const c = document.createElement("div"); c.id = "demo-cursor"; document.body.appendChild(c);
    addEventListener("mousemove", (e) => { c.style.left = e.clientX + "px"; c.style.top = e.clientY + "px"; }, true);
    addEventListener("mousedown", () => c.classList.add("down"), true);
    addEventListener("mouseup", () => c.classList.remove("down"), true);
    const p = window.__demoPos; if (p) { c.style.left = p[0] + "px"; c.style.top = p[1] + "px"; }
  };
  window.__demoEnsure = ensure;
  if (document.readyState === "loading") addEventListener("DOMContentLoaded", ensure); else ensure();
};

const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
const ctx = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 });
await ctx.addInitScript(OVERLAY);
const page = await ctx.newPage();
page.setDefaultTimeout(30000);

// ── Frame capture ──────────────────────────────────────────────────────────────────────────────────────────
const cdp = await ctx.newCDPSession(page);
const frames = [];
const cues = [];  // {id, t}: narration segment id and when it starts, on the frames' clock
let clockOffset = null;  // frame timestamp minus Date.now(), measured on the first frame
cdp.on("Page.screencastFrame", async ({ data, metadata, sessionId }) => {
  if (clockOffset === null) clockOffset = metadata.timestamp - Date.now() / 1000;
  const name = `f${String(frames.length).padStart(6, "0")}.jpg`;
  writeFileSync(join(FRAMES, name), Buffer.from(data, "base64"));
  frames.push({ name, t: metadata.timestamp });
  try { await cdp.send("Page.screencastFrameAck", { sessionId }); } catch { /* closing */ }
});
await cdp.send("Page.startScreencast", { format: "jpeg", quality: 92, maxWidth: 1920, maxHeight: 1080, everyNthFrame: 1 });

// ── Helpers ────────────────────────────────────────────────────────────────────────────────────────────────
const wait = (ms) => page.waitForTimeout(ms);
let pos = [640, 360];
const ensure = () => page.evaluate((p) => { window.__demoPos = p; window.__demoEnsure?.(); }, pos);
// Chrome only sends a frame when the screen changes; frame timestamps keep the timing (make_kaya_video.py).

async function moveTo(x, y, steps = 28) {
  await page.mouse.move(x, y, { steps });
  pos = [x, y];
}
async function centerOf(loc) {
  await loc.scrollIntoViewIfNeeded();
  const b = await loc.boundingBox();
  return [b.x + b.width / 2, b.y + b.height / 2];
}
async function click(loc, pause = 350) {
  await ensure();
  const [x, y] = await centerOf(loc);
  await moveTo(x, y);
  await wait(pause);
  await page.mouse.down(); await wait(90); await page.mouse.up();
}
async function type(loc, text, delay = 85) {
  await click(loc);
  await page.keyboard.type(text, { delay });
}
async function caption(html, ms = 0) {
  await ensure();
  await page.evaluate((h) => {
    let el = document.getElementById("demo-caption");
    if (!el) { el = document.createElement("div"); el.id = "demo-caption"; document.body.appendChild(el); }
    el.classList.remove("on");
    setTimeout(() => { el.innerHTML = h; el.classList.add("on"); }, 180);
  }, html);
  await wait(400 + ms);
}
async function uncaption() {
  await page.evaluate(() => document.getElementById("demo-caption")?.classList.remove("on"));
  await wait(350);
}
async function card(html, ms) {
  await ensure();
  await page.evaluate((h) => {
    document.getElementById("demo-caption")?.classList.remove("on");
    let el = document.getElementById("demo-card");
    if (!el) { el = document.createElement("div"); el.id = "demo-card"; document.body.appendChild(el); }
    el.innerHTML = h;
    requestAnimationFrame(() => el.classList.add("on"));
  }, html);
  await wait(600 + ms);
  await page.evaluate(() => { const el = document.getElementById("demo-card"); el?.classList.remove("on"); setTimeout(() => el?.remove(), 550); });
  await wait(650);
}
async function spot(loc, ms, pad = 8) {
  await loc.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await wait(900);
  const b = await loc.boundingBox();
  await page.evaluate(([x, y, w, h, p]) => {
    const d = document.createElement("div"); d.className = "demo-spot";
    Object.assign(d.style, { left: x - p + "px", top: y - p + "px", width: w + 2 * p + "px", height: h + 2 * p + "px" });
    document.body.appendChild(d); requestAnimationFrame(() => d.classList.add("on"));
  }, [b.x, b.y, b.width, b.height, pad]);
  await wait(ms);
  await page.evaluate(() => document.querySelectorAll(".demo-spot").forEach((d) => { d.classList.remove("on"); setTimeout(() => d.remove(), 400); }));
  await wait(400);
}
async function scrollTo(loc, ms = 1200) {
  await loc.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "start" }));
  await wait(ms);
}
async function signIn(email) {
  await page.goto(`${BASE}/login`);
  await page.waitForSelector("#email");
  await ensure();
  await type(page.locator("#email"), email, 55);
  await type(page.locator("#password"), PW, 45);
  await click(page.locator("button:has-text('Sign in')"));
  await page.waitForURL((u) => !u.pathname.startsWith("/login"));
  await wait(900);
  await ensure();
}
async function signOut() {
  await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
}
// Starts a narration segment (and its on-screen caption) now; the promise resolves when the voice has finished.
function narrate(id, captionHtml) {
  if (!(id in DUR)) throw new Error(`no voice for segment ${id}`);
  cues.push({ id, t: Date.now() / 1000 });
  const done = new Promise((r) => setTimeout(r, DUR[id] * 1000 + 450));
  if (captionHtml) caption(captionHtml).catch(() => {});
  return done;
}
async function showCard(html) {
  await ensure();
  await page.evaluate((h) => {
    document.getElementById("demo-caption")?.classList.remove("on");
    let el = document.getElementById("demo-card");
    if (!el) { el = document.createElement("div"); el.id = "demo-card"; document.body.appendChild(el); }
    el.innerHTML = h;
    requestAnimationFrame(() => el.classList.add("on"));
    const c = document.getElementById("demo-cursor"); if (c) c.style.visibility = "hidden";
  }, html);
  await wait(600);
}
async function hideCard() {
  await page.evaluate(() => {
    const el = document.getElementById("demo-card"); el?.classList.remove("on"); setTimeout(() => el?.remove(), 550);
    const c = document.getElementById("demo-cursor"); if (c) c.style.visibility = "";
  });
  await wait(650);
}

try {
  await page.goto(`${BASE}/login`);
  await page.waitForSelector("#email");
  await ensure();
  await wait(500);

  // ── Intro ──────────────────────────────────────────────────────────────────────────────────────────────
  await showCard(`<div class="kicker">For doctors · product demo</div>
    <h1>Your Kaya app patients, inside the AI Skin Consultation assistant</h1>
    <p>Past visits, questionnaires, recommendations and analysis pictures from Kaya, right where you review cases.</p>
    <div class="foot">Demo with sample data only · no real patient records</div>`);
  await narrate("intro");
  await wait(300);
  await hideCard();
  await showCard(`<div class="kicker">What comes across</div><h1>The whole Kaya history, one import</h1>
    <ul>
      <li>Every Kaya patient, matched by mobile number. Duplicate registrations are merged.</li>
      <li>Every visit: questionnaires, vitals, medication and allergies.</li>
      <li>The Kaya doctor's recommendations, as approved plans in their name.</li>
      <li>Kaya's analysis pictures: diagnosis, before and after, improvement checks.</li>
      <li>Run by your clinic admin. Kaya itself is only read, never changed.</li>
    </ul>`);
  await narrate("what");
  await hideCard();

  // ── Doctor console ─────────────────────────────────────────────────────────────────────────────────────
  let n = narrate("signin", "You sign in as usual, with your doctor account.");
  await signIn("doctor@clinic.local");
  await n;

  n = narrate("records", "<b>Records</b> lists past Kaya visits alongside new consultations.");
  await click(page.locator("a[role=tab]:has-text('Records')"));
  await page.waitForSelector(".records-filters");
  await wait(2500);
  await spot(page.locator(".queue ul li", { has: page.locator(".rec-kaya") }).first(), 3000, 4);
  await n;

  const filter = page.locator("select[aria-label='Filter by outcome']");
  n = narrate("filter", "Filter to <b>From the Kaya app</b> to see only imported visits.");
  await moveTo(...(await centerOf(filter)));
  await wait(700);
  await filter.selectOption("kaya");
  await n;

  n = narrate("open", "Priya Sharma, her third Kaya session.");
  await click(page.locator(".queue ul li a", { hasText: "Priya Sharma" }).first());
  await page.waitForSelector(".kaya-banner");
  await n;

  n = narrate("banner", "Imported from Kaya: the doctor who saw her, and the clinic.");
  await spot(page.locator(".kaya-banner"), DUR.banner * 1000 - 1500);
  await n;

  n = narrate("assessment", "Her Kaya medical answers fill the assessment.");
  await spot(page.locator("h2:has-text('Assessment')").locator("xpath=..").locator("dl.kv"), DUR.assessment * 1000 - 1500);
  await n;

  n = narrate("record", "The full Kaya record: vitals, questionnaires, the Kaya doctor's choices.");
  await scrollTo(page.locator(".kaya-record"), 1200);
  await spot(page.locator(".kaya-record > dl.kv"), 5200);
  await page.locator(".kaya-record h3:has-text('Medical questionnaire')").evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "start" }));
  await n;

  n = narrate("pictures", "Kaya's analysis pictures. <b>Doctors only</b>: patients never see them.");
  await scrollTo(page.locator(".kaya-record .model-pics"), 4200);
  await page.locator(".kaya-record .ba").first().evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await wait(5200);
  await page.locator(".kaya-record .ba").last().evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await n;

  n = narrate("plan", "The Kaya recommendation, as an <b>approved plan</b> in that doctor's name.");
  await scrollTo(page.locator("#plan-h"), 900);
  await spot(page.locator("#plan-h").locator("xpath=.."), DUR.plan * 1000 - 1800, 4);
  await n;

  n = narrate("previous", "Earlier Kaya sessions, linked as one course of treatment.");
  const prev = page.locator("h2:has-text('Previous visits')");
  await prev.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await wait(900);
  await spot(prev.locator("xpath=.."), DUR.previous * 1000 - 1800, 4);
  await n;

  n = narrate("safety", "Safety checks run on imported data: Vikram's Kaya profile records <b>Warfarin</b>.");
  const vikram = page.locator(".queue ul li a", { hasText: "Vikram Malhotra" }).first();
  await vikram.evaluate((el) => el.scrollIntoView({ behavior: "smooth", block: "center" }));
  await wait(700);
  await click(vikram);
  await page.waitForFunction(() => document.querySelector(".detail-head h1")?.textContent?.includes("Vikram"));
  await wait(1200);
  await spot(page.locator("dt:has-text('Medication')").locator("xpath=following-sibling::dd[1]"), 4000, 10);
  await n;

  n = narrate("safety2", "His plan carries a warning to check every treatment against it.");
  await spot(page.locator(".note-list li", { hasText: "Warfarin" }).first(), DUR.safety2 * 1000 - 1000, 8);
  await n;
  await uncaption();

  // ── A Kaya patient returns ─────────────────────────────────────────────────────────────────────────────
  await showCard(`<div class="kicker">When a Kaya patient returns</div><h1>Recognised from her Kaya visits</h1>
    <p>The clinic device, where patients talk to the AI assistant before you review their plan.</p>`);
  await narrate("return_card");
  await signOut();
  await page.goto(`${BASE}/login`);
  await page.waitForSelector("#email");
  await hideCard();
  await page.fill("#email", "operator@clinic.local");
  await page.fill("#password", PW);
  await page.click("button:has-text('Sign in')");
  await page.waitForURL((u) => !u.pathname.startsWith("/login"));
  await page.waitForSelector("text=I agree to talk with an AI assistant");
  await ensure();
  await wait(800);

  const say = page.locator("#say");
  const send = async (text) => {
    await type(say, text, 65);
    await wait(250);
    await click(page.locator("form.send-row button"), 200);
    await page.waitForFunction(() => !document.querySelector("#say")?.disabled, null, { timeout: 30000 });
    await wait(900);
  };
  n = narrate("device", "She gives her mobile number and the code sent to her phone.");
  await click(page.locator("text=I agree to talk with an AI assistant"), 200);
  await click(page.locator("text=I agree that the conversation"), 200);
  await click(page.locator("button:has-text('Start consultation')"), 200);
  await page.waitForSelector(".msg.assistant");
  await send("Hi, my number is 98765 43210");
  await send("123456");
  await n;

  n = narrate("welcome", "Recognised from Kaya, with her <b>last visit</b> remembered.");
  await spot(page.locator(".msg.assistant").last(), DUR.welcome * 1000 - 800, 6);
  await n;

  n = narrate("history", "Her Kaya visits under <b>History</b>: who saw her, and her plan.");
  await click(page.locator("button[role=tab]:has-text('History')"));
  await page.waitForSelector(".past-visit");
  await wait(600);
  await spot(page.locator(".past-visit").first(), DUR.history * 1000 - 2200, 6);
  await n;

  n = narrate("fresh", "Today she answers afresh. <b>You review and approve every plan.</b>");
  await click(page.locator("button[role=tab]:has-text('Conversation')"));
  await wait(600);
  await send("I still get breakouts on my chin");
  await spot(page.locator(".msg.assistant").last(), 4500, 6);
  await n;
  await uncaption();

  // ── Close ──────────────────────────────────────────────────────────────────────────────────────────────
  await showCard(`<div class="kicker">In short</div><h1>Continue care from day one</h1>
    <ul>
      <li>Every Kaya visit, in Records and on the patient's history.</li>
      <li>Safety checks apply to imported medication and allergies.</li>
      <li>Kaya analysis pictures stay with doctors.</li>
      <li>Every new plan still needs your approval.</li>
    </ul>`);
  await narrate("summary");
  await hideCard();
  await showCard(`<div class="kicker">Getting started</div><h1>Ask your clinic admin to switch on the Kaya import</h1>
    <p>It can be run again at any time to bring in new Kaya records.</p>
    <div class="foot">Demo with sample data only · no real patient records</div>`);
  await narrate("outro");
  await wait(1200);
} finally {
  await cdp.send("Page.stopScreencast").catch(() => {});
  writeFileSync(join(FRAMES, "frames.json"), JSON.stringify(frames));
  writeFileSync(join(FRAMES, "cues.json"), JSON.stringify(cues.map((c) => ({ id: c.id, t: c.t + (clockOffset ?? 0) }))));
  console.log(`captured ${frames.length} frames over ${(frames.at(-1).t - frames[0].t).toFixed(1)}s, ${cues.length} voice cues`);
  await browser.close();
}
