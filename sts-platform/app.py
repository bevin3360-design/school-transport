"""
SCHOOL TRANSPORT SYSTEM — Multi-Tenant Platform v2
Owner: Super Admin controls all schools
Payment: M-Pesa to 0753538323
Trial: 30 days free per school
"""
from flask import Flask, render_template, request, jsonify, session, redirect, url_for
from flask_wtf.csrf import CSRFProtect, generate_csrf
from markupsafe import escape
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime, date, timedelta, timezone
from functools import wraps
import math
import os, re, hmac, json, secrets, threading, time
import pyotp
from sqlalchemy import inspect, text
from sqlalchemy.pool import StaticPool
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from extensions import db

app = Flask(__name__)

SECRET_KEY = os.environ.get('SECRET_KEY', '').strip()
IS_HOSTED = bool(os.environ.get('RAILWAY_ENVIRONMENT') or os.environ.get('RENDER'))
if not SECRET_KEY:
    if IS_HOSTED or os.environ.get('FLASK_ENV') == 'production':
        raise RuntimeError(
            'SECRET_KEY must be set in the hosting environment. Refusing to start '
            'with a known fallback key.'
        )
    SECRET_KEY = secrets.token_hex(32)
    print('WARNING: SECRET_KEY is not set; using a random per-process key. '
          'Sessions will not survive a restart.', flush=True)
app.config['SECRET_KEY'] = SECRET_KEY

_cookie_secure = os.environ.get('STS_COOKIE_SECURE')
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=(
        _cookie_secure == '1' if _cookie_secure is not None else IS_HOSTED
    ),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
)

app.config.update(
    GPS_LIVE_MAX_AGE_SECONDS=int(os.environ.get('GPS_LIVE_MAX_AGE_SECONDS', '30')),
    GPS_DELAYED_MAX_AGE_SECONDS=int(os.environ.get('GPS_DELAYED_MAX_AGE_SECONDS', '120')),
    GPS_STALE_MAX_AGE_SECONDS=int(os.environ.get('GPS_STALE_MAX_AGE_SECONDS', '300')),
    GPS_FRESHNESS_ENABLED=os.environ.get('GPS_FRESHNESS_ENABLED', '1').strip().lower()
    not in ('0', 'false', 'off'),
    GPS_LOCATION_UPDATE_GUARDS_ENABLED=os.environ.get(
        'GPS_LOCATION_UPDATE_GUARDS_ENABLED', '1'
    ).strip().lower() not in ('0', 'false', 'off'),
    GPS_MIN_UPDATE_INTERVAL_SECONDS=int(
        os.environ.get('GPS_MIN_UPDATE_INTERVAL_SECONDS', '5')
    ),
    GPS_HISTORY_RETENTION_DAYS=int(
        os.environ.get('GPS_HISTORY_RETENTION_DAYS', '90')
    ),
    GPS_HISTORY_CLEANUP_ENABLED=os.environ.get(
        'GPS_HISTORY_CLEANUP_ENABLED', '1' if IS_HOSTED else '0'
    ).strip().lower() not in ('0', 'false', 'off'),
    SUPER_REQUIRE_2FA=os.environ.get(
        'SUPER_REQUIRE_2FA', '1' if IS_HOSTED else '0'
    ).strip().lower() not in ('0', 'false', 'off'),
    GPS_PHONE_QUEUE_ENABLED=os.environ.get(
        'GPS_PHONE_QUEUE_ENABLED', '1'
    ).strip().lower() not in ('0', 'false', 'off'),
    PERSISTENT_LOGIN_THROTTLE=os.environ.get(
        'DISABLE_PERSISTENT_LOGIN_THROTTLE', ''
    ).strip().lower() not in ('1', 'true', 'on'),
)
if not (
    0 < app.config['GPS_LIVE_MAX_AGE_SECONDS']
    <= app.config['GPS_DELAYED_MAX_AGE_SECONDS']
    <= app.config['GPS_STALE_MAX_AGE_SECONDS']
):
    raise RuntimeError(
        'GPS freshness limits must be positive and ordered: live <= delayed <= stale.'
    )
if app.config['GPS_MIN_UPDATE_INTERVAL_SECONDS'] <= 0:
    raise RuntimeError('GPS_MIN_UPDATE_INTERVAL_SECONDS must be positive.')
if app.config['GPS_HISTORY_RETENTION_DAYS'] <= 0:
    raise RuntimeError('GPS_HISTORY_RETENTION_DAYS must be positive.')


def gps_location_timestamp(driver):
    if not driver:
        return None
    latest_history = LocationHistory.query.filter_by(
        driver_id=driver.id
    ).order_by(
        LocationHistory.timestamp.desc(), LocationHistory.id.desc()
    ).first()
    if latest_history and latest_history.device_time:
        return latest_history.device_time
    return driver.last_location_update


def get_gps_location_state(driver, enabled=True, now=None, location_timestamp=None):
    if (not enabled or not driver or not driver.is_tracking
            or driver.current_latitude is None or driver.current_longitude is None):
        return 'unavailable'

    if not app.config['GPS_FRESHNESS_ENABLED']:
        return 'live'
    if location_timestamp is None:
        location_timestamp = gps_location_timestamp(driver)
    if not location_timestamp:
        return 'unavailable'
    age = (
        (now or datetime.now(timezone.utc).replace(tzinfo=None))
        - location_timestamp
    ).total_seconds()
    if age < 0:
        return 'unavailable'
    if age <= app.config['GPS_LIVE_MAX_AGE_SECONDS']:
        return 'live'
    if age <= app.config['GPS_DELAYED_MAX_AGE_SECONDS']:
        return 'delayed'
    if age <= app.config['GPS_STALE_MAX_AGE_SECONDS']:
        return 'stale'
    return 'unavailable'


def gps_location_payload(driver, enabled=True):
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    location_timestamp = driver.last_location_update if driver else None
    if app.config['GPS_FRESHNESS_ENABLED']:
        location_timestamp = gps_location_timestamp(driver)
    state = get_gps_location_state(
        driver, enabled=enabled, now=now, location_timestamp=location_timestamp
    )
    payload = {'location_state': state, 'location_age_seconds': None}
    if location_timestamp:
        age = (now - location_timestamp).total_seconds()
        if age >= 0:
            payload['location_age_seconds'] = int(age)
    if state in ('live', 'delayed'):
        payload.update(
            latitude=driver.current_latitude,
            longitude=driver.current_longitude,
        )
    return payload

def iso_utc(value):
    """Naive timestamps in the DB are UTC; mark them so browsers show local time."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.isoformat() + 'Z'
    return value.astimezone(timezone.utc).isoformat()


csrf = CSRFProtect(app)
# Tests opt out through the environment; production keeps protection on.
app.config['WTF_CSRF_ENABLED'] = os.environ.get('STS_DISABLE_CSRF') != '1'

@app.after_request
def add_csrf_to_pages(response):
    """Expose the session token and the fetch helper to every HTML page."""
    if (response.mimetype != 'text/html' or response.status_code != 200
            or request.path.startswith('/static/')):
        return response
    html = response.get_data(as_text=True)
    if '</head>' not in html or 'name="csrf-token"' in html:
        return response
    token = escape(generate_csrf())
    html = html.replace(
        '</head>',
        f'<meta name="csrf-token" content="{token}">'
        '<script src="/static/js/csrf.js"></script></head>',
        1,
    )
    response.set_data(html)
    return response

# ── DATABASE: PostgreSQL in production, SQLite locally ──
DATABASE_URL = os.environ.get('DATABASE_URL', '').strip()

if DATABASE_URL:
    if DATABASE_URL.startswith('postgres://'):
        DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)
    is_postgres = DATABASE_URL.startswith('postgresql')
    if is_postgres and not DATABASE_URL.startswith('postgresql+psycopg://'):
        DATABASE_URL = DATABASE_URL.replace(
            'postgresql://', 'postgresql+psycopg://', 1
        )
    app.config['SQLALCHEMY_DATABASE_URI'] = DATABASE_URL
    if is_postgres:
        # PostGIS may be installed in ride_hailing rather than public; keep both
        # on the search_path so ST_* functions and the geometry type resolve.
        # Neon suspends idle computes and drops their sockets, so probe pooled
        # connections before handing them to a request.
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            'connect_args': {'options': '-csearch_path=public,ride_hailing'},
            'pool_pre_ping': True,
        }
    elif ':memory:' in DATABASE_URL:
        # Every SQLite :memory: connection is a separate database; a shared
        # pool keeps the whole process on one in-memory DB.
        app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
            'poolclass': StaticPool,
            'connect_args': {'check_same_thread': False},
        }
else:
    # No DATABASE_URL — use SQLite (works on Render free tier too)
    db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           'instance', 'sts_platform.db')
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    app.config['SQLALCHEMY_DATABASE_URI'] = f'sqlite:///{db_path}'

app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)

# ── PAYMENT CONFIG ──────────────────────
MPESA_NUMBER = "0753538323"
MPESA_NAME   = "KEVIN OGUTU"
PLANS = {
    'basic':    {'name': 'Basic',    'price': 500,  'teachers': 10, 'routes': 4},
    'standard': {'name': 'Standard', 'price': 1500, 'teachers': 20, 'routes': 8},
    'premium':  {'name': 'Premium',  'price': 3000, 'teachers': 999,'routes': 999},
}
TRIAL_DAYS = 30

# ════════════════════════════════════════
# MODELS
# ════════════════════════════════════════

class School(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    name          = db.Column(db.String(200), nullable=False)
    code          = db.Column(db.String(20), unique=True, nullable=False)
    email         = db.Column(db.String(120))
    phone         = db.Column(db.String(20))
    county        = db.Column(db.String(100))
    plan          = db.Column(db.String(20), default='basic')
    status        = db.Column(db.String(20), default='trial')  # trial/active/expired/suspended
    trial_start   = db.Column(db.Date, default=date.today)
    trial_end     = db.Column(db.Date)
    subscription_end = db.Column(db.Date)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    morning_active = db.Column(db.Boolean, default=False)
    evening_active = db.Column(db.Boolean, default=False)
    public_link   = db.Column(db.String(300), default='')

    def is_active(self):
        today = date.today()
        if self.status == 'trial':
            return today <= (self.trial_end or today)
        if self.status == 'active':
            return today <= (self.subscription_end or today)
        return False

    @property
    def subscription_lapsed(self):
        return self.status in ('trial', 'active') and not self.is_active()

    @property
    def effective_status(self):
        return 'expired' if self.subscription_lapsed else self.status

    def days_remaining(self):
        today = date.today()
        if self.status == 'trial':
            end = self.trial_end or today
        elif self.status == 'active':
            end = self.subscription_end or today
        else:
            return 0
        return max(0, (end - today).days)

class SchoolAdmin(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    school_id     = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    username      = db.Column(db.String(80), nullable=False, unique=True)
    password_hash = db.Column(db.String(200), nullable=False)
    role          = db.Column(db.String(50), default='coordinator')
    school        = db.relationship('School', backref='admins')

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

class Teacher(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    school_id     = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    name          = db.Column(db.String(120), nullable=False)
    teaching_code = db.Column(db.String(20), nullable=False)
    passcode      = db.Column(db.String(256), nullable=False)
    active        = db.Column(db.Boolean, default=True)
    authorised    = db.Column(db.Boolean, default=False)
    school        = db.relationship('School', backref='teachers')

class Route(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    school_id  = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    name       = db.Column(db.String(100), nullable=False)
    description= db.Column(db.String(200))
    is_morning = db.Column(db.Boolean, default=False)
    active     = db.Column(db.Boolean, default=True)
    school     = db.relationship('School', backref='routes')

class DutyAssignment(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    school_id  = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('teacher.id'), nullable=False)
    route_id   = db.Column(db.Integer, db.ForeignKey('route.id'), nullable=False)
    duty_date  = db.Column(db.Date, nullable=False)
    is_morning = db.Column(db.Boolean, default=False)
    status     = db.Column(db.String(20), default='assigned')
    teacher    = db.relationship('Teacher', backref='assignments')
    route      = db.relationship('Route', backref='assignments')

    __table_args__ = (
        db.UniqueConstraint('school_id', 'teacher_id', 'duty_date', 'is_morning',
                            name='ux_duty_teacher_date_shift'),
        db.UniqueConstraint('school_id', 'route_id', 'duty_date', 'is_morning',
                            name='ux_duty_route_date_shift'),
    )

class Payment(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    school_id   = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    mpesa_code  = db.Column(db.String(20), nullable=False, unique=True, index=True)
    amount      = db.Column(db.Integer, nullable=False)
    plan        = db.Column(db.String(20), nullable=False)
    phone       = db.Column(db.String(20))
    status      = db.Column(db.String(20), default='pending')  # pending/verified/rejected
    submitted_at= db.Column(db.DateTime, default=datetime.utcnow)
    verified_at = db.Column(db.DateTime)
    school      = db.relationship('School', backref='payments')

class SuperAdmin(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    username      = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(200), nullable=False)
    totp_secret   = db.Column(db.String(64))
    totp_enabled  = db.Column(db.Boolean, default=False)
    totp_recovery = db.Column(db.Text)
    auth_version  = db.Column(db.Integer, nullable=False, default=0, server_default='0')

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

class AuditLog(db.Model):
    id         = db.Column(db.Integer, primary_key=True)
    school_id  = db.Column(db.Integer, nullable=True)
    timestamp  = db.Column(db.DateTime, default=datetime.utcnow)
    user_type  = db.Column(db.String(20))
    user_name  = db.Column(db.String(120))
    action     = db.Column(db.String(300))
    ip         = db.Column(db.String(50))

class PlatformSettings(db.Model):
    id           = db.Column(db.Integer, primary_key=True)
    mpesa_number = db.Column(db.String(20),  default='0753538323')
    mpesa_name   = db.Column(db.String(100), default='KEVIN OGUTU')
    platform_name= db.Column(db.String(200), default='School Transport System')
    trial_days   = db.Column(db.Integer,     default=30)
    updated_at   = db.Column(db.DateTime,    default=datetime.utcnow)

class PasswordResetRequest(db.Model):
    id          = db.Column(db.Integer, primary_key=True)
    role        = db.Column(db.String(20), nullable=False)
    identifier  = db.Column(db.String(120), nullable=False)
    school_id   = db.Column(db.Integer, nullable=True)
    status      = db.Column(db.String(20), default='pending')
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    resolved_at = db.Column(db.DateTime, nullable=True)
    resolved_by = db.Column(db.String(200), nullable=True)

# �"��"� GPS TRACKING MODELS �"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"��"�
class Driver(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    school_id     = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    name          = db.Column(db.String(120), nullable=False)
    phone         = db.Column(db.String(20), nullable=False)
    license_number= db.Column(db.String(50))
    password_hash = db.Column(db.String(200), nullable=False)
    active        = db.Column(db.Boolean, default=True)
    # GPS tracking fields
    current_latitude  = db.Column(db.Float, nullable=True)
    current_longitude = db.Column(db.Float, nullable=True)
    is_tracking       = db.Column(db.Boolean, default=False)
    last_location_update = db.Column(db.DateTime, nullable=True)
    # Assignment
    assigned_route_id = db.Column(db.Integer, db.ForeignKey('route.id'), nullable=True)
    created_at        = db.Column(db.DateTime, default=datetime.utcnow)
    school            = db.relationship('School', backref='drivers')
    assigned_route    = db.relationship('Route', backref='drivers')

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

class Parent(db.Model):
    id            = db.Column(db.Integer, primary_key=True)
    school_id     = db.Column(db.Integer, db.ForeignKey('school.id'), nullable=False)
    name          = db.Column(db.String(120), nullable=False)
    phone         = db.Column(db.String(20), nullable=False, unique=True)
    password_hash = db.Column(db.String(200), nullable=False)
    child_name    = db.Column(db.String(120))
    child_class   = db.Column(db.String(50))
    # Link parent to a specific route their child uses
    assigned_route_id = db.Column(db.Integer, db.ForeignKey('route.id'), nullable=True)
    active        = db.Column(db.Boolean, default=True)
    phone_verified = db.Column(db.Boolean, default=False)
    created_at    = db.Column(db.DateTime, default=datetime.utcnow)
    school        = db.relationship('School', backref='parents')
    assigned_route= db.relationship('Route', backref='parents')

    def set_password(self, pw): self.password_hash = generate_password_hash(pw)
    def check_password(self, pw): return check_password_hash(self.password_hash, pw)

class ParentStop(db.Model):
    __tablename__ = 'parent_stop'
    __table_args__ = (
        db.UniqueConstraint('parent_id', 'stop_type', name='uq_parent_stop_type'),
    )
    id         = db.Column(db.Integer, primary_key=True)
    parent_id  = db.Column(db.Integer, db.ForeignKey('parent.id'), nullable=False)
    stop_type  = db.Column(db.String(20), nullable=False)
    label      = db.Column(db.String(200), nullable=False)
    latitude   = db.Column(db.Float, nullable=True)
    longitude  = db.Column(db.Float, nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    parent     = db.relationship('Parent', backref=db.backref('stops', cascade='all, delete-orphan'))

class LocationHistory(db.Model):
    """Track GPS location history for analytics and playback"""
    __table_args__ = (
        db.Index('ix_location_history_driver_timestamp', 'driver_id', 'timestamp'),
    )
    id        = db.Column(db.Integer, primary_key=True)
    driver_id = db.Column(db.Integer, db.ForeignKey('driver.id'), nullable=False)
    latitude  = db.Column(db.Float, nullable=False)
    longitude = db.Column(db.Float, nullable=False)
    timestamp = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    speed     = db.Column(db.Float, nullable=True)  # km/h
    device_time = db.Column(db.DateTime, nullable=True)
    accuracy  = db.Column(db.Float, nullable=True)  # meters
    vehicle   = db.Column(db.String(120), nullable=True)
    driver    = db.relationship('Driver', backref='location_history')

class PickupAlert(db.Model):
    """Parent alerts driver they're ready for pickup/dropoff"""
    id          = db.Column(db.Integer, primary_key=True)
    parent_id   = db.Column(db.Integer, db.ForeignKey('parent.id'), nullable=False)
    driver_id   = db.Column(db.Integer, db.ForeignKey('driver.id'), nullable=False)
    route_id    = db.Column(db.Integer, db.ForeignKey('route.id'), nullable=False)
    alert_type  = db.Column(db.String(20), nullable=False)  # 'pickup' or 'dropoff'
    status      = db.Column(db.String(20), default='pending')  # pending/acknowledged/completed
    created_at  = db.Column(db.DateTime, default=datetime.utcnow)
    acknowledged_at = db.Column(db.DateTime, nullable=True)
    parent      = db.relationship('Parent', backref='pickup_alerts')
    driver      = db.relationship('Driver', backref='pickup_alerts')
    route       = db.relationship('Route', backref='pickup_alerts')
    location    = db.relationship(
        'PickupAlertLocation', back_populates='alert', uselist=False,
        cascade='all, delete-orphan'
    )

