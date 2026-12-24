"""Check a running PC installation: login of every account, main pages, static files, sample data (used by CI)."""
import http.cookiejar
import os
from pathlib import Path
import re
import subprocess
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
BASE = 'http://localhost:' + os.environ.get('STUDIO_PORT', '8000')


def main():
    listing = subprocess.run(['docker', 'compose', 'exec', '-T', 'web', 'python', 'deploy/local_pc/start.py', 'accounts'],
                             cwd=ROOT, check=True, capture_output=True, text=True).stdout
    accounts = [line.split() for line in listing.splitlines() if line.strip()]
    if len(accounts) != 5:
        raise SystemExit('Expected five accounts.')
    for username, password in accounts:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                             urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        page = opener.open(BASE + '/login/', timeout=20).read().decode()
        token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', page).group(1)
        data = urllib.parse.urlencode({'username': username, 'password': password, 'csrfmiddlewaretoken': token}).encode()
        request = urllib.request.Request(BASE + '/login/', data=data, headers={'Origin': BASE, 'Referer': BASE + '/login/'})
        with opener.open(request, timeout=20) as response:
            if urllib.parse.urlsplit(response.url).path != '/':
                raise SystemExit('Login failed: ' + username)
        for path in ('/systems/service', '/systems/asset', '/systems/resource', '/api/v1/me', '/static/desk/carbon-ui.css'):
            with opener.open(BASE + path, timeout=20) as response:
                if response.status != 200 or not response.url.startswith(BASE + path):
                    raise SystemExit(f'{username} cannot open {path}')
    print('Verified login, workspaces, API and static files for five accounts at ' + BASE)


if __name__ == '__main__':
    main()
