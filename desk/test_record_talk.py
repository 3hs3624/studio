"""댓글 and 처리 이력 on every record (ADR-111)."""
import json
import uuid
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from . import app_runtime, record_comments as rc
from .models import (ChangeApproval, ChangeHistory, ChangeRequest, ChangeWorkOrder, ConfigurationItem, Contract, Feedback, KnowledgeArticle, Notification, Problem, MetaApp, ProcessLink, PurchaseOrder, PurchaseRequisition, RecordComment, Release,
                     RoleGrant, StockItem, Supplier, SlaContract, SlaEvaluation, Ticket, WorkAssignment)
from .tests import Fixtures

TABS = ['댓글', '처리 이력']


def every_record(org, who, asker, group, asset, ci, problem, change):
    """One record of every kind that has a generated screen, except the tickets; the browser test uses it too."""
    supplier = Supplier.objects.create(organization=org, code='TALK-S1', name='댓글 시험 공급사')
    item = StockItem.objects.create(organization=org, code='TALK-I1', name='댓글 시험 품목', tracking='BULK')
    today = timezone.localdate()
    requisition = PurchaseRequisition.objects.create(organization=org, item=item, requester=asker, approver=who, quantity=1, currency='KRW', max_unit_price=Decimal('10'), reason='필요')
    order = PurchaseOrder.objects.create(organization=org, requisition=requisition, supplier=supplier, number='PO-TALK-1', quantity=1, currency='KRW', unit_price=Decimal('10'), total=Decimal('10'))
    sla = SlaContract.objects.create(organization=org, number='SLA-TALK-1', code='TALK', name='댓글 시험 수준 계약', degree=1, customer='고객', starts_on=today, ends_on=today, created_by=who)
    return {'PROBLEM': problem, 'CHANGE': change,
            'RELEASE': Release.objects.create(organization=org, number='REL-TALK-1', name='댓글 시험 배포', owner=who).id,
            'WORK_ORDER': ChangeWorkOrder.objects.create(organization=org, change_id=change, number='WO-TALK-1', title='댓글 시험 작업', group=group, created_by=who).id,
            'KNOWLEDGE': KnowledgeArticle.objects.create(organization=org, number='KB-TALK-1', kind='FAQ', title='댓글 시험 질문', resolution='답', audience='PUBLIC', status='PUBLISHED', published_at=timezone.now(), created_by=who, edited_by=who).id,
            'SLA_CONTRACT': sla.id, 'SLA_EVALUATION': SlaEvaluation.objects.create(organization=org, contract=sla, number='EV-TALK-1', month=today.replace(day=1), created_by=who).id,
            'ASSET': asset.id, 'CI': ci.id,
            'CONTRACT': Contract.objects.create(organization=org, supplier=supplier, code='TALK-C1', name='댓글 시험 계약', starts_on=today, ends_on=today, currency='KRW', amount=Decimal('100')).id,
            'PURCHASE_REQUISITION': requisition.id, 'PURCHASE_ORDER': order.id,
            'FEEDBACK': Feedback.objects.create(organization=org, number='FB-TALK-1', kind='IMPROVEMENT', title='댓글 시험 제안', body='내용', created_by=asker).id}


