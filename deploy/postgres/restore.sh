#!/bin/bash
# Runs once, when the database container creates a new data directory: loads the dump made by upgrade.sh (ADR-086).
(
    set -euo pipefail
    dump=/upgrade/studio.dump
    [ -e "$dump" ] || exit 0
    if pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --single-transaction --exit-on-error "$dump" \
        && psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -AtX -v ON_ERROR_STOP=1 -f /studio/row-counts.sql | diff /upgrade/row-counts - \
        && psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -qX -c 'ANALYZE'; then
        mv "$dump" "/upgrade/restored-$(date -u +%Y%m%dT%H%M%SZ).dump"
        echo "Upgrade finished: $(wc -l </upgrade/row-counts) tables loaded with equal row counts."
    else
        echo 'Upgrade failed; the new data directory is cleared and the old data is unchanged.' >&2
        pg_ctl -D "$PGDATA" -s -m immediate -w stop || true
        find "$PGDATA" -mindepth 1 -delete
        exit 1
    fi
)
