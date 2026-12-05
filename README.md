# School Transport System (STS)

## Running Locally
```
python sts-platform/app.py
```
Open: http://localhost:5001. No accounts are seeded; create a super admin with
`python sts-platform/scripts/reset_superadmin_password.py` and register a school
from the public registration page.

## Ride-hailing database
The complete ride-hailing schema from the project specification is maintained in
`migrations/001_ride_hailing_schema.sql` under the PostgreSQL schema `ride_hailing`.
It includes PostGIS geography columns, spatial indexes, all ride, matching, tracking,
safety, support, verification, notification, and admin tables. Keeping it in a separate
PostgreSQL schema avoids collisions with the existing school transport tables.

Ride-hailing deployment requires PostgreSQL 15+ with PostGIS, `pgcrypto`, and `citext`.
Set `DATABASE_URL` to that PostgreSQL instance; the platform start script applies
`migrations/001_ride_hailing_schema.sql` (idempotent) before starting the app. Without a
PostgreSQL connection, the school app still starts on SQLite, but ride-hailing is unavailable.

Ride-hailing is off unless `RIDE_HAILING_ENABLED=1` is set. Keep it off, or restricted to
administrators, until the Phase 7 checks in the master plan pass.

The ride portal is available at `/rides`, `/rides/driver`, and `/rides/admin` once enabled;
the first ride administrator is created at `/rides/setup` by the platform super admin.
Before accepting trips, configure a service area and vehicle types, set fares, and review
drivers and vehicles. Driver documents must use private storage keys and checksums; do not
store identity files in the application database.

### Required environment variables

| Variable | Purpose |
| --- | --- |
| `SECRET_KEY` | Required in production. The app refuses to start without it instead of using the old fallback key. |
| `DATABASE_URL` | PostgreSQL 15+ with PostGIS for ride-hailing; omit to run the school app on SQLite. |
| `SUPERADMIN_USERNAME`, `SUPERADMIN_PASSWORD` | Optional first-boot super-admin bootstrap (password at least 12 characters). No default account is created. |
| `STS_COOKIE_SECURE` | `1` or `0` to force secure cookies; defaults to on when hosted. |
| `RIDE_HAILING_ENABLED` | `1` enables the ride-hailing module; any other value keeps it off. |
| `SUPER_REQUIRE_2FA` | Defaults to on when hosted: a super-admin login without an enrolled authenticator is restricted to the 2FA setup endpoints until enrolled. `0` restores optional 2FA. |
| `SUPER_2FA_ENROLL_TOKEN` | When set, first super-admin 2FA enrollment must supply this value as `enroll_token` — a password thief cannot read the hosting environment, so enrollment (and re-enrollment after disable) is gated out-of-band. Without it enrollment still works but fires an alert. Set this on Render before enrolling 2FA. |
| `GPS_HISTORY_CLEANUP_ENABLED` | Defaults to on when hosted: background thread deletes GPS history older than the retention window every 24 h. `0` disables. |
| `ALERT_WEBHOOK_URL` | Optional Slack-compatible webhook; when set, unhandled 500s, cleanup failures and 2FA enable/disable events post an alert (deduped 5 min per title). |
| `DISABLE_PERSISTENT_LOGIN_THROTTLE` | Testing only: `1` keeps the login failure counter in memory instead of persisting it in the `auth_state` table (where it survives restarts). Never set on a hosted deployment. |

### Recovering the platform super-admin password

There is no self-service password reset because the platform has no verified email or SMS
recovery channel. An authorized deployment operator can run
`python sts-platform/scripts/reset_superadmin_password.py` from the repository root, or
`python scripts/reset_superadmin_password.py` from `sts-platform`. The script targets
`DATABASE_URL` and refuses to touch a local SQLite database unless
`STS_ALLOW_SQLITE_RESET=1` is set. It prompts for the username and a new password without
echoing the password, and can create the account if it does not exist. Do not share the new
password in chat.

The API uses a recent route-cache entry when one is available. If no routing provider has
populated the cache, distance and duration estimates fall back to straight-line distance
and are approximate. The supplied ride schema intentionally has no payment processing.
Web sign-in uses signed Flask sessions; OTP delivery, mobile refresh-token flows, push
delivery, private document storage, and a live routing provider must be configured
separately before relying on those services in production.

## Super-admin security
Production deployments must set a strong `SECRET_KEY`; hosted deployments refuse to start
without it. No default super-admin password is created or logged.

