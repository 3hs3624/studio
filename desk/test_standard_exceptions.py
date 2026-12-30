"""표준 예외 (C-49~C-53, ADR-101): asked for, approved by an approval line, used in scope and time, brought back to the standard."""
import json
import uuid
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth.models import User
from django.db import DatabaseError, transaction
from django.test import Client, TestCase, override_settings
from django.utils import timezone

from . import policies, standard_checks, standard_exceptions as exceptions, standard_process
from .models import (ChangeRequest, CommonCodeGroup, ExceptionLog, Group, Notification, NumberCounter, ObjectAttribute, Organization, Person, PolicyValue, ProcessDefinition,
                     ProcessVersion, RoleGrant, StandardException)
from .test_policies import in_force

DEADLINE = dict(days=30, cab_days=3, remind_days=1, return_late='ON')


def lines_of(organization, author, reviewer):
    """The four approval lines of the standard package, published."""
    from . import process_engine as engine
    for code, (name, kind, grade, roles) in standard_process.EXCEPTION_LINES.items():
        graph = engine.validate(author, 'APPROVAL', standard_process.approval_line(kind, grade, roles))
        row = ProcessDefinition.objects.create(organization=organization, kind='APPROVAL', code=code, name=name, draft=graph, draft_author=author)
        row.published = ProcessVersion.objects.create(organization=organization, definition=row, version=1, graph=graph, digest=engine.digest(graph), published_by=author, reviewed_by=reviewer, reason='시험')
        row.save()


class Base(TestCase):
    @classmethod
    def person(cls, name, *roles, org=None):
        org = org or cls.org
        found = Person.objects.create(user=User.objects.create_user(name), organization=org, display_name=name)
        for role in roles: RoleGrant.objects.create(organization=org, person=found, role=role)
        return found

    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name='Exception org')
        cls.admin = cls.person('admin', 'ORG_ADMIN')
        cls.builder = cls.person('builder', 'ORG_ADMIN')
        cls.keeper = cls.person('keeper', 'STANDARD_MANAGER')
        cls.approver = cls.person('approver', 'POLICY_APPROVER')
        cls.owner = cls.person('owner', 'SERVICE_OWNER')
        cls.employee = cls.person('employee')
        lines_of(cls.org, cls.admin, cls.builder)

    def client_of(self, person):
        c = Client(); c.force_login(person.user)
        return c

    def post(self, person, path, expected=200, **given):
        r = self.client_of(person).post('/api/v1/' + path, json.dumps(given), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code if isinstance(expected, int) else r.json()['error']['code'], expected, r.content.decode())
        return r.json()

    def ask(self, expected=201, person=None, days=60, **given):
        today = timezone.localdate()
        body = dict(kind='SET', grade='MAJOR', standards='C-30', standard_text='1~20', applied_text='승인 기한 30영업일', reason='고객 결재 주기가 깁니다.', alternatives='위임을 검토했으나 맞지 않습니다.', risk='매주 확인합니다.', scope='변경 승인',
                    environments=[], starts_on=today.isoformat(), expires_on=(today + timedelta(days=days)).isoformat(), responsible_id=str(self.builder.id))
        made = self.post(person or self.admin, 'standard-exceptions', expected, **{**body, **given})
        return StandardException.objects.get(id=made['id']) if expected == 201 else made

    def policy(self, expected=201, **given): return self.ask(expected, policy_key='approval.deadline', policy_values=DEADLINE, **given)

    def act(self, person, row, action, expected=200, **given):
        row.refresh_from_db()
        out = self.post(person, f'standard-exceptions/{row.id}' + (f'/{action}' if action else ''), expected, expected_version=row.row_version, **given)
        row.refresh_from_db()
        return out

    def paper(self, row, version='', person=None): return self.act(person or self.admin, row, 'documents', kind='CONFIG', name='설정 정의서', version=version, place='4.3', address='https://docs.example.com/1')

    def vote(self, person, row, decision='APPROVE', expected=200, **given): return self.act(person, row, 'decision', expected, decision=decision, **given)

    def approved(self, **given):
        row = self.policy(**given)
        self.paper(row, 'v1.1')
        self.act(self.admin, row, 'submit')
        for person in (self.keeper, self.approver, self.owner): self.vote(person, row)
        self.assertEqual(row.status, 'APPROVED')
        return row

    def applied(self, **given):
        row = self.approved(**given)
        self.act(self.admin, row, 'value')
        self.act(self.admin, row, 'complete', test_result='기한 30영업일 확인')
        return row

    def told(self, person, text): return Notification.objects.filter(recipient=person, subject__contains=text).count()

    def on(self, **values):
        in_force(self.org, self.admin, 'exception.check', **{**dict(when=['SAVE', 'PACKAGE'], targets=['FLOW', 'LINE', 'SCREEN', 'CODE']), **values})


