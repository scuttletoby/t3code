// The answer form of one blind pack: one self-contained HTML page (images embedded) for T3's HTML preview or any
// browser. It holds only what the pack holds: opaque case ids, stripped images and the questions. Answers are kept as
// a draft in the browser while typing and saved as a local JSON file; the page sends nothing anywhere.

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
</style></head><body><main>
<h1>Blind review</h1>
<p class="intro muted">Pack <code>${pack.pack}</code> · ${cases.length} cases in random order. Names, versions and order are hidden. For each image, say what stands out, what you expect to happen next, and drag over the detail that supports your answer. "Cannot tell" and "Neither" are real answers: use them when they are true.</p>
<section class="card reviewer" aria-label="Reviewer">
<strong>Reviewer</strong>
<label><input type="radio" name="kind" value="person"> Person</label>
<label><input type="radio" name="kind" value="model"> Model</label>
<label>Label <input type="text" id="label" placeholder="initials or model name" autocomplete="off"></label>
</section>
<div id="cases"></div>
<details class="card" id="jsonbox"><summary>Answers as JSON (to copy if saving a file is not possible here)</summary><textarea id="json" readonly></textarea></details>
</main>
<div class="bar"><div class="bar-in"><span id="progress" class="grow"></span><span id="status" role="status"></span>
<button id="copy" type="button">Copy JSON</button><button id="save" type="button" class="primary">Save answers file</button></div></div>
<script type="application/json" id="pack-data">${scriptJson(data)}</script>
<script>
(() => {
  const P = JSON.parse(document.getElementById("pack-data").textContent);
  const KEY = "blind-review:" + P.pack;
  const state = { kind: null, label: "", answers: {} };
  for (const c of P.cases) state.answers[c.id] = { verdict: null, standsOut: "", next: "", detail: "", box: null };
  try {
    const d = JSON.parse(localStorage.getItem(KEY) || "null");
    if (d && d.answers) {
      state.kind = d.kind ?? null;
      state.label = d.label ?? "";
      for (const id of Object.keys(state.answers)) if (d.answers[id]) Object.assign(state.answers[id], d.answers[id]);
    }
  } catch {}
  const el = (tag, attrs = {}, kids = []) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) k === "text" ? (e.textContent = v) : e.setAttribute(k, v);
    for (const k of kids) e.append(k);
    return e;
  };
  const doc = () => ({
    tool: "blind-review", kind: "answers", version: 1, pack: P.pack,
    reviewer: { kind: state.kind, label: state.label },
    answers: P.cases.map((c) => ({ case: c.id, ...state.answers[c.id] })),
  });
  const status = (msg, cls = "") => { const s = document.getElementById("status"); s.textContent = msg; s.className = cls; };
  const refresh = () => {
    const done = P.cases.filter((c) => state.answers[c.id].verdict).length;
    document.getElementById("progress").textContent = done + " of " + P.cases.length + " verdicts";
    document.getElementById("json").value = JSON.stringify(doc(), null, 2);
    try { localStorage.setItem(KEY, JSON.stringify(state)); } catch {}
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const root = document.getElementById("cases");
  P.cases.forEach((c, i) => {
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
  });
  for (const r of document.querySelectorAll("input[name=kind]")) {
    r.checked = r.value === state.kind;
    r.addEventListener("change", () => { state.kind = r.value; refresh(); });
  }
  const label = document.getElementById("label");
  label.value = state.label;
  label.addEventListener("input", () => { state.label = label.value; refresh(); });
  const ready = () => { if (!state.kind) { status("Choose person or model first.", "warn"); return false; } return true; };
  document.getElementById("save").addEventListener("click", () => {
    if (!ready()) return;
    const blob = new Blob([JSON.stringify(doc(), null, 2) + "\\n"], { type: "application/json" });
    const link = el("a", { href: URL.createObjectURL(blob), download: "answers-" + P.pack + ".json" });
    document.body.append(link);
    link.click();
    link.remove();
    status("Saved answers-" + P.pack + ".json (if no file appeared, use Copy JSON).", "ok");
  });
  document.getElementById("copy").addEventListener("click", async () => {
    if (!ready()) return;
    document.getElementById("jsonbox").open = true;
    try { await navigator.clipboard.writeText(document.getElementById("json").value); status("Copied. Paste it into a .json file.", "ok"); }
    catch { document.getElementById("json").select(); status("Select all in the box below and copy it.", "warn"); }
  });
  refresh();
})();
</script>
</body></html>
`;
}