class PickupAlertLocation(db.Model):
    alert_id   = db.Column(db.Integer, db.ForeignKey('pickup_alert.id'), primary_key=True)
    label      = db.Column(db.String(200), nullable=False)
    latitude   = db.Column(db.Float, nullable=True)
    longitude  = db.Column(db.Float, nullable=True)
    alert      = db.relationship('PickupAlert', back_populates='location')


# ════════════════════════════════════════
# HELPERS
# ════════════════════════════════════════
def log_action(school_id, user_type, user_name, action):
    db.session.add(AuditLog(
        school_id=school_id, user_type=user_type,
        user_name=user_name, action=action,
        ip=request.remote_addr))
    db.session.commit()

def sanitize(v, ml=200):
    if not v: return ''
    return re.sub(r'[<>\\]', '', str(v).strip()[:ml])

def password_error(password, username=''):
    if not isinstance(password, str) or not 8 <= len(password) <= 128:
        return 'Password must be between 8 and 128 characters'
    if not (re.search(r'[A-Za-z]', password) and re.search(r'\d', password)):
        return 'Password must include at least one letter and one number'
    if username and password.strip().lower() == str(username).strip().lower():
        return 'Password must not match the username'
    return None

LOGIN_ATTEMPT_WINDOW = 15 * 60
LOGIN_ATTEMPT_LIMIT = 8

class AuthState(db.Model):
    """Login-failure windows that survive a process restart (Render free
    tier restarts often, and a volatile counter lets an attacker reset it)."""
    key = db.Column(db.String(200), primary_key=True)
    failures = db.Column(db.Text, nullable=False, default='')

def _state_key(key):
    return f'{key[0]}|{key[1]}'[:200]

def _parse_failures(raw):
    out = []
    for chunk in (raw or '').split(','):
        chunk = chunk.strip()
        if not chunk:
            continue
        try:
            out.append(float(chunk))
        except ValueError:
            pass
    return out

_login_attempts = {}
_login_attempts_lock = threading.Lock()

def _throttle_attempts(key):
    """Failure timestamps inside the window, taking whichever store — the
    in-process cache or the durable auth_state row — has the longer history
    (both record the same sequence, so the longer one is the truth; set-union
    would collapse same-clock-tick attempts)."""
    cutoff = time.time() - LOGIN_ATTEMPT_WINDOW
    with _login_attempts_lock:
        attempts = [t for t in _login_attempts.get(key, []) if t > cutoff]
        if attempts:
            _login_attempts[key] = attempts
        else:
            _login_attempts.pop(key, None)
    if not app.config.get('PERSISTENT_LOGIN_THROTTLE'):
        return attempts
    try:
        row = db.session.get(AuthState, _state_key(key))
    except RuntimeError:
        return attempts  # no app context (test harness): memory only
    except SQLAlchemyError:
        db.session.rollback()
        return attempts
    if not row:
        return attempts
    stored = [t for t in _parse_failures(row.failures) if t > cutoff]
    if len(stored) > len(attempts):
        with _login_attempts_lock:
            _login_attempts[key] = stored
        return stored
    return attempts

def login_blocked(scope, identifier):
    key = (scope, str(identifier).strip().lower())
    if not key[1]:
        return False
    return len(_throttle_attempts(key)) >= LOGIN_ATTEMPT_LIMIT

def record_login_failure(scope, identifier):
    key = (scope, str(identifier).strip().lower())
    if not key[1]:
        return
    now = time.time()
    with _login_attempts_lock:
        attempts = [t for t in _login_attempts.get(key, []) if t > now - LOGIN_ATTEMPT_WINDOW]
        attempts.append(now)
        _login_attempts[key] = attempts
        if len(_login_attempts) > 10000:
            cutoff = now - LOGIN_ATTEMPT_WINDOW
            for k in [k for k, v in _login_attempts.items() if not v or v[-1] <= cutoff]:
                _login_attempts.pop(k, None)
    if app.config.get('PERSISTENT_LOGIN_THROTTLE'):
        try:
            skey = _state_key(key)
            row = db.session.get(AuthState, skey)
            stored = [t for t in _parse_failures(row.failures if row else '') if t > now - LOGIN_ATTEMPT_WINDOW]
            stored.append(now)
            payload = ','.join(repr(t) for t in sorted(stored))
            if row:
                row.failures = payload
            else:
                db.session.add(AuthState(key=skey, failures=payload))
            db.session.commit()
        except RuntimeError:
            pass  # no app context (test harness): memory only
        except SQLAlchemyError:
            db.session.rollback()

def clear_login_failures(scope, identifier):
    key = (scope, str(identifier).strip().lower())
    with _login_attempts_lock:
        _login_attempts.pop(key, None)
    if app.config.get('PERSISTENT_LOGIN_THROTTLE'):
        try:
            row = db.session.get(AuthState, _state_key(key))
            if row:
                db.session.delete(row)
                db.session.commit()
        except RuntimeError:
            pass  # no app context (test harness): memory only
        except SQLAlchemyError:
            db.session.rollback()

TOO_MANY_ATTEMPTS = ('Too many failed attempts. Try again in 15 minutes.', 429)

# ----------------------------------------
# OPERATOR ALERTS (ALERT_WEBHOOK_URL)
# ----------------------------------------
_alert_last_sent = {}
_alert_lock = threading.Lock()

def send_alert(title, body=''):
    """POST a short alert to ALERT_WEBHOOK_URL (Slack-compatible). Never raises."""
    webhook = os.environ.get('ALERT_WEBHOOK_URL', '').strip()
    if not webhook:
        print('[alert] ALERT_WEBHOOK_URL not configured', flush=True)
        return False
    now = time.time()
    with _alert_lock:
        if now - _alert_last_sent.get(title, 0) < 300:
            print(f'[alert] suppressed (dedup): {title}', flush=True)
            return False
        _alert_last_sent[title] = now
    msg = f'{title}\n{body}'.strip()
    # Discord webhooks reject a Slack-only "text" body, so send both keys.
    payload = json.dumps({'text': msg, 'content': msg}).encode('utf-8')

    def _post():
        # Never log the webhook URL or str(exc) — both can carry the secret.
        try:
            from urllib.request import Request, urlopen
            from urllib.error import HTTPError
            req = Request(webhook, data=payload,
                          headers={'Content-Type': 'application/json',
                                   # Discord's edge returns 403 to the default
                                   # Python-urllib User-Agent.
                                   'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; '
                                   'Win64; x64) AppleWebKit/537.36 (KHTML, like '
                                   'Gecko) Chrome/120.0 Safari/537.36'})
            try:
                resp = urlopen(req, timeout=5)
                print(f'[alert] delivered ({resp.status})', flush=True)
                resp.close()
            except HTTPError as exc:
                print(f'[alert] webhook rejected: HTTP {exc.code}', flush=True)
        except Exception as exc:
            print(f'[alert] delivery failed: {type(exc).__name__}', flush=True)

    threading.Thread(target=_post, daemon=True).start()
    return True

@app.errorhandler(500)
def handle_internal_error(exc):
    send_alert('STS 500 error', f'{type(exc).__name__}: {exc}')
    return jsonify({'error': 'Internal server error'}), 500

def verify_super_second_factor(admin, code):
    """Accept a current TOTP code or consume a one-time recovery code."""
    code = str(code or '').strip()
    if not code or not admin.totp_secret:
        return False
    try:
        if pyotp.TOTP(admin.totp_secret).verify(code, valid_window=1):
            return True
    except ValueError:
        pass
    try:
        hashes = json.loads(admin.totp_recovery or '[]')
    except ValueError:
        return False
    for stored in list(hashes):
        if check_password_hash(stored, code):
            hashes.remove(stored)
            admin.totp_recovery = json.dumps(hashes)
            return True
    return False

def get_settings():
    """Always returns the single PlatformSettings row, creating it if missing."""
    s = PlatformSettings.query.first()
    if not s:
        s = PlatformSettings()
        db.session.add(s)
        db.session.commit()
    return s

def super_session_is_current():
    """True only when the session's auth epoch still matches the account's."""
    sid = session.get('super_id')
    if sid is None:
        return False
    sa = db.session.get(SuperAdmin, sid)
    return bool(sa) and session.get('super_auth_version', 0) == (sa.auth_version or 0)

def is_super():
    if session.get('super_id') is None:
        return False
    if super_session_is_current():
        return True
    for key in ('super_id', 'super_name', 'super_setup_required', 'super_auth_version'):
        session.pop(key, None)
    return False
def is_school_admin(): return session.get('school_admin_id') is not None
def current_school_id(): return session.get('school_id')

def session_school_lapsed():
    sid = session.get('school_id')
    if not sid: return False
    school = School.query.get(sid)
    return bool(school and school.subscription_lapsed)

SUBSCRIPTION_OPEN_PATHS = ('/', '/login', '/api/session', '/api/logout',
                           '/api/admin/login', '/api/super/login',
                           '/api/teacher/login', '/api/driver/login',
                           '/api/parent/login')
ADMIN_PAYMENT_PATHS = ('/payment',)

@app.before_request
def enforce_subscription_window():
    """A lapsed trial/plan leaves the admin only the payment page; other roles are locked out."""
    if request.method == 'OPTIONS' or is_super():
        return None
    if not session.get('school_id'):
        return None
    school = School.query.get(session['school_id'])
    if not school or not school.subscription_lapsed:
        return None
    path = request.path
    if path in SUBSCRIPTION_OPEN_PATHS or path.startswith('/static/'):
        return None
    if is_school_admin() and (
            path in ADMIN_PAYMENT_PATHS or path.startswith('/api/payment/')):
        return None
    if path.startswith('/api/'):
        return jsonify({'error': 'Subscription expired. Renew to continue.',
                        'code': 'subscription_expired'}), 402
    return redirect('/payment' if is_school_admin() else '/login')

SUPER_2FA_OPEN_PATHS = ('/super', '/login', '/api/session', '/api/logout',
                        '/api/super/login')

@app.before_request
def enforce_super_2fa_setup():
    """A super admin logged in without 2FA (when enforcement is on) may only reach the setup endpoints."""
    if not session.get('super_setup_required'):
        return None
    path = request.path
    if path.startswith('/static/') or path in SUPER_2FA_OPEN_PATHS:
        return None
    if path.startswith('/api/super/2fa/'):
        return None
    if path.startswith('/api/'):
        return jsonify({'error': 'Two-factor authentication required.',
                        'setup_required': True}), 403
    return redirect('/super')

def is_parent_session():
    role_keys = ('super_id', 'school_admin_id', 'teacher_id', 'driver_id', 'parent_id')
    return session.get('parent_id') is not None and all(
        session.get(key) is None for key in role_keys if key != 'parent_id'
    )

def get_school_or_403():
    sid = current_school_id()
    if not sid: return None, (jsonify({'error':'Unauthorised'}), 403)
    s = School.query.get(sid)
    if not s:
        return None, (jsonify({'error':'School not found'}), 404)
    # Allow both active AND trial schools to use the app
    if s.status == 'suspended':
        return None, (jsonify({'error':'School account suspended. Contact support.'}), 403)
    return s, None