class RequestTests(Base):
    def test_a_value_outside_the_range_needs_an_exception(self):
        """E-25: refused, asked for, three approvals, used, and only this value."""
        refused = self.post(self.admin, 'policies/approval.deadline', 422, values=DEADLINE, reason='늘림')['error']
        self.assertEqual((refused['code'], refused['details']['exception_allowed']), ('OUT_OF_RANGE', True))
        self.assertIn('C-30', refused['details']['standard'])
        page = self.client_of(self.admin).get(refused['details']['exception_url'])
        self.assertContains(page, 'value="30"')
        row = self.policy()
        self.assertTrue(row.number.startswith('EXC-'))
        self.act(self.admin, row, 'submit', 'DOCUMENT_REQUIRED')
        self.paper(row)
        self.act(self.admin, row, 'submit')
        self.vote(self.admin, row, expected=403)
        self.vote(self.builder, row, expected=403)  # who builds it does not approve it either
        self.vote(self.approver, row, expected=403)  # not yet the turn
        self.vote(self.keeper, row)
        self.assertEqual((row.status, self.told(self.approver, '결재 요청')), ('REVIEW', 1))
        self.vote(self.keeper, row, expected=403)
        self.vote(self.approver, row)
        self.vote(self.owner, row)
        self.assertEqual(row.status, 'APPROVED')
        self.act(self.admin, row, 'complete', 'DOCUMENT_VERSION_REQUIRED', test_result='확인')
        document = row.documents.get()
        self.act(self.admin, row, 'documents', document_id=str(document.id), kind='CONFIG', name='설정 정의서', version='v1.2', place='4.3', address='https://docs.example.com/1')
        self.act(self.admin, row, 'complete', 'VALUE_NOT_APPLIED', test_result='확인')
        self.act(self.admin, row, 'value')
        self.assertEqual(policies.value(self.org, 'approval.deadline', 'days'), 30)
        self.assertEqual(PolicyValue.objects.get(key='approval.deadline', status='APPLIED').exception, row)
        self.act(self.admin, row, 'complete', test_result='확인')
        self.assertEqual((row.status, self.told(self.keeper, '적용 완료')), ('APPLIED', 1))
        self.post(self.admin, 'policies/approval.deadline', 'OUT_OF_RANGE', values={**DEADLINE, 'days': 31}, reason='더 늘림')
        page = self.client_of(self.admin).get('/console/policies').content.decode()
        self.assertIn(row.number, page)
        self.assertContains(self.client_of(self.admin).get('/console/policies/approval.deadline'), f'표준 예외 {row.number}')

    def test_the_approved_value_can_be_saved_on_the_policy_screen(self):
        row = self.approved()
        out = self.post(self.admin, 'policies/approval.deadline', 201, values=DEADLINE, reason=row.number)
        out = self.post(self.admin, f"policies/values/{out['id']}/submit", expected_version=out['row_version'], confirmed=True)
        self.assertEqual((out['status'], policies.value(self.org, 'approval.deadline', 'days')), ('APPLIED', 30))

    def test_what_can_never_be_left_and_what_is_no_exception(self):
        self.assertFalse(self.ask('NO_EXCEPTION', standards='C-09')['error']['details']['exception_allowed'])
        self.ask('INVALID_FIELD', standards=' ')
        self.ask('MAJOR_REQUIRED', standards='P-13', grade='NORMAL')
        self.ask('NOT_EXCEPTION', policy_key='approval.deadline', policy_values={**DEADLINE, 'days': 10})
        self.ask('EXCEPTION_TOO_LONG', days=300)
        self.ask(kind='DEV', days=300)
        self.ask(403, person=self.employee)
        self.policy()
        self.policy('EXCEPTION_OPEN')

    def test_a_normal_development_needs_one_approval(self):
        """E-26: no submission without a document, no completion without versions and the release."""
        row = self.ask(kind='DEV', grade='NORMAL', standards='G-40', environments=['production'], applied_text='목록에 사진을 함께 보임')
        self.act(self.admin, row, 'submit', 'DOCUMENT_REQUIRED')
        self.paper(row, 'v1.0')
        self.act(self.admin, row, 'submit')
        self.act(self.admin, row, '', 'INVALID_STATE', **self.body(row))
        self.vote(self.keeper, row)
        self.assertEqual(row.status, 'APPROVED')
        self.act(self.admin, row, 'complete', 'RELEASE_REQUIRED', test_result='확인')
        self.act(self.admin, row, 'complete', test_result='확인', references='REL-2026-000001')
        self.act(self.keeper, row, 'documents/check', document_id=str(row.documents.get().id))
        self.assertEqual(row.documents.get().checked_by, self.keeper)
        self.act(self.admin, row, 'close', 'INVALID_FIELD', result='RETURNED', note='표준 목록으로 교체')
        self.act(self.admin, row, 'close', result='RETURNED', note='표준 목록으로 교체', document_version='설계서 v1.3')
        self.assertEqual((row.status, row.result), ('CLOSED', 'RETURNED'))
        self.act(self.admin, row, 'documents', 'INVALID_STATE', kind='CONFIG', name='x', place='x', address='x')

    def body(self, row):
        return dict(kind=row.kind, grade=row.grade, standards=row.standards, **{k: getattr(row, k) for k in exceptions.TEXTS}, environments=row.environments, starts_on=row.starts_on.isoformat(), expires_on=row.expires_on.isoformat(), responsible_id=str(row.responsible_id))

    def test_refusal_withdrawal_and_correction(self):
        row = self.policy()
        self.paper(row)
        self.act(self.admin, row, 'submit')
        self.act(self.keeper, row, 'withdraw', 403, reason='x')
        self.act(self.admin, row, 'withdraw', reason='범위 수정')
        self.assertEqual(row.status, 'DRAFT')
        self.assertEqual([self.told(x, '표준 예외 회수') for x in (self.keeper, self.approver, self.owner, self.builder, self.admin)], [1, 0, 0, 1, 0])  # N-87: who was asked, not who comes later
        self.act(self.admin, row, '', **{**self.body(row), 'scope': '변경 승인(1등급)', 'policy_key': row.policy_key, 'policy_values': row.policy_values})
        self.act(self.admin, row, 'submit')
        self.vote(self.keeper, row, 'REJECT', 'INVALID_FIELD')
        self.vote(self.keeper, row, 'REJECT', reason='대안 보완')
        self.assertEqual((row.status, self.told(self.admin, '승인 반려')), ('DRAFT', 1))
        self.assertEqual(list(row.logs.order_by('created_at').values_list('action', flat=True)), ['CREATED', 'DOCUMENT', 'SUBMITTED', 'WITHDRAWN', 'UPDATED', 'SUBMITTED', 'REJECTED'])
        with self.assertRaises(DatabaseError), transaction.atomic(): ExceptionLog.objects.filter(exception=row).update(note='고침')

    def test_nobody_decides_in_two_steps(self):
        RoleGrant.objects.create(organization=self.org, person=self.keeper, role='POLICY_APPROVER')
        row = self.policy(); self.paper(row); self.act(self.admin, row, 'submit')
        self.vote(self.keeper, row)
        self.vote(self.keeper, row, expected=403)
        self.vote(self.approver, row)

    def test_without_a_line_nothing_is_submitted(self):
        ProcessDefinition.objects.filter(code='STD_EXC_SET_MAJOR').update(active=False)
        row = self.policy(); self.paper(row)
        self.act(self.admin, row, 'submit', 'EXCEPTION_LINE_REQUIRED')

    def test_the_urgent_way(self):
        RoleGrant.objects.create(organization=self.org, person=self.admin, role='AGENT')  # who sees changes
        change = ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='긴급', description='x', type='EMERGENCY', risk='HIGH', status='ASSESSMENT', requested_by=self.admin, group=Group.objects.create(organization=self.org, name='Desk', code='DESK'))
        self.policy(404, urgent=True, change='CHG-9')
        row = self.policy(urgent=True, change='CHG-1')
        self.paper(row)
        self.act(self.admin, row, 'first')
        self.assertEqual(policies.value(self.org, 'approval.deadline', 'days'), 30)
        self.act(self.admin, row, 'close', 'INVALID_STATE', result='CANCELLED', note='x')
        exceptions.urgent(timezone.now() + timedelta(days=6))
        exceptions.urgent(timezone.now() + timedelta(days=6))
        self.assertEqual(self.told(self.admin, '상신 기한 초과'), 1)
        self.act(self.admin, row, 'submit')
        self.vote(self.keeper, row, 'REJECT', reason='근거 부족')
        self.assertEqual((row.status, policies.value(self.org, 'approval.deadline', 'days')), ('DRAFT', 0))  # as it was before, although 0 may no longer be chosen
        self.assertIsNone(row.first_applied_at)
        self.assertEqual(change.status, 'ASSESSMENT')


