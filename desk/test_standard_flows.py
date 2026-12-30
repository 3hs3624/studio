"""Acceptance flows of the process standard, E-01 to E-23, on an organization where the standard package was installed through the
product's own review and installation (docs/standard-flows.md holds what each flow does and the results).

Nothing of the settings is patched here: what these flows meet is what an installation gets."""
import re
from contextlib import contextmanager
from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from . import catalog, problem_rules, standard_process
from .test_change_standard import PLAN
from .models import (Asset, AssetHistory, ChangeApproval, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Department, Group, GroupDepartment, IncidentBroadcast, KnowledgeArticle, Membership,
                     Notification, Problem, ProcessLink, RequestApproval, RoleGrant, SlaEvaluation, SlaKpiDefinition, Ticket, TimelinessTarget, UserProfile)
from .process_marks import close_kind, return_count
from .test_catalog import FIELDS, VALUES
from .test_change_work import iso
from .test_resource_knowledge_standard import Base
from .test_slm_standard import SlmStandardTests

SOLVED = dict(resolution='메일 서버 재기동', fields={'resolution_code': 'RESTART', 'fix_kind': 'TEMPORARY'})
BUILD = {'build_version': '1.0.0', 'build_location': 'nexus/mail/1.0.0'}


class FlowBase(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for person, role in ((cls.peer, 'SOLUTION_OPERATOR'), (cls.peer, 'POLICY_APPROVER'), (cls.admin, 'SERVICE_MANAGER'), (cls.agent, 'ASSET_MANAGER')):
            RoleGrant.objects.get_or_create(organization=cls.org, person=person, role=role)
        cls.service = ConfigurationItem.objects.create(organization=cls.org, ci_no='CI-950', name='메일 서비스', type='SERVICE', portal_visible=True)
        ConfigurationItem.objects.filter(id=cls.server.id).update(owner_group=cls.group)
        Group.objects.filter(id=cls.group.id).update(code='DESK')
        Membership.objects.filter(person=cls.manager, group=cls.group).update(manager=True)
        # the head of the requester's department approves
        cls.dept = Department.objects.create(organization=cls.org, code='SALES', name='영업부')
        type(cls.employee).objects.filter(id__in=(cls.employee.id, cls.other_agent.id, cls.agent.id)).update(department=cls.dept)
        heads = Group.objects.create(organization=cls.org, name='영업 부서장', code='SALES_HEAD')
        GroupDepartment.objects.create(organization=cls.org, group=heads, department=cls.dept)
        Membership.objects.create(organization=cls.org, group=heads, person=cls.peer, manager=True)
        for person in (cls.employee, cls.other_agent, cls.agent): person.refresh_from_db()

    def setUp(self):
        super().setUp()
        self.items = {code: self.item(code, **more) for code, more in dict(ASKED=dict(approval_required=True, approver_id=str(self.peer.id)), PLAIN={}, NOTEBOOK=dict(asset_action='ISSUE')).items()}
        self.install()

    def item(self, code, **more):
        body = dict(dict(code=code, name=f'{code} 신청', description='업무용 장비', fulfillment_group_id=str(self.group.id), approval_required=False, approver_id=None, public_to_org=True,
                         audience_group_ids=[], available=True, fields=FIELDS, expected_version=0), **more)
        return self.ok(self.post(self.manager, '/api/v1/catalog/versions', body), 201)['catalog_version_id']

    def install(self):
        body = dict(code=standard_process.CODE, reason='표준 적용')
        self.ok(self.post(self.peer, '/api/v1/metadata/standard-packages/review', body), 201)
        out = self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(body, expected_version=0)))
        self.assertTrue(out['applied'], out['results'])
        cab = Group.objects.get(organization=self.org, code='CAB')
        self.assertEqual(Membership.objects.filter(group=cab).count(), 3)

    # ---- short cuts, all through the API

    @contextmanager
    def later(self, **delta):
        from . import security_policy
        rules = security_policy.policy
        lasting = lambda organization, kind: {**rules(organization, kind), **(dict(idle_minutes=10**6, max_hours=10**5) if kind == 'session' else {})}  # a session takes its start from the real clock
        with patch('django.utils.timezone.now', return_value=timezone.now() + timedelta(**delta)), patch.object(security_policy, 'policy', lasting): yield

    def mail(self, person, what): return Notification.objects.filter(recipient=person, subject__startswith=f'[{what}]').count()
    def screen(self, person, url):
        self.client.force_login(person.user)
        return self.client.get(url)
    def buttons(self, person, url): return {b['action'] for b in self.screen(person, url).context['stage_buttons']}

    def request(self, code='PLAIN'):
        return Ticket.objects.get(id=self.ok(self.post(self.employee, '/api/v1/requests', dict(catalog_version_id=self.items[code], values=VALUES)), 201)['id'])

    def req(self, actor, t, action, expected=200, code=None, **data):
        t.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/requests/{t.id}/actions', dict(action=action, expected_version=t.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        t.refresh_from_db()
        return out

    def decide(self, t, decision='APPROVE', expected=200, actor=None, **data):
        t.refresh_from_db()
        self.ok(self.post(actor or self.peer, f'/api/v1/requests/{t.id}/decision', dict(decision=decision, expected_version=t.row_version, **data)), expected)
        t.refresh_from_db()

    def take(self, t): self.req(self.manager, t, 'START', group_id=str(self.group.id), assignee_id=str(self.agent.id))

    def incident(self): return Ticket.objects.get(id=self.new(fields={'service': '메일 서비스'})['id'])

    def receive(self, t, impact=2, urgency=2, expected=200, code=None, **data):
        return self.act(self.manager, t, 'START', expected, code, impact=impact, urgency=urgency, group_id=str(self.group.id), assignee_id=str(self.agent.id), fields={'category': 'ERROR'}, **data)

    def turn(self, actor, kind, obj, to, expected=201, **data):
        out = self.itsm(actor, kind, obj, 'transfer', expected, to=to, reason='전환', **data)
        return out['transfer']['target']['id'] if expected == 201 else out

    def change(self, ci=True, **data): return super().change(ci, **dict(dict(fields={'service': '메일 서비스', 'desired_date': str(timezone.localdate())}), **data))

    def pr(self, actor, p, action, expected=200, code=None, **data):
        p.refresh_from_db()
        out = self.ok(self.post(actor, f'/api/v1/problems/{p.id}/actions', dict(action=action, expected_version=p.row_version, **data)), expected)
        if code: self.assertEqual(out['error']['code'], code, out)
        p.refresh_from_db()
        return out

    def analysed(self, p):
        self.pr(self.manager, p, 'START', impact=2, urgency=2, group_id=str(self.group.id), assignee_id=str(self.agent.id), fields={'target_date': str(timezone.localdate() + timedelta(days=20))})
        self.pr(self.agent, p, 'KNOWN_ERROR', root_cause='메모리 누수', workaround='재기동', known_error='Y', fields={'cause_class': 'SOFTWARE'})
        self.assertEqual(p.status, 'KNOWN_ERROR')

    def problem(self):
        p = Problem.objects.get(id=self.ok(self.post(self.manager, '/api/v1/problems', dict(title='메일 서버 재시작 반복', description='매주', fields={'service': '메일 서비스'})), 201)['id'])
        self.analysed(p)
        return p


