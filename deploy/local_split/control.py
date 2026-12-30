"""Operate isolated local AP/DB Compose projects without touching hosted services."""
import argparse
import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import ssl
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
ENVIRONMENTS = ('development', 'staging', 'production')
# Names an administrator may add to .env.ap; ap.compose.yaml hands them to the application.
OPTIONAL_SETTINGS = {'STUDIO_ENVIRONMENT', 'AUTH_MODE', 'SSO_BREAK_GLASS_USERS', 'EMAIL_HOST', 'EMAIL_PORT',
                     'EMAIL_HOST_USER', 'EMAIL_HOST_PASSWORD', 'EMAIL_USE_TLS', 'EMAIL_USE_SSL',
                     'DEFAULT_FROM_EMAIL', 'METRICS_TOKEN', 'STUDIO_PLATFORM_OPERATORS'}
LOOPBACK = ('localhost', '127.0.0.1')
HOSTNAME = re.compile(r'(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*')
# Windows opens descriptors in text mode, which would change line ends and damage backups.
NEW_FILE = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, 'O_BINARY', 0)


def private_file(path, content):
    if isinstance(content, dict):
        content = ''.join(f'{key}={value}\n' for key, value in content.items()).encode()
    with os.fdopen(os.open(path, NEW_FILE, 0o600), 'wb') as stream:
        stream.write(content)


def read_values(which):
    path = ROOT / ('.env.' + which)
    if not path.is_file():
        raise SystemExit('Run configure first; existing volumes require their original configuration.')
    return dict(line.split('=', 1) for line in path.read_text(encoding='utf-8').splitlines()
                if line and not line.startswith('#') and '=' in line)


def installed():
    """Parts on this machine: both, or one of them on a two-server installation."""
    return [which for which in ('db', 'ap') if (ROOT / ('.env.' + which)).is_file()]


def access_settings(args):
    """Address, ports and certificate of the HTTPS entry; validated before anything is written."""
    host = args.hostname
    if not HOSTNAME.fullmatch(host):
        raise SystemExit('Use a host name or IPv4 address without a scheme, port or path.')
    local = host in LOOPBACK
    http_port = args.http_port or (18080 if local else 80)
    https_port = args.https_port or (18443 if local else 443)
    lowest = 1024 if local else 1
    if http_port == https_port or not all(lowest <= port <= 65535 for port in (http_port, https_port)):
        raise SystemExit(f'Choose different ports in {lowest}..65535.')
    bind = args.bind or ('127.0.0.1' if local else '0.0.0.0')  # nosec B104 - other PCs must reach the proxy
    try:
        ipaddress.IPv4Address(bind)
    except ValueError:
        raise SystemExit('--bind must be an IPv4 address of this server.') from None
    if local and not bind.startswith('127.'):
        raise SystemExit('Set --hostname to the name or address other PCs use.')
    if bool(args.tls_cert) != bool(args.tls_key) or (args.tls_ca and not args.tls_cert):
        raise SystemExit('Give --tls-cert and --tls-key together; --tls-ca only with them.')
    files = {}
    if args.tls_cert:
        try:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(args.tls_cert, args.tls_key, password=lambda: '')
            files = {'server.crt': Path(args.tls_cert).read_bytes(), 'server.key': Path(args.tls_key).read_bytes()}
            if args.tls_ca:
                ssl.create_default_context(cafile=args.tls_ca)
                files['ca.crt'] = Path(args.tls_ca).read_bytes()
        except (OSError, ssl.SSLError, ValueError):
            raise SystemExit('The certificate and key are missing, encrypted or do not belong together.') from None
    origin = f'https://{host}' + ('' if https_port == 443 else f':{https_port}')
    values = {'APP_HOST': host, 'BIND_ADDRESS': bind, 'HTTP_PORT': http_port, 'HTTPS_PORT': https_port,
              'PUBLIC_ORIGIN': origin, 'TLS_ARGS': '/tls/server.crt /tls/server.key' if files else 'internal',
              # A renewed certificate changes this value, so ap-up recreates the proxy and it reads the new file.
              'TLS_VERSION': hashlib.sha256(files.get('server.crt', b'')).hexdigest()[:16]}
    return values, files


def write_certificate(files):
    folder = ROOT / 'tls'
    folder.mkdir(mode=0o700, exist_ok=True)
    for name in ('server.crt', 'server.key', 'ca.crt'):
        path = folder / name
        if files and path.exists():
            path.unlink()
        if name in files:
            private_file(path, files[name])


