"""Workflow that drives the stages of a business record (ADR-065)."""
import uuid
from datetime import timedelta
from django.test import TestCase, override_settings
from django.utils import timezone
from .models import (EntityRecord, Membership, MetaStage, MetaStageAction, MetaStatusTransition, ObjectProcessBinding, Problem, ProcessDefinition,
                     ProcessRun, ProcessTask, RoleGrant, Ticket)
from .test_objects import NoCodeHelpers
from .tests import Fixtures
from . import process_engine as engine, services as s, stages
from .metadata import ensure

RECORD = lambda role: dict(kind='RECORD', ids=[role])


class StagedHelpers(NoCodeHelpers, Fixtures):
    key = 'PROBLEM'

    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')

    def get(self, person, path):
        self.client.force_login(person.user)
        return self.client.get(path)

    def node(self, key, stage, next='end', type='TASK', role='assignee', **extra):
        return dict(key=key, label=key, type=type, stage=stage, next=next, **({'selector': RECORD(role), 'mode': 'ANY'} if type == 'TASK' else {}), **extra)

    def graph(self, *nodes, end='CLOSE', **extra):
        return dict(staged=True, object_key=self.key, start='start', fields=[], nodes=[dict(key='start', label='시작', type='START', next=nodes[0]['key']), *nodes,
                    dict(key='end', label='종료', type='END', stage=end)], **extra)

    def standard(self):
        return self.graph(self.node('receive', 'RECEIVE', 'analyse', role='GROUP'), self.node('analyse', 'ANALYSE', 'solve'), self.node('solve', 'PROCESS'))

    def refused(self, graph, code, kind='WORKFLOW'):
        with self.assertRaises(s.BusinessError) as caught: engine.validate(self.admin, kind, graph)
        self.assertEqual(caught.exception.code, code, caught.exception.message)

    def publish(self, graph, kind='WORKFLOW'):
        value = self.ok(self.post(self.admin, '/api/v1/processes/save', dict(code='S_' + uuid.uuid4().hex[:10].upper(), kind=kind, name='단계 흐름', graph=graph, active=True, expected_version=0, reason='구성')))
        self.assertEqual(value['validation_errors'], [])
        self.ok(self.post(self.peer, f"/api/v1/processes/review/{value['id']}", dict(expected_version=value['version'], reason='검토')))
        self.ok(self.post(self.admin, f"/api/v1/processes/publish/{value['id']}", dict(expected_version=value['version'], reason='게시')))
        return ProcessDefinition.objects.get(id=value['id']).published

    def bind(self, version):
        return ObjectProcessBinding.objects.update_or_create(organization=self.org, object_key=self.key, defaults=dict(version=version, auto_start=True, active=True, updated_by=self.admin, reason='연결'))[0]

    def run_of(self, ident): return ProcessRun.objects.get(organization=self.org, object_key=self.key, object_id=ident)
    def open(self, run): return list(run.tasks.filter(status='OPEN').order_by('node_key').values_list('node_key', flat=True))

    def act(self, person, run, expected=200, decision='COMPLETE', task=None, **extra):
        run.refresh_from_db(); task = task or run.tasks.get(status='OPEN')
        result = self.ok(self.post(person, f'/api/v1/process-runs/act/{run.id}', dict(expected_version=run.row_version, task_id=str(task.id), decision=decision, **{'reason': '', **extra})), expected)
        run.refresh_from_db()
        return result


