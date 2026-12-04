import os
import unittest

os.environ['DATABASE_URL'] = 'sqlite:///:memory:'

from app import (
    Driver, DutyAssignment, Parent, Route, School, Teacher,
    app, db, _login_attempts,
)
from datetime import date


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


if __name__ == '__main__':
    unittest.main()
