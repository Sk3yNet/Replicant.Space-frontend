// Desk, phase 3 (to-do 4, Joe 2026-11-25): drag devices onto a fleet. Pick up a device row (a table row with a device
// code, or any link to a device page) in one window and drop it on a fleet card (Fleet details, data-drop-fleet) or a link to a fleet
// in another. Ticked rows of the Device list go together. A Confirm card names what moves where; there is no undo.
// Moving sends the same membership change as the fleet card's Add (it drops the old fleet:, home:, to: and spare tags).
(() => {
  const DEV = /^\/devices\/([0-9A-Fa-f]{6,})\/?$/;
  const MOVE_PX = 6;
  let drag = null, ghost = null, over = null, swallowClick = false;

  function sourceOf(el) {
    if (!el || !el.closest || !el.closest(".dw-body")) return null;
    if (el.closest("input,select,textarea,button,label,.tbl-f,summary")) return null;
    const a = el.closest("a[href]");
    if (a) {
      const m = new URL(a.getAttribute("href"), location.href).pathname.match(DEV);
      if (m) return { el: a, codes: [m[1].toUpperCase()] };
    }
    const tr = el.closest("tr[data-code]");
    if (!tr) return null;
    const table = tr.closest("table");
    const box = tr.querySelector(".bulk-pick");
    if (box && box.checked && table) {   // the Device list's ticked rows go together
      const codes = [...table.querySelectorAll("tr[data-code]")].filter(r => { const b = r.querySelector(".bulk-pick"); return b && b.checked && !r.hidden; })
        .map(r => r.dataset.code);
      return { el: tr, codes };
    }
    return { el: tr, codes: [tr.dataset.code] };
  }
  function targetAt(x, y) {
    const el = document.elementFromPoint(x, y);
    if (!el || !el.closest) return null;
    const card = el.closest("[data-drop-fleet]");   // a fleet's card (Fleet details)
    if (card && card.closest(".dw-body")) {
      const fid = card.dataset.dropFleet;
      return { el: card, fid, name: card.dataset.fleetName || fid };
    }
    const a = el.closest('a[href*="/fleets/details?fleet="]');
    if (a && a.closest(".desk-win")) {
      const fid = new URL(a.getAttribute("href"), location.href).searchParams.get("fleet");
      if (fid) return { el: a, fid, name: a.textContent.trim() || fid };
    }
    return null;
  }
  function mark(t) {
    if (over && (!t || over.el !== t.el)) over.el.classList.remove("dd-over");
    over = t;
    if (over) over.el.classList.add("dd-over");
  }
  function end() {
    if (ghost) ghost.remove();
    ghost = null;
    mark(null);
    document.documentElement.classList.remove("dd-dragging");
    drag = null;
  }

  document.addEventListener("pointerdown", e => {
    if (e.button !== 0 || !document.documentElement.classList.contains("desk")) return;
    const s = sourceOf(e.target);
    if (!s || !s.codes.length) return;
    drag = { ...s, x: e.clientX, y: e.clientY, on: false, id: e.pointerId };
  });
  document.addEventListener("pointermove", e => {
    if (!drag || e.pointerId !== drag.id) return;
    if (!drag.on) {
      if (Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < MOVE_PX) return;
      drag.on = true;
      document.documentElement.classList.add("dd-dragging");
      const sel = window.getSelection && window.getSelection();
      if (sel) sel.removeAllRanges();
      ghost = document.createElement("div");
      ghost.className = "dd-ghost";
      ghost.textContent = drag.codes.length === 1 ? "⇢ " + drag.codes[0] : `⇢ ${drag.codes.length} devices`;
      document.body.appendChild(ghost);
    }
    ghost.style.left = e.clientX + 14 + "px";
    ghost.style.top = e.clientY + 10 + "px";
    mark(targetAt(e.clientX, e.clientY));
    e.preventDefault();
  });
  document.addEventListener("pointerup", e => {
    if (!drag || e.pointerId !== drag.id) return;
    const was = drag, t = was.on ? targetAt(e.clientX, e.clientY) : null;
    if (was.on) swallowClick = true;   // a drag that ended on a link doesn't open it
    end();
    if (t) confirmMove(was.codes, t);
  });
  document.addEventListener("pointercancel", end);
  document.addEventListener("keydown", e => { if (e.key === "Escape" && drag) end(); });
  document.addEventListener("dragstart", e => { if (sourceOf(e.target)) e.preventDefault(); });   // no native link drag
  document.addEventListener("click", e => { if (swallowClick) { swallowClick = false; e.preventDefault(); e.stopPropagation(); } }, true);
  document.addEventListener("pointerdown", () => { swallowClick = false; }, true);

  function confirmMove(codes, t) {
    document.querySelectorAll(".dd-confirm").forEach(x => x.remove());
    const box = document.createElement("div");
    box.className = "dd-confirm card metal";
    const list = codes.length > 6 ? codes.slice(0, 6).join(", ") + ` and ${codes.length - 6} more` : codes.join(", ");
    box.innerHTML = `<h3 style="margin:0 0 6px">Move to ${esc(t.name)}?</h3>`
      + `<p class="small" style="margin:0 0 8px">${esc(list)} join${codes.length === 1 ? "s" : ""} fleet <code>${esc(t.fid)}</code>, leaving any other fleet `
      + `and dropping home:, to: and spare tags. There is no undo.</p><div class="dd-msg small"></div>`
      + `<div class="row" style="gap:8px;justify-content:flex-end"><button type="button" class="dd-no">Cancel</button>`
      + `<button type="button" class="dd-yes primary">Move</button></div>`;
    document.body.appendChild(box);
    const close = () => box.remove();
    box.querySelector(".dd-no").onclick = close;
    box.addEventListener("keydown", e => { if (e.key === "Escape") close(); });
    const yes = box.querySelector(".dd-yes");
    yes.focus();
    yes.onclick = async () => {
      yes.disabled = true;
      const msg = box.querySelector(".dd-msg");
      try {
        const body = new URLSearchParams(codes.map(c => ["add", c]));
        const r = await fetch(`/fleets/${encodeURIComponent(t.fid)}/members`, { method: "POST", body, credentials: "same-origin",
          headers: { "HX-Request": "true" } });
        if (r.ok && r.headers.get("HX-Refresh")) {
          msg.textContent = "Sent. The fleet takes them on its next pass.";
          if (window.deskRefresh) deskRefresh(u => /^\/(fleets|fleet|tree|devices|ami)(\/|\?|$)/.test(u));
          setTimeout(close, 1500);
        } else {
          const tmp = document.createElement("div");
          tmp.innerHTML = await r.text();
          msg.textContent = (tmp.textContent || "").trim() || `Not moved (${r.status}).`;
          yes.disabled = false;
        }
      } catch (e) {
        msg.textContent = "Not moved: the server could not be reached.";
        yes.disabled = false;
      }
    };
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }
})();