class RequestFlows(FlowBase):
    def test_e01_request_with_an_approval(self):
        t = self.request('ASKED')
        self.assertEqual((t.status, TimelinessTarget.objects.get(ticket=t).due_at), ('PENDING_APPROVAL', None))
        with self.later(hours=5):
            self.decide(t)
            self.assertEqual(t.status, 'APPROVED')
            target = TimelinessTarget.objects.get(ticket=t)
            self.assertGreaterEqual(target.stage_at - t.created_at, timedelta(hours=5))  # the approval is not part of the working time
            self.take(t); self.assertEqual(t.status, 'IN_PROGRESS')
            self.req(self.agent, t, 'FULFILL', reason='지급 완료'); self.assertEqual(t.status, 'FULFILLED')
            self.req(self.employee, t, 'CLOSE', satisfaction=4)
        self.assertEqual((t.status, close_kind('SERVICE_REQUEST', t)), ('CLOSED', '완료'))

    def test_e02_registered_again_after_a_refusal(self):
        t = self.request('ASKED'); number = t.number
        self.decide(t, 'REJECT', 422)
        self.decide(t, 'REJECT', reason='사유 부족')
        self.assertEqual(t.status, 'RETURNED')
        self.req(self.employee, t, 'RESUBMIT', values={**VALUES, 'reason': '파손 교체'})
        self.assertEqual((t.number, return_count('SERVICE_REQUEST', t), t.status), (number, 1, 'PENDING_APPROVAL'))
        self.decide(t); self.assertEqual(t.status, 'APPROVED')

    def test_e03_closed_without_an_answer(self):
        t = self.request(); self.take(t); self.req(self.agent, t, 'FULFILL', reason='완료')
        now, heard = timezone.now(), lambda: Notification.objects.filter(recipient=self.employee).count()
        before = heard()
        catalog.close_unanswered(now + timedelta(days=4, hours=23)); self.assertEqual(heard(), before)
        catalog.close_unanswered(now + timedelta(days=5, hours=1)); catalog.close_unanswered(now + timedelta(days=5, hours=2)); self.assertEqual(heard(), before + 1)
        catalog.close_unanswered(now + timedelta(days=7, hours=1)); t.refresh_from_db()
        self.assertEqual((t.status, close_kind('SERVICE_REQUEST', t)), ('CLOSED', '미응답 종료'))

    def test_e04_request_becomes_an_incident(self):
        t = self.request(); self.take(t)
        self.turn(self.manager, 'requests', t, 'INCIDENT', 403, impact=2, urgency=2)  # a group manager is neither the assignee nor a receiver (ADR-110)
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='INTAKE')
        self.turn(self.manager, 'requests', t, 'CHANGE', 403)
        second = self.request(); self.take(second)
        self.turn(self.manager, 'requests', second, 'INCIDENT', impact=2, urgency=2)
        self.assertEqual(close_kind('SERVICE_REQUEST', second), '이관')
        found = Ticket.objects.get(id=self.turn(self.agent, 'requests', t, 'INCIDENT', impact=2, urgency=2))
        self.assertEqual(close_kind('SERVICE_REQUEST', t), '이관')
        self.assertIn(found.status, ('NEW', 'ASSIGNED'))
        self.assertNotIn('RETURN', self.buttons(self.manager, f'/work/incidents/{found.id}'))
        self.act(self.manager, found, 'RETURN', 409, reason='내용 부족')

    def test_e14_notebook_from_stock(self):
        t = self.request('NOTEBOOK'); self.take(t)
        self.req(self.agent, t, 'FULFILL', 409, 'ASSET_REQUIRED', reason='완료')
        a = Asset.objects.create(organization=self.org, asset_no='PC-1', name='노트북', status='STOCK', location='창고')
        t.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/assets/{a.id}/actions', dict(action='ISSUE', person_id=str(self.employee.id), location='자리', reason='지급', service_request_id=str(t.id),
                                                                            expected_request_version=t.row_version, expected_version=a.row_version)))
        a.refresh_from_db()
        self.assertEqual(a.status, 'IN_USE')
        self.assertTrue(AssetHistory.objects.filter(asset=a, request=t).exists())
        self.req(self.agent, t, 'FULFILL', reason='완료')

    def test_e19_incident_becomes_a_request(self):
        t = self.incident()
        self.turn(self.manager, 'incidents', t, 'SERVICE_REQUEST', 403, catalog_version_id=self.items['ASKED'], values=VALUES)  # 접수 담당 alone (ADR-110)
        RoleGrant.objects.create(organization=self.org, person=self.manager, role='INTAKE')
        out = self.turn(self.manager, 'incidents', t, 'SERVICE_REQUEST', catalog_version_id=self.items['ASKED'], values=VALUES)
        self.assertEqual(close_kind('INCIDENT', t), '이관')
        made = Ticket.objects.get(id=out)
        self.assertEqual((made.status, made.requested_by_id), ('PENDING_APPROVAL', self.employee.id))
        self.assertTrue(ProcessLink.objects.filter(source_id=t.id, target_id=made.id).exists())


