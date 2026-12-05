# Release readiness — evidence checklist

Scoring follows the AI-First Engineering Playbook Part 7: PASS / FAIL / NOT VERIFIED per
item, with dated evidence. Update this sheet with every release.

Last verified: 2026-12-04 by VIN B with Qoder (repo `main` @ `5c71f22`).
Live: https://mytransport.onrender.com (Render free service, Postgres + PostGIS).

## 1. Data and money

| Item | Verdict | Evidence |
| --- | --- | --- |
| Schema versioned | PASS | Alembic `migrations/`; models in `sts-platform/app.py`; tests boot clean schemas |
| Payment records integrity | PASS | M-Pesa references reconciled server-side, duplicate references rejected (`tests/test_payment_integrity.py`, 111 tests + 23 subtests green 2026-12-04) |
| Plan/trial state server-authoritative | PASS | Role/plan checks in backend before privileged screens; client never declares paid state |
| Backup + restore drill | PASS | `scripts/backup_production.py` run 2026-11-21 and 2026-11-23: encrypted dumps + SHA-256 sidecars + git bundle in `C:\Users\bevin\sts-backups\` (`sts-neon-20261123T184445.dump.gpg`); restore drill into a scratch database recorded `identical: true` (`restore-drill-neon-20261123T184445.json`) |
| Backup schedule + freshness | PASS | Windows scheduled task "STS backup" (daily 20:00, wrapper `C:\Users\bevin\sts-backups\run_sts_backup.cmd`, allows battery start) verified by manual trigger 2026-12-04: task itself wrote `sts-20261204T174833.dump.gpg`; fresh dumps also taken 2026-12-04 (405 TOC entries, SHA-256 sidecars). Second copy of the encrypted dumps mirrored to `D:\backups\sts\` 2026-12-04 (SHA-256 re-verified from the copies); both volumes are the same laptop — moving a set to an external disk remains an owner task (`scripts/backup_external_media.ps1` mirrors both folders to a USB disk with SHA-256 verification from the copies; smoke-tested 2026-12-04, exit 0) |

## 2. Security and privacy

| Item | Verdict | Evidence |
| --- | --- | --- |
| School isolation | PASS | Every school-scoped query filters by school; cross-school probes in `tests/test_school_isolation.py` |
| Auth hardening | PASS | Password/passcode login for all roles + super-admin TOTP 2FA (`test_super_2fa.py`); login throttling per username/school-code (memory cache + durable `auth_state` rows so windows survive restarts; disable with `DISABLE_PERSISTENT_LOGIN_THROTTLE` for tests only) and — added 2026-12-04 — registration throttling on `/api/parent/register`, `/api/register` and both ride auth endpoints (`test_login_throttle.py`, `test_shield_hardening.py`); password policy (`test_password_policy.py`); no insecure secret fallback when hosted (`sts-platform/app.py` bootstrap, `test_bootstrap_security.py`). Note: login is NOT phone+OTP — passcode/password only |
| CSRF + super-admin 2FA | PASS | `tests/test_csrf.py`, `tests/test_super_2fa.py`; from 2026-12-04 enforcement is ON when hosted (`SUPER_REQUIRE_2FA`): a super login without an enrolled authenticator gets a pending session that can only reach `/api/super/2fa/*` until enrolled (gate test in `test_shield_hardening.py`); enable/disable fire operator alerts. Round 3 adds an out-of-band enrollment gate: when `SUPER_2FA_ENROLL_TOKEN` is set, first (and post-disable) enrollment must present it, so a password-only attacker cannot enroll their own authenticator; without the env var enrollment proceeds but alerts. Owner action: set the token on Render before enrolling |
| Output escaping (XSS) | PASS (round 3 fix) | 2026-12-04 assurance pass found stored-XSS sinks in `driver.html` (raw API-fed name/phone interpolated into inline `onclick` handlers); all such strings now pass through `escapeHtml`, call/SMS buttons moved to data-attribute + `addEventListener` binding, `acknowledgeAlert` coerced to `Number`; regression guard test in `test_shield_hardening.py`. Remaining: CSP still allows `'unsafe-inline'` — nonce migration is the follow-up hardening item |
| Credential minimisation | PASS | Teacher `teaching_code` (a login credential) removed from the parent `track-bus` payload and parent UI 2026-12-04; regression test asserts the code never appears in the parent response (`tests/test_shield_hardening.py`) |
| Headers + CORS scope | PASS | CSP added via `security_headers` (default-src 'self'; unpkg Leaflet + OSM tiles allowlisted; frame-ancestors none; form-action 'self'); wildcard `CORS(app)` removed and flask-cors dropped from requirements — no `Access-Control-Allow-Origin` on any response (test) |
| Location retention enforcement | PASS (code) | Cleanup defaults ON when hosted (`GPS_HISTORY_CLEANUP_ENABLED`, app config) and a daemon thread runs `cleanup_location_history()` every 24 h on Render; 90-day retention; unit test proves old rows deleted / recent kept (`tests/test_shield_hardening.py`) — live first-run count to be confirmed after deploy |
| Teacher passcode storage | PASS | 2026-12-04: `Teacher.passcode` widened to `String(256)`; create/update/login all store `generate_password_hash`; legacy plaintext upgraded transparently on next successful login (`teacher_passcode_matches` keeps the compare-digest fallback until then); startup migration `ALTER TABLE teacher ALTER COLUMN passcode TYPE VARCHAR(256)` on Postgres; live scan 2026-12-04 confirmed 0 teachers / 0 plaintext rows before migration — tests in `test_shield_hardening.py` |
| Admin username uniqueness | PASS | 2026-12-04: `SchoolAdmin.username` `unique=True` + startup `CREATE UNIQUE INDEX ux_school_admin_username`; duplicate pre-checks return 400 in `/api/register` and `super_create_school`; live scan confirmed 0 admins / 0 duplicates before the index — test in `test_shield_hardening.py` |
| Location minimisation | PASS (by design) | GPS is collected from driver sessions on active trips only; parent/teacher locations never stored (`tests/test_driver_location_updates.py`, `test_gps_history.py`) |
| Privacy policy live | PASS | `/privacy` deployed 2026-12-04 (commit `5c71f22`), linked from landing footer; noindex |
| No secrets in repo | PASS | CI secret scan added 2026-12-04 (validated zero hits on tracked files); `.env` untracked |

## 3. Quality and resilience

| Item | Verdict | Evidence |
| --- | --- | --- |
| Automated tests | PASS | `python -m pytest tests -q` → 128 passed + 23 subtests (2026-12-04, incl. shield hardening, persistent-throttle, XSS-guard and 2FA-enrollment-gate tests), hermetic in-memory SQLite |
| CI enforced | PASS | `.github/workflows/ci.yml` (Python 3.12, pinned deps, pytest + secret scan; pip-audit job added 2026-12-04) first run green 2026-12-04, Actions run 47319052943 |
| Dependency pinning | PASS | `sts-platform/requirements.txt` fully `==` pinned; CI `pip-audit` job added 2026-12-04 (local run: no known vulnerabilities, so the job starts green) |
| Load behavior | PASS (DB tier) | 2026-12-04 synthetic multi-school benchmark (`scripts/lab_capacity_seed.sql` + `lab_capacity_bench.sql`) on an isolated `sts_scratch` database restored from the 2026-12-04 production dump: 100 schools / 2,000 teachers / 20,000 parents / 2.4 M GPS rows. p50/p95 server-side: admin login 0.011/0.028 ms · dashboard 0.069/0.088 ms · GPS freshness per school 3.1/4.1 ms (heaviest) · parent 60-point trail 0.013/0.044 ms · roster 90-day 0.014/0.049 ms · route fan-out 1.1/1.4 ms · GPS insert 0.014/0.043 ms. Caveats: single session, warm cache, excludes network RTT (~50–100 ms per request from Kenya dominates perceived latency) and concurrent HTTP load; app tier covered separately by fee's 25,000-learner capacity doc |
| Error alerting | IN PROGRESS | 2026-12-04: `send_alert()` posts to `ALERT_WEBHOOK_URL` (5-min dedup, daemon thread) on unhandled 500s and on super-admin 2FA enable/disable — webhook URL itself still to be created by the owner; alerting is a no-op until set |

## 4. Operations

| Item | Verdict | Evidence |
| --- | --- | --- |
| One-command deploy | PASS | Push to `main` → Render auto-deploy; verified after `5c71f22` |
| Rollback procedure | PASS | `git revert` → push → Render redeploys (stateless app; schema changes need the matching downgrade) |
| Incident plan | PASS (minimum) | Single owner: VIN B (bevin3360@gmail.com, +254 753 538 323). First move: reproduce read-only against live; never hand-edit production rows |
| Credential ownership | PASS | Owner holds GitHub, Render, and M-Pesa/Daraja references personally; agents prepare, owner acts |
| Staging separation | NOT VERIFIED | No second environment; pilot checklist in `docs/pilot/` runs against a separate free instance instead |

## 5. Release process

| Item | Verdict | Evidence |
| --- | --- | --- |
| Change record | PASS | Per-change commits on `main` |
| Pilot with real schools | IN PROGRESS | Pilot materials `docs/pilot/`; first tracked trip with a real school not yet recorded |
| App Store / TestFlight | NOT VERIFIED | PWA install works; native wrapper and App Store Connect privacy entry not started |

## Verdict

Pilot tier is met on security and quality evidence (CI first run green 2026-12-04).
Production tier is blocked on: a backup copy on separate physical media (mirrors today
cover same-laptop volumes), alerting, a completed school pilot, and (recommended during
pilot) a concurrent-request test — the 2026-12-04 DB-tier benchmark already passed at
100-school scale. Close each item here with a date and evidence reference.