class TimeTests(Base):
    def late(self, row, days=1):
        StandardException.objects.filter(id=row.id).update(starts_on=timezone.localdate() - timedelta(days=90), expires_on=timezone.localdate() - timedelta(days=days))
        row.refresh_from_db()

    def test_notice_before_the_end_and_after_it(self):
        row = self.applied(days=20)
        exceptions.expiry(); exceptions.expiry()
        self.assertEqual([self.told(x, '만료 예정') for x in (self.admin, self.builder, self.keeper, self.owner)], [1, 1, 1, 0])
        self.late(row)
        exceptions.expiry(); exceptions.expiry()
        row.refresh_from_db()
        self.assertEqual((row.status, self.told(self.owner, '기한 초과')), ('EXPIRED', 1))
        self.assertEqual(policies.value(self.org, 'approval.deadline', 'days'), 30)
        self.post(self.admin, 'policies/approval.deadline', 'EXCEPTION_EXPIRED', values={**DEADLINE, 'days': 10}, reason='줄임')
        self.act(self.admin, row, 'close', result='RETURNED', note='복귀', document_version='v1.3')
        self.assertEqual(policies.value(self.org, 'approval.deadline', 'days'), 2)

    def test_the_value_returns_by_itself_when_the_policy_says_so(self):
        in_force(self.org, self.admin, 'exception.period', setting_months=6, develop_months=12, notice_days=30, after='REVERT', review_from=2)
        row = self.applied()
        self.late(row)
        exceptions.expiry()
        row.refresh_from_db()
        self.assertEqual((row.status, row.result, policies.value(self.org, 'approval.deadline', 'days')), ('CLOSED', 'RETURNED', 2))

    def test_extension(self):
        row = self.applied()
        until = (row.expires_on + timedelta(days=30)).isoformat()
        self.act(self.admin, row, 'extension', 'EXCEPTION_TOO_LONG', expires_on=(row.expires_on + timedelta(days=400)).isoformat(), reason='x', keep_reason='x')
        self.act(self.admin, row, 'extension', expires_on=until, reason='계속 필요', keep_reason='결재 주기가 그대로')
        for person in (self.keeper, self.approver, self.owner): self.vote(person, row)
        self.assertEqual((row.status, row.extensions, row.expires_on.isoformat()), ('APPLIED', 1, until))
        until = (row.expires_on + timedelta(days=30)).isoformat()
        self.act(self.admin, row, 'extension', 'INVALID_FIELD', expires_on=until, reason='x', keep_reason='x')  # the second one also says whether the standard should change
        self.act(self.admin, row, 'extension', expires_on=until, reason='x', keep_reason='x', revision='범위를 늘리는 개정 검토')
        self.vote(self.keeper, row, 'REJECT', reason='표준으로 복귀')
        self.assertEqual((row.status, row.extensions), ('APPLIED', 1))


