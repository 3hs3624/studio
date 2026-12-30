"""What the retest of the integration scenarios found, and what the process standard still missed (ADR-109)."""
import uuid
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from . import duties, services as s
from .models import (CatalogItem, CatalogVersion, ChangeWorkOrder, ConfigurationItem, Membership, Notification, Person, ProcessBinding, RoleGrant, Ticket)
from .test_change_steps import StepBase
from .test_procurement import SupplyFixtures


class WorkBegunTests(StepBase):
    """A change whose work order was started before the planned window stays in SCHEDULED: it cannot be cancelled any more."""
    def ordered(self, status='OPEN'):
        c = self.approved(start=48)
        w = ChangeWorkOrder.objects.create(organization=self.org, change=c, number=f'WO-{uuid.uuid4().hex[:8]}', title='패치', group=c.group, status=status, created_by=self.boss)
        return c, w

    def cancel(self, c, expected):
        c.refresh_from_db()
        return self.ok(self.post(self.boss, f'/api/v1/changes/{c.id}/actions', {'action': 'CANCEL', 'reason': '취소', 'expected_version': c.row_version}), expected)

    def test_cancelling_ends_when_the_work_begins(self):
        from .change_control import change_actions
        c, w = self.ordered()
        self.assertIn('CANCEL', [x['action'] if isinstance(x, dict) else x for x in change_actions(self.boss, c)])
        for status in ('IN_PROGRESS', 'DONE'):
            ChangeWorkOrder.objects.filter(id=w.id).update(status=status, actual_end=timezone.now())
            self.assertNotIn('CANCEL', [x['action'] if isinstance(x, dict) else x for x in change_actions(self.boss, c)])
            out = self.cancel(c, 409)
            self.assertEqual(out['error']['code'], 'WORK_BEGUN')
            self.assertIn('작업지시를 시작한 변경', out['error']['message'])
        c.refresh_from_db()
        self.assertEqual(c.status, 'SCHEDULED')

    def test_a_work_order_that_nobody_started_does_not_stop_it(self):
        for status in ('OPEN', 'CANCELLED'):
            c, _ = self.ordered(status)
            self.cancel(c, 200)
            c.refresh_from_db()
            self.assertEqual(c.status, 'CANCELLED')


class DutyNoticeTests(StepBase):
    def test_the_role_screen_says_who_loses_the_work(self):
        self.assertTrue(duties.may(self.boss, 'PROBLEM'))
        found = duties.notice(self.org, 'PROBLEM_MANAGER')
        self.assertFalse(found['taken'])
        self.assertIn(self.boss.display_name, found['text'])
        self.assertIsNone(duties.notice(self.org, 'AGENT'))
        other = Person.objects.create(organization=self.org, user=get_user_model().objects.create_user(username='only-problem', password='test-only-password'), display_name='문제 담당')
        RoleGrant.objects.create(organization=self.org, person=other, role='PROBLEM_MANAGER')
        self.assertFalse(duties.may(self.boss, 'PROBLEM'))
        found = duties.notice(self.org, 'PROBLEM_MANAGER')
        self.assertTrue(found['taken'])
        self.assertIn(self.boss.display_name, found['text'])
        self.assertNotIn('문제 담당', found['text'])