class IncidentFlows(FlowBase):
    def test_e05_p1_announced_and_reopened(self):
        t = self.incident(); told = [str(self.peer.id), str(self.boss.id)]
        self.receive(t, 1, 1, broadcast='Y', broadcast_people=told)
        self.assertEqual((t.incident.priority, t.status), (1, 'IN_PROGRESS'))
        self.assertTrue(IncidentBroadcast.objects.filter(ticket=t, point='RECEIVE').exists())
        first = self.told(); self.assertGreaterEqual(len(first), 2)
        self.act(self.agent, t, 'RESOLVE', **SOLVED)
        self.assertEqual(t.status, 'CLOSED')
        done = IncidentBroadcast.objects.get(ticket=t, point='RECOVERY')
        self.assertEqual(self.told(dispatch_key=str(done.id)), first)
        with self.later(days=3, minutes=-5): self.act(self.employee, t, 'REOPEN', reason='다시 안 됨')
        self.assertEqual(t.status, 'IN_PROGRESS')

    def test_e10_incident_problem_change(self):
        t = self.incident(); self.receive(t); self.act(self.agent, t, 'RESOLVE', **SOLVED)
        self.turn(self.manager, 'incidents', t, 'PROBLEM', 403)  # the group manager is not the assignee (ADR-110)
        p = Problem.objects.get(id=self.turn(self.agent, 'incidents', t, 'PROBLEM'))
        self.analysed(p)
        c = ChangeRequest.objects.get(id=self.turn(self.agent, 'problems', p, 'CHANGE'))
        self.pr(self.agent, p, 'RESOLVE', 409, resolution='패치', resolution_kind='PERMANENT')
        ChangeRequest.objects.filter(id=c.id).update(status='CLOSED', outcome='SUCCESSFUL', planned_start=timezone.now() - timedelta(hours=2), planned_end=timezone.now() - timedelta(hours=1))
        self.pr(self.agent, p, 'RESOLVE', resolution='패치', resolution_kind='PERMANENT')
        self.assertEqual(p.status, 'RESOLVED')
        self.assertEqual(problem_rules.close_observed(timezone.now() + timedelta(days=13)), 0)
        problem_rules.close_observed(timezone.now() + timedelta(days=15)); p.refresh_from_db()
        self.assertEqual(p.status, 'CLOSING')  # waits for the manager's word on how it ended
        self.pr(self.manager, p, 'CONFIRM')
        self.assertEqual((p.status, p.resolution_kind), ('CLOSED', 'PERMANENT'))
        self.assertIn(p.number, self.page(self.agent, f'/work/incidents/{t.id}'))
        self.assertEqual(self.mail(self.agent, '문제 종료') + self.mail(self.agent, '연결된 문제 종료'), 1)

    def test_e11_knowledge_review(self):
        a = KnowledgeArticle.objects.get(id=self.ok(self.post(self.agent, '/api/v1/knowledge', dict(kind='FAQ', title='VPN 접속 오류', symptom='끊긴다', resolution='재설치', audience='PUBLIC')), 201)['id'])
        def go(actor, action, expected=200):
            a.refresh_from_db(); self.ok(self.post(actor, f'/api/v1/knowledge/{a.id}/actions', dict(action=action, expected_version=a.row_version)), expected); a.refresh_from_db()
        go(self.agent, 'SUBMIT'); self.assertEqual(a.status, 'REVIEW')
        self.assertNotIn('VPN 접속 오류', self.page(self.employee, '/knowledge?q=VPN'))
        go(self.agent, 'APPROVE', 409)
        go(self.manager, 'APPROVE'); self.assertEqual(a.status, 'PUBLISHED')
        self.assertIn('VPN 접속 오류', self.page(self.employee, '/knowledge?q=VPN'))

    def test_e17_accepted_risk(self):
        p = self.problem(); on = timezone.localdate() + timedelta(days=180)
        self.pr(self.agent, p, 'ACCEPT_RISK', 422, workaround='우회', review_on=str(on))
        self.pr(self.agent, p, 'ACCEPT_RISK', reason='단종 예정', workaround='우회', review_on=str(on))
        self.assertEqual((p.status, p.review_on), ('CLOSING', on))  # no observation
        self.pr(self.agent, p, 'CONFIRM', 409)
        self.pr(self.manager, p, 'CONFIRM')
        self.assertEqual((p.status, p.resolution_kind), ('CLOSED', 'RISK_ACCEPTED'))
        self.assertEqual(self.mail(self.manager, '위험 수용 재검토'), 0)
        with self.later(days=181): problem_rules.deadlines()
        self.assertEqual(self.mail(self.manager, '위험 수용 재검토'), 1)


