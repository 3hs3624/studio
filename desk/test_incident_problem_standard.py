"""Standard process of incidents and problems (ADR-070): levels and announcement at receipt, recovery notice, escalation,
주요 장애, 부모·자식, manual priority, known error, observation, 해결 구분 and finishing the linked incidents."""
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import incident_rules as inc, problem_rules as prb, services as s, stage_actions as sa, standard_process
from .models import (AuditEvent, BusinessCalendar, ChangeHistory, ConfigurationItem, IncidentBroadcast, KnowledgeArticle, Membership, Notification, Person,
                     Problem, RoleGrant, SLAAlert, SLAInstance, SLAPolicy, Ticket)
from .sla import evaluate_due
from .test_objects import NoCodeHelpers
from .test_policies import in_force
from .tests import Fixtures


@override_settings(SECURE_SSL_REDIRECT=False)
class Base(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        cls.settings_of = {}

    def use(self, key, **by_status):
        """Settings of the workflow stages, as a published workflow would give them."""
        from unittest import mock
        def named(st, values): return {**values, 'button': (sa.SETTINGS[key][st]['button'][0], values['button'])} if 'button' in values else values
        changed = {st: {**sa.SETTINGS[key].get(st, {}), **named(st, values)} for st, values in by_status.items()}
        patch = mock.patch.dict(sa.SETTINGS[key], changed)
        patch.start(); self.addCleanup(patch.stop)

    def standard(self, key): self.use(key, **standard_process.SETTINGS[key])

    def new(self, title='메일 안 됨', expected=201, **data):
        return self.ok(self.post(self.employee, '/api/v1/incidents', {'title': title, 'description': '발송 오류', **data}), expected)

    def dispatched(self, title='메일 안 됨', **data):
        t = self.new(title, **data)
        self.ok(self.post(self.manager, f"/api/v1/incidents/{t['id']}/assign", dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=t['version'])))
        return Ticket.objects.get(id=t['id'])

    def act(self, actor, t, action, expected=200, code=None, **data):
        t.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/incidents/{t.id}/transitions', dict(action=action, expected_version=t.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code)
        t.refresh_from_db(); t.incident.refresh_from_db()
        return out

    def itsm(self, actor, kind, obj, op, expected=200, code=None, **data):
        obj.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/itsm/{kind}/{obj.id}/{op}', dict(expected_version=obj.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code)
        obj.refresh_from_db()
        return out

    def told(self, kind='INCIDENT_BROADCAST', **found):
        return set(Notification.objects.filter(kind=kind, **found).values_list('recipient_id', flat=True))