def route_in_school(route_id, school_id):
    """Resolve an optional route id inside one school; empty clears the assignment."""
    if route_id in (None, ''):
        return None, None
    try:
        route_id = int(route_id)
    except (TypeError, ValueError):
        return None, (jsonify({'error':'Invalid route'}), 400)
    route = Route.query.filter_by(id=route_id, school_id=school_id).first()
    if not route:
        return None, (jsonify({'error':'Route not found for your school'}), 400)
    return route, None

def is_weekend(d): return d.weekday() >= 5

# ── ALLOCATION ALGORITHM ────────────────
def generate_roster(school_id, target_date):
    if is_weekend(target_date): return []
    school = School.query.get(school_id)
    teachers = Teacher.query.filter_by(school_id=school_id, active=True, authorised=True).all()
    all_routes = Route.query.filter_by(school_id=school_id, active=True).all()
    routes = []
    for r in all_routes:
        if r.is_morning and school.morning_active: routes.append(r)
        elif not r.is_morning and school.evening_active: routes.append(r)
    if not teachers or not routes: return []

    yesterday = target_date - timedelta(days=1)
    while is_weekend(yesterday): yesterday -= timedelta(days=1)
    worked_yesterday = {a.teacher_id for a in
        DutyAssignment.query.filter_by(school_id=school_id, duty_date=yesterday).all()}
    available = [t for t in teachers if t.id not in worked_yesterday] or teachers

    assignments = []
    used = set()
    for route in routes:
        history = [a.teacher_id for a in
            DutyAssignment.query.filter_by(school_id=school_id, route_id=route.id)
            .order_by(DutyAssignment.duty_date.desc()).all()]
        best = None
        for t in available:
            if t.id in used: continue
            tr_hist = [a.route_id for a in
                DutyAssignment.query.filter_by(school_id=school_id, teacher_id=t.id)
                .order_by(DutyAssignment.duty_date.desc()).all()]
            recent = tr_hist[:len(routes)]
            if route.id in recent and len(set(recent)) < len(routes): continue
            if best is None or history.count(t.id) < history.count(best.id):
                best = t
        if best is None:
            cands = [t for t in available if t.id not in used]
            if cands:
                best = min(cands, key=lambda t: history.count(t.id))
        if best:
            used.add(best.id)
            assignments.append({
                'teacher_id': best.id, 'teacher_name': best.name,
                'teaching_code': best.teaching_code,
                'route_id': route.id, 'route_name': route.name,
                'is_morning': route.is_morning,
                'duty_date': target_date.isoformat()
            })
    return assignments

def save_roster(school_id, assignments, target_date):
    DutyAssignment.query.filter_by(school_id=school_id, duty_date=target_date).delete()
    for a in assignments:
        db.session.add(DutyAssignment(
            school_id=school_id, teacher_id=a['teacher_id'],
            route_id=a['route_id'], duty_date=target_date,
            is_morning=a['is_morning'], status='assigned'))
    db.session.commit()

# ════════════════════════════════════════
# PAGES
# ════════════════════════════════════════
@app.route('/')
def index():
    if is_super(): return redirect('/super')
    if is_school_admin(): return redirect('/admin')
    if session.get('teacher_id'): return redirect('/teacher')
    if session.get('driver_id'): return redirect('/driver')
    if session.get('parent_id'): return redirect('/parent')
    return render_template('landing.html')

@app.route('/login')
def login_page():
    if not session_school_lapsed():
        if is_super(): return redirect('/super')
        if is_school_admin(): return redirect('/admin')
        if session.get('teacher_id'): return redirect('/teacher')
        if session.get('driver_id'): return redirect('/driver')
        if session.get('parent_id'): return redirect('/parent')
    return render_template('index.html')

@app.route('/super')
def super_panel():
    if not is_super(): return redirect('/')
    return render_template('super.html')

@app.route('/admin')
def admin_panel():
    if not is_school_admin(): return redirect('/')
    return render_template('admin.html')

@app.route('/teacher')
def teacher_panel():
    if not session.get('teacher_id'): return redirect('/')
    return render_template('teacher.html')

@app.route('/register')
def register_page():
    return render_template('register.html')

@app.route('/payment')
def payment_page():
    if not is_school_admin(): return redirect('/')
    return render_template('payment.html')

@app.route('/driver')
def driver_panel():
    if not session.get('driver_id'): return redirect('/')
    return render_template(
        'driver.html',
        gps_phone_queue_enabled=app.config['GPS_PHONE_QUEUE_ENABLED'],
    )

@app.route('/parent')
def parent_panel():
    if not session.get('parent_id'): return redirect('/')
    return render_template('parent.html')

@app.route('/privacy')
def privacy_page():
    return render_template('privacy.html')

# ════════════════════════════════════════
# AUTH APIs
# ════════════════════════════════════════
@app.route('/api/super/login', methods=['POST'])
def super_login():
    data = request.get_json(silent=True) or {}
    username = sanitize(data.get('username',''))
    if login_blocked('super', username):
        return jsonify({'success': False, 'message': TOO_MANY_ATTEMPTS[0]}), TOO_MANY_ATTEMPTS[1]
    sa = SuperAdmin.query.filter_by(username=username).first()
    if sa and sa.check_password(data.get('password','')):
        if sa.totp_enabled:
            if not verify_super_second_factor(sa, data.get('totp_code')):
                db.session.commit()
                record_login_failure('super', username)
                return jsonify({
                    'success': False,
                    'totp_required': True,
                    'message': ('Enter a valid authenticator or recovery code'
                                if data.get('totp_code')
                                else 'Authenticator code required'),
                }), 401
            db.session.commit()
        clear_login_failures('super', username)
        session['super_id'] = sa.id
        session['super_name'] = sa.username
        session['super_auth_version'] = sa.auth_version or 0
        setup_required = app.config['SUPER_REQUIRE_2FA'] and not sa.totp_enabled
        session['super_setup_required'] = setup_required
        log_action(None, 'super', sa.username, 'Super admin login')
        if setup_required:
            return jsonify({
                'success': True,
                'setup_required': True,
                'message': 'Set up an authenticator app to finish securing your account.',
            })
        return jsonify({'success': True})
    record_login_failure('super', username)
    return jsonify({'success': False, 'message': 'Invalid credentials'}), 401

@app.route('/api/admin/login', methods=['POST'])
def admin_login():
    data = request.get_json(silent=True) or {}
    username = sanitize(data.get('username',''))
    password = data.get('password','')
    if login_blocked('admin', username):
        return jsonify({'success': False, 'message': TOO_MANY_ATTEMPTS[0]}), TOO_MANY_ATTEMPTS[1]
    admin = SchoolAdmin.query.filter_by(username=username).first()
    if admin and admin.check_password(password):
        school = School.query.get(admin.school_id)
        if school.status == 'suspended':
            return jsonify({'success': False,
                'message': 'School account suspended. Contact support.'}), 403
        clear_login_failures('admin', username)
        session['school_admin_id'] = admin.id
        session['school_id'] = admin.school_id
        session['school_name'] = school.name
        session['admin_role'] = admin.role
        log_action(school.id, 'admin', username, 'Admin login')
        return jsonify({'success': True, 'school': school.name,
                        'role': admin.role, 'days_left': school.days_remaining()})
    record_login_failure('admin', username)
    return jsonify({'success': False, 'message': 'Invalid credentials'}), 401

@app.route('/api/teacher/login', methods=['POST'])
def teacher_login():
    data = request.get_json(silent=True) or {}
    code = sanitize(data.get('teaching_code',''))
    passcode = sanitize(data.get('passcode',''))
    school_code = sanitize(data.get('school_code',''))
    attempt_key = f'{school_code}:{code}'
    if login_blocked('teacher', attempt_key):
        return jsonify({'success': False, 'message': TOO_MANY_ATTEMPTS[0]}), TOO_MANY_ATTEMPTS[1]
    school = School.query.filter_by(code=school_code).first()
    if not school or school.status == 'suspended':
        record_login_failure('teacher', attempt_key)
        return jsonify({'success': False, 'message': 'School not found or suspended'}), 401
    if school.subscription_lapsed:
        return jsonify({'success': False,
                        'message': 'School subscription has ended. Ask your school admin to renew.'}), 403
    teachers = Teacher.query.filter_by(
        school_id=school.id, teaching_code=code,
        authorised=True, active=True).all()
    teacher = next((t for t in teachers if teacher_passcode_matches(t, passcode)), None)
    if teacher:
        if not teacher.passcode.startswith(HASH_PREFIXES):
            teacher.passcode = generate_password_hash(passcode)
            db.session.commit()
        clear_login_failures('teacher', attempt_key)
        session['teacher_id'] = teacher.id
        session['teacher_name'] = teacher.name
        session['school_id'] = school.id
        session['school_name'] = school.name
        log_action(school.id, 'teacher', teacher.name, 'Teacher login')
        return jsonify({'success': True, 'name': teacher.name, 'school': school.name})
    record_login_failure('teacher', attempt_key)
    return jsonify({'success': False, 'message': 'Invalid code or not authorised'}), 401

@app.route('/api/logout', methods=['POST'])
def logout():
    session.clear()
    return jsonify({'success': True})

# ════════════════════════════════════════
# ACCOUNT & PASSWORD RECOVERY
# ════════════════════════════════════════
HASH_PREFIXES = ('scrypt:', 'pbkdf2:')
FORGOT_ATTEMPT_WINDOW = 15 * 60
FORGOT_ATTEMPT_LIMIT = 5
_forgot_attempts = {}
_forgot_attempts_lock = threading.Lock()

def teacher_passcode_matches(teacher, passcode):
    stored = teacher.passcode or ''
    if stored.startswith(HASH_PREFIXES):
        return check_password_hash(stored, passcode)
    return hmac.compare_digest(stored, passcode or '')

def account_user():
    for key, model, role in (
        ('super_id', SuperAdmin, 'super'),
        ('school_admin_id', SchoolAdmin, 'admin'),
        ('teacher_id', Teacher, 'teacher'),
        ('driver_id', Driver, 'driver'),
        ('parent_id', Parent, 'parent'),
    ):
        uid = session.get(key)
        if uid:
            user = db.session.get(model, uid)
            return (role, user) if user else (None, None)
    return (None, None)

def account_name(role, user):
    return {
        'super': lambda u: u.username,
        'admin': lambda u: u.username,
        'teacher': lambda u: u.teaching_code,
        'driver': lambda u: u.phone,
        'parent': lambda u: u.phone,
    }[role](user)

def account_school_id(role, user):
    return None if role == 'super' else getattr(user, 'school_id', None)

def account_check_password(role, user, password):
    if role == 'teacher':
        return teacher_passcode_matches(user, sanitize(password))
    return user.check_password(password)

def account_set_password(role, user, password):
    if role == 'teacher':
        user.passcode = generate_password_hash(sanitize(password))
    else:
        user.set_password(password)

def forgot_blocked(ip):
    now = time.monotonic()
    with _forgot_attempts_lock:
        stamps = [t for t in _forgot_attempts.get(ip, []) if t > now - FORGOT_ATTEMPT_WINDOW]
        _forgot_attempts[ip] = stamps
    return len(stamps) >= FORGOT_ATTEMPT_LIMIT

def forgot_record(ip):
    now = time.monotonic()
    with _forgot_attempts_lock:
        _forgot_attempts.setdefault(ip, []).append(now)

FORGOT_REPLY = ('If those details match a record, your school admin has been '
                'notified. They will reset it for you.')

@app.route('/api/account/change-password', methods=['POST'])
def change_password():
    role, user = account_user()
    if not role:
        return jsonify({'success': False, 'message': 'Not signed in'}), 401
    data = request.get_json(silent=True) or {}
    current = data.get('current_password', '')
    new = data.get('new_password', '')
    if not account_check_password(role, user, current):
        return jsonify({'success': False,
                        'message': 'Current password is incorrect'}), 400
    name = account_name(role, user)
    problem = password_error(new, name)
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    if new == current:
        return jsonify({'success': False,
                        'message': 'Choose a password different from the current one'}), 400
    account_set_password(role, user, new)
    db.session.commit()
    log_action(account_school_id(role, user), role, name, 'Password changed')
    return jsonify({'success': True,
                    'message': 'Password updated. Use it the next time you sign in.'})

def find_forgot_target(role, identifier, school):
    if role == 'teacher':
        return next((t for t in Teacher.query.filter_by(
            school_id=school.id, teaching_code=identifier,
            authorised=True, active=True).all()), None)
    if role == 'driver':
        return Driver.query.filter_by(
            school_id=school.id, phone=identifier, active=True).first()
    if role == 'parent':
        return Parent.query.filter_by(school_id=school.id, phone=identifier).first()
    return None

@app.route('/api/account/forgot-password', methods=['POST'])
def forgot_password():
    ip = request.remote_addr or 'unknown'
    if forgot_blocked(ip):
        return jsonify({'success': False,
                        'message': 'Too many requests. Try again in 15 minutes.'}), 429
    data = request.get_json(silent=True) or {}
    role = sanitize(data.get('role', ''))
    identifier = sanitize(data.get('identifier', ''))
    school_code = sanitize(data.get('school_code', ''))
    forgot_record(ip)
    if role not in ('admin', 'teacher', 'driver', 'parent') or not identifier:
        return jsonify({'success': True, 'message': FORGOT_REPLY})
    if role == 'admin':
        target = SchoolAdmin.query.filter_by(username=identifier).first()
        school_id = target.school_id if target else None
    else:
        school = School.query.filter_by(code=school_code).first() if school_code else None
        if not school:
            return jsonify({'success': True, 'message': FORGOT_REPLY})
        target = find_forgot_target(role, identifier, school)
        school_id = school.id
    if not target:
        return jsonify({'success': True, 'message': FORGOT_REPLY})
    existing = PasswordResetRequest.query.filter_by(
        role=role, identifier=identifier, school_id=school_id,
        status='pending').first()
    if not existing:
        db.session.add(PasswordResetRequest(
            role=role, identifier=identifier, school_id=school_id))
        db.session.commit()
        log_action(school_id, role, identifier, 'Password reset requested')
    return jsonify({'success': True, 'message': FORGOT_REPLY})

def request_payload(item, with_school=False):
    payload = {
        'id': item.id,
        'role': item.role,
        'identifier': item.identifier,
        'created_at': item.created_at.strftime('%Y-%m-%d %H:%M') if item.created_at else '',
    }
    if with_school:
        school = School.query.get(item.school_id) if item.school_id else None
        payload['school'] = school.name if school else ''
    return payload

