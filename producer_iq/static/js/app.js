/* ProducerIQ front-end behaviour (no inline scripts; CSP friendly). */
(function () {
  "use strict";
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
  const csrf = () => $('meta[name="csrf-token"]')?.content || "";

  window.PIQ = window.PIQ || {};
  PIQ.post = async function (url, data) {
    const r = await fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf(), "Accept": "application/json" },
      body: JSON.stringify(data || {}),
    });
    let body = {};
    try { body = await r.json(); } catch (e) { /* ignore */ }
    if (!r.ok) throw new Error(body.error || ("Request failed (" + r.status + ")"));
    return body;
  };
  PIQ.toast = function (msg, kind = "success") {
    const wrap = $("#toasts");
    if (!wrap) return;
    const el = document.createElement("div");
    el.className = "toast show align-items-center border-0 toast-" + kind;
    el.setAttribute("role", kind === "danger" ? "alert" : "status");
    el.innerHTML = '<div class="d-flex"><div class="toast-body"></div><button type="button" class="btn-close me-2 m-auto" aria-label="Close"></button></div>';
    el.querySelector(".toast-body").textContent = msg;
    el.querySelector(".btn-close").onclick = () => el.remove();
    wrap.appendChild(el);
    setTimeout(() => el.remove(), 5000);
  };
  const savePref = (key, value) => PIQ.post("/api/prefs", { [key]: value }).catch(() => {});

  // theme ------------------------------------------------------------------
  $("#themeToggle")?.addEventListener("click", () => {
    const html = document.documentElement;
    const next = html.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
    html.setAttribute("data-bs-theme", next);
    try { localStorage.setItem("piq-theme", next); } catch (e) {}
    savePref("theme", next);
    document.dispatchEvent(new Event("piq:theme"));
  });
  try {
    const srv = document.documentElement.getAttribute("data-bs-theme");
    localStorage.setItem("piq-theme", srv);
  } catch (e) {}

  // sidebar / drawer ---------------------------------------------------------
  $("#sidebarToggle")?.addEventListener("click", () => {
    document.body.classList.toggle("sidebar-collapsed");
    savePref("sidebar_collapsed", document.body.classList.contains("sidebar-collapsed"));
    setTimeout(() => window.dispatchEvent(new Event("resize")), 200);
  });
  const openDrawer = () => document.body.classList.add("drawer-open");
  const closeDrawer = () => document.body.classList.remove("drawer-open");
  $("#drawerOpen")?.addEventListener("click", openDrawer);
  $("#drawerOpen2")?.addEventListener("click", openDrawer);
  $$("[data-close-drawer]").forEach((b) => b.addEventListener("click", closeDrawer));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape") closeDrawer(); });

  // tooltips & toasts ------------------------------------------------------------
  const initTips = (root = document) => $$('[data-bs-toggle="tooltip"]', root).forEach((el) => bootstrap.Tooltip.getOrCreateInstance(el));
  initTips();
  PIQ.initTips = initTips;
  $$("#toasts .toast").forEach((t) => setTimeout(() => t.remove(), 6000));
  $$("#toasts .btn-close").forEach((b) => b.addEventListener("click", () => b.closest(".toast").remove()));

  // confirm dialogs --------------------------------------------------------------
  let pendingForm = null;
  document.addEventListener("submit", (e) => {
    const f = e.target;
    if (f.matches("[data-confirm]") && !f.dataset.confirmed) {
      e.preventDefault();
      pendingForm = f;
      $("#confirmText").textContent = f.dataset.confirm;
      bootstrap.Modal.getOrCreateInstance($("#confirmModal")).show();
    }
  });
  $("#confirmGo")?.addEventListener("click", () => {
    if (!pendingForm) return;
    pendingForm.dataset.confirmed = "1";
    bootstrap.Modal.getInstance($("#confirmModal")).hide();
    if (pendingForm.requestSubmit) pendingForm.requestSubmit(); else pendingForm.submit();
  });

  // loading state on submit --------------------------------------------------------
  document.addEventListener("submit", (e) => {
    if (e.defaultPrevented) return;
    const btn = e.submitter;
    if (btn && btn.classList.contains("btn") && !e.target.matches("[data-autosubmit]") && e.target.method === "post") {
      setTimeout(() => { btn.disabled = true; btn.dataset.label = btn.innerHTML; btn.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Saving…'; }, 0);
    }
  });

  // auto-submit filter forms ----------------------------------------------------------
  $$("form[data-autosubmit]").forEach((f) => {
    $$("select", f).forEach((s) => s.addEventListener("change", () => f.requestSubmit ? f.requestSubmit() : f.submit()));
  });

  $$("[data-clear-on-change]").forEach((sel) => sel.addEventListener("change", () => {
    $$(`[name="${sel.dataset.clearOnChange}"]`, sel.form).forEach((e) => { if (e.type === "checkbox" || e.type === "radio") e.checked = false; else e.value = ""; });
    sel.form.requestSubmit ? sel.form.requestSubmit() : sel.form.submit();
  }));

  $$("[data-refresh]").forEach((sel) => sel.addEventListener("change", () => document.getElementById("refreshBtn")?.click()));

  $$("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

  // client-side table search & sort -------------------------------------------------
  $$("table[data-table]").forEach((table) => {
    const tbody = table.tBodies[0];
    if (!tbody) return;
    const search = document.getElementById(table.dataset.search || "");
    if (search) {
      search.addEventListener("input", () => {
        const q = search.value.trim().toLowerCase();
        let shown = 0;
        Array.from(tbody.rows).forEach((r) => {
          const hit = !q || r.textContent.toLowerCase().includes(q);
          r.hidden = !hit;
          shown += hit ? 1 : 0;
        });
        const counter = document.getElementById(table.dataset.counter || "");
        if (counter) counter.textContent = shown;
      });
    }
    $$("th[data-sort]", table).forEach((th, idx) => {
      th.tabIndex = 0;
      th.setAttribute("role", "columnheader button");
      const col = Array.from(th.parentNode.children).indexOf(th);
      const go = () => {
        const dir = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
        $$("th[data-sort]", table).forEach((o) => o.removeAttribute("aria-sort"));
        th.setAttribute("aria-sort", dir);
        const type = th.dataset.sort;
        const val = (r) => {
          const c = r.cells[col];
          if (!c) return "";
          const raw = c.dataset.value ?? c.textContent.trim();
          if (type === "num") { const n = parseFloat(String(raw).replace(/[^0-9.\-]/g, "")); return isNaN(n) ? -Infinity : n; }
          return raw.toLowerCase();
        };
        const rows = Array.from(tbody.rows);
        rows.sort((a, b) => { const x = val(a), y = val(b); return (x > y ? 1 : x < y ? -1 : 0) * (dir === "ascending" ? 1 : -1); });
        rows.forEach((r) => tbody.appendChild(r));
      };
      th.addEventListener("click", go);
      th.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(); } });
    });
  });

  // select-all checkboxes for bulk actions
  $$("[data-check-all]").forEach((box) => {
    box.addEventListener("change", () => {
      $$(box.dataset.checkAll).forEach((c) => { if (!c.closest("tr")?.hidden) c.checked = box.checked; });
      document.dispatchEvent(new Event("piq:selection"));
    });
  });
  const bulkBar = $("#bulkBar");
  if (bulkBar) {
    const update = () => {
      const n = $$(".row-check:checked").length;
      bulkBar.hidden = n === 0;
      $("#bulkCount").textContent = n;
    };
    document.addEventListener("change", (e) => { if (e.target.matches(".row-check")) update(); });
    document.addEventListener("piq:selection", update);
    bulkBar.addEventListener("submit", () => {
      $$(".bulk-id", bulkBar).forEach((x) => x.remove());
      $$(".row-check:checked").forEach((c) => {
        const h = document.createElement("input");
        h.type = "hidden"; h.name = "ids"; h.value = c.value; h.className = "bulk-id";
        bulkBar.appendChild(h);
      });
    });
  }

  // conditional fields (e.g. mortgage section only for mortgage leads) ---------------
  $$("[data-show-when]").forEach((block) => {
    const [field, pattern] = block.dataset.showWhen.split("~");
    const ctl = document.getElementById(field);
    if (!ctl) return;
    const re = new RegExp(pattern, "i");
    const sync = () => {
      const opt = ctl.options ? ctl.options[ctl.selectedIndex] : null;
      const text = opt ? opt.text : ctl.value;
      const force = block.dataset.forceShow === "1";
      block.hidden = !(force || re.test(text));
    };
    ctl.addEventListener("change", sync);
    sync();
  });

  // charts -------------------------------------------------------------------------
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const palette = () => ({
    primary: css("--primary"), accent: css("--accent"), good: css("--good"), bad: css("--bad"),
    warn: css("--warn"), info: css("--info"), muted: css("--faint"),
    series: [css("--primary"), css("--accent"), "#f59e0b", "#ec4899", "#0ea5e9", "#84cc16", "#a855f7", "#ef4444", "#14b8a6", "#64748b"],
  });
  const fmtMoney = (v) => (v < 0 ? "−$" : "$") + Math.abs(v).toLocaleString(undefined, { maximumFractionDigits: 0 });
  const charts = [];
  function buildChart(canvas, spec) {
    const P = palette();
    const color = (c, i) => P[c] || c || P.series[i % P.series.length];
    const datasets = spec.datasets.map((d, i) => {
      const c = color(d.color, i);
      const isLine = (d.kind || spec.type) === "line";
      return {
        type: d.kind || spec.type, label: d.label, data: d.data,
        backgroundColor: isLine ? c + "22" : c + (d.color === "muted" ? "" : "cc"),
        borderColor: c, borderWidth: isLine ? 2.2 : 0, borderRadius: isLine ? 0 : 5,
        pointRadius: isLine ? (d.data.length > 40 ? 0 : 2.5) : 0, pointHoverRadius: 4, tension: 0.3,
        fill: isLine && d.fill ? true : false, borderDash: d.dash ? [6, 5] : undefined, spanGaps: true,
        yAxisID: d.axis === "y2" ? "y2" : "y", stack: spec.stacked && !isLine ? "s" : undefined,
        order: isLine ? 0 : 1, _plain: d.plain,
      };
    });
    const grid = css("--border"), tick = css("--muted");
    const fmt = (v, plain) => spec.percent ? v + "%" : (spec.money && !plain ? fmtMoney(v) : Number(v).toLocaleString());
    const hasY2 = datasets.some((d) => d.yAxisID === "y2");
    const valueAxis = { grid: { color: grid }, border: { display: false }, ticks: { color: tick, font: { size: 11 }, callback: (v) => fmt(v) }, stacked: !!spec.stacked, beginAtZero: true };
    const catAxis = { grid: { display: false }, ticks: { color: tick, font: { size: 11 }, maxRotation: 0, autoSkip: true, autoSkipPadding: 12 }, stacked: !!spec.stacked };
    const scales = spec.horizontal ? { x: valueAxis, y: catAxis } : { x: catAxis, y: valueAxis };
    if (hasY2) scales.y2 = { position: "right", grid: { display: false }, border: { display: false }, ticks: { color: tick, font: { size: 11 }, callback: (v) => fmt(v, datasets.find((d) => d.yAxisID === "y2")._plain) }, beginAtZero: true };
    if (spec.percent && spec.max100 !== false) { scales.y.max = 100; }
    return new Chart(canvas, {
      type: spec.type === "line" ? "line" : "bar",
      data: { labels: spec.labels, datasets },
      options: {
        responsive: true, maintainAspectRatio: false, indexAxis: spec.horizontal ? "y" : "x",
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { display: datasets.length > 1, labels: { color: tick, boxWidth: 10, boxHeight: 10, usePointStyle: true, font: { size: 11 } } },
          tooltip: { callbacks: { label: (ctx) => " " + ctx.dataset.label + ": " + (ctx.raw === null ? "n/a" : fmt(ctx.raw, ctx.dataset._plain)) } },
        },
        scales,
      },
    });
  }
  PIQ.renderCharts = function (root = document) {
    $$("script[data-chart]", root).forEach((s) => {
      const canvas = document.getElementById(s.dataset.chart);
      if (!canvas || typeof Chart === "undefined") return;
      const existing = Chart.getChart(canvas);
      if (existing) existing.destroy();
      try { charts.push(buildChart(canvas, JSON.parse(s.textContent))); } catch (e) { console.error(e); }
    });
  };
  if (typeof Chart !== "undefined") {
    Chart.defaults.font.family = css("--font") || "system-ui";
    PIQ.renderCharts();
    document.addEventListener("piq:theme", () => PIQ.renderCharts());
  }

  // quick log ---------------------------------------------------------------------------
  const ql = $("#quickLog");
  if (ql) {
    let lead = null, outcome = null, followDays = "", timer = null;
    const results = $("#qlResults"), search = $("#qlSearch"), save = $("#qlSave"), msg = $("#qlMsg");
    const reset = () => {
      lead = null; outcome = null; followDays = "";
      search.value = ""; results.innerHTML = ""; msg.textContent = "";
      $("#qlLead").classList.add("d-none"); $("#qlForm").classList.add("d-none"); $("#qlSearchWrap").classList.remove("d-none");
      $$(".ql-outcomes button, #qlFollow button").forEach((b) => b.setAttribute("aria-pressed", "false"));
      $("#qlNote").value = ""; $("#qlAppt").classList.add("d-none"); $("#qlConsentOk").checked = false;
      save.disabled = true;
    };
    const validate = () => {
      const consentNeeded = !$("#qlConsent").classList.contains("d-none");
      save.disabled = !(lead && outcome && (!consentNeeded || $("#qlConsentOk").checked || outcome === "dnc_request"));
    };
    const pick = (l) => {
      lead = l;
      const box = $("#qlLead");
      box.innerHTML = "";
      const left = document.createElement("div");
      const strong = document.createElement("strong"); strong.textContent = l.name;
      const small = document.createElement("div"); small.className = "small muted"; small.textContent = [l.code, l.phone, l.stage].filter(Boolean).join(" · ");
      left.append(strong, small);
      const change = document.createElement("button"); change.type = "button"; change.className = "btn btn-sm btn-link"; change.textContent = "Change";
      change.onclick = reset;
      box.append(left, change);
      box.classList.remove("d-none");
      $("#qlSearchWrap").classList.add("d-none");
      if (l.dnc) {
        msg.innerHTML = ""; const a = document.createElement("div"); a.className = "alert alert-danger py-2 small mb-0";
        a.textContent = "This lead is flagged Do Not Contact. Outbound attempts can't be logged."; msg.appendChild(a);
        return;
      }
      $("#qlForm").classList.remove("d-none");
      $("#qlConsent").classList.toggle("d-none", !!l.consent_ok);
      validate();
    };
    search.addEventListener("input", () => {
      clearTimeout(timer);
      const q = search.value.trim();
      if (q.length < 2) { results.innerHTML = ""; return; }
      timer = setTimeout(async () => {
        const r = await fetch("/api/leads/search?q=" + encodeURIComponent(q), { credentials: "same-origin" });
        const data = r.ok ? await r.json() : { results: [] };
        results.innerHTML = "";
        if (!data.results.length) { const li = document.createElement("li"); li.className = "small muted p-2"; li.textContent = "No matching leads."; results.appendChild(li); }
        data.results.forEach((l) => {
          const li = document.createElement("li"); const b = document.createElement("button"); b.type = "button";
          const n = document.createElement("strong"); n.textContent = l.name + (l.dnc ? " (DNC)" : "");
          const s = document.createElement("div"); s.className = "small muted"; s.textContent = [l.code, l.phone, l.stage].filter(Boolean).join(" · ");
          b.append(n, s); b.onclick = () => pick(l); li.appendChild(b); results.appendChild(li);
        });
      }, 180);
    });
    $$(".ql-outcomes button").forEach((b) => b.addEventListener("click", () => {
      $$(".ql-outcomes button").forEach((x) => x.setAttribute("aria-pressed", "false"));
      b.setAttribute("aria-pressed", "true"); outcome = b.dataset.outcome;
      $("#qlAppt").classList.toggle("d-none", outcome !== "appt_set");
      validate();
    }));
    $$("#qlFollow button").forEach((b) => b.addEventListener("click", () => {
      $$("#qlFollow button").forEach((x) => x.setAttribute("aria-pressed", "false"));
      b.setAttribute("aria-pressed", "true"); followDays = b.dataset.days;
    }));
    $("#qlConsentOk").addEventListener("change", validate);
    save.addEventListener("click", async () => {
      save.disabled = true;
      try {
        const res = await PIQ.post("/api/quicklog", {
          lead_id: lead.id, outcome, follow_days: followDays, note: $("#qlNote").value,
          consent_ok: $("#qlConsentOk").checked, appt_at: $("#qlApptAt").value, appt_kind: $("#qlApptKind").value,
        });
        bootstrap.Modal.getInstance(ql).hide();
        PIQ.toast(res.message || "Saved");
        reset();
        if (document.body.dataset.reloadOnLog !== undefined) setTimeout(() => location.reload(), 500);
      } catch (e) {
        msg.innerHTML = ""; const a = document.createElement("div"); a.className = "alert alert-danger py-2 small mb-0"; a.textContent = e.message; msg.appendChild(a);
        save.disabled = false;
      }
    });
    ql.addEventListener("shown.bs.modal", () => { if (!lead) search.focus(); });
    ql.addEventListener("show.bs.modal", (e) => {
      const t = e.relatedTarget;
      if (t && t.dataset.leadId) {
        reset();
        pick({ id: +t.dataset.leadId, name: t.dataset.leadName, code: t.dataset.leadCode, phone: t.dataset.leadPhone || "",
               stage: "", dnc: t.dataset.leadDnc === "1", consent_ok: t.dataset.leadConsent === "1" });
      }
    });
    ql.addEventListener("hidden.bs.modal", () => { if (!lead) reset(); });
  }
})();
