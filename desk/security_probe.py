"""Dynamic security probe against a running server (L3, ADR-049).

A small, dependency-free DAST pass that a release can run against staging, and that the test suite runs
against a live test server. It signs in like a browser (desk.loadtest.Client), crawls the pages a privileged
account can reach, and then checks from the outside:

- HEADERS     security headers and cookie flags on the login page and the home page;
- ANONYMOUS   every crawled page refuses a visitor without a session (login page, 401/403/404);
- ROLE        pages under the staff prefixes refuse the low-privilege account;
- TENANT      a user of another organization cannot open crawled pages that carry a record id;
- CSRF        a state-changing API call with a session but without the CSRF token is refused;
- XSS         a script tag sent in query parameters never comes back unescaped;
- REDIRECT    the login page does not forward to another site (`next=`);
- DISCLOSURE  error pages do not show debug output or tracebacks.

It only sends GET requests while crawling and never follows links that sign out. Findings are returned as
dicts; `markdown()` writes the report and the management command `security_probe` fails on any finding.
"""
import json
import re
import uuid
from urllib.parse import urlencode, urlsplit

from .loadtest import Client

HREF = re.compile(r'href="(/[^"#]*)"')
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
SKIP = ('/static/', '/logout', '/login', '/sso/', '/media/')
SKIP_SUFFIX = ('.xlsx', '.csv', '.pdf', '.zip', '/download', '/raw')
STAFF_PREFIXES = ('/console/', '/work/', '/metadata/')
XSS_PAYLOAD = '<script>studio_probe_7f3</script>'
DEBUG_MARKERS = ('Traceback (most recent call last)', 'Exception Value:', "You're seeing this error because you have",
                 'DEBUG = True', 'django.core.handlers')
ACCOUNTS = ('privileged', 'low', 'foreign')


class ProbeClient(Client):
    def raw(self, method, path, body=None, headers=None):
        """One request without following redirects: (status, headers dict lower-cased, set-cookie list, body text)."""
        headers = dict(headers or {})
        if self.cookies: headers['Cookie'] = '; '.join(f'{k}={v}' for k, v in self.cookies.items())
        if self.forwarded_https: headers['X-Forwarded-Proto'] = 'https'
        connection = self._connection()
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
        except OSError:
            self.local = None
            connection = self._connection()
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
        data = response.read().decode('utf-8', 'replace')
        cookies = [v for k, v in response.getheaders() if k.lower() == 'set-cookie']
        return response.status, {k.lower(): v for k, v in response.getheaders()}, cookies, data


def _is_login_page(status, headers, body):
    if status in (301, 302, 303, 307, 308):
        return '/login' in headers.get('location', '')
    return status in (401, 403, 404, 405) or 'name="password"' in body


def crawl(client, limit=120, start='/'):
    """Breadth-first GET crawl of same-site links; returns [(path, status, body)]."""
    seen, queue, pages = set(), [start], []
    while queue and len(pages) < limit:
        path = queue.pop(0)
        if path in seen: continue
        seen.add(path)
        status, headers, _, body = client.raw('GET', path)
        pages.append((path, status, body))
        if status != 200 or 'text/html' not in headers.get('content-type', ''): continue
        for link in HREF.findall(body):
            link = link.replace('&amp;', '&')
            if link.startswith('//') or any(link.startswith(s) for s in SKIP) or link.split('?')[0].endswith(SKIP_SUFFIX): continue
            if link not in seen: queue.append(link)
    return pages


def _finding(check, path, detail):
    return {'check': check, 'path': path, 'detail': detail}


def check_headers(client, https):
    out = []
    for path in ('/login/', '/'):
        status, headers, cookies, _ = client.raw('GET', path)
        if status != 200: continue
        expected = {'x-content-type-options': 'nosniff', 'referrer-policy': None, 'content-security-policy': None}
        for name, value in expected.items():
            if name not in headers or (value and headers[name].lower() != value):
                out.append(_finding('HEADERS', path, f'{name} missing or wrong'))
        frame = headers.get('x-frame-options', '').upper() in ('DENY', 'SAMEORIGIN') or 'frame-ancestors' in headers.get('content-security-policy', '')
        if not frame: out.append(_finding('HEADERS', path, 'no clickjacking protection (X-Frame-Options or frame-ancestors)'))
        if https and 'strict-transport-security' not in headers:
            out.append(_finding('HEADERS', path, 'Strict-Transport-Security missing on HTTPS'))
        for cookie in cookies:
            name = cookie.split('=', 1)[0].strip()
            flags = cookie.lower()
            if name == 'sessionid' and 'httponly' not in flags: out.append(_finding('HEADERS', path, 'session cookie without HttpOnly'))
            if https and name in ('sessionid', 'csrftoken') and 'secure' not in flags: out.append(_finding('HEADERS', path, f'{name} cookie without Secure'))
            if name in ('sessionid', 'csrftoken') and 'samesite' not in flags: out.append(_finding('HEADERS', path, f'{name} cookie without SameSite'))
    return out