@override_settings(SECURE_SSL_REDIRECT=False)
class StagedProblemTests(StagedHelpers, TestCase):
    CAUSE = dict(root_cause='원인', workaround='우회')

    def problem(self):
        return Problem.objects.get(id=self.ok(self.post(self.agent, '/api/v1/problems', dict(title='반복 장애', description='분석 필요', group_id=str(self.group.id))), 201)['id'])

    def command(self, person, pr, action, expected=200, **extra):
        pr.refresh_from_db()
        return self.ok(self.post(person, f'/api/v1/problems/{pr.id}/actions', dict(action=action, expected_version=pr.row_version, **extra)), expected)

    def started(self, graph=None):
        self.bind(self.publish(graph or self.standard()))
        pr = self.problem()
        return pr, self.run_of(pr.id)

    def status(self, pr):
        pr.refresh_from_db()
        return pr.status

    def test_catalog_holds_the_stage_model(self):
        ensure(self.org)
        self.assertEqual([r['code'] for r in stages.stages(self.org, 'PROBLEM')], ['REGISTER', 'RECEIVE', 'ANALYSE', 'PROCESS', 'CLOSE'])
        self.assertTrue(MetaStage.objects.get(organization=self.org, object__key='PROBLEM', code='CLOSE').final)
        self.assertEqual(MetaStageAction.objects.get(organization=self.org, object__key='PROBLEM', key='CHANGE').target, 'CHANGE')
        inputs = {i['key']: i['required'] for i in MetaStatusTransition.objects.get(organization=self.org, object__key='PROBLEM', action='KNOWN_ERROR').inputs}
        self.assertEqual(inputs, {'root_cause': True, 'workaround': True, 'reason': False})

    def test_steps_move_the_record(self):
        pr, run = self.started()
        self.assertEqual(self.open(run), ['receive'])
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertEqual((self.status(pr), pr.assignee_id, self.open(run)), ('ANALYSIS', self.agent.id, ['analyse']))
        # a missing input keeps both the step and the status
        self.assertEqual(self.act(self.agent, run, 422)['error']['code'], 'REQUIRED_FIELD')
        self.assertEqual((self.status(pr), self.open(run)), ('ANALYSIS', ['analyse']))
        self.assertEqual(self.act(self.agent, run, 422, inputs={'resolution': 'x'})['error']['code'], 'INVALID_VALUES')
        self.act(self.agent, run, inputs=self.CAUSE)
        self.assertEqual((self.status(pr), pr.root_cause, run.inputs), ('KNOWN_ERROR', '원인', None))
        self.act(self.agent, run, inputs={'resolution': '교체'})
        self.assertEqual((self.status(pr), run.status), ('CLOSED', 'COMPLETED'))

    def test_added_steps_stay_in_their_stage_and_rejection_goes_back(self):
        line = self.publish({'stages': [dict(key='lead', label='검토', selector=dict(kind='USER', ids=[str(self.manager.id)]), mode='ALL')]}, 'APPROVAL')
        pr, run = self.started(self.graph(self.node('receive', 'RECEIVE', 'fork', role='GROUP'),
            dict(key='fork', label='병렬', type='PARALLEL', branches=['logs', 'network'], join='join'), self.node('logs', 'ANALYSE', 'join'), self.node('network', 'ANALYSE', 'join'),
            dict(key='join', label='합류', type='JOIN', next='review'), self.node('review', 'ANALYSE', 'solve', 'APPROVAL', version_id=str(line.id), reject='logs2'),
            self.node('logs2', 'ANALYSE', 'review'), self.node('solve', 'PROCESS')))
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertEqual(self.open(run), ['logs', 'network'])
        self.act(self.agent, run, task=run.tasks.get(node_key='logs')); self.assertEqual(self.status(pr), 'ANALYSIS')
        self.act(self.agent, run); self.assertEqual(self.open(run), ['review__lead'])
        self.act(self.manager, run, decision='REJECT', reason='보완'); self.assertEqual(self.open(run), ['logs2'])
        self.act(self.agent, run)
        self.act(self.manager, run, decision='APPROVE', inputs=self.CAUSE)
        self.assertEqual((self.status(pr), self.open(run)), ('KNOWN_ERROR', ['solve']))

    def test_direct_commands_respect_the_run(self):
        pr, run = self.started(self.graph(self.node('receive', 'RECEIVE', 'check', role='GROUP'), self.node('check', 'RECEIVE', 'analyse', role='GROUP'),
                                          self.node('analyse', 'ANALYSE', 'solve'), self.node('solve', 'PROCESS')))
        self.assertEqual(self.command(self.agent, pr, 'START', 409)['error']['code'], 'WORKFLOW_MANAGED')  # a step of the stage is still ahead
        self.assertNotIn('START', self.ok(self.get(self.agent, f'/api/v1/problems/{pr.id}'))['allowed_actions'])
        self.act(self.agent, run)
        # the button of the stage finishes its last step
        self.command(self.agent, pr, 'START', assignee_id=str(self.agent.id))
        run.refresh_from_db(); self.assertEqual((self.status(pr), self.open(run)), ('ANALYSIS', ['analyse']))
        self.assertEqual(run.tasks.get(node_key='check').status, 'COMPLETED')
        self.command(self.manager, pr, 'CANCEL', reason='중복')
        run.refresh_from_db(); self.assertEqual((run.status, self.open(run)), ('CANCELLED', []))

    def test_reopened_record_continues_the_same_run(self):
        pr, run = self.started()
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)}); self.act(self.agent, run, inputs=self.CAUSE); self.act(self.agent, run, inputs={'resolution': '교체'})
        self.command(self.agent, pr, 'REOPEN', reason='재발')
        run.refresh_from_db(); self.assertEqual((run.status, self.open(run)), ('ACTIVE', ['analyse']))

    def test_existing_record_starts_at_its_stage(self):
        pr = self.problem(); self.command(self.agent, pr, 'START', assignee_id=str(self.agent.id))
        self.bind(self.publish(self.standard()))
        self.ok(self.post(self.agent, f'/api/v1/objects/PROBLEM/{pr.id}/workflow', {}), 201)
        self.assertEqual(self.open(self.run_of(pr.id)), ['analyse'])

    def test_people_follow_the_record(self):
        second = self.peer
        RoleGrant.objects.create(organization=self.org, person=second, role='AGENT'); Membership.objects.create(organization=self.org, person=second, group=self.group)
        pr, run = self.started()
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        task = run.tasks.get(status='OPEN'); self.assertEqual(task.person_ids, [str(self.agent.id)])
        Problem.objects.filter(id=pr.id).update(assignee=second)
        stages.follow(self.agent, 'PROBLEM', pr.id)
        task.refresh_from_db(); self.assertEqual(task.person_ids, [str(second.id)])

    def test_worker_shows_a_refused_stage(self):
        pr, run = self.started(self.graph(self.node('receive', 'RECEIVE', 'wait', role='GROUP'), self.node('wait', 'ANALYSE', 'solve', 'WAIT', wait_seconds=60), self.node('solve', 'PROCESS')))
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        ProcessTask.objects.filter(run=run, status='OPEN').update(due_at=timezone.now() - timedelta(minutes=1))
        for _ in range(2): self.assertEqual(engine.process_waits(), 0)
        run.refresh_from_db()
        self.assertEqual((run.status, run.block_reason, self.open(run), self.status(pr)), ('BLOCKED', 'STAGE:REQUIRED_FIELD', ['wait'], 'ANALYSIS'))
        self.assertEqual(run.events.filter(action='STAGE_BLOCKED').count(), 1)

    def test_validation(self):
        n = self.node
        self.refused(self.graph(n('a', 'RECEIVE', 'b'), n('b', 'PROCESS')), 'NO_TRANSITION')       # analysis skipped
        self.refused(self.graph(n('a', 'NOPE')), 'INVALID_STAGE')
        self.refused(self.graph(n('a', 'CLOSE')), 'INVALID_STAGE')                                  # a final stage only ends
        self.refused(self.graph(n('a', 'RECEIVE', 'b'), n('b', 'ANALYSE', 'c'), n('c', 'PROCESS'), end='PROCESS'), 'INVALID_STAGE')
        self.refused(self.graph(n('a', 'RECEIVE', role='custodian')), 'INVALID_SELECTOR')
        fork = dict(key='fork', label='병렬', type='PARALLEL', branches=['b', 'c'], join='join')
        self.refused(self.graph(n('a', 'RECEIVE', 'fork'), fork, n('b', 'ANALYSE', 'd'), n('d', 'PROCESS', 'join'), n('c', 'ANALYSE', 'join'),
                                dict(key='join', label='합류', type='JOIN', next='e'), n('e', 'PROCESS')), 'STAGE_IN_PARALLEL')
        action = dict(key='x', label='상태', type='ACTION', action='CHANGE_OBJECT_STATUS', status_action='START', inputs={}, next='end')
        self.refused(self.graph(n('a', 'RECEIVE', 'x'), action, end='CANCELLED'), 'INVALID_ACTION')
        self.refused({**self.standard(), 'object_key': ''}, 'INVALID_GRAPH')
        engine.validate(self.admin, 'WORKFLOW', self.graph(n('a', 'RECEIVE'), end='CANCELLED'))     # may end stopped
        ensure(self.org); MetaStatusTransition.objects.filter(organization=self.org, object__key='PROBLEM', action='RESOLVE').update(active=False)
        self.refused(self.standard(), 'NO_TRANSITION')