def resolve_request(item, new_password, resolved_by):
    problem = password_error(new_password, item.identifier)
    if problem:
        return problem
    if item.role == 'teacher':
        user = next((t for t in Teacher.query.filter_by(
            school_id=item.school_id, teaching_code=item.identifier).all()), None)
    elif item.role == 'driver':
        user = Driver.query.filter_by(
            school_id=item.school_id, phone=item.identifier).first()
    elif item.role == 'parent':
        user = Parent.query.filter_by(
            school_id=item.school_id, phone=item.identifier).first()
    elif item.role == 'admin':
        user = SchoolAdmin.query.filter_by(
            username=item.identifier, school_id=item.school_id).first()
    else:
        user = None
    if not user:
        return 'Account no longer exists'
    account_set_password(item.role, user, new_password)
    item.status = 'used'
    item.resolved_at = datetime.utcnow()
    item.resolved_by = resolved_by
    db.session.commit()
    log_action(item.school_id, item.role, item.identifier,
               'Password reset by ' + resolved_by)
    return None

def close_request(item, status, resolved_by):
    item.status = status
    item.resolved_at = datetime.utcnow()
    item.resolved_by = resolved_by
    db.session.commit()

@app.route('/api/admin/password-requests')
def admin_password_requests():
    if not session.get('school_admin_id'):
        return jsonify({'success': False, 'message': 'Not signed in'}), 401
    items = PasswordResetRequest.query.filter(
        PasswordResetRequest.school_id == session.get('school_id'),
        PasswordResetRequest.status == 'pending',
        PasswordResetRequest.role.in_(('teacher', 'driver', 'parent')),
    ).order_by(PasswordResetRequest.created_at).limit(100).all()
    return jsonify({'success': True,
                    'requests': [request_payload(i) for i in items]})

@app.route('/api/admin/password-requests/<int:rid>/<action>', methods=['POST'])
def admin_resolve_password_request(rid, action):
    if not session.get('school_admin_id'):
        return jsonify({'success': False, 'message': 'Not signed in'}), 401
    if action not in ('reset', 'reject'):
        return jsonify({'success': False, 'message': 'Unknown action'}), 404
    item = PasswordResetRequest.query.get(rid)
    if (not item or item.status != 'pending'
            or item.school_id != session.get('school_id')
            or item.role not in ('teacher', 'driver', 'parent')):
        return jsonify({'success': False, 'message': 'Request not found'}), 404
    by = f'School admin #{session["school_admin_id"]}'
    if action == 'reject':
        close_request(item, 'rejected', by)
        return jsonify({'success': True})
    data = request.get_json(silent=True) or {}
    problem = resolve_request(item, data.get('new_password', ''), by)
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    return jsonify({'success': True})

@app.route('/api/super/password-requests')
def super_password_requests():
    if not session.get('super_id'):
        return jsonify({'success': False, 'message': 'Not signed in'}), 401
    items = PasswordResetRequest.query.filter_by(
        status='pending', role='admin').order_by(
        PasswordResetRequest.created_at).limit(100).all()
    return jsonify({'success': True,
                    'requests': [request_payload(i, with_school=True) for i in items]})

@app.route('/api/super/password-requests/<int:rid>/<action>', methods=['POST'])
def super_resolve_password_request(rid, action):
    if not session.get('super_id'):
        return jsonify({'success': False, 'message': 'Not signed in'}), 401
    if action not in ('reset', 'reject'):
        return jsonify({'success': False, 'message': 'Unknown action'}), 404
    item = PasswordResetRequest.query.get(rid)
    if not item or item.status != 'pending' or item.role != 'admin':
        return jsonify({'success': False, 'message': 'Request not found'}), 404
    if action == 'reject':
        close_request(item, 'rejected', 'Super admin')
        return jsonify({'success': True})
    data = request.get_json(silent=True) or {}
    problem = resolve_request(item, data.get('new_password', ''), 'Super admin')
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    return jsonify({'success': True})

@app.route('/api/session')
def check_session():
    if session.get('super_id'):
        return jsonify({'type': 'super', 'name': session.get('super_name')})
    if session.get('school_admin_id'):
        return jsonify({'type': 'admin', 'school': session.get('school_name'),
                        'role': session.get('admin_role'),
                        'school_id': session.get('school_id')})
    if session.get('teacher_id'):
        return jsonify({'type': 'teacher', 'name': session.get('teacher_name'),
                        'school': session.get('school_name'),
                        'school_id': session.get('school_id')})
    if session.get('driver_id'):
        return jsonify({'type': 'driver', 'driver_id': session.get('driver_id'),
                        'name': session.get('driver_name'),
                        'school': session.get('school_name'),
                        'school_id': session.get('school_id')})
    if session.get('parent_id'):
        parent = Parent.query.get(session['parent_id'])
        return jsonify({'type': 'parent', 'name': session.get('parent_name'),
                        'school': session.get('school_name'),
                        'school_id': session.get('school_id'),
                        'child_name': parent.child_name if parent else None,
                        'child_class': parent.child_class if parent else None})
    return jsonify({'type': None})

# ����������������������������������������
# DRIVER & PARENT AUTH + GPS TRACKING APIs
# ����������������������������������������

@app.route('/api/driver/login', methods=['POST'])
def driver_login():
    data = request.get_json(silent=True) or {}
    phone = sanitize(data.get('phone',''))
    password = data.get('password','')
    school_code = sanitize(data.get('school_code',''))
    attempt_key = f'{school_code}:{phone}'
    if login_blocked('driver', attempt_key):
        return jsonify({'success': False, 'message': TOO_MANY_ATTEMPTS[0]}), TOO_MANY_ATTEMPTS[1]
    
    school = School.query.filter_by(code=school_code).first()
    if not school or school.status == 'suspended':
        return jsonify({'success': False, 'message': 'School not found or suspended'}), 401
    if school.subscription_lapsed:
        return jsonify({'success': False,
                        'message': 'School subscription has ended. Ask your school admin to renew.'}), 403
    
    driver = Driver.query.filter_by(school_id=school.id, phone=phone, active=True).first()
    if driver and driver.check_password(password):
        clear_login_failures('driver', attempt_key)
        session['driver_id'] = driver.id
        session['driver_name'] = driver.name
        session['school_id'] = school.id
        session['school_name'] = school.name
        log_action(school.id, 'driver', driver.name, 'Driver login')
        return jsonify({'success': True, 'name': driver.name, 'school': school.name,
                        'route_id': driver.assigned_route_id,
                        'is_tracking': driver.is_tracking})
    record_login_failure('driver', attempt_key)
    return jsonify({'success': False, 'message': 'Invalid credentials'}), 401

@app.route('/api/parent/login', methods=['POST'])
def parent_login():
    data = request.get_json(silent=True) or {}
    phone = sanitize(data.get('phone',''))
    password = data.get('password','')
    school_code = sanitize(data.get('school_code',''))
    attempt_key = f'{school_code}:{phone}'
    if login_blocked('parent', attempt_key):
        return jsonify({'success': False, 'message': TOO_MANY_ATTEMPTS[0]}), TOO_MANY_ATTEMPTS[1]
    
    school = School.query.filter_by(code=school_code).first()
    if not school or school.status == 'suspended':
        return jsonify({'success': False, 'message': 'School not found or suspended'}), 401
    if school.subscription_lapsed:
        return jsonify({'success': False,
                        'message': 'School subscription has ended. Ask your school admin to renew.'}), 403
    
    parent = Parent.query.filter_by(school_id=school.id, phone=phone, active=True).first()
    if parent and parent.check_password(password):
        clear_login_failures('parent', attempt_key)
        session['parent_id'] = parent.id
        session['parent_name'] = parent.name
        session['school_id'] = school.id
        session['school_name'] = school.name
        log_action(school.id, 'parent', parent.name, 'Parent login')
        return jsonify({'success': True, 'name': parent.name, 'school': school.name,
                        'child_name': parent.child_name, 'route_id': parent.assigned_route_id})
    record_login_failure('parent', attempt_key)
    return jsonify({'success': False, 'message': 'Invalid credentials'}), 401

@app.route('/api/driver/start-tracking', methods=['POST'])
def driver_start_tracking():
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    driver = Driver.query.get(session['driver_id'])
    driver.is_tracking = True
    db.session.commit()
    log_action(session['school_id'], 'driver', session['driver_name'], 'Started GPS tracking')
    return jsonify({'success': True, 'message': 'GPS tracking started'})

@app.route('/api/driver/stop-tracking', methods=['POST'])
def driver_stop_tracking():
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    driver = Driver.query.get(session['driver_id'])
    driver.is_tracking = False
    driver.current_latitude = None
    driver.current_longitude = None
    driver.last_location_update = None
    db.session.commit()
    log_action(session['school_id'], 'driver', session['driver_name'], 'Stopped GPS tracking')
    return jsonify({'success': True, 'message': 'GPS tracking stopped'})

@app.route('/api/driver/update-location', methods=['POST'])
def driver_update_location():
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'A JSON object with latitude and longitude is required'}), 400

    raw_latitude = data.get('latitude')
    raw_longitude = data.get('longitude')
    if isinstance(raw_latitude, bool) or isinstance(raw_longitude, bool):
        return jsonify({'error': 'Latitude and longitude must be numeric'}), 400
    try:
        latitude = float(raw_latitude)
        longitude = float(raw_longitude)
    except (TypeError, ValueError, OverflowError):
        return jsonify({'error': 'Latitude and longitude must be numeric'}), 400

    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return jsonify({'error': 'Latitude and longitude must be finite numbers'}), 400

    guards_enabled = app.config['GPS_LOCATION_UPDATE_GUARDS_ENABLED']
    if guards_enabled and (
        not -90 <= latitude <= 90 or not -180 <= longitude <= 180
    ):
        return jsonify({'error': 'Latitude or longitude is outside the valid range'}), 400
    if not guards_enabled and (not latitude or not longitude):
        return jsonify({'error': 'Latitude and longitude required'}), 400

    speed = data.get('speed')  # Optional
    raw_accuracy = data.get('accuracy')
    accuracy = None
    if raw_accuracy is not None:
        if isinstance(raw_accuracy, bool):
            return jsonify({'error': 'Accuracy must be a non-negative number'}), 400
        try:
            accuracy = float(raw_accuracy)
        except (TypeError, ValueError, OverflowError):
            return jsonify({'error': 'Accuracy must be a non-negative number'}), 400
        if not math.isfinite(accuracy) or accuracy < 0:
            return jsonify({'error': 'Accuracy must be a non-negative number'}), 400

    raw_device_time = data.get('device_time')
    device_time = None
    if raw_device_time is not None:
        if not isinstance(raw_device_time, str):
            return jsonify({'error': 'Device time must be an ISO 8601 timestamp'}), 400
        try:
            device_time = datetime.fromisoformat(
                raw_device_time.replace('Z', '+00:00')
            )
        except ValueError:
            return jsonify({'error': 'Device time must be an ISO 8601 timestamp'}), 400
        if device_time.tzinfo is not None:
            device_time = device_time.astimezone(timezone.utc).replace(tzinfo=None)

    vehicle = data.get('vehicle')
    if vehicle is not None:
        if not isinstance(vehicle, str) or len(vehicle) > 120:
            return jsonify({'error': 'Vehicle must be a string of at most 120 characters'}), 400
        vehicle = vehicle.strip() or None

    driver_query = Driver.query.filter_by(id=session['driver_id'])
    if guards_enabled:
        driver_query = driver_query.with_for_update()
    driver = driver_query.first()
    if not driver:
        return jsonify({'error': 'Driver not found'}), 404
    if guards_enabled and not driver.is_tracking:
        return jsonify({'error': 'GPS tracking is not active'}), 409

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    if guards_enabled:
        latest_history = LocationHistory.query.filter_by(
            driver_id=driver.id
        ).order_by(
            LocationHistory.timestamp.desc(), LocationHistory.id.desc()
        ).first()
        last_update = driver.last_location_update
        if latest_history and (
            last_update is None or latest_history.timestamp > last_update
        ):
            last_update = latest_history.timestamp
        if last_update:
            elapsed = (now - last_update).total_seconds()
            minimum_interval = app.config['GPS_MIN_UPDATE_INTERVAL_SECONDS']
            if elapsed < minimum_interval:
                retry_after = max(1, math.ceil(minimum_interval - elapsed))
                response = jsonify({
                    'error': 'Location updates are arriving too frequently',
                    'retry_after_seconds': retry_after,
                })
                response.headers['Retry-After'] = str(retry_after)
                return response, 429

    driver.current_latitude = latitude
    driver.current_longitude = longitude
    driver.last_location_update = now
    
    # Save to history for route playback
    history = LocationHistory(
        driver_id=driver.id,
        latitude=latitude,
        longitude=longitude,
        timestamp=now,
        speed=speed,
        device_time=device_time,
        accuracy=accuracy,
        vehicle=vehicle,
    )
    db.session.add(history)
    db.session.commit()
    
    return jsonify({'success': True})

@app.route('/api/parent/track-bus')
def parent_track_bus():
    if not is_parent_session():
        return jsonify({'error': 'Unauthorised'}), 403
    
    parent = Parent.query.get(session['parent_id'])
    if not parent.assigned_route_id:
        return jsonify({'error': 'No route assigned to your child'}), 400
    
    # Find active driver on this route
    driver = Driver.query.filter_by(
        school_id=parent.school_id,
        assigned_route_id=parent.assigned_route_id,
        active=True
    ).first()
    
    # Find today's teacher assignment
    today = date.today()
    assignment = DutyAssignment.query.filter_by(
        school_id=parent.school_id,
        route_id=parent.assigned_route_id,
        duty_date=today
    ).first()
    
    teacher_info = None
    if assignment:
        teacher = Teacher.query.filter_by(
            id=assignment.teacher_id, school_id=parent.school_id).first()
        if teacher:
            # teaching_code is a login credential — never sent to parent sessions
            teacher_info = {
                'name': teacher.name
            }

    route = Route.query.filter_by(
        id=parent.assigned_route_id, school_id=parent.school_id).first()
    if not route:
        return jsonify({'error': 'No route assigned to your child'}), 400
    school = School.query.get(parent.school_id)
    shift_active = bool(school and route.active and (
        school.morning_active if route.is_morning else school.evening_active))
    response = {
        'route_name': route.name,
        'route_type': 'Morning' if route.is_morning else 'Evening',
        'shift_active': shift_active,
        'freshness_enabled': app.config['GPS_FRESHNESS_ENABLED'],
        'last_update': iso_utc(driver.last_location_update) if driver else None,
        'driver': {
            'name': driver.name if driver else 'Not assigned',
            'phone': driver.phone if driver else None,
            'is_tracking': driver.is_tracking if driver else False
        },
        'teacher': teacher_info,
        'tracking': False
    }

    location = gps_location_payload(driver, enabled=shift_active)
    response.update(location)
    response['tracking'] = location['location_state'] in ('live', 'delayed')
    
    return jsonify(response)

def serialize_parent_stop(stop):
    if not stop:
        return None
    return {
        'stop_type': stop.stop_type,
        'label': stop.label,
        'latitude': stop.latitude,
        'longitude': stop.longitude,
        'updated_at': stop.updated_at.isoformat() if stop.updated_at else None
    }

