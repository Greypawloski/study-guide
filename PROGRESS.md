# ProducerIQ — Progress & Technical Record

## 1. Environment findings
- Target host: PythonAnywhere (existing web app `greypawloski2.pythonanywhere.com`, Python 3.13,
  WSGI imports `app` from `/home/greypawloski2/mysite/flask_app.py`). The previous study-guide
  site was replaced; it is preserved in git history under the tag `study-guide-final`.
- No background workers, no scheduled tasks assumed, no outbound internet required at runtime.
  All front-end libraries (Bootstrap 5.3, Chart.js 4, Lucide icon sprite) are vendored into
  `producer_iq/static/vendor`, so the app works without any CDN.
- Development machine: Python 3.13, SQLite, Chrome + Playwright for UI checks.

## 2. Architecture
```
flask_app.py                 WSGI entry (PythonAnywhere imports `app` from here)
producer_iq/
  __init__.py                create_app(): config, extensions, blueprints, security headers
  config.py                  env-driven config (.env via python-dotenv)
  extensions.py              db, migrate, login_manager, csrf
  models.py                  SQLAlchemy models (normalized, user-scoped)
  money.py                   Decimal helpers + Money/Rate column types (integer cents)
  services/                  pure calculation & domain logic (unit-tested)
    finance.py               annualized premium, commission terms, earning/vesting, chargebacks
    ledger.py                expected vs. actual commissions, reconciliation, exposure
    persistency.py           cohort persistency from status + payment history
    funnel.py                lead milestones, conversion rates, Wilson intervals
    profitability.py         cohort profitability (lead source / method / vendor / ...)
    forecast.py              goals, reverse-engineered production plan, pace, scenarios
    risk.py                  objective chargeback-risk flags with explanations
    tasks.py                 idempotent follow-up task generation
    periods.py               date-range presets and prior-period comparison
    csvio.py                 safe CSV import/export (formula-injection guarded)
    demo.py                  synthetic demo dataset (flagged is_demo, removable)
    audit.py                 audit log writer (no PII in details)
  views/                     one blueprint per module
  templates/ static/
migrations/                  Flask-Migrate (Alembic) scripts
tests/                       pytest suite
scripts/backup_db.py         consistent SQLite backup (sqlite3 backup API)
```
Every business table carries `user_id` so the app can grow to multiple agents; all queries
are scoped to `current_user`.

## 3. Database schema (summary)
Users, UserSettings, LoginAttempts, Lookups (configurable lists: lead categories, acquisition
methods, sales methods, lost/decline/cancel/appointment-cancel reasons), LeadSources
(with channel: analog / digital / referral / agency / other), LeadVendors, Campaigns,
Tags (+ lead_tags), Leads, LeadStageHistory, Clients, ContactAttempts, Appointments,
Carriers, Products, CommissionSchedules, Applications, Policies, PolicyStatusHistory,
PremiumPayments, CommissionTransactions, ChargebackTransactions, Expenses, WorkSessions,
DailyActivities, Goals, Tasks, AuditLogs.

Key rules:
- Money is stored as integer cents and surfaced as `Decimal`; rates as Decimal strings.
- A policy **snapshots** its commission terms (rate, advance %, advance months, earning months,
  renewal rate, chargeback period/method, deductions) when created. Editing a carrier
  schedule never changes existing policies' history.
- Lead source, method, category and sales method are separate dimensions.
- Status changes write `PolicyStatusHistory` with the effective date; stage moves write
  `LeadStageHistory`.

## 4. Calculation methodology
- **Annualized premium (AP)** = modal premium × payments per year (monthly 12, quarterly 4,
  semiannual 2, annual 1, custom = configured payments per year).
  **Commissionable premium** = AP × product commissionable % unless a policy override is set.
- **First-year commission (FYC)** = commissionable premium × first-year rate.
  FYC is earned evenly over the *earning months* (default 12) as premium months are paid.
- **Advance** = FYC × advance %. Advance months = advance % × earning months
  (75% → months 1–9). Months after the advance (10–12) are **deferred** and paid as earned.
  Example: $100/mo → AP $1,200 → FYC $1,200 → advance $900, deferred $300 (3 × $100).
- **Earned commission** = FYC/earning-months × premium months actually paid (capped) + renewals.
- **Unearned advance** = advance − earned portion that the advance covers.
- **Chargeback (pro-rata method)** on termination = unearned advance at that point.
  **Table method**: carrier table of (through policy month → % of advance charged back).
