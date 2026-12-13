// The answer form of one blind pack: one self-contained HTML page (images embedded) for T3's HTML preview or any
// browser. It holds only what the pack holds: opaque case ids, stripped images and the questions. The reviewer gives
// their kind and label first; answers are kept as a draft in the browser under that reviewer only (a new reviewer on
// the same browser starts empty) and saved as a local JSON file; the page sends nothing anywhere.
const LABELS = {
  defect: "Defect",
  none: "No defect",
  "cannot-tell": "Cannot tell",
  neither: "Neither",
};

// JSON inside a <script> element: "<" is escaped so no text can close the element.
const scriptJson = (v) => JSON.stringify(v).replace(/</g, "\\u003c");

export function renderForm(pack, pngs) {
  const cases = pack.cases.map((c) => ({
    id: c.id,
    width: c.width,
    height: c.height,
    src: `data:image/png;base64,${pngs.get(c.id).toString("base64")}`,
  }));
  const data = { pack: pack.pack, verdicts: pack.verdicts, labels: LABELS, cases };
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Blind review</title>
<style>
:root{--bg:#fafafa;--card:#fff;--fg:#1c1c1c;--muted:#5f5f5f;--line:#d4d4d4;--accent:#2563eb;--accent-fg:#fff;--box:#e0245e;--ok:#15803d;--warn:#b45309;--field:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#161616;--card:#1f1f1f;--fg:#e8e8e8;--muted:#a3a3a3;--line:#3a3a3a;--accent:#60a5fa;--accent-fg:#0b1220;--box:#ff5c8a;--ok:#4ade80;--warn:#f59e0b;--field:#161616}}
*{box-sizing:border-box}
body{margin:0;padding:16px 16px 96px;background:var(--bg);color:var(--fg);font:15px/1.45 system-ui,sans-serif}
main{max-width:880px;margin:0 auto}
h1{font-size:20px;margin:0 0 4px}h2{font-size:15px;margin:0}
.muted{color:var(--muted)}.intro{margin:0 0 16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:0 0 16px}
.reviewer{display:flex;flex-wrap:wrap;gap:12px 20px;align-items:center}
.reviewer label{display:inline-flex;gap:6px;align-items:center}
.case-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;margin-bottom:10px}
.case-id{font:12px ui-monospace,monospace;color:var(--muted)}
.frame{position:relative;display:block;max-width:100%;width:fit-content;border:1px solid var(--line);cursor:crosshair;touch-action:none;user-select:none;line-height:0}
.frame img{display:block;max-width:100%;height:auto;-webkit-user-drag:none}
.frame .box{position:absolute;outline:2px solid var(--box);background:color-mix(in srgb,var(--box) 14%,transparent);pointer-events:none}
.boxline{display:flex;gap:8px;align-items:center;margin:6px 0 12px;font-size:13px}
.boxline button{font-size:12px}
.q{display:block;margin:0 0 10px}
.q span{display:block;font-weight:600;font-size:14px;margin-bottom:4px}
textarea,input[type=text]{width:100%;font:inherit;color:var(--fg);background:var(--field);border:1px solid var(--line);border-radius:6px;padding:6px 8px}
textarea{min-height:52px;resize:vertical}
input[type=text]{width:auto;min-width:200px}
fieldset{border:0;margin:0;padding:0}
legend{font-weight:600;font-size:14px;margin-bottom:6px;padding:0}
.verdicts{display:flex;flex-wrap:wrap;gap:8px}
.verdicts label{border:1px solid var(--line);border-radius:999px;padding:4px 12px;cursor:pointer}
.verdicts input{position:absolute;opacity:0;pointer-events:none}
.verdicts label:has(input:checked){background:var(--accent);border-color:var(--accent);color:var(--accent-fg)}
.verdicts label:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:2px}
button{font:inherit;border:1px solid var(--line);background:var(--card);color:var(--fg);border-radius:6px;padding:4px 10px;cursor:pointer}
button.primary{background:var(--accent);border-color:var(--accent);color:var(--accent-fg);font-weight:600}
.bar{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding:10px 16px}
.bar-in{max-width:880px;margin:0 auto;display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
.bar .grow{flex:1}
#status.ok{color:var(--ok)}#status.warn{color:var(--warn)}
#json{width:100%;min-height:160px;font:12px ui-monospace,monospace;margin-top:8px}
[hidden]{display:none!important}
.reviewer input:disabled+*,.reviewer label:has(input:disabled){opacity:.75}
</style></head><body><main>
<h1>Blind review</h1>
<p class="intro muted">Pack <code>${pack.pack}</code> · ${cases.length} cases in random order. Names, versions and order are hidden. For each image, say what stands out, what you expect to happen next, and drag over the detail that supports your answer. "Cannot tell" and "Neither" are real answers: use them when they are true.</p>
<section class="card reviewer" aria-label="Reviewer">
<strong>Reviewer</strong>
<label><input type="radio" name="kind" value="person"> Person</label>
<label><input type="radio" name="kind" value="model"> Model</label>
<label>Label <input type="text" id="label" placeholder="initials or model name" autocomplete="off"></label>
<button id="start" type="button" class="primary">Start review</button>
</section>
<p id="hint" class="muted">Choose person or model, give a label, then start. Answers are kept in this browser under that reviewer only: the next reviewer starts empty, and you get yours back by starting with the same kind and label.</p>
<div id="cases"></div>
<details class="card" id="jsonbox"><summary>Answers as JSON (to copy if saving a file is not possible here)</summary><textarea id="json" readonly></textarea></details>
</main>
<div class="bar"><div class="bar-in"><span id="progress" class="grow"></span><span id="status" role="status"></span>
<button id="new" type="button" hidden>Start a new review</button><button id="copy" type="button">Copy JSON</button><button id="save" type="button" class="primary">Save answers file</button></div></div>
<script type="application/json" id="pack-data">${scriptJson(data)}</script>
<script>
(() => {
  const P = JSON.parse(document.getElementById("pack-data").textContent);
  const ROOT = "blind-review:" + P.pack;
  // Storage can be missing or refused (private windows, some previews): the form then works without a draft.
  const get = (area, k) => { try { return window[area].getItem(k); } catch { return null; } };
  const put = (area, k, v) => { try { window[area].setItem(k, v); } catch {} };
  const del = (area, k) => { try { window[area].removeItem(k); } catch {} };
  const parse = (t) => { try { return JSON.parse(t); } catch { return null; } };
  // The first version of this form kept one draft per pack for everyone using the browser; whose it is cannot be
  // told, so it is dropped unread.
  del("localStorage", ROOT);
  // Drafts are per reviewer (kind and label); the reviewer open in this tab is kept for a reload of the tab only.
  const draftKey = (kind, label) => ROOT + ":draft:" + kind + ":" + label.trim().toLowerCase();
  const ACTIVE = ROOT + ":active";
  const newSession = () => {
    const b = new Uint8Array(8);
    try { crypto.getRandomValues(b); } catch { for (let i = 0; i < b.length; i++) b[i] = Math.floor(Math.random() * 256); }
    return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  };
  const blank = () => ({ verdict: null, standsOut: "", next: "", detail: "", box: null });
  const str = (v) => (typeof v === "string" ? v : "");
  const okBox = (b, c) => !!b && ["x", "y", "w", "h"].every((k) => Number.isInteger(b[k]) && b[k] >= 0) && b.w > 0 && b.h > 0 && b.x + b.w <= c.width && b.y + b.h <= c.height;
  // Only values the scorer accepts come back from a stored draft; anything else starts blank.
  const restore = (d, c) => (d && typeof d === "object" ? {
    verdict: P.verdicts.includes(d.verdict) ? d.verdict : null,
    standsOut: str(d.standsOut), next: str(d.next), detail: str(d.detail),
    box: okBox(d.box, c) ? { x: d.box.x, y: d.box.y, w: d.box.w, h: d.box.h } : null,
  } : blank());
  let state = null; // { kind, label, session, saved, answers } while a review is open
  const el = (tag, attrs = {}, kids = []) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) k === "text" ? (e.textContent = v) : e.setAttribute(k, v);
    for (const k of kids) e.append(k);
    return e;
  };
  const byId = (id) => document.getElementById(id);
  const doc = () => ({
    tool: "blind-review", kind: "answers", version: 1, pack: P.pack,
    reviewer: { kind: state.kind, label: state.label },
    session: state.session, saved: state.saved,
    answers: P.cases.map((c) => ({ case: c.id, ...state.answers[c.id] })),
  });
  const status = (msg, cls = "") => { const s = byId("status"); s.textContent = msg; s.className = cls; };
  const refresh = () => {
    if (!state) return;
    const done = P.cases.filter((c) => state.answers[c.id].verdict).length;
    byId("progress").textContent = done + " of " + P.cases.length + " verdicts";
    byId("json").value = JSON.stringify(doc(), null, 2);
    put("localStorage", draftKey(state.kind, state.label), JSON.stringify(state));
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const root = byId("cases");
  const renderCase = (c, i) => {
    const a = state.answers[c.id];
    const img = el("img", { src: c.src, width: String(c.width), height: String(c.height), alt: "Case " + (i + 1), draggable: "false" });
    const box = el("div", { class: "box", hidden: "" });
    const frame = el("div", { class: "frame" }, [img, box]);
    const boxText = el("span", { class: "muted" });
    const clear = el("button", { type: "button", text: "Clear region" });
    const drawBox = () => {
      const b = a.box;
      box.hidden = !b;
      clear.hidden = !b;
      boxText.textContent = b ? "Region: x " + b.x + ", y " + b.y + ", " + b.w + "×" + b.h + " px (image pixels)" : "Drag over the image to mark the detail (a click marks a small square).";
      if (b) Object.assign(box.style, { left: (100 * b.x / c.width) + "%", top: (100 * b.y / c.height) + "%", width: (100 * b.w / c.width) + "%", height: (100 * b.h / c.height) + "%" });
    };
    // Pointer position in the image's own pixels, whatever size the page shows it at.
    const native = (ev) => {
      const r = img.getBoundingClientRect();
      return { x: clamp(Math.floor((ev.clientX - r.left) * c.width / r.width), 0, c.width - 1), y: clamp(Math.floor((ev.clientY - r.top) * c.height / r.height), 0, c.height - 1), px: c.width / r.width };
    };
    let start = null;
    const setFrom = (p) => {
      const x = Math.min(start.x, p.x), y = Math.min(start.y, p.y);
      a.box = { x, y, w: Math.abs(p.x - start.x) + 1, h: Math.abs(p.y - start.y) + 1 };
      drawBox();
    };
    frame.addEventListener("pointerdown", (ev) => { ev.preventDefault(); frame.setPointerCapture(ev.pointerId); start = native(ev); setFrom(start); });
    frame.addEventListener("pointermove", (ev) => { if (start) setFrom(native(ev)); });
    frame.addEventListener("pointerup", (ev) => {
      if (!start) return;
      const p = native(ev);
      if (Math.abs(p.x - start.x) < 4 * p.px && Math.abs(p.y - start.y) < 4 * p.px) {
        const s = Math.max(8, Math.round(Math.min(c.width, c.height) * 0.05));
        const x = clamp(start.x - (s >> 1), 0, Math.max(0, c.width - s)), y = clamp(start.y - (s >> 1), 0, Math.max(0, c.height - s));
        a.box = { x, y, w: Math.min(s, c.width), h: Math.min(s, c.height) };
        drawBox();
      }
      start = null;
      refresh();
    });
    clear.addEventListener("click", () => { a.box = null; drawBox(); refresh(); });
    const text = (key, label, hint) => {
      const t = el("textarea", { placeholder: hint });
      t.value = a[key];
      t.addEventListener("input", () => { a[key] = t.value; refresh(); });
      return el("label", { class: "q" }, [el("span", { text: label }), t]);
    };
    const verdicts = el("div", { class: "verdicts" }, P.verdicts.map((v) => {
      const r = el("input", { type: "radio", name: "v-" + c.id, value: v });
      r.checked = a.verdict === v;
      r.addEventListener("change", () => { a.verdict = v; refresh(); });
      return el("label", {}, [r, document.createTextNode(P.labels[v] || v)]);
    }));
    root.append(el("section", { class: "card", "aria-label": "Case " + (i + 1) }, [
      el("div", { class: "case-head" }, [el("h2", { text: "Case " + (i + 1) + " of " + P.cases.length }), el("span", { class: "case-id", text: c.id })]),
      frame,
      el("div", { class: "boxline" }, [boxText, clear]),
      text("standsOut", "What stands out?", "First impression, in a sentence or two"),
      text("next", "What happens next?", "What you expect a person to do or see next"),
      text("detail", "Which detail supports it?", "Describe the detail; mark it on the image above"),
      el("fieldset", {}, [el("legend", { text: "Verdict" }), verdicts]),
    ]));
    drawBox();
  };
  const kinds = [...document.querySelectorAll("input[name=kind]")];
  const label = byId("label");
  const lock = (on) => {
    for (const r of kinds) r.disabled = on;
    label.disabled = on;
    byId("start").hidden = on;
    byId("hint").hidden = on;
    byId("new").hidden = !on;
  };
  const start = (kind, name) => {
    name = name.trim();
    if (!kind) { status("Choose person or model first.", "warn"); return; }
    if (!name) { status("Give a label (initials or model name) first.", "warn"); return; }
    const d = parse(get("localStorage", draftKey(kind, name)));
    const ok = !!d && typeof d === "object" && !!d.answers && typeof d.answers === "object";
    const session = ok && typeof d.session === "string" && /^[0-9a-f]{16}$/.test(d.session) ? d.session : null;
    state = { kind, label: name, session: session ?? newSession(), saved: session && Number.isInteger(d.saved) && d.saved > 0 ? d.saved : 0, answers: {} };
    for (const c of P.cases) state.answers[c.id] = ok ? restore(d.answers[c.id], c) : blank();
    put("sessionStorage", ACTIVE, JSON.stringify({ kind, label: name }));
    for (const r of kinds) r.checked = r.value === kind;
    label.value = name;
    lock(true);
    root.replaceChildren();
    P.cases.forEach(renderCase);
    refresh();
    status(ok ? "Your draft from earlier in this browser is back." : "", ok ? "ok" : "");
  };
  byId("start").addEventListener("click", () => start(kinds.find((r) => r.checked)?.value ?? null, label.value));
  byId("new").addEventListener("click", () => {
    if (!state) return;
    if (!confirm("Start a new review? This removes these answers from this browser; save them first if you have not.")) return;
    del("localStorage", draftKey(state.kind, state.label));
    del("sessionStorage", ACTIVE);
    state = null;
    root.replaceChildren();
    for (const r of kinds) r.checked = false;
    label.value = "";
    byId("json").value = "";
    byId("progress").textContent = "";
    lock(false);
    status("Ready for the next reviewer.", "ok");
  });
  const ready = () => {
    if (state) return true;
    status("Start the review first: choose person or model and give a label.", "warn");
    return false;
  };
  // Each save or copy counts up "saved": when one reviewer hands in several files, the scorer keeps the latest.
  const bump = () => { state.saved += 1; refresh(); };
  const fileName = () => "answers-" + P.pack + "-" + (state.label.replace(/[^A-Za-z0-9._-]+/g, "-").slice(0, 40) || "reviewer") + ".json";
  byId("save").addEventListener("click", () => {
    if (!ready()) return;
    bump();
    const blob = new Blob([JSON.stringify(doc(), null, 2) + "\\n"], { type: "application/json" });
    const link = el("a", { href: URL.createObjectURL(blob), download: fileName() });
    document.body.append(link);
    link.click();
    link.remove();
    status("Saved " + fileName() + " (if no file appeared, use Copy JSON). Saving again replaces it in the score.", "ok");
  });
  byId("copy").addEventListener("click", async () => {
    if (!ready()) return;
    bump();
    byId("jsonbox").open = true;
    try { await navigator.clipboard.writeText(byId("json").value); status("Copied. Paste it into a .json file.", "ok"); }
    catch { byId("json").select(); status("Select all in the box below and copy it.", "warn"); }
  });
  const active = parse(get("sessionStorage", ACTIVE));
  if (active && kinds.some((r) => r.value === active.kind) && typeof active.label === "string") start(active.kind, active.label);
})();
</script>
</body></html>
`;
}