class ChangeFlows(FlowBase):
    def planned(self, level, **data): return self.received(impact=level, likelihood=level, **data)

    def ask(self, c, cab, expected=200, code=None, **data): self.do(self.agent, c, 'REQUEST_APPROVAL', expected, code, cab_review=cab, planned_start=iso(-1), planned_end=iso(3), decide_by=iso(1), **data)

    def default(self, c):
        """The answer the screen offers for the CAB review."""
        return [v for v, more in re.findall(r'name="cab_review"[^>]*value="(\w)"([^>]*)>', self.page(self.agent, f'/work/changes/{c.id}')) if 'checked' in more]

    def value(self, c, version='2.0'):
        c.refresh_from_db()
        self.ok(self.post(self.agent, f'/api/v1/changes/{c.id}/ci-updates', dict(ci_id=str(self.server.id), attribute='attributes.version', value=version, expected_version=c.row_version)))

    def completed(self, c):
        self.finish(self.order(self.agent, 'changes', c))
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(c.status, 'REVIEW')
        self.do(self.boss, c, 'CLOSE', review_notes='적합', fields={'review_result': 'GOOD'})
        self.server.refresh_from_db()

    def test_e06_grade_2_with_the_cab(self):
        c = self.planned(2); self.value(c)
        self.assertEqual(self.default(c), ['Y'])
        self.ask(c, 'Y'); self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[0], c, expected=403)  # the change manager comes first
        self.vote(self.boss, c); self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[0], c); self.assertEqual(c.status, 'APPROVAL')
        self.vote(self.cab[1], c); self.assertEqual(c.status, 'SCHEDULED')
        self.do(self.agent, c, 'COMPLETE', 409, outcome='SUCCESSFUL')  # no work order yet
        self.completed(c)
        self.assertEqual((c.status, self.server.attributes.get('version')), ('CLOSED', '2.0'))

    def test_e07_grade_1_without_the_cab(self):
        c = self.planned(3)
        self.assertEqual(self.default(c), ['Y'])
        self.ask(c, 'N', 422, 'CAB_REASON_REQUIRED')
        self.ask(c, 'N', cab_skip_reason='이중화된 단독 장비')
        self.assertFalse(ChangeApproval.objects.filter(change=c, part='CAB').exists())
        self.vote(self.boss, c); self.assertEqual(c.status, 'SCHEDULED')
        self.assertFalse(ChangeApproval.objects.filter(change=c, part='CAB').exists())
        self.assertIn('이중화된 단독 장비', self.page(self.boss, f'/work/changes/{c.id}'))

    def test_e08_cab_switched_off_in_the_policy(self):
        row = self.ok(self.post(self.admin, '/api/v1/policies/change.cab', dict(values=dict(cab_review='OFF', cab_order='AFTER'), reason='심의 없이 운영')), 201)
        row = self.ok(self.post(self.admin, f"/api/v1/policies/values/{row['id']}/submit", dict(expected_version=row['row_version'], confirmed=True)))
        if row['status'] == 'REVIEW': self.ok(self.post(self.peer, f"/api/v1/policies/values/{row['id']}/decision", dict(expected_version=row['row_version'], decision='APPROVE', reason='확인')))
        c = self.planned(3)
        self.assertNotIn('name="cab_review"', self.page(self.agent, f'/work/changes/{c.id}'))
        self.do(self.agent, c, 'REQUEST_APPROVAL', planned_start=iso(-1), planned_end=iso(3), decide_by=iso(1))
        self.vote(self.boss, c)
        self.assertEqual((c.status, ChangeApproval.objects.filter(change=c, part='CAB').exists()), ('SCHEDULED', False))

    def test_e09_emergency_refused_afterwards(self):
        c = self.change(impact=2, likelihood=2)
        given = dict(type='EMERGENCY', group_id=str(self.group.id), assignee_id=str(self.agent.id), emergency_reason='메일 중단', start_report='팀장, 09:10')
        self.do(self.manager, c, 'SUBMIT', 422, 'EMERGENCY_CRITERIA', **given)
        self.do(self.manager, c, 'SUBMIT', emergency_kind='SECURITY', emergency_ref='취약점 공지 2026-12', **given)
        self.patch(self.agent, c, dict(PLAN, impact=2, likelihood=2, expected_version=c.row_version)); c.refresh_from_db()
        self.do(self.agent, c, 'SCHEDULE', planned_start=iso(-1), planned_end=iso(3), decide_by=iso(1))
        self.assertEqual((c.status, ChangeApproval.objects.filter(change=c).exists()), ('SCHEDULED', False))
        self.finish(self.order(self.agent, 'changes', c)); self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL')
        self.assertEqual(c.status, 'POST_APPROVAL'); first = c.first_completed_at
        self.vote(self.manager, c, 'REJECT', reason='기록 보완'); self.assertEqual(c.status, 'IMPLEMENTING')
        self.finish(self.order(self.agent, 'changes', c, title='원복'))
        self.do(self.agent, c, 'COMPLETE', outcome='PARTIAL', outcome_notes='원복함', backout_performed=True)
        self.assertEqual((c.status, c.first_completed_at), ('POST_APPROVAL', first))
        waiting = ChangeApproval.objects.filter(change=c, decision='PENDING')
        while c.status == 'POST_APPROVAL': self.vote(waiting.select_related('approver__user').first().approver, c)
        self.assertEqual(c.status, 'REVIEW')

    def test_e12_configuration_changes_only_through_a_change(self):
        self.server.refresh_from_db()
        for person in (self.agent, self.admin):
            r = self.post(person, f'/api/v1/cmdb/cis/{self.server.id}', dict(attributes={'version': '9'}, reason='직접 수정', expected_version=self.server.row_version))
            self.assertIn(r.status_code, (403, 409), r.content.decode())
        c = self.planned(1); self.value(c, '3.1'); self.ask(c, 'N'); self.vote(self.boss, c); self.completed(c)
        self.assertEqual(self.server.attributes.get('version'), '3.1')
        self.assertIn(c.number, self.page(self.admin, f'/cis/{self.server.id}'))

    def test_e16_an_approved_plan_is_changed(self):
        c = self.planned(2); self.ask(c, 'Y'); self.vote(self.boss, c); [self.vote(x, c) for x in self.cab[:2]]
        self.assertEqual(c.status, 'SCHEDULED')
        self.do(self.agent, c, 'REPLAN', reason='일정 조정'); self.assertEqual(c.status, 'ASSESSMENT')
        self.ok(self.post(self.agent, f'/api/v1/changes/{c.id}/update', dict(implementation_plan='순서 변경', expected_version=c.row_version)))
        self.ask(c, 'Y'); self.assertEqual(c.status, 'APPROVAL')
        self.assertEqual(set(ChangeApproval.objects.filter(change=c, decision='PENDING').values_list('part', flat=True)), {'MANAGER'})  # from the first step again

    def test_e20_failed_work_is_done_again(self):
        c = self.planned(1); self.ask(c, 'N'); self.vote(self.boss, c)
        first = self.order(self.agent, 'changes', c); second = self.order(self.agent, 'changes', c, before_ids=[str(first.id)])
        self.work(self.agent, second, 'START', 409)
        self.work(self.agent, first, 'START'); self.work(self.agent, first, 'DONE', result='디스크 오류', outcome='FAILED')
        self.work(self.agent, second, 'START', 409)
        self.work(self.agent, first, 'FOLLOW_UP', follow_up='REWORK', reason='디스크 교체 뒤 다시')
        self.work(self.agent, second, 'START', 409)
        self.finish(ChangeWorkOrder.objects.get(change=c, title__startswith='재작업'))
        self.work(self.agent, second, 'START')


