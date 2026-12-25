"""PR-6d (ADR-027): Jenkins / GitHub Actions deployment pipelines started from change work orders."""
import json
import time
import uuid
from datetime import timedelta
from unittest import mock

from django.test import TestCase, override_settings

from django.utils import timezone
from . import pipelines as pl
from . import test_change_work as tcw
from .integrations.transport import TransportError, unseal
from .models import AuditEvent, ChangeRequest, IntegrationNetworkPolicy, PipelineConnector, PipelineRun
from .tests import Fixtures

SECRET = 'pipeline-callback-secret-1'
OK = (201, b'', 'text/plain')


@override_settings(SECURE_SSL_REDIRECT=False)
class PipelineTests(Fixtures, TestCase):
    setUpTestData = tcw.ChangeWorkTests.__dict__['setUpTestData']
    call, new_change, act, fresh, scheduled, order, work = (tcw.ChangeWorkTests.__dict__[k] for k in
                                                           ('call', 'new_change', 'act', 'fresh', 'scheduled', 'order', 'work'))

    def setUp(self):
        IntegrationNetworkPolicy.objects.create(organization=self.org, allowed_hosts=['ci.example.test', 'api.github.com'], updated_by=self.admin)

    def register(self, kind='JENKINS', expected=201, **extra):
        data = {'code': kind, 'name': f'{kind} 배포', 'kind': kind, 'token': 'token-value-123', 'secret': SECRET, 'active': True, 'expected_version': 0,
                'url': 'https://ci.example.test/job/deploy/' if kind == 'JENKINS' else 'https://api.github.com/repos/acme/app/actions/workflows/deploy.yml/dispatches',
                **({'user': 'studio'} if kind == 'JENKINS' else {'ref': 'main'}), **extra}
        return self.call(self.admin, '/api/v1/pipelines', data, expected)

    def implementing_work(self):
        c = self.scheduled()
        w = self.order(c, assignee_ids=[str(self.agent.id)])['work_orders'][0]
        w = self.work(self.agent, w, 'START')  # the first work order starts the work of the change
        return self.fresh(c), w

    def start_run(self, w, pipeline, expected=201, person=None):
        return self.call(person or self.agent, f'/api/v1/work-orders/{w["id"]}/pipeline-runs', {'pipeline_id': pipeline['id'], 'expected_version': w['version']}, expected)

    def deliver(self, response=OK):
        with mock.patch('desk.integrations.transport.request', return_value=response) as post:
            pl.run_due()
        return post

    def studio_event(self, c, payload, secret=SECRET, expected=200):
        body = json.dumps(payload).encode(); stamp = str(int(time.time()))
        self.client.logout()
        r = self.client.post(f'/api/pipeline/{c["id"]}/event', data=body, content_type='application/json',
                             HTTP_X_STUDIO_TIMESTAMP=stamp, HTTP_X_STUDIO_SIGNATURE=pl.sign(secret, stamp, body))
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    def github_event(self, c, payload, event='workflow_run', secret=SECRET, expected=200):
        body = json.dumps(payload).encode()
        self.client.logout()
        r = self.client.post(f'/api/pipeline/{c["id"]}/event', data=body, content_type='application/json',
                             HTTP_X_GITHUB_EVENT=event, HTTP_X_HUB_SIGNATURE_256=pl.github_signature(secret, body))
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    def test_registration_is_admin_only_and_credentials_are_sealed(self):
        self.call(self.agent, '/api/v1/pipelines', {'code': 'X', 'expected_version': 0}, 403)
        jenkins = self.register()
        self.assertNotIn('token', jenkins); self.assertNotIn('secret', jenkins)
        stored = unseal(PipelineConnector.objects.get(id=jenkins['id']).encrypted_credentials)
        self.assertEqual(stored, {'user': 'studio', 'token': 'token-value-123', 'secret': SECRET})
        self.register(expected=409)  # duplicate code
        self.register('GITHUB', 422, ref='')  # GitHub needs a branch
        self.register('GITHUB', 422, code='GH2', url='https://api.github.com/repos/acme/app/issues')
        self.register('GITHUB', 422, code='GH3', url='https://evil.example.test/repos/a/b/actions/workflows/x/dispatches')  # host not allowed
        # update keeps credentials that are not re-entered
        updated = self.call(self.admin, f'/api/v1/pipelines/{jenkins["id"]}', {'name': '운영 배포', 'url': jenkins['url'], 'active': True, 'token': '',
                                                                               'expected_version': jenkins['version']})
        self.assertEqual(updated['name'], '운영 배포')
        self.assertEqual(unseal(PipelineConnector.objects.get(id=jenkins['id']).encrypted_credentials)['token'], 'token-value-123')
        listed = self.call(self.admin, '/api/v1/pipelines', method='get')
        self.assertEqual([p['code'] for p in listed['items']], ['JENKINS'])
        self.assertNotIn('token-value-123', json.dumps(listed))
        page = self.call(self.admin, '/console/integrations', method='get')
        self.assertContains(page, f'/api/pipeline/{jenkins["id"]}/event')

    def test_jenkins_run_from_work_order_and_signed_status(self):
        jenkins = self.register()
        c, w = self.implementing_work()
        self.call(self.other_agent, f'/api/v1/work-orders/{w["id"]}/pipeline-runs', {'pipeline_id': jenkins['id'], 'expected_version': w['version']}, 409)  # not their work order
        run = self.start_run(w, jenkins)
        self.assertEqual(run['status'], 'QUEUED')
        self.start_run(w, jenkins, 409)  # one active run per pipeline and work order
        post = self.deliver()
        url, headers, body = post.call_args[0][2], post.call_args[0][3], post.call_args[0][4]
        self.assertEqual(url, 'https://ci.example.test/job/deploy/buildWithParameters')
        self.assertTrue(headers['Authorization'].startswith('Basic '))
        self.assertIn(f'STUDIO_RUN={run["id"]}'.encode(), body); self.assertIn(c['number'].encode(), body)
        self.assertEqual(PipelineRun.objects.get().status, 'TRIGGERED')
        self.studio_event(jenkins, {'run': run['id'], 'status': 'SUCCESS'}, secret='wrong-secret-wrong-secret', expected=401)
        self.studio_event(jenkins, {'run': run['id'], 'status': 'STARTED', 'url': 'https://ci.example.test/job/deploy/7/'})
        out = self.studio_event(jenkins, {'run': run['id'], 'status': 'SUCCESS'})
        self.assertEqual(out['status'], 'SUCCESS')
        r = PipelineRun.objects.get()
        self.assertEqual((r.status, r.external_url), ('SUCCESS', 'https://ci.example.test/job/deploy/7/')); self.assertIsNotNone(r.finished_at)
        self.assertTrue(self.studio_event(jenkins, {'run': run['id'], 'status': 'FAILURE'})['duplicate'])  # final stays final
        self.assertEqual(PipelineRun.objects.get().status, 'SUCCESS')
        self.assertTrue(AuditEvent.objects.filter(action='PIPELINE_RUN_FINISHED', entity_id=r.id).exists())
        # the work order is not completed by the pipeline; the screen shows the run and the command
        self.assertEqual(self.call(self.agent, f'/api/v1/work-orders/{w["id"]}', method='get')['status'], 'IN_PROGRESS')
        page = self.call(self.agent, f'/work/change-tasks/{w["id"]}', method='get')
        self.assertContains(page, '배포 실행'); self.assertContains(page, 'https://ci.example.test/job/deploy/7/'); self.assertContains(page, '배포 파이프라인 실행')

    def test_github_dispatch_workflow_run_webhook_and_retry(self):
        gh = self.register('GITHUB')
        c, w = self.implementing_work()
        run = self.start_run(w, gh)
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('HTTP_ERROR', 503, True)):
            pl.run_due()
        r = PipelineRun.objects.get()
        self.assertEqual((r.status, r.attempts, r.last_error), ('QUEUED', 1, 'HTTP_ERROR_503'))
        self.assertEqual(self.deliver().call_count, 0)  # backing off
        PipelineRun.objects.update(next_attempt_at=None)
        post = self.deliver((204, b'', ''))
        headers, body = post.call_args[0][3], json.loads(post.call_args[0][4])
        self.assertEqual(headers['Authorization'], 'Bearer token-value-123')
        self.assertEqual(body, {'ref': 'main', 'inputs': {'studio_run': run['id'], 'studio_change': c['number'], 'studio_work_order': w['number']}})
        self.github_event(gh, {'zen': 'hi'}, event='ping', expected=202)
        self.github_event(gh, {'workflow_run': {}}, secret='wrong-secret-wrong-secret', expected=401)
        self.github_event(gh, {'workflow_run': {'status': 'in_progress', 'display_title': 'no id'}}, expected=404)
        wr = {'display_title': f'studio {run["id"]}', 'html_url': 'https://github.com/acme/app/actions/runs/9'}
        self.github_event(gh, {'action': 'in_progress', 'workflow_run': {**wr, 'status': 'in_progress'}})
        self.assertEqual(PipelineRun.objects.get().status, 'RUNNING')
        self.github_event(gh, {'action': 'completed', 'workflow_run': {**wr, 'status': 'completed', 'conclusion': 'failure'}})
        r = PipelineRun.objects.get()
        self.assertEqual((r.status, r.external_url), ('FAILURE', 'https://github.com/acme/app/actions/runs/9'))
        # a callback signed for another pipeline cannot touch this run
        other = self.register(code='JENKINS2')
        self.studio_event(other, {'run': run['id'], 'status': 'SUCCESS'}, expected=404)

    def test_run_requires_implementing_change_and_fails_permanently(self):
        jenkins = self.register()
        c = self.scheduled()
        ChangeRequest.objects.filter(id=c['id']).update(planned_start=timezone.now() + timedelta(hours=1))
        w = self.order(c, assignee_ids=[str(self.agent.id)])['work_orders'][0]
        w = self.work(self.agent, w, 'START')  # preparation before the approved start time
        self.start_run(w, jenkins, 409)
        ChangeRequest.objects.filter(id=c['id']).update(planned_start=timezone.now())
        self.start_run(w, jenkins)
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('HTTP_ERROR', 401, False)):
            pl.run_due()
        r = PipelineRun.objects.get()
        self.assertEqual((r.status, r.last_error), ('ERROR', 'HTTP_ERROR_401'))
        self.start_run(w, jenkins)  # a failed request can be retried by a new run

    def test_ambiguous_failure_is_not_resent_and_cancelled_work_is_not_deployed(self):
        jenkins = self.register()
        c, w = self.implementing_work()
        run = self.start_run(w, jenkins)
        with mock.patch('desk.integrations.transport.request', side_effect=TransportError('CONNECTION_FAILED', None, True)):
            pl.run_due()
        r = PipelineRun.objects.get()
        self.assertEqual((r.status, r.attempts, r.next_attempt_at), ('UNKNOWN', 1, None))
        self.assertEqual(self.deliver().call_count, 0)  # never resent automatically
        self.studio_event(jenkins, {'run': run['id'], 'status': 'SUCCESS'})  # the pipeline still reports the outcome
        self.assertEqual(PipelineRun.objects.get().status, 'SUCCESS')
        # a run queued before its work order is given back is dropped by the worker
        queued = self.start_run(self.call(self.agent, f'/api/v1/work-orders/{w["id"]}', method='get'), jenkins)
        self.work(self.agent, self.call(self.agent, f'/api/v1/work-orders/{w["id"]}', method='get'), 'GIVE_BACK', reason='작업 중단')
        self.assertEqual(self.deliver().call_count, 0)
        r = PipelineRun.objects.get(id=queued['id'])
        self.assertEqual((r.status, r.last_error), ('CANCELLED', 'WORK_NOT_RUNNABLE'))
