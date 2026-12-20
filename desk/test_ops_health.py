"""G3 (ADR-035): health probes, metrics and the backup rehearsal command."""
import io
import json
import os
import shutil
import tempfile
import uuid
from unittest import mock, skipUnless

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.test import TestCase, TransactionTestCase, override_settings

from . import ops_health
from .management.commands.backup_rehearsal import compare
from .models import OutboxEvent
from .test_catalog import CatalogFixtures


class ProbeTests(CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_catalog()

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_probes_answer_over_plain_http_without_a_session(self):
        r = self.client.get('/healthz')
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json(), {'status': 'ok'})
        self.assertEqual(r['Cache-Control'], 'no-store')
        r = self.client.get('/readyz')
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()['checks'], {'database': 'ok', 'migrations': 'ok'})
        # Other pages still redirect to HTTPS.
        self.assertEqual(self.client.get('/login/').status_code, 301)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_probes_ignore_menu_access_for_signed_in_users(self):
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/healthz').status_code, 200)
        self.assertEqual(self.client.get('/readyz').status_code, 200)
        self.assertEqual(self.client.post('/healthz').status_code, 405)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_readiness_fails_on_pending_migrations_and_database_errors(self):
        with mock.patch('django.db.migrations.executor.MigrationExecutor.migration_plan', return_value=[('m', False)]):
            r = self.client.get('/readyz')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json()['checks']['migrations'], 'pending: 1')
        broken = mock.MagicMock()
        broken.__getitem__.return_value.cursor.side_effect = RuntimeError('down')
        with mock.patch.object(ops_health, 'connections', broken):
            r = self.client.get('/readyz')
        self.assertEqual(r.status_code, 503)
        self.assertEqual(r.json(), {'status': 'unavailable', 'checks': {'database': 'error: RuntimeError'}})

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_readiness_fails_while_draining(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            flag = os.path.join(d, 'draining')
            with mock.patch.dict(os.environ, {'DRAIN_FILE': flag}):
                self.assertEqual(self.client.get('/readyz').status_code, 200)
                open(flag, 'w').close()
                r = self.client.get('/readyz')
                self.assertEqual(r.status_code, 503)
                self.assertEqual(r.json()['checks'], {'draining': 'yes'})
                self.assertEqual(self.client.get('/healthz').status_code, 200)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_metrics_are_off_unless_a_token_is_configured(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop('METRICS_TOKEN', None)
            self.assertEqual(self.client.get('/metrics').status_code, 404)
        with mock.patch.dict(os.environ, {'METRICS_TOKEN': 'scrape-secret-7f3'}):
            self.assertEqual(self.client.get('/metrics').status_code, 401)
            self.assertEqual(self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer wrong').status_code, 401)

    @override_settings(SECURE_SSL_REDIRECT=False)
    def test_metrics_report_queue_depth_and_failures(self):
        OutboxEvent.objects.all().delete()
        OutboxEvent.objects.create(organization=self.org, event_type='x', entity_id=uuid.uuid4())
        OutboxEvent.objects.create(organization=self.org, event_type='x', entity_id=uuid.uuid4(), attempts=5)
        with mock.patch.dict(os.environ, {'METRICS_TOKEN': 'scrape-secret-7f3'}):
            r = self.client.get('/metrics', HTTP_AUTHORIZATION='Bearer scrape-secret-7f3')
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r['Content-Type'].startswith('text/plain; version=0.0.4'))
        body = r.content.decode()
        self.assertIn('studio_queue_pending{kind="outbox"} 1', body)
        self.assertIn('studio_failures_24h{kind="outbox"} 1', body)
        self.assertIn('studio_failures_24h{kind="intake"} 0', body)
        self.assertIn('studio_ready 1', body)
        self.assertEqual(body.count('# TYPE studio_queue_pending gauge'), 1)
        self.assertNotIn(self.org.name, body)


class BackupCompareTests(TestCase):
    def test_changed_tables_do_not_fail_but_differences_do(self):
        rows, ok = compare({'a': 1, 'b': 2}, {'a': 1, 'b': 3}, {'a': 1, 'b': 2})
        self.assertTrue(ok)
        self.assertEqual([r['state'] for r in rows], ['OK', 'CHANGED'])
        rows, ok = compare({'a': 1}, {'a': 1}, {'a': 0})
        self.assertFalse(ok)
        self.assertEqual(rows[0]['state'], 'MISMATCH')
        rows, ok = compare({'a': 1}, {'a': 1}, {})
        self.assertFalse(ok)


@skipUnless(connection.vendor == 'sqlite', 'SQLite backup API path')
class SqliteBackupRehearsalTests(TransactionTestCase):
    """The online backup must run outside a transaction, so this is a TransactionTestCase."""
    def setUp(self):
        from .models import Organization
        Organization.objects.create(name='backup-rehearsal-org')

    def test_rehearsal_copies_every_table_and_keeps_the_file_on_request(self):
        work = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, work, True)
        target = os.path.join(work, 'copy.sqlite3')
        out = io.StringIO()
        call_command('backup_rehearsal', '--json', '--output', target, stdout=out)
        report = json.loads(out.getvalue())
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['integrity'], 'ok')
        self.assertEqual(report['kept'], target)
        self.assertTrue(os.path.exists(target))
        tables = {r['table']: r for r in report['details']}
        self.assertEqual(tables['desk_organization']['restored'], 1)
        self.assertEqual(tables['desk_organization']['live'], 1)

    def test_mismatch_fails_the_command(self):
        from .management.commands import backup_rehearsal as cmd
        real = cmd.sqlite_counts
        calls = []

        def counts(conn):
            result = real(conn)
            calls.append(1)
            if len(calls) == 3:  # the restored copy
                result['desk_organization'] = 0
            return result
        with mock.patch.object(cmd, 'sqlite_counts', side_effect=counts):
            with self.assertRaises(CommandError):
                call_command('backup_rehearsal', stdout=io.StringIO())


