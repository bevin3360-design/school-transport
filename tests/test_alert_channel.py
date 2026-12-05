import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ['DATABASE_URL'] = 'sqlite:///:memory:'

from app import app, send_alert, _alert_last_sent


class _CaptureHandler(BaseHTTPRequestHandler):
    seen = {}

    def do_POST(self):
        length = int(self.headers.get('Content-Length', 0))
        _CaptureHandler.seen = {
            'ua': self.headers.get('User-Agent', ''),
            'body': self.rfile.read(length),
        }
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


class AlertChannelTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        self.client = app.test_client()
        _CaptureHandler.seen = {}
        _alert_last_sent.clear()

    def test_channel_test_route_requires_super(self):
        response = self.client.post('/api/super/alert-test', json={})
        self.assertEqual(response.status_code, 403)

    def test_send_alert_does_not_use_the_blocked_default_user_agent(self):
        server = HTTPServer(('127.0.0.1', 0), _CaptureHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        os.environ['ALERT_WEBHOOK_URL'] = f'http://127.0.0.1:{server.server_port}/hook'
        try:
            self.assertTrue(send_alert('Alert channel test', 'probe'))
            waiter = threading.Event()
            for _ in range(60):
                if _CaptureHandler.seen:
                    break
                waiter.wait(0.05)
        finally:
            os.environ.pop('ALERT_WEBHOOK_URL', None)
            server.shutdown()
            server.server_close()
        ua = _CaptureHandler.seen.get('ua', '')
        self.assertTrue(ua, 'webhook never received the alert')
        self.assertNotIn('Python-urllib', ua,
                         'Discord rejects the urllib default UA with 403')
        self.assertIn('Mozilla/5.0', ua)


if __name__ == '__main__':
    unittest.main()
