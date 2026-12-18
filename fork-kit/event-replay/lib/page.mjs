// The self-contained replay page: footage (video or frame strip) with a real-speed player, event lanes, dropped-frame
// and quiet bands on the footage clock, and the event list. Everything it shows comes from the report.

const esc = (s) =>
  String(s).replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
const secs = (n) => `${n.toFixed(2)} s`;

const STATUS_TEXT = {
  "on-video": "on video",
  uncertain: "uncertain",
  "dropped-frames": "in dropped frames",
  "not-on-video": "not on video",
  unaligned: "not aligned",
};

function clockLine(c) {
  if (c.clock === "footage" && c.marks === 0) return "";
  if (c.offset === null) {
    return `<li class="clock weak"><b>${esc(c.clock)}</b> no sync mark: its events are not placed on the footage</li>`;
  }
  const sign = c.offset >= 0 ? "+" : "−";
  return (
    `<li class="clock ${c.strength === "weak" ? "weak" : "strong"}"><b>${esc(c.clock)}</b> ` +
    `offset ${sign}${Math.abs(c.offset).toFixed(3)} s ± ${c.uncertainty.toFixed(3)} s · ` +
    `${c.marks} sync mark${c.marks === 1 ? "" : "s"} · ${esc(c.strength)}</li>`
  );
}

export function renderPage(report, media) {
  const f = report.footage;
  const events = report.events;
  const lanes = [...new Set(events.map((e) => `${e.source} · ${e.clock}`))];
  const data = {
    media,
    start: f.start,
    end: f.end,
    known: f.frames > 0,
    dropped: f.dropped,
    quiet: report.quiet,
    lanes,
    events: events.map((e) => ({
      id: e.id,
      at: e.at,
      u: e.uncertainty,
      status: e.status,
      lane: lanes.indexOf(`${e.source} · ${e.clock}`),
      label: e.label,
    })),
  };
  const json = JSON.stringify(data).replace(/</g, "\\u003c");
  const counts = Object.entries(report.counts)
    .filter(([, n]) => n > 0)
    .map(([s, n]) => `<span class="chip ${s}">${n} ${STATUS_TEXT[s]}</span>`)
    .join(" ");
  const footageLine =
    `${f.kind === "video" ? "Video" : "Frame strip"} · ${f.frames ? `${f.frames} frames, ${secs(f.start)}–${secs(f.end)}` : "frame times unknown"}` +
    (f.dropped.length
      ? ` · <span class="warn">${f.dropped.reduce((a, g) => a + g.missing, 0)} dropped frames in ${f.dropped.length} gap${f.dropped.length === 1 ? "" : "s"}</span>`
      : "") +
    (report.quiet.length
      ? ` · ${report.quiet.length} quiet stretch${report.quiet.length === 1 ? "" : "es"} (≥ ${report.quietSeconds} s without events)`
      : "");
  const clocks = report.clocks.map(clockLine).join("");
  const rows = events
    .map(
      (e, i) =>
        `<tr id="ev-${i}" class="${e.status}" data-i="${i}"><td class="num">${e.at === null ? "—" : e.status === "not-on-video" ? secs(e.at) : `<button class="seek" type="button" data-i="${i}" aria-label="show ${esc(e.label)} at ${secs(e.at)} in the player">${secs(e.at)}</button>`}` +
        `${e.uncertainty ? `<span class="pm"> ± ${e.uncertainty.toFixed(2)}</span>` : ""}</td>` +
        `<td class="src">${esc(e.source)} <span class="muted">· ${esc(e.clock)}</span></td><td class="kind"><code>${esc(e.kind)}</code></td>` +
        `<td class="lab">${esc(e.label)}${e.subject ? ` <span class="muted">${esc(e.subject)}${e.target ? ` → ${esc(e.target)}` : ""}</span>` : ""}</td>` +
        `<td class="st"><span class="chip ${e.status}">${STATUS_TEXT[e.status]}</span>${e.reason ? `<div class="muted small why">${esc(e.reason)}</div>` : ""}</td></tr>`,
    )
    .join("\n");
  const player =
    media.kind === "video"
      ? `<video id="video" src="${esc(media.src)}" preload="auto" playsinline muted></video>${media.note ? `<p class="warn small">${esc(media.note)}</p>` : ""}`
      : media.frames.length
        ? `<img id="frame" alt="footage frame" src="${media.frames[0].src}">`
        : `<div class="noframes">No frames in the footage.</div>`;
  const empty = events.length
    ? ""
    : `<p class="empty">No events in the event files. The footage is shown on its own; every stretch of it is quiet.</p>`;

  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(report.title)}</title>
