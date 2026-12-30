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
        self.assertEqual((model['nodes'][1]['badge'], model['lanes']), (dict(text='보류', tone='warn'), []))
        self.bind(self.publish(self.standard()))
        run = self.run_of(self.incident().id)
        self.assertContains(self.get(self.agent, f'/processes/{run.id}'), 'data-workflow-diagram')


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
