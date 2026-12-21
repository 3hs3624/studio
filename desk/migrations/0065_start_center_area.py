# Dashboards as start centers D1 (ADR-060): area and header actions of a start center.

from django.db import migrations, models


NEW = {'StartCenter'}


def _guards(apps, editor, remove):
    """SQLite rebuilds desk_startcenter for AddField and drops its organization guards with it, so they are removed
    before and reinstalled after the column change (0002 pattern). On PostgreSQL this re-creates the same guards."""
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
    upgrade_ack = 'expand: nullable columns read only by new code (old code ignores area until rollout ends); guards reinstalled'

    dependencies = [
        ("desk", "0064_domain_definition"),
    ]

    operations = [
        migrations.RunPython(remove, install),
        migrations.AddField(
            model_name="startcenter",
            name="area",
            field=models.CharField(blank=True, max_length=10, null=True),
        ),
        migrations.AddField(
            model_name="startcenter",
            name="actions",
            field=models.JSONField(blank=True, default=list, null=True),
        ),
        migrations.RunPython(install, remove),
    ]
