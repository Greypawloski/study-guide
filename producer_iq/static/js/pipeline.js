/* Kanban drag-and-drop with pointer events (mouse + touch) and a keyboard/select fallback. */
(function () {
  const board = document.getElementById("board");
  if (!board) return;
  const CLOSED_REASON = { lost: "lost", not_interested: "lost", unqualified: "lost", declined: "declined" };
  let drag = null;

  function setCount(col, delta) {
    const c = col.querySelector("[data-count]");
    if (c) c.textContent = Math.max(0, parseInt(c.textContent, 10) + delta);
  }
  async function move(card, stage, fromCol, toCol) {
    let reason = null;
    if (CLOSED_REASON[stage]) reason = await askReason(CLOSED_REASON[stage]);
    try {
      const res = await PIQ.post(board.dataset.moveUrl, { lead_id: +card.dataset.lead, stage, reason_id: reason });
      card.querySelector("select[data-move]").value = stage;
      if (toCol && fromCol !== toCol) {
        toCol.querySelector(".col-body").prepend(card);
        setCount(toCol, 1); setCount(fromCol, -1);
      } else if (!toCol) {
        card.remove(); setCount(fromCol, -1);
      }
      PIQ.toast("Moved to " + res.label);
    } catch (e) {
      PIQ.toast(e.message, "danger");
    }
  }
  function askReason(kind) {
    return new Promise((resolve) => {
      const modalEl = document.getElementById("reasonModal");
      const sel = document.getElementById("reasonSelect");
      const opts = JSON.parse(sel.dataset[kind] || "[]");
      sel.innerHTML = "";
      opts.forEach(([v, l]) => { const o = document.createElement("option"); o.value = v; o.textContent = l; sel.appendChild(o); });
      const m = bootstrap.Modal.getOrCreateInstance(modalEl);
      let done = false;
      const save = document.getElementById("reasonSave");
      const finish = (v) => { if (done) return; done = true; save.onclick = null; resolve(v); };
      save.onclick = () => { m.hide(); finish(sel.value || null); };
      modalEl.addEventListener("hidden.bs.modal", () => finish(null), { once: true });
      m.show();
    });
  }

  board.addEventListener("change", (e) => {
    const sel = e.target.closest("select[data-move]");
    if (!sel) return;
    const card = sel.closest(".kcard"), fromCol = card.closest(".col");
    const toCol = board.querySelector(`.col[data-stage="${sel.value}"]`);
    move(card, sel.value, fromCol, toCol);
  });

  board.addEventListener("pointerdown", (e) => {
    const card = e.target.closest(".kcard");
    if (!card || e.target.closest("a, select, button") || e.button !== 0) return;
    const start = { x: e.clientX, y: e.clientY };
    const isTouch = e.pointerType === "touch";
    let timer = null, active = false;
    const begin = () => {
      active = true;
      const r = card.getBoundingClientRect();
      drag = { card, fromCol: card.closest(".col"), dx: e.clientX - r.left, dy: e.clientY - r.top, ph: document.createElement("div") };
      drag.ph.className = "placeholder-card";
      card.after(drag.ph);
      card.classList.add("dragging");
      Object.assign(card.style, { position: "fixed", width: r.width + "px", left: r.left + "px", top: r.top + "px", pointerEvents: "none" });
      if (navigator.vibrate && isTouch) navigator.vibrate(15);
    };
    if (isTouch) timer = setTimeout(begin, 280);
    const onMove = (ev) => {
      if (!active) {
        if (!isTouch && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 6) begin();
        else if (isTouch && Math.hypot(ev.clientX - start.x, ev.clientY - start.y) > 10) { clearTimeout(timer); cleanup(); }
        return;
      }
      ev.preventDefault();
      card.style.left = ev.clientX - drag.dx + "px";
      card.style.top = ev.clientY - drag.dy + "px";
      board.querySelectorAll(".col").forEach((c) => c.classList.remove("drop-target"));
      const under = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(".col");
      if (under) under.classList.add("drop-target");
      const rect = board.getBoundingClientRect();
      if (ev.clientX > rect.right - 60) board.scrollLeft += 14;
      if (ev.clientX < rect.left + 60) board.scrollLeft -= 14;
    };
    const onUp = (ev) => {
      clearTimeout(timer);
      if (active) {
        const under = document.elementFromPoint(ev.clientX, ev.clientY)?.closest(".col");
        card.classList.remove("dragging");
        card.removeAttribute("style");
        drag.ph.replaceWith(card);
        board.querySelectorAll(".col").forEach((c) => c.classList.remove("drop-target"));
        if (under && under !== drag.fromCol) move(card, under.dataset.stage, drag.fromCol, under);
        drag = null;
      }
      cleanup();
    };
    const cleanup = () => {
      document.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerup", onUp);
      document.removeEventListener("pointercancel", onUp);
    };
    document.addEventListener("pointermove", onMove, { passive: false });
    document.addEventListener("pointerup", onUp);
    document.addEventListener("pointercancel", onUp);
  });
  board.addEventListener("touchmove", (e) => { if (drag) e.preventDefault(); }, { passive: false });
})();
