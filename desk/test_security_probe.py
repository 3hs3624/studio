"""Dynamic security probe (L3, ADR-049): each check catches what it should, and the product passes end to end."""
import json
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import connection
from django.test import LiveServerTestCase, SimpleTestCase, override_settings

from desk import security_probe as sp

GOOD_HEADERS = {'x-content-type-options': 'nosniff', 'referrer-policy': 'same-origin',
                'content-security-policy': "default-src 'self'; frame-ancestors 'none'", 'content-type': 'text/html'}
LOGIN = (302, {'location': '/login/?next=/x'}, [], '')


class Stub:
    """A fake client: path -> (status, headers, cookies, body); unknown paths answer the login redirect."""
    host = 'probe.test'

    def __init__(self, answers=None, default=LOGIN):
        self.answers, self.default, self.calls = answers or {}, default, []

    def raw(self, method, path, body=None, headers=None):
        self.calls.append((method, path))
        for key, answer in self.answers.items():
            if path == key or (key.endswith('*') and path.startswith(key[:-1])):
                return answer
        return self.default


class CheckTests(SimpleTestCase):
    def test_headers_and_cookie_flags(self):
        good = Stub({'/login/': (200, GOOD_HEADERS, ['csrftoken=a; SameSite=Lax; Secure'], ''), '/': LOGIN})
        self.assertEqual(sp.check_headers(good, https=True), [{'check': 'HEADERS', 'path': '/login/', 'detail': 'Strict-Transport-Security missing on HTTPS'}])
        bad = Stub({'/login/': (200, {'content-type': 'text/html'}, ['sessionid=s; Path=/'], ''), '/': LOGIN})
        details = {f['detail'] for f in sp.check_headers(bad, https=False)}
        self.assertTrue({'x-content-type-options missing or wrong', 'session cookie without HttpOnly',
                         'no clickjacking protection (X-Frame-Options or frame-ancestors)', 'sessionid cookie without SameSite'} <= details, details)

    def test_anonymous_role_and_tenant(self):
        pages = [('/work/incidents', 200, ''), ('/work/incidents/0b9c1f8e-1111-4c2d-9e3f-0123456789ab', 200, '')]
        self.assertEqual(sp.check_anonymous(Stub(), pages), [])
        leaky = Stub({'/work/*': (200, {}, [], '<h1>목록</h1>')})
        self.assertEqual({f['path'] for f in sp.check_anonymous(leaky, pages)}, {p for p, _, _ in pages})
        self.assertEqual(len(sp.check_role(leaky, pages)), 2)
        self.assertEqual(sp.check_role(Stub(default=(403, {}, [], '')), pages), [])
        echo = Stub({'/work/incidents/0b9c*': (200, {}, [], 'id 0b9c1f8e-1111-4c2d-9e3f-0123456789ab')})
        self.assertEqual([f['check'] for f in sp.check_tenant(echo, pages)], ['TENANT'])
        self.assertEqual(sp.check_tenant(Stub(default=(404, {}, [], '')), pages), [])

    def test_csrf_xss_redirect_disclosure(self):
        self.assertEqual(sp.check_csrf(Stub(default=(403, {}, [], ''))), [])
        self.assertEqual(sp.check_csrf(Stub(default=(201, {}, [], '{}')))[0]['check'], 'CSRF')
        pages = [('/search', 200, '')]
        self.assertEqual(sp.check_xss(Stub(default=(200, {}, [], '&lt;script&gt;')), pages), [])
        self.assertEqual(sp.check_xss(Stub(default=(200, {}, [], 'hi ' + sp.XSS_PAYLOAD)), pages)[0]['check'], 'XSS')
        self.assertEqual(sp.check_redirect(Stub(default=(302, {'location': '/'}, [], ''))), [])
        self.assertEqual(sp.check_redirect(Stub(default=(302, {'location': 'https://evil.example/'}, [], '')))[0]['check'], 'REDIRECT')
        self.assertEqual(sp.check_disclosure(Stub(default=(404, {}, [], 'Not found'))), [])
        self.assertEqual(sp.check_disclosure(Stub(default=(500, {}, [], 'Traceback (most recent call last)')))[0]['check'], 'DISCLOSURE')

    def test_crawl_follows_same_site_links_only(self):
        site = Stub({
            '/': (200, {'content-type': 'text/html'}, [], '<a href="/a">a</a><a href="//evil/x">x</a><a href="/logout/">o</a><a href="/static/s.css">s</a>'),
            '/a': (200, {'content-type': 'text/html'}, [], '<a href="/">home</a><a href="/b?x=1&amp;y=2">b</a>'),
            '/b?x=1&y=2': (200, {'content-type': 'text/html'}, [], ''),
        })
        self.assertEqual([p for p, _, _ in sp.crawl(site)], ['/', '/a', '/b?x=1&y=2'])
        self.assertIn('판정: 실패', sp.markdown({'pages': 1, 'low_pages': 1, 'findings': [{'check': 'XSS', 'path': '/', 'detail': 'x'}]}))


@override_settings(SECURE_SSL_REDIRECT=False, SESSION_COOKIE_SECURE=False, CSRF_COOKIE_SECURE=False)
class LiveProbeTests(LiveServerTestCase):
    def _fixture_teardown(self):
        # SQLite flushes with DELETE: lift the append-only triggers for the flush (same as the load-test harness).
        if connection.vendor != 'sqlite': return super()._fixture_teardown()
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND (sql LIKE '%append only%' OR sql LIKE '%immutable source fields%' OR sql LIKE '%immutable custody record%')")
            triggers = cursor.fetchall()
            for name, _ in triggers: cursor.execute(f'DROP TRIGGER "{name}"')
        try: super()._fixture_teardown()
        finally:
            with connection.cursor() as cursor:
                for _, sql in triggers: cursor.execute(sql)

    def test_product_passes_the_probe(self):
        from desk.models import Person, RoleGrant
        folder = tempfile.mkdtemp()
        password = 'probe-test-only-1'
        with mock.patch.dict(os.environ, {'LOAD_TEST_PASSWORD': password}):
            for name in ('home', 'other'):
                call_command('seed_load', yes=True, agents=1, requesters=1, tickets=6, accounts=os.path.join(folder, name + '.json'),
                             stdout=StringIO(), stderr=StringIO())
        home = json.load(open(os.path.join(folder, 'home.json'), encoding='utf-8'))['accounts']
        other = json.load(open(os.path.join(folder, 'other.json'), encoding='utf-8'))['accounts']
        admin = next(a['username'] for a in home if a['kind'] == 'agent')
        person = Person.objects.get(user__username=admin)
        for role in ('ORG_ADMIN', 'SERVICE_MANAGER'):
            RoleGrant.objects.get_or_create(organization=person.organization, person=person, role=role)
        accounts = {'privileged': {'username': admin, 'password': password},
                    'low': {'username': next(a['username'] for a in home if a['kind'] == 'requester'), 'password': password},
                    'foreign': {'username': next(a['username'] for a in other if a['kind'] == 'agent'), 'password': password}}
        path = os.path.join(folder, 'accounts.json')
        json.dump(accounts, open(path, 'w', encoding='utf-8'))
        report = os.path.join(folder, 'report.md')
        call_command('security_probe', base_url=self.live_server_url, accounts=path, limit=60, report=report, stdout=StringIO())
        text = open(report, encoding='utf-8').read()
        self.assertIn('판정: 통과', text)
        self.assertIn('관리 계정 60쪽', text)