class IncidentStandardTests(Base):
    def test_product_default_stays(self):
        self.assertEqual(self.new(expected=400)['error']['code'], 'INVALID_SCHEMA')
        t = self.dispatched(impact=1, urgency=1)
        self.act(self.agent, t, 'START', 422, 'INVALID_FIELD', impact=1, urgency=1)
        self.act(self.agent, t, 'START', 422, 'INVALID_FIELD', broadcast='Y')
        self.act(self.agent, t, 'START')
        self.act(self.agent, t, 'RESOLVE', resolution='재기동')
        self.assertFalse(IncidentBroadcast.objects.exists())

    def test_levels_are_settled_at_receipt_and_move_the_target(self):
        cal = BusinessCalendar.objects.create(organization=self.org, name='24', timezone='Asia/Seoul', weekdays=list(range(7)), starts_at='00:00', ends_at='24:00', holidays=[])
        for level, minutes in ((1, 240), (3, 1000)):
            SLAPolicy.objects.create(organization=self.org, calendar=cal, name=f'P{level}', priority=level, version=1, response_minutes=60, resolution_minutes=minutes, warning_percent=80, pause_on_pending=True)
        self.use('INCIDENT', NEW={'levels': 'RECEIVE'})
        self.client.force_login(self.employee.user)
        self.assertNotIn('impact', {f['key'] for f in self.client.get('/portal/incidents/new').context['create']['fields']})
        t = self.dispatched()
        self.assertContains(self.client.get(f'/portal/incidents/{t.id}'), '접수에서 확정')
        self.assertEqual(SLAInstance.objects.get(ticket=t).policy.priority, 3)
        self.client.force_login(self.agent.user)
        start = next(a for a in self.client.get(f'/work/incidents/{t.id}').context['stage_buttons'] if a['action'] == 'START')
        self.assertLessEqual({'impact', 'urgency'}, {i['key'] for i in start['inputs']})
        self.act(self.agent, t, 'START', 422, 'LEVELS_REQUIRED', impact=1)
        self.act(self.agent, t, 'START', 422, 'INVALID_PRIORITY', impact=1, urgency=4)
        self.act(self.agent, t, 'START', impact=1, urgency='1')  # a workflow step sends text
        self.assertEqual((t.incident.priority, t.incident.impact), (1, 1))
        clock = SLAInstance.objects.get(ticket=t)
        self.assertEqual(clock.policy.priority, 1)
        self.assertAlmostEqual((clock.resolution_due_at - t.created_at).total_seconds(), 240 * 60, delta=5)
        self.assertIsNotNone(clock.response_completed_at)

    def test_announcement_at_receipt_and_recovery(self):
        self.standard('INCIDENT')
        t = self.dispatched()
        self.act(self.agent, t, 'START', 422, impact=1, urgency=1, broadcast='N')  # a P1 needs a reason
        self.act(self.agent, t, 'START', impact=1, urgency=1)
        row = IncidentBroadcast.objects.get(ticket=t)
        self.assertEqual(row.point, 'RECEIVE'); self.assertIn('대상 서비스', row.message)
        told = self.told()
        self.assertLessEqual({self.agent.id, self.manager.id}, told)
        refused = self.post(self.agent, f'/api/v1/itsm/incidents/{t.id}/decisions', dict(action='BROADCAST', value=False))
        self.assertEqual(refused.json()['error']['code'], 'BROADCAST_SENT')
        self.act(self.agent, t, 'RESOLVE', resolution='메일 서버 재기동')
        done = IncidentBroadcast.objects.get(ticket=t, point='RECOVERY')
        self.assertIn('메일 서버 재기동', done.message)
        self.assertEqual(self.told(dispatch_key=str(done.id)), told)
        self.act(self.employee, t, 'REOPEN', reason='또 안 됨')
        self.act(self.agent, t, 'RESOLVE', resolution='교체')
        self.assertEqual(IncidentBroadcast.objects.filter(ticket=t, point='RECOVERY').count(), 1)  # nothing new was announced since

    def test_no_announcement_below_the_limit_or_with_a_reason(self):
        self.standard('INCIDENT')
        low, high = self.dispatched(), self.dispatched('결재 안 됨')
        self.act(self.agent, low, 'START', impact=3, urgency=3)
        self.act(self.agent, high, 'START', impact=1, urgency=1, broadcast='N', broadcast_reason='이미 전사 공지함')
        self.assertFalse(IncidentBroadcast.objects.exists())
        self.assertEqual(AuditEvent.objects.get(action='INCIDENT_BROADCAST_DECLINED').after_data['reason'], '이미 전사 공지함')

    def test_progress_reminder_for_an_announced_p1(self):
        self.standard('INCIDENT')
        t = self.dispatched()
        self.act(self.agent, t, 'START', impact=1, urgency=1)
        self.assertEqual(inc.progress_reminders(timezone.now() + timedelta(minutes=50)), 0)
        IncidentBroadcast.objects.update(created_at=timezone.now() - timedelta(minutes=70))
        self.assertEqual(inc.progress_reminders(), 1)
        self.assertEqual(self.told('RECORD_NOTICE', dispatch_key='progress'), {self.agent.id})
        self.assertEqual(inc.progress_reminders(), 0)  # asked a moment ago

    def test_missed_target_goes_to_the_lead_then_to_the_service_manager(self):
        self.use('INCIDENT', IN_PROGRESS={'escalate_minutes': 240})
        cal = BusinessCalendar.objects.create(organization=self.org, name='24', timezone='Asia/Seoul', weekdays=list(range(7)), starts_at='00:00', ends_at='24:00', holidays=[])
        SLAPolicy.objects.create(organization=self.org, calendar=cal, name='P1', priority=1, version=1, response_minutes=60, resolution_minutes=60, warning_percent=80, pause_on_pending=True)
        Membership.objects.filter(group=self.group, person=self.peer).update(manager=True)
        t = self.dispatched(impact=1, urgency=1)
        self.act(self.agent, t, 'START')
        evaluate_due(t.created_at + timedelta(minutes=61))
        told = lambda level: set(Notification.objects.filter(alert__goal='RESOLUTION', alert__level=level).values_list('recipient_id', flat=True))
        lead = set(Membership.objects.filter(group=self.group, manager=True).values_list('person_id', flat=True))
        if lead: self.assertEqual(told('BREACH'), {self.agent.id} | lead)
        self.assertFalse(SLAAlert.objects.filter(level='ESCALATE').exists())
        self.assertEqual(evaluate_due(t.created_at + timedelta(minutes=200)), 0)
        evaluate_due(t.created_at + timedelta(minutes=301))
        self.assertIn(self.manager.id, told('ESCALATE')); self.assertNotIn(self.agent.id, told('ESCALATE'))
        self.assertIsNone(SLAInstance.objects.get(ticket=t).next_evaluation_at)

    def test_major_incident(self):
        t = self.dispatched(impact=1, urgency=1)
        self.act(self.agent, t, 'START')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/incidents/{t.id}'), '주요 장애 후보입니다.')
        self.itsm(self.agent, 'incidents', t, 'major', 403, action='DECLARE', lead_id=str(self.agent.id), reason='x')
        self.itsm(self.manager, 'incidents', t, 'major', 422, 'INVALID_ASSIGNEE', action='DECLARE', lead_id=str(self.employee.id), reason='x')
        self.itsm(self.manager, 'incidents', t, 'major', action='DECLARE', lead_id=str(self.agent.id), reason='전사 메일 중단')
        self.itsm(self.manager, 'incidents', t, 'major', 409, 'ALREADY_MAJOR', action='DECLARE', lead_id=str(self.agent.id), reason='x')
        self.itsm(self.manager, 'incidents', t, 'major', 409, 'INVALID_STATE', action='END', review='x')
        self.assertContains(self.client.get(f'/work/incidents/{t.id}'), '전사 메일 중단')
        self.act(self.agent, t, 'RESOLVE', resolution='복구')
        self.itsm(self.manager, 'incidents', t, 'major', action='END', review='이중화 필요')
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/incidents/{t.id}'), '이중화 필요')
        self.client.force_login(self.employee.user)
        self.assertNotContains(self.client.get(f'/portal/incidents/{t.id}'), '이중화 필요')

    def test_children_end_with_their_parent(self):
        parent, a, b, c = (self.dispatched(x, impact=2, urgency=2) for x in ('부모', '자식1', '자식2', '남'))
        for t in (parent, a): self.act(self.agent, t, 'START')
        self.act(self.agent, a, 'WAIT', hold_reason='VENDOR', resume_on=str(timezone.localdate() + timedelta(days=1)))
        self.itsm(self.agent, 'incidents', parent, 'children', action='LINK', ticket_ids=[str(a.id), str(b.id)])
        self.itsm(self.agent, 'incidents', a, 'children', 409, 'ONE_LEVEL', action='LINK', ticket_ids=[str(c.id)])
        self.itsm(self.agent, 'incidents', c, 'children', 409, 'ONE_LEVEL', action='LINK', ticket_ids=[str(parent.id)])
        self.itsm(self.agent, 'incidents', parent, 'children', 409, 'INVALID_STATE', action='LINK', ticket_ids=[str(parent.id)])
        self.itsm(self.agent, 'incidents', parent, 'children', action='LINK', ticket_ids=[str(c.id)])
        self.itsm(self.agent, 'incidents', parent, 'children', action='UNLINK', ticket_ids=[str(c.id)])
        self.client.force_login(self.agent.user)
        self.assertContains(self.client.get(f'/work/incidents/{parent.id}'), '자식1')
        for given, code in ((dict(use='ON', children=2), 'TOO_MANY_CHILDREN'), (dict(use='OFF', children=200), 'POLICY_OFF')):  # the operating policy (INC-07)
            in_force(self.org, self.agent, 'incident.family', **given)
            self.itsm(self.agent, 'incidents', parent, 'children', 409, code, action='LINK', ticket_ids=[str(c.id)])
        self.act(self.agent, parent, 'RESOLVE', resolution='스위치 교체')
        for t in (a, b, c): t.refresh_from_db(); t.incident.refresh_from_db()
        self.assertEqual([t.status for t in (a, b, c)], ['CLOSED', 'CLOSED', 'ASSIGNED'])
        self.assertEqual((a.incident.resolution, a.incident.pending_reason), ('스위치 교체', ''))

    def test_manual_priority(self):
        t = self.dispatched(impact=3, urgency=3)
        self.itsm(self.agent, 'incidents', t, 'priority', 403, priority=2, reason='임원 요청')
        self.itsm(self.manager, 'incidents', t, 'priority', 400, priority=2)
        self.itsm(self.manager, 'incidents', t, 'priority', priority=2, reason='임원 요청')
        self.assertEqual(Ticket.objects.get(id=t.id).incident.priority, 2)
        event = AuditEvent.objects.get(action='INCIDENT_PRIORITY_ADJUSTED')
        self.assertEqual((event.before_data, event.after_data['reason']), ({'priority': 5}, '임원 요청'))

    def test_unused_priority_is_refused(self):
        from .models import PriorityRule
        for i, row in enumerate(standard_process.MATRIX, 1):
            for u, value in enumerate(row, 1):
                PriorityRule.objects.create(organization=self.org, process='INCIDENT', impact=i, urgency=u, priority=value, updated_by=self.manager)
        t = self.dispatched(impact=3, urgency=3)
        self.assertEqual(t.incident.priority, 4)
        self.itsm(self.manager, 'incidents', t, 'priority', 422, 'INVALID_PRIORITY', priority=5, reason='x')
        body = dict(title='x', description='y', group_id=str(self.group.id))
        self.ok(self.post(self.agent, '/api/v1/problems', dict(body, priority=5)), 422)
        self.assertEqual(self.ok(self.post(self.agent, '/api/v1/problems', dict(body, impact=1, urgency=2)), 201)['priority'], 2)

    def test_a_change_from_an_incident_is_normal_or_urgent(self):
        t = self.dispatched(impact=2, urgency=2)
        self.act(self.agent, t, 'START')
        self.itsm(self.agent, 'incidents', t, 'transfer', 422, 'INVALID_FIELD', to='CHANGE', change_type='STANDARD', reason='패치')


