/* Live dialer. All timers are derived from server timestamps, so a refresh or another device
   shows the same session. */
(function () {
  "use strict";
  const root = document.getElementById("dialer");
  if (!root) return;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const U = root.dataset;
  let state = null, lead = null, undoStack = [], skew = 0, segStartMs = null, base = null;

  const fmtClock = (secs) => {
    secs = Math.max(0, Math.floor(secs));
    return Math.floor(secs / 3600) + ":" + String(Math.floor(secs / 60) % 60).padStart(2, "0") + ":" + String(secs % 60).padStart(2, "0");
  };
  const short = (secs) => { secs = Math.floor(secs); return Math.floor(secs / 60) + ":" + String(secs % 60).padStart(2, "0"); };
  const money = (v) => v == null ? "—" : "$" + Math.round(v).toLocaleString();
  const pct = (v) => v == null ? "N/A" : (+v).toFixed(1) + "%";
  const num = (v, p = 1) => v == null ? "—" : (+v).toFixed(p);

  function tick() {
    const s = state && state.session;
    if (!s) { $("#clock").textContent = "0:00:00"; return; }
    const nowServer = Date.now() + skew;
    const extra = s.status === "running" && segStartMs ? (nowServer - segStartMs) / 1000 : 0;
    const breakExtra = s.status === "paused" && segStartMs ? (nowServer - segStartMs) / 1000 : 0;
    $("#clock").textContent = fmtClock(base.active + extra);
    $("#dialClock").textContent = "Dialing " + short(base.dialing + (s.activity === "dialing" ? extra : 0));
    $("#breakClock").textContent = "Break " + short(base.brk + breakExtra);
  }
  setInterval(tick, 1000);

  function stats(el, k) {
    el.innerHTML = "";
    if (!k) { el.innerHTML = '<div class="small muted p-3">Start a session to see live metrics.</div>'; return; }
    const rows = [["Dials", k.dials], ["Pickups", k.pickups], ["Pickup ratio", pct(k.pickup_ratio)], ["Appointments", k.appointments],
      ["One-call attempts", k.one_call_attempts], ["Presentations", k.presentations], ["Closes", k.closes], ["Applications", k.applications],
      ["Submitted AP", money(k.submitted_ap)], ["Average AP", money(k.avg_submitted_ap)], ["Dials / hour", num(k.dials_per_hour)],
      ["Pickups / hour", num(k.pickups_per_hour, 2)], ["AP / dial hour", money(k.ap_per_dial_hour)], ["Dialing hours", num(k.dial_hours, 2)]];
    rows.forEach(([a, b]) => { const d = document.createElement("div"); const dt = document.createElement("dt"); dt.textContent = a; const dd = document.createElement("dd"); dd.textContent = b; d.append(dt, dd); el.appendChild(d); });
  }

  function plan(p) {
    const box = $("#planBox");
    if (!p || !p.goal) return;
    box.innerHTML = "";
    const add = (label, val, strong) => { const r = document.createElement("div"); r.className = "d-flex justify-content-between border-bottom py-1 small"; const a = document.createElement("span"); a.textContent = label; const b = document.createElement(strong ? "strong" : "span"); b.textContent = val; r.append(a, b); box.appendChild(r); };
    if (!p.working_day) { add("Today", "Not a working day"); }
    add("Monthly submitted-AP goal", money(p.goal));
    add("Month to date", money(p.mtd));
    add("Remaining this month", money(p.remaining_month), true);
    add("Today’s AP target", money(p.today_target), true);
    add("Still needed today", money(p.remaining_today_ap));
    const r = p.remaining || {};
    add("Dials still needed", r.dials ?? "—", true);
    add("Pickups / appointments", (r.pickups ?? "—") + " / " + (r.appointments ?? "—"));
    add("Presentations / closes / apps", (r.presentations ?? "—") + " / " + (r.closes ?? "—") + " / " + (r.applications ?? "—"));
    add("Est. dialing hours needed", num(p.hours_needed));
    add("Prime hours left today", num(p.prime_left));
    add("Working days left", p.days_left);
  }

  function history(list) {
    const tb = $("#historyBody");
    tb.innerHTML = "";
    const outs = state.outcomes;
    list.forEach((h) => {
      const tr = document.createElement("tr");
      const td = (t) => { const c = document.createElement("td"); if (t !== undefined) c.textContent = t; tr.appendChild(c); return c; };
      td(h.at);
      const lc = td(); if (h.lead_id) { const a = document.createElement("a"); a.href = "/leads/" + h.lead_id; a.textContent = h.lead; lc.appendChild(a); } else lc.textContent = "—";
      const oc = td(); const sel = document.createElement("select"); sel.className = "form-select form-select-sm"; sel.setAttribute("aria-label", "Correct outcome");
      Object.entries(outs).forEach(([k, v]) => { const o = document.createElement("option"); o.value = k; o.textContent = v; if (k === h.outcome) o.selected = true; sel.appendChild(o); });
      sel.onchange = () => correct(h.id, { outcome: sel.value });
      oc.appendChild(sel);
      const ac = td(h.dial ? ("#" + (h.attempt_no || "—") + (h.pickup ? " · pickup" : "")) : "non-call"); ac.className = "hide-sm small muted";
      const dc = td(); const del = document.createElement("button"); del.type = "button"; del.className = "btn btn-sm btn-link text-danger"; del.textContent = "Delete";
      del.onclick = () => { if (confirm("Delete this entry? It will no longer count as a dial.")) correct(h.id, { delete: true }); };
      dc.appendChild(del);
      tb.appendChild(tr);
    });
    if (!list.length) tb.innerHTML = '<tr><td colspan="5" class="small muted">Nothing logged today yet.</td></tr>';
  }

  function showLead(l) {
    lead = l;
    const card = $("#leadCard");
    card.hidden = !l;
    $("#consentBox").hidden = !l || l.consent_ok || l.dnc;
    $("#consentOk").checked = false;
    if (!l) return;
    card.innerHTML = "";
    const left = document.createElement("div");
    const a = document.createElement("a"); a.href = l.url; a.target = "_blank"; a.innerHTML = "<strong></strong>"; a.firstChild.textContent = l.name;
    const sub = document.createElement("div"); sub.className = "small muted";
    sub.textContent = [l.code, l.phone, l.stage, l.channel, "attempts: " + l.attempts, l.prospect_time ? "their time " + l.prospect_time : null].filter(Boolean).join(" · ");
    left.append(a, sub);
    if (l.dnc) { const w = document.createElement("div"); w.className = "text-bad small fw-semibold"; w.textContent = "DO NOT CONTACT"; left.appendChild(w); }
    const clear = document.createElement("button"); clear.type = "button"; clear.className = "btn btn-sm btn-link"; clear.textContent = "Clear";
    clear.onclick = () => setLead(null);
    card.append(left, clear);
  }

  function render(st) {
    state = st;
    const s = st.session;
    const t0 = Date.now();
    if (s) {
      skew = new Date(s.server_now).getTime() - t0;
      segStartMs = s.segment_started ? new Date(s.segment_started).getTime() : null;
      const nowS = new Date(s.server_now).getTime();
      const openSecs = segStartMs ? (nowS - segStartMs) / 1000 : 0;
      base = { active: s.active_seconds - (s.status === "running" ? openSecs : 0),
               dialing: s.dialing_seconds - (s.status === "running" && s.activity === "dialing" ? openSecs : 0),
               brk: s.break_seconds - (s.status === "paused" ? openSecs : 0) };
      $("#sessStatus").textContent = s.status === "paused" ? "Paused — on break" : "Session running · " + (s.activity || "");
      const a = s.attrs || {};
      $$("[data-attr]").forEach((sel) => { const v = a[sel.dataset.attr]; sel.value = v == null ? "" : String(v); });
      if (s.activity && s.activity !== "break") $("[data-activity]").value = s.activity;
    } else { $("#sessStatus").textContent = "No session running"; base = { active: 0, dialing: 0, brk: 0 }; }
    $('[data-sess="start"]').hidden = !!s;
    $('[data-sess="pause"]').hidden = !s || s.status !== "running";
    $('[data-sess="resume"]').hidden = !s || s.status !== "paused";
    $('[data-sess="end"]').hidden = !s;
    stats($("#liveStats"), st.live);
    stats($("#todayStats"), st.today);
    plan(st.plan);
    history(st.history || []);
    if (st.lead !== undefined && (st.lead || !lead)) showLead(st.lead);
    $("#undoBtn").disabled = !undoStack.length;
    tick();
  }

  async function call(url, body) {
    try {
      const st = await PIQ.post(url, body);
      if (st.undo) undoStack.push(st.undo);
      render(st);
      if (st.message) PIQ.toast(st.message);
      return st;
    } catch (e) { PIQ.toast(e.message, "danger"); return null; }
  }
  const load = async () => { const r = await fetch(U.stateUrl, { credentials: "same-origin" }); if (r.ok) render(await r.json()); };
  setInterval(() => { if (!document.hidden) load(); }, 20000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });

  const attrs = () => { const o = {}; $$("[data-attr]").forEach((s) => { o[s.dataset.attr] = s.value || null; }); return o; };
  $$("[data-sess]").forEach((b) => b.addEventListener("click", () => {
    if (b.dataset.sess === "end" && !confirm("End this session?")) return;
    call(U.sessionUrl, { action: b.dataset.sess, activity: $("[data-activity]").value, ...attrs() });
  }));
  $$("[data-attr], [data-activity]").forEach((sel) => sel.addEventListener("change", () => {
    if (state && state.session) call(U.sessionUrl, { action: "switch", activity: $("[data-activity]").value, ...attrs() });
  }));

  const setLead = async (id) => {
    const st = await PIQ.post(U.leadUrl, id ? { lead_id: id } : {}).catch((e) => { PIQ.toast(e.message, "danger"); return null; });
    if (st) showLead(st.lead);
  };
  $("#nextLead").addEventListener("click", async () => {
    try { const st = await PIQ.post(U.leadUrl, { next: true }); showLead(st.lead); } catch (e) { PIQ.toast(e.message, "warning"); }
  });
  let timer = null;
  $("#leadSearch").addEventListener("input", (e) => {
    clearTimeout(timer);
    const q = e.target.value.trim(), ul = $("#leadResults");
    if (q.length < 2) { ul.innerHTML = ""; return; }
    timer = setTimeout(async () => {
      const r = await fetch("/api/leads/search?q=" + encodeURIComponent(q), { credentials: "same-origin" });
      const data = r.ok ? await r.json() : { results: [] };
      ul.innerHTML = "";
      data.results.forEach((l) => { const li = document.createElement("li"); const b = document.createElement("button"); b.type = "button"; b.textContent = l.name + " · " + l.code + (l.dnc ? " (DNC)" : ""); b.onclick = () => { ul.innerHTML = ""; e.target.value = ""; setLead(l.id); }; li.appendChild(b); ul.appendChild(li); });
    }, 180);
  });

  async function act(a) {
    const body = { action: a, lead_id: lead ? lead.id : null, consent_ok: $("#consentOk").checked };
    if (lead && lead.dnc && !["presentation", "close", "app_submitted"].includes(a)) { PIQ.toast("This lead is Do Not Contact.", "danger"); return; }
    if (a === "appt_set") { bootstrap.Modal.getOrCreateInstance($("#apptModal")).show(); return; }
    if (a === "close") { if (!lead) return PIQ.toast("Select the lead first.", "warning"); bootstrap.Modal.getOrCreateInstance($("#closeModal")).show(); return; }
    if (a === "app_written") { if (!lead) return PIQ.toast("Select the lead first.", "warning"); bootstrap.Modal.getOrCreateInstance($("#appModal")).show(); return; }
    if (a === "dnc_request" && !confirm("Flag this lead Do Not Contact?")) return;
    const st = await call(U.eventUrl, body);
    if (st && st.need_consent) $("#consentBox").hidden = false;
  }
  $$("[data-act]").forEach((b) => b.addEventListener("click", () => act(b.dataset.act)));
  $("#apptSave").addEventListener("click", async () => {
    const at = $("#apptAt").value; if (!at) return PIQ.toast("Pick a date and time.", "warning");
    bootstrap.Modal.getInstance($("#apptModal")).hide();
    call(U.eventUrl, { action: "appt_set", lead_id: lead && lead.id, appt_at: at, appt_kind: $("#apptKind").value, consent_ok: $("#consentOk").checked });
  });
  $("#closeSave").addEventListener("click", () => {
    bootstrap.Modal.getInstance($("#closeModal")).hide();
    call(U.eventUrl, { action: "close", lead_id: lead.id, expected_ap: $("#closeAp").value, product_category_id: $("#closeCat").value });
    $("#closeAp").value = "";
  });
  $("#appSave").addEventListener("click", async () => {
    const st = await call(U.appUrl, { lead_id: lead.id, carrier_id: $("#carrier_id").value, product_id: $("#product_id").value,
      modal_premium: $("#modal_premium").value, frequency: $("#frequency").value, payments_per_year: $("#payments_per_year").value,
      face_amount: $("#face_amount").value, submit_now: $("#appSubmitNow").checked });
    if (st) bootstrap.Modal.getInstance($("#appModal")).hide();
  });
  $("#undoBtn").addEventListener("click", async () => {
    const u = undoStack.pop(); if (!u) return;
    const st = await PIQ.post(U.undoUrl, u).catch((e) => { PIQ.toast(e.message, "danger"); undoStack.push(u); return null; });
    if (st) { render(st); PIQ.toast("Undone"); }
  });
  async function correct(id, body) {
    try { render(await PIQ.post(U.historyUrl + id, body)); PIQ.toast("Corrected"); } catch (e) { PIQ.toast(e.message, "danger"); }
  }

  const KEYS = { d: "dial", n: "no_answer", v: "voicemail", b: "busy", p: "pickup", i: "not_interested", w: "wrong_number",
                 c: "callback", a: "appt_set", o: "one_call", r: "presentation", x: "close", f: "app_written", s: "app_submitted" };
  document.addEventListener("keydown", (e) => {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest("input, textarea, select") || document.querySelector(".modal.show")) return;
    const k = e.key.toLowerCase();
    if (k === "z") { e.preventDefault(); $("#undoBtn").click(); return; }
    if (k === "l") { e.preventDefault(); $("#nextLead").click(); return; }
    if (KEYS[k]) { e.preventDefault(); act(KEYS[k]); }
  });
  load();
})();
