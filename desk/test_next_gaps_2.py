"""Who may move a record before it is received, all unmet conditions at once, contacts in workflow steps, the newest records
on a status page, and an asset given back by its user (ADR-083)."""
from unittest.mock import patch

from django.test import TestCase, override_settings

from . import assets, contacts, services as s, stage_actions as sa, test_process_stages as ps
from .models import Asset, AssetCustody, Membership, ObjectAttribute, ProcessDefinition, RoleGrant, StockBalance, Ticket
from .test_policies import in_force
from .test_procurement import SupplyFixtures
from .test_resource_steps import StepBase
from .test_workflow_stages import StagedHelpers

CONTACT = '연락처 010-1234-5678, hong@example.com'


@override_settings(SECURE_SSL_REDIRECT=False)
class StageTests(ps.CatalogFixtures, TestCase):
    base = ps.ProcessStageTests
    setUpTestData = base.__dict__['setUpTestData']
    call, itsm, incident, started_incident, fresh = base.call, base.itsm, base.incident, base.started_incident, base.fresh
    post, operators, teammate, workflow, edit, queued, screen = base.post, base.operators, base.teammate, base.workflow, base.edit, base.queued, base.screen
    commands = ps.ts.StageActionTests.commands

    # ---- C-07

    def roles(self, *roles):
        def change(stages):
            for st in ('NEW', 'ASSIGNED'): stages[st]['ASSIGN'] = dict(sa.standard('ASSIGN'), roles=list(roles))
        return change

    def test_the_workflow_names_who_moves_a_record_before_it_is_received(self):
        self.teammate()
        RoleGrant.objects.create(organization=self.org, person=self.other_agent, role='INTAKE')
        third = dict(group_id=str(self.other_group.id), reason='담당 업무')
        t = self.queued()
        self.assertNotIn('itsm_dispatch', self.commands(self.other_agent, 'INCIDENT', t['id']))
        self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', t, expected='FORBIDDEN', **third)
        self.workflow('INCIDENT', self.roles('ASSIGNEE', 'GROUP_MANAGER', 'RECEIVER'))
        self.assertIn('itsm_dispatch', self.commands(self.other_agent, 'INCIDENT', t['id']))
        self.assertNotIn('itsm_dispatch', self.commands(self.agent, 'INCIDENT', t['id']))  # a member without the duty
        self.itsm(self.other_agent, 'itsm_assign', 'INCIDENT', t, **third)
        self.assertEqual(Ticket.objects.get(id=t['id']).group_id, self.other_group.id)

    def test_it_cannot_be_switched_off_or_asked_before_receiving(self):
        self.workflow('INCIDENT', lambda st: st['NEW'].pop('ASSIGN'))
        self.assertEqual(sa.rules(self.org, 'INCIDENT')['NEW']['ASSIGN'], sa.standard('ASSIGN'))
        d = ProcessDefinition.objects.get(code='ITSM_INCIDENT')
        self.assertTrue(self.edit(d.id, lambda st: st['ASSIGNED'].update(ASSIGN=dict(sa.standard('ASSIGN'), ask=True))))

    def test_a_workflow_saved_before_keeps_the_standard_roles(self):
        d = self.workflow('INCIDENT', lambda st: st['IN_PROGRESS'].update(CHANGE=sa.standard('CHANGE')))
        old = dict(d.published.graph, nodes=[dict(n, stage_actions={a: r for a, r in n['stage_actions'].items() if a != 'ASSIGN'}) if n['type'] == 'STAGE' else n for n in d.published.graph['nodes']])
        version = d.published
        version.graph = old  # versions cannot be rewritten in the database: what an upgraded one gives is asked directly
        found = sa._rules.__wrapped__(self.org, 'INCIDENT', version) if hasattr(sa._rules, '__wrapped__') else sa._rules(self.org, 'INCIDENT', version)
        self.assertEqual((found['NEW']['ASSIGN'], 'ASSIGN' in found['IN_PROGRESS']), (sa.standard('ASSIGN'), False))
        d.draft = old
        self.assertIn('ASSIGN', next(n for n in sa.current_draft(d)['nodes'] if n.get('status') == 'NEW')['stage_actions'])

    # ---- C-21

    def test_every_condition_is_named_at_once(self):
        def change(stages):
            stages['IN_PROGRESS']['PROBLEM'] = dict(sa.standard('PROBLEM'), required=True)
        d = self.workflow('INCIDENT', change)
        ObjectAttribute.objects.create(organization=self.org, object_key='INCIDENT', key='fix_code', label='해결 코드', type='text', updated_by=self.admin)
        nodes = {n.get('status'): n for n in d.draft['nodes']}
        nodes['IN_PROGRESS']['fields'] = {'fix_code': 'REQUIRED'}
        d.save(); self.assertIsNone(self.edit(d.id, lambda st: None))
        t = self.started_incident()
        self.client.force_login(self.agent.user)

        def resolve(expected=422, **data):
            row = Ticket.objects.get(id=t['id'])
            return self.post(self.agent, f"/api/v1/incidents/{t['id']}/transitions", dict(action='RESOLVE', expected_version=row.row_version, **data), expected)
        error = resolve(resolution='재기동')['error']
        self.assertEqual(error['code'], 'REQUIRED_FIELD')
        self.assertEqual(error['message'], '채우지 못한 조건이 2개 있습니다. 1) 해결 코드 항목을 입력하십시오. 2) 다음 단계로 가기 전에 필요한 업무가 있습니다: 문제 만들기')
        error = resolve(409, resolution='재기동', fields={'fix_code': 'A'})['error']  # what the dialog holds counts
        self.assertEqual((error['code'], error['message']), ('ACTION_REQUIRED', '다음 단계로 가기 전에 필요한 업무가 있습니다: 문제 만들기'))
        self.assertEqual(Ticket.objects.get(id=t['id']).status, 'IN_PROGRESS')

    # ---- U-03

    def test_the_status_page_shows_the_five_newest(self):
        made = [self.incident() for _ in range(6)]
        page = self.client
        page.force_login(self.manager.user)
        found = next(x for x in page.get('/work/incidents/open').context['portlets'] if x['title'] == '최근 등록 5건')
        self.assertEqual(len(found['rows']), 5)
        self.assertEqual(found['rows'][0]['url'], f"/work/incidents/{made[-1]['id']}")
        self.assertIn(made[-1]['number'], found['rows'][0]['values'])
        self.assertNotIn('최근 등록 5건', page.get('/work/incidents').content.decode())