class BackupTransactionGuardTests(TestCase):
    @skipUnless(connection.vendor == 'postgresql', 'PostgreSQL client version check')
    def test_refuses_client_tools_of_another_major_version(self):
        from .management.commands import backup_rehearsal as cmd
        with mock.patch.object(cmd, 'client_major', return_value=connection.pg_version // 10000 + 1), \
             mock.patch.object(connection, 'in_atomic_block', False), mock.patch.object(cmd.shutil, 'which', return_value='/x'):
            with self.assertRaisesMessage(CommandError, 'differs from the server'):
                call_command('backup_rehearsal', stdout=io.StringIO())

    def test_refuses_to_run_inside_a_transaction(self):
        with self.assertRaisesMessage(CommandError, 'outside a database transaction'):
            call_command('backup_rehearsal', stdout=io.StringIO())


@skipUnless(connection.vendor == 'postgresql' and shutil.which('pg_dump') and shutil.which('pg_restore'),
            'pg_dump/pg_restore rehearsal needs PostgreSQL and its client tools')
class PostgresBackupRehearsalTests(TransactionTestCase):
    def test_dump_restore_and_drop_scratch_database(self):
        from .models import Organization
        Organization.objects.create(name='backup-rehearsal-org')
        out = io.StringIO()
        call_command('backup_rehearsal', '--json', stdout=out)
        report = json.loads(out.getvalue())
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['kept'], '')
        tables = {r['table']: r for r in report['details']}
        self.assertEqual(tables['desk_organization']['restored'], 1)
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1 FROM pg_database WHERE datname=%s', [report['scratch_database']])
            self.assertIsNone(cursor.fetchone())

    def test_refuses_to_replace_an_existing_scratch_database(self):
        name = connection.settings_dict['NAME'] + '_keep_me'
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE "{name}"')
        try:
            with self.assertRaisesMessage(CommandError, 'already exists'):
                call_command('backup_rehearsal', '--restore-database', name, stdout=io.StringIO())
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1 FROM pg_database WHERE datname=%s', [name])
                self.assertIsNotNone(cursor.fetchone())
        finally:
            with connection.cursor() as cursor:
                cursor.execute(f'DROP DATABASE IF EXISTS "{name}"')