@override_settings(SECURE_SSL_REDIRECT=False)
class StagedCustomObjectTests(StagedHelpers, TestCase):
    """The same engine moves an object the operator made, without any code for it."""
    key = 'ENT_ACCESS_REQUEST'

    def setUp(self):
        self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code='ACCESS_REQUEST_APP', expected_version=0, reason='설치')))
        from .models import MetaObject
        version = MetaObject.objects.get(organization=self.org, key=self.key).row_version
        self.ok(self.post(self.admin, f'/api/v1/metadata/objects/{self.key}/status-attribute', dict(status_attribute='state', expected_version=version, reason='상태')))
        for action, sources, to in (('APPROVE', ['REQUESTED'], 'APPROVED'), ('REJECT', ['REQUESTED'], 'REJECTED'), ('GRANT', ['APPROVED'], 'GRANTED')):
            self.ok(self.post(self.admin, f'/api/v1/metadata/objects/{self.key}/transitions/{action}', dict(from_values=sources, to_value=to, label=action, label_override='', roles=[], active=True, expected_version=0, reason='전이')))

    def test_custom_record_is_driven(self):
        line = self.publish({'stages': [dict(key='lead', label='승인', selector=RECORD('approver'), mode='ALL')]}, 'APPROVAL')
        graph = self.graph(self.node('approve', 'REQUESTED', 'grant', 'APPROVAL', version_id=str(line.id), reject='refused'), self.node('grant', 'APPROVED', role='approver'), end='GRANTED')
        graph['nodes'].append(dict(key='refused', label='반려', type='END', stage='REJECTED'))
        self.bind(self.publish(graph))
        def create():
            return self.ok(self.post(self.agent, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(target_system='ERP', account='a', access_level='READ', justification='업무',
                           valid_until='2030-01-01', approver=str(self.manager.id), state='REQUESTED'))), 201)['id']
        state = lambda ident: EntityRecord.objects.get(id=ident).values['state']
        first = create(); run = self.run_of(first)
        self.assertEqual(self.ok(self.post(self.agent, f'/api/v1/objects/{self.key}/{first}/transitions', dict(action='APPROVE')), 409)['error']['code'], 'WORKFLOW_MANAGED')
        self.act(self.manager, run, decision='APPROVE'); self.assertEqual((state(first), self.open(run)), ('APPROVED', ['grant']))
        self.act(self.manager, run); self.assertEqual((state(first), run.status), ('GRANTED', 'COMPLETED'))
        second = create(); run = self.run_of(second)
        self.act(self.manager, run, decision='REJECT', reason='불필요'); self.assertEqual((state(second), run.status), ('REJECTED', 'COMPLETED'))