class ProblemStandardTests(Base):
    def problem(self, **data):
        out = self.ok(self.post(self.agent, '/api/v1/problems', dict(dict(title='반복 장애', description='매일 09시', **({} if sa.profile(self.org, 'PROBLEM')['group_at'] == 'RECEIVE' else {'group_id': str(self.group.id)})), **data)), 201)
        return Problem.objects.get(id=out['id'])

    def step(self, pr, action, expected=200, code=None, actor=None, **data):
        pr.refresh_from_db()
        out = self.ok(self.post(actor or self.agent, f'/api/v1/problems/{pr.id}/actions', dict(action=action, expected_version=pr.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code)
        pr.refresh_from_db()
        return out

    def test_receipt_known_error_and_observation(self):
        self.standard('PROBLEM')
        t = self.dispatched(impact=2, urgency=2)
        self.act(self.agent, t, 'START')
        pr = self.problem(incident_ids=[str(t.id)])
        self.client.force_login(self.agent.user)
        self.assertNotIn('priority', {f['key'] for f in self.client.get('/work/problems/new').context['create']['fields']})
        self.step(pr, 'START', 422, 'LEVELS_REQUIRED')
        self.step(pr, 'START', 422, 'ASSIGNEE_REQUIRED', impact=1, urgency=2)
        self.step(pr, 'START', impact=1, urgency=2, assignee_id=str(self.agent.id))
        self.assertEqual(pr.priority, 2)
        self.step(pr, 'KNOWN_ERROR', 422, 'KNOWN_ERROR_REQUIRED', root_cause='누수', workaround='재기동')
        self.step(pr, 'KNOWN_ERROR', root_cause='누수', workaround='재기동', known_error='Y')
        article = KnowledgeArticle.objects.get(source_id=pr.id)
        self.assertEqual((article.status, article.audience, article.kind, article.cause, article.resolution), ('PUBLISHED', 'INTERNAL', 'KEDB', '누수', '재기동'))
        self.step(pr, 'CANCEL', 409, reason='x', actor=self.manager)  # not after the analysis
        out = self.step(pr, 'RESOLVE', resolution='패치', resolution_kind='RISK_ACCEPTED')
        self.assertEqual((pr.status, out['mark'], out['close_kind'], pr.resolution_kind), ('RESOLVED', '재발 관찰', '', 'RISK_ACCEPTED'))
        page = self.client.get(f'/work/problems/{pr.id}')
        self.assertContains(page, '재발 관찰 중입니다.')
        self.step(pr, 'RECUR', 422, 'INCIDENT_REQUIRED', reason='다시 발생')
        self.step(pr, 'RECUR', reason='다시 발생', incident=self.dispatched(impact=2, urgency=2).number)
        self.assertEqual((pr.status, pr.resolution_kind), ('ANALYSIS', ''))
        self.step(pr, 'KNOWN_ERROR', root_cause='누수2', workaround='재기동', known_error='N')
        self.step(pr, 'RESOLVE', resolution='교체')
        self.assertEqual(prb.close_observed(timezone.now() + timedelta(days=13)), 0)
        self.assertEqual(prb.close_observed(timezone.now() + timedelta(days=15)), 1)
        pr.refresh_from_db(); self.assertEqual(pr.status, 'CLOSING')  # the problem manager confirms
        self.assertIn('재발이 없음', ChangeHistory.objects.filter(object_id=pr.id).order_by('-created_at').first().reason)
        self.assertEqual(self.ok(self.client.get(f'/api/v1/problems/{pr.id}'))['allowed_actions'], [])  # no reopening in the standard

    def test_analysis_without_a_result(self):
        pr = self.problem(priority=3)
        self.step(pr, 'START')
        self.step(pr, 'GIVE_UP', 422)
        out = self.step(pr, 'GIVE_UP', reason='로그가 남지 않음')
        self.assertEqual((pr.status, pr.resolution_kind, out['resolution_kind_label']), ('CLOSED', 'UNKNOWN', '원인 미확인'))

    def test_linked_incidents_are_finished_together(self):
        a, b, other = (self.dispatched(x, impact=2, urgency=2) for x in ('가', '나', '다'))
        pr = self.problem(priority=3, incident_ids=[str(a.id), str(b.id)])
        self.step(pr, 'START')
        self.itsm(self.agent, 'problems', pr, 'finish', 409, 'INVALID_STATE', incident_ids=[str(a.id)])
        self.step(pr, 'KNOWN_ERROR', root_cause='누수', workaround='재기동')
        self.itsm(self.agent, 'problems', pr, 'finish', 404, incident_ids=[str(other.id)])
        self.client.force_login(self.agent.user)
        self.assertIn('finish_incidents', [c['key'] for c in self.client.get(f'/work/problems/{pr.id}').context['commands']])
        in_force(self.org, self.agent, 'problem.finish', use='OFF', incidents=500)  # the operating policy (PRB-11)
        self.itsm(self.agent, 'problems', pr, 'finish', 409, 'POLICY_OFF', incident_ids=[str(a.id)])
        in_force(self.org, self.agent, 'problem.finish', use='ON', incidents=1)
        self.itsm(self.agent, 'problems', pr, 'finish', 422, 'INVALID_FIELD', incident_ids=[str(a.id), str(b.id)])
        self.itsm(self.agent, 'problems', pr, 'finish', incident_ids=[str(a.id)], resolution='우회 적용')
        a.refresh_from_db(); b.refresh_from_db()
        self.assertEqual((a.status, b.status, a.incident.resolution), ('CLOSED', 'ASSIGNED', '우회 적용'))
        self.step(pr, 'RESOLVE', resolution='패치')
        self.assertEqual(pr.status, 'CLOSED')  # no observation by default
        self.assertEqual(self.told('RECORD_NOTICE', object_id=pr.id, subject__startswith='[문제 종료]'), set())  # the only assignee did it


class PackageTests(Base):
    def test_children_take_the_answers_of_the_stage(self):
        RoleGrant.objects.create(organization=self.org, person=self.peer, role='SOLUTION_OPERATOR')
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='SERVICE_MANAGER')
        ConfigurationItem.objects.create(organization=self.org, ci_no='CI-900', name='메일 서비스', type='SERVICE', portal_visible=True)
        body = dict(code=standard_process.CODE, reason='표준 적용')
        self.ok(self.post(self.peer, '/api/v1/metadata/standard-packages/review', body), 201)
        self.assertTrue(self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(body, expected_version=0)))['applied'])
        given = inc.setting(self.org, 'INCIDENT', 'levels'), inc.setting(self.org, 'INCIDENT', 'escalate_minutes'), inc.setting(self.org, 'PROBLEM', 'observe_days')
        self.assertEqual(given, ('RECEIVE', 240, 14))
        parent, child = (self.dispatched(x, fields={'service': '메일 서비스'}) for x in ('부모', '자식'))
        self.act(self.agent, parent, 'START', impact=1, urgency=1, fields={'category': 'OUTAGE'})
        self.itsm(self.agent, 'incidents', parent, 'children', action='LINK', ticket_ids=[str(child.id)])
        self.act(self.agent, parent, 'RESOLVE', 422, resolution='교체')
        self.act(self.agent, parent, 'RESOLVE', resolution='교체', fields={'resolution_code': 'REPAIR', 'fix_kind': 'PERMANENT'})
        from .models import ObjectExtension
        child.refresh_from_db()
        self.assertEqual((child.status, ObjectExtension.objects.get(object_id=child.id).values['resolution_code']), ('CLOSED', 'REPAIR'))
        # what follows from a finished incident: a problem with the same priority levels
        self.itsm(self.agent, 'incidents', parent, 'transfer', 201, to='PROBLEM', reason='원인 확인')
        self.assertEqual(Problem.objects.get().impact, 1)
