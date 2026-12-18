// view-coverage: the functions that run inside the page (Playwright's page.evaluate serializes each one, so each is
// self-contained: no imports, no shared helpers, only the page's own `window` and `document`).

// Puts the page into a state: scrolled to the last useful position, an input focused, and, when an on-screen
// keyboard is emulated, the focused input moved above it the way a mobile browser does: scrolling (its closest
// scrolling box, then the page), and, for what scrolling cannot reach, panning the shorter visual viewport down
// over the page by up to the keyboard's height (`pan`: the rows above it that leave the screen).
export function prepareState(arg) {
  const doc = document;
  const style = (el) => window.getComputedStyle(el);
  const scrolls = (el) =>
    /(auto|scroll|overlay)/.test(style(el).overflowY) && el.scrollHeight > el.clientHeight;
  const out = { scroll: arg.scroll ?? "top", focus: arg.focus ?? null };
  if (arg.scroll === "end") {
    window.scrollTo(0, doc.documentElement.scrollHeight);
    for (const el of doc.querySelectorAll("*")) if (scrolls(el)) el.scrollTop = el.scrollHeight;
  } else if (arg.scroll && arg.scroll !== "top") {
    const el = doc.querySelector(arg.scroll);
    if (el) el.scrollIntoView({ block: "end" });
    else out.scrollMissing = true;
  }
  if (!arg.focus) return out;
  const input = doc.querySelector(arg.focus);
  if (!input) return { ...out, focusMissing: true };
  input.focus();
  const bottom = window.innerHeight - (arg.keyboard || 0);
  let over = input.getBoundingClientRect().bottom - bottom;
  // The closest scrolling ancestor first, then the window: each takes what it can of the distance.
  for (let el = input.parentElement; el && over > 0.5; el = el.parentElement) {
    if (el === doc.body || el === doc.documentElement || !scrolls(el)) continue;
    const before = el.scrollTop;
    el.scrollTop = before + over;
    over -= el.scrollTop - before;
  }
  if (over > 0.5) {
    const before = window.scrollY;
    window.scrollBy(0, over);
    over -= window.scrollY - before;
  }
  if (over > 0.5) out.pan = Math.round(Math.min(over, arg.keyboard || 0));
  out.focusBottom = Math.round(input.getBoundingClientRect().bottom);
  return out;
}

