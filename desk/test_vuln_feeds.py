"""Vulnerability scanner findings into the remediation app (SEC-01, ADR-053)."""
import json
import uuid

from django.test import TestCase, override_settings
from django.utils import timezone

from .models import EntityRecord, ExternalSystem, ExternalSystemEndpoint, VulnFinding
from .test_objects import NoCodeHelpers
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class VulnFeedTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        cls.ci.attributes = {'ip': '10.0.0.5'}
        cls.ci.save(update_fields=['attributes'])

    def api(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get': r = self.client.get(path)
        else: r = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def feed(self, expected=200, **extra):
        data = {'code': 'TRIVY_PROD', 'name': '운영 이미지 점검', 'format': 'NORMALIZED', 'run_as_id': str(self.admin.id), 'owner_id': str(self.agent.id),
                'min_severity': 'MEDIUM', 'active': True, 'expected_version': 0, **extra}
        return self.api(self.admin, '/api/v1/vuln-feeds', data, expected)

    def install(self):
        result = self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code='VULN_REMEDIATION_APP', expected_version=0, reason='설치')))
        self.assertTrue(result['applied'], result)

    def push(self, f, payload, token=None, expected=200):
        self.client.logout()
        r = self.client.post(f'/api/vuln-feeds/{f["id"]}', data=json.dumps(payload), content_type='application/json',
                             HTTP_AUTHORIZATION=f'Bearer {token or f["token"]}')
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def records(self):
        return {str(r.id): r.values for r in EntityRecord.objects.filter(organization=self.org, entity__code='SEC_VULN')}

    def update(self, record_id, **values):
        record = EntityRecord.objects.get(id=record_id)
        self.ok(self.post(self.admin, f'/api/v1/apps/SEC_VULN/records/{record_id}', dict(values=values, expected_version=record.row_version)))

    def test_feed_needs_the_remediation_app(self):
        self.feed(422)  # run-as person cannot write SEC_VULN before the package is installed
        self.install()
        self.api(self.agent, '/api/v1/vuln-feeds', method='get', expected=403)
        f = self.feed()
        self.assertTrue(f['issued'])
        self.assertTrue(f['token'])
        listed = self.api(self.admin, '/api/v1/vuln-feeds', method='get')['items'][0]
        self.assertNotIn('token', listed)
        self.push(f, {'findings': []}, token='wrong-token', expected=401)

    def test_findings_are_mapped_deduplicated_and_reopened(self):
        self.install()
        f = self.feed()
        report = {'findings': [
            {'id': 'CVE-2024-0001', 'title': 'OpenSSL 원격 코드 실행', 'severity': 'critical', 'host': 'A1'},
            {'id': 'CVE-2024-0002', 'title': '오래된 TLS', 'severity': 'Moderate', 'ip': '10.0.0.5'},
            {'id': 'PLUGIN-77', 'title': '미등록 서버 취약점', 'severity': 'HIGH', 'host': 'unknown-host'},
            {'id': 'CVE-2024-0003', 'title': '정보성', 'severity': 'LOW', 'host': 'A1'},
        ]}
        out = self.push(f, report)
        self.assertEqual((out['created'], out['skipped'], out['unmapped']), (3, 1, 1))
        rows = {x.vuln_id: x for x in VulnFinding.objects.all()}
        self.assertEqual(rows['CVE-2024-0001'].asset_id, self.asset.id)
        self.assertEqual(rows['CVE-2024-0002'].ci_id, self.ci.id)
        self.assertEqual(rows['CVE-2024-0002'].cve, 'CVE-2024-0002')
        records = self.records()
        first = records[str(rows['CVE-2024-0001'].record_id)]
        self.assertEqual((first['severity'], first['state'], first['owner'], first['cve']), ('CRITICAL', 'OPEN', str(self.agent.id), 'CVE-2024-0001'))
        self.assertEqual(first['target'], 'A1'.join(['자산 ', ' · Public laptop']))
        self.assertEqual(first['due_date'], (timezone.localdate() + timezone.timedelta(days=7)).isoformat())
        self.assertIn('자산 매핑 필요', records[str(rows['PLUGIN-77'].record_id)]['action_plan'])
        # the same report again: no new records, counts go up
        out = self.push(f, report)
        self.assertEqual((out['created'], out['duplicate']), (0, 3))
        self.assertEqual(len(self.records()), 3)
        self.assertEqual(VulnFinding.objects.get(vuln_id='CVE-2024-0001').occurrences, 2)
        # fixed and seen again -> a new record; risk accepted -> left alone
        self.update(rows['CVE-2024-0001'].record_id, state='FIXED', fixed_on=timezone.localdate().isoformat())
        self.update(rows['CVE-2024-0002'].record_id, state='ACCEPTED')
        out = self.push(f, report)
        self.assertEqual((out['reopened'], out['accepted'], out['duplicate']), (1, 1, 1))
        again = VulnFinding.objects.get(vuln_id='CVE-2024-0001')
        self.assertEqual(again.reopened, 1)
        self.assertNotEqual(again.record_id, rows['CVE-2024-0001'].record_id)
        self.assertEqual(self.records()[str(again.record_id)]['state'], 'OPEN')
        self.assertEqual(len(self.records()), 4)
        listed = self.api(self.admin, '/api/v1/vuln-findings', method='get')['items']
        self.assertEqual(len(listed), 3)

    def test_trivy_report_and_external_system_switch(self):
        self.install()
        f = self.feed(code='TRIVY_IMG', format='TRIVY', min_severity='HIGH')
        report = {'ArtifactName': 'C1', 'Results': [{'Target': 'debian', 'Vulnerabilities': [
            {'VulnerabilityID': 'CVE-2023-9999', 'PkgName': 'openssl', 'Severity': 'HIGH', 'Title': 'openssl overflow'},
            {'VulnerabilityID': 'CVE-2023-1111', 'PkgName': 'zlib', 'Severity': 'MEDIUM', 'Title': 'zlib'}]}]}
        out = self.push(f, report)
        self.assertEqual((out['created'], out['skipped']), (1, 1))
        x = VulnFinding.objects.get()
        self.assertEqual((x.ci_id, x.cve, x.vuln_id), (self.ci.id, 'CVE-2023-9999', 'CVE-2023-9999:openssl'))
        self.push(f, {'Results': 'nope'}, expected=422)
        system = ExternalSystem.objects.create(organization=self.org, code='SCANNER', name='스캐너', active=False, updated_by=self.admin)
        ExternalSystemEndpoint.objects.create(organization=self.org, system=system, kind='VULN_FEED', endpoint_id=f['id'])
        self.push(f, report, expected=403)
        # re-issuing the token stops the old one
        g = self.api(self.admin, f'/api/v1/vuln-feeds/{f["id"]}', {'name': f['name'], 'run_as_id': str(self.admin.id), 'owner_id': str(self.agent.id),
                                                                   'active': True, 'reissue': True, 'expected_version': f['version']})
        ExternalSystemEndpoint.objects.all().delete()
        self.push(f, report, expected=401)
        self.assertEqual(self.push(g, report)['duplicate'], 1)
