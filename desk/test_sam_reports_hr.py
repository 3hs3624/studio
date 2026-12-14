"""Roadmap phase F: software asset management, reports and HR sync (ADR-010)."""
import json
import uuid
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from .models import (AuditEvent, ConfigurationItem, Department, HRLink, LicenseAssignment, Notification, Person, ReportDefinition, ReportRun,
                     RoleGrant, SoftwareInstall, Ticket, UserProfile)
from .tests import Fixtures
from . import hr_sync, reports, sam


@override_settings(SECURE_SSL_REDIRECT=False)
class PhaseFTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        def person(name, roles):
            user = get_user_model().objects.create_user(username=name, password='test-only-password')
            p = Person.objects.create(user=user, organization=cls.org, display_name=name)
            for role in roles: RoleGrant.objects.create(organization=cls.org, person=p, role=role)
            return p
        cls.lic = person('licmgr', ['LICENSE_MANAGER'])
        cls.cfg = person('cfgmgr', ['CONFIGURATION_MANAGER'])

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get': response = self.client.get(path)
        else: response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json() if response['Content-Type'].startswith('application/json') else response

    # ------------------------------------------------------------ SAM

    def product(self, name, metric='DEVICE', version=''):
        return self.call(self.lic, '/api/v1/sam/products', dict(publisher='ACME', name=name, version=version, metric=metric, expected_version=0, reason='등록'))

    def test_discovered_software_is_normalized_and_compared_with_entitlements(self):
        office = self.product('Office', version='16')
        self.call(self.lic, '/api/v1/sam/rules', dict(pattern='ACME Office', version_prefix='16.', product_id=office['id'], reason='규칙'))
        self.call(self.cfg, '/api/v1/cmdb/sources', dict(code='SCAN', name='scan', priority=10, active=True, expected_version=0, reason='출처'))
        records = [{'ci_no': f'PC-{i}', 'name': f'PC {i}', 'type': 'WORKSTATION',
                    'software': [{'name': 'ACME Office Professional', 'version': '16.0.1'}, {'name': 'Unknown Tool', 'version': '1'}]} for i in range(3)]
        result = self.call(self.cfg, '/api/v1/cmdb/reconcile', dict(source='SCAN', records=records, reason='수집'))
        self.assertEqual(result['counts']['software'], 6)
        self.assertEqual(SoftwareInstall.objects.filter(product__isnull=False).count(), 3)
        today = timezone.localdate().isoformat()
        self.call(self.lic, '/api/v1/sam/entitlements', dict(product_id=office['id'], quantity=2, starts_on=today, expected_version=0, reason='구매'))
        pos = self.call(self.lic, '/api/v1/sam/position', method='get')
        row = pos['products'][0]
        self.assertEqual((row['entitled'], row['consumed'], row['position'], row['status']), (2, 3, -1, 'SHORTFALL'))
        self.assertEqual(row['evidence']['installed_cis'], ['PC-0', 'PC-1', 'PC-2'])
        self.assertEqual(pos['unmatched_names'], 1)
        # A retired CI stops consuming.
        ConfigurationItem.objects.filter(ci_no='PC-2').update(status='RETIRED')
        self.assertEqual(sam.position(self.org)['products'][0]['status'], 'OK')
        # A new rule re-normalizes existing installs.
        tool = self.product('Tool')
        changed = self.call(self.lic, '/api/v1/sam/rules', dict(pattern='unknown tool', product_id=tool['id'], reason='규칙'))
        self.assertEqual(changed['renormalized'], 3)
        # Only license managers.
        self.call(self.agent, '/api/v1/sam/position', expected=403, method='get')
        self.call(self.agent, '/api/v1/sam/products', dict(publisher='x', name='y', metric='USER', expected_version=0, reason='x'), 403)
        self.assertEqual(self.client.get('/work/licenses').status_code, 403)
        self.client.force_login(self.lic.user)
        self.assertContains(self.client.get('/work/licenses'), 'ACME Office 16')

    def test_user_licenses_assign_limit_and_revoke(self):
        suite = self.product('Suite', metric='USER')
        today = timezone.localdate().isoformat()
        ent = self.call(self.lic, '/api/v1/sam/entitlements', dict(product_id=suite['id'], quantity=1, starts_on=today, expected_version=0, reason='구매'))
        a = self.call(self.lic, '/api/v1/sam/assignments', dict(entitlement_id=ent['id'], person_id=str(self.employee.id), reason='지급'), 201)
        self.call(self.lic, '/api/v1/sam/assignments', dict(entitlement_id=ent['id'], person_id=str(self.peer.id), reason='지급'), 409)
        self.call(self.lic, '/api/v1/sam/assignments', dict(entitlement_id=ent['id'], ci_id=str(self.ci.id), reason='장치'), 422)
        self.call(self.lic, f'/api/v1/sam/entitlements/{ent["id"]}', dict(quantity=1, starts_on=today, expected_version=1, reason='유지'))
        self.assertEqual(sam.position(self.org)['products'][0]['consumed'], 1)
        self.call(self.lic, f'/api/v1/sam/assignments/{a["id"]}/revoke', dict(reason='퇴사'))
        self.assertEqual(sam.position(self.org)['products'][0]['consumed'], 0)
        self.assertTrue(AuditEvent.objects.filter(action='LICENSE_REVOKED').exists())

    # ------------------------------------------------------------ reports

    def test_report_runs_with_owner_scope_and_notifies_entitled_recipients(self):
        self.call(self.employee, '/api/v1/incidents', {'title': '장애', 'description': 'x', 'impact': 2, 'urgency': 2}, 201)
        # The employee cannot build an incident report: the dataset is not offered and saving fails.
        listing = self.call(self.employee, '/api/v1/reports', method='get')
        self.assertNotIn('INCIDENTS_BY_STATUS', [d['key'] for d in listing['datasets']])
        self.call(self.employee, '/api/v1/reports', dict(code='X', name='x', dataset='INCIDENTS_BY_STATUS', expected_version=0, reason='x'), 403)
        # Recipients must hold the dataset capability.
        self.call(self.manager, '/api/v1/reports', dict(code='INC', name='장애 현황', dataset='INCIDENTS_BY_STATUS', recipients=[str(self.employee.id)],
                                                       expected_version=0, reason='x'), 422)
        d = self.call(self.manager, '/api/v1/reports', dict(code='INC', name='장애 현황', dataset='INCIDENTS_BY_STATUS', schedule='DAILY', hour=7,
                                                           recipients=[str(self.agent.id)], expected_version=0, reason='주간 보고'))
        self.assertIsNotNone(d['next_run_at'])
        run = self.call(self.manager, f'/api/v1/reports/{d["id"]}/run', {}, 201)
        self.assertEqual(run['status'], 'OK')
        self.assertEqual(run['columns'], ['상태', '우선순위', '건수'])
        self.assertEqual(sum(r[2] for r in run['rows']), Ticket.objects.filter(organization=self.org, type='INCIDENT').count())
        self.client.force_login(self.manager.user)
        csv = self.client.get(f'/reports/{d["id"]}/runs/{run["id"]}.csv')
        self.assertEqual(csv.status_code, 200); self.assertIn('상태', csv.content.decode('utf-8-sig'))
        # Employees cannot see someone else's report.
        self.call(self.employee, f'/api/v1/reports/{d["id"]}', expected=404, method='get')
        # Schedule: due run executes as owner and notifies the recipient once.
        ReportDefinition.objects.filter(id=d['id']).update(next_run_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(reports.run_due(), 1)
        self.assertEqual(Notification.objects.filter(kind='REPORT_READY', recipient=self.agent).count(), 1)
        self.assertEqual(reports.run_due(), 0)
        self.assertGreater(ReportDefinition.objects.get(id=d['id']).next_run_at, timezone.now())
        # The recipient sees the notice and can open the report.
        self.call(self.agent, f'/api/v1/reports/{d["id"]}', method='get')
        # The dataset of a report with results is locked.
        self.call(self.manager, f'/api/v1/reports/{d["id"]}', dict(name='장애 현황', dataset='ASSETS_BY_STATUS', expected_version=d['version'], reason='x'), 409)
        # A recipient removed from the report cannot replay the run command to recover rows.
        key = uuid.uuid4().hex
        self.client.force_login(self.agent.user)
        first = self.client.post(f'/api/v1/reports/{d["id"]}/run', data='{}', content_type='application/json', HTTP_IDEMPOTENCY_KEY=key)
        self.assertEqual(first.status_code, 201, first.content.decode())
        RoleGrant.objects.filter(person=self.agent).delete()
        replay = self.client.post(f'/api/v1/reports/{d["id"]}/run', data='{}', content_type='application/json', HTTP_IDEMPOTENCY_KEY=key)
        self.assertIn(replay.status_code, (403, 404))
        # Owner loses the capability: earlier results are no longer readable and the scheduled run fails.
        RoleGrant.objects.filter(person=self.manager).delete()
        self.call(self.manager, f'/api/v1/reports/{d["id"]}/runs/{run["id"]}', expected=403, method='get')
        self.client.force_login(self.manager.user)
        self.assertEqual(self.client.get(f'/reports/{d["id"]}/runs/{run["id"]}.csv').status_code, 403)
        self.assertNotContains(self.client.get(f'/reports/{d["id"]}'), 'CSV 내려받기')
        r = reports.execute(ReportDefinition.objects.get(id=d['id']), 'SCHEDULE')
        self.assertEqual(r.status, 'FAILED')

    def test_report_csv_neutralizes_formulas(self):
        r = SimpleNamespace(columns=['a'], rows=[['=1+1'], ['ok'], [3]])
        text = reports.csv_bytes(r).decode('utf-8-sig')
        self.assertIn("'=1+1", text); self.assertIn('ok', text)

    # ------------------------------------------------------------ HR sync

    def hr(self, records, expected=200, **extra):
        return self.call(self.admin, '/api/v1/hr/sync', dict(records=records, reason='인사 연동', **extra), expected)

    def test_hr_joiner_mover_leaver_and_rehire(self):
        Department.objects.create(organization=self.org, code='IT', name='IT')
        Department.objects.create(organization=self.org, code='OPS', name='운영')
        joiner = {'employee_id': 'E1001', 'status': 'ACTIVE', 'full_name': '신입', 'email': 'new@example.com', 'department_code': 'IT'}
        dry = self.hr([joiner], dry_run=True)
        self.assertEqual(dry['counts']['created'], 1)
        self.assertFalse(get_user_model().objects.filter(username='new').exists())
        self.hr([joiner])
        person = Person.objects.get(user__username='new')
        self.assertEqual((person.department.code, RoleGrant.objects.filter(person=person).count()), ('IT', 0))
        link = HRLink.objects.get(person=person)
        self.assertNotIn('E1001', link.employee_key)
        # Mover
        result = self.hr([{**joiner, 'department_code': 'OPS', 'full_name': '신입 사원'}])
        self.assertEqual(result['counts']['updated'], 1)
        person.refresh_from_db(); self.assertEqual((person.department.code, person.display_name), ('OPS', '신입 사원'))
        # Leaver with a user license and open work.
        suite = self.product('Suite', metric='USER')
        ent = self.call(self.lic, '/api/v1/sam/entitlements', dict(product_id=suite['id'], quantity=5, starts_on=timezone.localdate().isoformat(), expected_version=0, reason='구매'))
        self.call(self.lic, '/api/v1/sam/assignments', dict(entitlement_id=ent['id'], person_id=str(person.id), reason='지급'), 201)
        epoch = person.session_epoch
        result = self.hr([{**joiner, 'status': 'TERMINATED'}])
        self.assertEqual(result['counts']['leaver'], 1)
        person.refresh_from_db()
        self.assertFalse(person.active); self.assertNotEqual(person.session_epoch, epoch)
        self.assertFalse(LicenseAssignment.objects.filter(person=person, revoked_at__isnull=True).exists())
        # Rehire reactivates only HR-stopped accounts.
        self.assertEqual(self.hr([joiner])['counts']['rehired'], 1)
        person.refresh_from_db(); self.assertTrue(person.active)

    def test_hr_links_existing_people_protects_last_admin_and_reports_errors(self):
        UserProfile.objects.filter(person=self.employee).update(employee_id='E1')
        UserProfile.objects.filter(person=self.admin).update(employee_id='ADM')
        Ticket.objects.filter(organization=self.org).update(assignee=None)
        result = self.hr([{'employee_id': 'E1', 'status': 'ACTIVE'},
                          {'employee_id': 'ADM', 'status': 'TERMINATED'},
                          {'employee_id': 'E9', 'status': 'ACTIVE'},
                          {'employee_id': 'E1', 'status': 'ACTIVE'},
                          {'employee_id': 'E7', 'status': 'BOGUS'}])
        self.assertEqual(result['counts']['linked'], 1)
        self.assertEqual(result['counts']['failed'], 4)
        self.assertTrue(HRLink.objects.filter(person=self.employee).exists())
        self.admin.refresh_from_db(); self.assertTrue(self.admin.active)
        # Accounts stopped by an administrator are not reactivated by HR.
        self.employee.active = False; self.employee.save(update_fields=['active'])
        result = self.hr([{'employee_id': 'E1', 'status': 'ACTIVE'}])
        self.assertTrue(result['warnings'])
        self.employee.refresh_from_db(); self.assertFalse(self.employee.active)
        # Only user managers.
        self.call(self.manager, '/api/v1/hr/sync', dict(records=[{'employee_id': 'X'}], reason='x'), 403)

    def test_hr_integration_sink_requires_user_manager(self):
        from .integrations.mapping import MappingError
        job = SimpleNamespace(organization=self.org, id=uuid.uuid4())
        with self.assertRaises(MappingError):
            hr_sync.integration_sink(job, {'items': [{'employee_id': 'Z'}]}, {'hr_sync': True, 'items_path': 'items'}, self.agent)
        counts = hr_sync.integration_sink(job, {'items': [{'employee_id': 'Z1', 'status': 'LEAVE'}]}, {'hr_sync': True, 'items_path': 'items'}, self.admin)
        self.assertEqual(counts['skipped'], 1)