// What share of each target a person can see now, and what hides the rest. Points on a grid over the target's box
// are each judged once: off the screen, under the emulated keyboard, outside a clipping ancestor, or hit-tested
// (the element on top there, named by the outermost ancestor that does not hold the target).
export function measureTargets(arg) {
  const doc = document;
  const style = (el) => window.getComputedStyle(el);
  const vw = window.innerWidth;
  const vh = window.innerHeight;
  const kb = arg.keyboard || 0;
  const pan = arg.pan || 0;
  const round = (n) => Math.round(n * 1000) / 1000;
  const box = (r) => ({
    x: Math.round(r.left),
    y: Math.round(r.top),
    width: Math.round(r.width),
    height: Math.round(r.height),
  });
  const describe = (el) => {
    if (!el) return "nothing";
    let s = el.tagName.toLowerCase();
    if (el === doc.body || el === doc.documentElement) return s;
    if (el.id) s += `#${el.id}`;
    const cls = typeof el.className === "string" ? el.className.trim().split(/\s+/) : [];
    for (const c of cls.filter(Boolean).slice(0, 2)) s += `.${c.slice(0, 32)}`;
    const testId = el.getAttribute("data-testid");
    const label = el.getAttribute("aria-label");
    if (testId) s += `[data-testid="${testId.slice(0, 40)}"]`;
    else if (label) s += `[aria-label="${label.slice(0, 40)}"]`;
    return s;
  };
  const results = [];
  for (const t of arg.targets) {
    const found = doc.querySelectorAll(t.selector);
    const res = { name: t.name, selector: t.selector, matches: found.length };
    results.push(res);
    if (found.length === 0) {
      Object.assign(res, { status: "missing", visible: null, covers: [] });
      continue;
    }
    const el = found[0];
    const r = el.getBoundingClientRect();
    res.rect = box(r);
    let hidden = null;
    if (r.width < 1 || r.height < 1) hidden = "not rendered (no size)";
    else if (style(el).visibility === "hidden") hidden = "visibility: hidden";
    else {
      for (let a = el; a && a.nodeType === 1; a = a.parentElement) {
        if (Number(style(a).opacity) === 0) hidden = `transparent (opacity 0 on ${describe(a)})`;
      }
    }
    if (hidden) {
      Object.assign(res, { status: "hidden", visible: 0, covers: [{ by: hidden, share: 1 }] });
      continue;
    }
    const clips = [];
    for (
      let a = el.parentElement;
      a && a !== doc.body && a !== doc.documentElement;
      a = a.parentElement
    ) {
      const s = style(a);
      if (s.overflowX !== "visible" || s.overflowY !== "visible") clips.push(a);
    }
    const clipRects = clips.map((a) => a.getBoundingClientRect());
    const cols = Math.min(arg.grid, Math.max(2, Math.ceil(r.width / 24)));
    const rows = Math.min(arg.grid, Math.max(2, Math.ceil(r.height / 24)));
    const counts = new Map();
    const coverRects = new Map();
    let seen = 0;
    for (let i = 0; i < rows; i++) {
      for (let j = 0; j < cols; j++) {
        const x = r.left + ((j + 0.5) * r.width) / cols;
        const y = r.top + ((i + 0.5) * r.height) / rows;
        let by = null;
        if (y < pan) by = "off-screen (above)";
        else if (y >= vh) by = "off-screen (below)";
        else if (x < 0) by = "off-screen (left)";
        else if (x >= vw) by = "off-screen (right)";
        else if (kb > 0 && y >= vh - kb + pan) by = "on-screen keyboard";
        else {
          const k = clipRects.findIndex(
            (c) => x < c.left || x >= c.right || y < c.top || y >= c.bottom,
          );
          if (k >= 0) by = `outside ${describe(clips[k])} (scrolled or clipped)`;
          else {
            const hit = doc.elementFromPoint(x, y);
            // The target itself, a child of it, or an ancestor (a target that takes no pointer events) is seen.
            if (hit && !(hit === el || el.contains(hit) || hit.contains(el))) {
              let cover = hit;
              while (cover.parentElement && !cover.parentElement.contains(el))
                cover = cover.parentElement;
              by = describe(cover);
              if (!coverRects.has(by)) coverRects.set(by, box(cover.getBoundingClientRect()));
            } else if (!hit) by = "nothing (outside the page)";
          }
        }
        if (by === null) seen++;
        else counts.set(by, (counts.get(by) || 0) + 1);
      }
    }
    const total = rows * cols;
    res.samples = total;
    res.visible = round(seen / total);
    res.status = seen === total ? "visible" : seen === 0 ? "hidden" : "partly";
    res.covers = [...counts.entries()]
      .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1))
      .map(([by, n]) => ({
        by,
        share: round(n / total),
        ...(coverRects.has(by) && { rect: coverRects.get(by) }),
      }));
  }
  return { viewport: { width: vw, height: vh }, keyboard: kb, targets: results };
}