<style>
:root{--bg:#f7f7f5;--panel:#fff;--fg:#1b1b1b;--muted:#6b6b6b;--line:#dcdcd8;--track:#efefec;--accent:#2563eb;
--ok:#15803d;--warn:#b45309;--bad:#b91c1c;--off:#8a8a8a;--quiet:rgba(37,99,235,.07);--drop:#b91c1c}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){--bg:#141414;--panel:#1c1c1c;--fg:#e9e9e6;--muted:#a3a3a0;--line:#333;
--track:#242424;--accent:#60a5fa;--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--off:#8f8f8f;--quiet:rgba(96,165,250,.10);--drop:#f87171}}
:root[data-theme="dark"]{--bg:#141414;--panel:#1c1c1c;--fg:#e9e9e6;--muted:#a3a3a0;--line:#333;--track:#242424;--accent:#60a5fa;
--ok:#4ade80;--warn:#fbbf24;--bad:#f87171;--off:#8f8f8f;--quiet:rgba(96,165,250,.10);--drop:#f87171}
*{box-sizing:border-box}
body{margin:0;padding:16px;background:var(--bg);color:var(--fg);font:14px/1.45 system-ui,-apple-system,sans-serif}
main{max-width:1100px;margin:0 auto}
h1{font-size:18px;margin:0 0 2px}h2{font-size:14px;margin:20px 0 8px}
.muted{color:var(--muted)}.small{font-size:12px}.warn{color:var(--warn)}
.sub{color:var(--muted);margin:0 0 8px}
ul.clocks{list-style:none;padding:0;margin:0 0 12px;display:flex;flex-wrap:wrap;gap:6px}
.clock{font-size:12px;padding:3px 8px;border-radius:6px;border:1px solid var(--line);background:var(--panel)}
.clock.weak{border-color:var(--warn);color:var(--warn)}
.empty{padding:12px 14px;border:1px dashed var(--line);border-radius:8px;background:var(--panel);font-weight:600}
.stage{background:#000;border-radius:8px;overflow:hidden;display:flex;justify-content:center;align-items:center;min-height:120px}
.stage video,.stage img{display:block;max-width:100%;max-height:min(480px,42vh);image-rendering:auto}
#player{scroll-margin-top:8px}
.selbar{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin:0 0 10px;padding:6px 10px;border:1px solid var(--line);border-left:3px solid var(--accent);border-radius:6px;background:var(--panel);font-size:13px}
.selbar[hidden]{display:none}
.selbar .lbl{overflow-wrap:anywhere;font-weight:600}
.selbar a{color:var(--accent)}
.noframes{color:#bbb;padding:40px}
.controls{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:10px 0}
button{font:inherit;color:inherit;background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:4px 10px;cursor:pointer}
button:hover{border-color:var(--accent)}button:focus-visible,.timeline:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
#play{min-width:72px;font-weight:600}
.time{font-variant-numeric:tabular-nums}
select{font:inherit;color:inherit;background:var(--panel);border:1px solid var(--line);border-radius:6px;padding:3px 6px}
.timeline{position:relative;background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:6px 0 8px;user-select:none;touch-action:none;cursor:pointer}
.row{display:grid;grid-template-columns:minmax(90px,170px) 1fr;align-items:center;min-height:26px}
.row .name{font-size:12px;line-height:1.2;color:var(--muted);padding:2px 8px;overflow-wrap:anywhere}
.track{position:relative;height:22px;margin-right:10px;background:var(--track);border-radius:4px}
.ruler .track{background:none;height:18px}
.tick{position:absolute;top:0;font-size:10px;color:var(--muted);transform:translateX(-50%);font-variant-numeric:tabular-nums}
.tick::before{content:"";position:absolute;left:50%;top:13px;height:5px;border-left:1px solid var(--line)}
.band{position:absolute;top:0;bottom:0;pointer-events:none}
.band.quiet{background:var(--quiet)}
.band.drop{background:repeating-linear-gradient(45deg,transparent 0 4px,color-mix(in srgb,var(--drop) 35%,transparent) 4px 7px)}
.bands .track{height:14px;background:none}
.bands .band{border-radius:3px;font-size:10px;color:var(--muted);overflow:hidden;white-space:nowrap;padding-left:3px;line-height:14px}
.mark{position:absolute;top:3px;width:10px;height:16px;margin-left:-5px;padding:0;border-radius:3px;border:0;background:var(--ok)}
.mark.uncertain{background:var(--warn)}.mark.dropped-frames{background:var(--bad)}
.mark .err{position:absolute;top:7px;height:2px;background:currentColor;opacity:.5}
.mark.sel{outline:2px solid var(--fg);outline-offset:1px}.mark.now{transform:scaleY(1.25)}
.playhead{position:absolute;top:0;bottom:0;width:2px;background:var(--accent);pointer-events:none}
.legend{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0 0}
.chip{display:inline-block;font-size:11px;font-weight:600;padding:1px 7px;border-radius:10px;border:1px solid currentColor;white-space:nowrap}
.chip.on-video{color:var(--ok)}.chip.uncertain{color:var(--warn)}.chip.dropped-frames{color:var(--bad)}
.chip.not-on-video,.chip.unaligned{color:var(--off)}.chip.unaligned{border-style:dashed}
.chip.quietk{color:var(--accent)}
.tablewrap{overflow-x:auto}
table{border-collapse:collapse;width:100%;background:var(--panel);border:1px solid var(--line);border-radius:8px;font-size:13px}
th,td{text-align:left;padding:5px 8px;border-bottom:1px solid var(--line);vertical-align:top}
td.lab{overflow-wrap:anywhere}
th{font-size:12px;color:var(--muted);font-weight:600}
td.num{white-space:nowrap;font-variant-numeric:tabular-nums}
tr.sel td{background:color-mix(in srgb,var(--accent) 10%,transparent)}
tr.not-on-video td,tr.unaligned td{color:var(--muted)}
.seek{padding:1px 6px;font-variant-numeric:tabular-nums}
.pm{font-size:11px;color:var(--muted)}
code{font-size:12px}
@media (max-width:600px){body{padding:16px}.row{grid-template-columns:84px 1fr}.row .name{font-size:11px}
table,tbody{display:block;border:0;background:none}thead{display:none}
tr{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 8px;margin:0 0 8px;padding:6px 8px;background:var(--panel);border:1px solid var(--line);border-radius:8px}
td{border:0;padding:0}td.num{order:0}td.st{order:1;display:contents}td.st .chip{order:1}td.lab{order:2;flex-basis:100%;font-weight:600}
td.src{order:3}td.kind{order:4}td.st .why{order:5;flex-basis:100%}tr.sel{outline:2px solid var(--accent)}}
</style></head><body><main>
<h1>${esc(report.title)}</h1>
<p class="sub">${footageLine}</p>
${clocks ? `<ul class="clocks">${clocks}</ul>` : ""}
${empty}
<div id="player"><div class="stage">${player}</div>
<div class="controls">
<button id="play" type="button">Play</button>
<span class="time"><span id="now">0.00</span> / <span id="end">0.00</span> s</span>
<label class="muted small">Speed <select id="speed"><option value="0.25">0.25×</option><option value="0.5">0.5×</option><option value="1" selected>1× (real)</option><option value="2">2×</option></select></label>
<span class="muted small">Click or drag the timeline to seek; ← → step 1 s and Space plays when it has focus; Enter on a marker selects it.</span>
</div>
<div class="selbar" id="selbar" hidden aria-live="polite"><span class="muted">Selected</span> <span class="time" id="seltime"></span> <span class="lbl" id="sellabel"></span> <span id="selstatus"></span> <a href="#" id="selrow">Show in the list ↓</a></div>
<div class="timeline" id="timeline" tabindex="0" role="slider" aria-label="footage time" aria-valuemin="${f.start}" aria-valuemax="${f.end}">
<div class="row ruler"><div class="name"></div><div class="track" id="ruler"></div></div>
<div class="row bands"><div class="name">gaps</div><div class="track" id="bands"></div></div>
<div id="lanes"></div>
<div class="playhead" id="playhead"></div>
</div>
</div>
<div class="legend"><span class="chip on-video">on video</span><span class="chip uncertain">uncertain</span><span class="chip dropped-frames">in dropped frames</span><span class="chip quietk">quiet</span>
<span class="muted small">Times are when an event was logged, mapped onto the footage; on video does not mean anyone saw it.</span></div>
${counts ? `<h2>Events ${counts}</h2>` : "<h2>Events</h2>"}
<div class="tablewrap"><table><thead><tr><th>Footage time</th><th>Source</th><th>Kind</th><th>Label</th><th>Status</th></tr></thead>
<tbody>${rows || `<tr><td colspan="5" class="muted">No events.</td></tr>`}</tbody></table></div>
</main>
<script type="application/json" id="data">${json}</script>
<script>
(() => {
  const D = JSON.parse(document.getElementById("data").textContent);
  const $ = (id) => document.getElementById(id);
  const video = $("video"), img = $("frame");
  let start = D.start, end = D.end;
  if (!D.known) { const ats = D.events.filter((e) => e.at !== null).map((e) => e.at); start = 0; end = Math.max(1, ...ats.map((a) => a + 1)); }
  let cur = start, playing = false, t0 = 0, c0 = 0, speed = 1, sel = -1;
  const x = (t) => (100 * (t - start)) / Math.max(1e-9, end - start);
  const timeline = $("timeline"), playhead = $("playhead");
  function build() {
    $("end").textContent = end.toFixed(2);
    const ruler = $("ruler"); ruler.innerHTML = "";
    const span = end - start, steps = [0.1, 0.25, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600];
    const step = steps.find((s) => span / s <= 10) || 1200;
    for (let t = Math.ceil(start / step) * step; t <= end + 1e-9; t += step) {
      const d = document.createElement("div"); d.className = "tick"; d.style.left = x(t) + "%";
      d.textContent = (step < 1 ? t.toFixed(2) : t.toFixed(0)) + "s"; ruler.appendChild(d);
    }
    const bands = $("bands"); bands.innerHTML = "";
    for (const q of D.quiet) { const b = document.createElement("div"); b.className = "band quiet"; b.style.left = x(q.from) + "%"; b.style.width = (x(q.to) - x(q.from)) + "%"; b.textContent = "quiet " + (q.to - q.from).toFixed(1) + " s"; b.title = "no events for " + (q.to - q.from).toFixed(1) + " s"; bands.appendChild(b); }
    for (const g of D.dropped) { const b = document.createElement("div"); b.className = "band drop"; b.style.left = x(g.from) + "%"; b.style.width = Math.max(0.3, x(g.to) - x(g.from)) + "%"; b.title = g.missing + " dropped frames"; bands.appendChild(b); }
    const lanes = $("lanes"); lanes.innerHTML = "";
    D.lanes.forEach((name, li) => {
      const row = document.createElement("div"); row.className = "row";
      row.innerHTML = '<div class="name"></div><div class="track"></div>';
      row.firstChild.textContent = name; row.firstChild.title = name;
      const track = row.lastChild;
      for (const q of D.quiet) { const b = document.createElement("div"); b.className = "band quiet"; b.style.left = x(q.from) + "%"; b.style.width = (x(q.to) - x(q.from)) + "%"; track.appendChild(b); }
      D.events.forEach((e, i) => {
        if (e.lane !== li || e.at === null || e.status === "not-on-video") return;
        const m = document.createElement("button"); m.type = "button"; m.className = "mark " + e.status; m.dataset.i = i;
        m.style.left = x(e.at) + "%";
        const row = $("ev-" + i); m.title = row ? row.innerText.replace(/\\s+/g, " ").trim() : e.id;
        m.setAttribute("aria-label", m.title);
        track.appendChild(m);
      });
      lanes.appendChild(row);
    });
  }
  function frameAt(t) {
    const fr = D.media.frames; let lo = 0, hi = fr.length - 1;
    while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (fr[mid].t <= t) lo = mid; else hi = mid - 1; }
    return fr[lo];
  }
  function show(t) {
    cur = Math.min(end, Math.max(start, t));
    $("now").textContent = cur.toFixed(2);
    timeline.setAttribute("aria-valuenow", cur.toFixed(2));
    const track = $("ruler").getBoundingClientRect(), box = timeline.getBoundingClientRect();
    playhead.style.left = (track.left - box.left + (track.width * x(cur)) / 100 - 1) + "px";
    if (img && D.media.frames.length) { const f = frameAt(cur); if (img.dataset.t !== String(f.t)) { img.src = f.src; img.dataset.t = String(f.t); } }
    document.querySelectorAll(".mark").forEach((m) => { const e = D.events[m.dataset.i]; m.classList.toggle("now", Math.abs(e.at - cur) <= Math.max(0.15, e.u || 0)); });
  }
  function seek(t) { show(t); if (video) video.currentTime = cur; if (playing) { t0 = performance.now(); c0 = cur; } }
  function tick() {
    if (!playing) return;
    if (video) show(video.currentTime); else show(c0 + ((performance.now() - t0) / 1000) * speed);
    if (cur >= end || (video && video.ended)) { stop(); return; }
    requestAnimationFrame(tick);
  }
  function play() { if (cur >= end) seek(start); playing = true; $("play").textContent = "Pause"; t0 = performance.now(); c0 = cur; if (video) { video.playbackRate = speed; video.play(); } requestAnimationFrame(tick); }
  function stop() { playing = false; $("play").textContent = "Play"; if (video) video.pause(); }
  const smooth = () => (window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");
  // Selecting keeps the footage in sight: from the list the player comes back into view, and the bar under it names
  // the selected event with a link back to its row; from a marker the page stays where it is.
  function select(i, fromList) {
    document.querySelectorAll(".sel").forEach((n) => n.classList.remove("sel"));
    sel = i; const row = $("ev-" + i); if (row) row.classList.add("sel");
    const m = document.querySelector('.mark[data-i="' + i + '"]'); if (m) m.classList.add("sel");
    const e = D.events[i]; if (e.at !== null) seek(e.at);
    $("seltime").textContent = e.at === null ? "" : e.at.toFixed(2) + " s";
    $("sellabel").textContent = e.label;
    const chip = row && row.querySelector(".chip"); $("selstatus").innerHTML = chip ? chip.outerHTML : "";
    $("selrow").href = "#ev-" + i; $("selbar").hidden = false;
    if (fromList) $("player").scrollIntoView({ block: "start", behavior: smooth() });
  }
  $("selrow").addEventListener("click", (ev) => {
    ev.preventDefault(); const row = $("ev-" + sel); if (!row) return;
    row.scrollIntoView({ block: "center", behavior: smooth() });
    const b = row.querySelector("button.seek"); if (b) b.focus({ preventScroll: true });
  });
  $("play").onclick = () => (playing ? stop() : play());
  $("speed").onchange = (ev) => { speed = Number(ev.target.value); if (video) video.playbackRate = speed; if (playing) { t0 = performance.now(); c0 = cur; } };
  const fromPointer = (ev) => { const r = $("ruler").getBoundingClientRect(); return start + ((ev.clientX - r.left) / r.width) * (end - start); };
  let dragging = false;
  timeline.addEventListener("pointerdown", (ev) => {
    if (ev.target.closest(".mark")) return; // a marker is a button: its click selects it
    dragging = true; timeline.setPointerCapture(ev.pointerId); seek(fromPointer(ev));
  });
  timeline.addEventListener("pointermove", (ev) => { if (dragging) seek(fromPointer(ev)); });
  timeline.addEventListener("pointerup", () => { dragging = false; });
  timeline.addEventListener("click", (ev) => { const m = ev.target.closest(".mark"); if (m) select(Number(m.dataset.i), false); });
  timeline.addEventListener("keydown", (ev) => {
    if (ev.target.closest(".mark") && (ev.key === "Enter" || ev.key === " ")) return; // a marker's own click
    if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") { ev.preventDefault(); seek(cur + (ev.key === "ArrowLeft" ? -1 : 1)); }
    else if (ev.key === " ") { ev.preventDefault(); playing ? stop() : play(); }
  });
  document.querySelectorAll("button.seek").forEach((b) => (b.onclick = () => select(Number(b.dataset.i), true)));
  if (video) video.addEventListener("loadedmetadata", () => { if (!D.known && Number.isFinite(video.duration)) { end = Math.max(end, video.duration); build(); show(cur); } });
  window.addEventListener("resize", () => show(cur));
  build(); show(start);
})();
</script>
</body></html>
`;
}
