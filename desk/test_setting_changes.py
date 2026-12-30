"""Settings changes approved by another person: trial, impact, start time, drift, undoing (ADR-085)."""
import time
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from . import metadata, services as s, setting_changes as changes, stage_actions
from .models import (BusinessCalendar, CiTypeAttribute, CommonCodeGroup, CommonCodeItem, CustomRoleGrant, Notification, ObjectAttribute, Organization, Person, PriorityRule, ProcessDefinition, ProcessVersion, RoleDefinition,
                     RoleGrant, SettingChange, SlaKpiDefinition, SLAPolicy, TimelinessPolicy, Tenant, TenantMember)
from .test_policies import in_force


class SettingChangeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name='Settings org')
        def person(name, *roles):
            found = Person.objects.create(user=User.objects.create_user(name), organization=cls.org, display_name=name)
            for role in roles: RoleGrant.objects.create(organization=cls.org, person=found, role=role)
            return found
        cls.admin = person('admin', 'ORG_ADMIN', 'SERVICE_MANAGER', 'SOLUTION_OPERATOR', 'CHANGE_MANAGER', 'CONFIGURATION_MANAGER')
        cls.second = person('second', 'ORG_ADMIN', 'SERVICE_MANAGER', 'SOLUTION_OPERATOR')
        cls.approver = person('approver', 'POLICY_APPROVER')
        cls.other_approver = person('approver2', 'POLICY_APPROVER')
        cls.agent = person('agent', 'AGENT')

    def setUp(self): in_force(self.org, self.admin, 'settings.approval', use='ON')

    def run_(self, person, operation, data, target=None, code=None):
        person = Person.objects.get(id=person.id)
        person._recent_auth = time.time()
        if code:
            with self.assertRaises(s.BusinessError) as refused: s.execute(person, operation, data, uuid.uuid4().hex, uuid.uuid4(), target)
            self.assertEqual(refused.exception.code, code, refused.exception.message)
            return None
        return s.execute(person, operation, data, uuid.uuid4().hex, uuid.uuid4(), target)[0]

    def ask(self, operation, data, target=None, person=None):
        """The command as the screen sends it; returns the change that is waiting."""
        return SettingChange.objects.get(id=self.run_(person or self.admin, operation, data, target)['setting_change'])

    def step(self, person, action, change, code=None, **data):
        change.refresh_from_db()
        out = self.run_(person, 'stc_' + action, dict(expected_version=change.row_version, **data), str(change.id), code)
        change.refresh_from_db()
        return out

    def submit(self, change, code=None, person=None, **data): return self.step(person or change.created_by, 'submit', change, code, **{'reason': '운영 기준', 'confirmed': True, **data})
    def decide(self, change, code=None, person=None, decision='APPROVE', reason='확인'): return self.step(person or self.approver, 'decide', change, code, decision=decision, reason=reason)

    def approve(self, change):
        self.submit(change)
        self.decide(change)
        self.assertEqual(change.status, 'APPLIED')
        return change

    def undo(self, change):
        return self.approve(SettingChange.objects.get(id=self.step(self.admin, 'revert', change, reason='원래대로')['id']))

    def matrix(self, value): return dict(process='INCIDENT', matrix=[[value] * 3 for _ in range(3)], reason='표 변경')
    def priorities(self): return set(PriorityRule.objects.filter(organization=self.org).values_list('priority', flat=True))

    def sla(self, minutes, calendar=None):
        calendar = calendar or BusinessCalendar.objects.filter(organization=self.org).first() or BusinessCalendar.objects.create(organization=self.org, name='평일', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=[])
        return dict(name='P1', calendar_id=str(calendar.id), priority=1, response_minutes=minutes, resolution_minutes=240, warning_percent=80, pause_on_pending=True)

    # -------------------------------------------------------------- the way of a change

    def test_nothing_changes_before_another_person_approves(self):
        change = self.ask('sla_policy', self.sla(30))
        self.assertEqual((SLAPolicy.objects.count(), change.status), (0, 'DRAFT'))
        self.submit(change)
        self.assertEqual((change.status, Notification.objects.filter(subject__startswith='[설정 변경 승인 요청]').count(), SLAPolicy.objects.count()), ('REVIEW', 2, 0))
        self.decide(change, 'FORBIDDEN', person=self.agent)
        self.decide(change)
        self.assertEqual((change.status, SLAPolicy.objects.get().response_minutes), ('APPLIED', 30))

    def test_nobody_approves_their_own_change_and_a_refusal_needs_a_reason(self):
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='POLICY_APPROVER')
        change = self.ask('sla_policy', self.sla(30))
        self.submit(change, 'FORBIDDEN', person=self.second)
        self.submit(change)
        self.decide(change, 'SELF_APPROVAL', person=self.admin)
        self.decide(change, decision='REJECT', reason='근거 부족')
        self.assertEqual((change.status, SLAPolicy.objects.count()), ('REJECTED', 0))
        self.decide(change, 'INVALID_STATE')

    def test_a_mistake_is_told_when_it_is_made(self):
        self.run_(self.admin, 'sla_policy', {**self.sla(30), 'response_minutes': 999}, code='INVALID_SLA_POLICY')
        self.run_(self.agent, 'sla_policy', self.sla(30), code='FORBIDDEN')
        self.assertFalse(SettingChange.objects.exists())

    def test_the_same_values_are_no_change(self):
        self.approve(self.ask('rule_priority', self.matrix(3)))
        self.run_(self.admin, 'rule_priority', self.matrix(3), code='NOTHING_CHANGED')

    def test_one_change_of_a_setting_waits_at_a_time(self):
        self.approve(self.ask('rule_priority', self.matrix(3)))
        change = self.ask('rule_priority', self.matrix(2))
        self.run_(self.second, 'rule_priority', self.matrix(1), code='SETTING_WAITING')
        self.step(self.admin, 'cancel', change, reason='필요 없음')
        self.ask('rule_priority', self.matrix(1), person=self.second)

    def test_what_was_approved_is_what_happens(self):
        self.approve(self.ask('rule_priority', self.matrix(3)))
        change = self.ask('rule_priority', self.matrix(2))
        self.submit(change)
        PriorityRule.objects.filter(organization=self.org, impact=1, urgency=1).update(priority=4)
        self.decide(change, 'SETTING_CHANGED')
        self.assertEqual((change.status, self.priorities()), ('REVIEW', {3, 4}))

    def test_it_is_applied_at_the_start_time(self):
        change = self.ask('sla_policy', self.sla(30))
        self.submit(change, 'INVALID_DATETIME', starts_at=(timezone.now() - timedelta(hours=1)).isoformat())
        self.submit(change, starts_at=(timezone.now() + timedelta(hours=5)).isoformat())
        self.decide(change)
        self.assertEqual((change.status, changes.apply_due(), SLAPolicy.objects.count()), ('APPROVED', 0, 0))
        self.assertEqual((changes.apply_due(timezone.now() + timedelta(hours=6)), SLAPolicy.objects.count()), (1, 1))
        change.refresh_from_db()
        self.assertEqual(change.status, 'APPLIED')

    def test_a_failure_at_the_start_time_is_told_and_changes_nothing(self):
        change = self.ask('sla_policy', self.sla(30))
        self.submit(change, starts_at=(timezone.now() + timedelta(hours=5)).isoformat())
        self.decide(change)
        Person.objects.filter(id=self.admin.id).update(active=False)
        changes.apply_due(timezone.now() + timedelta(hours=6))
        change.refresh_from_db()
        self.assertEqual((change.status, SLAPolicy.objects.count(), Notification.objects.filter(subject__startswith='[설정 변경 적용 실패]').count()), ('FAILED', 0, 1))

    def test_rights_are_looked_at_again_when_it_applies(self):
        change = self.ask('sla_policy', self.sla(30))
        self.submit(change)
        RoleGrant.objects.filter(person=self.admin, role='SERVICE_MANAGER').delete()
        self.decide(change, 'FORBIDDEN')

    def test_the_impact_is_confirmed(self):
        role = RoleDefinition.objects.create(organization=self.org, code='HELPER', name='보조', permissions=['service.work'])
        CustomRoleGrant.objects.create(organization=self.org, role=role, person=self.agent, active=True)
        change = self.ask('manage_role_save', dict(code='HELPER', name='보조', description='', permissions=[], active=True, expected_version=1, reason='축소'), str(role.id))
        self.assertEqual(change.impact, dict(new=1, kept=0, unit='명'))
        self.submit(change, 'IMPACT_NOT_CONFIRMED', confirmed=False)
        self.approve(change)
        role.refresh_from_db()
        self.assertEqual(role.permissions, [])
        self.undo(change)
        role.refresh_from_db()
        self.assertEqual(role.permissions, ['service.work'])

    def test_switched_off_everything_applies_at_once(self):
        in_force(self.org, self.admin, 'settings.approval', use='OFF')
        self.run_(self.admin, 'sla_policy', self.sla(30))
        self.assertEqual((SLAPolicy.objects.count(), SettingChange.objects.count()), (1, 0))

    def test_without_a_second_person_it_cannot_be_switched_on(self):
        RoleGrant.objects.filter(role='POLICY_APPROVER').delete()
        from .policy_rules import POLICIES
        self.assertIn('정책 승인자', POLICIES['settings.approval']['ready'](self.org, {'use': 'ON'}))
        self.submit(self.ask('sla_policy', self.sla(30)), 'NO_APPROVER')

    def test_the_customer_that_was_chosen_gets_the_value(self):
        from . import tenancy
        Tenant.objects.create(organization=self.org, code='BASE', name='기본', is_default=True) if not Tenant.objects.filter(organization=self.org).exists() else None
        other = Tenant.objects.create(organization=self.org, code='B', name='고객 B')
        data, admin = self.sla(20), Person.objects.get(id=self.admin.id)
        admin._recent_auth = time.time()
        TenantMember.objects.create(organization=self.org, tenant=other, person=admin)
        with tenancy.acting(admin, other.id): out = s.execute(admin, 'sla_policy', data, uuid.uuid4().hex, uuid.uuid4())[0]
        change = SettingChange.objects.get(id=out['setting_change'])
        base = Tenant.objects.get(organization=self.org, is_default=True)
        TenantMember.objects.create(organization=self.org, tenant=base, person=self.other_approver)
        with tenancy.acting(self.other_approver, base.id): self.assertFalse(changes.visible(self.other_approver).exists())  # of a customer they do not handle
        self.approve(change)
        self.assertEqual((change.tenant, SLAPolicy.objects.get().tenant), (other, other))

    # -------------------------------------------------------------- undoing

    def test_versions_that_are_never_edited_are_published_again(self):
        self.approve(self.ask('sla_policy', self.sla(30)))
        first = SettingChange.objects.get()
        self.step(self.admin, 'revert', first, 'NOTHING_BEFORE', reason='원래대로')
        change = self.approve(self.ask('sla_policy', self.sla(60)))
        self.step(self.admin, 'revert', first, 'SETTING_CHANGED', reason='먼저 것부터')
        self.assertEqual([line[1:] for line in change.lines if '응답' in line[1]], [['응답 목표(분)', '30', '60']])
        self.assertFalse([line for line in change.lines if line[2] == line[3]])
        self.undo(change)
        self.assertEqual(list(SLAPolicy.objects.order_by('version').values_list('version', 'response_minutes')), [(1, 30), (2, 60), (3, 30)])
        change.refresh_from_db()
        self.assertEqual(change.status, 'PAST')

    def test_new_rows_are_compared_by_what_they_say(self):
        def rows(first, second): return [dict(model='MetaDomain', id='d', before=None, after={'id': 'd', 'code': 'X'}), *(dict(model='MetaDomainValue', id=i, before=None, after={'id': i, 'domain_id': 'd', 'label': label}) for i, label in (first, second))]
        self.assertEqual(changes._meaning(rows(('a', '가'), ('b', '나'))), changes._meaning(rows(('c', '나'), ('e', '가'))))
        self.assertNotEqual(changes._meaning(rows(('a', '가'), ('b', '나'))), changes._meaning(rows(('a', '가'), ('b', '다'))))

    def test_one_change_of_a_policy_waits_at_a_time(self):
        self.ask('sla_policy', self.sla(30))
        self.run_(self.admin, 'sla_policy', self.sla(45), code='SETTING_WAITING')
        self.ask('sla_policy', dict(self.sla(45), name='P2', priority=2))

    def test_every_kind_of_setting_is_held_applied_and_undone(self):
        """The tables each command writes are the ones that are compared, and the earlier values come back."""
        group = CommonCodeGroup.objects.create(organization=self.org, code='AREA', name='영역', row_version=1)
        CommonCodeItem.objects.create(organization=self.org, group=group, code='A', label='가')
        kpi = SlaKpiDefinition.objects.create(organization=self.org, code='K1', name='지표', measure='MANUAL', updated_by=self.admin)
        TimelinessPolicy.objects.create(organization=self.org, ticket_type='INCIDENT', version=1, name='적기', basis='RECEIPT', target_minutes=60, published_by=self.admin, reason='처음')
        from .ci_attributes import ensure
        ensure(self.org)
        attribute = CiTypeAttribute.objects.filter(organization=self.org).first()
        item = dict(description='', sort_order=0, active=True)
        cases = [
            ('code_group', str(group.id), dict(code='AREA', name='새 이름', description='', active=True, expected_version=1, reason='변경'), lambda: CommonCodeGroup.objects.get(id=group.id).name),
            ('code_items', str(group.id), dict(items=[dict(item, code='A', label='나'), dict(item, code='B', label='다')], reason='변경'), lambda: list(CommonCodeItem.objects.filter(group=group, active=True).order_by('code').values_list('label', flat=True))),
            ('slm_kpidef_update', str(kpi.id), dict(name='새 지표'), lambda: SlaKpiDefinition.objects.get(id=kpi.id).name),
            ('kpi_policy', None, dict(name='적기', ticket_type='INCIDENT', basis='RECEIPT', target_minutes=90, expected_version=1, reason='변경'), lambda: TimelinessPolicy.objects.order_by('-version').first().target_minutes),
            ('cmdb_type_attr_update', str(attribute.id), dict(label='새 항목'), lambda: CiTypeAttribute.objects.get(id=attribute.id).label),
            ('obj_attribute', 'INCIDENT', dict(key='floor', label='층', type='text', required=False, active=True, options={}, position=0, expected_version=0, reason='추가'), lambda: ObjectAttribute.objects.filter(organization=self.org, key='floor', active=True).count()),
        ]
        ignored = {'desk_auditevent', 'desk_outboxevent', 'desk_settingchange', 'desk_notification', 'desk_idempotencyrecord'}
        for operation, target, data, read in cases:
            with self.subTest(operation):
                before = read()
                metadata.ensure(self.org)
                if operation == 'code_items': data['expected_version'] = CommonCodeGroup.objects.get(id=group.id).row_version
                if operation in ('slm_kpidef_update', 'cmdb_type_attr_update'): data['expected_version'] = (kpi if operation[0] == 's' else attribute).row_version
                with CaptureQueriesContext(connection) as queries: change = self.ask(operation, data, target)
                written = {q['sql'].split('"')[1] for q in queries if q['sql'].startswith(('INSERT', 'UPDATE', 'DELETE'))} - ignored
                self.assertLessEqual(written, {changes._model(m)._meta.db_table for m in changes.OPS[operation][2]})
                self.assertTrue(change.lines)
                self.assertEqual(read(), before)
                self.approve(change)
                self.assertNotEqual(read(), before)
                self.undo(change)
                self.assertEqual(read(), before)

    def test_a_workflow_is_published_after_its_review_and_undone_in_one_step(self):
        value, _ = stage_actions.install(self.admin, 'INCIDENT', '처음', uuid.uuid4())
        first = value.published
        def name(): return next(n['label'] for n in ProcessDefinition.objects.get(id=value.id).published.graph['nodes'] if n.get('status') == 'IN_PROGRESS')
        old = name()
        for n in value.draft['nodes']:
            if n.get('status') == 'IN_PROGRESS': n['label'] = '조치'
        value.draft_author = self.admin; value.row_version += 1; value.save()
        self.run_(self.admin, 'flow_publish', dict(expected_version=value.row_version, reason='이름 변경'), str(value.id), 'REVIEW_REQUIRED')
        self.run_(self.second, 'flow_review', dict(expected_version=value.row_version, reason='확인'), str(value.id))
        change = self.ask('flow_publish', dict(expected_version=value.row_version, reason='이름 변경'), str(value.id))
        self.assertEqual(name(), old)
        self.assertTrue(any('조치' in line[3] for line in change.lines), change.lines)
        self.submit(change)  # reviewed already: no second approval
        self.assertEqual((change.status, name()), ('APPLIED', '조치'))
        self.undo(change)
        value.refresh_from_db()
        self.assertEqual((name(), value.published.version, value.published.graph == ProcessVersion.objects.get(id=first.id).graph, value.published.reviewed_by), (old, 3, True, self.approver))

    # -------------------------------------------------------------- the two values set at once

    def test_two_settings_of_the_workflow_change_without_publishing(self):
        def stages(key, action): return [st for st, found in stage_actions.rules(self.org, key).items() if action in found]
        self.assertEqual((stages('INCIDENT', 'KB_REGISTER'), stages('CHANGE', 'INCIDENT')), (['CLOSED'], ['POST_APPROVAL', 'REVIEW']))
        in_force(self.org, self.admin, 'knowledge.register', stage='WORK', at_done='ON', times=2)
        in_force(self.org, self.admin, 'change.failure', incident='OFF')
        self.assertEqual((set(stages('INCIDENT', 'KB_REGISTER')), stages('CHANGE', 'INCIDENT')), ({'IN_PROGRESS', 'PENDING', 'CLOSED'}, []))

    # -------------------------------------------------------------- pages

    def test_the_api_answers_202_and_a_repeated_request_asks_once(self):
        import json
        c = Client(); c.force_login(self.admin.user)
        body, key = json.dumps(self.sla(30)), uuid.uuid4().hex
        answers = [c.post('/api/v1/sla/policies', body, content_type='application/json', HTTP_IDEMPOTENCY_KEY=key) for _ in range(2)]
        self.assertEqual([a.status_code for a in answers], [202, 202], answers[0].content)
        self.assertEqual((answers[0].json()['setting_change'], SettingChange.objects.count(), SLAPolicy.objects.count()), (answers[1].json()['setting_change'], 1, 0))

    def test_a_calendar_has_no_earlier_value(self):
        change = self.approve(self.ask('sla_calendar', dict(name='교대', timezone='Asia/Seoul', weekdays=[0, 1], starts_at='09:00', ends_at='18:00', holidays=[])))
        self.step(self.admin, 'revert', change, 'NOTHING_BEFORE', reason='원래대로')

    def test_pages(self):
        change = self.ask('sla_policy', self.sla(30))
        def page(person, path='', status=200):
            c = Client(); c.force_login(person.user)
            r = c.get('/console/setting-changes' + path, follow=True)
            self.assertEqual(r.status_code, status, r.content[:300])
            return r.content.decode()
        self.assertIn('응답·해결 목표', page(self.admin))
        self.assertIn('setting-submit', page(self.admin, f'/{change.id}'))
        self.submit(change)
        self.assertIn('setting-decide', page(self.approver, f'/{change.id}'))
        self.assertNotIn('setting-decide', page(self.second, f'/{change.id}'))
        page(self.agent, status=403)
        self.decide(change)
        self.assertIn('setting-revert', page(self.admin, f'/{change.id}'))
        self.assertIn('응답 목표(분)', page(self.admin, f'/{change.id}'))
        page(self.admin, '?status=all&family=SLA')