// Draws the findings onto the page for the capture: each target's box (green when fully seen, red otherwise) with
// its name and share, each covering element dashed, and the emulated keyboard. Nothing it adds takes pointer events.
export function markTargets(arg) {
  const doc = document;
  // Reset even important page rules on the host. Page selectors cannot reach the marks inside it.
  const host = doc.createElement("div");
  host.setAttribute("data-view-coverage", "marks");
  host.style.cssText =
    "all:initial!important;position:fixed!important;inset:0!important;pointer-events:none!important;z-index:2147483647!important;direction:ltr!important;font:600 12px/16px system-ui,sans-serif!important";
  const layer = host.attachShadow({ mode: "closed" });
  const add = (css, text) => {
    const d = doc.createElement("div");
    d.style.cssText = `position:absolute;box-sizing:border-box;${css}`;
    if (text) d.textContent = text;
    return layer.appendChild(d);
  };
  const labels = [];
  const label = (r, text, bg) => {
    const el = add(
      `left:0;top:0;width:max-content;max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;padding:1px 5px;border-radius:3px;color:#fff;background:${bg}`,
      text.length > 48 ? `${text.slice(0, 47)}…` : text,
    );
    labels.push({ el, r });
  };
  const pan = arg.pan || 0;
  if (pan > 0) {
    add(
      `left:0;right:0;top:0;height:${pan}px;background:rgba(52,56,64,.55);color:#fff;display:flex;align-items:flex-end;justify-content:center`,
      "panned off the screen (keyboard open)",
    );
  }
  if (arg.keyboard > 0) {
    add(
      `left:0;right:0;bottom:0;height:${arg.keyboard - pan}px;background:rgba(52,56,64,.9);color:#e6e8eb;display:flex;align-items:center;justify-content:center`,
      "on-screen keyboard (emulated)",
    );
  }
  const drawn = new Set();
  for (const t of arg.targets) {
    for (const c of t.covers) {
      if (!c.rect || drawn.has(c.by)) continue;
      drawn.add(c.by);
      const r = c.rect;
      add(
        `left:${r.x}px;top:${r.y}px;width:${r.width}px;height:${r.height}px;border:2px dashed #b35900`,
      );
      label(r, `covers: ${c.by}`, "#b35900");
    }
  }
  for (const t of arg.targets) {
    if (!t.rect) continue;
    const ok = t.visible === 1;
    const color = ok ? "#1a7f37" : "#c62828";
    const r = t.rect;
    add(
      `left:${r.x}px;top:${r.y}px;width:${r.width}px;height:${r.height}px;border:2px solid ${color}`,
    );
    label(r, `${t.name} ${Math.round(t.visible * 100)}%`, color);
  }
  doc.body.appendChild(host);
  // Measure together after mounting. Search below the preferred row, then back up from it.
  const boxes = labels.map(({ el }) => el.getBoundingClientRect());
  const placed = [];
  for (const [i, { el, r }] of labels.entries()) {
    const { width, height } = boxes[i];
    if (!height) continue;
    const left = Math.max(0, Math.min(r.x, window.innerWidth - width));
    const right = left + width;
    const last = window.innerHeight - height;
    const start = Math.max(0, Math.min(r.y >= height ? r.y - height : r.y + 2, last));
    const free = (y) =>
      !placed.some((p) => left < p.right && p.left < right && y < p.bottom && p.top < y + height);
    let top = start;
    while (top <= last && !free(top)) top += height;
    if (top > last) {
      top = start - height;
      while (top >= 0 && !free(top)) top -= height;
    }
    if (top < 0 || top > last) {
      el.style.display = "none";
      continue;
    }
    el.style.left = `${left}px`;
    el.style.top = `${top}px`;
    placed.push({ left, right, top, bottom: top + height });
  }
  return layer.childNodes.length;
}

// The selectors this page's browser cannot parse (each would throw a SyntaxError where it is used).
export function badSelectors(selectors) {
  return selectors.filter((sel) => {
    try {
      document.querySelectorAll(sel);
      return false;
    } catch {
      return true;
    }
  });
}

// What the page is made of now (its markup and readable style rules): equal text means a capture can be reused.
export function pageText() {
  let css = "";
  for (const sheet of document.styleSheets) {
    try {
      for (const rule of sheet.cssRules) css += rule.cssText;
    } catch {
      css += `@import ${sheet.href};`;
    }
  }
  return `${document.documentElement.outerHTML}\n${css}`;
}
