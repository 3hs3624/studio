"""The one way round the append-only triggers (ADR-078): the confirmed 파기 of a record.

The triggers of the tables in ERASED accept an UPDATE, and those in LOGS a DELETE, while the database sees that a
confirmed list of the same organization is being carried out. That row is written and taken back inside one transaction,
so nobody else ever sees it. A migration that reinstalls the guard of one of these tables has to call `open_for_erasing`
after it; `missing` names the triggers without the exception, and a test keeps that list empty.
"""
import re

ERASED = ['comment', 'recordcomment', 'statushistory', 'servicerequest', 'auditevent', 'changehistory', 'recommendationfeedback', 'documentversion', 'approvaldecision', 'processvote', 'processevent', 'timelinessevent']
LOGS = ['privacyaccessevent', 'downloadlog']
RECORD = "EXISTS (SELECT 1 FROM desk_destructionitem i WHERE i.organization_id=OLD.organization_id AND i.status='RUNNING')"
LOG = 'EXISTS (SELECT 1 FROM desk_destructionbatch b WHERE b.organization_id=OLD.organization_id AND b.logs_running)'
RULES = [(f'desk_{name}', 'UPDATE', RECORD) for name in ERASED] + [(f'desk_{name}', 'DELETE', LOG) for name in LOGS]


def _sqlite(cursor, table, event):
    cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name=%s", [f'{table}_immutable_{event.lower()}'])
    return cursor.fetchone()


def _postgres(cursor, table):
    cursor.execute("SELECT p.prosrc FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE p.proname=%s AND n.nspname=current_schema()", [f'{table}_immutable'])
    return cursor.fetchone()


def _line(event, rule): return f" IF TG_OP='{event}' AND {rule} THEN RETURN {'NEW' if event == 'UPDATE' else 'OLD'}; END IF;"


def missing(connection):
    out = []
    with connection.cursor() as cursor:
        for table, event, rule in RULES:
            found = _sqlite(cursor, table, event) if connection.vendor == 'sqlite' else _postgres(cursor, table)
            if not found or rule not in found[-1]: out.append(f'{table} {event}')
    return out


def _change(editor, edit_sqlite, edit_postgres):
    connection = editor.connection
    with connection.cursor() as cursor:
        for table, event, rule in RULES:
            if connection.vendor == 'sqlite':
                found = _sqlite(cursor, table, event)
                if not found: continue  # a table of a later migration; `missing` reports one that should be there
                name, before = found
                after = edit_sqlite(before, rule)
                if after != before:
                    cursor.execute(f'DROP TRIGGER {name}')
                    cursor.execute(after)
            else:
                found = _postgres(cursor, table)
                if not found: continue
                before = found[0]
                after = edit_postgres(before, _line(event, rule), rule)
                if after != before: cursor.execute(f'CREATE OR REPLACE FUNCTION {table}_immutable() RETURNS trigger LANGUAGE plpgsql AS $guard${after}$guard$')


def open_for_erasing(editor):
    def sqlite(text, rule):
        if rule in text: return text
        head, body = re.split(r'\bBEGIN\b', text, maxsplit=1)
        head, _, condition = head.partition(' WHEN ')
        return f"{head.rstrip()} WHEN {f'({condition.strip()}) AND ' if condition else ''}NOT {rule} BEGIN{body}"
    _change(editor, sqlite, lambda text, line, rule: text if rule in text else re.sub(r'\bBEGIN\b', lambda m: m.group(0) + line, text, count=1))


def close_for_erasing(editor):
    def sqlite(text, rule):
        text = text.replace(f' WHEN NOT {rule} BEGIN', ' BEGIN')
        return re.sub(r' WHEN \((.*)\) AND NOT ' + re.escape(rule) + ' BEGIN', lambda m: f' WHEN {m.group(1)} BEGIN', text, flags=re.S)
    _change(editor, sqlite, lambda text, line, rule: text.replace(line, ''))