def prepare(args):
    """Checks shared by the three configure commands; stops before an existing installation is touched."""
    if installed():
        raise SystemExit('Existing configuration retained; refusing to overwrite credentials. '
                         'To change the address or certificate use the access command.')
    if not re.fullmatch(r'[a-z][a-z0-9-]{0,24}', args.name):
        raise SystemExit('Use a short lowercase stack name.')


def database_values(name):
    return {'STACK_NAME': name, 'DB_PASSWORD': secrets.token_urlsafe(32),
            'MIGRATION_PASSWORD': secrets.token_urlsafe(32), 'DB_OWNER_PASSWORD': secrets.token_urlsafe(40)}


def application_values(args, address):
    ca = Path(args.build_ca).expanduser().resolve() if args.build_ca else ROOT / 'build-ca.pem'
    if not ca.is_file() or '\n' in str(ca) or '\r' in str(ca):
        raise SystemExit('Build CA file is missing or has an invalid path.')
    uid = getattr(os, 'getuid', lambda: 1000)() or 1000
    gid = getattr(os, 'getgid', lambda: 1000)() or 1000
    access = ROOT / 'access'
    access.mkdir(mode=0o700, exist_ok=True)
    access.chmod(0o700)
    if hasattr(os, 'getuid') and os.getuid() == 0:
        os.chown(access, uid, gid)
    (ROOT / 'Caddyfile').chmod(0o644)  # no secrets; read by a non-root container
    return {'STACK_NAME': args.name, 'SECRET_KEY': secrets.token_urlsafe(64), **address,
            'STUDIO_ENVIRONMENT': args.environment,
            'APP_UID': uid, 'APP_GID': gid, 'APP_IMAGE': args.name + '-app:dev', 'BUILD_CA_FILE': ca.as_posix()}


def configure(args):
    prepare(args)
    address, certificate = access_settings(args)
    database = database_values(args.name)
    application = {**application_values(args, address),
                   'DB_PASSWORD': database['DB_PASSWORD'], 'MIGRATION_PASSWORD': database['MIGRATION_PASSWORD']}
    write_certificate(certificate)
    (ROOT / 'init-db.sql').chmod(0o644)
    private_file(ROOT / '.env.db', database)
    try:
        private_file(ROOT / '.env.ap', application)
    except BaseException:
        (ROOT / '.env.db').unlink()
        raise
    print('Local AP/DB configuration created. Secret files use mode 0600.')
    print(f"URL: {address['PUBLIC_ORIGIN']}/login/")


def configure_db(args):
    """DB server of a two-server installation."""
    prepare(args)
    if not HOSTNAME.fullmatch(args.db_host) or args.db_host in LOOPBACK:
        raise SystemExit('--db-host is the name or IPv4 address of this server as the AP server reaches it.')
    try:
        allowed = [str(ipaddress.IPv4Network(value)) for value in args.ap_address]
    except ValueError:
        raise SystemExit('--ap-address must be an IPv4 address or network, for example 10.0.0.11.') from None
    try:
        bind = str(ipaddress.IPv4Address(args.bind or args.db_host))
    except ValueError:
        raise SystemExit('Give the IPv4 address of this server with --bind.') from None
    if not 1 <= args.db_port <= 65535:
        raise SystemExit('Choose a port in 1..65535.')
    (ROOT / 'init-db.sql').chmod(0o644)
    private_file(ROOT / '.env.db', {
        **database_values(args.name), 'DB_SERVER': args.db_host, 'DB_BIND': bind,
        'DB_PORT': args.db_port, 'AP_ADDRESSES': ','.join(allowed)})
    print('DB server configuration created. Run db-up, then connection to write the file for the AP server.')


