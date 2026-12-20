"""Load-test harness against a live server (L1, ADR-047): sign-in, scenarios, report and thresholds."""
import json
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import LiveServerTestCase, override_settings

from desk import loadtest


@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class LoadTestHarnessTests(LiveServerTestCase):
    def _fixture_teardown(self):
        # Same as the browser E2E test: SQLite flushes with DELETE, so lift the append-only triggers for the flush.
        if connection.vendor != 'sqlite': return super()._fixture_teardown()
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND (sql LIKE '%append only%' OR sql LIKE '%immutable source fields%' OR sql LIKE '%immutable custody record%')")
            triggers = cursor.fetchall()
            for name, _ in triggers: cursor.execute(f'DROP TRIGGER "{name}"')
        try: super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for _, sql in triggers: cursor.execute(sql)

    def test_seed_and_run(self):
        folder = tempfile.mkdtemp()
        accounts = os.path.join(folder, 'accounts.json')
        with mock.patch.dict(os.environ, {'LOAD_TEST_PASSWORD': 'load-test-only-1'}):
            call_command('seed_load', yes=True, agents=2, requesters=2, tickets=30, accounts=accounts, stdout=StringIO(), stderr=StringIO())
            listing = json.load(open(accounts, encoding='utf-8'))['accounts']
            self.assertEqual(sorted(a['kind'] for a in listing), ['agent', 'agent', 'requester', 'requester'])
            # one virtual user at a time: the in-memory SQLite test database does not take concurrent writers
            steps = set()
            for kind in ('agent', 'requester'):
                account = next(a for a in listing if a['kind'] == kind)
                result = loadtest.run(self.live_server_url, [(account['username'], kind)], 'load-test-only-1', duration=2, ramp=0, write_every=1)
                self.assertEqual(result['login_errors'], 0, result['login_example'])
                self.assertEqual(result['errors'], 0, [s for s in result['steps'] if s['errors']])
                steps |= {s['step'] for s in result['steps']}
            self.assertTrue({'GET /work/incidents', 'GET /portal/incidents', 'POST /api/v1/incidents', 'GET /work/incidents/<id>'} <= steps, steps)
            self.assertEqual(loadtest.verdict(result, 60000, 0.0), [])
            self.assertIn('| GET / |', loadtest.markdown(result))
            # a wrong password fails sign-in and the verdict
            bad = loadtest.run(self.live_server_url, [(listing[0]['username'], 'agent')], 'wrong-password-x', duration=0, ramp=0)
            self.assertEqual(bad['login_errors'], 1)
            self.assertTrue(loadtest.verdict(bad, 1000, 0.01))
            report = os.path.join(folder, 'report.md')
            with self.assertRaises(SystemExit):  # an impossible threshold fails the command
                call_command('load_test', base_url=self.live_server_url, accounts=accounts, users=1, duration=1, ramp=0, p95_ms=0.001, report=report, stdout=StringIO())
            self.assertIn('판정: 실패', open(report, encoding='utf-8').read())

    def test_refuses_without_confirmation(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError): call_command('seed_load', stdout=StringIO())
        with mock.patch.dict(os.environ, {'LOAD_TEST_PASSWORD': 'short'}), self.assertRaises(CommandError):
            call_command('seed_load', yes=True, stdout=StringIO())
