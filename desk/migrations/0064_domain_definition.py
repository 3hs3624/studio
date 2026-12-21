# Engine R4 (ADR-059): definition of operator NUMERIC/TABLE domains.

from django.db import migrations, models


NEW = {'MetaDomain', 'MetaDomainValue', 'MetaAttribute'}


def _guards(apps, editor, remove):
    """SQLite rebuilds desk_metadomain for AddField. Its organization guards are dropped with it, and the guards of
    tables that reference it (MetaDomainValue, MetaAttribute) make the rebuild fail, so they are removed before and
    reinstalled after the column change (0002 pattern). On PostgreSQL this re-creates the same guards."""
    from importlib import import_module
    from types import SimpleNamespace
    gen = import_module('desk.migrations.0002_integrity_guards'); old = gen.APPEND_ONLY
    models_ = [m for m in apps.get_app_config('desk').get_models() if m.__name__ in NEW]
    try:
        gen.APPEND_ONLY = set()
        gen.guards(SimpleNamespace(get_app_config=lambda name: SimpleNamespace(get_models=lambda: models_)), editor, remove)
    finally:
        gen.APPEND_ONLY = old


def install(apps, editor): _guards(apps, editor, False)
def remove(apps, editor): _guards(apps, editor, True)


class Migration(migrations.Migration):
    upgrade_ack = 'expand: nullable JSON column read only by new code; RunPython reinstalls organization guards'

    dependencies = [
        ("desk", "0063_status_detail"),
    ]

    operations = [
        migrations.RunPython(remove, install),
        migrations.AddField(
            model_name="metadomain",
            name="definition",
            field=models.JSONField(blank=True, default=dict, null=True),
        ),
        migrations.RunPython(install, remove),
    ]
