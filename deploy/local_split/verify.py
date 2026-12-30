"""Verify local TLS, CSRF login, integrated pages, role gate and static assets."""
import http.cookiejar
import json
import os
from pathlib import Path
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parent


def verify():
    settings = dict(line.split('=', 1) for line in (ROOT / '.env.ap').read_text(encoding='utf-8').splitlines()
                    if '=' in line)
    host = settings['APP_HOST']
    base = f"https://{host}:{settings['HTTPS_PORT']}"
    internal = settings.get('TLS_ARGS', 'internal') == 'internal'
    company_ca = ROOT / 'tls/ca.crt'
    context = ssl.create_default_context()
    if internal or company_ca.exists():
        context = ssl.create_default_context(cafile=str(ROOT / 'local-root.crt' if internal else company_ca))
    # The server may not resolve its own public name; the certificate is still checked against that name.
    bind = settings.get('BIND_ADDRESS', '127.0.0.1')
    address = os.environ.get('VERIFY_ADDRESS') or ('127.0.0.1' if bind == '0.0.0.0' else bind)  # nosec B104
    resolve = socket.getaddrinfo
    socket.getaddrinfo = lambda name, *rest, **options: resolve(address if name == host else name, *rest, **options)
    accounts = json.loads((ROOT / 'access/accounts.json').read_text(encoding='utf-8'))['accounts']
    if len(accounts) != 5:
        raise RuntimeError('Expected five provisioned local accounts.')
    for account in accounts:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPSHandler(context=context),
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        login = base + '/login/'
        with opener.open(login, timeout=20) as response:
            page = response.read().decode()
        csrf = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
        data = urllib.parse.urlencode({
            'username': account['username'], 'password': account['password'],
            'csrfmiddlewaretoken': csrf}).encode()
        with opener.open(urllib.request.Request(
                login, data=data, headers={'Referer': login}), timeout=20) as response:
            if urllib.parse.urlsplit(response.url).path != '/':
                raise RuntimeError('Local authentication verification failed.')
            page = response.read().decode()
        permitted = account['username'] in ('admin', 'manager', 'temp-admin', 'temp-manager')  # the service manager opens the service settings (ADR-083)
        if ('class="mode-switch"' in page) != permitted:
            raise RuntimeError('Console button permission mismatch.')
        if permitted and not re.search(
                r'class="mode-switch"[^>]+target="_blank"[^>]+rel="noopener noreferrer"', page):
            raise RuntimeError('Console must open in a protected new tab.')
        try:
            with opener.open(base + '/console', timeout=20) as response:
                if not permitted or response.status != 200:
                    raise RuntimeError('Console authorization mismatch.')
        except urllib.error.HTTPError as error:
            if permitted or error.code != 403:
                raise RuntimeError('Console authorization mismatch.') from None
        for path in ('/systems/service', '/systems/asset', '/systems/resource',
                     '/api/v1/me', '/static/desk/carbon-ui.css'):
            with opener.open(base + path, timeout=20) as response:
                if response.status != 200:
                    raise RuntimeError('Local integrated page/API/static check failed.')
    print('Verified TLS certificate, CSRF login, three workspaces, API, static assets and console gate for five accounts.')


if __name__ == '__main__':
    verify()
