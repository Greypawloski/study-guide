# ProducerIQ

ProducerIQ is a CRM and performance-intelligence platform for an independent life insurance
producer. It tracks leads, the dialing and sales process, policies, commissions, chargebacks,
persistency, expenses and goals. Its job is to answer five questions:

1. Where should I spend my prospecting time?
2. Which leads generate the most sustainable profit?
3. How much of my commission income is actually earned?
4. How much money should I reserve for potential chargebacks?
5. What activities must I perform to reach my production and income goals?

It is built with Flask, SQLAlchemy and SQLite. It runs on PythonAnywhere's free tier and has no
paid APIs, background workers or Node.js at runtime.

## Modules

| Module | What it does |
|---|---|
| **Overview** | 26 KPIs with tooltips. Every metric can be filtered by period (presets or custom), lead source, category, classification, carrier, product type and sales method, and compared with the prior period. Includes 9 charts. |
| **Leads** | Search, filters, tags, custom fields and bulk actions. Duplicate detection, CSV import (with column mapping) and export, and the quick call log. Optional mortgage fields appear only for mortgage leads. Also holds lead batches, campaigns with mailing rounds, and territories. |
| **Sales Pipeline** | Drag-and-drop kanban with 19 stages. Works with touch and mouse, and has a menu fallback. Stage analytics show time in stage, stage conversion, cycle times and lost, declined and cancellation reasons. |
| **Calendar & Follow-Ups** | Automatic follow-up tasks (configurable), today / overdue / upcoming views, a month calendar and completion history. |
| **Activity Tracker** | Live **dialer**: server-side session timer with pause, resume and lead-type switching, one-tap outcomes with keyboard shortcuts, undo and an editable history. Also has a **scorecard** against your benchmarks, the **sales funnel** with drill-down and side-by-side comparison, **time & lead-type intelligence** (hourly heatmap, pickup rate by attempt number and prospect local time, prime-hour utilization), a dial-based **production planner**, **sessions**, **aggregate daily entry** and **benchmarks & windows**. |
| **Policies** | Pending → issued → paid → active tracking, with status history, premium payments, a commission-terms snapshot and risk flags. |
| **Commissions** | Commission categories kept separate (potential, projected, paid, earned, unearned, deferred, renewal, chargebacks, deductions). Includes the ledger (partial payments, corrections, reversals), reconciliation, schedules and carriers/products. |
| **Chargebacks** | Exposure, reserve calculator (conservative / moderate / aggressive / custom), 5–30% sensitivity table, policy- and dollar-based chargeback rates by carrier, product, source, method, sales method, policy age and reason, and objective risk flags. |
| **Expenses** | Direct vs. operating expenses, shared-cost allocation rules, cash-basis and earned-commission profit, cost per acquisition and CSV export for bookkeeping. |
| **Lead Source Analytics** | Cohort comparison by any dimension, with equal observation windows, maturity indicators, sample-size warnings, confidence intervals and rolling trends. Also batch performance with break-even progress and vendor consistency, geography (ZIP / city / county / state / territory) and acquisition experiments. |
| **Persistency** | Cohort persistency at 30/60/90/180/270/365 days, built from status and payment history. Grouped by carrier, source, classification, method, product, sales method and premium band, with a heatmap, retention curves and lapse timing. |
| **Goals & Forecasting** | Goals with the $20k benchmark and stretch levels, pace and month-end projection, reverse production plan, a lead-purchase **break-even calculator** and a **capital-allocation simulator** that can optimize for seven objectives. |
| **Reports** | 10 reports, each printable (save as PDF from the browser) and exportable to CSV. |
| **Settings** | Preferences, sources and vendors, picklists, follow-up rules, risk thresholds, custom fields, demo data, backup and restore, and the audit log. |

## Quick start (local)

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
cp .env.example .env           # then put a long random SECRET_KEY in it
export SESSION_COOKIE_SECURE=0 # only for http://localhost
flask --app flask_app db upgrade
flask --app flask_app create-user
flask --app flask_app seed-demo   # optional synthetic data
flask --app flask_app run
```

Run the tests with `python -m pytest`.

## Commands

| Command | Purpose |
|---|---|
| `flask --app flask_app db upgrade` | Create or upgrade the database schema (Alembic migrations in `migrations/`) |
| `flask --app flask_app create-user` | Create the administrator account (there is no public sign-up) |
| `flask --app flask_app reset-password` | Change a password and sign out other sessions |
| `flask --app flask_app seed-demo` / `clear-demo` | Load or remove the synthetic demo dataset |
| `flask --app flask_app backup` or `python scripts/backup_db.py` | Write a consistent backup to `backups/` |

## Key definitions

- **Dial**: every outbound call attempt, repeated calls included. **Pickup**: a live person
  answered, whatever they said. Voicemail, no answer, busy, disconnected, automated systems and
  failed calls are not pickups. Recording an outcome never adds a second dial.
- **Presentation**: a completed sales consultation. **Close**: the prospect agreed to buy (one close
  can produce several applications). **Applications**: written → submitted → issued → paid.
- **Annualized premium** = modal premium × 12 / 4 / 2 / 1. **First-year commission** =
  commissionable premium × rate. It is earned month by month as premiums are paid. An **advance** is
  not earned income until those months are paid.
- Each policy keeps a snapshot of its commission terms, so editing a carrier schedule never rewrites
  history.
- Linked conversion ratios follow the same events forward and never mix unrelated populations.
  Aggregate daily entries add to event-level counts and never replace them.

More detail is in [PROGRESS.md](PROGRESS.md). Deployment steps are in [DEPLOYMENT.md](DEPLOYMENT.md).

## Privacy and compliance

Before you store real client information, get your agency's approval and check the privacy,
security, recordkeeping and insurance-compliance rules that apply to you. ProducerIQ does not claim
to be automatically compliant with any regulation or carrier requirement.

- Do not store SSNs, full bank or card numbers, medical records, detailed underwriting information
  or ID documents. The app has no fields for them.
- ProducerIQ never sends texts or emails or places calls. Dialing windows are productivity
  benchmarks, not permission to call. Consent, do-not-call status and calling-hour rules always take
  precedence.
- Risk flags use objective policy facts only. They never use age, health, disability or other
  personal characteristics.
- Benchmarks are producer-supplied reference values, not verified industry statistics.
- Profit figures are business metrics, not accounting or tax advice.

## Third-party assets

Bootstrap 5.3 (MIT), Chart.js 4 (MIT) and a Lucide icon sprite (ISC) are vendored in
`producer_iq/static/vendor` and `producer_iq/static/icons.svg`, so the app needs no CDN.
