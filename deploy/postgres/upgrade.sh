#!/bin/bash
# Move the database of an installation made with PostgreSQL 16 to the current major version (ADR-086).
#   check  runs before the database starts; stops the start when older data has not been moved yet
#   dump   runs on the old version; writes a verified dump that restore.sh loads into the new, empty database
# Mounts: /previous = volume of the old version, /var/lib/postgresql = volume of the new version, /upgrade = dump.
# The old volume is never deleted.
set -euo pipefail
DUMP=/upgrade/studio.dump

check() {
    if [ "$PG_MAJOR" -lt 18 ]; then
        echo 'POSTGRES_VERSION must be 18 or later: older images keep their data outside the mounted volume.'
        exit 1
    fi
    if [ -s "$PGDATA/PG_VERSION" ]; then
        if [ -e "$DUMP" ]; then
            # The dump is renamed only after a verified restore, so this database was interrupted while loading.
            kept="$(dirname "$PGDATA")/interrupted-$(date -u +%Y%m%dT%H%M%SZ)"
            mv "$PGDATA" "$kept"
            echo "The last restore was interrupted. Its files are kept in $kept; loading the dump again."
        fi
        return
    fi
    [ -e "$DUMP" ] && return
    old=''
    [ -s /previous/PG_VERSION ] && old="$(cat /previous/PG_VERSION)"
    for file in /var/lib/postgresql/*/docker/PG_VERSION; do
        [ -s "$file" ] && old="$(cat "$file")"
    done
    if [ -n "$old" ]; then
        echo "Data of PostgreSQL $old found, but this configuration runs PostgreSQL $PG_MAJOR. Nothing was changed."
        echo 'Run the upgrade first: docs/postgresql-upgrade.md'
        [ "$old" -lt 18 ] || echo "Or keep using this data with POSTGRES_VERSION=$old."
        exit 1
    fi
}

dump() {
    if [ ! -s /previous/PG_VERSION ]; then
        echo 'No PostgreSQL 16 data found; no upgrade is needed.'
        return
    fi
    if [ -n "$(ls /var/lib/postgresql/*/docker/PG_VERSION 2>/dev/null)" ] || [ -e "$DUMP" ]; then
        echo 'The new version already has a database or a waiting dump; the old data was not read again.'
        echo 'If that database is empty, see "다시 옮기기" in docs/postgresql-upgrade.md.'
        return
    fi
    if [ "$(cat /previous/PG_VERSION)" != "$PG_MAJOR" ]; then
        echo "Expected PostgreSQL $PG_MAJOR data, found $(cat /previous/PG_VERSION)."
        exit 1
    fi
    # Two servers on one data directory destroy it, and a server in another container can't be detected otherwise.
    if [ -e /previous/postmaster.pid ] && [ "${UPGRADE_IGNORE_LOCK:-0}" != 1 ]; then
        echo 'The old database is running or was not stopped cleanly. Stop the installation first (docker compose down).'
        echo 'If docker ps shows no database container any more, repeat with -e UPGRADE_IGNORE_LOCK=1.'
        exit 1
    fi
    rm -f /previous/postmaster.pid
    chown postgres:postgres /upgrade
    as() { gosu postgres "$@"; }
    as pg_ctl -D /previous -s -w -t 300 -o "-c listen_addresses='' -k /tmp" -l /tmp/old-server.log start
    trap 'gosu postgres pg_ctl -D /previous -s -m fast -w stop' EXIT
    as pg_dump -h /tmp -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f "$DUMP.part"
    as psql -h /tmp -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtX -v ON_ERROR_STOP=1 -f /studio/row-counts.sql -o /upgrade/row-counts
    as pg_restore --list "$DUMP.part" >/dev/null
    as mv "$DUMP.part" "$DUMP"
    echo "Dumped $(wc -l </upgrade/row-counts) tables. Start the installation again to load them into the new version."
}

"$1"
