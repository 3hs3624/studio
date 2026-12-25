"""Stage actions (ADR-063): workflow stage properties, roles, Y/N answers, required actions, knowledge buttons, work orders."""
import json
import uuid

from django.test import TestCase, override_settings

from . import itsm_flow, stage_actions as sa, test_itsm_flow as tf
from .models import (AuditEvent, KnowledgeArticle, KnowledgeLink, Membership, ProcessDefinition, RecommendationFeedback, RecordDecision, RoleGrant, Ticket)
from .test_catalog import CatalogFixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class StageActionTests(CatalogFixtures, TestCase):
    setUpTestData = tf.ItsmFlowTests.__dict__['setUpTestData']
    call, itsm, incident = tf.ItsmFlowTests.call, tf.ItsmFlowTests.itsm, tf.ItsmFlowTests.incident
    request_in_progress, started_incident, fresh = tf.ItsmFlowTests.request_in_progress, tf.ItsmFlowTests.started_incident, tf.ItsmFlowTests.fresh

    def post(self, person, path, data, expected=200, method='post'):
        self.client.force_login(person.user)
        r = getattr(self.client, method)(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def commands(self, person, key, ident):
        from .app_runtime import detail_page
        return {c['key']: c for c in detail_page(person, key, ident, {})['commands']}

    def assigned(self):
        t = self.incident()
        return self.itsm(self.manager, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id), assignee_id=str(self.agent.id))

    def teammate(self, manager=None):
        """other_agent joins the owning group (as its manager when asked)."""
        Membership.objects.update_or_create(organization=self.org, group=self.group, person=self.other_agent, defaults={'manager': manager})

    def test_default_stages(self):
        c = {k: sa.configured(self.org, k) for k in sa.SPEC}
        self.assertEqual(c['INCIDENT']['ASSIGN'], ['IN_PROGRESS', 'PENDING'])  # 처리; the receiving stage has [접수]
        self.assertEqual(c['INCIDENT']['CHANGE'], ['IN_PROGRESS', 'PENDING'])
        self.assertEqual(c['INCIDENT']['PROBLEM'], ['IN_PROGRESS', 'PENDING'])
        self.assertEqual(c['SERVICE_REQUEST']['INCIDENT'], ['APPROVED', 'IN_PROGRESS', 'PENDING'])
        self.assertEqual(c['SERVICE_REQUEST']['CHANGE'], ['IN_PROGRESS', 'PENDING'])
        for key, actions in sa.SPEC.items():
            for action, (possible, default) in actions.items():
                self.assertLessEqual(set(default), set(possible))
                if action in ('ASSIGN', *sa.TRANSFERS) and (key, action) not in (('INCIDENT', 'PROBLEM'), ('CHANGE', 'INCIDENT'), ('RELEASE', 'INCIDENT')): self.assertFalse({'CLOSED', 'CANCELLED', 'REJECTED', 'FULFILLED'} & set(possible))

    def test_buttons_follow_the_stage(self):
        t = self.assigned()
        self.assertEqual({k for k in self.commands(self.agent, 'INCIDENT', t['id']) if k.startswith(('itsm_', 'kb_', 'broad'))}, {'itsm_dispatch', 'kb_search', 'broadcast'})
        t = self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertLessEqual({'itsm_assign', 'itsm_transfer_change', 'itsm_transfer_problem', 'kb_search', 'broadcast'}, set(self.commands(self.agent, 'INCIDENT', t['id'])))
        t = self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': '재기동', 'expected_version': t['version']}, uuid.UUID(t['id']))
        shown = set(self.commands(self.agent, 'INCIDENT', t['id']))
        self.assertIn('kb_register', shown)
        self.assertFalse({'itsm_assign', 'itsm_dispatch', 'itsm_transfer_change', 'itsm_transfer_problem', 'kb_search', 'broadcast'} & shown)
        # the server refuses what the screen hides, on both assign endpoints
        other = dict(group_id=str(self.other_group.id), assignee_id=str(self.other_agent.id))
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', t, expected='INVALID_STATE', reason='x', **other)
        self.call(self.manager, 'assign', {**other, 'expected_version': t['version']}, uuid.UUID(t['id']), 'INVALID_STATE')
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_STATE', to='CHANGE', group_id=str(self.group.id), reason='x')

    def test_only_the_assignee_or_the_group_manager(self):
        self.teammate()
        t = self.started_incident()
        ident, move = uuid.UUID(t['id']), dict(group_id=str(self.group.id), assignee_id=str(self.other_agent.id))
        self.assertFalse({'itsm_assign', 'itsm_transfer_change', 'kb_search'} & set(self.commands(self.other_agent, 'INCIDENT', t['id'])))
        self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', t, expected='FORBIDDEN', reason='x', **move)
        self.call(self.other_agent, 'assign', {**move, 'expected_version': t['version']}, ident, 'FORBIDDEN')
        self.itsm(self.other_agent, 'itsm_transfer', 'INCIDENT', t, expected='FORBIDDEN', to='PROBLEM', group_id=str(self.group.id), reason='x')
        # as manager of the group the same person may do both
        self.teammate(manager=True)
        self.assertLessEqual({'itsm_assign', 'itsm_transfer_change', 'kb_search'}, set(self.commands(self.other_agent, 'INCIDENT', t['id'])))
        self.itsm(self.other_agent, 'itsm_transfer', 'INCIDENT', t, to='PROBLEM', group_id=str(self.group.id), reason='반복')
        out = self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', self.fresh(Ticket, t['id']), reason='부재', **move)
        self.assertEqual(out['kind'], 'PERSON')

    def test_queue_member_may_still_take(self):
        self.teammate()
        t = self.itsm(self.manager, 'itsm_assign', 'INCIDENT', self.incident(), group_id=str(self.group.id))
        shown = self.commands(self.other_agent, 'INCIDENT', t['id'])
        self.assertFalse({'itsm_take', 'itsm_assign', 'itsm_dispatch'} & set(shown))  # [접수] is the one button here
        from .app_runtime import detail_page
        start = detail_page(self.other_agent, 'INCIDENT', t['id'], {})['stage_buttons'][0]
        self.assertEqual((start['action'], [i['key'] for i in start['inputs']]), ('START', ['group_id', 'assignee_id']))
        self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', t, expected='FORBIDDEN', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        self.assertEqual(self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', t, group_id=str(self.group.id), assignee_id=str(self.other_agent.id))['kind'], 'TAKE')

    def test_group_manager_is_set_on_the_group_screen(self):
        path = f'/api/v1/admin/groups/{self.group.id}/members/{self.agent.id}'
        self.group.refresh_from_db()
        out = self.post(self.admin, path, {'active': True, 'manager': True, 'reason': '팀장', 'expected_version': self.group.row_version}, method='put')
        self.assertTrue(Membership.objects.get(group=self.group, person=self.agent).manager)
        self.post(self.admin, path, {'active': True, 'manager': 'Y', 'reason': 'x', 'expected_version': out['group_version']}, 422, method='put')
        self.post(self.admin, path, {'active': True, 'reason': 'x', 'expected_version': out['group_version']}, method='put')
        self.assertTrue(Membership.objects.get(group=self.group, person=self.agent).manager)  # callers that do not send it keep it
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get(f'/console/groups/{self.group.id}'), 'name="manager" checked')

    def test_decision_reveals_the_button_and_no_refuses(self):
        t = self.started_incident()
        path = f"/api/v1/itsm/incidents/{t['id']}/decisions"
        self.assertEqual(self.commands(self.agent, 'INCIDENT', t['id'])['itsm_transfer_change']['chosen'], '')
        self.post(self.agent, path, {'action': 'CHANGE', 'value': False})
        self.assertEqual(self.commands(self.agent, 'INCIDENT', t['id'])['itsm_transfer_change']['chosen'], 'N')
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='DECISION_IS_NO', to='CHANGE', group_id=str(self.group.id), reason='x')
        self.post(self.agent, path, {'action': 'CHANGE', 'value': True})
        self.assertEqual(self.fresh(Ticket, t['id'])['version'], t['version'])  # open inputs stay valid
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, to='CHANGE', change_type='NORMAL', group_id=str(self.group.id), reason='패치')
        self.assertEqual(AuditEvent.objects.filter(entity_id=t['id'], action='STAGE_DECISION').count(), 2)
        self.post(self.agent, path, {'action': 'KB_SEARCH', 'value': True}, 422)  # not asked in the standard workflow
        self.post(self.agent, path, {'action': 'INCIDENT', 'value': True}, 422)
        self.post(self.agent, path, {'action': 'CHANGE', 'value': 'Y'}, 422)
        self.post(self.other_agent, path, {'action': 'CHANGE', 'value': False}, 404)

    def test_reassignment_asks_again_for_the_next_person(self):
        self.teammate()
        t = self.started_incident()
        path, move = f"/api/v1/itsm/incidents/{t['id']}/decisions", dict(group_id=str(self.group.id), assignee_id=str(self.other_agent.id), reason='휴가')
        self.post(self.agent, path, {'action': 'ASSIGN', 'value': False}, 422)  # a plain button in the standard workflow
        def ask(stages): stages['IN_PROGRESS']['ASSIGN']['ask'] = True
        self.workflow('INCIDENT', ask)
        self.post(self.agent, path, {'action': 'ASSIGN', 'value': False})
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', t, expected='DECISION_IS_NO', **move)
        self.post(self.agent, path, {'action': 'ASSIGN', 'value': True})
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', t, **move)
        self.assertFalse(RecordDecision.objects.filter(object_id=t['id'], action='ASSIGN').exists())
        self.assertEqual(self.commands(self.other_agent, 'INCIDENT', t['id'])['itsm_assign']['chosen'], '')

    def test_broadcast_decision(self):
        t = self.assigned()
        body = {'message': '메일 불가', 'person_ids': [str(self.peer.id)], 'expected_version': t['version']}
        self.post(self.agent, f"/api/v1/itsm/incidents/{t['id']}/decisions", {'action': 'BROADCAST', 'value': False})
        self.post(self.agent, f"/api/v1/incidents/{t['id']}/broadcasts", body, 409)
        self.post(self.agent, f"/api/v1/itsm/incidents/{t['id']}/decisions", {'action': 'BROADCAST', 'value': True})
        self.post(self.agent, f"/api/v1/incidents/{t['id']}/broadcasts", body, 201)

    # ---------------------------------------------------------- workflow designer

    def operators(self):
        for person, role in ((self.manager, 'DEVELOPER'), (self.admin, 'SOLUTION_OPERATOR')):
            RoleGrant.objects.get_or_create(organization=self.org, person=person, role=role)

    def workflow(self, key, change=None):
        """The standard workflow of a process; `change(stages)` edits the rules and publishes them after a review."""
        self.operators()
        out = self.post(self.manager, f'/api/v1/processes/standard/{key}', {}, 201)
        if change: self.edit(out['id'], change)
        return ProcessDefinition.objects.get(id=out['id'])

    def edit(self, ident, change, expected=200):
        d = ProcessDefinition.objects.get(id=ident)
        graph = json.loads(json.dumps(d.draft))
        change({n['status']: n['stage_actions'] for n in graph['nodes'] if n['type'] == 'STAGE'})
        body = {'kind': 'WORKFLOW', 'code': d.code, 'name': d.name, 'active': True, 'reason': '사내 기준'}
        out = self.post(self.manager, f'/api/v1/processes/save/{d.id}', {**body, 'graph': graph, 'expected_version': d.row_version})
        if out['validation_errors']: return out['validation_errors']
        v = {'expected_version': out['version'], 'reason': '검토'}
        self.post(self.manager, f'/api/v1/processes/publish/{d.id}', v, 409)  # independent review first
        self.post(self.admin, f'/api/v1/processes/review/{d.id}', v)
        self.post(self.manager, f'/api/v1/processes/publish/{d.id}', v)

    def test_standard_workflow_starts_as_what_applies_and_drives_the_stages(self):
        for key in sa.SPEC:
            before = sa.rules(self.org, key)
            d = self.workflow(key)
            self.assertEqual((sa.rules(self.org, key), d.published.version), (before, 1))
        self.assertEqual(self.post(self.manager, '/api/v1/processes/standard/INCIDENT', {})['id'], str(ProcessDefinition.objects.get(code='ITSM_INCIDENT').id))
        self.post(self.agent, '/api/v1/processes/standard/INCIDENT', {}, 403)
        t = self.assigned()
        d = ProcessDefinition.objects.get(code='ITSM_INCIDENT')

        def change(stages):
            stages['ASSIGNED']['CHANGE'] = sa.standard('CHANGE')
            del stages['IN_PROGRESS']['ASSIGN']
            for st in stages.values(): st.pop('PROBLEM', None)
        self.edit(d.id, change)
        self.assertIn('itsm_transfer_change', self.commands(self.agent, 'INCIDENT', t['id']))
        t = self.call(self.agent, 'transition', {'action': 'START', 'expected_version': t['version']}, uuid.UUID(t['id']))
        self.assertNotIn('itsm_assign', self.commands(self.agent, 'INCIDENT', t['id']))
        self.itsm(self.agent, 'itsm_assign', 'INCIDENT', t, expected='INVALID_STATE', group_id=str(self.other_group.id), reason='x')
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='INVALID_TRANSFER', to='PROBLEM', group_id=str(self.group.id), reason='x')
        # the older per-route API only reads now
        self.post(self.manager, '/api/v1/itsm-rules/routes', {'source': 'INCIDENT', 'target': 'CHANGE', 'active': True, 'from_statuses': ['RESOLVED'], 'expected_version': 0, 'reason': 'x'}, 409)
        # it is a description of stages, not something to run or bind
        self.post(self.manager, '/api/v1/process-runs/start', {'version_id': str(ProcessDefinition.objects.get(id=d.id).published_id), 'title': 'x', 'values': {}}, 409)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/console/workflows'), 'data-stage-workflow="INCIDENT"')
        page = self.client.get(f'/console/workflows/{d.id}').content.decode()
        self.assertIn('process-stage-designer', page)

    def test_saved_transfer_routes_carry_over(self):
        self.post(self.manager, '/api/v1/itsm-rules/routes', {'source': 'INCIDENT', 'target': 'CHANGE', 'active': True, 'from_statuses': ['ASSIGNED'], 'expected_version': 0, 'reason': 'x'})
        self.workflow('INCIDENT')
        self.assertEqual(sa.configured(self.org, 'INCIDENT')['CHANGE'], ['ASSIGNED'])

    def test_designer_validation(self):
        d = self.workflow('INCIDENT')
        rule = sa.standard('CHANGE')
        for bad in (lambda st: st['CLOSED'].update(CHANGE=rule), lambda st: st['IN_PROGRESS'].update(CHANGE=dict(rule, roles=[])),
                    lambda st: st['IN_PROGRESS'].update(CHANGE=dict(rule, required=True, default='N')), lambda st: st['IN_PROGRESS'].update(CHANGE=dict(rule, ask=False, default='Y')),
                    lambda st: st['IN_PROGRESS'].update(ASSIGN=dict(sa.standard('ASSIGN'), required=True)), lambda st: st['NEW'].update(DELETE=rule),
                    lambda st: st['IN_PROGRESS'].update(CHANGE=dict(rule, types={'NORMAL': 'OFF'}))):
            self.assertTrue(self.edit(d.id, bad))
            ProcessDefinition.objects.filter(id=d.id).update(draft=ProcessDefinition.objects.get(id=d.id).published.graph)
        self.assertEqual(sa.workflow(self.org, 'INCIDENT').version, 1)

    def test_question_default_and_roles_come_from_the_workflow(self):
        self.teammate()

        def change(stages):
            stages['IN_PROGRESS']['CHANGE'] = dict(sa.standard('CHANGE'), default='N')
            stages['IN_PROGRESS']['PROBLEM'] = dict(sa.standard('PROBLEM'), ask=False, roles=['GROUP_MEMBER'])
            stages['IN_PROGRESS']['KB_SEARCH'] = dict(sa.standard('KB_SEARCH'), ask=True, default='Y')
        self.workflow('INCIDENT', change)
        t = self.started_incident()
        c = self.commands(self.agent, 'INCIDENT', t['id'])
        self.assertEqual((c['itsm_transfer_change']['chosen'], c['kb_search']['chosen'], c['kb_search']['dialog']), ('N', 'Y', False))
        self.assertTrue(c['itsm_transfer_problem']['dialog']); self.assertNotIn('chosen', c['itsm_transfer_problem'])
        self.assertIn('itsm_transfer_problem', self.commands(self.other_agent, 'INCIDENT', t['id']))
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, expected='DECISION_IS_NO', to='CHANGE', group_id=str(self.group.id), reason='x')
        self.itsm(self.other_agent, 'itsm_transfer', 'INCIDENT', t, to='PROBLEM', group_id=str(self.group.id), reason='반복')

    def test_required_action_blocks_the_next_stage(self):
        self.workflow('INCIDENT', lambda st: st['IN_PROGRESS'].update(PROBLEM=dict(sa.standard('PROBLEM'), required=True)))
        t = self.started_incident()
        ident = uuid.UUID(t['id'])
        c = self.commands(self.agent, 'INCIDENT', t['id'])['itsm_transfer_problem']
        self.assertEqual((c['chosen'], c['locked']), ('Y', True))
        self.post(self.agent, f"/api/v1/itsm/incidents/{t['id']}/decisions", {'action': 'PROBLEM', 'value': False}, 409)
        self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': t['version']}, ident, 'ACTION_REQUIRED')
        self.assertEqual(Ticket.objects.get(id=t['id']).status, 'IN_PROGRESS')
        self.itsm(self.agent, 'itsm_transfer', 'INCIDENT', t, to='PROBLEM', group_id=str(self.group.id), reason='반복')
        t = self.fresh(Ticket, t['id'])
        self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': 'x', 'expected_version': t['version']}, ident)

    # ---------------------------------------------------------- knowledge

    def article(self, **extra):
        a = self.call(self.manager, 'kb_create', {'kind': 'KEDB', 'title': '메일 서버 접속 불가 조치', 'resolution': '서비스 재기동', 'audience': 'INTERNAL', **extra})
        return self.call(self.manager, 'kb_action', {'action': 'PUBLISH', 'expected_version': a['version']}, uuid.UUID(a['id']))

    def test_search_suggests_and_links(self):
        a = self.article()
        t = self.assigned()
        search = self.commands(self.agent, 'INCIDENT', t['id'])['kb_search']
        self.assertEqual([x['id'] for x in search['panel']], [a['id']]); self.assertIn('단어 일치', search['panel'][0]['reasons'])
        path = f"/api/v1/itsm/incidents/{t['id']}/knowledge-links"
        self.post(self.agent, path, {'article_id': a['id']}, 201)
        self.post(self.agent, path, {'article_id': a['id']}, 200)
        self.assertEqual(KnowledgeLink.objects.filter(object_id=t['id']).count(), 1)
        self.assertTrue(RecommendationFeedback.objects.filter(ticket_id=t['id'], kind='KNOWLEDGE', outcome='ADOPTED').exists())
        self.client.force_login(self.agent.user)
        page = self.client.get(f"/work/incidents/{t['id']}")
        self.assertContains(page, '연결된 지식'); self.assertContains(page, a['number'])
        self.client.force_login(self.employee.user)
        self.assertNotContains(self.client.get(f"/portal/incidents/{t['id']}"), a['number'])  # internal article
        draft = self.call(self.manager, 'kb_create', {'kind': 'FAQ', 'title': '초안', 'resolution': 'x'})
        self.post(self.agent, path, {'article_id': draft['id']}, 404)
        # an article used on the same configuration item is suggested without common words
        other = self.call(self.employee, 'create', {'title': '느림', 'description': '화면 지연', 'impact': 2, 'urgency': 2, 'resources': [{'resource_type': 'CI', 'resource_id': str(self.ci.id)}]})
        found = self.commands(self.manager, 'INCIDENT', other['id'])['kb_search']['panel']
        self.assertEqual([(x['id'], x['reasons']) for x in found], [(a['id'], '같은 구성항목에서 사용')])

    def test_register_is_for_the_assignee_after_resolution(self):
        t = self.started_incident()
        path = f"/api/v1/itsm/incidents/{t['id']}/knowledge"
        body = {'kind': 'KEDB', 'title': '메일 접속 불가', 'symptom': '연결 실패', 'cause': '', 'resolution': '재기동', 'keywords': '메일'}
        self.post(self.agent, path, {**body, 'expected_version': t['version']}, 409)
        t = self.call(self.agent, 'transition', {'action': 'RESOLVE', 'resolution': '서비스 재기동', 'expected_version': t['version']}, uuid.UUID(t['id']))
        fields = {f['key']: f.get('value') for f in self.commands(self.agent, 'INCIDENT', t['id'])['kb_register']['inputs']}
        self.assertEqual((fields['title'], fields['symptom'], fields['resolution'], fields['kind']), ('메일 접속 불가', '메일 서버 연결 실패', '서비스 재기동', 'KEDB'))
        self.assertNotIn('kb_register', self.commands(self.manager, 'INCIDENT', t['id']))
        self.post(self.manager, path, {**body, 'expected_version': t['version']}, 403)
        self.post(self.agent, path, {**body, 'expected_version': t['version']}, 201)
        a = KnowledgeArticle.objects.get(source_id=t['id'])
        self.assertEqual((a.status, a.source_number), ('DRAFT', Ticket.objects.get(id=t['id']).number))
        self.post(self.agent, path, {**body, 'expected_version': t['version']}, 409)
        self.assertNotIn('kb_register', self.commands(self.agent, 'INCIDENT', t['id']))

    def test_service_request_register(self):
        r = self.request_in_progress()
        r = self.call(self.agent, 'req_action', {'action': 'FULFILL', 'reason': '노트북 지급', 'expected_version': r['version']}, uuid.UUID(r['id']))
        fields = {f['key']: f.get('value') for f in self.commands(self.agent, 'SERVICE_REQUEST', r['id'])['kb_register']['inputs']}
        self.assertEqual((fields['kind'], fields['resolution']), ('GUIDE', '노트북 지급'))
        self.assertEqual(itsm_flow.transfer_targets(self.agent, 'SERVICE_REQUEST', Ticket.objects.get(id=r['id'])), [])