def configure_ap(args):
    """AP server of a two-server installation; takes the file written by connection on the DB server."""
    try:
        connection = json.loads(Path(args.connection).read_text(encoding='utf-8'))
        host, port, authority = connection['host'], int(connection['port']), connection['ca']
        passwords = {key: connection[key] for key in ('DB_PASSWORD', 'MIGRATION_PASSWORD')}
        valid = HOSTNAME.fullmatch(host) and all(re.fullmatch(r'[\w-]{20,}', value) for value in passwords.values())
        ssl.create_default_context(cadata=authority)
        args.name = args.name or connection['name']
    except (OSError, KeyError, TypeError, ValueError):  # ssl.SSLError is an OSError
        valid = False
    if not valid:
        raise SystemExit('--connection must be the unchanged db-connection.json of the DB server.')
    prepare(args)
    address, certificate = access_settings(args)
    values = {**application_values(args, address), **passwords, 'DB_HOST': host, 'DB_PORT': port,
              'DB_SSLMODE': 'verify-full', 'DB_SSLROOTCERT': '/run/db-ca.pem',
              'DB_CA_FILE': (ROOT / 'db-ca.pem').as_posix(), 'BACKEND_EXTERNAL': 'false'}
    write_certificate(certificate)
    (ROOT / 'db-ca.pem').write_bytes(authority.encode())
    (ROOT / 'db-ca.pem').chmod(0o644)
    private_file(ROOT / '.env.ap', values)
    print('AP server configuration created. Run ap-up next. Delete db-connection.json on both servers after that.')
    print(f"URL: {address['PUBLIC_ORIGIN']}/login/")


def change_access(args):
    """Change the address, ports or certificate of an existing installation; passwords and data stay."""
    values = read_values('ap')
    address, certificate = access_settings(args)
    write_certificate(certificate)
    partial = ROOT / '.env.ap.new'
    partial.unlink(missing_ok=True)
    private_file(partial, {**values, **address})
    partial.replace(ROOT / '.env.ap')
    print(f"Saved. Run ap-up to apply it. URL: {address['PUBLIC_ORIGIN']}/login/")


def compose(which, *arguments):
    files = ['-f', str(ROOT / (which + '.compose.yaml'))]
    if which == 'db' and 'DB_SERVER' in read_values('db'):
        files += ['-f', str(ROOT / 'db.remote.yaml')]
    return ['docker', 'compose', '--env-file', str(ROOT / ('.env.' + which)), *files, *arguments]


def docker_env():
    # Compose normally gives the caller environment precedence over --env-file.
    # Prevent unrelated host/provider variables from overriding this local stack.
    blocked = {'DB_HOST', 'DB_PORT', 'DB_SSLMODE', 'DB_SSLROOTCERT', 'DB_CA_FILE', 'BACKEND_EXTERNAL'} | OPTIONAL_SETTINGS
    for which in installed():
        blocked |= set(read_values(which))
    return {key: value for key, value in os.environ.items() if key not in blocked}


def run(command, **kwargs):
    return subprocess.run(command, cwd=ROOT, env=docker_env(), check=True, **kwargs)


def start_db(timeout=180):
    run(compose('db', 'up', '-d', '--wait', '--wait-timeout', str(timeout)))


def write_connection():
    """File that connects the AP server: address, application passwords and the CA; never the owner password."""
    values = read_values('db')
    if 'DB_SERVER' not in values:
        raise SystemExit('Only for a DB server set up with configure-db.')
    authority = run(compose('db', 'exec', '-T', 'database', 'cat', '/tls/ca.crt'), stdout=subprocess.PIPE).stdout.decode()
    target = ROOT / 'db-connection.json'
    target.unlink(missing_ok=True)
    private_file(target, json.dumps({
        'name': values['STACK_NAME'], 'host': values['DB_SERVER'], 'port': values['DB_PORT'], 'ca': authority,
        'DB_PASSWORD': values['DB_PASSWORD'], 'MIGRATION_PASSWORD': values['MIGRATION_PASSWORD']}, indent=1).encode())
    print('Written: db-connection.json. It holds passwords: copy it to the AP server over a protected channel, then delete it.')


def start_ap(build=True):
    if build:
        # Build once: initialize and web share one image.
        run(compose('ap', 'build', 'web'))
    else:
        image = read_values('ap')['APP_IMAGE']
        if subprocess.run(['docker', 'image', 'inspect', image], stdout=subprocess.DEVNULL,  # nosec B603 B607
                          stderr=subprocess.DEVNULL).returncode:
            raise SystemExit(f'Image {image} is not on this server. Load it with docker load, or run ap-up without --no-build.')
    # the first start creates every table before the web server opens; a slow machine needs more than three minutes
    run(compose('ap', 'up', '-d', '--no-build', '--wait', '--wait-timeout', '600'))


