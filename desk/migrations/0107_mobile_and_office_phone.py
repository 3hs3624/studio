"""휴대전화 and 사무실 전화 (ADR-122): the column `phone` stays and holds the mobile number; landline numbers move to the new column."""
import re

from django.db import migrations, models


def guards(apps, editor, remove):
    """The organization guards of the changed table: SQLite rebuilds it."""
    from importlib import import_module
    from types import SimpleNamespace
    gen = import_module('desk.migrations.0002_integrity_guards'); old = gen.APPEND_ONLY
    models_ = [apps.get_model('desk', 'UserProfile')]
    try:
        gen.APPEND_ONLY = set()
        gen.guards(SimpleNamespace(get_app_config=lambda name: SimpleNamespace(get_models=lambda: models_)), editor, remove)
    finally:
        gen.APPEND_ONLY = old


def drop(apps, editor): guards(apps, editor, True)
def restore(apps, editor): guards(apps, editor, False)


def is_office(raw):
    """phone_numbers.is_office as it was when this migration was written."""
    raw = re.sub(r'\s*[(,]?\s*(?:내선|ext\.?|#|~)\s*(\d{1,6})\s*\)?\s*$', '', raw or '', flags=re.I)
    digits = re.sub(r'\D', '', raw)
    if digits.startswith('0082'): digits = digits[2:]
    if digits.startswith('82') and 10 <= len(digits) <= 12: digits = '0' + digits[2:]
    return bool(digits) and (len(digits) < 9 or (digits.startswith('0') and digits[1:2] not in ('0', '1')))


def split(apps, editor):
    Profile = apps.get_model('desk', 'UserProfile'); rows = Profile.objects.using(editor.connection.alias)
    for pk, phone in list(rows.exclude(mobile_phone='').values_list('pk', 'mobile_phone')):
        if is_office(phone): rows.filter(pk=pk).update(office_phone=phone, mobile_phone='')


def join(apps, editor):
    Profile = apps.get_model('desk', 'UserProfile'); rows = Profile.objects.using(editor.connection.alias)
    rows.filter(mobile_phone='').exclude(office_phone='').update(mobile_phone=models.F('office_phone'))


class Migration(migrations.Migration):
    upgrade_ack = ('expand: one database-defaulted column. The rename is in the models only, the column keeps its name `phone`, so the '
                   'previous release goes on reading and writing it. RunPython reinstalls the organization guards and moves landline numbers')

    dependencies = [
        ('desk', '0106_delegation_process'),
    ]

    operations = [
        migrations.RunPython(drop, restore),
        migrations.AlterField(model_name='userprofile', name='phone', field=models.CharField(blank=True, db_column='phone', max_length=40)),
        migrations.RenameField(model_name='userprofile', old_name='phone', new_name='mobile_phone'),
        migrations.AddField(model_name='userprofile', name='office_phone', field=models.CharField(blank=True, db_default='', default='', max_length=40)),
        migrations.RunPython(restore, drop),
        migrations.RunPython(split, join),
    ]
