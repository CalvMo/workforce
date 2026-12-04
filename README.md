# Workforce: Timesheets and Leave Management project

A working  project for weekly timesheets and leave management, with South African public holidays and BCEA-style leave defaults built in.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo         # demo leave types, projects and users
python manage.py seed_demo --more  # optional: 18 people in 4 departments, with leave, timesheets and a delegation
python manage.py runserver
```



Run the tests with `python manage.py test tests`.

## What is included

**Leave**
- Leave types with their own entitlement, accrual method (monthly, upfront per cycle, or untracked), cycle length and carry-over cap.
- Requests count working days only, excluding weekends and SA public holidays (including Sunday holidays observed on Monday and one-off days such as election days), with half-day support.
- Balance checks that reserve pending requests, overlap detection, and a supporting-document rule for sick leave longer than two days.
- Manager approval and rejection (a reason is required to reject), cancellation with automatic balance reversal, and a team leave view.
- A leave ledger: every accrual, grant, deduction, reversal, adjustment and forfeit is a row, so balances are fully auditable. Ledger rows cannot be edited or deleted in the admin; corrections are new adjustment rows.

**Timesheets**
- One timesheet per employee per week (Monday to Sunday), entered as a project-by-day grid.
- Validation for hours per entry, a 16-hour daily cap across projects, and dates within the week.
- Expected hours per week that account for public holidays and approved leave.
- Draft, submitted, approved and rejected states. Submitted timesheets are locked, and rejected ones reopen for correction.

**Reports** (`/reports/`, for managers, delegates and HR)
- Utilisation by department (logged hours against capacity), hours by project with billable share, and leave earned, taken and remaining per leave type and person, for any date range up to a year.
- Scoped like approvals: HR sees everyone, managers and delegates see their reports, other employees get a 403. Hours come from approved timesheets only.
- Download any report as CSV, Excel (`.xlsx`, one sheet per section) or PDF from the page; exports honour the same period, department filter and access scope (`/reports/export/<csv|xlsx|pdf>/`).

**Permissions**
- Approvals follow the reporting line (an employee's `manager`). Nobody can approve their own leave or timesheet.
- Users with the `leave.change_leaverequest` or `timesheets.change_timesheet` permission (for example an HR group) can approve for everyone.

## Roles and access

Roles are derived from real authority, never stored separately: **employee**, **manager** (has direct reports), **delegate** (active approval delegation), **HR** (group `HR`), **auditor** (group `Auditor`) and **administrator** (staff). The dashboard shows each role its own section. See [docs/rbac-gap-analysis.md](docs/rbac-gap-analysis.md) for the access model, what was reviewed and the remaining risks.

Demo logins (password `demo12345`): `admin`, `manager`, `staff1`, `staff2`, `hr`, `auditor`.

## REST API

JSON API under `/api/v1/` with token authentication. It reuses the same service layer as the web app, so approval rules (manager, delegate, HR permission), balance checks and the audit trail behave identically.

```bash
# get a token (rate limited to 10 attempts a minute)
curl -X POST http://127.0.0.1:8000/api/v1/auth/token/ -H "Content-Type: application/json"      -d '{"username": "staff1", "password": "demo12345"}'

# then send it on every request
curl http://127.0.0.1:8000/api/v1/leave/balances/ -H "Authorization: Token <token>"
```

| Endpoint | Purpose |
|---|---|
| `POST/DELETE /auth/token/` | Obtain / revoke a token |
| `GET /me/` | Your employee profile |
| `GET /leave/types/`, `GET /projects/` | Reference data |
| `GET /activity/` | Activity feed for you and your team (`?type=leave\|timesheet\|delegation`, `?scope=mine\|team`) |
| `GET /leave/calendar/` | Availability: who is away in `?start=&end=` (max 100 days), filtered by `scope`, `employee`, `department`, `status` |
| `GET /leave/balances/` | Balance, pending and available days per leave type |
| `GET/POST /leave/requests/` | List yours (`?scope=approvals` for those you may decide, `?status=`) or submit (JSON or multipart) |
| `POST /leave/requests/{id}/approve|reject|cancel/` | Decide or cancel, with an optional `{"comment": ""}` |
| `GET /timesheets/`, `GET /timesheets/week/?date=` | Your timesheets, or the one for a given week (created on demand) |
| `PUT /timesheets/{id}/entries/` | Save grid cells `{"entries": [{project, date, hours, notes}]}`; zero hours clears one |
| `POST /timesheets/{id}/submit|approve|reject/` | Timesheet workflow |

Errors are JSON: `{"detail": "..."}` with 400 for rule violations, 401 without a valid token, 403 when not allowed and 404 for items you cannot see.

## Scheduled jobs

Run this once a day (cron, Windows Task Scheduler, or Celery beat later):

```bash
python manage.py run_leave_jobs
```

It credits monthly accruals for the last completed month and processes cycle rollovers (upfront grants and carry-over forfeits). Both steps are idempotent, so running it more than once does no harm. Use `--as-of YYYY-MM-DD` to back-fill.

## Project layout

```
config/        settings and URL routing
people/        Department, Employee, working-day and holiday utilities, demo seed command
leave/         LeaveType, LeaveRequest, LeaveLedgerEntry, services.py (all leave rules)
timesheets/    Project, Timesheet, TimesheetEntry, services.py (all timesheet rules)
templates/     server-rendered pages
tests/         unit and view tests
```

Business rules live in each app's `services.py`, so the views stay thin and the rules are easy to test or reuse from an API later.

## Leave defaults in the demo data

| Type | Entitlement | Method | Cycle | Carry-over |
|---|---|---|---|---|
| Annual | 15 days | 1.25 days per month | 12 months | up to 5 days |
| Sick | 30 days | granted upfront | 36 months | none |
| Family responsibility | 3 days | granted upfront | 12 months | none |
| Study | 5 days | granted upfront | 12 months | none |
| Unpaid | n/a | not tracked | n/a | n/a |

These follow common BCEA minimums for a five-day week, but company policy and employment contracts vary. Check them with HR before going live. Two simplifications to be aware of: the BCEA allows one day of sick leave per 26 days worked during the first six months of employment (the starter grants the full cycle upfront), and annual leave carry-over rules are often set by company policy rather than law.

## License

Copyright (c) 2026 Calvin Molapo. Released under the [MIT License](LICENSE).