class ReleaseFlows(FlowBase):
    def approved(self, number):
        ci = ConfigurationItem.objects.create(organization=self.org, ci_no=number, name=number, type='SERVER', portal_visible=True)
        c = self.received(ci=False, ci_ids=[str(ci.id)], impact=1, likelihood=1)
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', planned_start=iso(-1), planned_end=iso(3)); self.vote(self.boss, c)
        return c

    def packed(self):
        """A release with two approved changes whose work is done, taken to 배포."""
        a, b = self.approved('SV-1'), self.approved('SV-2')
        r = self.release(changes=0)
        for c in (a, b):
            r.refresh_from_db(); self.ok(self.post(self.manager, f'/api/v1/releases/{r.id}/changes', dict(change_id=str(c.id), expected_version=r.row_version)))
        for c in (a, b): self.finish(self.order(self.agent, 'changes', c))
        self.step(self.manager, r, 'BUILD', fields={'environment': 'PRODUCTION'}); self.assertEqual(r.status, 'BUILD')
        self.step(self.manager, r, 'BUILT', fields=BUILD); self.assertEqual(r.status, 'TESTING')
        self.step(self.manager, r, 'TESTED', test_result='FAIL', test_notes='로그인 실패'); self.assertEqual(r.status, 'BUILD')
        self.step(self.manager, r, 'BUILT', fields=BUILD); self.step(self.manager, r, 'TESTED', test_result='PASS', test_notes='통과')
        self.step(self.manager, r, 'APPROVE', 409); self.step(self.boss, r, 'APPROVE'); self.assertEqual(r.status, 'DEPLOYMENT')
        self.finish(self.order(self.manager, 'releases', r))
        return r, a, b

    def end(self, c):
        self.do(self.agent, c, 'COMPLETE', outcome='SUCCESSFUL'); self.do(self.boss, c, 'CLOSE', review_notes='적합', fields={'review_result': 'GOOD'})

    def test_e15_release_from_the_plan_to_the_review(self):
        r, a, b = self.packed()
        self.step(self.manager, r, 'DEPLOYED', outcome='SUCCESSFUL'); self.assertEqual(r.status, 'DEPLOY_REVIEW')
        self.step(self.manager, r, 'FINISH', 409, 'CHANGES_OPEN', review_notes='정상')
        self.end(a); self.step(self.manager, r, 'FINISH', 409, 'CHANGES_OPEN', review_notes='정상'); self.end(b)
        self.step(self.manager, r, 'FINISH', review_notes='정상'); self.assertEqual(r.status, 'CLOSED')

    def test_e21_the_result_of_each_change(self):
        r, a, b = self.packed()
        self.step(self.manager, r, 'DEPLOYED', outcome='PARTIAL', outcome_notes='SV-2 되돌림', backout_performed=True, failed_change_ids=[str(b.id)])
        self.do(self.agent, b, 'COMPLETE', 409, 'DEPLOY_FAILED', outcome='SUCCESSFUL')
        self.end(a); self.assertEqual(a.status, 'CLOSED')
        self.do(self.agent, b, 'COMPLETE', outcome='FAILED', outcome_notes='되돌림'); self.assertEqual(b.status, 'REVIEW')