@override_settings(SECURE_SSL_REDIRECT=False)
class StageDesignerTests(StagedHelpers, TestCase):
    def test_default_graph_is_valid_for_every_offered_object(self):
        offered = {o['key']: o['graph'] for o in stages.drivable(self.org)}
        self.assertLessEqual({'INCIDENT', 'PROBLEM'}, set(offered))
        for key, graph in offered.items():
            with self.subTest(key): engine.validate(self.admin, 'WORKFLOW', graph)
        self.assertEqual([n.get('stage') for n in offered['PROBLEM']['nodes']], [None, 'RECEIVE', 'ANALYSE', 'PROCESS', 'CLOSE'])

    def test_condition_reads_the_record_as_it_is_now(self):
        fields = [dict(key='priority', label='우선순위', type='integer', required=False)]
        graph = self.graph(self.node('receive', 'RECEIVE', 'urgent', role='GROUP'),
                           dict(key='urgent', label='긴급', type='CONDITION', condition=dict(field='priority', op='eq', value=1), true='war', false='analyse'),
                           self.node('war', 'ANALYSE', 'analyse'), self.node('analyse', 'ANALYSE', 'solve'), self.node('solve', 'PROCESS'))
        self.bind(self.publish({**graph, 'fields': fields}))
        pr = Problem.objects.get(id=self.ok(self.post(self.agent, '/api/v1/problems', dict(title='반복', description='분석', group_id=str(self.group.id))), 201)['id'])
        Problem.objects.filter(id=pr.id).update(priority=1)
        run = self.run_of(pr.id); self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertEqual(self.open(run), ['war'])

    def test_screens(self):
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/workflows/new'), 'process-drivable')
        version = self.publish(self.standard())
        page = self.client.get(f'/console/workflows/{version.definition_id}')
        self.assertContains(page, 'process-stage-flow'); self.assertContains(page, '병렬 구간 추가')
        self.bind(version)
        pr = self.ok(self.post(self.agent, '/api/v1/problems', dict(title='반복', description='분석', group_id=str(self.group.id))), 201)
        run = self.run_of(pr['id']); self.client.force_login(self.agent.user)
        self.assertContains(self.client.get(f'/processes/{run.id}'), 'data-stage-input="assignee_id"')
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertContains(self.client.get(f'/processes/{run.id}'), 'data-stage-input="root_cause"')