- **Net cash commission** = actual commission payments − actual chargebacks (net of reversals)
  − agency deductions.
- **Maximum chargeback exposure** = Σ unearned advance on in-force policies still inside their
  chargeback period. **Estimated exposure** = maximum × scenario rate. **Suggested reserve** =
  estimated exposure. Reserve shortfall/surplus = actual reserve balance − suggested.
- **Chargeback rates**: policy-based = policies with a chargeback ÷ eligible policies in the
  cohort (issued and past the first premium); dollar-based = chargeback $ ÷ gross commission $
  paid on the same cohort.
- **Persistency at N days**: cohort = placed policies (first premium paid; configurable to include
  issued-unpaid) whose effective date + N ≤ today. A policy persists if, as of effective + N, its
  status from history is not terminated and premiums paid by that date cover it (plus grace).
  Death claims are excluded by default (configurable: exclude / count as persisting / count as
  lapse). Reinstated policies count as persisting if in force on the observation date.
- **Funnel** (each lead counted once): contacted, qualified, appointment set, appointment
  completed, presentation (completed appt **or** application), application, issued, issued & paid.
  Closing rate = leads with an application ÷ leads with a presentation.
  Placement rate = issued & paid applications ÷ submitted applications.
  95% Wilson score intervals are shown for conversion rates.
- **Lead contribution profit** = net cash commission − direct lead expenses − attributable
  variable expenses. ROI = profit ÷ lead expenses × 100 (shown as "N/A" when lead cost is $0).
- **Dashboard date filters** apply to each metric's own event date (leads → acquisition date,
  applications → submitted date, policies → issue date, payments/commissions/expenses → their dates).
  Comparisons use the immediately preceding period of equal length.

## 5. Security
Werkzeug password hashing, Flask-Login on every non-auth route, Flask-WTF CSRF (forms + fetch
header), secure/HttpOnly/SameSite cookies, 12-hour session expiry, DB-backed login throttling,
SQLAlchemy parameterized queries, Jinja autoescaping, strict Content-Security-Policy, CSV formula
guarding, upload size limits, audit log (no contact details), no SSN/bank/card/medical fields,
secrets from environment (`.env`), no credentials in code.

## 6. Phased checklist
- [x] Phase 1 — foundation, auth, database (Alembic migration `0001_initial`), responsive interface, light/dark mode
- [x] Phase 2 — leads (CRUD, tags, custom fields, bulk edit, duplicates, CSV import/export, quick log), activity, pipeline
- [x] Phase 3 — policies, commission engine & ledger, reconciliation, chargeback dashboard & reserve calculator
- [x] Phase 4 — overview dashboard, lead-source profitability, persistency cohorts, goals & forecasting
- [x] Phase 5 — reports (print/CSV), expenses, calendar & follow-ups, backup/restore, settings, demo data
- [x] Phase 6 — automated tests, security review, documentation, deployment

### Add-on 1 — Second-chance mortgage protection mailer intelligence (integrated)
- Separate dimensions on every lead: product category, acquisition method, **lead classification**
  (12 configurable channels incl. first-response / second-chance / subsequent / aged / recycled MP
  mailers), **solicitation round**, vendor, campaign, **batch**, **freshness**, exclusivity, sales method.
  Classification is auto-suggested from the other dimensions and never guesses an unknown round.
- `MortgageInfo` (optional, shown only for mortgage categories) with derived day counts that show
  N/A when inputs are missing.
- `LeadBatch` (purchased leads: qty, cost, credits, age, round) and `Campaign` + `MailingRound`
  (independent mailers: territory, vendor, template, sent, undeliverable, printing/postage/list/fees,
  unique vs duplicate respondents). Costs are pushed down to leads so acquisition cost is counted once.
- Lead Source Analytics: any-combination comparison (40+ metrics, ★ best, sortable, tooltips),
  equal-observation-window mode, maturity indicators, sample-size / maturity / schedule / sales-method /
  time / price warnings, Wilson 95% CIs, 3-month rolling trends, batch recovery & break-even progress,
  vendor consistency (CV), geography (ZIP, ZIP area, city, county, state, territory, in-person clusters),
  experiments with significance testing that refuses to name a winner before samples and chargeback
  maturity are complete.
- Goals: lead-purchase break-even calculator (4 scenarios, history-suggested inputs, cash curve) and
  capital-allocation simulator (7 objectives, diminishing returns, availability, minimum lots, hours,
  cash reserve, CI-based uncertainty, saved scenarios).