class ServiceLevelFlows(FlowBase):
    contract, call, line, evaluation, last_month = (getattr(SlmStandardTests, name) for name in ('contract', 'call', 'line', 'evaluation', 'last_month'))

    def test_e13_monthly_evaluation(self):
        from . import slm
        slm.ensure(self.org); SlaKpiDefinition.objects.filter(organization=self.org, code='CSAT').update(period='MONTHLY')
        c = self.contract(); e = self.evaluation(c)
        go = lambda actor, action, expected=200, **data: self.call(actor, e, 'actions', expected, action=action, **data)
        self.call(self.manager, e, 'results', line_id=self.line(e, 'CSAT'), value='3.6', evidence='조사 결과')
        go(self.manager, 'SUBMIT'); go(self.manager, 'APPROVE', 409); go(self.admin, 'APPROVE')
        go(self.manager, 'REQUEST', summary='만족도 하락'); go(self.admin, 'FINALIZE')
        score = e.score
        self.call(self.manager, e, 'results', 409, line_id=self.line(e, 'CSAT'), value='5', evidence='x')
        self.call(self.admin, e, 'corrections', None, reason='산식 오류')
        rows = SlaEvaluation.objects.filter(contract=c, month=e.month)
        e.refresh_from_db()
        self.assertEqual((rows.count(), e.score), (2, score))

    def ok(self, response, status=200): return super().ok(response, response.status_code if status is None and response.status_code < 300 else status)