@override_settings(SECURE_SSL_REDIRECT=False)
class WorkflowContactTests(StagedHelpers, TestCase):
    """C-36: the screens of a workflow hide what the record behind them hides."""

    def setUp(self):
        super().setUp()
        in_force(self.org, self.admin, 'privacy.contacts', mask='BOTH', viewers='HANDLER')
        text = dict(key='memo', label='메모', type='textarea', required=False)
        graph = self.graph(self.node('receive', 'RECEIVE', 'check', role='GROUP'), self.node('check', 'ANALYSE', 'solve', role='GROUP', field_keys=['memo'], field_modes={'memo': 'EDIT'}), self.node('solve', 'PROCESS'))
        self.bind(self.publish(dict(graph, fields=[text])))
        self.pr = self.ok(self.post(self.agent, '/api/v1/problems', dict(title='문의 010-1234-5678', description='분석', group_id=str(self.group.id))), 201)
        Membership.objects.get_or_create(organization=self.org, group=self.group, person=self.other_agent)
        self.run_ = self.run_of(self.pr['id'])
        self.act(self.agent, self.run_, inputs={'assignee_id': str(self.agent.id)})
        self.run_.data['memo'] = CONTACT
        self.run_.save()

    def test_titles_and_values_are_hidden_from_a_colleague(self):
        for person, seen in ((self.agent, True), (self.other_agent, False)):
            for url in (f'/processes/{self.run_.id}', '/processes', '/tasks/work', '/tasks/todo'):
                with self.subTest(person=person.display_name, url=url):
                    page = self.get(person, url).content.decode()
                    if not seen: self.assertNotIn('010-1234-5678', page); self.assertNotIn('hong@example.com', page)
            page = self.get(person, f'/processes/{self.run_.id}').content.decode()
            self.assertIn('hong@example.com' if seen else 'h***@example.com', page)

    def test_a_form_that_sends_it_back_keeps_the_original(self):
        shown = contacts.in_run(self.other_agent, self.run_, self.run_.data)['memo']
        self.assertNotEqual(shown, CONTACT)
        self.act(self.other_agent, self.run_, values={'memo': '[확인] ' + shown}, inputs=dict(root_cause='원인', workaround='우회'))
        self.assertEqual(self.run_.data['memo'], '[확인] ' + CONTACT)


