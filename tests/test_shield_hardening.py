import os
import unittest
from pathlib import Path
from unittest import mock

os.environ['DATABASE_URL'] = 'sqlite:///:memory:'

import pyotp
from werkzeug.security import check_password_hash

from app import (
    AuthState, Driver, DutyAssignment, HASH_PREFIXES, LocationHistory, Parent,
    Route, School, SchoolAdmin, SuperAdmin, Teacher, app, db, _login_attempts,
)
from datetime import date, datetime, timedelta


class ShieldHardeningTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        _login_attempts.clear()
        self.client = app.test_client()
        with app.app_context():
            db.drop_all()
            db.create_all()
            self.school = School(name='Shield School', code='SHD', status='active',
                                 morning_active=True)
            db.session.add(self.school)
            db.session.flush()
            self.route = Route(school_id=self.school.id, name='Shield Route',
                               is_morning=True, active=True)
            db.session.add(self.route)
            db.session.flush()
            driver = Driver(school_id=self.school.id, name='Shield Driver',
                            phone='0700000101', password_hash='x', active=True,
                            assigned_route_id=self.route.id)
            parent = Parent(school_id=self.school.id, name='Shield Parent',
                            phone='0700000102', password_hash='x',
                            assigned_route_id=self.route.id)
            teacher = Teacher(school_id=self.school.id, name='Shield Teacher',
                              teaching_code='SECRET-CODE-1', passcode='9999',
                              authorised=True, active=True)
            db.session.add_all([driver, parent, teacher])
            db.session.flush()
            db.session.add(DutyAssignment(
                school_id=self.school.id, teacher_id=teacher.id,
                route_id=self.route.id, duty_date=date.today(),
                is_morning=True, status='assigned'))
            db.session.commit()
            self.parent_id = parent.id
            self.driver_id = driver.id
            self.school_id = self.school.id

    def as_parent(self):
        with self.client.session_transaction() as session:
            session.clear()
            session['parent_id'] = self.parent_id

    def test_parent_track_bus_never_exposes_teacher_login_code(self):
        self.as_parent()
        response = self.client.get('/api/parent/track-bus')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json['teacher']['name'], 'Shield Teacher')
        self.assertNotIn('teaching_code', response.json['teacher'])
        self.assertNotIn(b'SECRET-CODE-1', response.data)

    def test_security_headers_include_csp(self):
        response = self.client.get('/privacy')
        csp = response.headers.get('Content-Security-Policy', '')
        self.assertIn("default-src 'self'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("https://*.tile.openstreetmap.org", csp)

    def test_no_wildcard_cors_on_api_responses(self):
        response = self.client.get('/api/payment/info')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn('Access-Control-Allow-Origin', response.headers)

    def test_parent_register_failures_are_throttled(self):
        payload = {'school_code': 'NOPE', 'name': 'Attacker',
                   'phone': '0700000999', 'password': 'Sup3rSecret!'}
        for _ in range(8):
            r = self.client.post('/api/parent/register', json=payload)
            self.assertEqual(r.status_code, 404)
        blocked = self.client.post('/api/parent/register', json=payload)
        self.assertEqual(blocked.status_code, 429)

    def test_school_register_failures_are_throttled(self):
        payload = {'name': 'Dup School', 'code': 'DUPX',
                   'admin_username': 'dupadmin', 'admin_password': 'x'}
        for _ in range(8):
            r = self.client.post('/api/register', json=payload)
            self.assertEqual(r.status_code, 400)
        blocked = self.client.post('/api/register', json=payload)
        self.assertEqual(blocked.status_code, 429)

    def test_throttle_state_is_cleared_between_tests(self):
        self.assertFalse(_login_attempts,
                         'shared throttle dict must start empty each test')

    def _fail_teacher_logins(self, count, user_agent):
        for _ in range(count):
            r = self.client.post('/api/teacher/login', json={
                'school_code': 'SHD', 'teaching_code': 'SECRET-CODE-1',
                'passcode': '0000'},
                headers={'User-Agent': user_agent})
            self.assertEqual(r.status_code, 401)

    def test_teacher_throttle_survives_client_switch(self):
        self._fail_teacher_logins(8, 'attacker-device')
        good = self.client.post('/api/teacher/login', json={
            'school_code': 'SHD', 'teaching_code': 'SECRET-CODE-1',
            'passcode': '9999'}, headers={'User-Agent': 'victim-device'})
        self.assertEqual(good.status_code, 429)

    def test_login_throttle_persists_across_restart(self):
        self._fail_teacher_logins(8, 'attacker-device')
        _login_attempts.clear()  # simulate the process restarting
        good = self.client.post('/api/teacher/login', json={
            'school_code': 'SHD', 'teaching_code': 'SECRET-CODE-1',
            'passcode': '9999'}, headers={'User-Agent': 'victim-device'})
        self.assertEqual(good.status_code, 429)

    def test_successful_login_clears_persisted_throttle(self):
        self._fail_teacher_logins(3, 'device-x')
        with app.app_context():
            self.assertIsNotNone(AuthState.query.get('teacher|shd:secret-code-1'))
        ok = self.client.post('/api/teacher/login', json={
            'school_code': 'SHD', 'teaching_code': 'SECRET-CODE-1',
            'passcode': '9999'}, headers={'User-Agent': 'device-x'})
        self.assertEqual(ok.status_code, 200)
        with app.app_context():
            self.assertIsNone(AuthState.query.get('teacher|shd:secret-code-1'))
        self.assertFalse(_login_attempts)

    def test_throttle_persistence_can_be_disabled_for_tests(self):
        app.config['PERSISTENT_LOGIN_THROTTLE'] = False
        try:
            self._fail_teacher_logins(2, 'device-y')
            with app.app_context():
                self.assertEqual(AuthState.query.count(), 0)
        finally:
            app.config['PERSISTENT_LOGIN_THROTTLE'] = True

    def test_legacy_plaintext_passcode_upgraded_on_login(self):
        r = self.client.post('/api/teacher/login', json={
            'school_code': 'SHD', 'teaching_code': 'SECRET-CODE-1',
            'passcode': '9999'})
        self.assertEqual(r.status_code, 200)
        with app.app_context():
            stored = Teacher.query.filter_by(teaching_code='SECRET-CODE-1') \
                                  .first().passcode
        self.assertTrue(stored.startswith(HASH_PREFIXES))
        self.assertTrue(check_password_hash(stored, '9999'))

    def as_school_admin(self):
        with self.client.session_transaction() as session:
            session.clear()
            session['school_admin_id'] = 1
            session['school_id'] = self.school_id

    def test_new_teacher_passcode_is_hashed_on_create(self):
        self.as_school_admin()
        r = self.client.post('/api/teachers', json={
            'name': 'New Teacher', 'teaching_code': 'TCH-NEW',
            'passcode': '4321', 'authorised': True})
        self.assertEqual(r.status_code, 200)
        with app.app_context():
            stored = Teacher.query.filter_by(teaching_code='TCH-NEW') \
                                  .first().passcode
        self.assertTrue(stored.startswith(HASH_PREFIXES))
        self.assertNotEqual(stored, '4321')

    def test_duplicate_admin_username_is_rejected(self):
        first = self.client.post('/api/register', json={
            'name': 'First School', 'code': 'ONE',
            'admin_username': 'sharedadmin',
            'admin_password': 'Str0ng-Pass99'})
        self.assertEqual(first.status_code, 200)
        second = self.client.post('/api/register', json={
            'name': 'Second School', 'code': 'TWO',
            'admin_username': 'sharedadmin',
            'admin_password': 'Str0ng-Pass99'})
        self.assertEqual(second.status_code, 400)
        self.assertIn('username', second.json['error'].lower())
        with app.app_context():
            self.assertEqual(
                SchoolAdmin.query.filter_by(username='sharedadmin').count(), 1)

    def test_super_without_2fa_is_gated_until_enrolled(self):
        app.config['SUPER_REQUIRE_2FA'] = True
        try:
            with app.app_context():
                sa = SuperAdmin(username='gated')
                sa.set_password('correct-password1')
                db.session.add(sa)
                db.session.commit()
            login = self.client.post('/api/super/login', json={
                'username': 'gated', 'password': 'correct-password1'})
            self.assertEqual(login.status_code, 200)
            self.assertTrue(login.json.get('setup_required'))
            blocked = self.client.get('/api/super/schools')
            self.assertEqual(blocked.status_code, 403)
            self.assertTrue(blocked.json.get('setup_required'))
            setup = self.client.post('/api/super/2fa/setup')
            self.assertEqual(setup.status_code, 200)
            secret = setup.json['secret']
            enable = self.client.post('/api/super/2fa/enable', json={
                'secret': secret, 'code': pyotp.TOTP(secret).now()})
            self.assertEqual(enable.status_code, 200)
            with self.client.session_transaction() as session:
                self.assertNotIn('super_setup_required', session)
            self.assertEqual(self.client.get('/api/super/schools').status_code, 200)
        finally:
            app.config['SUPER_REQUIRE_2FA'] = False

    def test_driver_panel_escapes_parent_fields_in_markup(self):
        # Regression guard for the assurance-pass XSS finding: API-fed values
        # must never be interpolated raw into inline JS handlers.
        template = (Path(__file__).resolve().parents[1] / 'sts-platform'
                    / 'templates' / 'driver.html').read_text(encoding='utf-8')
        self.assertNotIn("onclick=\"callParent('${", template)
        self.assertNotIn("onclick=\"notifyParent('${", template)
        self.assertIn("js-call-parent", template)
        self.assertIn("escapeHtml(p.name)", template)
        self.assertIn("escapeHtml(a.parent_name)", template)

    def test_admin_super_and_portal_panels_escape_api_values(self):
        # Regression guards for the round-7 assurance findings: every panel
        # that renders API-fed strings must escape them and avoid raw
        # interpolation into inline handlers, hrefs, or clipboard calls.
        base = Path(__file__).resolve().parents[1] / 'sts-platform'
        admin_js = (base / 'static' / 'js' / 'admin.js').read_text(encoding='utf-8')
        self.assertNotIn("editTeacher(${JSON.stringify", admin_js)
        self.assertNotIn("editRoute(${JSON.stringify", admin_js)
        self.assertNotIn("${p.name}", admin_js)
        self.assertIn('data-action="delete-parent"', admin_js)
        self.assertIn('data-action="edit-teacher"', admin_js)
        super_js = (base / 'static' / 'js' / 'super.js').read_text(encoding='utf-8')
        self.assertNotIn("openEditSchool(${JSON.stringify", super_js)
        self.assertNotIn("${s.name}", super_js)
        self.assertIn('data-action="edit-school"', super_js)
        self.assertIn('data-action="delete-school"', super_js)
        teacher_html = (base / 'templates' / 'teacher.html').read_text(encoding='utf-8')
        self.assertNotIn('href="${d.public_link}"', teacher_html)
        self.assertNotIn("writeText('${d.public_link}')", teacher_html)
        self.assertIn('linkEl.textContent = d.public_link', teacher_html)
        self.assertIn('function esc(', teacher_html)
        parent_html = (base / 'templates' / 'parent.html').read_text(encoding='utf-8')
        self.assertNotIn('${data.route_name}', parent_html)
        self.assertNotIn('${sess.child_name}', parent_html)
        self.assertIn('escapeHtml(sess.child_name)', parent_html)
        payment_html = (base / 'templates' / 'payment.html').read_text(encoding='utf-8')
        self.assertNotIn('${p.name}', payment_html)
        self.assertIn('${esc(p.name)}', payment_html)
        self.assertIn('function esc(', payment_html)

    def test_stale_super_session_invalidated_after_2fa_change(self):
        # F7: a super session minted before a 2FA enrollment/disable must be
        # rejected once the account's auth version bumps.
        with app.app_context():
            sa = SuperAdmin(username='epocher')
            sa.set_password('correct-password1')
            db.session.add(sa)
            db.session.commit()
        payload = {'username': 'epocher', 'password': 'correct-password1'}
        fresh = app.test_client()
        stale = app.test_client()
        self.assertEqual(fresh.post('/api/super/login', json=payload).status_code, 200)
        self.assertEqual(stale.post('/api/super/login', json=payload).status_code, 200)
        self.assertEqual(stale.get('/api/super/schools').status_code, 200)
        setup = fresh.post('/api/super/2fa/setup')
        self.assertEqual(setup.status_code, 200)
        secret = setup.json['secret']
        enable = fresh.post('/api/super/2fa/enable', json={
            'secret': secret, 'code': pyotp.TOTP(secret).now()})
        self.assertEqual(enable.status_code, 200)
        stale_check = stale.get('/api/super/schools')
        self.assertEqual(stale_check.status_code, 403)
        with stale.session_transaction() as session:
            self.assertNotIn('super_id', session)
        self.assertEqual(fresh.get('/api/super/schools').status_code, 200)
        third = app.test_client()
        login3 = third.post('/api/super/login', json={
            **payload, 'totp_code': pyotp.TOTP(secret).now()})
        self.assertEqual(login3.status_code, 200)
        disable = fresh.post('/api/super/2fa/disable', json={
            'code': pyotp.TOTP(secret).now()})
        self.assertEqual(disable.status_code, 200)
        self.assertEqual(third.get('/api/super/schools').status_code, 403)
        self.assertEqual(fresh.get('/api/super/schools').status_code, 200)

    def test_super_2fa_enrollment_requires_gate_token(self):
        with app.app_context():
            sa = SuperAdmin(username='gated-token')
            sa.set_password('correct-password1')
            db.session.add(sa)
            db.session.commit()
        app.config['SUPER_REQUIRE_2FA'] = True
        with mock.patch.dict(os.environ, {'SUPER_2FA_ENROLL_TOKEN': 'gate-123'}):
            try:
                login = self.client.post('/api/super/login', json={
                    'username': 'gated-token', 'password': 'correct-password1'})
                self.assertEqual(login.status_code, 200)
                setup = self.client.post('/api/super/2fa/setup')
                self.assertEqual(setup.status_code, 200)
                secret = setup.json['secret']
                missing = self.client.post('/api/super/2fa/enable', json={
                    'secret': secret, 'code': pyotp.TOTP(secret).now()})
                self.assertEqual(missing.status_code, 403)
                with app.app_context():
                    self.assertFalse(
                        SuperAdmin.query.filter_by(username='gated-token')
                        .first().totp_enabled)
                wrong = self.client.post('/api/super/2fa/enable', json={
                    'secret': secret, 'code': pyotp.TOTP(secret).now(),
                    'enroll_token': 'nope'})
                self.assertEqual(wrong.status_code, 403)
                good = self.client.post('/api/super/2fa/enable', json={
                    'secret': secret, 'code': pyotp.TOTP(secret).now(),
                    'enroll_token': 'gate-123'})
                self.assertEqual(good.status_code, 200)
                with app.app_context():
                    self.assertTrue(
                        SuperAdmin.query.filter_by(username='gated-token')
                        .first().totp_enabled)
            finally:
                app.config['SUPER_REQUIRE_2FA'] = False

    def test_gps_cleanup_removes_only_expired_rows(self):
        now = datetime(2026, 12, 4, 12, 0, 0)
        with app.app_context():
            db.session.add_all([
                LocationHistory(driver_id=self.driver_id, latitude=1.0,
                                longitude=2.0, timestamp=now - timedelta(days=45)),
                LocationHistory(driver_id=self.driver_id, latitude=1.0,
                                longitude=2.0, timestamp=now - timedelta(days=15)),
            ])
            db.session.commit()
        app.config['GPS_HISTORY_CLEANUP_ENABLED'] = True
        app.config['GPS_HISTORY_RETENTION_DAYS'] = 30
        try:
            from app import cleanup_location_history
            with app.app_context():
                removed = cleanup_location_history(now=now)
                self.assertEqual(removed, 1)
                self.assertEqual(LocationHistory.query.count(), 1)
                remaining = LocationHistory.query.first()
                self.assertGreater(remaining.timestamp, now - timedelta(days=30))
        finally:
            app.config['GPS_HISTORY_CLEANUP_ENABLED'] = False


if __name__ == '__main__':
    unittest.main()