def check_anonymous(anon, pages):
    out = []
    for path, status, _ in pages:
        if status != 200 or path == '/': continue
        s, h, _, body = anon.raw('GET', path)
        if not _is_login_page(s, h, body):
            out.append(_finding('ANONYMOUS', path, f'answered {s} without a session'))
    s, h, _, body = anon.raw('GET', '/')
    if not _is_login_page(s, h, body): out.append(_finding('ANONYMOUS', '/', f'answered {s} without a session'))
    return out


def check_role(low, pages, prefixes=STAFF_PREFIXES):
    out = []
    for path, status, _ in pages:
        if status != 200 or not path.startswith(prefixes): continue
        s, h, _, body = low.raw('GET', path)
        if s == 200 and 'name="password"' not in body:
            out.append(_finding('ROLE', path, 'staff page opened by the low-privilege account'))
    return out


def check_tenant(foreign, pages):
    out = []
    for path, status, _ in pages:
        ids = UUID.findall(path)
        if status != 200 or not ids: continue
        s, h, _, body = foreign.raw('GET', path, headers={'Accept': 'text/html,application/json'})
        if s == 200 and any(i in body for i in ids):
            out.append(_finding('TENANT', path, 'record of another organization returned'))
    return out


def check_csrf(client, path='/api/v1/incidents'):
    headers = {'Accept': 'application/json', 'Content-Type': 'application/json', 'Idempotency-Key': uuid.uuid4().hex}
    s, _, _, body = client.raw('POST', path, json.dumps({'title': 'csrf probe', 'description': 'x'}), headers)
    return [] if s == 403 else [_finding('CSRF', path, f'POST without CSRF token answered {s}')]


def check_xss(client, pages, limit=40):
    out, tried = [], 0
    for path, status, _ in pages:
        if status != 200 or tried >= limit: continue
        tried += 1
        base = path.split('?')[0]
        query = urlencode({'q': XSS_PAYLOAD, 'search': XSS_PAYLOAD, 'status': XSS_PAYLOAD})
        s, h, _, body = client.raw('GET', f'{base}?{query}')
        if XSS_PAYLOAD in body:
            out.append(_finding('XSS', base, 'query parameter reflected without escaping'))
    return out


def check_redirect(client):
    out = []
    for target in ('https://evil.example/', '//evil.example/', '/\\evil.example/'):
        s, h, _, _ = client.raw('GET', '/login/?' + urlencode({'next': target}))
        location = h.get('location', '')
        host = urlsplit(location.replace('\\', '/')).netloc
        if s in (301, 302, 303, 307, 308) and host and host != client.host:
            out.append(_finding('REDIRECT', '/login/', f'forwards to {location}'))
    return out


def check_disclosure(client):
    out = []
    for path in (f'/probe-missing-{uuid.uuid4().hex[:8]}/', '/work/incidents/not-a-uuid', '/api/v1/incidents/not-a-uuid'):
        s, h, _, body = client.raw('GET', path, headers={'Accept': 'text/html,application/json'})
        if any(m in body for m in DEBUG_MARKERS):
            out.append(_finding('DISCLOSURE', path, f'debug output in a {s} response'))
    return out


def run(base_url, accounts, forwarded_https=False, limit=120):
    """accounts: {'privileged': (user, pw), 'low': (user, pw), 'foreign': (user, pw)}."""
    https = forwarded_https or base_url.startswith('https://')
    clients = {}
    for key in ACCOUNTS:
        c = ProbeClient(base_url, forwarded_https=forwarded_https)
        c.login(*accounts[key])
        clients[key] = c
    anon = ProbeClient(base_url, forwarded_https=forwarded_https)
    pages = crawl(clients['privileged'], limit=limit)
    low_pages = crawl(clients['low'], limit=max(20, limit // 3))
    findings = []
    findings += check_headers(anon, https)
    findings += check_headers(clients['privileged'], https)
    findings += check_anonymous(anon, pages + low_pages)
    findings += check_role(clients['low'], pages)
    findings += check_tenant(clients['foreign'], pages + low_pages)
    findings += check_csrf(clients['low'])
    findings += check_xss(clients['privileged'], pages)
    findings += check_redirect(clients['low'])
    findings += check_disclosure(clients['low'])
    unique, seen = [], set()
    for f in findings:
        key = (f['check'], f['path'], f['detail'])
        if key not in seen: seen.add(key); unique.append(f)
    return {'pages': len(pages), 'low_pages': len(low_pages), 'findings': unique,
            'statuses': sorted({s for _, s, _ in pages})}


def markdown(result, title='보안 동적 점검 결과'):
    lines = [f'# {title}', '', f'- 크롤링: 관리 계정 {result["pages"]}쪽, 일반 계정 {result["low_pages"]}쪽',
             f'- 점검 항목: 보안 헤더·쿠키, 비로그인 접근, 역할 우회, 조직 경계, CSRF, 반사형 XSS, 외부 리다이렉트, 오류 정보 노출',
             f'- 발견 {len(result["findings"])}건', '']
    if result['findings']:
        lines += ['| 점검 | 경로 | 내용 |', '|---|---|---|']
        lines += [f'| {f["check"]} | `{f["path"]}` | {f["detail"]} |' for f in result['findings']]
        lines += ['', '판정: 실패']
    else:
        lines += ['판정: 통과']
    return '\n'.join(lines) + '\n'