def export_certificate():
    settings = read_values('ap')
    url = settings.get('PUBLIC_ORIGIN') or f"https://{settings['APP_HOST']}:{settings['HTTPS_PORT']}"
    print('URL: ' + url + '/login/')
    if settings.get('TLS_ARGS', 'internal') != 'internal':
        return
    source = '/data/caddy/pki/authorities/local/root.crt'
    # On the first start the proxy is running a moment before it has created its CA.
    run(compose('ap', 'exec', '-T', 'proxy', 'sh', '-c',
                f'for i in $(seq 30); do [ -s {source} ] && exit 0; sleep 1; done; exit 1'))
    run(compose('ap', 'cp', 'proxy:' + source, str(ROOT / 'local-root.crt')))
    print('CA exported: local-root.crt. Register it as a trusted root on every PC that opens this address.')


def verify():
    run([sys.executable, str(ROOT / 'verify.py')])
    with (ROOT / 'probe.py').open('rb') as source:
        run(compose('ap', 'exec', '-T', 'web', 'python', '-'), stdin=source)


def prepare_test_accounts():
    run(compose('ap', 'exec', '-T', 'web', 'python', 'manage.py', 'setup_test_accounts'))


def register_sample_data():
    run(compose('ap', 'exec', '-T', 'web', 'python', 'manage.py', 'setup_process_records'))


def backup():
    folder = ROOT / 'backups'
    folder.mkdir(mode=0o700, exist_ok=True)
    filename = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ.dump')
    target = folder / filename
    descriptor = os.open(target, NEW_FILE, 0o600)
    try:
        with os.fdopen(descriptor, 'wb') as output:
            run(compose('db', 'exec', '-T', 'database', 'pg_dump',
                        '-U', 'itsm_owner', '-d', 'itsm_local', '-Fc'), stdout=output)
        with target.open('rb') as source:
            run(compose('db', 'exec', '-T', 'database', 'pg_restore', '--list'),
                stdin=source, stdout=subprocess.DEVNULL)
    except BaseException:
        target.unlink(missing_ok=True)
        raise
    print('Database backup saved: ' + str(target))


def psql(database, *statements):
    commands = [part for statement in statements for part in ('-c', statement)]
    return run(compose('db', 'exec', '-T', 'database', 'psql', '-U', 'itsm_owner', '-d', database,
                       '-AtqX', '-v', 'ON_ERROR_STOP=1', *commands), stdout=subprocess.PIPE).stdout.decode().strip()


def restore(args):
    """Load a backup next to the current database, then swap the names; the replaced database is kept."""
    source = Path(args.file)
    if not source.is_file():
        raise SystemExit('Backup file not found.')
    if 'ap' in installed():
        run(compose('ap', 'stop', 'web', 'worker'))
    clients = psql('postgres', "SELECT count(*) FROM pg_stat_activity WHERE datname='itsm_local' AND usename<>'itsm_owner'")
    if clients != '0':
        raise SystemExit('The application is still connected. Run stop on the AP server first. Nothing was changed.')
    kept = 'itsm_local_before_' + datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%d%H%M%S')
    psql('postgres', 'DROP DATABASE IF EXISTS itsm_local_restore', 'CREATE DATABASE itsm_local_restore',
         'REVOKE ALL ON DATABASE itsm_local_restore FROM PUBLIC',
         'GRANT CONNECT ON DATABASE itsm_local_restore TO itsm_migrator, itsm_runtime')
    with source.open('rb') as stream:
        run(compose('db', 'exec', '-T', 'database', 'pg_restore', '-U', 'itsm_owner', '-d', 'itsm_local_restore',
                    '--single-transaction', '--exit-on-error'), stdin=stream)
    psql('postgres', f'BEGIN; ALTER DATABASE itsm_local RENAME TO {kept}; '
                     'ALTER DATABASE itsm_local_restore RENAME TO itsm_local; COMMIT')
    print(f'Restored {source.name}. The replaced database is kept as {kept}.')
    if 'ap' in installed():
        start_ap(build=False)
    else:
        print('Run ap-up on the AP server now.')