@override_settings(SECURE_SSL_REDIRECT=False)
class StagedIncidentTests(StagedHelpers, TestCase):
    key = 'INCIDENT'

    def standard(self, **extra):
        return self.graph(self.node('receive', 'RECEIVE', 'handle', role='GROUP'), self.node('handle', 'PROCESS', **extra))

    def transition(self, person, ident, action, expected=200, **extra):
        version = Ticket.objects.get(id=ident).row_version
        return self.ok(self.post(person, f'/api/v1/incidents/{ident}/transitions', dict(action=action, expected_version=version, **extra)), expected)

    def switch(self, mode, **extra):
        return self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow-switch', dict(mode=mode, reason='전환', **extra)))

    def test_buttons_steps_pause_and_reopen(self):
        self.bind(self.publish(self.standard()))
        t = self.incident(); run = self.run_of(t.id)
        # the workflow gives the group its first step although the triage queue is the service manager's
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        t.refresh_from_db(); self.assertEqual((t.status, t.assignee_id, self.open(run)), ('IN_PROGRESS', self.agent.id, ['handle']))
        self.transition(self.agent, t.id, 'WAIT', reason='부품'); self.assertEqual(self.open(run), ['handle'])
        self.assertEqual(self.act(self.agent, run, 409, inputs={'resolution': '교체'})['error']['code'], 'NO_TRANSITION')
        self.transition(self.agent, t.id, 'RESUME')
        self.transition(self.agent, t.id, 'RESOLVE', resolution='교체')
        run.refresh_from_db(); self.assertEqual(run.status, 'COMPLETED')
        self.transition(self.employee, t.id, 'REOPEN', reason='재발')
        run.refresh_from_db(); self.assertEqual((run.status, self.open(run)), ('ACTIVE', ['handle']))

    def test_a_person_outside_of_the_group_completes_an_assigned_step(self):
        outside = dict(kind='USER', ids=[str(self.peer.id)])
        graph = self.graph(self.node('receive', 'RECEIVE', 'handle', role='GROUP'), {**self.node('handle', 'PROCESS'), 'selector': outside})
        self.bind(self.publish(graph))
        t = self.incident(); run = self.run_of(t.id)
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertEqual(self.transition(self.agent, t.id, 'RESOLVE', 409, resolution='x')['error']['code'], 'WORKFLOW_MANAGED')
        self.act(self.peer, run, inputs={'resolution': '교체'})
        t.refresh_from_db(); self.assertEqual((t.status, run.status), ('CLOSED', 'COMPLETED'))

    def test_record_screen_shows_open_steps(self):
        graph = self.graph(self.node('receive', 'RECEIVE', 'log', role='GROUP'), self.node('log', 'PROCESS', 'handle', complete_label='로그 확인 완료'), self.node('handle', 'PROCESS'))
        self.bind(self.publish(graph))
        t = self.incident(); run = self.run_of(t.id); self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.assertContains(self.get(self.agent, f'/work/incidents/{t.id}'), '로그 확인 완료')
        self.act(self.agent, run)
        page = self.get(self.agent, f'/work/incidents/{t.id}')
        self.assertContains(page, 'open-steps'); self.assertNotContains(page, 'data-kind="flow-act"')  # the stage button finishes this one

    def test_switching_open_records_over_and_back(self):
        new, working = self.incident(), self.incident()
        self.transition(self.manager, working.id, 'START', assignee_id=str(self.agent.id))
        self.assertEqual(self.ok(self.post(self.admin, '/api/v1/object-config/INCIDENT/workflow-switch', dict(mode='START', reason='전환')), 409)['error']['code'], 'BINDING_REQUIRED')
        self.bind(self.publish(self.standard()))
        self.assertEqual(stages.switch_state(self.org, 'INCIDENT')['waiting'], 2)
        self.assertEqual(self.switch('START'), dict(done=2, failed=[], next=None))
        self.assertEqual((self.open(self.run_of(new.id)), self.open(self.run_of(working.id))), (['receive'], ['handle']))
        self.assertEqual(self.run_of(new.id).started_by_id, self.employee.id)
        self.assertContains(self.get(self.admin, '/console/objects/INCIDENT'), 'workflow-switch')
        self.assertEqual(self.switch('STOP')['done'], 2)
        self.transition(self.agent, working.id, 'RESOLVE', resolution='교체')
        self.assertEqual(self.run_of(working.id).status, 'CANCELLED')
        self.ok(self.post(self.agent, '/api/v1/object-config/INCIDENT/workflow-switch', dict(mode='STOP', reason='x')), 403)
