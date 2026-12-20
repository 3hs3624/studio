"""Rolling-upgrade migration check (ADR-048)."""
from io import StringIO

from django.contrib.postgres.operations import AddIndexConcurrently
from django.core.management import CommandError, call_command
from django.db import migrations, models
from django.db.migrations.loader import MigrationLoader
from django.test import SimpleTestCase

from desk import migration_safety as ms


def _noop(apps, schema_editor):
    pass


class ClassifyTests(SimpleTestCase):
    databases = {'default'}

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        loader = MigrationLoader(None, ignore_no_migrations=True)
        cls.state = loader.project_state()

    def levels(self, op, new_models=()):
        return [level for level, _ in ms.classify(op, self.state.clone(), new_models=new_models)]

    def test_expand_operations_are_safe(self):
        self.assertEqual(self.levels(migrations.AddField('ticket', 'x_note', models.TextField(null=True))), [])
        self.assertEqual(self.levels(migrations.AddField('ticket', 'x_flag', models.BooleanField(db_default=False))), [])
        self.assertEqual(self.levels(migrations.CreateModel('Brand', [('id', models.BigAutoField(primary_key=True))])), [])
        self.assertEqual(self.levels(AddIndexConcurrently('ticket', models.Index(fields=['title'], name='t_title_c'))), [])
        self.assertEqual(self.levels(migrations.RemoveIndex('ticket', 'ticket_org_type_recent')), [])

    def test_contract_operations_break_old_code(self):
        self.assertEqual(self.levels(migrations.RemoveField('ticket', 'title')), [ms.BREAKING])
        self.assertEqual(self.levels(migrations.RenameField('ticket', 'title', 'subject')), [ms.BREAKING])
        self.assertEqual(self.levels(migrations.DeleteModel('ticket')), [ms.BREAKING])
        # NOT NULL without a database default: old inserts leave it out and fail.
        self.assertEqual(self.levels(migrations.AddField('ticket', 'x_code', models.CharField(max_length=5, default='A'))),
                         [ms.BREAKING])

    def test_alter_field_judged_by_database_shape(self):
        same = migrations.AlterField('ticket', 'title', models.CharField(max_length=200, help_text='제목'))
        self.assertEqual(self.levels(same), [])
        relaxed = migrations.AlterField('ticket', 'title', models.CharField(max_length=200, null=True))
        self.assertEqual(self.levels(relaxed), [])
        narrowed = migrations.AlterField('ticket', 'title', models.CharField(max_length=100))
        self.assertEqual(self.levels(narrowed), [ms.BREAKING])

    def test_locking_and_custom_code(self):
        index = migrations.AddIndex('ticket', models.Index(fields=['title'], name='t_title'))
        self.assertEqual(self.levels(index), [ms.LOCKING])
        self.assertEqual(self.levels(index, new_models={'ticket'}), [])
        self.assertEqual(self.levels(migrations.RunPython(_noop)), [ms.UNKNOWN])
        self.assertEqual(self.levels(migrations.RunPython(_noop), new_models={'ticket'}), [ms.UNKNOWN])


class CheckTests(SimpleTestCase):
    databases = {'default'}

    def test_repository_passes_from_baseline(self):
        self.assertEqual([f for f in ms.check() if not f.ack], [])
        out = StringIO()
        call_command('check_migration_safety', stdout=out)
        self.assertIn('미확인 0건', out.getvalue())

    def test_older_migrations_show_what_the_check_catches(self):
        findings = ms.check(baseline=42)
        hit = [f for f in findings if f.migration == '0043_intake_adapter' and f.level == ms.BREAKING]
        self.assertEqual(len(hit), 1)
        with self.assertRaises(CommandError):
            call_command('check_migration_safety', '--baseline', '42', stdout=StringIO())

    def test_ack_is_reported_but_not_failing(self):
        loader = MigrationLoader(None, ignore_no_migrations=True)
        loader.disk_migrations[('desk', '0057_ticket_type_recent_index')].upgrade_ack = 'window: index built during maintenance'
        findings = [f for f in ms.check(baseline=56, loader=loader)]
        self.assertTrue(findings)
        self.assertTrue(all(f.ack for f in findings))
        self.assertTrue(findings[0].line().startswith('ACK LOCKING'))
        loader.disk_migrations[('desk', '0057_ticket_type_recent_index')].upgrade_ack = 'short'
        self.assertFalse(ms.check(baseline=56, loader=loader)[0].ack)