class ScreenTests(Base):
    def test_who_opens_what(self):
        row = self.policy(); self.paper(row); self.act(self.admin, row, 'submit')
        for person, code in ((self.admin, 200), (self.keeper, 200), (self.approver, 200), (self.employee, 403)): self.assertEqual(self.client_of(person).get('/console/standard-exceptions').status_code, code, person)
        self.assertEqual(self.client_of(self.employee).get(f'/standard-exceptions/{row.id}').status_code, 404)
        self.vote(self.keeper, row); self.vote(self.approver, row)
        page = self.client_of(self.owner).get(f'/standard-exceptions/{row.id}')  # decides without entering the console
        self.assertContains(page, '승인 · 반려')
        self.assertContains(self.client_of(self.owner).get('/tasks/approvals', follow=True), row.number)
        self.assertRedirects(self.client_of(self.admin).get(f'/standard-exceptions/{row.id}'), f'/console/standard-exceptions/{row.id}')

    def test_the_ledger(self):
        row = self.applied()
        r = self.client_of(self.admin).get('/console/standard-exceptions?stage=all&format=csv')
        lines = r.content.decode('utf-8-sig').split('\n')
        self.assertEqual(lines[0].strip().split(','), exceptions.LEDGER)
        self.assertIn(row.number, r.content.decode('utf-8-sig'))
        for query in ('', '?stage=late', '?stage=APPLIED&kind=SET&q=EXC', '?tab=differences', '?new=1&covers=CODE:X&standards=G-40&text=abc'):
            self.assertEqual(self.client_of(self.admin).get('/console/standard-exceptions' + query).status_code, 200, query)