@app.route('/api/parent/stops')
def parent_get_stops():
    if not is_parent_session():
        return jsonify({'error': 'Unauthorised'}), 403

    parent_id = session['parent_id']
    stops = ParentStop.query.filter_by(parent_id=parent_id).all()
    return jsonify({
        'pickup': serialize_parent_stop(next((s for s in stops if s.stop_type == 'pickup'), None)),
        'dropoff': serialize_parent_stop(next((s for s in stops if s.stop_type == 'dropoff'), None))
    })

@app.route('/api/parent/stops/<stop_type>', methods=['PUT'])
def parent_save_stop(stop_type):
    if not is_parent_session():
        return jsonify({'error': 'Unauthorised'}), 403
    if stop_type not in ('pickup', 'dropoff'):
        return jsonify({'error': 'Stop type must be pickup or dropoff'}), 400

    data = request.get_json(silent=True) or {}
    label = sanitize(data.get('label', ''), 200)
    if not label:
        return jsonify({'error': 'Enter a pickup or drop-off location'}), 400

    latitude = data.get('latitude')
    longitude = data.get('longitude')
    if (latitude is None) != (longitude is None):
        return jsonify({'error': 'Provide both coordinates or neither'}), 400
    if latitude is not None:
        try:
            latitude = float(latitude)
            longitude = float(longitude)
        except (TypeError, ValueError):
            return jsonify({'error': 'Coordinates must be valid numbers'}), 400
        if (not math.isfinite(latitude) or not math.isfinite(longitude)
                or not -90 <= latitude <= 90 or not -180 <= longitude <= 180):
            return jsonify({'error': 'Coordinates are outside the valid range'}), 400

    stop = ParentStop.query.filter_by(
        parent_id=session['parent_id'], stop_type=stop_type
    ).first()
    if not stop:
        stop = ParentStop(parent_id=session['parent_id'], stop_type=stop_type)
        db.session.add(stop)
    stop.label = label
    stop.latitude = latitude
    stop.longitude = longitude
    db.session.commit()
    return jsonify({'success': True, 'stop': serialize_parent_stop(stop)})

@app.route('/api/parent/alert-driver', methods=['POST'])
def parent_alert_driver():
    """Parent notifies driver they're ready at pickup/dropoff point"""
    if not is_parent_session():
        return jsonify({'error': 'Unauthorised'}), 403
    
    data = request.get_json(silent=True) or {}
    alert_type = data.get('alert_type', 'pickup')
    if alert_type not in ('pickup', 'dropoff'):
        return jsonify({'error': 'Alert type must be pickup or dropoff'}), 400
    
    parent = Parent.query.get(session['parent_id'])
    if not parent.assigned_route_id:
        return jsonify({'error': 'No route assigned'}), 400
    stop = ParentStop.query.filter_by(
        parent_id=parent.id, stop_type=alert_type
    ).first()
    if not stop:
        return jsonify({'error': f'Save your {alert_type} location before sending an alert'}), 400
    
    driver = Driver.query.filter_by(
        school_id=parent.school_id,
        assigned_route_id=parent.assigned_route_id,
        active=True
    ).first()
    
    if not driver:
        return jsonify({'error': 'No driver assigned to this route'}), 400
    
    # Create alert
    alert = PickupAlert(
        parent_id=parent.id,
        driver_id=driver.id,
        route_id=parent.assigned_route_id,
        alert_type=alert_type,
        status='pending'
    )
    alert.location = PickupAlertLocation(
        label=stop.label,
        latitude=stop.latitude,
        longitude=stop.longitude
    )
    db.session.add(alert)
    db.session.commit()
    
    log_action(parent.school_id, 'parent', parent.name, 
               f'Sent {alert_type} alert to driver {driver.name}')
    
    return jsonify({
        'success': True,
        'message': f'Alert sent to driver {driver.name}',
        'alert_id': alert.id,
        'location': serialize_parent_stop(stop)
    })

@app.route('/api/driver/alerts')
def driver_get_alerts():
    """Get pending alerts for driver"""
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    
    driver_id = session['driver_id']
    alerts = PickupAlert.query.filter_by(
        driver_id=driver_id,
        status='pending'
    ).order_by(PickupAlert.created_at.desc()).all()
    
    return jsonify([{
        'id': a.id,
        'parent_name': a.parent.name,
        'parent_phone': a.parent.phone,
        'child_name': a.parent.child_name,
        'child_class': a.parent.child_class,
        'alert_type': a.alert_type,
        'location': {
            'label': a.location.label,
            'latitude': a.location.latitude,
            'longitude': a.location.longitude
        } if a.location else None,
        'time_ago': (datetime.utcnow() - a.created_at).seconds // 60,  # minutes ago
        'created_at': a.created_at.isoformat()
    } for a in alerts])

@app.route('/api/driver/alert/<int:alert_id>/acknowledge', methods=['POST'])
def driver_acknowledge_alert(alert_id):
    """Driver acknowledges they saw the alert"""
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    
    alert = PickupAlert.query.filter_by(
        id=alert_id,
        driver_id=session['driver_id']
    ).first_or_404()
    
    alert.status = 'acknowledged'
    alert.acknowledged_at = datetime.utcnow()
    db.session.commit()
    
    return jsonify({'success': True})

@app.route('/api/driver/notify-parent', methods=['POST'])
def driver_notify_parent():
    """Driver sends notification to specific parent (for calling or SMS)"""
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    
    data = request.get_json()
    parent_phone = data.get('parent_phone')
    message_type = data.get('message_type', 'call')  # 'call' or 'sms'
    
    driver = Driver.query.get(session['driver_id'])
    parent = Parent.query.filter_by(
        school_id=driver.school_id,
        phone=parent_phone
    ).first()
    
    if not parent:
        return jsonify({'error': 'Parent not found'}), 404
    
    # Log the notification attempt
    log_action(driver.school_id, 'driver', driver.name,
               f'{message_type.upper()} notification to parent {parent.name} ({parent_phone})')
    
    return jsonify({
        'success': True,
        'parent_name': parent.name,
        'parent_phone': parent.phone,
        'child_name': parent.child_name,
        'action': message_type
    })

@app.route('/api/driver/route-info')
def driver_route_info():
    """Get driver's assigned route, today's teacher, and parent list"""
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    
    driver = Driver.query.get(session['driver_id'])
    if not driver.assigned_route_id:
        return jsonify({'error': 'No route assigned'}), 400
    
    route = Route.query.filter_by(
        id=driver.assigned_route_id, school_id=driver.school_id).first()
    if not route:
        return jsonify({'error': 'No route assigned'}), 400

    # Get today's teacher
    today = date.today()
    assignment = DutyAssignment.query.filter_by(
        school_id=driver.school_id,
        route_id=driver.assigned_route_id,
        duty_date=today
    ).first()

    teacher_info = None
    if assignment:
        teacher = Teacher.query.filter_by(
            id=assignment.teacher_id, school_id=driver.school_id).first()
        if teacher:
            teacher_info = {
                'name': teacher.name,
                'teaching_code': teacher.teaching_code
            }
    
    # Get all parents on this route
    parents = Parent.query.filter_by(
        school_id=driver.school_id,
        assigned_route_id=driver.assigned_route_id,
        active=True
    ).all()
    
    return jsonify({
        'route': {
            'id': route.id,
            'name': route.name,
            'description': route.description,
            'type': 'Morning' if route.is_morning else 'Evening'
        },
        'teacher': teacher_info,
        'parents': [{
            'name': p.name,
            'phone': p.phone,
            'child_name': p.child_name,
            'child_class': p.child_class,
            'pickup_location': serialize_parent_stop(ParentStop.query.filter_by(
                parent_id=p.id, stop_type='pickup'
            ).first()),
            'dropoff_location': serialize_parent_stop(ParentStop.query.filter_by(
                parent_id=p.id, stop_type='dropoff'
            ).first())
        } for p in parents],
        'parent_count': len(parents)
    })

@app.route('/api/admin/drivers')
def admin_drivers():
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    drivers = Driver.query.filter_by(school_id=current_school_id()).all()
    return jsonify([{
        'id': d.id,
        'name': d.name,
        'phone': d.phone,
        'license': d.license_number,
        'active': d.active,
        'assigned_route_id': d.assigned_route_id,
        'assigned_route_name': d.assigned_route.name if d.assigned_route else None,
        'is_tracking': d.is_tracking,
        'latitude': d.current_latitude,
        'longitude': d.current_longitude,
        'last_location_update': iso_utc(d.last_location_update)
    } for d in drivers])

@app.route('/api/admin/drivers/<int:did>/location-history')
def admin_driver_location_history(did):
    if is_school_admin():
        driver = Driver.query.filter_by(
            id=did, school_id=current_school_id()
        ).first_or_404()
    elif is_super():
        driver = Driver.query.get_or_404(did)
    else:
        return jsonify({'error': 'Unauthorised'}), 403

    raw_limit = request.args.get('limit', '100')
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError):
        return jsonify({'error': 'Limit must be an integer between 1 and 500'}), 400
    if not 1 <= limit <= 500:
        return jsonify({'error': 'Limit must be an integer between 1 and 500'}), 400

    history = LocationHistory.query.filter_by(
        driver_id=driver.id
    ).order_by(
        LocationHistory.timestamp.desc(), LocationHistory.id.desc()
    ).limit(limit).all()
    return jsonify([{
        'latitude': item.latitude,
        'longitude': item.longitude,
        'server_time': item.timestamp.isoformat() if item.timestamp else None,
        'device_time': item.device_time.isoformat() if item.device_time else None,
        'accuracy': item.accuracy,
        'vehicle': item.vehicle,
        'speed': item.speed,
    } for item in history])

@app.route('/api/admin/driver/create', methods=['POST'])
def admin_create_driver():
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    data = request.get_json()
    name = sanitize(data.get('name',''))
    phone = sanitize(data.get('phone',''))
    license = sanitize(data.get('license',''))
    password = data.get('password','')
    route_id = data.get('route_id')
    
    if not all([name, phone, password]):
        return jsonify({'error': 'Name, phone, and password required'}), 400
    problem = password_error(password, phone)
    if problem:
        return jsonify({'error': problem}), 400

    route, problem = route_in_school(route_id, current_school_id())
    if problem:
        return problem

    driver = Driver(
        school_id=current_school_id(),
        name=name,
        phone=phone,
        license_number=license,
        assigned_route_id=route.id if route else None
    )
    driver.set_password(password)
    db.session.add(driver)
    db.session.commit()
    log_action(current_school_id(), 'admin', session['school_name'], f'Created driver: {name}')
    return jsonify({'success': True, 'driver_id': driver.id})

@app.route('/api/admin/driver/<int:did>/edit', methods=['PUT'])
def admin_edit_driver(did):
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    driver = Driver.query.filter_by(id=did, school_id=current_school_id()).first_or_404()
    data = request.get_json()
    
    if 'name' in data: driver.name = sanitize(data['name'])
    if 'phone' in data: driver.phone = sanitize(data['phone'])
    if 'license' in data: driver.license_number = sanitize(data['license'])
    if 'active' in data: driver.active = bool(data['active'])
    if 'assigned_route_id' in data:
        route, problem = route_in_school(data['assigned_route_id'], current_school_id())
        if problem:
            return problem
        driver.assigned_route_id = route.id if route else None
    if 'password' in data and data['password']:
        problem = password_error(data['password'], driver.phone)
        if problem:
            return jsonify({'error': problem}), 400
        driver.set_password(data['password'])
    
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/admin/driver/<int:did>/delete', methods=['DELETE'])
def admin_delete_driver(did):
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    driver = Driver.query.filter_by(id=did, school_id=current_school_id()).first_or_404()
    LocationHistory.query.filter_by(driver_id=driver.id).delete()
    db.session.delete(driver)
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/admin/parents')
def admin_parents():
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    parents = Parent.query.filter_by(school_id=current_school_id()).all()
    return jsonify([{
        'id': p.id,
        'name': p.name,
        'phone': p.phone,
        'child_name': p.child_name,
        'child_class': p.child_class,
        'assigned_route_id': p.assigned_route_id,
        'assigned_route_name': p.assigned_route.name if p.assigned_route else None,
        'phone_verified': bool(p.phone_verified),
        'active': p.active
    } for p in parents])

@app.route('/api/admin/parent/create', methods=['POST'])
def admin_create_parent():
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    data = request.get_json()
    name = sanitize(data.get('name',''))
    phone = sanitize(data.get('phone',''))
    password = data.get('password','')
    child_name = sanitize(data.get('child_name',''))
    child_class = sanitize(data.get('child_class',''))
    route_id = data.get('route_id')
    
    if not all([name, phone, password]):
        return jsonify({'error': 'Name, phone, and password required'}), 400
    problem = password_error(password, phone)
    if problem:
        return jsonify({'error': problem}), 400
    if Parent.query.filter_by(phone=phone).first():
        return jsonify({'error': 'Phone number already registered'}), 400

    route, problem = route_in_school(route_id, current_school_id())
    if problem:
        return problem

    parent = Parent(
        school_id=current_school_id(),
        name=name,
        phone=phone,
        child_name=child_name,
        child_class=child_class,
        assigned_route_id=route.id if route else None
    )
    parent.set_password(password)
    db.session.add(parent)
    db.session.commit()
    log_action(current_school_id(), 'admin', session['school_name'], f'Created parent: {name}')
    return jsonify({'success': True, 'parent_id': parent.id})

@app.route('/api/admin/parent/<int:pid>/edit', methods=['PUT'])
def admin_edit_parent(pid):
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    parent = Parent.query.filter_by(id=pid, school_id=current_school_id()).first_or_404()
    data = request.get_json()
    
    if 'name' in data: parent.name = sanitize(data['name'])
    if 'phone' in data: parent.phone = sanitize(data['phone'])
    if 'child_name' in data: parent.child_name = sanitize(data['child_name'])
    if 'child_class' in data: parent.child_class = sanitize(data['child_class'])
    if 'active' in data: parent.active = bool(data['active'])
    if 'assigned_route_id' in data:
        route, problem = route_in_school(data['assigned_route_id'], current_school_id())
        if problem:
            return problem
        parent.assigned_route_id = route.id if route else None
    if 'password' in data and data['password']:
        problem = password_error(data['password'], parent.phone)
        if problem:
            return jsonify({'error': problem}), 400
        parent.set_password(data['password'])
    
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/admin/parent/<int:pid>/verify-phone', methods=['POST'])
def admin_verify_parent_phone(pid):
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    parent = Parent.query.filter_by(
        id=pid, school_id=current_school_id()).first_or_404()
    verified = (request.get_json(silent=True) or {}).get('verified')
    if not isinstance(verified, bool):
        return jsonify({'error': 'verified must be true or false'}), 400
    if bool(parent.phone_verified) == verified:
        return jsonify({'success': True, 'verified': verified})
    parent.phone_verified = verified
    db.session.commit()
    action = 'Verified parent phone' if verified else 'Removed parent phone verification'
    log_action(current_school_id(), 'admin', session.get('school_name'),
               f'{action}: {parent.name}')
    return jsonify({'success': True, 'verified': verified})

