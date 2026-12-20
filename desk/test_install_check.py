"""Installation check (L4, ADR-050)."""
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import install_check as ic
from .models import Organization, WorkerHeartbeat
from .tests import Fixtures

GOOD_KEY = 'k' * 20 + 'Q7xZp2Lm9Rt4Vb8Nc3Hs6Jd1Fg5Wy0Ue' + 'a' * 10


def status(rows, title):
    return next(r[0] for r in rows if r[1] == title)


class InstallCheckTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    @override_settings(DEBUG=False, SECRET_KEY=GOOD_KEY, ALLOWED_HOSTS=['itsm.example.com'], STUDIO_ENVIRONMENT='production',
                       CSRF_TRUSTED_ORIGINS=['https://itsm.example.com'], EMAIL_BACKEND='django.core.mail.backends.smtp.EmailBackend')
    def test_production_settings_pass(self):
        rows = ic._settings()
        for title in ('DEBUG', 'SECRET_KEY', 'ALLOWED_HOSTS', 'STUDIO_ENVIRONMENT', 'CSRF_TRUSTED_ORIGINS', '메일 발송'):
            self.assertEqual(status(rows, title), ic.OK, title)
        self.assertNotIn(GOOD_KEY, str(rows))  # never printed

    @override_settings(DEBUG=True, SECRET_KEY=ic.DEV_SECRET, ALLOWED_HOSTS=['*'], CSRF_TRUSTED_ORIGINS=['http://x'],
                       EMAIL_BACKEND='django.core.mail.backends.console.EmailBackend')
    def test_unsafe_settings_fail(self):
        rows = ic._settings()
        for title in ('DEBUG', 'SECRET_KEY', 'ALLOWED_HOSTS'):
            self.assertEqual(status(rows, title), ic.FAIL, title)
        self.assertEqual(status(rows, 'CSRF_TRUSTED_ORIGINS'), ic.WARN)
        self.assertEqual(status(rows, '메일 발송'), ic.WARN)

    def test_organizations_need_an_active_administrator(self):
        rows = ic._organizations()
        self.assertEqual(status(rows, f'관리자 · {self.org.name}'), ic.OK)
        Organization.objects.create(name='Gamma')
        self.assertEqual(status(ic._organizations(), '관리자 · Gamma'), ic.FAIL)

    def test_worker_heartbeat_age(self):
        now = timezone.now()
        self.assertEqual(ic._worker(now)[0][0], ic.WARN)
        WorkerHeartbeat.objects.create(worker='w1', host='h', pid=1, started_at=now, last_seen_at=now - timedelta(seconds=30))
        self.assertEqual(ic._worker(now)[0][0], ic.OK)
        self.assertEqual(ic._worker(now + timedelta(minutes=5))[0][0], ic.WARN)

    def test_command_fails_on_development_database(self):
        out = StringIO()
        with self.assertRaises(SystemExit):
            call_command('check_install', stdout=out)
        text = out.getvalue()
        from django.db import connection
        if connection.vendor == 'sqlite': self.assertIn('| FAIL | 데이터베이스 종류 | sqlite', text)
        else: self.assertIn('| OK | 데이터베이스 종류 | PostgreSQL', text)
        self.assertIn('| OK | 마이그레이션 | 모두 적용 |', text)
        self.assertIn('판정: 실패', text)
