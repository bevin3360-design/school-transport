# AGENTS.md — My School Transport

Working agreement for any human or AI agent changing this repository. Read this before
writing code. When this file and a quick hunch disagree, this file wins.

## What this project is

Live school-bus tracking for Kenyan schools: admins manage routes and rosters, drivers
check in and stream GPS, parents follow the bus. Flask + SQLAlchemy, Postgres/PostGIS in
production and in-memory SQLite in tests. One codebase serves many schools, separated by
a per-school code; auth is phone + OTP. Billing is monthly KES plans paid by M-Pesa
(reference-based, reconciled manually).

**The deployed app is `sts-platform/app.py`.** The root `app.py` is a thin shim that
loads it; stale root copies of modules are not what runs — never "fix" those instead.

## Commands

| Task | Command |
| --- | --- |
| Run locally | `python start.py` (env: `SECRET_KEY`, optional `DATABASE_URL`) |
| Test suite | `python -m pytest tests -q` — hermetic, in-memory SQLite |
| Migrations | `flask db migrate/upgrade` in `migrations/` (Alembic) |
| Production | Render blueprint `render.yaml` → `sts-platform/scripts/start_railway.py` (gunicorn) |

`python -m pytest tests -q` must be green before any commit. CI
(`.github/workflows/ci.yml`) runs it plus a secret scan.

## Hard rules

1. **Audit before coding.** Inspect the existing behavior first, change the smallest
   surface, no opportunistic rewrites.
2. **School isolation is absolute.** Every query a school-scoped role can trigger must
   filter by school id/code, and `tests/test_school_isolation.py` must gain a case for
   any new cross-school surface. A parent from school A must not see school B even by ID
   guessing.
3. **Money is server-authoritative.** Plan limits, trial state, and payment records are
   computed in backend code; clients never assert their own paid state. Keep payment
   writes idempotent against duplicate M-Pesa references
   (`tests/test_payment_integrity.py`).
4. **Tracking is bus-only.** Never add location collection from parent or teacher
   devices; GPS streams come from driver sessions on active trips only.
5. **Security guards stay on.** CSRF protection (`tests/test_csrf.py`), super-admin 2FA
   (`tests/test_super_2fa.py`), login throttling (`tests/test_login_throttle.py`), and
   the password policy (`tests/test_password_policy.py`) may be relaxed only by an
   explicit, deliberate request. `SECRET_KEY` has no fallback in hosted/production mode.
6. **Never print, log, or paste secrets.** `.env*`, `DATABASE_URL`, OTPs, and M-Pesa
   credentials move only through named local files or the hosting dashboard. Backup
   dumps contain real learner/parent data — never share or upload them.
7. **Dependencies stay pinned.** `sts-platform/requirements.txt` uses exact `==`
   versions; bump them deliberately and rerun the suite.
8. **Tests are the release evidence.** New behavior needs a pytest case; don't weaken a
   test to make code pass.

## Layout

- `sts-platform/app.py` — the whole deployed Flask app (routes, models, auth, jobs).
- `sts-platform/templates/` — server-rendered pages (landing, privacy, role dashboards).
- `sts-platform/static/` — css/js/icons, including the PWA manifest and service worker.
- `tests/` — pytest suites; `conftest.py` points imports at `sts-platform/`.
- `deploy/` — operational docs and tooling (`deploy/oracle/` covers the live-data audit).
- `docs/` — pilot materials and `docs/release-readiness.md` (update it with every release).
- Root `app.py` — guarded compatibility shim (loads the deployed app; proven by `tests/test_root_entrypoint.py`).
- Root `render.yaml` — the live Render blueprint (rootDir `sts-platform`). There is deliberately ONE copy of all app code: `sts-platform/`.
- Root `scripts/backup_production.py` / `restore_backup.py` — the scheduled local backup tooling (README).

## Communication

Summarize changes as: what broke or was asked, what changed, how it is proven (test
names / commands run). Never claim "tested" for something not actually executed.