### Add-on 2 — Dialing productivity, funnel analytics and benchmarking (integrated)
- Event-level `ContactAttempt` (every dial; pickup and reached flags; attempt number; producer window,
  hour, weekday; prospect local hour; attribution snapshot), `Presentation` (one-call / immediate /
  appointment / follow-up), `Close` (one close → many applications), application written vs submitted.
- `WorkSession` + `SessionSegment`: server-side timers with start / pause / resume / switch / end;
  window allocation across morning prime / evening prime / non-prime / other (DST-aware).
- Dialer UI with large one-handed buttons, keyboard shortcuts, undo, editable history, next-lead queue
  (DNC excluded), live session metrics and the daily planner.
- Scorecard with configurable benchmarks per lead type / vendor / method, status colours with text,
  sample-size gating, comparisons (7/30/90-day rolling, previous week/month, all-time, best week),
  12-week sparklines and rule-based bottleneck hints.
- Funnel (with alternative appointment / immediate-presentation paths, drill-down records and
  side-by-side comparison), hourly heatmap, attempt-number curve, prime-hour utilisation, dial-based
  reverse calculator (submitted / issued / paid) and aggregate daily entry that never double counts.

## 7. Technical decisions
- **No pandas**: all money math uses `Decimal`; pandas would add ~100 MB to a 512 MB free account for no gain.
- **Integer cents** for money columns; migrations render them as `Integer`/`String` so scripts never import app code.
- **Acquisition cost single source of truth**: lead cost (batches and mailing rounds spread their cost to
  their leads). “Lead purchases” / “Direct-mail campaigns” expense categories are bookkeeping mirrors,
  excluded from analytics totals.
- **Dashboard date filters** use each metric’s own event date; linked conversion ratios follow the same
  events forward (cohort-consistent).
- **Follow-up tasks** are generated on events and backfilled idempotently on page load (no scheduler needed).
- **PDF**: reports have a print stylesheet; “Print / PDF” uses the browser’s Save-as-PDF (server-side PDF
  libraries would add heavy dependencies on PythonAnywhere).
- **Commission earning model**: FYC vests evenly over the earning months as premium months are paid;
  chargebacks are pro-rata unearned advance or a carrier table. These are configurable defaults.

## 8. Known limitations
- Prospect time zone is derived from the lead’s state (states spanning two zones use the main one);
  `Lead.timezone` exists for overrides but has no form field yet.
- Profit per hour needs timed sessions; untimed hours are reported as unattributed.
- The allocation optimiser is a greedy marginal heuristic with an assumed diminishing-returns factor
  (25% by default, editable); it is decision support, not a guarantee.
- One producer per account today; the schema is user-scoped for multiple agents, but there is no team UI
  or role system yet.
- Duplicate detection matches normalised phone and email only.
- Calendar is internal (no Google/Outlook sync) and nothing is ever sent to leads automatically.

## 9. Test results
`python -m pytest` — **75 passed** (Dec 13 2026). Coverage: annualized premium, commissionable overrides,
advances, vesting, deferred months, renewals, deductions, pro-rata and table chargebacks, reconciliation
(matched / underpaid / missing), partial payments and reversals, schedule changes not rewriting history,
persistency cohorts (eligibility, history-based status, reinstatement, death-claim options, unpaid
exclusion), lead classification, duplicate detection, batch cost spreading, mailer round metrics with
missing data, mortgage timings, Wilson intervals and zero denominators, free-lead ROI, expense allocation
without double counting, chargeback-adjusted profit and maturity, equal observation windows, batch
recovery and vendor consistency, comparison warnings, production plan, pace and working days, break-even,
capital allocation constraints, date-range presets, repeated dials, pickup definitions, single-dial outcome
updates, appointments vs presentations, one-call idempotency, multiple applications per close, average AP,
lead-specific benchmarks and status, prime-window splitting incl. midnight and DST, prospect time zone,
paused/resumed persistent sessions, aggregate vs event counting, dial-based forecasts, daily planner,
authentication, rate limiting, open-redirect protection, session invalidation, authorization, CSRF,
security headers, form validation, CSV import/export safety, consent/DNC enforcement, dialer API + undo,
demo load/clear, and a crawl that renders every page and report with the demo dataset.
Manual checks: Playwright at 1440 px and 390 px (iPhone width) on all main pages — no console errors,
no horizontal overflow; dialer flow (start, next lead, D→N, pickup→appointment, undo, pause, reload, end).
