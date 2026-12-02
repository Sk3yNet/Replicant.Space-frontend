// Desk, phase 2 (to-do 3, Joe 2026-11-25): every table in a desk window sorts by any column (click its heading:
// ascending, descending, off) and filters on any column (the ⌕ in a heading opens a row of boxes under the headings).
// A box takes text (contains, any case), !text (doesn't contain), or >n, <n, =n for numbers. The choice is kept per
// window and table while the page refreshes itself, and for this browser tab. Tables marked class "no-tbl", with
// fewer than three rows, or with cells spanning rows are left alone. Rows spanning all columns (details, group lines)
// move with the row above them.
(() => {
  const ROOT = () => document.getElementById("desk");
  const KEY = "tbl:state";
  const state = (() => { try { return JSON.parse(sessionStorage.getItem(KEY) || "{}") || {}; } catch (e) { return {}; } })();
  const persist = () => { try { sessionStorage.setItem(KEY, JSON.stringify(state)); } catch (e) {} };
  const NUM = /^\s*[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d+)?/;

  function headRow(t) {
    const tr = t.tHead ? t.tHead.rows[t.tHead.rows.length - 1 - (t.tHead.querySelector("tr.tbl-filter") ? 1 : 0)] : t.rows[0];
    return tr && [...tr.cells].every(c => c.tagName === "TH") ? tr : null;
  }
  function bodyRows(t, head) {
    return [...t.rows].filter(r => r !== head && !r.classList.contains("tbl-filter") && r.parentElement !== t.tHead
      && r.parentElement !== t.tFoot
      && r.parentElement.parentElement === t);
  }
  function ncols(head) { return [...head.cells].reduce((n, c) => n + (c.colSpan || 1), 0); }
  function cellAt(r, col) {
    let i = 0;
    for (const c of r.cells) { if (col < i + (c.colSpan || 1)) return c; i += c.colSpan || 1; }
    return null;
  }
  function val(c) {
    if (!c) return "";
    if (c.dataset.sort != null) return c.dataset.sort.trim();
    const box = !c.textContent.trim() && c.querySelector("input,select");
    if (box) return box.type === "checkbox" || box.type === "radio" ? (box.checked ? "1" : "0") : (box.value || "").trim();
    return c.textContent.trim();
  }
  const UNIT = { s: 1, sec: 1, m: 60, min: 60, h: 3600, d: 86400 };
  function num(s) {
    const dur = s.trim().match(/^(\d+(?:\.\d+)?)\s*(s|sec|m|min|h|d)\b(?:\s+(\d+(?:\.\d+)?)\s*(s|sec|m|min|h)\b)?/i);
    if (dur) return parseFloat(dur[1]) * UNIT[dur[2].toLowerCase()] + (dur[3] ? parseFloat(dur[3]) * UNIT[dur[4].toLowerCase()] : 0);
    const m = s.replace("−", "-").match(NUM);
    if (!m || !m[0].trim() || m[0].trim() === "-" || m[0].trim() === "+") return null;
    const n = parseFloat(m[0].replace(/,/g, ""));
    return Number.isFinite(n) ? n : null;
  }
  function eligible(t, head, rows) {
    if (t.classList.contains("no-tbl") || t.closest(".no-tbl") || !head || rows.length < 3) return false;
    return !rows.some(r => [...r.cells].some(c => c.rowSpan > 1));
  }
  function key(t) {
    const w = t.closest(".desk-win");
    const all = w ? [...w.querySelectorAll(".dw-body table")] : [];
    return (w && w.dataset.url || location.pathname) + "#" + (t.id || all.indexOf(t));
  }

  function blocks(t, rows, head) {   // a row plus the full-width rows under it
    const n = ncols(head), out = [];
    for (const r of rows) {
      const full = r.cells.length === 1 && (r.cells[0].colSpan || 1) >= n && n > 1;
      if (full && out.length && out[out.length - 1].r.parentElement === r.parentElement) out[out.length - 1].tail.push(r);
      else out.push({ r, tail: [], full });
    }
    return out;
  }
  function match(v, f) {
    if (!f) return true;
    const s = v.toLowerCase();
    const m = f.match(/^\s*([<>=])\s*(-?[\d.,]+)\s*$/);
    if (m) {
      const n = num(v), x = parseFloat(m[2].replace(/,/g, ""));
      if (n === null) return false;
      return m[1] === ">" ? n > x : m[1] === "<" ? n < x : n === x;
    }
    if (f.startsWith("!")) return !f.slice(1).trim() || !s.includes(f.slice(1).trim().toLowerCase());
    return s.includes(f.trim().toLowerCase());
  }

  function apply(t) {
    const head = headRow(t);
    if (!head) return;
    const st = state[key(t)] || {};
    const rows = bodyRows(t, head);
    const bs = blocks(t, rows, head);
    [...head.cells].forEach((th, i) => {
      th.classList.toggle("tbl-asc", st.col === i && st.dir === 1);
      th.classList.toggle("tbl-desc", st.col === i && st.dir === -1);
    });
    const filters = st.filters || {};
    const active = Object.entries(filters).filter(([, f]) => f && f.trim());
    let shown = 0;
    for (const b of bs) {
      if (b.full) continue;
      const ok = active.every(([c, f]) => match(val(cellAt(b.r, colOf(head, +c))), f));
      b.r.classList.toggle("tbl-hide", !ok);
      b.tail.forEach(x => x.classList.toggle("tbl-hide", !ok));
      if (ok) shown++;
    }
    const fr = t.querySelector("tr.tbl-filter");
    if (fr) {
      fr.hidden = !st.open;
      const cnt = fr.querySelector(".tbl-count");
      if (cnt) cnt.textContent = active.length ? `${shown} of ${bs.filter(b => !b.full).length}` : "";
    }
    if (st.col == null || !st.dir) return;
    const col = colOf(head, st.col);
    const groups = new Map();   // sort within each tbody
    for (const b of bs) { if (!b.full) { const g = b.r.parentElement; if (!groups.has(g)) groups.set(g, []); groups.get(g).push(b); } }
    for (const [g, list] of groups) {
      const keyed = list.map((b, i) => { const v = val(cellAt(b.r, col)); return { b, i, v, n: num(v) }; });
      keyed.sort((a, b) => {
        if (!a.v !== !b.v) return a.v ? -1 : 1;   // empty cells last either way
        let d = (a.n !== null && b.n !== null) ? a.n - b.n : a.v.localeCompare(b.v, undefined, { numeric: true, sensitivity: "base" });
        return (d * st.dir) || a.i - b.i;
      });
      const anchor = list[list.length - 1].tail.length ? list[list.length - 1].tail.slice(-1)[0].nextSibling : list[list.length - 1].r.nextSibling;
      const frag = document.createDocumentFragment();
      keyed.forEach(k => { frag.appendChild(k.b.r); k.b.tail.forEach(x => frag.appendChild(x)); });
      g.insertBefore(frag, anchor && anchor.parentElement === g ? anchor : null);
    }
  }
  function colOf(head, i) {   // heading index -> column position (headings may span columns)
    let c = 0;
    for (let k = 0; k < i; k++) c += head.cells[k].colSpan || 1;
    return c;
  }

  function enhance(t) {
    const head = headRow(t);
    if (!head || !eligible(t, head, bodyRows(t, head))) return false;
    if (t.dataset.tbl) return true;
    t.dataset.tbl = "1";
    t.classList.add("tbl");
    const k = () => key(t);
    [...head.cells].forEach((th, i) => {
      th.classList.add("tbl-th");
      const f = document.createElement("span");
      f.className = "tbl-f";
      f.textContent = "⌕";
      f.title = "Filter this column";
      f.addEventListener("click", e => {
        e.stopPropagation();
        const st = state[k()] = state[k()] || {};
        st.open = !st.open;
        persist(); run(t);
        if (st.open) { const box = t.querySelector(`tr.tbl-filter input[data-i="${i}"]`); if (box) box.focus(); }
      });
      th.appendChild(f);
      th.addEventListener("click", e => {
        if (e.target.closest("a,button,input,select,label,.tbl-f")) return;
        const st = state[k()] = state[k()] || {};
        if (st.col !== i) { st.col = i; st.dir = 1; } else st.dir = st.dir === 1 ? -1 : st.dir === -1 ? 0 : 1;
        persist(); run(t);
      });
    });
    const fr = document.createElement("tr");
    fr.className = "tbl-filter";
    fr.hidden = true;
    [...head.cells].forEach((th, i) => {
      const c = document.createElement("th");
      c.colSpan = th.colSpan || 1;
      const box = document.createElement("input");
      box.type = "search";
      box.dataset.i = i;
      box.placeholder = i === 0 ? "filter…" : "";
      box.title = "text, !text, >n, <n, =n";
      box.autocomplete = "off";
      box.value = ((state[k()] || {}).filters || {})[i] || "";
      box.addEventListener("input", () => {
        const st = state[k()] = state[k()] || {};
        (st.filters = st.filters || {})[i] = box.value;
        persist(); run(t);
      });
      c.appendChild(box);
      if (i === 0) { const n = document.createElement("span"); n.className = "tbl-count muted small"; c.appendChild(n); }
      fr.appendChild(c);
    });
    head.after(fr);
    return true;
  }

  // our own reordering must not wake the observer again
  let obs = null, queued = new Set(), timer = null;
  function run(t) { apply(t); if (obs) obs.takeRecords(); }
  function scan(root) {
    (root.matches && root.matches("table") ? [root] : [...root.querySelectorAll(".dw-body table")]).forEach(t => {
      if (t.closest(".dw-body") && enhance(t)) run(t);
    });
  }
  function flush() {
    timer = null;
    const roots = [...queued]; queued.clear();
    roots.forEach(r => { if (r.isConnected) scan(r); });
  }
  function start() {
    const root = ROOT();
    if (!root) return;
    scan(root);
    obs = new MutationObserver(recs => {
      for (const r of recs) {
        const el = r.target.nodeType === 1 ? r.target : r.target.parentElement;
        const t = el && el.closest("table");
        const w = el && el.closest(".dw-body");
        if (t && t.closest(".dw-body")) queued.add(t);
        else if (w) queued.add(w);
      }
      if (!timer) timer = setTimeout(flush, 30);
    });
    obs.observe(root, { childList: true, subtree: true });
  }
  window.deskTables = { scan, state };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start); else start();
})();
