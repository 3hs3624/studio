"""A delegate for one process, and the delegate who voted on a change for its approver (ADR-120)."""
import django.db.models.deletion
from django.db import migrations, models


CHANGED = {'Delegation', 'ChangeApproval'}


def guards(apps, editor, remove):
    """The organization guards of the changed tables and of the tables that name them: SQLite rebuilds the tables."""
    from importlib import import_module
    from types import SimpleNamespace
    gen = import_module('desk.migrations.0002_integrity_guards'); old = gen.APPEND_ONLY
    models_ = [m for m in apps.get_app_config('desk').get_models()
               if m.__name__ in CHANGED or any(f.is_relation and f.related_model and f.related_model.__name__ in CHANGED for f in m._meta.fields)]
    try:
        gen.APPEND_ONLY = set()
        gen.guards(SimpleNamespace(get_app_config=lambda name: SimpleNamespace(get_models=lambda: models_)), editor, remove)
    finally:
        gen.APPEND_ONLY = old


def drop(apps, editor): guards(apps, editor, True)
def restore(apps, editor): guards(apps, editor, False)


class Migration(migrations.Migration):
    upgrade_ack = 'expand: one database-defaulted column with a check on a small table and one nullable reference; RunPython reinstalls the organization guards'

    dependencies = [
        ('desk', '0105_record_files'),
    ]

    operations = [
        migrations.RunPython(drop, restore),
        migrations.AddField(model_name='delegation', name='process', field=models.CharField(blank=True, db_default='', default='', max_length=20)),
        migrations.AddConstraint(
            model_name='delegation',
            constraint=models.CheckConstraint(condition=models.Q(('process__in', ['', 'SERVICE_REQUEST', 'INCIDENT', 'PROBLEM', 'CHANGE', 'WORK_ORDER', 'RELEASE', 'KNOWLEDGE', 'SLM', 'PURCHASE', 'STD_EXCEPTION', 'WORKFLOW'])), name='delegation_process'),
        ),
        migrations.AddField(model_name='changeapproval', name='decided_by', field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name='+', to='desk.person')),
        migrations.RunPython(restore, drop),
    ]
