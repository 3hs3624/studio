"""Standard packages with reviewed workflows and the pilot apps' state models (K4, ADR-046)."""
import datetime
from django.test import TestCase, override_settings
from django.utils import timezone
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import EntityRecord, ProcessRun, RoleGrant
from . import standard_packages


@override_settings(SECURE_SSL_REDIRECT=False)
class StandardPackageFlowTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')  # workflow reviewer

    def install(self, code, expected=200, actor=None):
        return self.ok(self.post(actor or self.admin, '/api/v1/metadata/standard-packages/install', dict(code=code, expected_version=0, reason='설치')), expected)

    def review(self, actor, code='ACCESS_REQUEST_FLOW', expected=201):
        return self.ok(self.post(actor, '/api/v1/metadata/standard-packages/review', dict(code=code, reason='검토')), expected)

    def request(self, approver):
        return self.ok(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(
            target_system='ERP', account='a', access_level='READ', justification='업무', valid_until='2030-01-01',
            approver=str(approver.id), state='REQUESTED'))), 201)

    def state(self, record):
        return EntityRecord.objects.get(id=record['id']).values['state']

    def test_library_and_requirements(self):
        library = standard_packages.library()
        self.assertEqual(library['ACCESS_REQUEST_FLOW']['requires'], ['ACCESS_REQUEST_APP'])
        self.assertTrue(standard_packages.has_definitions(library['ACCESS_REQUEST_FLOW']))
        self.assertFalse(standard_packages.has_definitions(library['VULN_REMEDIATION_FLOW']))
        self.assertEqual(self.install('ACCESS_REQUEST_FLOW', 409)['error']['code'], 'PACKAGE_REQUIRES')
        self.review(self.peer, 'VULN_REMEDIATION_FLOW', 409)  # nothing to review

    def test_workflow_package_needs_an_independent_review(self):
        self.install('ACCESS_REQUEST_APP')
        self.assertEqual(self.install('ACCESS_REQUEST_FLOW', 409)['error']['code'], 'PACKAGE_REVIEW_REQUIRED')
        self.review(self.employee, expected=403)  # needs workflow.review
        self.review(self.admin)  # the installer's own review does not count
        self.assertEqual(self.install('ACCESS_REQUEST_FLOW', 409)['error']['code'], 'PACKAGE_REVIEW_REQUIRED')
        self.review(self.peer)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/packages/standard/ACCESS_REQUEST_FLOW'), 'peer')
        result = self.install('ACCESS_REQUEST_FLOW')
        self.assertTrue(result['applied'], result)
        view = standard_packages.compare(self.org, 'ACCESS_REQUEST_FLOW')
        self.assertEqual(view['counts']['SAME'], len(view['rows']), [r for r in view['rows'] if r['status'] != 'SAME'])
        self.assertEqual(view['review']['reviewer'], 'orgadmin')  # peer's review was used; the installer's own stays unused

    def test_access_request_flow_end_to_end(self):
        self.install('ACCESS_REQUEST_APP'); self.review(self.peer); self.install('ACCESS_REQUEST_FLOW')
        record = self.request(self.manager)
        run = ProcessRun.objects.get(object_id=record['id'])
        task = run.tasks.get(status='OPEN')
        self.assertEqual([str(i) for i in task.person_ids], [str(self.manager.id)])
        # the requester cannot approve directly: the transition condition names the approver
        self.assertEqual(self.ok(self.post(self.agent, f"/api/v1/objects/ENT_ACCESS_REQUEST/{record['id']}/transitions", dict(action='APPROVE')), 409)['error']['code'], 'TRANSITION_CONDITION')
        self.ok(self.post(self.manager, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=run.row_version, task_id=str(task.id), decision='COMPLETE', values={'approved': True}, reason='승인')))
        self.assertEqual(self.state(record), 'APPROVED')
        self.ok(self.post(self.agent, f"/api/v1/objects/ENT_ACCESS_REQUEST/{record['id']}/transitions", dict(action='GRANT')))
        self.assertEqual(self.state(record), 'GRANTED')
        # a rejected request
        other = self.request(self.manager)
        run = ProcessRun.objects.get(object_id=other['id'])
        task = run.tasks.get(status='OPEN')
        self.ok(self.post(self.manager, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=run.row_version, task_id=str(task.id), decision='COMPLETE', values={'approved': False}, reason='반려')))
        self.assertEqual(self.state(other), 'REJECTED')

    def test_vulnerability_flow(self):
        self.install('VULN_REMEDIATION_APP'); self.install('VULN_REMEDIATION_FLOW')
        due = (timezone.localdate() + datetime.timedelta(days=5)).isoformat()
        values = dict(title='OpenSSL', target='WEB-01', severity='HIGH', due_date=due, owner=str(self.agent.id))
        self.ok(self.post(self.admin, '/api/v1/apps/SEC_VULN/records', dict(values=dict(values, state='FIXED'))), 409)
        record = self.ok(self.post(self.admin, '/api/v1/apps/SEC_VULN/records', dict(values=dict(values, state='OPEN'))), 201)
        fire = lambda actor, action: self.post(actor, f"/api/v1/objects/ENT_SEC_VULN/{record['id']}/transitions", dict(action=action))
        self.assertEqual(self.ok(fire(self.agent, 'ACCEPT'), 403)['error']['code'], 'TRANSITION_FORBIDDEN')
        self.ok(fire(self.agent, 'START')); self.ok(fire(self.agent, 'FIX'))
        self.assertEqual(EntityRecord.objects.get(id=record['id']).values['state'], 'FIXED')
        self.ok(fire(self.manager, 'REOPEN'))
        self.assertEqual(EntityRecord.objects.get(id=record['id']).values['state'], 'IN_PROGRESS')
