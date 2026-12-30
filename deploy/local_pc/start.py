"""Container entry point of the one-command PC installation (docker-compose.yml, ADR-066).

setup    (root) create the secret key and database passwords once in the private volume
web      migrate, create first accounts, load standard dashboards and sample data, then serve
health   container health check
accounts print the generated first-login accounts
"""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import urllib.request

PRIVATE = Path(os.environ.get('STUDIO_PRIVATE_DIR', '/run/studio'))
ACCOUNTS = PRIVATE / 'accounts.json'
APP_UID = 1000


def setup():
    os.chown(PRIVATE, APP_UID, APP_UID)
    PRIVATE.chmod(0o700)
    for name, owner in (('secret_key', APP_UID), ('db_password', APP_UID), ('db_owner_password', 0)):
        path = PRIVATE / name
        if path.exists():
            continue
        # Rename last, so an interrupted start never leaves an empty secret behind.
        partial = PRIVATE / (name + '.tmp')
        partial.write_text(secrets.token_urlsafe(48), encoding='ascii')
        partial.chmod(0o600)
        os.chown(partial, owner, owner)
        partial.rename(path)


def manage(*arguments, required=True):
    result = subprocess.run([sys.executable, 'manage.py', *arguments])
    if result.returncode and required:
        raise SystemExit(result.returncode)
    if result.returncode:
        print(arguments[0] + ' failed; the service starts without it.', file=sys.stderr)


def web():
    os.environ['SECRET_KEY'] = (PRIVATE / 'secret_key').read_text(encoding='ascii')
    os.environ['DB_PASSWORD'] = (PRIVATE / 'db_password').read_text(encoding='ascii')
    manage('migrate', '--noinput')
    manage('bootstrap_local_access', '--credential-file', str(ACCOUNTS))
    manage('setup_test_accounts', '--start', required=False)
    manage('install_standard_package', '--code', 'DASHBOARD_STD', '--actor', 'admin', '--if-present', '--upgrade-unchanged', required=False)
    if os.environ.get('STUDIO_SAMPLE_DATA', '1') == '1':
        manage('setup_sample_data', '--operator', 'manager', '--requester', 'employee', '--if-present', required=False)
    os.execv(sys.executable, [sys.executable, 'deploy/run_services.py'])


def health():
    with urllib.request.urlopen('http://127.0.0.1:8000/readyz', timeout=3) as response:  # nosec B310 - fixed loopback URL
        if response.status != 200:
            raise SystemExit(1)


def accounts():
    if not ACCOUNTS.is_file():
        raise SystemExit('Accounts are not created yet; wait until the web container is healthy.')
    for account in json.loads(ACCOUNTS.read_text(encoding='utf-8'))['accounts']:
        print(f"{account['username']:<15}{account['password']}")


if __name__ == '__main__':
    actions = {'setup': setup, 'web': web, 'health': health, 'accounts': accounts}
    if len(sys.argv) != 2 or sys.argv[1] not in actions:
        raise SystemExit('Use setup, web, health or accounts.')
    actions[sys.argv[1]]()