To bootstrap a new database, set `SUPERADMIN_INITIAL_PASSWORD` (12–128 characters) and,
optionally, `SUPERADMIN_USERNAME` (defaults to `superadmin`) before startup, then remove
them. To rotate an existing Render account without shell access, set
`SUPERADMIN_RESET_PASSWORD` in the service environment, wait for the deploy, then remove it
and wait for the follow-up deploy. The app never logs the value. See
[Recovering the platform super-admin password](#recovering-the-platform-super-admin-password)
for the interactive alternative.

## Deploying

### Render
1. Create an account at https://render.com and push this repository to GitHub.
2. New → Web Service → connect the repository, root directory `sts-platform`.
3. Build command: `pip install -r requirements.txt`.
4. Start command: `python scripts/start_railway.py`. It applies the ride schema,
   initialises the database once, then starts Gunicorn on `$PORT`.
5. Set the environment variables above; do not rely on generated defaults for `SECRET_KEY`.
6. Free instances sleep after inactivity and wake on the next request. Keeping the app
   always running requires a paid instance type; no start command can change that.

### Oracle Cloud Always Free VM
An always-on Ubuntu 24.04 VM (Ampere A1, 1 OCPU / 6 GB) running the same start script
behind Caddy with automatic HTTPS. The VM is stateless; all data stays in the Neon
database. Full console click-through, verification and cutover steps live in
[`deploy/oracle/README.md`](deploy/oracle/README.md).

## Backups

Take an encrypted copy of the live database and keep it off the machine that runs the app:

```
python scripts/backup_production.py --url-file C:/Users/you/sts-backups/db_url.txt \
    --bundle-repo . --keep 30
```

- The database URL is read from `--url-file` or `STS_BACKUP_DB_URL` and is never printed.
  Keep that file outside the repository and out of any sync folder that is not private.
- The script runs `pg_dump --format=custom`, verifies the archive with `pg_restore --list`,
  writes a SHA-256 sidecar, encrypts with GPG AES-256 (`STS_BACKUP_PASSPHRASE` or a prompt),
  deletes the plaintext, and prunes older backups.
- `--bundle-repo .` also stores an encrypted `git bundle` of the code next to the dump.
- Prove a backup opens before you need it: create an empty scratch database, then run
  `python scripts/restore_backup.py --backup <file>.dump.gpg` with `STS_RESTORE_DB_URL`
  set to that scratch database. It refuses to restore into a database that already has tables.
- Copy the `sts-*.dump.gpg`, `sts-*.sha256`, `sts-repo-*.bundle.gpg`, and `sts-*.json` files
  to two offline media (external disk plus an encrypted cloud folder). A backup on the
  same machine or same cloud account as the app does not survive an account compromise.
- Schedule it with Windows Task Scheduler, for example daily at 20:00:
  `schtasks /Create /SC DAILY /TN "STS backup" /ST 20:00 /TR "python C:\path\to\school-transport\scripts\backup_production.py --url-file C:\Users\you\sts-backups\db_url.txt --bundle-repo C:\path\to\school-transport"`
- `sts-platform/scripts/cleanup_gps_history.py` deletes old GPS rows; it is not a backup.

## Admin Features
- Set school name
- Activate/deactivate morning routes
- Add/edit/delete teachers and routes
- Generate daily duty roster (auto-skips weekends)
- Mark absent → auto-suggests replacements
- View full audit log
- Manage admin accounts (Coordinator / Headteacher / IT)

## Parent Pickup & Drop-off
- Parents can save separate pickup and drop-off landmarks, optionally with their current GPS coordinates.
- Pickup and drop-off alerts include a snapshot of the saved stop so later edits do not change an alert already sent.
- Drivers see the stop in the alert and can open directions in Google Maps.

## GPS Freshness
- GPS is labeled live (up to 30 seconds), delayed (up to 2 minutes), stale (up to 5 minutes), or unavailable.
- The parent tracking API, dashboard, and shared map use server-calculated freshness. Parents see a map pin only during an active school shift while tracking is live or delayed (up to 2 minutes); the pin is removed otherwise.
- Hosts can override the limits with `GPS_LIVE_MAX_AGE_SECONDS`, `GPS_DELAYED_MAX_AGE_SECONDS`, and `GPS_STALE_MAX_AGE_SECONDS`; values must be positive and ordered.
- Set `GPS_FRESHNESS_ENABLED=0` to disable freshness classification while retaining the legacy tracking state.
- Driver location updates require active tracking, valid coordinates, and are limited to one update per five seconds per driver. `GPS_LOCATION_UPDATE_GUARDS_ENABLED=0` disables these update guards; `GPS_MIN_UPDATE_INTERVAL_SECONDS` changes the interval.
- Location history stores server time separately from nullable device time, accuracy (meters), and vehicle details. It is available only through the school-admin or platform-admin API.
- Startup adds the nullable history columns and `(driver_id, timestamp)` index idempotently. Back up the production database before deploying this schema change; migration testing must use a copy, not the live database.
- History older than `GPS_HISTORY_RETENTION_DAYS` (default 90) is deleted automatically: hosted runs start a background cleanup thread every 24 h (`GPS_HISTORY_CLEANUP_ENABLED` defaults to on when hosted, off locally). A one-off run remains available with `python sts-platform/scripts/cleanup_gps_history.py`; re-running it is safe.
- Driver phones persist failed updates in an ordered, per-driver IndexedDB queue and retry without removing an item until the server accepts it. `GPS_PHONE_QUEUE_ENABLED=0` restores direct, non-queued sending.

## Allocation Rules
1. Teacher who worked yesterday is rested today
2. Teacher must rotate through ALL routes before repeating any
3. No teacher dominates a single route
4. Morning routes only run when activated by admin
