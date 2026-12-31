"""The count board of the 현황 screens: what each card counts, and its arrangement in the Application Designer (ADR-117)."""
import uuid
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from . import count_board as cb, metadata, packages
from .models import (Asset, AuditEvent, ChangeRequest, ChangeWorkOrder, DataRestriction, MetaApp, ObjectExtension, ObjectList, Problem, RecordReturn, RoleGrant, StatusHistory, Ticket)
from . import test_standard_process as standard
from .test_objects import NoCodeHelpers
from .tests import Fixtures

PATHS = {'INCIDENT': '/work/incidents/open', 'PROBLEM': '/work/problems/open', 'CHANGE': '/work/changes/open', 'WORK_ORDER': '/work/change-tasks/open'}


@override_settings(SECURE_SSL_REDIRECT=False)
class CountBoardTests(NoCodeHelpers, Fixtures, TestCase):
    install = standard.StandardProcessTests.install

    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='SOLUTION_OPERATOR')
        RoleGrant.objects.create(organization=cls.org, person=cls.admin, role='SERVICE_MANAGER')

    # ---- helpers ----
    def open(self, person, path):
        self.client.force_login(person.user)
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200, path)
        return page

    def board(self, key, person=None): return self.open(person or self.manager, PATHS[key]).context['board']

    def numbers(self, key, title): return {m['label']: m['value'] for x in self.board(key)['rows'] if x['title'] == title for m in x['metrics']}

    def every_card_opens_what_it_counts(self, rows, base=''):
        for row in rows:
            for m in row['metrics']:
                with self.subTest(m['url']): self.assertEqual(self.client.get(base + m['url']).context['total'], m['value'])

    def record(self, model, title, **data):
        return model.objects.create(organization=self.org, number=uuid.uuid4().hex[:12], title=title, group=self.group, **data)

    def change(self, title, status, **data):
        return self.record(ChangeRequest, title, status=status, description='x', requested_by=self.manager, **data)

    def save(self, board, code='INCIDENT', expected=200):
        metadata.ensure(self.org)
        app = MetaApp.objects.get(organization=self.org, code=code)
        return self.ok(self.post(self.admin, f'/api/v1/metadata/apps/{code}', dict(title=app.title, expected_version=app.row_version, reason='건수 현황', layout=dict(board=board))), expected)

    # ---- what the cards count ----
    def test_tickets_nobody_has_and_tickets_that_came_back(self):
        made = [Ticket.objects.get(id=self.ok(self.post(self.employee, '/api/v1/incidents', dict(title=f'장애 {n}', description='x', impact=2, urgency=2)), 201)['id']) for n in range(4)]
        Ticket.objects.filter(id=made[0].id).update(status='IN_PROGRESS', assignee=self.agent, group=self.group)
        Ticket.objects.filter(id=made[1].id).update(status='RETURNED')  # its registrant has to correct it: nobody can take it
        StatusHistory.objects.create(organization=self.org, ticket=made[0], from_status='CLOSED', to_status='IN_PROGRESS', actor=self.employee)
        self.assertEqual(self.numbers('INCIDENT', '조치 대상'), {'담당자 미지정': 2, '재처리': 1})
        board = self.board('INCIDENT')
        self.assertEqual([(m['label'], m['value'], m['state']) for m in board['line']], [('진행 중', 4, 'OK'), ('SLA 초과', 0, 'OK'), ('담당자 미지정', 2, 'WARN')])
        self.every_card_opens_what_it_counts(board['rows'], PATHS['INCIDENT'])

    def test_problems_by_target_date_and_under_observation(self):
        self.install()
        today = timezone.localdate()
        for title, status, due in (('지남', 'ANALYSIS', -1), ('오늘', 'NEW', 0), ('임박', 'KNOWN_ERROR', 1), ('먼 날', 'ANALYSIS', 40), ('관찰 중', 'RESOLVED', -5)):
            texts = {} if status == 'NEW' else dict(root_cause='x', workaround='y', resolution='z')
            pr = self.record(Problem, title, status=status, created_by=self.manager, **texts)
            ObjectExtension.objects.create(organization=self.org, object_key='PROBLEM', object_id=pr.id, values={'target_date': (today + timedelta(days=due)).isoformat()}, updated_by=self.manager)
        self.assertEqual(self.numbers('PROBLEM', '목표일'), {'목표일 임박': 2, '목표일 초과': 1})
        self.assertEqual(self.numbers('PROBLEM', '표시'), {'반려됨': 0, '재발 관찰': 1})
        self.every_card_opens_what_it_counts(self.board('PROBLEM')['rows'], PATHS['PROBLEM'])

    def test_the_closing_card_counts_only_problems_that_wait_for_their_confirmation(self):
        self.install()
        for title, status in (('확인 대기 건', 'CLOSING'), ('이미 끝난 건', 'CLOSED'), ('그만둔 건', 'CANCELLED')):
            self.record(Problem, title, status=status, created_by=self.manager, root_cause='x', workaround='y', resolution='z')
        self.assertEqual(self.numbers('PROBLEM', '단계별')['종료'], 1)  # what is over or cancelled is no longer 현황
        card = next(m for x in self.board('PROBLEM')['rows'] if x['title'] == '단계별' for m in x['metrics'] if m['label'] == '종료')
        opened = self.client.get(PATHS['PROBLEM'] + card['url'])
        self.assertEqual(opened.context['total'], 1)
        self.assertContains(opened, '확인 대기 건')
        for title in ('이미 끝난 건', '그만둔 건'): self.assertNotContains(opened, title)

    def test_changes_and_work_orders_by_their_plan(self):
        now = timezone.now()
        plan = lambda start, end: dict(planned_start=now + timedelta(days=start), planned_end=now + timedelta(days=end))
        late = self.change('늦음', 'IMPLEMENTING', type='EMERGENCY', risk='HIGH', assignee=self.agent, **plan(-2, -1))
        self.change('곧 시작', 'SCHEDULED', **plan(3, 4))
        self.change('다음 달', 'SCHEDULED', **plan(30, 31))
        self.change('검토 중', 'REVIEW', **plan(-9, -8))  # its work is over
        self.assertEqual(self.numbers('CHANGE', '조치 대상'), {'담당자 미지정': 3, '7일 안에 시작': 1, '예정 종료 초과': 1})
        self.assertEqual(self.numbers('CHANGE', '유형별'), {'일반': 3, '긴급': 1, '단순': 0})
        self.every_card_opens_what_it_counts(self.board('CHANGE')['rows'], PATHS['CHANGE'])
        noon = timezone.localtime(now).replace(hour=12, minute=0)
        for title, status, start, end in (('지연', 'IN_PROGRESS', now - timedelta(days=3), now - timedelta(hours=1)), ('오늘', 'OPEN', noon, noon + timedelta(days=2)), ('내일', 'OPEN', noon + timedelta(days=1), noon + timedelta(days=2))):
            self.record(ChangeWorkOrder, title, change=late, instructions='x', status=status, created_by=self.manager, planned_start=start, planned_end=end)
        self.assertEqual(self.numbers('WORK_ORDER', '조치 대상'), {'담당자 미지정': 3, '오늘 시작할 작업': 1, '지연 (예정 종료 초과)': 1})
        self.every_card_opens_what_it_counts(self.board('WORK_ORDER')['rows'], PATHS['WORK_ORDER'])

    def test_a_change_without_a_grade_is_counted_apart(self):
        self.install()
        self.change('접수', 'DRAFT')
        self.change('등급 전', 'ASSESSMENT')
        settled = self.change('등급 있음', 'ASSESSMENT', risk='HIGH')
        AuditEvent.objects.create(organization=self.org, actor=self.manager, entity_type='ChangeRequest', entity_id=settled.id, action='CHANGE_GRADED', request_id=uuid.uuid4().hex)
        self.change('승인 중', 'APPROVAL', risk='LOW')
        older = self.change('접수에서 이미 값이 있음', 'DRAFT', risk='HIGH')  # registered under older rules, which asked for the grade
        AuditEvent.objects.create(organization=self.org, actor=self.manager, entity_type='ChangeRequest', entity_id=older.id, action='CHANGE_GRADED', request_id=uuid.uuid4().hex)
        self.assertEqual(self.numbers('CHANGE', '위험도별(등급)'), {'높음(1등급)': 1, '보통(2등급)': 0, '낮음(3등급)': 1, '미정': 3})
        self.assertEqual(self.board('CHANGE')['line'][0]['value'], 5)
        self.every_card_opens_what_it_counts(self.board('CHANGE')['rows'], PATHS['CHANGE'])
        self.assertEqual(self.open(self.manager, '/work/changes?risk=NONE').context['total'], 3)

    def test_only_a_record_returned_to_its_registration_has_nobody_to_wait_for(self):
        self.change('등록으로 반려', 'RETURNED')
        planned = self.change('변경계획으로 반려', 'ASSESSMENT')
        RecordReturn.objects.create(organization=self.org, object_key='CHANGE', object_id=planned.id, kind='APPROVAL', from_status='APPROVAL', to_status='ASSESSMENT', reason='x', actor=self.manager)
        self.assertEqual(self.numbers('CHANGE', '조치 대상')['담당자 미지정'], 1)
        self.assertEqual(self.numbers('CHANGE', '표시'), {'반려됨': 2})

    def test_assets_by_type_stage_and_warranty(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.admin, role='ASSET_MANAGER')
        self.assertEqual([x['title'] for x in cb.asset_board(self.admin)['rows']], ['자산 수', '단계별'])  # without the attributes of the standard
        self.install()
        before = {m['label']: m['value'] for x in cb.asset_board(self.admin)['rows'] for m in x['metrics']}
        today = timezone.localdate()
        for n, (status, kind, days) in enumerate((('STOCK', 'LAPTOP', 60), ('STOCK', 'LAPTOP', 61), ('IN_REPAIR', 'SERVER', -1), ('RETIRED', 'LAPTOP', -30), ('STOCK', None, None))):
            a = Asset.objects.create(organization=self.org, asset_no=f'CNT-{n}', name=f'자산 {n}', status=status)
            values = {**({'asset_type': kind} if kind else {}), **({'warranty_until': (today + timedelta(days=days)).isoformat()} if days is not None else {})}
            if values: ObjectExtension.objects.create(organization=self.org, object_key='ASSET', object_id=a.id, values=values, updated_by=self.admin)
        board = cb.asset_board(self.admin)
        self.assertEqual([x['title'] for x in board['rows']], ['자산 수', '단계별', '유형별', '보증'])
        after = {m['label']: m['value'] for x in board['rows'] for m in x['metrics']}
        self.assertEqual({k: v - before.get(k, 0) for k, v in after.items() if v != before.get(k, 0)},
                         {'조회 가능한 자산': 5, '재고': 3, '수리': 1, '노트북': 2, '서버': 1, '유형 미지정': 1, '보증 만료 임박 (60일 이내)': 1, '보증 만료': 1})
        self.assertEqual([m['label'] for m in board['line']], ['보유 자산', '보증 만료 임박 (60일 이내)', '보증 만료'])
        self.client.force_login(self.admin.user)
        self.every_card_opens_what_it_counts([dict(x, metrics=[m for m in x['metrics'] if m['url'] != '/my-assets']) for x in board['rows']])

    # ---- the arrangement ----
    def test_an_operator_arranges_the_board(self):
        rows = [dict(key='todo', cards=[dict(key='rework.YES'), dict(key='assignee.NONE')]), dict(key='priority', cards=[dict(key='priority.5', hidden=True)]), dict(key='mark', hidden=True)]
        saved = self.save(dict(folded=False, rows=rows, line=['total', 'priority.1']))
        self.assertEqual(saved['layout']['board']['line'], ['total', 'priority.1'])
        page = self.open(self.manager, PATHS['INCIDENT'])
        board = page.context['board']
        self.assertEqual([x['title'] for x in board['rows']], ['조치 대상', '우선순위별', '단계별', 'SLA'])  # what is not named stands behind
        self.assertEqual([m['label'] for m in board['rows'][0]['metrics']], ['재처리', '담당자 미지정'])
        self.assertEqual([m['label'] for m in board['rows'][1]['metrics']], ['P1', 'P2', 'P3', 'P4'])
        self.assertEqual([m['label'] for m in board['line']], ['진행 중', 'P1'])
        self.assertContains(page, '<details class="count-fold" data-fold="INCIDENT" open>')
        carried = [d for kind, key, _, d in packages.components(self.org) if (kind, key) == ('app', 'INCIDENT')]
        self.assertEqual(carried[0]['layout'], saved['layout'])
        self.assertEqual(self.save({})['layout'], {})
        self.assertTrue(self.board('INCIDENT')['folded'])

    def test_what_equals_the_product_is_not_stored(self):
        for key in cb.ROWS:
            offered = cb.card_keys(key)
            same = dict(folded=True, line=cb.LINE[key], rows=[dict(key=row, **({'cards': [dict(key=c, hidden=False) for c in cards]} if (key, row) not in cb.OPEN_ROWS else {})) for row, cards in offered.items()])
            self.assertEqual(cb.validate(key, same), {}, key)
            self.assertEqual(list(offered), list(cb.ROWS[key]))
            self.assertLessEqual(set(cb.LINE[key]) - {'total'}, {c for cards in offered.values() for c in cards})

    def test_wrong_arrangements_are_refused(self):
        for bad in (dict(folded=1), dict(rows={}), dict(rows=[dict(key='risk')]), dict(rows=[dict(key='sla'), dict(key='sla')]), dict(rows=[dict(key='sla', cards=[dict(key='priority.1')])]),
                    dict(rows=[dict(key='sla', hidden='Y')]), dict(line=['nothing']), dict(line=['total', 'total']), dict(line=[1]), dict(other=1), ['total']):
            with self.subTest(bad): self.save(bad, expected=422)
        self.save(dict(folded=False), code='RELEASE', expected=422)
        self.save(dict(rows=[dict(key='type', cards=[])]), code='ASSET', expected=422)

    def test_the_designer_offers_every_board(self):
        for key in cb.ROWS:
            page = self.open(self.admin, f'/console/apps/{key}')
            self.assertEqual(page.context['editor']['board']['line'], cb.LINE[key])
            shown = [r['key'] for r in page.context['editor']['board']['rows']]
            self.assertEqual(shown, [r for r in cb.ROWS[key] if r in shown])
        self.assertIsNone(self.open(self.admin, '/console/apps/RELEASE').context['editor']['board'])

    # ---- cards the organization makes (ADR-118) ----
    def made(self, code, condition, key='CHANGE', name=None, columns=('number', 'title')):
        self.ok(self.post(self.admin, f'/api/v1/object-config/{key}/list', dict(code=code, name=name or code, columns=list(columns), condition=condition, sort_key='created_at', active=True, expected_version=0, reason='현황 카드')))

    def test_a_list_of_the_organization_becomes_a_card(self):
        old, new, done = self.change('오래된 건', 'DRAFT'), self.change('새 건', 'DRAFT'), self.change('끝난 건', 'CANCELLED')
        for c, days in ((old, 3), (done, 9)): ChangeRequest.objects.filter(id=c.id).update(created_at=timezone.now() - timedelta(days=days))
        self.made('WAITING3', {'field': 'created_at', 'op': 'days_ago', 'value': 3}, name='등록 후 3일 지난 건')
        self.made('MINE', {'field': 'requested_by', 'op': 'eq', 'value_context': 'ME'}, name='내가 올린 건')
        self.assertNotIn('직접 만든 항목', [r['title'] for r in self.board('CHANGE')['rows']])  # nothing shows by itself
        self.save(dict(rows=[dict(key='made', cards=[dict(key='made.WAITING3')])], line=['total', 'made.WAITING3', 'made.MINE']), 'CHANGE')
        board = self.board('CHANGE')
        self.assertEqual(board['rows'][0]['title'], '직접 만든 항목')
        self.assertEqual([(m['label'], m['value']) for m in board['rows'][0]['metrics']], [('등록 후 3일 지난 건', 1)])
        self.assertEqual([m['value'] for m in board['line']], [2, 1, 2])
        self.every_card_opens_what_it_counts(board['rows'][:1], PATHS['CHANGE'])
        self.assertContains(self.open(self.manager, '/work/changes/open?made=WAITING3'), '오래된 건')
        self.assertEqual({m['label']: m['value'] for m in self.board('CHANGE', self.admin)['line']}.get('내가 올린 건'), 0)  # the number of the reader
        ObjectList.objects.filter(code='WAITING3').update(active=False)
        self.assertNotIn('직접 만든 항목', [r['title'] for r in self.board('CHANGE')['rows']])
        self.save(dict(rows=[dict(key='made', cards=[dict(key='made.UNKNOWN')])]), 'CHANGE', 422)

    def test_a_condition_only_python_can_decide_is_counted_in_full(self):
        now = timezone.now()
        for hours in (-3, -2, 5): self.change(f'계획 {hours}', 'DRAFT', planned_start=now + timedelta(hours=hours), planned_end=now + timedelta(hours=hours + 1))
        self.made('BACKWARDS', {'field': 'planned_start', 'op': 'lt', 'value_field': 'created_at'})
        self.save(dict(rows=[dict(key='made', cards=[dict(key='made.BACKWARDS')])]), 'CHANGE')
        self.assertEqual(self.numbers('CHANGE', '직접 만든 항목'), {'BACKWARDS': 2})
        self.every_card_opens_what_it_counts(self.board('CHANGE')['rows'][:1], PATHS['CHANGE'])

    def test_a_card_does_not_tell_what_a_reader_may_not_see(self):
        self.change('높음', 'DRAFT', risk='HIGH')
        self.made('HIGH_ONES', {'field': 'risk', 'op': 'eq', 'value': 'HIGH'})
        self.save(dict(rows=[dict(key='made', cards=[dict(key='made.HIGH_ONES')])]), 'CHANGE')
        self.assertEqual(self.numbers('CHANGE', '직접 만든 항목'), {'HIGH_ONES': 1})
        DataRestriction.objects.create(organization=self.org, object_key='CHANGE', code='NO_RISK', kind='HIDDEN', attribute='risk', roles=[], active=True, updated_by=self.admin)
        self.assertEqual(self.numbers('CHANGE', '직접 만든 항목'), {'HIGH_ONES': 0})

    def test_an_asset_card(self):
        RoleGrant.objects.get_or_create(organization=self.org, person=self.admin, role='ASSET_MANAGER')
        for n, status in enumerate(('STOCK', 'RETIRED')): Asset.objects.create(organization=self.org, asset_no=f'MADE-{n}', name='새 자산', status=status)
        self.made('NEW_ASSETS', {'all': [{'field': 'created_at', 'op': 'last_days', 'value': 7}, {'field': 'asset_no', 'op': 'starts_with', 'value': 'MADE-'}]}, 'ASSET', columns=('asset_no', 'name'))
        self.save(dict(rows=[dict(key='made', cards=[dict(key='made.NEW_ASSETS')])]), 'ASSET')
        row = cb.asset_board(self.admin)['rows'][0]
        self.assertEqual([m['value'] for m in row['metrics']], [1])
        self.client.force_login(self.admin.user)
        self.every_card_opens_what_it_counts([row])

    def test_the_list_designer_offers_the_conditions_of_every_object(self):
        from . import condition_form, objects
        self.install()
        for item in objects.catalogue():
            with self.subTest(item['key']):
                page = self.open(self.admin, f"/console/objects/{item['key']}")
                offered = {f['key']: f for f in page.context['condition_fields']}
                self.assertTrue(offered)
                data = dict(code=f"T_{item['key']}", name='x', columns=page.context['starting_columns'], sort_key=page.context['starting_columns'][0], active=True, expected_version=0, reason='x')
                picks = [{'field': f['key'], 'op': 'in', 'value': [f['options'][0]['value']]} for f in offered.values() if f['options']][:5]
                days = [{'field': f['key'], 'op': 'days_ago', 'value': 3} for f in offered.values() if f['type'] in ('date', 'datetime')][:5]
                self.ok(self.post(self.admin, f"/api/v1/object-config/{item['key']}/list", dict(data, condition={'any': picks + days} if picks + days else {})))
        self.assertEqual([o['label'] for o in {f['key']: f for f in condition_form.fields(self.admin, 'CHANGE')}['risk']['options']], ['높음', '보통', '낮음'])