class CheckTests(Base):
    """C-53 against an installed standard package."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        from .packages import mutate
        for role in ('SERVICE_MANAGER', 'CHANGE_MANAGER', 'CONFIGURATION_MANAGER'): RoleGrant.objects.create(organization=cls.org, person=cls.admin, role=role)
        reviewer = cls.person('reviewer', 'ORG_ADMIN', 'SOLUTION_OPERATOR')
        body = dict(code=standard_process.CODE, reason='표준 적용')
        mutate(reviewer, 'pkg_std_review', body, uuid.uuid4(), None)
        out, _ = mutate(cls.admin, 'pkg_std_install', dict(body, expected_version=0), uuid.uuid4(), None)
        assert out['applied'], [r for r in out['results'] if r['status'] == 'FAILED']
        cls.reviewer = reviewer

    def setUp(self):
        from .access_cache import clear
        clear()
        in_force(self.org, self.admin, 'settings.approval', use='OFF')

    def items(self, code, change):
        group = CommonCodeGroup.objects.get(organization=self.org, code=code)
        rows = [dict(code=i.code, label=i.label, description=i.description, sort_order=i.sort_order, active=i.active) for i in group.items.all()]
        return dict(items=change(rows), expected_version=group.row_version, reason='바꿈'), group

    def save_items(self, change, expected=200, code='STD_FIX_KIND'):
        body, group = self.items(code, change)
        return self.post(self.admin, f'admin/code-groups/{group.id}/items', expected, **body)

    def test_a_fresh_installation_is_the_standard(self):
        self.assertEqual(standard_checks.differences(self.org), [])
        self.assertContains(self.client_of(self.admin).get('/console/standard-exceptions?tab=differences'), '표준과 다른 곳이 없습니다')
        self.assertTrue(all(r['standard'] in ('표준값', '') for r in policies.listing(self.admin) if r['key'] != 'settings.approval'))  # switched off in setUp

    def test_saving_something_that_leaves_the_standard(self):
        rename = lambda rows: [dict(r, label='잠정') if r['code'] == 'TEMPORARY' else r for r in rows]
        refused = self.save_items(rename, 'EXCEPTION_REQUIRED')['error']
        self.assertEqual(refused['details']['deviations'], ['CODE:STD_FIX_KIND:TEMPORARY:LABEL'])
        self.assertContains(self.client_of(self.admin).get(refused['details']['exception_url']), 'CODE:STD_FIX_KIND:TEMPORARY:LABEL')
        self.save_items(lambda rows: rows + [dict(code='NEW', label='새 값', description='', sort_order=99, active=True)])  # adding is an adjustment
        row = self.ask(standards='유형과 코드', applied_text='이름을 잠정으로 씀', grade='NORMAL', covers=refused['details']['deviations'])
        self.paper(row, 'v1'); self.act(self.admin, row, 'submit'); self.vote(self.keeper, row); self.vote(self.approver, row)
        self.save_items(rename)
        self.assertEqual(standard_checks.uncovered(self.org), [])
        listed = standard_checks.listing(self.org)['rows']
        self.assertEqual([(r['id'], r['exception']['number']) for r in listed], [('CODE:STD_FIX_KIND:TEMPORARY:LABEL', row.number)])
        self.act(self.admin, row, 'complete', test_result='확인')
        refused = self.act(self.admin, row, 'close', 'STILL_DIFFERENT', result='RETURNED', note='복귀', document_version='v2')['error']
        self.assertIn('유형과 코드', refused['message']); self.assertEqual(refused['details']['standards'], ['유형과 코드'])
        self.save_items(lambda rows: [dict(r, label='임시') if r['code'] == 'TEMPORARY' else r for r in rows])
        self.act(self.admin, row, 'close', result='RETURNED', note='복귀', document_version='v2')

    def test_switched_off_nothing_is_refused_and_the_month_tells(self):
        in_force(self.org, self.admin, 'exception.check', when=['MONTHLY'], targets=['CODE'])
        self.save_items(lambda rows: [dict(r, active=False) if r['code'] == 'TEMPORARY' else r for r in rows])
        self.assertEqual([x['id'] for x in standard_checks.uncovered(self.org)], ['CODE:STD_FIX_KIND:TEMPORARY'])
        exceptions.monthly(); exceptions.monthly()
        self.assertEqual(self.told(self.keeper, '벗어난 곳 1건'), 1)

    def test_what_already_differed_does_not_stop_other_work(self):
        in_force(self.org, self.admin, 'exception.check', when=[], targets=['CODE'])
        off = lambda rows: [dict(r, active=False) if r['code'] == 'TEMPORARY' else r for r in rows]
        self.save_items(off)
        self.on()
        self.save_items(lambda rows: off(rows) + [dict(code='NEW', label='새 값', description='', sort_order=99, active=True)])

    def test_a_held_change_is_refused_when_it_is_asked_for(self):
        in_force(self.org, self.admin, 'settings.approval', use='ON')
        self.save_items(lambda rows: [dict(r, active=False) for r in rows], 'EXCEPTION_REQUIRED')

    def test_every_kind_of_deviation_is_found(self):
        version = ProcessDefinition.objects.get(organization=self.org, code='ITSM_INCIDENT').published
        graph = json.loads(json.dumps(version.graph))
        nodes = {n['key']: n for n in graph['nodes']}
        nodes['new']['label'] = '받기'; nodes['new']['settings']['button'] = '받음'; nodes['new']['stage_actions'].pop('BROADCAST'); nodes['in_progress']['fields']['fix_kind'] = 'INPUT'
        line = ProcessDefinition.objects.get(organization=self.org, code='STD_EXC_SET_MAJOR').published
        short = dict(line.graph, stages=line.graph['stages'][:1])
        ProcessDefinition.objects.filter(code='ITAM_ASSET', organization=self.org).update(active=False)
        ObjectAttribute.objects.filter(organization=self.org, object_key='INCIDENT', key='cause').update(active=False)
        from .models import MetaApp, SystemProperty
        MetaApp.objects.filter(organization=self.org, code='INCIDENT').update(list_columns=['number', 'title'])
        SystemProperty.objects.filter(organization=self.org, key='code_rule.enforce').update(value='false')
        real = standard_checks._baseline(self.org)
        for item in real:  # versions are never edited: compare with a standard that says the opposite
            if item['key'] == 'ITSM_INCIDENT': item['data']['graph'], swapped = graph, True
            if item['key'] == 'STD_EXC_SET_MAJOR': item['data']['graph'] = dict(line.graph, stages=line.graph['stages'] + [dict(short['stages'][0], key='extra', label='추가')])
        from .access_cache import clear
        clear()
        with patch.object(standard_checks, '_baseline', return_value=real): found = {x['id'] for x in standard_checks.differences(self.org)}
        self.assertTrue(swapped)
        for ident in ('FLOW:INCIDENT:new:LABEL', 'FLOW:INCIDENT:new:BUTTON', 'LINE:STD_EXC_SET_MAJOR:STEPS', 'FLOW:ASSET:OFF', 'SCREEN:INCIDENT:cause', 'SCREEN:INCIDENT:LIST:service', 'CODE:code_rule.enforce'): self.assertIn(ident, found)
        found = {x['id'] for x in standard_checks.differences(self.org)}
        self.assertNotIn('FLOW:INCIDENT:new:LABEL', found)


class TransferTests(Base):
    """The exception travels with the value it allows (C-52)."""
    def manifest(self):
        from .packages import export
        return export(self.org, None)

    def target(self):
        other = Organization.objects.create(name='Production')
        people = [self.person(n, *r, org=other) for n, r in (('p-admin', ('ORG_ADMIN', 'SOLUTION_OPERATOR')), ('p-check', ('ORG_ADMIN', 'SOLUTION_OPERATOR')))]
        return other, people

    def bring(self, manifest, people, **kept):
        from . import package_releases as releases
        chosen = dict(manifest, components=[c for c in manifest['components'] if c['kind'] == 'policy'], packages=['CORE'])
        made, _ = releases.create(people[0], dict(title='이관', manifest=chosen), uuid.uuid4(), None)
        release = releases.get(people[0], made['id'])
        self.assertEqual(release.checks['failed'], [], release.checks)
        self.assertContains(self.client_of(people[0]).get(f'/console/packages/releases/{release.id}'), '함께 옮기는 표준 예외')
        releases.submit(people[0], dict(excluded=[], reason='이관', expected_version=release.row_version), uuid.uuid4(), made['id'])
        release.refresh_from_db()
        releases.decide(people[1], dict(decision='APPROVE', reason='확인', expected_version=release.row_version), uuid.uuid4(), made['id'])
        release.refresh_from_db()
        out, _ = releases.apply(people[0], dict(reason='적용', expected_version=release.row_version), uuid.uuid4(), made['id'])
        self.assertTrue(out['applied'], out)

    def test_the_approval_goes_along(self):
        row = self.applied()
        manifest = json.loads(json.dumps(self.manifest()))
        self.assertEqual([x['number'] for x in manifest['exceptions']], [row.number])
        other, people = self.target()
        self.bring(manifest, people)
        brought = StandardException.objects.get(organization=other)
        self.assertEqual((brought.status, brought.origin['number'], brought.number, len(brought.origin['approvals'])), ('APPROVED', row.number, f'{row.number}-D', 3))
        self.assertEqual((policies.value(other, 'approval.deadline', 'days'), brought.logs.get().action), (30, 'IMPORTED'))
        self.assertEqual(PolicyValue.objects.get(organization=other, key='approval.deadline').exception, brought)

    def test_a_value_without_its_exception_and_a_foreign_environment(self):
        from .packages import apply
        self.applied(environments=['development'])
        manifest = json.loads(json.dumps(self.manifest()))
        other, people = self.target()
        alone = {k: v for k, v in manifest.items() if k != 'exceptions'}
        alone['components'] = [c for c in alone['components'] if c['kind'] == 'policy']
        out, _ = apply(people[0], dict(manifest=alone, dry_run=True, reason='x'), uuid.uuid4())
        self.assertEqual([r['code'] for r in out['results'] if r['status'] == 'FAILED'], ['EXCEPTION_REQUIRED'])
        from .services import BusinessError
        with override_settings(STUDIO_ENVIRONMENT='production'), self.assertRaises(BusinessError) as caught:
            apply(people[0], dict(manifest=manifest, dry_run=True, reason='x'), uuid.uuid4())
        self.assertEqual(caught.exception.code, 'EXCEPTION_ENVIRONMENT')

    def test_a_number_is_not_given_twice(self):
        row = self.applied()
        x = json.loads(json.dumps(self.manifest()))['exceptions'][0]
        x['number'] = 'EXC-2026-000900'
        from .exception_transfer import _number
        self.assertEqual(_number(x), 'EXC-2026-000900')
        self.assertEqual(NumberCounter.objects.get(prefix='EXC', year=2026).last, 900)
        x['number'] = row.number
        self.assertEqual(_number(x), row.number + '-D')
