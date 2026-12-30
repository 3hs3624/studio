"""Workflow drawn as cards: how far a run and a record without one have come (ADR-103)."""
from django.test import TestCase

from . import stages
from .models import ProcessRun
from .test_workflow_stages import StagedIncidentTests, StagedProblemTests, StagedRequestTests
from .workflow_diagram import for_record, for_run, progress


def only(base):
    """The helpers of a test class without running its tests again."""
    return type(base.__name__ + 'Base', (base,), {name: None for name in dir(base) if name.startswith('test_')})


class ProblemDiagramTests(only(StagedProblemTests)):
    def states(self, run):
        return progress(ProcessRun.objects.get(id=run.id))

    def test_branches_join_and_the_way_back(self):
        graph = self.graph(self.node('receive', 'RECEIVE', 'fork', role='GROUP'),
            dict(key='fork', label='병렬', type='PARALLEL', branches=['logs', 'network'], join='join'), self.node('logs', 'ANALYSE', 'join'), self.node('network', 'ANALYSE', 'join'),
            dict(key='join', label='합류', type='JOIN', next='review'),
            dict(self.node('review', 'ANALYSE', 'solve', 'APPROVAL', reject='logs2'), selector=dict(kind='USER', ids=[str(self.manager.id)]), mode='ALL'),
            self.node('logs2', 'ANALYSE', 'review'), self.node('solve', 'PROCESS'))
        pr, run = self.started(graph)
        self.assertEqual(self.states(run), dict(start='done', receive='now', fork='todo', logs='todo', network='todo', join='todo', review='todo', logs2='todo', solve='todo', end='todo'))
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        self.act(self.agent, run, task=run.tasks.get(node_key='logs'))
        now = self.states(run)
        self.assertEqual([now[k] for k in ('fork', 'logs', 'network', 'join', 'review')], ['done', 'done', 'now', 'todo', 'todo'])
        self.act(self.agent, run)
        self.assertEqual([self.states(run)[k] for k in ('network', 'join', 'review')], ['done', 'done', 'now'])
        self.act(self.manager, run, decision='REJECT', reason='보완')
        now = self.states(run)
        self.assertEqual([now[k] for k in ('join', 'logs2', 'solve')], ['done', 'now', 'todo'])
        self.act(self.agent, run); self.act(self.manager, run, decision='APPROVE', inputs=self.CAUSE)
        self.act(self.agent, run, inputs={'resolution': '교체'})
        self.assertEqual(set(self.states(run).values()), {'done'})
        model = for_run(ProcessRun.objects.get(id=run.id))
        self.assertEqual({'from': 'review', 'to': 'logs2', 'kind': 'reject'} in model['edges'], True)
        self.assertEqual([lane['id'] for lane in model['lanes']][:4], ['RECEIVE', 'ANALYSE', 'PROCESS', 'CLOSE'])
        card = next(n for n in model['nodes'] if n['key'] == 'review')
        self.assertEqual((card['sub'], card['badge']), (f'결재 · {self.manager.display_name}', dict(text='완료', tone='good')))
        from .templatetags.desk_tags import local_time
        decided = run.events.filter(action='APPROVE', node_key='review').latest('created_at')
        self.assertEqual(card['when'], local_time(decided.created_at))

    def test_the_other_way_of_a_condition_is_passed_by(self):
        graph = self.graph(self.node('receive', 'RECEIVE', 'big', role='GROUP'), dict(key='big', label='큰 문제', type='CONDITION', condition=dict(field='size', op='eq', value='L'), true='extra', false='analyse'),
                           self.node('extra', 'ANALYSE', 'analyse'), self.node('analyse', 'ANALYSE', 'solve'), self.node('solve', 'PROCESS'))
        graph['fields'] = [dict(key='size', label='규모', type='text', required=False)]
        pr, run = self.started(graph)
        self.assertEqual(self.states(run)['extra'], 'todo')
        self.act(self.agent, run, inputs={'assignee_id': str(self.agent.id)})
        now = self.states(run)
        self.assertEqual([now[k] for k in ('big', 'extra', 'analyse')], ['done', 'skip', 'now'])


