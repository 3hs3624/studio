"""The history of the environment (ADR-102, C-49) can only grow: the database refuses to change or delete a row."""
from django.db import migrations

TABLE = 'desk_environmentchoice'
NAME = f'{TABLE}_immutable'


def guard(apps, editor):
    if editor.connection.vendor == 'sqlite':
        for event in ('UPDATE', 'DELETE'):
            editor.execute(f"CREATE TRIGGER {NAME}_{event.lower()} BEFORE {event} ON {TABLE} BEGIN SELECT RAISE(ABORT, 'append only'); END")
        return
    editor.execute(f"CREATE OR REPLACE FUNCTION {NAME}() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'append only' USING ERRCODE='23514'; END; $$")
    editor.execute(f'CREATE TRIGGER {NAME} BEFORE UPDATE OR DELETE ON {TABLE} FOR EACH ROW EXECUTE FUNCTION {NAME}()')


def lift(apps, editor):
    if editor.connection.vendor == 'sqlite':
        for event in ('update', 'delete'): editor.execute(f'DROP TRIGGER IF EXISTS {NAME}_{event}')
        return
    editor.execute(f'DROP TRIGGER IF EXISTS {NAME} ON {TABLE}')
    editor.execute(f'DROP FUNCTION IF EXISTS {NAME}()')


class Migration(migrations.Migration):
    upgrade_ack = 'expand: one trigger on a table with a few rows; the application only adds rows to it'
    dependencies = [('desk', '0101_environment_choice')]
    operations = [migrations.RunPython(guard, lift)]