class GoodsReceiptNoticeTests(SupplyFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_supply()

    def order(self, **ticket):
        t = Ticket.objects.create(organization=self.org, number=f'SR-{uuid.uuid4().hex[:8]}', type='SERVICE_REQUEST', title='노트북 신청', description='x', requested_by=self.employee, group=self.group,
                                  **{'status': 'IN_PROGRESS', **ticket})
        asked = self.call(self.manager, 'buy_request', {'item_id': str(self.bulk.id), 'quantity': 5, 'currency': 'KRW', 'max_unit_price': '1000', 'approver_id': str(self.buyer.id), 'reason': '신청 물품', 'source_request_id': str(t.id)})
        o = self.release(self.draft(self.approve(asked)))
        return t, o

    def told(self, t): return {n.recipient_id: n for n in Notification.objects.filter(object_id=t.id, subject__startswith='[구매 입고]')}

    def test_the_assignee_of_the_request_is_told_each_time(self):
        t, o = self.order(assignee=self.agent)
        self.receive(o, 2, 'R-1')
        self.assertEqual(set(self.told(t)), {self.agent.id})
        note = self.told(t)[self.agent.id]
        self.assertIn('남은 수량은 3개', note.body)
        self.assertIn(str(t.id), note.link)

    def test_the_group_is_told_while_nobody_has_it_and_nobody_after_the_end(self):
        t, o = self.order()
        self.receive(o, 5, 'R-2')
        self.assertEqual(set(self.told(t)), set(Membership.objects.filter(group=self.group, person__active=True).values_list('person', flat=True)) - {self.stock.id})
        t, o = self.order(assignee=self.agent)
        Ticket.objects.filter(id=t.id).update(status='CANCELLED')
        self.receive(o, 5, 'R-3')
        self.assertEqual(self.told(t), {})


@override_settings(STUDIO_ENVIRONMENT='development')
class ScenarioDataTests(TestCase):
    """setup_test_accounts: the base data of the scenarios, and manager keeping the duties the scenarios give it."""
    def setUp(self):
        import tempfile
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.run_command('bootstrap_local_access', credential_file=folder.name + '/accounts.json')
        self.manager = Person.objects.get(user__username='manager')

    def run_command(self, name, **options):
        out = StringIO(); call_command(name, stdout=out, **options); return out.getvalue()

    def test_the_items_of_the_scenarios_are_made_once(self):
        out = self.run_command('setup_test_accounts')
        self.assertNotIn('주의', out)
        items = {v.name: v for v in CatalogVersion.objects.all()}
        self.assertEqual({k: (v.approval_required, v.asset_action) for k, v in items.items()}, {
            '소프트웨어 설치 요청': (False, 'NONE'), 'VPN 권한 신청': (True, 'NONE'), '노트북 지급 신청': (False, 'ISSUE'), '노트북 반납 신청': (False, 'RETURN'), '서비스 요청': (False, 'NONE')})
        self.assertEqual(items['VPN 권한 신청'].approver.user.username, 'user_auth1')
        self.assertTrue(next(f for f in items['소프트웨어 설치 요청'].fields if f['label'] == '신청 사유')['required'])
        self.assertEqual(items['서비스 요청'].workflow_version.definition.code, 'SR_STANDARD')
        self.assertFalse(ProcessBinding.objects.filter(menu_key='service-request').exists())  # the other items keep the stages of the product
        self.assertGreaterEqual(ConfigurationItem.objects.filter(portal_visible=True, type='SERVICE').count(), 5)
        self.assertFalse(ConfigurationItem.objects.get(name='ERP 서버').portal_visible)
        self.assertIn('바꾼 것이 없습니다', self.run_command('setup_test_accounts'))
        self.assertEqual(CatalogItem.objects.count(), 5)

    def test_the_own_flow_request_waits_for_the_head_of_the_department(self):
        self.run_command('setup_test_accounts')
        people = {p.user.username: p for p in Person.objects.select_related('user')}
        version = CatalogVersion.objects.get(name='서비스 요청')
        made, _ = s.execute(people['user1'], 'req_create', {'catalog_version_id': str(version.id), 'values': {'title': '화면 추가', 'description': '설명'}}, uuid.uuid4().hex, uuid.uuid4())
        task = Ticket.objects.get(id=made['id']).process_run.tasks.get(status='OPEN')
        self.assertEqual(task.person_ids, [str(people['user_auth1'].id)])

    def test_the_start_gives_manager_a_duty_back_that_another_person_took(self):
        roles = lambda: set(RoleGrant.objects.filter(person=self.manager).values_list('role', flat=True))
        self.run_command('setup_test_accounts', start=True)
        self.assertFalse(roles() & {'PROBLEM_MANAGER', 'KNOWLEDGE_REVIEWER', 'RELEASE_MANAGER'})  # manager stands in, nothing to repair
        taker = Person.objects.get(user__username='buyer')
        for role in ('PROBLEM_MANAGER', 'KNOWLEDGE_REVIEWER'): RoleGrant.objects.create(organization=self.manager.organization, person=taker, role=role)
        self.assertFalse(duties.may(self.manager, 'PROBLEM'))
        self.assertIn('manager', self.run_command('setup_test_accounts', start=True))
        self.assertEqual(roles() & {'PROBLEM_MANAGER', 'KNOWLEDGE_REVIEWER', 'RELEASE_MANAGER'}, {'PROBLEM_MANAGER', 'KNOWLEDGE_REVIEWER'})
        self.assertTrue(duties.may(self.manager, 'PROBLEM') and duties.may(self.manager, 'KNOWLEDGE'))
        RoleGrant.objects.filter(person=self.manager, role='PROBLEM_MANAGER').delete()
        self.assertEqual(self.run_command('setup_test_accounts', start=True), '')
        self.assertNotIn('PROBLEM_MANAGER', roles())