class IncidentDiagramTests(only(StagedIncidentTests)):
    def test_a_record_handed_to_the_workflow_on_the_way(self):
        t = self.incident()
        self.transition(self.manager, t.id, 'START', assignee_id=str(self.agent.id))
        self.bind(self.publish(self.standard()))
        self.assertEqual(self.switch('START')['done'], 1)
        self.assertEqual(progress(self.run_of(t.id)), dict(start='before', receive='before', handle='now', end='todo'))
        self.assertEqual({n['key']: n['state'] for n in for_run(self.run_of(t.id))['nodes']}['receive'], 'skip')

    def test_the_record_screen_carries_the_diagram(self):
        t = self.incident()
        page = self.get(self.manager, f'/work/incidents/{t.id}')
        self.assertContains(page, 'data-workflow-diagram'); self.assertContains(page, 'workflow-diagram.js')
        model = for_record('INCIDENT', t, [dict(code='REGISTER', label='등록', state='done', who='완료 · 김'), dict(code='RECEIVE', label='접수', state='current', hold='보류'), dict(code='CLOSE', label='종료', state='todo')])
        self.assertEqual([(n['type'], n['state'], n['sub']) for n in model['nodes']], [('START', 'done', '김'), ('TASK', 'now', ''), ('END', 'todo', '')])
        self.assertEqual([n['badge']['text'] for n in model['nodes']], ['완료', '진행 중', '예정'])  # U-15: words, not only colours
        self.assertEqual((model['nodes'][1]['mark'], model['lanes']), (dict(text='보류', tone='warn'), []))
        self.bind(self.publish(self.standard()))
        run = self.run_of(self.incident().id)
        self.assertContains(self.get(self.agent, f'/processes/{run.id}'), 'data-workflow-diagram')


class ChangeDiagramTests(TestCase):
    """U-15: a change sent back by [승인 반려], with the people, times and deadlines of its history."""
    def test_words_times_and_the_deadline(self):
        from datetime import timedelta
        from django.utils import timezone
        from .models import ChangeHistory, ChangeRequest, Group, Organization, Person
        from .service_desk import steps_section
        from .templatetags.desk_tags import local_time
        from .test_policies import in_force
        from django.contrib.auth.models import User
        org = Organization.objects.create(name='Diagram')
        p = Person.objects.create(user=User.objects.create_user('d'), organization=org, display_name='담당')
        change = ChangeRequest.objects.create(organization=org, number='CHG-D', title='교체', description='x', status='APPROVAL', requested_by=p, assignee=p, group=Group.objects.create(organization=org, name='G', code='G'))
        def went(*line):
            for old, new in line: ChangeHistory.objects.create(organization=org, object_key='CHANGE', object_id=change.id, from_status=old, to_status=new, actor=p)
        def cards(): return {n['key']: n for n in steps_section('CHANGE')(p, change, {})['diagram']['nodes']}
        went(('', 'DRAFT'), ('DRAFT', 'ASSESSMENT'), ('ASSESSMENT', 'APPROVAL'))
        self.assertEqual(cards()['APPROVE']['when'], '')  # no deadline is set
        in_force(org, p, 'approval.deadline', timezone.now() - timedelta(days=1), days=2, cab_days=3, remind_days=1, return_late='ON')
        from .record_deadlines import due_of
        self.assertEqual(cards()['APPROVE']['when'], '기한 ' + local_time(due_of('CHANGE', change)))
        change.status = 'ASSESSMENT'; change.save(); went(('APPROVAL', 'ASSESSMENT'))
        now = cards()
        self.assertEqual([now[k]['badge']['text'] for k in ('REGISTER', 'RECEIVE', 'PLAN', 'PROCESS', 'CLOSE')], ['완료', '완료', '진행 중', '예정', '예정'])
        received = ChangeHistory.objects.get(object_id=change.id, from_status='DRAFT')
        self.assertEqual((now['RECEIVE']['sub'], now['RECEIVE']['when']), ('담당', local_time(received.created_at)))
        in_force(org, p, 'screen.progress', use='OFF')
        self.assertIsNone(steps_section('CHANGE')(p, change, {})['diagram'])


class RequestDiagramTests(only(StagedRequestTests)):
    def test_every_offered_first_draft_can_be_shown(self):
        self.bind(self.publish(self.default()))
        t = self.request(self.service()); run = self.run_of(t.id)
        now = {n['label']: n['state'] for n in for_run(run)['nodes']}
        self.assertEqual((now['시작'], now['요청승인'], now['처리']), ('done', 'now', 'todo'))
        self.command(self.manager, t, 'decision', decision='REJECT', reason='불가')
        self.assertEqual(self.states_of(run)['처리'], 'skip')

    def states_of(self, run):
        return {n['label']: n['state'] for n in for_run(ProcessRun.objects.get(id=run.id))['nodes']}


del StagedIncidentTests, StagedProblemTests, StagedRequestTests  # their own module runs them
