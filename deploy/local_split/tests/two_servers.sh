#!/bin/bash
# Installs the AP and the DB server on two separate Docker hosts (Docker-in-Docker) and checks the connection between them.
# Needs Linux, Docker with privileged containers and Python 3.10+. Used by CI; everything it creates is disposable.
#   two_servers.sh start | check | stop
set -euo pipefail
SOURCE="$(cd "$(dirname "$0")/../../.." && pwd)"
WORK="${WORK:-/srv/studio-two-servers}"   # not under /tmp: the Docker-in-Docker image mounts its own /tmp
AP=10.77.0.11 DB=10.77.0.12 OTHER=10.77.0.50
PG=postgres:19-bookworm

ap() { (cd "$WORK/ap" && DOCKER_HOST="tcp://$AP:2375" python3 deploy/local_split/control.py "$@"); }
db() { (cd "$WORK/db" && DOCKER_HOST="tcp://$DB:2375" python3 deploy/local_split/control.py "$@"); }

server() {
    mkdir -p "$WORK/$1"
    (cd "$SOURCE" && git ls-files -co --exclude-standard -z | tar cf - --null -T -) | tar xf - -C "$WORK/$1"
    docker run -d --privileged --name "studio-$1" --network studio-two --ip "$2" -e DOCKER_TLS_CERTDIR= ${DIND_OPTIONS:-} \
        -v "$WORK/$1:$WORK/$1" docker:29-dind --host tcp://0.0.0.0:2375 --tls=false >/dev/null
    for _ in $(seq 60); do docker -H "tcp://$2:2375" info >/dev/null 2>&1 && return; sleep 1; done
    echo "Docker host $1 did not start"; exit 1
}

# query <address of the client> <libpq settings>: prints the user and "t" for an encrypted connection
query() {
    docker run --rm --network studio-two --ip "$1" -v "$WORK:/work:ro" -e PGPASSWORD="$PASSWORD" "$PG" \
        psql -AtX "dbname=itsm_local user=itsm_runtime connect_timeout=5 $2" \
        -c 'SELECT current_user, ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()' 2>&1
}

expect() {  # expect <text> <description> <command...>
    local wanted="$1" what="$2" output; shift 2
    output="$("$@")" || true
    grep -q -- "$wanted" <<<"$output" || { echo "FAILED: $what"; echo "$output"; exit 1; }
    echo "ok: $what"
}

start() {
    docker network create studio-two --subnet 10.77.0.0/24 >/dev/null
    server db "$DB"
    server ap "$AP"
    db configure-db --name two --db-host "$DB" --ap-address "$AP"
    db db-up
    db connection
    cp "$WORK/db/deploy/local_split/db-connection.json" "$WORK/ap/"
    ap configure-ap --connection "$WORK/ap/db-connection.json" --hostname "$AP" ${AP_OPTIONS:-}
    ap check-config
    ap ap-up
}

check() {
    export VERIFY_ADDRESS="$AP"
    PASSWORD="$(sed -n 's/^DB_PASSWORD=//p' "$WORK/db/deploy/local_split/.env.db")"
    local ca='sslrootcert=/work/ap/deploy/local_split/db-ca.pem'
    ap verify
    expect '^True verify-full$' 'the application talks to the DB server over verified TLS' docker -H "tcp://$AP:2375" exec two-ap-web-1 \
        python manage.py shell -v 0 -c "from django.db import connection as c; q = c.cursor(); q.execute('SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()'); print(q.fetchone()[0], c.settings_dict['OPTIONS']['sslmode'])"
    # The AP address is in use by the AP host, so the allowed client runs inside it.
    docker pull -q "$PG"
    docker -H "tcp://$AP:2375" pull -q "$PG"
    inside() { docker -H "tcp://$AP:2375" run --rm -e PGPASSWORD="$PASSWORD" "$PG" psql -AtX "host=$DB dbname=itsm_local user=$1 connect_timeout=5 $2" -c 'SELECT 1' 2>&1; }
    expect '^1$' 'the AP server may connect with TLS' inside itsm_runtime sslmode=require
    expect 'no pg_hba.conf entry.*no encryption' 'the AP server is refused without TLS' inside itsm_runtime sslmode=disable
    expect 'no pg_hba.conf entry' 'the owner account is refused over the network' inside itsm_owner sslmode=require
    expect 'no pg_hba.conf entry' 'another computer is refused with the right password' query "$OTHER" "host=$DB sslmode=require"
    expect 'certificate' 'a server with another name is not trusted' query "$OTHER" "host=wrong.example hostaddr=$DB sslmode=verify-full $ca"

    db backup
    local file; file="$(ls -t "$WORK"/db/deploy/local_split/backups/*.dump | head -1)"
    local sql=(docker -H "tcp://$DB:2375" exec two-db-database-1 psql -U itsm_owner -d itsm_local -AtqXc)
    "${sql[@]}" "CREATE TABLE after_backup (id integer)"
    if db restore "$file"; then echo 'FAILED: restore ran while the application was connected'; exit 1; fi
    ap stop
    db restore "$file"
    expect '^0$' 'restore brings back the backup' "${sql[@]}" "SELECT count(*) FROM pg_tables WHERE tablename = 'after_backup'"
    ap ap-up
    ap verify
    db restart
    ap restart
    ap verify
    echo 'Two-server installation verified.'
}

stop() {
    docker rm -fv studio-ap studio-db 2>/dev/null || true
    docker network rm studio-two 2>/dev/null || true
}

"$1"