class OperatorFlows(FlowBase):
    def test_e18_a_policy_changes_for_new_records_only(self):
        self.assertEqual(self.screen(self.admin, '/console/policies').status_code, 200)
        old = self.request(); self.take(old); self.req(self.agent, old, 'FULFILL', reason='완료')
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='POLICY_APPROVER')
        row = self.ok(self.post(self.admin, '/api/v1/policies/request.unanswered', dict(values=dict(survey_days=10, survey_notice_days=2), reason='고객 요청')), 201)
        self.assertEqual(row['impact']['kept'], 1)
        row = self.ok(self.post(self.admin, f"/api/v1/policies/values/{row['id']}/submit", dict(expected_version=row['row_version'], confirmed=True)))
        path, body = f"/api/v1/policies/values/{row['id']}/decision", dict(expected_version=row['row_version'], decision='APPROVE', reason='확인')
        self.assertEqual(self.post(self.admin, path, body).json()['error']['code'], 'SELF_APPROVAL')
        self.assertEqual(self.ok(self.post(self.peer, path, body))['status'], 'APPLIED')
        new = self.request(); self.take(new); self.req(self.agent, new, 'FULFILL', reason='완료')
        catalog.close_unanswered(timezone.now() + timedelta(days=8)); old.refresh_from_db(); new.refresh_from_db()
        self.assertEqual((close_kind('SERVICE_REQUEST', old), new.status), ('미응답 종료', 'FULFILLED'))
        catalog.close_unanswered(timezone.now() + timedelta(days=11)); new.refresh_from_db()
        self.assertEqual(close_kind('SERVICE_REQUEST', new), '미응답 종료')

    def test_e22_two_customers(self):
        t = self.incident(); self.receive(t); c = self.change(); r = self.request()
        for url in (f'/api/v1/incidents/{t.id}', f'/work/incidents/{t.id}', f'/api/v1/changes/{c.id}', f'/work/changes/{c.id}', f'/portal/requests/{r.id}', f'/cis/{self.server.id}', f'/assets/{self.asset.id}'):
            self.assertEqual(self.screen(self.foreign, url).status_code, 404, url)
        for url in ('/work/incidents', f'/work/incidents?q={t.number}', '/api/v1/incidents', '/work/changes', '/api/v1/changes', f'/search?q={t.number}', '/cis', '/assets'):
            page = self.screen(self.foreign, url)
            self.assertIn(page.status_code, (200, 404), url)
            body = page.content.decode().replace(f'/search?q={t.number}', '').replace(f'value="{t.number}"', '')
            for hidden in (t.title, c.title, c.number, 'Mail'): self.assertNotIn(hidden, body, url)
        self.assertEqual(self.screen(self.foreign, '/api/v1/incidents').json()['items'], [])
        import io, zipfile
        book = self.screen(self.foreign, '/work/incidents?export=xlsx')
        self.assertEqual(book.status_code, 200)
        with zipfile.ZipFile(io.BytesIO(book.content)) as parts: text = ''.join(parts.read(n).decode('utf-8', 'ignore') for n in parts.namelist())
        self.assertIn('<sheetData', text)
        for hidden in (t.number, t.title): self.assertNotIn(hidden, text)

    def test_e23_somebody_leaves(self):
        records = [self.incident(), self.incident()]
        for t in records: self.receive(t)
        waiting = self.request('ASKED'); RequestApproval.objects.filter(ticket=waiting).update(approver=self.agent)
        UserProfile.objects.filter(person=self.agent).update(employee_id='E77')
        def feed(**more): return self.post(self.admin, '/api/v1/hr/sync', dict(records=[dict(employee_id='E77', status='TERMINATED')], reason='퇴직', **more))
        first = feed()
        if first.status_code != 200: self.assertEqual(first.json()['error']['code'], 'TOO_MANY_LEAVERS'); self.ok(feed(confirmed=True))
        self.agent.refresh_from_db(); self.assertFalse(self.agent.active)
        for t in records:
            t.refresh_from_db(); self.assertEqual((t.assignee_id, t.group_id), (None, self.group.id))
        self.assertEqual(RequestApproval.objects.get(ticket=waiting).approver_id, self.peer.id)
        self.assertEqual(self.mail(self.peer, '인계'), 1)
        told = Notification.objects.filter(recipient=self.manager, kind='WORK_ASSIGNED', body__contains=f'{self.agent.display_name}님의 인계로')  # everybody of the group hears it
        self.assertEqual(set(told.values_list('object_id', flat=True)), {t.id for t in records})