@override_settings(SECURE_SSL_REDIRECT=False)
class RecordTalkTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        for role in ('CHANGE_MANAGER', 'ASSET_MANAGER', 'CONFIGURATION_MANAGER', 'PROCUREMENT_MANAGER', 'STOCK_MANAGER', 'PROBLEM_MANAGER', 'RELEASE_MANAGER', 'STANDARD_MANAGER', 'ORG_ADMIN'):
            RoleGrant.objects.get_or_create(organization=cls.org, person=cls.manager, role=role)

    def call(self, person, path, data=None, expected=200, **headers):
        self.client.force_login(person.user)
        if data is None: response = self.client.get(path)
        else: response = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=headers.get('once') or uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode()[:500])
        return response.json()

    def tabs(self, person, key, ident):
        self.client.force_login(person.user)
        page = self.client.get(app_runtime.screen(key)['base'] + f'/{ident}')
        self.assertEqual(page.status_code, 200, (key, page.content.decode()[:500]))
        return page.context['side_tabs']

    def tab(self, person, key, ident, name): return next(t for t in self.tabs(person, key, ident) if t['key'] == name)
    def titles(self, person, key, ident): return [h['title'] for h in self.tab(person, key, ident, 'history')['related']['items']]
    def comment(self, person, key, ident, body='확인했습니다', visibility='INTERNAL', expected=201, **more):
        return self.call(person, f'/api/v1/records/{key}/{ident}/comments', dict(body=body, visibility=visibility), expected, **more)

    def problem(self): return self.call(self.agent, '/api/v1/problems', dict(title='반복 지연', description='x', group_id=str(self.group.id), impact=2, urgency=2), 201)
    def change(self):
        return self.call(self.agent, '/api/v1/changes', dict(title='패치', description='보안 패치', group_id=str(self.group.id), ci_ids=[str(self.ci.id)], implementation_plan='적용', backout_plan='복구', test_plan='확인'), 201)

    def records(self):
        ticket = self.call(self.employee, '/api/v1/incidents', dict(title='장애', description='x', impact=2, urgency=2), 201)
        return {'INCIDENT': ticket['id'], **every_record(self.org, self.manager, self.employee, self.group, self.asset, self.ci, self.problem()['id'], self.change()['id'])}

    def test_every_record_has_the_same_tabs_in_the_same_order(self):
        found = self.records()
        self.assertEqual({*found, 'SERVICE_REQUEST'}, set(app_runtime.SCREENS))
        self.assertEqual({*rc.KEYS, *rc.TICKETS}, set(app_runtime.SCREENS))
        for key, ident in found.items():
            with self.subTest(key=key):
                labels = [t['label'] for t in self.tabs(self.manager, key, ident)]
                stages = key not in ('CONTRACT', 'PURCHASE_REQUISITION', 'PURCHASE_ORDER', 'FEEDBACK')
                self.assertEqual(labels[:3], ['처리 단계', *TABS] if stages else TABS)
                self.assertTrue(self.titles(self.manager, key, ident) or key == 'ASSET' or key in ('RELEASE', 'KNOWLEDGE', 'SLA_CONTRACT', 'SLA_EVALUATION'), key)
                if key == 'INCIDENT': continue
                self.comment(self.manager, key, ident, f'{key} 내부')
                self.comment(self.manager, key, ident, f'{key} 공개', 'PUBLIC')
                shown = self.tab(self.manager, key, ident, 'comments')
                self.assertEqual([(c['text'], c['internal']) for c in shown['related']['items']], [(f'{key} 내부', True), (f'{key} 공개', False)])
                self.assertEqual([f['options'][0]['value'] for f in shown['command']['inputs'] if f['key'] == 'visibility'], ['INTERNAL'])

    def test_who_does_not_handle_the_record_sees_public_comments_only(self):
        found = self.records()
        for key in ('PURCHASE_REQUISITION', 'PURCHASE_ORDER'):  # the requester without the purchasing menu does not come in by the address either
            self.comment(self.employee, key, found[key], '몰래', 'PUBLIC', 403)
        RoleGrant.objects.create(organization=self.org, person=self.employee, role='ASSET_MANAGER')  # asks for purchases, does not buy
        for key in ('PURCHASE_REQUISITION', 'PURCHASE_ORDER', 'FEEDBACK', 'KNOWLEDGE'):
            with self.subTest(key=key):
                self.comment(self.manager, key, found[key], '내부 메모'); self.comment(self.manager, key, found[key], '공개 안내', 'PUBLIC')
                shown = self.tab(self.employee, key, found[key], 'comments')
                self.assertEqual([c['text'] for c in shown['related']['items']], ['공개 안내'])
                self.assertEqual([o['value'] for f in shown['command']['inputs'] if f['key'] == 'visibility' for o in f['options']], ['PUBLIC'])
                self.assertEqual([c['body'] for c in self.call(self.employee, f'/api/v1/records/{key}/{found[key]}/comments')['items']], ['공개 안내'])
                self.comment(self.employee, key, found[key], '몰래', expected=403)
                self.comment(self.employee, key, found[key], '감사합니다', 'PUBLIC')
        for key in ('PROBLEM', 'CHANGE', 'RELEASE', 'SLA_CONTRACT', 'WORK_ORDER'):
            with self.subTest(key=key):
                self.comment(self.employee, key, found[key], 'x', 'PUBLIC', 403)
                self.call(self.employee, f'/api/v1/records/{key}/{found[key]}/comments', expected=403)

    def test_a_comment_needs_text_and_a_known_visibility_and_leaves_the_version(self):
        pr = self.problem()
        self.comment(self.agent, 'PROBLEM', pr['id'], '', expected=422)
        self.comment(self.agent, 'PROBLEM', pr['id'], 'x', 'ALL', 422)
        self.comment(self.agent, 'NOTHING', pr['id'], expected=404)
        self.comment(self.agent, 'INCIDENT', pr['id'], expected=404)
        once = uuid.uuid4().hex
        first = self.comment(self.agent, 'PROBLEM', pr['id'], once=once)
        self.assertEqual(self.comment(self.agent, 'PROBLEM', pr['id'], once=once)['id'], first['id'])
        self.assertEqual(RecordComment.objects.count(), 1)
        self.assertEqual(Problem.objects.get(id=pr['id']).row_version, pr['version'])
        row = RecordComment.objects.get()
        with self.assertRaises(Exception), transaction.atomic(): RecordComment.objects.filter(id=row.id).update(body='고침')
        with self.assertRaises(Exception), transaction.atomic(): row.delete()

    def test_a_record_that_is_over_takes_no_more_comments(self):
        found = self.records()
        models = dict(PROBLEM=(Problem, 'CANCELLED'), CHANGE=(ChangeRequest, 'CANCELLED'), RELEASE=(Release, 'CANCELLED'), WORK_ORDER=(ChangeWorkOrder, 'CANCELLED'), KNOWLEDGE=(KnowledgeArticle, 'RETIRED'),
                      SLA_CONTRACT=(SlaContract, 'CANCELLED'), SLA_EVALUATION=(SlaEvaluation, 'CLOSED'), CI=(ConfigurationItem, 'RETIRED'), PURCHASE_REQUISITION=(PurchaseRequisition, 'CANCELLED'),
                      PURCHASE_ORDER=(PurchaseOrder, 'CANCELLED'), FEEDBACK=(Feedback, 'DONE'))
        for key, (model, status) in models.items():
            with self.subTest(key=key):
                self.comment(self.manager, key, found[key], '진행 중에 쓴 글')
                model.objects.filter(id=found[key]).update(status=status, **({'finalized_at': timezone.now()} if key == 'SLA_EVALUATION' else {}))
                answer = self.comment(self.manager, key, found[key], '끝난 뒤의 글', 'PUBLIC', 409)
                self.assertEqual(answer['error']['code'], 'RECORD_CLOSED')
                shown = self.tab(self.manager, key, found[key], 'comments')
                self.assertIsNone(shown['command']); self.assertIn('종료된 건에는 댓글을 쓸 수 없습니다.', shown['related']['notice'])
                self.assertEqual([c['text'] for c in shown['related']['items']], ['진행 중에 쓴 글'])
        rc.note(self.manager, 'PROBLEM', Problem.objects.get(id=found['PROBLEM']), '[이관 결과] 변경 종료')  # the product still leaves its own notes
        self.assertEqual(RecordComment.objects.filter(object_id=found['PROBLEM']).count(), 2)

    def test_a_closed_incident_takes_no_comments_until_it_is_reopened(self):
        ident = self.records()['INCIDENT']
        say = lambda expected: self.call(self.employee, f'/api/v1/incidents/{ident}/comments', dict(body='아직 안 됩니다', visibility='PUBLIC', expected_version=Ticket.objects.get(id=ident).row_version), expected)
        say(201)
        for status in ('CLOSED', 'CANCELLED', 'TRANSFERRED'):
            Ticket.objects.filter(id=ident).update(status=status)
            self.assertEqual(say(409)['error']['code'], 'RECORD_CLOSED')
            self.assertEqual('재처리' in self.tab(self.employee, 'INCIDENT', ident, 'comments')['related']['notice'], status == 'CLOSED')
        Ticket.objects.filter(id=ident).update(status='IN_PROGRESS')
        say(201)
        self.assertIsNotNone(self.tab(self.employee, 'INCIDENT', ident, 'comments')['command'])

    def test_a_public_comment_is_told_to_the_other_side(self):
        pr = self.problem()
        told = lambda: Notification.objects.filter(subject__startswith='[댓글]', recipient=self.agent).count()
        self.comment(self.manager, 'PROBLEM', pr['id']); self.assertEqual(told(), 0)
        self.comment(self.agent, 'PROBLEM', pr['id'], visibility='PUBLIC'); self.assertEqual(told(), 0)
        self.comment(self.manager, 'PROBLEM', pr['id'], visibility='PUBLIC'); self.assertEqual(told(), 1)
        RoleGrant.objects.create(organization=self.org, person=self.employee, role='ASSET_MANAGER')
        requisition = self.records()['PURCHASE_REQUISITION']
        self.comment(self.manager, 'PURCHASE_REQUISITION', requisition, visibility='PUBLIC')
        self.assertEqual(Notification.objects.get(recipient=self.employee, subject__startswith='[댓글]').link, f'/procurement/requisitions/{requisition}')

    def test_the_history_holds_assignments_and_approvals(self):
        c = self.change()
        c = self.call(self.agent, f"/api/v1/changes/{c['id']}/actions", dict(action='SUBMIT', expected_version=c['version']))
        obj = ChangeRequest.objects.get(id=c['id'])
        WorkAssignment.objects.create(organization=self.org, object_key='CHANGE', object_id=obj.id, kind='PERSON', from_group=self.group, to_group=self.group, from_person=self.agent, to_person=self.manager, reason='휴가', actor=self.agent)
        ChangeApproval.objects.create(organization=self.org, change=obj, approver=self.manager, decision='REJECTED', reason='보완 필요', decided_at=timezone.now())
        items = self.tab(self.agent, 'CHANGE', obj.id, 'history')['related']['items']
        self.assertEqual(items[0]['title'], '변경 승인 · 1차: 반려'); self.assertEqual(items[0]['text'], '보완 필요')
        self.assertTrue(items[1]['title'].startswith('담당자 이관: ')); self.assertEqual(items[1]['text'], '휴가')
        self.assertEqual([h['title'] for h in items[2:]], ['접수 → 변경계획', '담당 접수: Helpdesk (담당자 미지정) → Helpdesk / agent', '접수'])

    def test_the_reasons_of_a_review_stay_with_the_writers(self):
        article = KnowledgeArticle.objects.get(id=self.records()['KNOWLEDGE'])
        ChangeHistory.objects.create(organization=self.org, object_key='KNOWLEDGE', object_id=article.id, actor=self.manager, from_status='REVIEW', to_status='PUBLISHED', reason='내부 검토 의견')
        read = lambda p: self.tab(p, 'KNOWLEDGE', article.id, 'history')['related']['items'][0]['text']
        self.assertEqual((read(self.manager), read(self.employee)), ('내부 검토 의견', ''))

    def test_the_result_of_a_transfer_comes_back_as_a_comment(self):
        from .itsm_flow import status_changed
        pr, c = self.problem(), self.change()
        link = ProcessLink.objects.create(organization=self.org, source_key='PROBLEM', source_id=pr['id'], source_number=pr['number'], target_key='CHANGE', target_id=c['id'], target_number=c['number'], reason='수정', actor=self.agent)
        ChangeRequest.objects.filter(id=c['id']).update(status='CLOSED', outcome='SUCCESSFUL', planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1))
        status_changed(self.manager, 'CHANGE', ChangeRequest.objects.get(id=c['id']))
        row = RecordComment.objects.get(object_key='PROBLEM', object_id=pr['id'])
        self.assertTrue(row.body.startswith('[이관 결과] 변경 ' + c['number'])); self.assertEqual(row.visibility, 'INTERNAL')
        link.refresh_from_db(); self.assertIsNotNone(link.finished_at)

    def test_the_assignee_of_the_source_hears_of_the_result_once(self):
        from .itsm_flow import status_changed
        told = lambda: Notification.objects.filter(recipient=self.agent, subject__contains='이관 결과').count()
        for status, expected in (('ANALYSIS', 1), ('CANCELLED', 1)):  # a source that is over keeps the comment only
            pr, c = self.problem(), self.change()
            Problem.objects.filter(id=pr['id']).update(status=status, assignee=self.agent)
            ProcessLink.objects.create(organization=self.org, source_key='PROBLEM', source_id=pr['id'], source_number=pr['number'], target_key='CHANGE', target_id=c['id'], target_number=c['number'], reason='수정', actor=self.agent)
            ChangeRequest.objects.filter(id=c['id']).update(status='CANCELLED')
            status_changed(self.manager, 'CHANGE', ChangeRequest.objects.get(id=c['id']))
            self.assertEqual(told(), expected); self.assertTrue(RecordComment.objects.filter(object_id=pr['id']).exists())

    def test_a_layout_of_the_designer_does_not_take_the_tabs_away(self):
        app_runtime.app_for(self.manager, 'PROBLEM')
        MetaApp.objects.filter(organization=self.org, object__key='PROBLEM').update(sections=[dict(title='상태 이력', related='history'), dict(title='내용', related='content')])
        self.assertEqual([t['label'] for t in self.tabs(self.manager, 'PROBLEM', self.problem()['id'])], ['처리 단계', *TABS])