@app.route('/api/admin/parent/<int:pid>/delete', methods=['DELETE'])
def admin_delete_parent(pid):
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    parent = Parent.query.filter_by(id=pid, school_id=current_school_id()).first_or_404()
    db.session.delete(parent)
    db.session.commit()
    return jsonify({'success': True})

# ── Driver: add parent to their route ──────────────────────────────
@app.route('/api/driver/add-parent', methods=['POST'])
def driver_add_parent():
    if not session.get('driver_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    driver = Driver.query.get(session['driver_id'])
    data = request.get_json()
    name       = sanitize(data.get('name', ''))
    phone      = sanitize(data.get('phone', ''))
    password   = data.get('password', '')
    child_name = sanitize(data.get('child_name', ''))
    child_class= sanitize(data.get('child_class', ''))

    if not all([name, phone, password]):
        return jsonify({'error': 'Name, phone and password are required'}), 400
    problem = password_error(password, phone)
    if problem:
        return jsonify({'error': problem}), 400
    if Parent.query.filter_by(phone=phone).first():
        return jsonify({'error': 'Phone number already registered'}), 400

    parent = Parent(
        school_id=driver.school_id,
        name=name, phone=phone,
        child_name=child_name, child_class=child_class,
        assigned_route_id=driver.assigned_route_id
    )
    parent.set_password(password)
    db.session.add(parent)
    db.session.commit()
    log_action(driver.school_id, 'driver', session['driver_name'],
               f'Added parent {name} ({phone}) to route')
    return jsonify({'success': True, 'parent_id': parent.id,
                    'message': f'Parent {name} added successfully'})

# ── Teacher: add parent to their assigned route ─────────────────────
@app.route('/api/teacher/add-parent', methods=['POST'])
def teacher_add_parent():
    if not session.get('teacher_id'):
        return jsonify({'error': 'Unauthorised'}), 403
    teacher = Teacher.query.get(session['teacher_id'])
    data = request.get_json()
    name       = sanitize(data.get('name', ''))
    phone      = sanitize(data.get('phone', ''))
    password   = data.get('password', '')
    child_name = sanitize(data.get('child_name', ''))
    child_class= sanitize(data.get('child_class', ''))
    route_id   = data.get('route_id')

    if not all([name, phone, password]):
        return jsonify({'error': 'Name, phone and password are required'}), 400
    problem = password_error(password, phone)
    if problem:
        return jsonify({'error': problem}), 400
    if Parent.query.filter_by(phone=phone).first():
        return jsonify({'error': 'Phone number already registered'}), 400

    route, problem = route_in_school(route_id, teacher.school_id)
    if problem:
        return problem

    parent = Parent(
        school_id=teacher.school_id,
        name=name, phone=phone,
        child_name=child_name, child_class=child_class,
        assigned_route_id=route.id if route else None
    )
    parent.set_password(password)
    db.session.add(parent)
    db.session.commit()
    log_action(teacher.school_id, 'teacher', session['teacher_name'],
               f'Added parent {name} ({phone})')
    return jsonify({'success': True, 'parent_id': parent.id,
                    'message': f'Parent {name} added successfully'})

# ── Parent self-registration via school code ────────────────────────
@app.route('/api/parent/register', methods=['POST'])
def parent_register():
    data = request.get_json()
    school_code = sanitize(data.get('school_code', '').upper())
    name        = sanitize(data.get('name', ''))
    phone       = sanitize(data.get('phone', ''))
    password    = data.get('password', '')
    child_name  = sanitize(data.get('child_name', ''))
    child_class = sanitize(data.get('child_class', ''))

    if login_blocked('parent-register', phone):
        return jsonify({'error': TOO_MANY_ATTEMPTS[0]}), 429

    if not all([school_code, name, phone, password]):
        return jsonify({'error': 'All fields required'}), 400

    school = School.query.filter_by(code=school_code).first()
    if not school:
        record_login_failure('parent-register', phone)
        return jsonify({'error': 'School code not found'}), 404

    problem = password_error(password, phone)
    if problem:
        record_login_failure('parent-register', phone)
        return jsonify({'error': problem}), 400

    if Parent.query.filter_by(phone=phone).first():
        record_login_failure('parent-register', phone)
        return jsonify({'error': 'Phone number already registered'}), 400

    parent = Parent(
        school_id=school.id,
        name=name, phone=phone,
        child_name=child_name, child_class=child_class
    )
    parent.set_password(password)
    try:
        db.session.add(parent)
        db.session.commit()
    except IntegrityError:
        # Lost a race against a concurrent registration of the same phone.
        db.session.rollback()
        return jsonify({'error': 'Phone number already registered'}), 400
    log_action(school.id, 'system', 'self-register',
               f'Parent {name} self-registered')
    clear_login_failures('parent-register', phone)
    return jsonify({'success': True,
                    'message': 'Registered! Ask your school admin to assign your route.'})

# ════════════════════════════════════════
# SCHOOL REGISTRATION
# ════════════════════════════════════════
@app.route('/api/register', methods=['POST'])
def register_school():
    data = request.get_json()
    name   = sanitize(data.get('name',''))
    code   = sanitize(data.get('code','').upper())
    email  = sanitize(data.get('email',''))
    phone  = sanitize(data.get('phone',''))
    county = sanitize(data.get('county',''))
    admin_username = sanitize(data.get('admin_username',''))
    admin_password = data.get('admin_password','')

    if login_blocked('school-register', code):
        return jsonify({'error': TOO_MANY_ATTEMPTS[0]}), 429

    if not all([name, code, admin_username, admin_password]):
        return jsonify({'error': 'All fields required'}), 400
    if School.query.filter_by(code=code).first():
        record_login_failure('school-register', code)
        return jsonify({'error': f'School code {code} already exists'}), 400

    problem = password_error(admin_password, admin_username)
    if problem:
        record_login_failure('school-register', code)
        return jsonify({'error': problem}), 400
    if SchoolAdmin.query.filter_by(username=admin_username).first():
        record_login_failure('school-register', code)
        return jsonify({'error': 'That admin username is already taken'}), 400

    trial_end = date.today() + timedelta(days=TRIAL_DAYS)
    school = School(name=name, code=code, email=email, phone=phone,
                    county=county, plan='basic', status='trial',
                    trial_start=date.today(), trial_end=trial_end)
    db.session.add(school)
    db.session.flush()

    admin = SchoolAdmin(school_id=school.id, username=admin_username, role='coordinator')
    admin.set_password(admin_password)
    try:
        db.session.add(admin)
        db.session.commit()
    except IntegrityError:
        # Lost a race against a concurrent registration using the same
        # school code or admin username (unique constraints).
        db.session.rollback()
        record_login_failure('school-register', code)
        return jsonify({'error': 'That school code or admin username is already taken'}), 400
    log_action(school.id, 'system', 'registration', f'School {name} registered')
    clear_login_failures('school-register', code)
    return jsonify({'success': True, 'school_id': school.id,
                    'trial_end': trial_end.isoformat(),
                    'message': f'Welcome! Your 30-day free trial starts today.'})

# ════════════════════════════════════════
# PAYMENT APIs
# ════════════════════════════════════════
@app.route('/api/payment/info')
def payment_info():
    s = get_settings()
    return jsonify({
        'mpesa_number': s.mpesa_number,
        'mpesa_name':   s.mpesa_name,
        'plans': PLANS
    })

@app.route('/api/payment/submit', methods=['POST'])
def submit_payment():
    if not is_school_admin():
        return jsonify({'error': 'Unauthorised'}), 403
    data = request.get_json(silent=True) or {}
    mpesa_code = sanitize(data.get('mpesa_code','').upper())
    plan       = sanitize(data.get('plan','basic')).lower()
    phone      = sanitize(data.get('phone',''))
    try:
        amount = int(data.get('amount', 0))
    except (TypeError, ValueError):
        return jsonify({'error': 'Amount must be a whole number'}), 400

    if not mpesa_code or amount <= 0:
        return jsonify({'error': 'M-Pesa code and amount required'}), 400
    if plan not in PLANS:
        return jsonify({'error': 'Unknown subscription plan'}), 400
    if amount < PLANS[plan]['price']:
        return jsonify({
            'error': f"{plan.title()} plan costs KES {PLANS[plan]['price']}; "
                     f"received KES {amount}"
        }), 400
    if Payment.query.filter_by(mpesa_code=mpesa_code).first():
        return jsonify({'error': 'This M-Pesa code has already been submitted'}), 400

    p = Payment(school_id=current_school_id(), mpesa_code=mpesa_code,
                amount=amount, plan=plan, phone=phone, status='pending')
    db.session.add(p)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'This M-Pesa code has already been submitted'}), 400
    log_action(current_school_id(), 'admin', session.get('school_name'),
               f'Payment submitted: {mpesa_code} KES {amount} for {plan}')
    return jsonify({'success': True,
                    'message': 'Payment submitted. Super admin will verify within 24 hours.'})

@app.route('/api/payment/status')
def payment_status():
    if not is_school_admin(): return jsonify({'error': 'Unauthorised'}), 403
    payments = Payment.query.filter_by(school_id=current_school_id())\
               .order_by(Payment.submitted_at.desc()).all()
    school = School.query.get(current_school_id())
    return jsonify({
        'school_status': school.effective_status,
        'days_remaining': school.days_remaining(),
        'plan': school.plan,
        'payments': [{
            'mpesa_code': p.mpesa_code, 'amount': p.amount,
            'plan': p.plan, 'status': p.status,
            'submitted_at': p.submitted_at.strftime('%Y-%m-%d %H:%M')
        } for p in payments]
    })

# ════════════════════════════════════════
# SUPER ADMIN APIs
# ════════════════════════════════════════
@app.route('/api/super/schools')
def super_schools():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    schools = School.query.order_by(School.created_at.desc()).all()
    return jsonify([{
        'id': s.id, 'name': s.name, 'code': s.code,
        'plan': s.plan, 'status': s.effective_status,
        'days_remaining': s.days_remaining(),
        'trial_end': s.trial_end.isoformat() if s.trial_end else None,
        'subscription_end': s.subscription_end.isoformat() if s.subscription_end else None,
        'phone': s.phone, 'county': s.county,
        'teachers': Teacher.query.filter_by(school_id=s.id).count(),
        'routes': Route.query.filter_by(school_id=s.id).count(),
    } for s in schools])

@app.route('/api/super/payments')
def super_payments():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    payments = Payment.query.order_by(Payment.submitted_at.desc()).all()
    return jsonify([{
        'id': p.id, 'school': p.school.name, 'school_id': p.school_id,
        'mpesa_code': p.mpesa_code, 'amount': p.amount,
        'plan': p.plan, 'phone': p.phone, 'status': p.status,
        'submitted_at': p.submitted_at.strftime('%Y-%m-%d %H:%M')
    } for p in payments])

