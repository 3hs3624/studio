"""고객사 (Tenant, C-40, ADR-081): 자료와 설정의 구분, 조회 범위, 고객사 관리 (E-22)."""
import json
import uuid
from datetime import timedelta

from django.apps import apps
from django.test import TestCase
from django.utils import timezone

from . import policies, services as s, tenancy
from .models import (Asset, BusinessCalendar, ChangeRequest, ConfigurationItem, DestructionBatch, Document, DocumentFolder, IntakeChannel, KnowledgeArticle, Notification, Organization, Person, PolicyValue, PriorityRule, Problem,
                     ReportDefinition, ReportRun, RoleGrant, SLAPolicy, StatusHistory, Tenant, TenantMember, Ticket, TicketResource)
from .test_incident_problem_standard import Base


class Two(Base):
    """`main` is the default customer of employee, agent and orgadmin; `beta` the one of peer; manager handles both."""
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.main = Tenant.objects.get(organization=cls.org)
        cls.beta = Tenant.objects.create(organization=cls.org, code='BETA', name='베타산업')
        cls.peer.tenant = cls.beta
        cls.peer.save()
        TenantMember.objects.create(organization=cls.org, person=cls.manager, tenant=cls.beta)

    def own(self, person=None, title='베타 장애', **data):
        out = self.ok(self.post(person or self.peer, '/api/v1/incidents', dict(dict(title=title, description='내용', impact=2, urgency=2), **data)), 201)
        return Ticket.objects.get(id=out['id'])

    def pick(self, person, tenant):
        self.client.force_login(person.user)
        r = self.client.post('/customer', dict(tenant=str(tenant.id) if tenant else '', next='/work/incidents'))
        self.assertRedirects(r, '/work/incidents', fetch_redirect_response=False)

    def send(self, path, data, method='post'):
        """As the person who is signed in, with the customer picked before."""
        return getattr(self.client, method)(path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)

    def numbers(self, person, **headers):
        self.client.force_login(person.user)
        return {x['number'] for x in self.client.get('/api/v1/incidents?scope=queue', **headers).json()['items']}

    def force(self, tenant, key, **values):
        PolicyValue.objects.filter(organization=self.org, tenant=tenant, key=key, status='APPLIED').update(status='PAST', ended_at=timezone.now())
        return PolicyValue.objects.create(organization=self.org, tenant=tenant, key=key, version=PolicyValue.objects.filter(organization=self.org, tenant=tenant, key=key).count() + 1, values=policies.checked(key, values),
                                          status='APPLIED', applied_at=timezone.now(), reason='시험', created_by=self.admin)


class ModelTests(TestCase):
    def test_every_model_is_in_one_list(self):
        names = {m.__name__ for m in apps.get_app_config('desk').get_models()} - {'Person'}
        lists = [tenancy.OWN, tenancy.SETTING, tenancy.THROUGH, tenancy.REACHED, tenancy.SHARED]
        for n in names: self.assertEqual(sum(n in x for x in lists), 1, f'{n}: 고객사 구분(desk/tenancy.py)의 목록 하나에 넣어야 합니다.')
        self.assertEqual({n for x in lists for n in x} - names, set())

    def test_the_columns_match_the_lists(self):
        for m in apps.get_app_config('desk').get_models():
            fields = {f.name for f in m._meta.fields}
            self.assertEqual('tenant' in fields, m.__name__ in {*tenancy.OWN, *tenancy.SETTING, 'Person', 'TenantMember'}, m.__name__)
            for f in tenancy._parents(m.__name__) if m.__name__ in tenancy.THROUGH else []: self.assertIn(f, fields, m.__name__)

    def test_an_organization_starts_with_one_customer(self):
        o = Organization.objects.create(name='새 조직', code='NEW-1')
        t = Tenant.objects.get(organization=o)
        self.assertEqual((t.code, t.is_default, t.active), ('NEW-1', True, True))


class SingleTests(Base):
    def test_with_one_customer_nothing_differs(self):
        t = self.dispatched(impact=2, urgency=2)
        self.assertEqual(t.tenant.is_default, True)
        self.client.force_login(self.manager.user)
        page = self.client.get('/work/incidents')
        self.assertContains(page, t.number)
        self.assertNotContains(page, 'tenant-picker')
        from . import objects
        self.assertNotIn('tenant', {f['key'] for f in objects.fields(self.org, 'INCIDENT')})
        self.assertEqual(policies.origin(policies.target(self.admin), 'incident.reopen'), '')


