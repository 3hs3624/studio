"""Standard dashboards as start centers (D3, ADR-060): the DASHBOARD_STD package must show every demo role the same
numbers, recent rows and buttons as the classic fixed pages ('?classic=1') it replaces."""
import os
import re
import uuid
from io import StringIO
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone

from desk import start_centers as sc
from desk.models import DeliveryRecord, Group, InstalledPackage, Membership, Organization, Person, RoleGrant, StartCenter

PASSWORDS = {f'STUDIO_LOCAL_TEMP_{k}_PASSWORD': f'Dash-{k}-pw-8Kq!' for k in ('ADMIN', 'MANAGER', 'EMPLOYEE', 'ASSETS', 'BUYER')}
CLASSIC_METRIC = re.compile(r'<a class="metric-card" href="([^"]+)"><span>([^<]+)</span><strong>(\d+)')
PERSONAL = re.compile(r'<a href="(/approvals|/notifications)"><span>([^<]+)</span><strong>(\d+)')
RECENT = re.compile(r'<small>([^<]+)</small><a class="ticket-title" href="([^"]+)"')
PRIMARY = re.compile(r'<a class="primary" href="([^"]+)">([^<]+?) <span')


class DashboardEquivalenceTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with mock.patch.dict(os.environ, PASSWORDS):
            call_command('bootstrap_local_access', password_prefix='STUDIO_LOCAL_', stdout=StringIO())
        call_command('setup_sample_data', operator='manager', requester='employee', stdout=StringIO())
        org = Organization.objects.get()
        # a plain agent (work group member, not a manager) and a requester-side administrator cover the queue rules
        user = get_user_model().objects.create_user(username='agent', password=uuid.uuid4().hex)
        agent = Person.objects.create(organization=org, user=user, display_name='처리 담당자')
        RoleGrant.objects.create(organization=org, person=agent, role='AGENT')
        Membership.objects.create(organization=org, group=Group.objects.get(organization=org), person=agent)
        now = timezone.now()
        for n, (status, build) in enumerate([('OPEN', 'FAILED'), ('OPEN', 'SUCCESS'), ('MERGED', 'SUCCESS'), ('APPROVED', 'FAILED')]):
            DeliveryRecord.objects.create(organization=org, provider='github', external_id=f'pr-{n}', kind='SOURCE', title=f'소스 변경 {n}',
                                          repository='acme/app', branch='main', status=status, build_status=build,
                                          external_url=f'https://github.com/acme/app/pull/{n}', occurred_at=now - timezone.timedelta(hours=n))
        for n, status in enumerate(['AWAITING_APPROVAL', 'FAILED', 'SUCCESS', 'AWAITING_APPROVAL', 'RUNNING']):
            DeliveryRecord.objects.create(organization=org, provider='jenkins', external_id=f'job-{n}', kind='DEPLOYMENT', title=f'배포 {n}',
                                          service='app', version=f'1.{n}', environment='prod', status=status,
                                          external_url=f'https://ci.example.com/job/{n}', occurred_at=now - timezone.timedelta(hours=n))
        out = StringIO()
        call_command('install_standard_package', code='DASHBOARD_STD', actor='admin', stdout=out)
        assert '"CREATED": 14' in out.getvalue(), out.getvalue()
        cls.usernames = ['admin', 'manager', 'agent', 'employee', 'assets', 'buyer']

    def person(self, username):
        return Person.objects.get(user__username=username)

    def page(self, person, path):
        self.client.force_login(person.user)
        r = self.client.get(path)
        self.assertEqual(r.status_code, 200, path)
        return r.content.decode()

    def center(self, person, area):
        centers = sc.applicable(person, area)
        self.assertTrue(centers, area)
        current = centers[0]
        return current, sc.render(person, current)

    def metrics(self, portlets):
        return {m['label']: (m['value'], m['url'].split('?')[0]) for p in portlets if p['type'] == 'METRICS' for m in p['metrics'] if 'value' in m}

    def rows(self, portlets, title):
        found = [p for p in portlets if p['type'] == 'RESULT_SET' and p['title'] == title]
        return [(r['values'][0], r['url']) for r in found[0]['rows']] if found else None

    def test_service_area_matches_classic_page(self):
        for username in self.usernames:
            with self.subTest(username):
                p = self.person(username)
                classic = self.page(p, '/systems/service?classic=1')
                expected = {label: (int(value), url) for url, label, value in CLASSIC_METRIC.findall(classic)}
                center, portlets = self.center(p, 'SERVICE')
                self.assertEqual(self.metrics(portlets), expected)
                # recent incidents: same numbers and links for everyone without own requests in a work queue (ADR-060 D3)
                self.assertEqual(self.rows(portlets, '최근 장애 요청'), [(n, url) for n, url in RECENT.findall(classic)])
                primary = PRIMARY.search(classic).groups()
                self.assertEqual([(a['path'], a['label']) for a in sc.actions(p, center)][:1], [primary])
                self.assertIn('IT서비스 현황', self.page(p, '/systems/service'))

    def test_asset_area_matches_classic_page(self):
        for username in self.usernames:
            with self.subTest(username):
                p = self.person(username)
                classic = self.page(p, '/systems/asset?classic=1')
                expected = {label: (int(value), url.split('?')[0]) for url, label, value in CLASSIC_METRIC.findall(classic)}
                center, portlets = self.center(p, 'ASSET')
                self.assertEqual([(x['type'], x['title']) for x in portlets], [('BOARD', '자산 현황'), ('MENU', '업무 바로가기')])
                self.assertTrue(portlets[0]['board']['folded'])
                self.assertEqual(self.metrics(portlets[0]['board']['rows'][:1]), expected)
                self.assertNotIn('최근 등록 자산', classic + self.page(p, '/systems/asset'))  # what waits, not what came last (ADR-117)
                primary = PRIMARY.search(classic).groups()
                self.assertEqual([(a['path'], a['label']) for a in sc.actions(p, center)][0], primary)

    def test_home_and_resource_match_classic_pages(self):
        for username in self.usernames:
            with self.subTest(username):
                p = self.person(username)
                portal = self.page(p, '/?classic=1')
                _, home = self.center(p, 'HOME')
                personal = {label: (int(value), url) for url, label, value in PERSONAL.findall(portal)}
                delivery = {label: (int(value), url.split('?')[0]) for url, label, value in CLASSIC_METRIC.findall(portal)}
                self.assertEqual(self.metrics(home), {**personal, **delivery})
                resource = self.page(p, '/systems/resource?classic=1')
                _, res = self.center(p, 'RESOURCE')
                self.assertEqual(self.metrics(res), {label: (int(value), url.split('?')[0]) for url, label, value in CLASSIC_METRIC.findall(resource)})
                allowed = 'acme/app' in resource
                for portlets in (home, res):
                    notice = [x for x in portlets if x['type'] == 'NOTICE']
                    self.assertEqual(bool(notice), not allowed)  # the "ask for access" text replaces the figures
                    if allowed:
                        self.assertEqual([n for n, _ in self.rows(portlets, '최근 소스 변경')], [f'소스 변경 {n}' for n in range(4)])
                        self.assertEqual([n for n, _ in self.rows(portlets, '최근 배포')], [f'배포 {n}' for n in range(5)])
                self.assertNotIn('업무 시스템', self.page(p, '/'))  # shipped hidden (ADR-112)

    def test_every_role_has_a_dashboard_and_classic_stays_available(self):
        self.assertEqual(set(StartCenter.objects.values_list('code', flat=True)), {'STD_HOME', 'STD_SERVICE', 'STD_ASSET', 'STD_RESOURCE'})
        p = self.person('employee')
        self.assertIn('?classic=1', self.page(p, '/'))
        self.assertNotIn('start-center-portlets', self.page(p, '/?classic=1'))
        # requesters open incidents through the portal page, not the work page
        rows = self.rows(self.center(p, 'SERVICE')[1], '최근 장애 요청')
        self.assertTrue(rows)
        self.assertTrue(all(url.startswith('/portal/incidents/') for _, url in rows))

    def test_install_command_runs_once_and_reports_failures(self):
        out = StringIO()
        call_command('install_standard_package', actor='admin', stdout=out)
        self.assertIn('already installed', out.getvalue())
        self.assertEqual(InstalledPackage.objects.filter(code='DASHBOARD_STD').count(), 1)
        out = StringIO()
        call_command('install_standard_package', actor='nobody', if_present=True, stdout=out)
        self.assertIn('skipped', out.getvalue())
        with self.assertRaises(CommandError):
            call_command('install_standard_package', actor='nobody', stdout=StringIO())
        InstalledPackage.objects.all().delete()
        with self.assertRaises(CommandError):  # an employee cannot configure: nothing half-installed
            call_command('install_standard_package', actor='employee', stdout=StringIO())
        self.assertFalse(InstalledPackage.objects.exists())

    def _as_installed_before(self):
        # the package as 1.0.1 shipped it: the block 업무 시스템 stands on the home
        row = InstalledPackage.objects.get(code='DASHBOARD_STD')
        home = next(x for x in row.baseline if x['key'] == 'STD_HOME')
        for portlet in home['data']['portlets']: portlet.pop('hidden', None)
        row.version = '1.0.1'
        row.save()
        StartCenter.objects.filter(code='STD_HOME').update(portlets=home['data']['portlets'])

    def test_upgrade_reaches_an_unchanged_home_only(self):
        def run(**options):
            out = StringIO()
            call_command('install_standard_package', actor='admin', stdout=out, **options)
            return out.getvalue()
        def hidden(): return [x['title'] for x in StartCenter.objects.get(code='STD_HOME').portlets if x.get('hidden')]
        self._as_installed_before()
        self.assertIn('already installed', run())  # without the option nothing changes
        self.assertEqual(hidden(), [])
        self.assertIn('"UPDATED": 1', run(upgrade_unchanged=True))
        self.assertEqual((hidden(), InstalledPackage.objects.get(code='DASHBOARD_STD').version), (['업무 시스템'], '1.2.0'))
        self.assertIn('already installed', run(upgrade_unchanged=True))
        # a home the organization changed stays as it is, and the console still shows the difference
        self._as_installed_before()
        center = StartCenter.objects.get(code='STD_HOME')
        center.name = '우리 홈'
        center.save()
        self.assertIn('start_center:STD_HOME', run(upgrade_unchanged=True))
        center.refresh_from_db()
        self.assertEqual((center.name, hidden()), ('우리 홈', []))

    def test_install_check_warns_without_dashboards(self):
        from desk import install_check
        def row():
            return next(r for r in install_check._organizations() if r[1].startswith('표준 대시보드'))
        self.assertEqual(row()[0], 'OK')
        InstalledPackage.objects.all().delete()
        self.assertEqual(row()[0], 'WARN')
