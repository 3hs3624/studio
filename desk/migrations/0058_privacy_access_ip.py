from django.db import migrations, models


def _guards(apps, editor, remove=False):
    """Re-install the organization and append-only guards of PrivacyAccessEvent (0014 pattern).

    SQLite may rebuild a table when a column is added, which drops its triggers; installing again is idempotent.
    """
    from importlib import import_module
    from types import SimpleNamespace
    gen = import_module('desk.migrations.0002_integrity_guards'); old = gen.APPEND_ONLY
    models_ = [apps.get_model('desk', 'PrivacyAccessEvent')]
    try:
        gen.APPEND_ONLY = {'PrivacyAccessEvent'}
        gen.guards(SimpleNamespace(get_app_config=lambda name: SimpleNamespace(get_models=lambda: models_)), editor, remove)
    finally:
        gen.APPEND_ONLY = old


def install(apps, editor): _guards(apps, editor)


class Migration(migrations.Migration):
    # Expand step: a nullable column; old code keeps inserting rows without it (ADR-048, ADR-049).
    upgrade_ack = 'expand: nullable column; RunPython only re-installs the existing guards of the same table'

    dependencies = [
        ("desk", "0057_ticket_type_recent_index"),
    ]

    operations = [
        # Reverse order runs bottom-up: this re-installs the guards after RemoveField when migrating back.
        migrations.RunPython(migrations.RunPython.noop, install),
        migrations.AddField(
            model_name="privacyaccessevent",
            name="client_ip",
            field=models.GenericIPAddressField(blank=True, null=True),
        ),
        migrations.RunPython(install, migrations.RunPython.noop),
    ]