@app.route('/api/super/payment/<int:pid>/verify', methods=['POST'])
def verify_payment(pid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    p = Payment.query.get_or_404(pid)
    if p.status != 'pending':
        return jsonify({'error': f'Payment is already {p.status}'}), 409
    p.status = 'verified'
    p.verified_at = datetime.utcnow()
    # Activate school
    school = School.query.get(p.school_id)
    school.plan = p.plan
    school.status = 'active'
    today = date.today()
    current_end = school.subscription_end or today
    if current_end < today: current_end = today
    school.subscription_end = current_end + timedelta(days=30)
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Verified payment {p.mpesa_code} for {school.name} — activated {p.plan} until {school.subscription_end}')
    return jsonify({'success': True,
                    'message': f'{school.name} activated on {p.plan} plan until {school.subscription_end}'})

@app.route('/api/super/payment/<int:pid>/reject', methods=['POST'])
def reject_payment(pid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    p = Payment.query.get_or_404(pid)
    if p.status != 'pending':
        return jsonify({'error': f'Payment is already {p.status}'}), 409
    p.status = 'rejected'
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/super/school/<int:sid>/suspend', methods=['POST'])
def suspend_school(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    s = School.query.get_or_404(sid)
    s.status = 'suspended'
    db.session.commit()
    log_action(None, 'super', session.get('super_name'), f'Suspended school: {s.name}')
    return jsonify({'success': True})

@app.route('/api/super/school/<int:sid>/activate', methods=['POST'])
def activate_school(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    data = request.get_json() or {}
    s = School.query.get_or_404(sid)
    s.status = 'active'
    days = int(data.get('days', 30))
    s.subscription_end = date.today() + timedelta(days=days)
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Manually activated: {s.name} for {days} days')
    return jsonify({'success': True})

@app.route('/api/super/school/create', methods=['POST'])
def super_create_school():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    data = request.get_json()
    name           = sanitize(data.get('name',''))
    code           = sanitize(data.get('code','').upper())
    email          = sanitize(data.get('email',''))
    phone          = sanitize(data.get('phone',''))
    county         = sanitize(data.get('county',''))
    plan           = sanitize(data.get('plan','basic'))
    admin_username = sanitize(data.get('admin_username',''))
    admin_password = data.get('admin_password','')
    days           = int(data.get('days', 30))

    if not all([name, code, admin_username, admin_password]):
        return jsonify({'error': 'School name, code, admin username and password are required'}), 400
    if School.query.filter_by(code=code).first():
        return jsonify({'error': f'School code {code} already exists'}), 400
    problem = password_error(admin_password, admin_username)
    if problem:
        return jsonify({'error': problem}), 400
    if SchoolAdmin.query.filter_by(username=admin_username).first():
        return jsonify({'error': 'That admin username is already taken'}), 400

    school = School(
        name=name, code=code, email=email, phone=phone,
        county=county, plan=plan, status='active',
        trial_start=date.today(),
        trial_end=date.today() + timedelta(days=TRIAL_DAYS),
        subscription_end=date.today() + timedelta(days=days)
    )
    db.session.add(school)
    db.session.flush()
    admin = SchoolAdmin(school_id=school.id, username=admin_username, role='coordinator')
    admin.set_password(admin_password)
    db.session.add(admin)
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Created school: {name} ({code}) on {plan} plan')
    return jsonify({'success': True, 'school_id': school.id,
                    'message': f'{name} created successfully on {plan} plan.'})

@app.route('/api/super/school/<int:sid>/edit', methods=['PUT'])
def super_edit_school(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    s = School.query.get_or_404(sid)
    data = request.get_json()
    if 'name'   in data: s.name   = sanitize(data['name'])
    if 'email'  in data: s.email  = sanitize(data['email'])
    if 'phone'  in data: s.phone  = sanitize(data['phone'])
    if 'county' in data: s.county = sanitize(data['county'])
    if 'plan'   in data: s.plan   = sanitize(data['plan'])
    if 'status' in data: s.status = sanitize(data['status'])
    if 'subscription_end' in data and data['subscription_end']:
        try:
            s.subscription_end = date.fromisoformat(data['subscription_end'])
        except ValueError:
            pass
    db.session.commit()
    log_action(None, 'super', session.get('super_name'), f'Edited school: {s.name}')
    return jsonify({'success': True})

@app.route('/api/super/school/<int:sid>/reset-password', methods=['POST'])
def super_reset_admin_password(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    data = request.get_json()
    new_password = data.get('password','')
    admin = SchoolAdmin.query.filter_by(school_id=sid).first()
    if not admin:
        return jsonify({'error': 'No admin found for this school'}), 404
    problem = password_error(new_password, admin.username)
    if problem:
        return jsonify({'error': problem}), 400
    admin.set_password(new_password)
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Reset admin password for school id {sid}')
    return jsonify({'success': True, 'message': f'Password reset for {admin.username}'})

@app.route('/api/super/school/<int:sid>/delete', methods=['DELETE'])
def super_archive_school(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    s = School.query.get_or_404(sid)
    # Archive, never delete: keep schools, rosters and payment history for retention.
    s.status = 'suspended'
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Archived school: {s.name} (access suspended, data retained)')
    return jsonify({'success': True, 'archived': True,
                    'message': f'{s.name} archived. Records retained; use Activate to restore access.'})

@app.route('/api/super/stats')
def super_stats():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    schools = School.query.all()
    payments = Payment.query.filter_by(status='verified').all()
    pending = Payment.query.filter_by(status='pending').count()
    revenue = sum(p.amount for p in payments)
    return jsonify({
        'total_schools': len(schools),
        'active': sum(1 for s in schools if s.effective_status == 'active'),
        'trial': sum(1 for s in schools if s.effective_status == 'trial'),
        'expired': sum(1 for s in schools if s.effective_status == 'expired'),
        'suspended': sum(1 for s in schools if s.effective_status == 'suspended'),
        'total_revenue': revenue,
        'pending_payments': pending,
        'total_teachers': Teacher.query.count(),
    })

@app.route('/api/super/logs')
def super_logs():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    logs = AuditLog.query.order_by(AuditLog.timestamp.desc()).limit(200).all()
    return jsonify([{
        'time': l.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
        'school_id': l.school_id, 'user_type': l.user_type,
        'user_name': l.user_name, 'action': l.action, 'ip': l.ip
    } for l in logs])

@app.route('/api/super/settings', methods=['GET'])
def super_get_settings():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    s = get_settings()
    return jsonify({
        'mpesa_number':  s.mpesa_number,
        'mpesa_name':    s.mpesa_name,
        'platform_name': s.platform_name,
        'trial_days':    s.trial_days,
        'updated_at':    s.updated_at.strftime('%Y-%m-%d %H:%M') if s.updated_at else ''
    })

@app.route('/api/super/settings', methods=['PUT'])
def super_update_settings():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    data = request.get_json()
    s = get_settings()
    if 'mpesa_number'  in data: s.mpesa_number  = sanitize(data['mpesa_number'], 20)
    if 'mpesa_name'    in data: s.mpesa_name    = sanitize(data['mpesa_name'], 100)
    if 'platform_name' in data: s.platform_name = sanitize(data['platform_name'], 200)
    if 'trial_days'    in data:
        try: s.trial_days = max(1, int(data['trial_days']))
        except: pass
    s.updated_at = datetime.utcnow()
    db.session.commit()
    log_action(None, 'super', session.get('super_name'),
               f'Updated platform settings: M-Pesa {s.mpesa_number} / {s.mpesa_name}')
    return jsonify({'success': True, 'message': 'Settings saved successfully.'})

# ════════════════════════════════════════
# SUPER ADMIN TWO-FACTOR AUTHENTICATION
# ════════════════════════════════════════
def current_super_admin():
    sid = session.get('super_id')
    return db.session.get(SuperAdmin, sid) if sid else None

def _recovery_code_count(admin):
    try:
        return len(json.loads(admin.totp_recovery or '[]'))
    except ValueError:
        return 0

@app.route('/api/super/2fa/status', methods=['GET'])
def super_2fa_status():
    if not is_super(): return jsonify({'error': 'Unauthorised'}), 403
    sa = current_super_admin()
    if not sa: return jsonify({'error': 'Unauthorised'}), 403
    return jsonify({
        'enabled': bool(sa.totp_enabled),
        'recovery_codes_remaining': _recovery_code_count(sa),
    })

@app.route('/api/super/2fa/setup', methods=['POST'])
def super_2fa_setup():
    if not is_super(): return jsonify({'error': 'Unauthorised'}), 403
    sa = current_super_admin()
    if not sa: return jsonify({'error': 'Unauthorised'}), 403
    if sa.totp_enabled:
        return jsonify({'error': 'Disable two-factor authentication before setting it up again.'}), 409
    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(
        name=sa.username, issuer_name='My School Transport')
    return jsonify({'success': True, 'secret': secret, 'otpauth_url': uri})

@app.route('/api/super/2fa/enable', methods=['POST'])
def super_2fa_enable():
    if not is_super(): return jsonify({'error': 'Unauthorised'}), 403
    sa = current_super_admin()
    if not sa: return jsonify({'error': 'Unauthorised'}), 403
    if sa.totp_enabled:
        return jsonify({'error': 'Two-factor authentication is already enabled.'}), 409
    data = request.get_json(silent=True) or {}
    secret = str(data.get('secret') or '').strip().upper()
    code = str(data.get('code') or '').strip()
    # First enrollment must prove control beyond the password: the hosting
    # environment holds an enrollment token the attacker cannot read. When
    # SUPER_2FA_ENROLL_TOKEN is not configured we cannot gate, so enrollment
    # proceeds but alerts loudly.
    enroll_gate = os.environ.get('SUPER_2FA_ENROLL_TOKEN', '').strip()
    if enroll_gate:
        supplied = str(data.get('enroll_token') or '')
        if not hmac.compare_digest(supplied, enroll_gate):
            log_action(None, 'super', sa.username,
                       'Rejected 2FA enrollment (bad enrollment token)')
            send_alert('STS super-admin 2FA enrollment REJECTED',
                       f'account: {sa.username} — incorrect enrollment token')
            return jsonify({'error': 'Enrollment token missing or incorrect. '
                                     'Set SUPER_2FA_ENROLL_TOKEN in the hosting '
                                     'environment and supply its value.'}), 403
    else:
        send_alert('STS super-admin 2FA enrolled WITHOUT enrollment token',
                   f'account: {sa.username} — set SUPER_2FA_ENROLL_TOKEN to gate enrollment')
    if not re.fullmatch(r'[A-Z2-7]{24,64}', secret):
        return jsonify({'error': 'Start setup first.'}), 400
    try:
        valid = pyotp.TOTP(secret).verify(code, valid_window=1)
    except ValueError:
        valid = False
    if not valid:
        return jsonify({'error': 'Invalid authenticator code.'}), 400
    recovery = [f'{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}'
                for _ in range(10)]
    sa.totp_secret = secret
    sa.totp_recovery = json.dumps([generate_password_hash(c) for c in recovery])
    sa.totp_enabled = True
    sa.auth_version = (sa.auth_version or 0) + 1
    db.session.commit()
    session['super_auth_version'] = sa.auth_version
    session.pop('super_setup_required', None)
    log_action(None, 'super', sa.username, 'Enabled two-factor authentication')
    send_alert('STS super-admin 2FA enabled', f'account: {sa.username}')
    return jsonify({
        'success': True,
        'recovery_codes': recovery,
        'message': 'Two-factor authentication enabled. Store these recovery codes now; they are shown once.',
    })

@app.route('/api/super/2fa/disable', methods=['POST'])
def super_2fa_disable():
    if not is_super(): return jsonify({'error': 'Unauthorised'}), 403
    sa = current_super_admin()
    if not sa: return jsonify({'error': 'Unauthorised'}), 403
    if not sa.totp_enabled:
        return jsonify({'error': 'Two-factor authentication is not enabled.'}), 400
    code = (request.get_json(silent=True) or {}).get('code')
    if not verify_super_second_factor(sa, code):
        return jsonify({'error': 'Enter a valid authenticator or recovery code.'}), 400
    sa.totp_enabled = False
    sa.totp_secret = None
    sa.totp_recovery = None
    sa.auth_version = (sa.auth_version or 0) + 1
    db.session.commit()
    session['super_auth_version'] = sa.auth_version
    if app.config['SUPER_REQUIRE_2FA']:
        session['super_setup_required'] = True
    log_action(None, 'super', sa.username, 'Disabled two-factor authentication')
    send_alert('STS super-admin 2FA DISABLED', f'account: {sa.username}')
    return jsonify({'success': True, 'message': 'Two-factor authentication disabled.'})


@app.route('/api/super/alert-test', methods=['POST'])
def super_alert_test():
    """Verify the operator alert channel end to end (no secrets in the body)."""
    if not is_super(): return jsonify({'error': 'Unauthorised'}), 403
    sa = current_super_admin()
    if not sa: return jsonify({'error': 'Unauthorised'}), 403
    sent = send_alert('STS alert channel test',
                      f'requested by: {sa.username}')
    log_action(None, 'super', sa.username, 'Sent alert channel test')
    return jsonify({'success': bool(sent),
                    'message': 'Alert queued. Check the channel (dedup: 5 min per title).'
                    if sent else 'Alert not sent — see server log line for the reason.'})

# ════════════════════════════════════════
# SCHOOL ADMIN APIs (scoped to school)
# ════════════════════════════════════════
@app.route('/api/school/settings', methods=['GET'])
def school_settings():
    if not (is_school_admin() or session.get('teacher_id')):
        return jsonify({'error':'Unauthorised'}), 403
    school, err = get_school_or_403()
    if err: return err
    payload = {
        'name': school.name, 'code': school.code,
        'plan': school.plan, 'status': school.status,
        'days_remaining': school.days_remaining(),
        'morning_active': school.morning_active,
        'evening_active': school.evening_active,
        'public_link': school.public_link or ''
    }
    if is_school_admin():
        s = get_settings()
        payload.update({'mpesa_number': s.mpesa_number,
                        'mpesa_name': s.mpesa_name,
                        'plans': PLANS})
    return jsonify(payload)

@app.route('/api/school/settings', methods=['PUT'])
def update_school_settings():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    school, err = get_school_or_403()
    if err: return err
    data = request.get_json(silent=True) or {}
    if 'public_link' in data:
        link = sanitize(data.get('public_link')).strip()
        if link and not re.match(r'^https?://\S+$', link, re.IGNORECASE):
            return jsonify({'error': 'Public link must start with http:// or https://'}), 400
        school.public_link = link[:300]
    if 'morning_active' in data: school.morning_active = bool(data['morning_active'])
    if 'evening_active' in data: school.evening_active = bool(data['evening_active'])
    db.session.commit()
    return jsonify({'success': True})

# Teachers
@app.route('/api/teachers', methods=['GET'])
def get_teachers():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    teachers = Teacher.query.filter_by(school_id=current_school_id()).all()
    return jsonify([{'id':t.id,'name':t.name,'teaching_code':t.teaching_code,
                     'active':t.active,'authorised':t.authorised} for t in teachers])

@app.route('/api/teachers', methods=['POST'])
def add_teacher():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    school, err = get_school_or_403()
    if err: return err
    data = request.get_json()
    name = sanitize(data.get('name',''))
    code = sanitize(data.get('teaching_code',''))
    passcode = sanitize(data.get('passcode',''))
    if not all([name, code, passcode]):
        return jsonify({'error':'Name, code and passcode required'}), 400
    plan_limit = PLANS.get(school.plan,{}).get('teachers', 10)
    current_count = Teacher.query.filter_by(school_id=school.id, active=True).count()
    if current_count >= plan_limit:
        return jsonify({'error':f'Teacher limit reached for {school.plan} plan ({plan_limit} max). Upgrade to add more.'}), 400
    if Teacher.query.filter_by(school_id=school.id, teaching_code=code).first():
        return jsonify({'error':'Teaching code already exists in your school'}), 400
    t = Teacher(school_id=school.id, name=name, teaching_code=code,
                passcode=generate_password_hash(passcode),
                authorised=data.get('authorised',False))
    db.session.add(t)
    db.session.commit()
    return jsonify({'success': True, 'id': t.id})

@app.route('/api/teachers/<int:tid>', methods=['PUT'])
def update_teacher(tid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    t = Teacher.query.filter_by(id=tid, school_id=current_school_id()).first_or_404()
    data = request.get_json()
    if 'name' in data: t.name = sanitize(data['name'])
    if 'teaching_code' in data: t.teaching_code = sanitize(data['teaching_code'])
    if 'passcode' in data: t.passcode = generate_password_hash(sanitize(data['passcode']))
    if 'active' in data: t.active = data['active']
    if 'authorised' in data: t.authorised = data['authorised']
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/teachers/<int:tid>', methods=['DELETE'])
def delete_teacher(tid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    t = Teacher.query.filter_by(id=tid, school_id=current_school_id()).first_or_404()
    db.session.delete(t)
    db.session.commit()
    return jsonify({'success': True})

# Routes
@app.route('/api/routes', methods=['GET'])
def get_routes():
    sid = current_school_id()
    if not sid: return jsonify({'error':'Unauthorised'}), 403
    routes = Route.query.filter_by(school_id=sid).all()
    return jsonify([{'id':r.id,'name':r.name,'description':r.description,
                     'is_morning':r.is_morning,'active':r.active} for r in routes])

@app.route('/api/routes', methods=['POST'])
def add_route():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    sid = current_school_id()
    if not sid: return jsonify({'error':'Unauthorised'}), 403
    school = School.query.get(sid)
    if not school: return jsonify({'error':'School not found'}), 404
    data = request.get_json(silent=True) or {}
    name = sanitize(data.get('name',''))
    if not name:
        return jsonify({'error':'Route name required'}), 400
    active = data.get('active', True)
    if not isinstance(active, bool):
        return jsonify({'error':'Active must be true or false'}), 400
    plan_limit = PLANS.get(school.plan,{}).get('routes', 4)
    current_count = Route.query.filter_by(school_id=school.id, active=True).count()
    if active and current_count >= plan_limit:
        return jsonify({'error':f'Route limit reached for {school.plan} plan ({plan_limit} max). Upgrade to add more.'}), 400
    r = Route(school_id=school.id, name=name,
              description=sanitize(data.get('description','')),
              is_morning=data.get('is_morning', False), active=active)
    db.session.add(r)
    db.session.commit()
    return jsonify({'success': True, 'id': r.id})

@app.route('/api/routes/<int:rid>', methods=['PUT'])
def update_route(rid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    r = Route.query.filter_by(id=rid, school_id=current_school_id()).first_or_404()
    data = request.get_json()
    for f in ['name','description','is_morning','active']:
        if f in data: setattr(r, f, sanitize(data[f]) if f in ['name','description'] else data[f])
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/routes/<int:rid>', methods=['DELETE'])
def delete_route(rid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    r = Route.query.filter_by(id=rid, school_id=current_school_id()).first_or_404()
    db.session.delete(r)
    db.session.commit()
    return jsonify({'success': True})

# Roster
@app.route('/api/roster/generate', methods=['POST'])
def generate_roster_api():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    school, err = get_school_or_403()
    if err: return err
    data = request.get_json()
    target = date.fromisoformat(data.get('date', date.today().isoformat()))
    if is_weekend(target):
        return jsonify({'error':'Cannot generate roster for weekends'}), 400
    assignments = generate_roster(school.id, target)
    try:
        save_roster(school.id, assignments, target)
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'Roster changed while generating; reload and try again'}), 409
    log_action(school.id, 'admin', session.get('school_name'), f'Generated roster for {target}')
    return jsonify({'success': True, 'assignments': assignments})

@app.route('/api/roster')
def get_roster():
    sid = current_school_id()
    if not sid: return jsonify({'error':'Unauthorised'}), 403
    target = date.fromisoformat(request.args.get('date', date.today().isoformat()))
    assignments = DutyAssignment.query.filter_by(school_id=sid, duty_date=target).all()
    return jsonify([{
        'id':a.id,'teacher_name':a.teacher.name,
        'teaching_code':a.teacher.teaching_code,
        'route_name':a.route.name,'is_morning':a.is_morning,
        'status':a.status,'duty_date':a.duty_date.isoformat()
    } for a in assignments])

@app.route('/api/roster/teacher')
def teacher_roster():
    if not session.get('teacher_id'): return jsonify({'error':'Unauthorised'}), 403
    target = date.fromisoformat(request.args.get('date', date.today().isoformat()))
    assignments = DutyAssignment.query.filter_by(
        school_id=session['school_id'],
        teacher_id=session['teacher_id'], duty_date=target).all()
    return jsonify([{'route_name':a.route.name,'is_morning':a.is_morning,
                     'status':a.status,'duty_date':a.duty_date.isoformat()} for a in assignments])

@app.route('/api/roster/<int:aid>/absent', methods=['POST'])
def mark_absent(aid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    a = DutyAssignment.query.filter_by(id=aid, school_id=current_school_id()).first_or_404()
    a.status = 'absent'
    db.session.commit()
    on_duty = {x.teacher_id for x in DutyAssignment.query.filter_by(
        school_id=current_school_id(), duty_date=a.duty_date).all()}
    on_duty.discard(a.teacher_id)
    candidates = Teacher.query.filter_by(school_id=current_school_id(),
                                         active=True, authorised=True).all()
    suggestions = [{'id':t.id,'name':t.name,'teaching_code':t.teaching_code}
                   for t in candidates if t.id not in on_duty]
    return jsonify({'success': True, 'suggestions': suggestions})

@app.route('/api/roster/<int:aid>/replace', methods=['POST'])
def replace_teacher(aid):
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    a = DutyAssignment.query.filter_by(id=aid, school_id=current_school_id()).first_or_404()
    data = request.get_json(silent=True) or {}
    try:
        teacher_id = int(data.get('teacher_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Invalid teacher'}), 400
    teacher = Teacher.query.filter_by(
        id=teacher_id, school_id=current_school_id()).first()
    if not teacher:
        return jsonify({'error': 'Teacher not found for your school'}), 400
    a.teacher_id = teacher.id
    a.status = 'assigned'
    db.session.commit()
    return jsonify({'success': True})

@app.route('/api/logs')
def get_logs():
    if not is_school_admin(): return jsonify({'error':'Unauthorised'}), 403
    logs = AuditLog.query.filter_by(school_id=current_school_id())\
           .order_by(AuditLog.timestamp.desc()).limit(100).all()
    return jsonify([{'time':l.timestamp.strftime('%Y-%m-%d %H:%M:%S'),
                     'user_type':l.user_type,'user_name':l.user_name,
                     'action':l.action,'ip':l.ip} for l in logs])

# ── Teacher week roster (own duties only) ─
@app.route('/api/roster/teacher/week')
def teacher_week_roster():
    if not session.get('teacher_id'): return jsonify({'error':'Unauthorised'}), 403
    # Return Mon–Fri for the week containing 'date' param
    base = date.fromisoformat(request.args.get('date', date.today().isoformat()))
    # Find Monday of that week
    monday = base - timedelta(days=base.weekday())
    week = []
    for i in range(5):
        day = monday + timedelta(days=i)
        assignments = DutyAssignment.query.filter_by(
            school_id=session['school_id'],
            teacher_id=session['teacher_id'],
            duty_date=day).all()
        week.append({
            'date': day.isoformat(),
            'day': day.strftime('%A'),
            'short': day.strftime('%a %d %b'),
            'duties': [{'route_name': a.route.name, 'is_morning': a.is_morning,
                        'status': a.status} for a in assignments]
        })
    return jsonify(week)

# ── Super admin: view any school's roster ─
@app.route('/api/super/school/<int:sid>/roster')
def super_view_roster(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    target = date.fromisoformat(request.args.get('date', date.today().isoformat()))
    assignments = DutyAssignment.query.filter_by(school_id=sid, duty_date=target).all()
    return jsonify([{
        'id': a.id, 'teacher_name': a.teacher.name,
        'teaching_code': a.teacher.teaching_code,
        'route_name': a.route.name, 'is_morning': a.is_morning,
        'status': a.status, 'duty_date': a.duty_date.isoformat()
    } for a in assignments])

# ── Super admin: view any school's teachers ─
@app.route('/api/super/school/<int:sid>/teachers')
def super_view_teachers(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    teachers = Teacher.query.filter_by(school_id=sid).all()
    return jsonify([{'id': t.id, 'name': t.name, 'teaching_code': t.teaching_code,
                     'active': t.active, 'authorised': t.authorised} for t in teachers])

# ── Super admin: view any school's routes ─
@app.route('/api/super/school/<int:sid>/routes')
def super_view_routes(sid):
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    routes = Route.query.filter_by(school_id=sid).all()
    return jsonify([{'id': r.id, 'name': r.name, 'description': r.description,
                     'is_morning': r.is_morning, 'active': r.active} for r in routes])

# ── Super admin: live GPS tracking all schools ─
@app.route('/api/super/tracking')
def super_tracking():
    if not is_super(): return jsonify({'error':'Unauthorised'}), 403
    drivers = Driver.query.filter_by(active=True).all()
    return jsonify([{
        'id': d.id,
        'name': d.name,
        'phone': d.phone,
        'school_id': d.school_id,
        'school_name': d.school.name if d.school else None,
        'route_name': d.assigned_route.name if d.assigned_route else None,
        'is_tracking': d.is_tracking,
        'latitude': d.current_latitude,
        'longitude': d.current_longitude,
        'last_update': iso_utc(d.last_location_update)
    } for d in drivers])


# ----------------------------------------
# SECURITY HEADERS
# ----------------------------------------
@app.after_request
def security_headers(response):
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-XSS-Protection'] = '1; mode=block'
    response.headers['Content-Security-Policy'] = (
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://unpkg.com; "
        "style-src 'self' 'unsafe-inline' https://unpkg.com; "
        "img-src 'self' data: blob: https://*.tile.openstreetmap.org; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "object-src 'none'; frame-ancestors 'none'; "
        "base-uri 'self'; form-action 'self'"
    )
    return response

def migrate_location_history_schema(engine):
    inspector = inspect(engine)
    if not inspector.has_table('location_history'):
        raise RuntimeError('location_history table is missing.')

    existing_columns = {
        column['name'] for column in inspector.get_columns('location_history')
    }
    new_columns = (
        ('device_time', 'TIMESTAMP'),
        ('accuracy', 'FLOAT'),
        ('vehicle', 'VARCHAR(120)'),
    )
    with engine.begin() as connection:
        for column_name, column_type in new_columns:
            if column_name in existing_columns:
                continue
            if engine.dialect.name == 'postgresql':
                statement = (
                    f'ALTER TABLE location_history ADD COLUMN IF NOT EXISTS '
                    f'{column_name} {column_type}'
                )
            else:
                statement = (
                    f'ALTER TABLE location_history ADD COLUMN '
                    f'{column_name} {column_type}'
                )
            connection.execute(text(statement))
            existing_columns.add(column_name)

        connection.execute(text(
            'CREATE INDEX IF NOT EXISTS ix_location_history_driver_timestamp '
            'ON location_history (driver_id, timestamp)'
        ))

def cleanup_location_history(retention_days=None, now=None):
    if not app.config['GPS_HISTORY_CLEANUP_ENABLED']:
        raise RuntimeError(
            'Location history cleanup is disabled. Set GPS_HISTORY_CLEANUP_ENABLED=1 to run it.'
        )
    days = (
        app.config['GPS_HISTORY_RETENTION_DAYS']
        if retention_days is None else int(retention_days)
    )
    if days <= 0:
        raise ValueError('retention_days must be positive.')
    cutoff = (now or datetime.now(timezone.utc).replace(tzinfo=None)) - timedelta(days=days)
    deleted = LocationHistory.query.filter(
        LocationHistory.timestamp < cutoff
    ).delete(synchronize_session=False)
    db.session.commit()
    return deleted

# ----------------------------------------
# INIT DB
# ----------------------------------------
def init_db():
    with app.app_context():
        db.create_all()
        migrate_location_history_schema(db.engine)
        try:
            existing = {c['name'] for c in inspect(db.engine).get_columns('super_admin')}
            for column, statement in (
                ('totp_secret', 'ALTER TABLE super_admin ADD COLUMN totp_secret VARCHAR(64)'),
                ('totp_enabled', 'ALTER TABLE super_admin ADD COLUMN totp_enabled BOOLEAN DEFAULT FALSE'),
                ('totp_recovery', 'ALTER TABLE super_admin ADD COLUMN totp_recovery TEXT'),
                ('auth_version', 'ALTER TABLE super_admin ADD COLUMN auth_version INTEGER NOT NULL DEFAULT 0'),
            ):
                if column not in existing:
                    with db.engine.begin() as connection:
                        connection.execute(text(statement))
        except SQLAlchemyError as exc:
            print(f'WARNING: could not add 2FA columns: {exc}', flush=True)
        try:
            existing = {c['name'] for c in inspect(db.engine).get_columns('parent')}
            if 'phone_verified' not in existing:
                with db.engine.begin() as connection:
                    connection.execute(text(
                        'ALTER TABLE parent ADD COLUMN phone_verified BOOLEAN DEFAULT FALSE'))
        except SQLAlchemyError as exc:
            print(f'WARNING: could not add parent phone verification column: {exc}', flush=True)
        try:
            with db.engine.begin() as connection:
                connection.execute(text(
                    'CREATE UNIQUE INDEX IF NOT EXISTS ux_payment_mpesa_code '
                    'ON payment (mpesa_code)'
                ))
        except SQLAlchemyError as exc:
            print(f'WARNING: could not enforce unique payment codes: {exc}', flush=True)
        try:
            if db.engine.dialect.name == 'postgresql':
                with db.engine.begin() as connection:
                    connection.execute(text(
                        'ALTER TABLE teacher ALTER COLUMN passcode TYPE VARCHAR(256)'
                    ))
        except SQLAlchemyError as exc:
            print(f'WARNING: could not widen teacher passcode column: {exc}', flush=True)
        try:
            with db.engine.begin() as connection:
                connection.execute(text(
                    'CREATE UNIQUE INDEX IF NOT EXISTS ux_school_admin_username '
                    'ON school_admin (username)'
                ))
        except SQLAlchemyError as exc:
            print(f'WARNING: could not enforce unique admin usernames: {exc}', flush=True)
        for label, statement in (
            ('one teacher per duty shift',
             'CREATE UNIQUE INDEX IF NOT EXISTS ux_duty_teacher_date_shift '
             'ON duty_assignment (school_id, teacher_id, duty_date, is_morning)'),
            ('one teacher per route shift',
             'CREATE UNIQUE INDEX IF NOT EXISTS ux_duty_route_date_shift '
             'ON duty_assignment (school_id, route_id, duty_date, is_morning)'),
        ):
            try:
                with db.engine.begin() as connection:
                    connection.execute(text(statement))
            except SQLAlchemyError as exc:
                print(f'WARNING: could not enforce {label}: {exc}', flush=True)
        if not SuperAdmin.query.first():
            bootstrap_password = (
                os.environ.get('SUPERADMIN_INITIAL_PASSWORD')
                or os.environ.get('SUPERADMIN_PASSWORD', '')
            )
            if bootstrap_password:
                if not 12 <= len(bootstrap_password) <= 128:
                    raise RuntimeError(
                        'Super-admin bootstrap password must be between 12 and 128 characters.'
                    )
                bootstrap_username = (
                    os.environ.get('SUPERADMIN_USERNAME', '').strip() or 'superadmin'
                )
                sa = SuperAdmin(username=bootstrap_username)
                sa.set_password(bootstrap_password)
                db.session.add(sa)
                db.session.commit()
                print('Initial super-admin account created.', flush=True)
            else:
                print(
                    'No super-admin account exists. Set SUPERADMIN_INITIAL_PASSWORD '
                    '(or SUPERADMIN_USERNAME and SUPERADMIN_PASSWORD), or run '
                    'scripts/reset_superadmin_password.py to create one. '
                    'No default account was created.',
                    flush=True,
                )
        reset_password = os.environ.get('SUPERADMIN_RESET_PASSWORD')
        if reset_password:
            if not 12 <= len(reset_password) <= 128:
                raise RuntimeError(
                    'SUPERADMIN_RESET_PASSWORD must be between 12 and 128 characters.'
                )
            username = os.environ.get('SUPERADMIN_USERNAME', 'superadmin')
            admin = SuperAdmin.query.filter_by(username=username).first()
            if not admin:
                raise RuntimeError('SUPERADMIN_RESET_PASSWORD target account was not found.')
            admin.set_password(reset_password)
            admin.auth_version = (admin.auth_version or 0) + 1
            db.session.commit()
            print('Super-admin password rotated from deployment configuration.')
        if not PlatformSettings.query.first():
            db.session.add(PlatformSettings())
            db.session.commit()
            print('Platform settings initialised.')

# Keep ride-hailing routes separate from the legacy school transport APIs.
from ride_api import ride_bp
app.register_blueprint(ride_bp)

# Initialise the database during normal app startup. Recovery tooling can skip
# this to avoid creating bootstrap accounts while importing the application.
if os.environ.get('STS_SKIP_DB_INIT') != '1':
    init_db()

# ----------------------------------------
# GPS HISTORY CLEANUP DAEMON (hosted only)
# ----------------------------------------
def _gps_cleanup_loop():
    while True:
        try:
            with app.app_context():
                removed = cleanup_location_history()
            if removed:
                print(f'GPS cleanup: removed {removed} expired rows.', flush=True)
        except Exception as exc:
            print(f'WARNING: GPS cleanup failed: {exc}', flush=True)
            send_alert('STS GPS cleanup failed', str(exc))
        time.sleep(24 * 3600)

if IS_HOSTED and app.config['GPS_HISTORY_CLEANUP_ENABLED']:
    threading.Thread(target=_gps_cleanup_loop, daemon=True, name='gps-cleanup').start()

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    app.run(host='0.0.0.0', port=port, debug=False)
