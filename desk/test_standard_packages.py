"""Standard packages: shipped baselines, three-way version compare and upgrade conflicts (ADR-042)."""
import copy
import json
import tempfile
from pathlib import Path
from unittest import mock
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import InstalledPackage, ConditionDefinition, CommTemplate, ObjectList, AuditEvent
from . import standard_packages


@override_settings(SECURE_SSL_REDIRECT=False)
class StandardPackageTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def install(self, code='ITSM_STD', expected=200, **data):
        data.setdefault('reason', '표준 구성'); data.setdefault('code', code)
        if 'expected_version' not in data:
            row = InstalledPackage.objects.filter(organization=self.org, code=code).first()
            data['expected_version'] = row.row_version if row else 0
        response = self.post(self.admin, '/api/v1/metadata/standard-packages/install', data)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def compare(self, code='ITSM_STD'):
        self.client.force_login(self.admin.user)
        response = self.client.get('/api/v1/metadata/standard-packages/' + code)
        self.assertEqual(response.status_code, 200, response.content.decode())
        return response.json()

    def statuses(self, view):
        return {r['ref']: r['status'] for r in view['rows']}

    def shipping(self, code, change):
        """Patch the library with a modified copy of a shipped package (a later product version)."""
        doc = copy.deepcopy(standard_packages.library()[code])
        change(doc)
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        for path in standard_packages.LIBRARY.glob('*.json'):
            Path(folder.name, path.name).write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
        Path(folder.name, code + '.json').write_text(json.dumps(doc, ensure_ascii=False), encoding='utf-8')
        patcher = mock.patch.object(standard_packages, 'LIBRARY', Path(folder.name)); patcher.start(); self.addCleanup(patcher.stop)

    def test_shipped_packages_install_cleanly(self):
        library = standard_packages.library()
        self.assertEqual(set(library), {'ITSM_STD', 'ITAM_STD', 'ACCESS_REQUEST_APP', 'VULN_REMEDIATION_APP', 'ACCESS_REQUEST_FLOW', 'VULN_REMEDIATION_FLOW', 'DASHBOARD_STD', 'ITSM_PROCESS_STD'})
        for code, doc in library.items():
            if code == 'ITSM_PROCESS_STD': continue  # publishes workflows, so it needs a review: test_standard_process
            if doc.get('requires'): continue  # add-on packages (K4) are installed after their base: test_standard_package_flows
            view = self.compare(code)
            self.assertEqual(view['state'], 'NOT_INSTALLED')
            self.assertEqual(view['counts']['NEW'], len(doc['components']))
            dry = self.install(code, dry_run=True)
            self.assertFalse(dry['applied']); self.assertEqual(dry['counts']['FAILED'], 0, dry['results'])
            self.assertFalse(InstalledPackage.objects.filter(code=code).exists())
            done = self.install(code)
            self.assertTrue(done['applied']); self.assertEqual(done['counts']['CREATED'], len(doc['components']))
            view = self.compare(code)
            self.assertEqual(view['state'], 'CURRENT'); self.assertEqual(view['counts']['SAME'], len(doc['components']))
        self.assertTrue(ConditionDefinition.objects.filter(organization=self.org, code='STD_INC_P1').exists())
        self.assertTrue(ObjectList.objects.filter(organization=self.org, object_key='ASSET', code='STD_ASSET_ALL').exists())
        self.assertEqual(AuditEvent.objects.filter(action='STANDARD_PACKAGE_INSTALLED').count(), 5)
        overview = {row['code']: row for row in self.client.get('/api/v1/metadata/standard-packages').json()['items']}
        self.assertEqual(overview['ITSM_STD']['installed_version'], '1.0.0')

    def test_three_way_compare_and_upgrade(self):
        self.install()
        # The organization customizes two components after installing.
        CommTemplate.objects.filter(organization=self.org, code='STD_INC_P1_NOTICE').update(subject='[P1] {{number}}')
        ConditionDefinition.objects.filter(organization=self.org, code='STD_INC_P1').update(name='우리 회사 긴급 장애')
        # A local condition with the key of a component the next version adds.
        self.post(self.admin, '/api/v1/conditions/save', dict(code='STD_INC_UNASSIGNED', name='로컬', object_key='INCIDENT',
                  expression={'field': 'priority', 'op': 'eq', 'value': 2}, active=True, expected_version=0, reason='로컬'))
        def v110(doc):
            doc['package_version'] = '1.1.0'
            parts = {(c['kind'], c['key']): c for c in doc['components']}
            parts[('list', 'STD_INC_OPEN')]['data']['page_size'] = 50                 # vendor only -> UPGRADE
            parts[('condition', 'STD_INC_P1')]['data']['description'] = '우선순위 1'   # both -> CONFLICT
            doc['components'].remove(parts[('list', 'STD_INC_P1')])                    # -> REMOVED
            doc['components'].insert(0, dict(kind='condition', key='STD_INC_UNASSIGNED', object_key='INCIDENT', data=dict(
                code='STD_INC_UNASSIGNED', name='미배정 장애', description='', object_key='INCIDENT',
                expression={'field': 'assignee', 'op': 'empty'}, active=True)))     # local key exists -> CONFLICT
        self.shipping('ITSM_STD', v110)
        view = self.compare()
        self.assertEqual(view['state'], 'UPGRADE_AVAILABLE')
        st = self.statuses(view)
        self.assertEqual(st['list:STD_INC_OPEN'], 'UPGRADE')
        self.assertEqual(st['template:STD_INC_P1_NOTICE'], 'CUSTOMIZED')
        self.assertEqual(st['condition:STD_INC_P1'], 'CONFLICT')
        self.assertEqual(st['condition:STD_INC_UNASSIGNED'], 'CONFLICT')
        self.assertEqual(st['list:STD_INC_P1'], 'REMOVED')
        self.assertEqual(st['condition:STD_INC_OPEN'], 'SAME')
        row = next(r for r in view['rows'] if r['ref'] == 'condition:STD_INC_P1')
        self.assertEqual((row['vendor_changes'], row['local_changes']), (['description'], ['name']))
        # Only a customized or conflicting component may be overwritten.
        self.install(overwrite=['list:STD_INC_OPEN'], expected=422)
        result = self.install(overwrite=['condition:STD_INC_P1'])
        self.assertTrue(result['applied']); self.assertEqual(result['previous_version'], '1.0.0')
        self.assertCountEqual(result['kept'], ['template:STD_INC_P1_NOTICE', 'condition:STD_INC_UNASSIGNED'])
        self.assertEqual(result['removed'], ['list:STD_INC_P1'])
        self.assertEqual(ObjectList.objects.get(organization=self.org, object_key='INCIDENT', code='STD_INC_OPEN').page_size, 50)
        p1 = ConditionDefinition.objects.get(organization=self.org, code='STD_INC_P1')
        self.assertEqual((p1.name, p1.description), ('긴급 장애', '우선순위 1'))
        self.assertEqual(CommTemplate.objects.get(organization=self.org, code='STD_INC_P1_NOTICE').subject, '[P1] {{number}}')
        self.assertEqual(ConditionDefinition.objects.get(organization=self.org, code='STD_INC_UNASSIGNED').name, '로컬')
        self.assertTrue(ObjectList.objects.filter(organization=self.org, object_key='INCIDENT', code='STD_INC_P1').exists())
        after = self.compare()
        self.assertEqual((after['state'], after['installed_version']), ('CURRENT', '1.1.0'))
        st = self.statuses(after)
        # The kept local definitions are now plain customizations of the new baseline.
        self.assertEqual(st['template:STD_INC_P1_NOTICE'], 'CUSTOMIZED')
        self.assertEqual(st['condition:STD_INC_UNASSIGNED'], 'CUSTOMIZED')
        self.assertNotIn('list:STD_INC_P1', st)

    def test_guards(self):
        self.install()
        self.install(expected_version=0, expected=409)
        self.shipping('ITSM_STD', lambda doc: doc.update(package_version='0.9.0'))
        self.assertEqual(self.compare()['state'], 'NEWER_INSTALLED')
        response = self.post(self.admin, '/api/v1/metadata/standard-packages/install',
                             dict(code='ITSM_STD', expected_version=1, reason='되돌림'))
        self.assertEqual(response.status_code, 409); self.assertEqual(response.json()['error']['code'], 'PACKAGE_DOWNGRADE')
        self.install('NOPE', expected=404)
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/api/v1/metadata/standard-packages').status_code, 403)

    def test_console(self):
        self.client.force_login(self.admin.user)
        page = self.client.get('/console/packages').content.decode()
        self.assertIn('/console/packages/standard/ITSM_STD', page)
        self.assertIn('data-std-state="NOT_INSTALLED"', page)
        page = self.client.get('/console/packages/standard/ITSM_STD').content.decode()
        self.assertIn('STD_INC_P1_NOTICE', page); self.assertIn('설치 실행', page)
        self.install()
        CommTemplate.objects.filter(organization=self.org, code='STD_INC_P1_NOTICE').update(subject='[P1] {{number}}')
        page = self.client.get('/console/packages/standard/ITSM_STD').content.decode()
        self.assertIn('value="template:STD_INC_P1_NOTICE"', page); self.assertIn('업그레이드 실행', page)
