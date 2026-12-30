"""The cells of the process matrices that differed from the product (ADR-115): what each stage takes."""
import uuid
from datetime import timedelta

from django.utils import timezone

from . import asset_import, stage_actions as sa, standard_process
from .models import Asset, AuditEvent, ChangeRequest, ChangeWorkOrder, CIRelation, ConfigurationItem, Group, KnowledgeArticle, Problem, RoleGrant
from .statemachine import TRANSITIONS
from .test_change_standard import PLAN, ChangeBase, iso
from .test_policies import in_force


class ChangeCells(ChangeBase):
    def test_registration_takes_neither_group_nor_plan(self):
        self.apply()
        self.client.force_login(self.other_agent.user)
        shown = {f['key'] for f in self.client.get('/work/changes/new').context['create']['fields']}
        self.assertFalse(shown & {'group_id', 'impact', 'likelihood', 'planned_start', 'planned_end', *PLAN}, shown)
        body = dict(title='x', description='y')
        for extra in (dict(group_id=str(self.group.id)), dict(impact=1), PLAN):
            self.assertEqual(self.ok(self.post(self.other_agent, '/api/v1/changes', {**body, **extra}), 422)['error']['code'], 'INVALID_FIELD')
        c = self.change()
        self.assertTrue(c.group.triage)
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/changes/{c.id}'), '변경계획에서 정합니다.')
        self.patch(self.other_agent, c, dict(title='z', expected_version=c.row_version), 409)

    def test_the_grade_and_the_values_belong_to_the_plan(self):
        self.apply()
        c = self.change()
        self.do(self.manager, c, 'SUBMIT', type='NORMAL', group_id=str(self.group.id), assignee_id=str(self.agent.id))
        when = dict(planned_start=iso(-1), planned_end=iso(3))
        self.do(self.agent, c, 'REQUEST_APPROVAL', 422, 'GRADE_REQUIRED', cab_review='N', **when, **PLAN)
        self.patch(self.agent, c, dict(PLAN, impact=1, likelihood=1, expected_version=c.row_version))
        c.refresh_from_db()
        self.assertTrue(AuditEvent.objects.filter(entity_id=c.id, action='CHANGE_GRADED').exists())
        value = lambda n: dict(ci_id=str(self.server.id), attribute='version', value=str(n), expected_version=c.row_version)
        from .change_control import values_open
        self.assertTrue(values_open(c))
        self.do(self.agent, c, 'REQUEST_APPROVAL', cab_review='N', **when)
        self.assertFalse(values_open(c))

    def test_product_default_takes_them_at_registration(self):
        c = self.change(impact=1, likelihood=1)
        self.assertEqual((c.group_id, c.impact), (self.group.id, 1))
        self.client.force_login(self.manager.user)
        self.assertNotContains(self.client.get(f'/work/changes/{c.id}'), '변경계획에서 정합니다.')

    def test_a_problem_is_grouped_at_receipt(self):
        self.standard('PROBLEM')
        body = dict(title='x', description='y')
        self.ok(self.post(self.agent, '/api/v1/problems', dict(body, group_id=str(self.group.id))), 422)
        pr = Problem.objects.get(id=self.ok(self.post(self.agent, '/api/v1/problems', body), 201)['id'])
        self.assertTrue(pr.group.triage)

    def test_who_registers_a_problem_sees_earlier_ones_and_knowledge(self):
        KnowledgeArticle.objects.create(organization=self.org, number='KB-9', title='메일 큐 정지 조치', symptom='s', resolution='r', status='PUBLISHED', published_at=timezone.now(), created_by=self.agent, edited_by=self.agent)
        Problem.objects.create(organization=self.org, number='PRB-9', title='메일 큐 정지 반복', description='x', group=self.group, created_by=self.agent)
        self.client.force_login(self.agent.user)
        self.assertContains(self.client.get('/work/problems/new'), 'data-registration-hints="PROBLEM"')
        found = self.client.get('/api/v1/recommendations/similar', dict(object='PROBLEM', text='메일 큐 정지')).json()
        self.assertEqual(([x['url'][:15] for x in found['similar']], len(found['knowledge'])), (['/work/problems/'], 1))
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get('/api/v1/recommendations/similar', dict(object='PROBLEM', text='메일 큐 정지')).status_code, 403)

    def test_a_work_order_goes_back_before_it_starts(self):
        c = self.change()
        ChangeRequest.objects.filter(id=c.id).update(status='IMPLEMENTING', group=self.group, assignee=self.agent, planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1))
        def order(**more):
            return ChangeWorkOrder.objects.create(organization=self.org, change=c, number=f'WO-{uuid.uuid4().hex[:6]}', title='x', instructions='x', group=self.group, assignee=self.agent, created_by=self.manager,
                                                  planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1), **more)
        from .change_work import work_actions
        begun = dict(status='IN_PROGRESS', actual_start=timezone.now())
        a, b = order(), order(**begun)
        self.assertTrue('GIVE_BACK' in work_actions(self.agent, a) and 'GIVE_BACK' in work_actions(self.agent, b))
        in_force(self.org, self.admin, 'work.give_back', use='OPEN')
        self.assertTrue('GIVE_BACK' in work_actions(self.agent, a))
        self.assertFalse('GIVE_BACK' in work_actions(self.agent, b))

    def test_a_retired_article_may_be_revised(self):
        self.assertEqual(TRANSITIONS['KNOWLEDGE']['REVISE'][0], ['PUBLISHED', 'RETIRED'])
        made = lambda **more: KnowledgeArticle.objects.create(organization=self.org, number=f'KB-{uuid.uuid4().hex[:6]}', title='x', symptom='s', resolution='r', status='RETIRED', created_by=self.agent, edited_by=self.agent, **more)
        once, never = made(published_at=timezone.now()), made()
        def act(a, expected): return self.ok(self.post(self.manager, f'/api/v1/knowledge/{a.id}/actions', dict(action='REVISE', reason='다시 씀', expected_version=a.row_version)), expected)
        act(once, 200); act(never, 409)
        once.refresh_from_db()
        self.assertEqual(once.status, 'DRAFT')

    def test_the_stages_the_standard_offers(self):
        nodes = {key: {n['status']: n for n in standard_process.workflow(key)['nodes'] if n.get('status')} for key in ('CHANGE', 'SERVICE_REQUEST', 'INCIDENT')}
        on = lambda key, action: [st for st, n in nodes[key].items() if n['stage_actions'].get(action, {}).get('use', n['stage_actions'].get(action, {}).get('enabled', action in n['stage_actions']))]
        self.assertNotIn('REVIEW', on('CHANGE', 'ASSIGN'))
        self.assertIn('IMPLEMENTING', on('CHANGE', 'INCIDENT'))
        self.assertEqual(on('SERVICE_REQUEST', 'KB_REGISTER'), ['CLOSED'])
        self.assertIn('PENDING', on('INCIDENT', 'BROADCAST'))


