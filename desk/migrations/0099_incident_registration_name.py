"""The shortcut "장애 접수하기" of an installed standard home opens the registration screen: it is named 장애 등록하기.
Only the shipped wording is replaced; a label an operator wrote stays."""
from django.db import migrations

OLD, NEW, PATH = '장애 접수하기', '장애 등록하기', '/portal/incidents/new'


def rename(old, new):
    def run(apps, schema_editor):
        for center in apps.get_model('desk', 'StartCenter').objects.all():
            changed = False
            for portlet in center.portlets or []:
                for link in portlet.get('links') or []:
                    if link.get('path') == PATH and link.get('label') == old: link['label'], changed = new, True
            if changed: center.save(update_fields=['portlets'])
    return run


class Migration(migrations.Migration):
    dependencies = [('desk', '0098_app_layout')]
    upgrade_ack = 'data only: the label of one shortcut inside a JSON column; old and new code read the same shape'
    operations = [migrations.RunPython(rename(OLD, NEW), rename(NEW, OLD))]
