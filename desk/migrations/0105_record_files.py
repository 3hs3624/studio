"""Files added on records (ADR-115): the folder of the product and two more kinds of records."""
from django.db import migrations, models


CHANGED = {'DocumentFolder', 'DocumentLink'}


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
    upgrade_ack = 'expand: one database-defaulted column, one partial unique index on a small table and a wider check; RunPython reinstalls the organization guards'

    dependencies = [
        ('desk', '0104_record_comments'),
    ]

    operations = [
        migrations.RunPython(drop, restore),
        migrations.RemoveConstraint(model_name='documentlink', name='document_link_kind'),
        migrations.AddField(model_name='documentfolder', name='system', field=models.BooleanField(db_default=False, default=False)),
        migrations.AddConstraint(
            model_name='documentfolder',
            constraint=models.UniqueConstraint(condition=models.Q(('system', True)), fields=('organization',), name='document_folder_system'),
        ),
        migrations.AddConstraint(
            model_name='documentlink',
            constraint=models.CheckConstraint(condition=models.Q(('kind__in', ['INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'CI', 'RELEASE', 'SLA_EVALUATION', 'WORK_ORDER', 'KNOWLEDGE'])), name='document_link_kind'),
        ),
        migrations.RunPython(restore, drop),
    ]
