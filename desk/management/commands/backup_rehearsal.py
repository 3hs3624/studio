"""Backup and restore rehearsal (G3, ADR-035).

Takes a backup of the configured database, restores it into a scratch place, and
compares the row count of every table between the live database and the restore.
The result is a report an operator can keep as evidence that backups can be
restored, with backup size and the time each step took.

SQLite:      sqlite3 online backup API into a file, then integrity_check on the copy.
PostgreSQL:  pg_dump (custom format) and pg_restore --no-owner --no-acl into a scratch
             database on the same server (default ``<name>_restore_check``), which is
             created and dropped by the command. An existing database of that name is
             never dropped: the command stops and asks for another name or ``--existing``. On a managed service that forbids
             CREATE DATABASE, create an empty database first and pass ``--existing``.

A table whose live row count changed while the backup was running is reported as
CHANGED and does not fail the rehearsal; any other difference fails it (exit 1).
Passwords are passed to pg_dump/pg_restore through PGPASSWORD and never printed.
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DEFAULT_DB_ALIAS, connections


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def sqlite_counts(conn):
    names = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: conn.execute(f'SELECT COUNT(*) FROM {_quote(n)}').fetchone()[0] for n in names}  # nosec B608


def pg_counts(cursor):
    cursor.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    names = [r[0] for r in cursor.fetchall()]
    out = {}
    for n in names:
        cursor.execute(f'SELECT COUNT(*) FROM public.{_quote(n)}')  # nosec B608
        out[n] = cursor.fetchone()[0]
    return out


def client_tool(tool, major):
    """Path of a PostgreSQL client tool for one server version; the image carries more than one (ADR-086)."""
    path = f'/usr/lib/postgresql/{major}/bin/{tool}'
    return path if os.access(path, os.X_OK) else shutil.which(tool)


def client_major(tool):
    """Major version of a PostgreSQL client tool, from e.g. 'pg_dump (PostgreSQL) 16.4'."""
    out = subprocess.run([tool, '--version'], capture_output=True, text=True).stdout
    match = re.search(r'\)\s+(\d+)', out)
    return int(match.group(1)) if match else None


def compare(before, after, restored):
    """Return (rows, ok). A table counted differently before and after the backup is CHANGED, not a failure."""
    rows, ok = [], True
    for name in sorted(set(before) | set(restored)):
        b, a, r = before.get(name), after.get(name), restored.get(name)
        if b is not None and b != a:
            state = 'CHANGED'
        elif b == r:
            state = 'OK'
        else:
            state, ok = 'MISMATCH', False
        rows.append({'table': name, 'live': a if a is not None else b, 'restored': r, 'state': state})
    return rows, ok


class Command(BaseCommand):
    help = 'Back up the database, restore it into a scratch copy and compare table row counts.'

    def add_arguments(self, parser):
        parser.add_argument('--output', help='Keep the backup file at this path (default: a temporary file that is removed).')
        parser.add_argument('--restore-database', help='PostgreSQL scratch database name (default: <name>_restore_check).')
        parser.add_argument('--existing', action='store_true', help='PostgreSQL: restore into an existing empty database; do not create or drop it.')
        parser.add_argument('--keep', action='store_true', help='Keep the scratch restore (SQLite copy or PostgreSQL database) for inspection.')
        parser.add_argument('--json', action='store_true', help='Print the report as JSON.')

    def handle(self, *args, **o):
        conn = connections[DEFAULT_DB_ALIAS]
        vendor = conn.vendor
        if conn.in_atomic_block:
            # SQLite's backup would wait forever on our own write lock; pg_dump would miss uncommitted rows.
            raise CommandError('Run the backup rehearsal outside a database transaction.')
        work = tempfile.mkdtemp(prefix='studio-backup-')
        try:
            if vendor == 'sqlite':
                report = self.sqlite(conn, work, o)
            elif vendor == 'postgresql':
                report = self.postgresql(conn, work, o)
            else:
                raise CommandError(f'Unsupported database vendor: {vendor}')
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if o['json']:
            self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            self.stdout.write(f"backup rehearsal ({report['vendor']}): {'PASS' if report['ok'] else 'FAIL'}")
            self.stdout.write(f"  tables {report['tables']}, rows {report['rows']}, backup {report['backup_bytes']} bytes")
            self.stdout.write(f"  backup {report['backup_seconds']}s, restore {report['restore_seconds']}s, total {report['total_seconds']}s")
            for row in report['details']:
                if row['state'] != 'OK':
                    self.stdout.write(f"  {row['state']:8} {row['table']}: live {row['live']}, restored {row['restored']}")
            if report.get('kept'):
                self.stdout.write(f"  kept: {report['kept']}")
        if not report['ok']:
            raise CommandError('Backup rehearsal failed: restored data differs from the live database.')

    def _report(self, vendor, rows, ok, size, started, backed, restored, extra=None):
        report = {'vendor': vendor, 'ok': ok, 'tables': len(rows), 'rows': sum(r['restored'] or 0 for r in rows),
                  'backup_bytes': size, 'backup_seconds': round(backed - started, 2), 'restore_seconds': round(restored - backed, 2),
                  'total_seconds': round(time.monotonic() - started, 2),
                  'changed': [r['table'] for r in rows if r['state'] == 'CHANGED'], 'details': rows}
        report.update(extra or {})
        return report

    def sqlite(self, conn, work, o):
        conn.ensure_connection()
        source = conn.connection
        started = time.monotonic()
        before = sqlite_counts(source)
        target = o['output'] or os.path.join(work, 'backup.sqlite3')
        dest = sqlite3.connect(target)
        try:
            source.backup(dest)
        finally:
            dest.close()
        after = sqlite_counts(source)
        backed = time.monotonic()
        # The "restore" of a SQLite backup is opening the copy; prove it is intact and readable.
        copy = sqlite3.connect(f'file:{target}?mode=ro', uri=True)
        try:
            integrity = copy.execute('PRAGMA integrity_check').fetchone()[0]
            restored_counts = sqlite_counts(copy)
        finally:
            copy.close()
        restored = time.monotonic()
        rows, ok = compare(before, after, restored_counts)
        ok = ok and integrity == 'ok'
        kept = target if (o['output'] or o['keep']) else ''
        if o['keep'] and not o['output']:
            kept = os.path.join(tempfile.gettempdir(), f'studio-restore-check-{int(time.time())}.sqlite3')
            shutil.copyfile(target, kept)
        return self._report('sqlite', rows, ok, os.path.getsize(target), started, backed, restored,
                            {'integrity': integrity, 'kept': kept})

    def postgresql(self, conn, work, o):
        conn.ensure_connection()
        server_major = conn.pg_version // 10000
        tools = {}
        for tool in ('pg_dump', 'pg_restore'):
            tools[tool] = client_tool(tool, server_major)
            if not tools[tool]:
                raise CommandError(f'{tool} not found; install the PostgreSQL {server_major} client tools (the Docker image includes them).')
            major = client_major(tools[tool])
            if major != server_major:
                # A newer pg_dump writes settings an older server rejects on restore (e.g. 17's transaction_timeout on 16).
                raise CommandError(f'{tool} major version {major} differs from the server ({server_major}); '
                                   f'use the PostgreSQL {server_major} client tools (the Docker image includes them).')
        cfg = conn.settings_dict
        name = cfg['NAME']
        scratch = o['restore_database'] or f'{name}_restore_check'
        if scratch == name:
            raise CommandError('The scratch database must differ from the live database.')
        env = dict(os.environ, PGPASSWORD=cfg.get('PASSWORD') or '')
        sslmode = (cfg.get('OPTIONS') or {}).get('sslmode')
        if sslmode:
            env['PGSSLMODE'] = sslmode
        common = ['--host', cfg.get('HOST') or 'localhost', '--port', str(cfg.get('PORT') or 5432), '--username', cfg['USER']]
        started = time.monotonic()
        with conn.cursor() as cursor:
            before = pg_counts(cursor)
        target = o['output'] or os.path.join(work, 'backup.dump')
        self._run([tools['pg_dump'], *common, '--format=custom', '--no-owner', '--no-acl', '--file', target, name], env)
        with conn.cursor() as cursor:
            after = pg_counts(cursor)
        backed = time.monotonic()
        import psycopg
        params = dict(host=cfg.get('HOST') or 'localhost', port=cfg.get('PORT') or 5432, user=cfg['USER'],
                      password=cfg.get('PASSWORD') or '', **(cfg.get('OPTIONS') or {}))
        created = False
        try:
            if not o['existing']:
                # Never drop a database this run did not create: an existing name may be unrelated or kept evidence.
                with psycopg.connect(dbname=name, autocommit=True, **params) as admin:
                    if admin.execute('SELECT 1 FROM pg_database WHERE datname=%s', [scratch]).fetchone():
                        raise CommandError(f'Database {scratch} already exists. Drop it yourself, choose another --restore-database, '
                                           'or pass --existing to restore into it.')
                    admin.execute(f'CREATE DATABASE {_quote(scratch)}')
                created = True
            restore = [tools['pg_restore'], *common, '--no-owner', '--no-acl', '--exit-on-error', '--dbname', scratch]
            if o['existing']:
                restore[1:1] = ['--clean', '--if-exists']
            self._run(restore + [target], env)
            with psycopg.connect(dbname=scratch, **params) as check:
                with check.cursor() as cursor:
                    restored_counts = pg_counts(cursor)
            restored = time.monotonic()
        finally:
            if created and not o['keep']:
                with psycopg.connect(dbname=name, autocommit=True, **params) as admin:
                    admin.execute(f'DROP DATABASE IF EXISTS {_quote(scratch)}')
        rows, ok = compare(before, after, restored_counts)
        kept = scratch if (o['keep'] or o['existing']) else ''
        return self._report('postgresql', rows, ok, os.path.getsize(target), started, backed, restored,
                            {'scratch_database': scratch, 'kept': kept, 'backup_file': o['output'] or ''})

    def _run(self, command, env):
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        if result.returncode != 0:
            message = (result.stderr or result.stdout).strip().splitlines()[-1:] or ['']
            raise CommandError(f'{command[0]} failed (exit {result.returncode}): {message[0]}')