class ResourceCells(ChangeBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for role in ('ASSET_MANAGER', 'CONFIGURATION_MANAGER'): RoleGrant.objects.get_or_create(organization=cls.org, person=cls.manager, role=role)

    def test_an_asset_gets_its_place_when_it_is_received(self):
        body = dict(asset_no='A-1', name='노트북', portal_visible=False, reason='구입')
        self.ok(self.post(self.manager, '/api/v1/assets', dict(body, model='')), 400)  # the product default asks for the place
        self.standard('ASSET')
        self.client.force_login(self.manager.user)
        fields = {f['key']: f for f in self.client.get('/assets/new').context['create']['fields']}
        self.assertNotIn('location', fields)
        self.assertTrue(fields['model']['required'])
        self.ok(self.post(self.manager, '/api/v1/assets', dict(body, model='')), 422)
        a = Asset.objects.get(id=self.ok(self.post(self.manager, '/api/v1/assets', dict(body, model='gram 16')), 201)['id'])
        self.assertEqual((a.status, a.location), ('UNVERIFIED', ''))
        self.ok(self.post(self.manager, f'/api/v1/assets/{a.id}/actions', dict(action='VERIFY', location='', reason='확인', expected_version=a.row_version)), 422)
        self.ok(self.post(self.manager, f'/api/v1/assets/{a.id}/actions', dict(action='VERIFY', location='창고', reason='확인', expected_version=a.row_version)))
        a.refresh_from_db()
        self.assertEqual((a.status, a.location), ('STOCK', '창고'))
        self.assertEqual({key: need for key, _, need in asset_import.base(self.org)}['model'], True)

        # 모델·제조사·일련번호: asked at 입고, shown after it; the name may still be corrected
        change = lambda **more: self.client.put(f'/api/v1/assets/{a.id}', dict(name='노트북 2', portal_visible=False, reason='정정', expected_version=Asset.objects.get(id=a.id).row_version, **more), content_type='application/json', HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()))
        self.assertEqual(change(model='gram 17').json()['error']['code'], 'IDENTITY_LOCKED')
        self.assertEqual(change().status_code, 200)
        self.assertEqual({f['key'] for f in self.client.get(f'/assets/{a.id}').context['edit']['fields'] if f.get('readonly')}, {'model', 'manufacturer', 'serial_number'})

    def test_an_item_has_an_owner_and_may_join_a_service(self):
        service = ConfigurationItem.objects.create(organization=self.org, ci_no='S1', name='메일 서비스', type='SERVICE')
        body = dict(ci_no='N1', name='메일 WAS', type='SERVER', reason='신규')
        self.ok(self.post(self.manager, '/api/v1/cmdb/cis', dict(body, ci_no='N0')), 201)
        self.standard('CI')
        self.assertEqual(self.ok(self.post(self.manager, '/api/v1/cmdb/cis', body), 422)['error']['code'], 'REQUIRED_FIELD')
        body = dict(body, owner_group_id=str(self.group.id))
        self.assertEqual(self.ok(self.post(self.manager, '/api/v1/cmdb/cis', dict(body, service_id=str(self.server.id))), 422)['error']['code'], 'INVALID_SERVICE')
        made = self.ok(self.post(self.manager, '/api/v1/cmdb/cis', dict(body, service_id=str(service.id), attributes={'location': '전산실', 'license': None})), 201)
        item = ConfigurationItem.objects.get(id=made['id'])
        self.assertEqual((item.owner_group, item.attributes), (self.group, {'location': '전산실'}))
        self.assertTrue(CIRelation.objects.filter(source=service, target=item, type='DEPENDS_ON').exists())
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/cmdb'), 'data-field="owner_group_id" required')