def upgrade():
    """Move PostgreSQL 16 data to the current version; the old volume is kept."""
    if 'ap' in installed():
        run(compose('ap', 'down'))
    run(compose('db', 'down'))
    run(compose('db', 'run', '--rm', 'upgrade'))
    start_db(900)
    if 'ap' in installed():
        start_ap()
        export_certificate()
    print('Upgrade finished. The old data volume is retained.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    conf = commands.add_parser('configure', help='new installation, AP and DB on this machine')
    conf_db = commands.add_parser('configure-db', help='new installation, this machine is the DB server')
    conf_ap = commands.add_parser('configure-ap', help='new installation, this machine is the AP server')
    access = commands.add_parser('access', help='change the address, ports or certificate')
    conf.add_argument('--name', default='itsm-local')
    conf_db.add_argument('--name', default='itsm-local')
    conf_ap.add_argument('--name')
    conf_ap.add_argument('--connection', required=True, help='db-connection.json from the DB server')
    conf_db.add_argument('--db-host', required=True, help='name or IPv4 address the AP server uses to reach this server')
    conf_db.add_argument('--ap-address', required=True, action='append', help='IPv4 address of the AP server; repeat for more')
    conf_db.add_argument('--db-port', type=int, default=5432)
    conf_db.add_argument('--bind', help='IPv4 address of this server to listen on; default: --db-host')
    for sub in (conf, conf_ap):
        sub.add_argument('--build-ca')
        sub.add_argument('--environment', choices=ENVIRONMENTS, default='development', help='offered first when the environment is chosen at the first login')
    for sub in (conf, conf_ap, access):
        sub.add_argument('--hostname', default='localhost', help='name or IPv4 address users type in the browser')
        sub.add_argument('--bind', help='address of this server to listen on; default: all for a server name, 127.0.0.1 for localhost')
        sub.add_argument('--http-port', type=int)
        sub.add_argument('--https-port', type=int)
        sub.add_argument('--tls-cert', help='company certificate with its chain (PEM); default: own CA')
        sub.add_argument('--tls-key', help='private key of --tls-cert (PEM, not encrypted)')
        sub.add_argument('--tls-ca', help='company root certificate (PEM), used by verify only')
    for action in ('up', 'ap-up'):
        commands.add_parser(action).add_argument(
            '--no-build', action='store_true', help='use the application image already on this server (no internet)')
    for action in ('db-up', 'status', 'stop', 'restart',
                   'certificate', 'check-config', 'verify', 'backup', 'upgrade', 'connection'):
        commands.add_parser(action)
    commands.add_parser('test-accounts', help='accounts, roles and groups of the integration test (development and staging)')
    commands.add_parser('sample-data', help='base data and at least ten records of every process; keeps what exists (development and staging)')
    commands.add_parser('restore', help='replace the database with a backup').add_argument('file')
    args = parser.parse_args()
    before = {'configure': configure, 'configure-db': configure_db, 'configure-ap': configure_ap, 'access': change_access}
    if args.action in before:
        before[args.action](args)
        return
    parts = installed()
    needed = {'db-up': 'db', 'connection': 'db', 'backup': 'db', 'restore': 'db', 'upgrade': 'db',
              'ap-up': 'ap', 'test-accounts': 'ap', 'sample-data': 'ap', 'certificate': 'ap', 'verify': 'ap'}.get(args.action)
    if not parts:
        raise SystemExit('Run configure first; existing volumes require their original configuration.')
    if needed and needed not in parts:
        raise SystemExit(f'Run {args.action} on the {needed.upper()} server; this machine has the other part.')
    if args.action == 'check-config':
        for which in parts:
            run(compose(which, 'config', '--quiet'))
    elif args.action in ('up', 'db-up', 'ap-up'):
        if 'db' in parts and args.action != 'ap-up':
            start_db()
        if 'ap' in parts and args.action != 'db-up':
            start_ap(build=not args.no_build)
            export_certificate()
    elif args.action == 'status':
        for which in parts:
            run(compose(which, 'ps'))
    elif args.action == 'stop':
        for which in reversed(parts):
            run(compose(which, 'down'))
        print('Containers stopped; named volumes and local secret files retained.')
    elif args.action == 'restart':
        if 'db' in parts:
            run(compose('db', 'restart', 'database'))
            start_db()
        if 'ap' in parts:
            run(compose('ap', 'restart', 'web', 'proxy'))
            start_ap(build=False)
            export_certificate()
    elif args.action == 'restore':
        restore(args)
    else:
        {'certificate': export_certificate, 'verify': verify, 'backup': backup, 'upgrade': upgrade, 'test-accounts': prepare_test_accounts,
         'sample-data': register_sample_data,
         'connection': write_connection}[args.action]()


if __name__ == '__main__':
    try:
        main()
    except subprocess.CalledProcessError:
        raise SystemExit('Local Docker command failed; inspect the named service logs. Secrets were not printed.')