class VisibilityTests(Two):
    def test_records_of_another_customer_never_appear(self):
        a, b = self.new(impact=2, urgency=2)['number'], self.own()
        self.assertEqual((b.tenant, Ticket.objects.get(number=a).tenant), (self.beta, self.main))
        self.assertEqual(self.numbers(self.manager), {a, b.number})
        RoleGrant.objects.create(organization=self.org, person=self.agent, role='SERVICE_MANAGER')  # every right, but not this customer
        self.assertEqual(self.numbers(self.agent), {a})
        for path in (f'/api/v1/incidents/{b.id}', f'/work/incidents/{b.id}', f'/api/v1/objects/INCIDENT/{b.id}'): self.assertEqual(self.client.get(path).status_code, 404, path)
        for path in ('/work/incidents', '/work/incidents?q=' + b.number, '/work/incidents?export=xlsx', '/systems/service', '/'):
            r = self.client.get(path)
            self.assertEqual(r.status_code, 200, path)
            self.assertNotIn(b.title.encode(), r.content.replace(b'value="' + b.number.encode(), b''), path)
        self.assertEqual(self.ok(self.post(self.agent, f'/api/v1/incidents/{b.id}/assign', dict(group_id=str(self.group.id), assignee_id=None, expected_version=b.row_version)), 404)['error']['code'], 'NOT_FOUND')

    def test_picking_one_of_several_customers(self):
        a, b = self.new(impact=2, urgency=2)['number'], self.own().number
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/incidents'), 'tenant-picker')
        self.pick(self.manager, self.beta)
        page = self.client.get('/work/incidents')
        self.assertContains(page, b); self.assertNotContains(page, a)
        made = self.send('/api/v1/incidents', dict(title='x', description='x', impact=3, urgency=3))
        self.assertEqual(Ticket.objects.get(id=made.json()['id']).tenant, self.beta)
        self.pick(self.manager, None)
        self.assertContains(self.client.get('/work/incidents'), a)
        # someone with a single customer has nothing to choose, and cannot pick a foreign one
        self.client.force_login(self.agent.user)
        self.assertNotContains(self.client.get('/work/incidents'), 'tenant-picker')
        self.client.post('/customer', dict(tenant=str(self.beta.id), next='https://example.com/'))
        self.assertNotIn('tenant', self.client.session)

    def test_the_api_names_the_customer_in_a_header(self):
        a, b = self.new(impact=2, urgency=2)['number'], self.own().number
        self.assertEqual(self.numbers(self.manager, HTTP_X_TENANT='BETA'), {b})
        self.assertEqual(self.numbers(self.manager, HTTP_X_TENANT=self.main.code), {a})
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get('/api/v1/incidents', HTTP_X_TENANT='BETA').status_code, 404)

    def test_the_list_and_the_record_name_the_customer(self):
        mine = self.own()
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get('/work/incidents'), 'data-label="고객사"')
        self.assertContains(self.client.get(f'/work/incidents/{mine.id}'), '고객사</dt>')
        self.client.post('/customer', dict(tenant=str(self.beta.id)))
        self.assertNotContains(self.client.get('/work/incidents'), 'data-label="고객사"')

    def test_a_customer_out_of_use_disappears(self):
        b = self.own()
        Tenant.objects.filter(id=self.beta.id).update(active=False)
        self.assertEqual(self.numbers(self.manager), set())
        self.assertEqual(tenancy.handlers([self.manager, self.peer], b), [])
        Tenant.objects.filter(id=self.beta.id).update(active=True)
        self.assertEqual(self.numbers(self.manager), {b.number})

    def test_the_customer_of_a_record_is_a_field(self):
        from . import conditions, objects
        b = self.own()
        self.assertIn('tenant', {f['key'] for f in objects.fields(self.org, 'INCIDENT')})
        self.assertEqual(objects.values(self.org, 'INCIDENT', b)['tenant'], '베타산업')
        self.assertTrue(conditions.evaluate({'field': 'tenant', 'op': 'eq', 'value': '베타산업'}, objects.values(self.org, 'INCIDENT', b), objects.fields(self.org, 'INCIDENT')))

    def test_people_are_offered_and_told_by_customer(self):
        b = self.own()
        self.assertFalse(Notification.objects.filter(ticket=b, recipient=self.agent).exists())
        from .itsm_flow import assignment_choices
        offered = {x['value'] for x in assignment_choices(self.manager, 'INCIDENT', b)}
        self.assertIn(f'{self.group.id}:{self.manager.id}', offered)
        self.assertNotIn(f'{self.group.id}:{self.agent.id}', offered)
        out = self.ok(self.post(self.manager, f'/api/v1/incidents/{b.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.agent.id), expected_version=b.row_version)), 409)
        self.assertEqual(out['error']['code'], 'NOT_HANDLED')
        from .service_desk import notify_assigned
        notify_assigned(b, self.group, None, '시험으로')  # the whole group, of which the agent does not handle this customer
        told = set(Notification.objects.filter(ticket=b).values_list('recipient_id', flat=True))
        self.assertIn(self.manager.id, told)
        self.assertLessEqual(told, {self.manager.id, self.peer.id})


class RecordTests(Two):
    def test_records_of_two_customers_are_not_joined(self):
        b = self.own()
        out = self.post(self.manager, f'/api/v1/incidents/{b.id}/resources', dict(resource_type='CI', resource_id=str(self.ci.id), expected_version=b.row_version))
        self.assertEqual((out.status_code, out.json()['error']['code']), (409, 'TENANT_MIXED'), out.content.decode())
        mine = ConfigurationItem.objects.create(organization=self.org, tenant=self.beta, ci_no='C-B', name='베타 장비', type='SERVER')
        self.assertEqual(self.post(self.manager, f'/api/v1/incidents/{b.id}/resources', dict(resource_type='CI', resource_id=str(mine.id), expected_version=b.row_version)).status_code, 200)

    def test_what_is_made_from_a_record_stays_with_its_customer(self):
        b = self.own()
        with tenancy.acting(self.manager):
            from .itsm_flow import _new_change, _new_problem
            data = dict(group_id=str(self.group.id))
            p, c = _new_problem(self.manager, 'INCIDENT', b, data, uuid.uuid4()), _new_change(self.manager, 'INCIDENT', b, data, uuid.uuid4())
        self.assertEqual((p.tenant, c.tenant), (self.beta, self.beta))
        self.assertEqual({Problem.objects.count(), ChangeRequest.objects.count()}, {1})
        with tenancy.acting(self.agent): self.assertEqual((Problem.objects.count(), ChangeRequest.objects.count()), (0, 0))

    def test_a_document_goes_to_the_customer_of_its_record(self):
        from .documents import link
        a, b = Ticket.objects.get(id=self.new(impact=2, urgency=2)['id']), self.own()
        folder = DocumentFolder.objects.create(organization=self.org, name='업무', updated_by=self.admin)
        with tenancy.acting(self.manager):
            d = Document.objects.create(organization=self.org, number='DOC-1', folder=folder, title='점검표', created_by=self.manager)
            self.assertEqual(d.tenant, self.main)
            link(self.manager, dict(kind='INCIDENT', object_id=str(b.id)), uuid.uuid4(), str(d.id))
            d.refresh_from_db()
            self.assertEqual(d.tenant, self.beta)
            with self.assertRaises(s.BusinessError) as caught: link(self.manager, dict(kind='INCIDENT', object_id=str(a.id)), uuid.uuid4(), str(d.id))
        self.assertEqual(caught.exception.code, 'TENANT_MIXED')

    def test_new_records_need_a_customer_the_person_handles(self):
        with tenancy.acting(self.agent), self.assertRaises(s.BusinessError) as caught:
            Asset.objects.create(organization=self.org, tenant=self.beta, asset_no='X', name='x')
        self.assertEqual(caught.exception.code, 'TENANT_NOT_CHOSEN')
        with tenancy.acting(self.manager, str(self.beta.id)): self.assertEqual(Asset.objects.create(organization=self.org, asset_no='X', name='x').tenant, self.beta)
        with tenancy.acting(self.manager): self.assertEqual(Asset.objects.create(organization=self.org, asset_no='Y', name='y').tenant, self.main)  # nothing chosen: the default one

    def test_parts_of_a_record_follow_it(self):
        b = self.own()
        self.assertTrue(StatusHistory.objects.filter(ticket=b).exists())
        with tenancy.acting(self.agent): self.assertFalse(StatusHistory.objects.filter(ticket_id=b.id).exists())
        with tenancy.acting(self.peer): self.assertTrue(StatusHistory.objects.filter(ticket_id=b.id).exists())
        with tenancy.only(self.main): self.assertEqual(tenancy.of(StatusHistory._base_manager.filter(ticket=b).first()), self.beta.id)


class SettingTests(Two):
    KEY = 'incident.reopen'

    def field(self): return next(iter(policies.POLICIES[self.KEY]['fields']))

    def test_the_common_value_applies_until_the_customer_sets_its_own(self):
        f, a, b = self.field(), Ticket.objects.get(id=self.new(impact=2, urgency=2)['id']), self.own()
        read = lambda: (policies.value(a, self.KEY, f), policies.value(b, self.KEY, f))
        self.force(None, self.KEY, **{f: 11})
        self.assertEqual(read(), (11, 11))
        self.force(self.beta, self.KEY, **{f: 4})
        self.assertEqual(read(), (11, 4))
        self.assertEqual([d['key'] for d in policies.differences(self.beta)], [self.KEY])
        self.assertEqual([t.id for t in policies.followers(self.org, self.KEY)], [self.main.id])
        with tenancy.acting(self.peer): self.assertEqual(policies.value(self.org, self.KEY, f), 4)

    def test_the_screen_edits_the_chosen_customer(self):
        key, f = 'request.proxy', next(iter(policies.POLICIES['request.proxy']['fields']))
        common, own = list(policies.POLICIES[key]['fields'][f]['options'])[:2]
        self.force(None, key, **{f: common})
        TenantMember.objects.create(organization=self.org, person=self.admin, tenant=self.beta)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get('/console/policies'), '공통 값')
        self.pick(self.admin, self.beta)
        self.assertContains(self.client.get(f'/console/policies/{key}'), '베타산업')
        def put(data):
            row = self.ok(self.send(f'/api/v1/policies/{key}', data), 201)
            return self.ok(self.send(f"/api/v1/policies/values/{row['id']}/submit", dict(confirmed=True, expected_version=row['row_version'])))
        put(dict(values={f: own}, reason='고객 요청'))
        self.assertEqual((policies.value(self.beta, key, f), policies.value(self.main, key, f)), (own, common))
        put(dict(follow=True, reason='공통으로'))
        self.assertEqual((policies.value(self.beta, key, f), policies.origin(self.beta, key)), (common, '공통 값'))
        self.assertEqual(self.ok(self.send(f'/api/v1/policies/{key}', dict(follow=True, reason='다시')), 409)['error']['code'], 'NOTHING_CHANGED')

    def test_a_priority_table_of_its_own(self):
        from . import itsm_rules
        for impact in (1, 2, 3):
            for urgency in (1, 2, 3): PriorityRule.objects.create(organization=self.org, tenant=self.beta, process='INCIDENT', impact=impact, urgency=urgency, priority=1, updated_by=self.admin)
        a, b = Ticket.objects.get(id=self.new(impact=3, urgency=3)['id']), self.own(impact=3, urgency=3)
        self.assertNotEqual(a.incident.priority, 1)
        self.assertEqual(b.incident.priority, 1)
        self.assertNotEqual(itsm_rules.matrix(self.org, 'INCIDENT'), itsm_rules.matrix(self.org, 'INCIDENT', self.beta.id))

    def test_target_times_of_its_own(self):
        cal = BusinessCalendar.objects.create(organization=self.org, name='24', timezone='Asia/Seoul', weekdays=list(range(7)), starts_at='00:00', ends_at='24:00', holidays=[])
        for tenant, minutes in ((None, 240), (self.beta, 60)):
            for level in range(1, 6): SLAPolicy.objects.create(organization=self.org, tenant=tenant, calendar=cal, name=f'P{level}', priority=level, version=1, response_minutes=30, resolution_minutes=minutes, warning_percent=80, pause_on_pending=True)
        a, b = Ticket.objects.get(id=self.new(impact=2, urgency=2)['id']), self.own()
        self.assertEqual([round((t.sla_instance.resolution_due_at - t.created_at).total_seconds() / 60) for t in (a, b)], [240, 60])

    def test_a_calendar_of_its_own(self):
        from .change_rules import business_day_end
        cal = BusinessCalendar.objects.create(organization=self.org, name='주말 근무', timezone='Asia/Seoul', weekdays=[5, 6], starts_at='09:00', ends_at='18:00', holidays=[])
        BusinessCalendar.objects.create(organization=self.org, name='평일', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=[])
        Tenant.objects.filter(id=self.beta.id).update(calendar=cal)
        monday = timezone.make_aware(timezone.datetime(2026, 11, 2, 10))
        a, b = Ticket.objects.get(id=self.new(impact=2, urgency=2)['id']), self.own()
        self.assertEqual([timezone.localtime(business_day_end(t, monday, 1)).day for t in (a, b)], [3, 7])

    def test_a_common_row_is_not_changed_for_one_customer(self):
        rule = PriorityRule.objects.create(organization=self.org, process='INCIDENT', impact=1, urgency=1, priority=1, updated_by=self.admin)
        with tenancy.acting(self.manager, str(self.beta.id)), self.assertRaises(s.BusinessError) as caught: rule.save()
        self.assertEqual(caught.exception.code, 'COMMON_VALUE')


class WorkTests(Two):
    """Work without a person asking: reports, channels, periods."""
    def report(self, **data):
        d = ReportDefinition(organization=self.org, code='R', name='장애', dataset='INCIDENTS_BY_STATUS', params={}, owner=self.manager, row_version=1, recipients=[], **data)
        d.save()
        return d

    def test_a_report_shows_what_its_reader_handles(self):
        from .reports import execute
        self.own()
        d = self.report()
        self.dispatched(impact=2, urgency=2)
        self.assertEqual(sum(r[-1] for r in execute(d, 'MANUAL').rows), 2)
        self.assertFalse(tenancy.covers(self.agent, self.manager))
        self.assertTrue(tenancy.covers(self.manager, self.agent))
        d.owner = self.agent; d.save()
        self.assertEqual(sum(r[-1] for r in execute(d, 'MANUAL').rows), 1)
        self.assertEqual(ReportRun.objects.count(), 2)

    def test_the_service_level_counts_the_customer_of_the_contract(self):
        from . import slm
        self.new(impact=2, urgency=2); self.own(); self.own(title='둘째')
        now = timezone.now()
        for tenant, count in ((self.main, 1), (self.beta, 2)):
            with tenancy.only(tenant): self.assertEqual(slm._inc_count(self.org, now - timedelta(days=1), now + timedelta(days=1), None)[2], count)

    def test_a_channel_registers_for_its_customer(self):
        import hashlib
        c = IntakeChannel.objects.create(organization=self.org, tenant=self.beta, code='MON', name='감시', kind='EVENT', run_as=self.manager, token_hash=hashlib.sha256(b't' * 40).hexdigest(), issued=True, active=True, min_severity='INFO', rate_limit=60, updated_by=self.admin)
        from .intake import receive
        out, status = receive(c.id, 'EVENT', 't' * 40, json.dumps(dict(event_id='1', alert_key='k', severity='CRITICAL', summary='디스크', ci='C1')).encode(), uuid.uuid4())
        self.assertEqual(status, 201, out)
        t = Ticket.objects.get(title__contains='디스크')
        self.assertEqual(t.tenant, self.beta)
        self.assertFalse(TicketResource.objects.filter(ticket=t).exists())  # C1 is an item of the default customer

    def test_each_customer_keeps_records_for_its_own_period(self):
        from . import retention
        old = timezone.now() - timedelta(days=365 * 4)
        a, b = Ticket.objects.get(id=self.new(impact=2, urgency=2)['id']), self.own()
        for t in (a, b):
            Ticket.objects.filter(id=t.id).update(status='CLOSED', created_at=old)
            StatusHistory.objects.create(organization=self.org, ticket=t, from_status='IN_PROGRESS', to_status='CLOSED', actor=self.manager, reason='완료')
        from django.db import connection
        with connection.cursor() as cursor:
            cursor.execute("SELECT count(*) FROM desk_statushistory WHERE to_status='CLOSED'")
            self.assertEqual(cursor.fetchone()[0], 2)
        given = {**policies.values(self.org, 'record.retention'), 'use': 'ON', 'years': 3}
        self.force(self.beta, 'record.retention', **given)
        later = timezone.now() + timedelta(days=365 * 3 + 5)
        retention.due(later)
        batch = DestructionBatch.objects.get()
        self.assertEqual((batch.tenant, [i.number for i in batch.items.all()], batch.logs_listed), (self.beta, [b.number], 0))


class CustomerPageTests(Two):
    def call(self, person, path, data, expected, method='post'):
        self.client.force_login(person.user)
        return self.ok(self.send(path, data, method), expected)

    def test_only_who_manages_people_and_rights(self):
        for person, status in ((self.admin, 200), (self.manager, 403)):
            self.client.force_login(person.user)
            self.assertEqual(self.client.get('/console/customers').status_code, status)
            self.assertEqual(self.client.get('/api/v1/customers').status_code, status)
        self.call(self.manager, '/api/v1/customers', dict(code='C1', name='c', reason='x'), 403)

    def test_register_change_and_stop(self):
        out = self.call(self.admin, '/api/v1/customers', dict(code='acme', name='아크메', reason='신규 계약'), 201)
        self.assertEqual(out['code'], 'ACME')
        self.call(self.admin, '/api/v1/customers', dict(code='ACME', name='둘', reason='x'), 409)
        self.call(self.admin, '/api/v1/customers', dict(code='1', name='둘', reason='x'), 422)
        path, body = f"/api/v1/customers/{out['id']}", dict(code='ACME', name='아크메 주식회사', calendar_id=None, active=False, reason='계약 종료', expected_version=1)
        self.assertFalse(self.call(self.admin, path, body, 200, 'patch')['active'])
        self.call(self.admin, path, body, 409, 'patch')  # changed in the meantime
        stopped = self.call(self.admin, f'/api/v1/customers/{self.main.id}', dict(body, code=self.main.code, name='기본', expected_version=self.main.row_version), 409, 'patch')
        self.assertEqual(stopped['error']['code'], 'DEFAULT_CUSTOMER')
        self.assertEqual({x['code'] for x in self.client.get('/api/v1/customers').json()['items']}, {self.main.code, 'BETA', 'ACME'})
        self.assertContains(self.client.get('/console/customers'), '아크메 주식회사')

    def test_people_of_a_customer(self):
        path = f'/api/v1/customers/{self.beta.id}/people'
        put = lambda role, status=200, person=self.agent: self.call(self.admin, path, dict(person_id=str(person.id), role=role, reason='배치'), status)
        put('HANDLES'); put('HANDLES', 409)
        self.assertEqual(tenancy.handled_ids(self.agent), {self.main.id, self.beta.id})
        put('HOME')  # keeps nothing of the former home
        self.assertEqual(tenancy.handled_ids(Person.objects.get(id=self.agent.id)), {self.beta.id})

    def test_open_work_is_handed_over_first(self):
        self.dispatched(impact=2, urgency=2)
        path = f'/api/v1/customers/{self.beta.id}/people'
        out = self.call(self.admin, path, dict(person_id=str(self.agent.id), role='HOME', reason='이동'), 409)
        self.assertEqual(out['error']['code'], 'STILL_HOLDS')
        b = self.own()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{b.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.manager.id), expected_version=b.row_version)))
        self.assertEqual(self.call(self.admin, path, dict(person_id=str(self.manager.id), role='NONE', reason='이동'), 409)['error']['code'], 'STILL_HOLDS')
        self.assertEqual(self.call(self.admin, path, dict(person_id=str(self.peer.id), role='NONE', reason='이동'), 409)['error']['code'], 'HOME_CUSTOMER')

    def test_work_of_another_customer_is_counted_at_the_handover(self):
        from .handover import check_free, holds
        b = self.own()
        self.ok(self.post(self.manager, f'/api/v1/incidents/{b.id}/assign', dict(group_id=str(self.group.id), assignee_id=str(self.manager.id), expected_version=b.row_version)))
        with tenancy.acting(self.admin):
            seen = holds(self.manager)
            self.assertEqual((seen['records'], seen['others']), ([], 1))
            with self.assertRaises(s.BusinessError): check_free(self.manager)