class HolderReturnTests(StepBase):
    """AST-T09: the user presses [반납], an asset manager checks what came back."""

    def setUp(self):
        super().setUp()
        self.standard('ASSET')
        self.policy('asset.holder_return', use='ON')

    def test_the_user_returns_and_the_manager_checks(self):
        a = self.issued()
        self.assertIn('관리자가 자산을 받아 상태를 확인하면', self.page(self.employee, f'/assets/{a.id}'))
        self.act(a, 'RETURN', 422, actor=self.employee, reason='')
        self.act(a, 'RETURN', 400, actor=self.employee, location='내 자리')
        self.act(a, 'RETURN', 403 if a.portal_visible else 404, actor=self.peer)
        self.act(a, 'RETURN', actor=self.employee, reason='교체')
        custody = AssetCustody.objects.get(asset=a)
        self.assertEqual((a.status, a.custodian_id, a.location, custody.return_reason, custody.returned_by_id), ('RETURNED', None, '자리', '교체', self.employee.id))
        self.assertEqual(self.told(self.admin, '자산 반납'), 1)
        self.assertIn(a.asset_no, self.page(self.admin, '/tasks/todo'))
        self.page(self.employee, '/my-assets')
        self.act(a, 'CHECK', condition='GOOD', location='창고')
        self.assertEqual((a.status, self.told(self.employee, '자산 반납 확인')), ('STOCK', 1))
        self.assertNotIn(a.asset_no, self.page(self.admin, '/tasks/todo'))

    def test_only_with_the_policy_and_the_stage(self):
        a = self.issued()
        self.policy('asset.holder_return', use='OFF')
        self.act(a, 'RETURN', 403, actor=self.employee)


@override_settings(SECURE_SSL_REDIRECT=False)
class WarehouseReturnTests(SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_supply()

    def act(self, person, a, action, **data):
        a.refresh_from_db()
        self.call(person, 'asset_action', dict(dict(action=action, reason='처리', expected_version=a.row_version), **data), a.id)
        a.refresh_from_db()

    def stocked(self, room): return StockBalance.objects.filter(item=self.serial, stockroom=room).values_list('quantity', flat=True).first() or 0

    def test_an_asset_of_a_warehouse_is_stocked_by_the_check(self):
        ProcessDefinition.objects.filter(organization=self.org).delete()
        with patch('desk.resource_rules.returned_status', return_value='RETURNED'), patch('desk.assets.rules.returned_status', return_value='RETURNED'):
            in_force(self.org, self.admin, 'asset.holder_return', use='ON')
            result = self.receive(self.ready_order(self.serial, 2), 2, 'D', [dict(asset_no='S-1', serial_number='N-1'), dict(asset_no='S-2', serial_number='N-2')])
            a, b = (Asset.objects.get(id=x['id']) for x in result['assets'])
            for x in (a, b):
                self.act(self.stock, x, 'ISSUE', person_id=str(self.employee.id), location='자리')
                self.act(self.employee, x, 'RETURN', reason='교체')
            self.assertEqual((a.status, a.stock_record.stockroom_id, self.stocked(self.room)), ('RETURNED', None, 0))
            shown = assets.data(a, self.stock)
            self.assertEqual((shown['needs_room'], sorted(shown['allowed_actions'])), (True, ['CHECK', 'RETIRE']))
            self.assertNotIn('CHECK', assets.data(a, self.admin)['allowed_actions'])
            with self.assertRaises(s.BusinessError): self.act(self.stock, a, 'CHECK', condition='GOOD')
            self.act(self.stock, a, 'CHECK', condition='GOOD', stockroom_id=str(self.other_room.id))
            self.assertEqual((a.status, a.location, self.stocked(self.other_room)), ('STOCK', self.other_room.location, 1))
            self.act(self.stock, b, 'RETIRE', reason='파손')  # it never went back on stock
            self.assertEqual((b.status, self.stocked(self.other_room), self.stocked(self.room)), ('RETIRED', 1, 0))
