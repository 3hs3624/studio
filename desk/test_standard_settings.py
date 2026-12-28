"""Settings of ADR-094: what the first record locks, the start in production, code rules, roles of groups and the identity check."""
import json
import uuid

from django.test import override_settings

from . import code_rules, launch_checks as launch, numbers
from .access_graph import grouped_roles, role_rows
from .models import (AuditEvent, ChangeRequest, Group, LaunchCheck, Membership, PolicyValue, RoleGrant, ScopedRoleGrant, SecurityEvent, SettingChange, SystemProperty, Tenant, Ticket)
from .test_incident_problem_standard import Base
from .test_policies import in_force

CHECK = dict(use='ON', period='10', targets=['GO_LIVE'], skip=[], login_minutes='10', networks='', skip_tasks=[])


class Settings(Base):
    def code(self, response): return response.json()['error']['code']

    def send(self, method, path, data):
        self.client.force_login(self.admin.user)
        return getattr(self.client, method)(path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)

    def confirm(self, key, person=None):
        value = {row['key']: row for row in launch.listing(self.org)}[key]['stored']
        return self.post(person or self.admin, f'/api/v1/launch-checks/{key}', dict(value=value))

    def reopen(self, key, **data): return self.post(self.admin, f'/api/v1/launch-checks/{key}/reopen', data)

    def register(self, person=None): return self.post(person or self.employee, '/api/v1/incidents', dict(title='접속 장애', description='연결이 되지 않습니다.', impact=2, urgency=2))

    def prop(self, key, value, version=0): return self.post(self.admin, f'/api/v1/system-properties/{key}', dict(value=str(value).lower() if isinstance(value, bool) else value, expected_version=version, reason='시험'))

    def customer(self, code, name=None): return self.post(self.admin, '/api/v1/customers', dict(code=code, name=name or code, reason='시험'))


class LockTests(Settings):
    def test_the_first_record_of_any_kind_locks_the_number_form(self):
        self.ok(self.prop('number.digits', 5))
        numbers.new(self.org, 'CHG')
        ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='c', description='d', requested_by=self.employee, group=self.group)
        refused = self.prop('number.digits', 6, 1)
        self.assertEqual((refused.status_code, self.code(refused)), (409, 'SETTING_LOCKED'))
        details = refused.json()['error']['details']
        self.assertEqual(details['setting'], 'C-39')
        self.assertTrue(details['locked_at'])

    def test_customers_can_be_added_after_the_mode_is_locked(self):
        self.ok(self.register(), 201)
        self.assertEqual(self.code(self.prop('customer.several', False)), 'SETTING_LOCKED')
        self.ok(self.customer('BETA'), 201)

    def test_one_customer_means_one(self):
        self.ok(self.prop('customer.several', False))
        self.assertEqual(self.code(self.customer('BETA')), 'SINGLE_CUSTOMER')
        self.ok(self.prop('customer.several', True, 1))
        self.ok(self.customer('BETA'), 201)
        self.assertEqual(self.code(self.prop('customer.several', False, 2)), 'SEVERAL_CUSTOMERS')


class GoLiveTests(Settings):
    @override_settings(STUDIO_ENVIRONMENT='production')
    def test_the_whole_way_of_a_new_production_installation(self):
        """E-24"""
        for person in (self.employee, self.admin):
            refused = self.register(person)
            self.assertEqual((refused.status_code, self.code(refused)), (409, 'GO_LIVE_NOT_CONFIRMED'))
        self.assertEqual(refused.json()['error']['details']['settings'], ['C-39', 'C-40'])
        self.assertFalse(Ticket.objects.exists()); self.assertFalse(LaunchCheck.objects.exists())
        self.ok(self.confirm('number'))
        self.assertEqual(self.register().json()['error']['details']['settings'], ['C-40'])
        self.ok(self.confirm('customers'))
        self.assertRegex(self.ok(self.register(), 201)['number'], r'^INC-\d{4}-000001$')
        self.assertEqual([self.code(self.prop(key, value)) for key, value in (('number.digits', 5), ('customer.several', False))], ['SETTING_LOCKED'] * 2)
        self.ok(self.customer('BETA'), 201)

    def test_other_environments_do_not_stop(self): self.ok(self.register(), 201)

    @override_settings(STUDIO_ENVIRONMENT='production')
    def test_an_installation_with_records_goes_on(self):
        Ticket.objects.create(organization=self.org, type='INCIDENT', number='INC-OLD', title='t', requested_by=self.employee, group=self.group)
        self.ok(self.register(), 201)

    def test_a_confirmation_is_taken_back_with_a_reason_until_the_first_record(self):
        self.ok(self.confirm('number'))
        self.assertIn(self.reopen('number').status_code, (400, 422))
        told = self.ok(self.reopen('number', reason='자릿수를 다시 정함'))
        self.assertEqual((told['state'], told['what'], told['reason']), ('OPEN', '확정 풀기', '자릿수를 다시 정함'))
        self.assertTrue(AuditEvent.objects.filter(action='LAUNCH_SETTING_REOPENED').exists())
        self.assertEqual(self.code(self.reopen('number', reason='한 번 더')), 'NOT_CONFIRMED')
        self.ok(self.confirm('number')); self.ok(self.register(), 201)
        self.assertEqual(self.code(self.reopen('number', reason='늦음')), 'ALREADY_STARTED')

    def test_the_least_number_of_people_of_a_role(self):
        self.assertIn(self.prop('role.minimums', 'NOBODY=1').status_code, (400, 422))
        self.ok(self.prop('role.minimums', 'ORG_ADMIN=9'))
        self.assertIn('최소 9명', {row['key']: row for row in launch.listing(self.org)}['staff']['value'])

    def test_the_list_of_policies_says_what_can_be_changed(self):
        self.client.force_login(self.admin.user)
        rows = {row['no']: row for row in self.client.get('/api/v1/policies').json()['policies']}
        self.assertEqual((rows['C-39']['changeable'], rows['C-40']['changeable'], rows['C-46']['changeable']), ('첫 건 이후 변경 불가', '첫 건 이후 변경 불가', '언제든 변경'))
        self.assertContains(self.client.get('/console/policies'), '첫 건 이후 변경 불가')


class CodeTests(Settings):
    def enforce(self, **rules):
        for key, value in (('enforce', 'true'), *rules.items()): SystemProperty.objects.create(organization=self.org, key=f'code_rule.{key}', value=value, updated_by=self.admin)

    def test_a_new_code_follows_the_rule_where_the_organization_keeps_to_it(self):
        self.ok(self.customer('OLD'), 201)  # advice only
        self.enforce(customer='CUS-### | CUS-001')
        refused = self.customer('BETA')
        self.assertEqual((refused.status_code, self.code(refused)), (422, 'CODE_RULE'))
        self.assertIn('CUS-001', refused.json()['error']['message'])
        for wrong in ('CUS-01', 'CUS-ABC'): self.assertEqual(self.code(self.customer(wrong)), 'CODE_RULE')
        self.assertEqual(code_rules.suggest(self.org, 'customer', '베타'), 'CUS-001')
        self.ok(self.customer('CUS-007'), 201)
        self.assertEqual(code_rules.suggest(self.org, 'customer', '베타'), 'CUS-008')
        old = Tenant.objects.get(organization=self.org, code='OLD')
        self.ok(self.send('patch', f'/api/v1/customers/{old.id}', dict(code='OLD', name='새 이름', calendar_id=None, active=True, expected_version=old.row_version, reason='이름')))  # an old code stays

    def test_a_code_is_never_used_twice(self):
        self.ok(self.customer('BETA'), 201)
        Tenant.objects.filter(code='BETA').update(active=False)
        refused = self.customer('BETA', '다른 이름')
        self.assertEqual((refused.status_code, self.code(refused)), (409, 'DUPLICATE_CODE'))
        self.assertEqual(refused.json()['error']['details'], dict(kind='고객사', code='BETA'))

    def test_only_a_service_has_the_number_of_the_rule(self):
        self.enforce(service_ci='SVC-### | SVC-001')
        make = lambda number, kind: self.post(self.manager, '/api/v1/cmdb/cis', dict(ci_no=number, name=number, type=kind, reason='시험'))
        RoleGrant.objects.get_or_create(organization=self.org, person=self.manager, role='CONFIGURATION_MANAGER')
        self.assertEqual(self.code(make('MAIL', 'SERVICE')), 'CODE_RULE')
        self.ok(make('SVC-001', 'SERVICE'), 201); self.ok(make('SRV01', 'SERVER'), 201)
        self.assertEqual(code_rules.suggest(self.org, 'service_ci', ''), 'SVC-002')

    def test_a_serial_rule_is_checked(self):
        for wrong in ('CUS-### | CUS-01', 'CUS-#업무 | CUS-1', 'CUS-# | CUS-1'):
            self.assertIn(self.prop('code_rule.customer', wrong).status_code, (400, 422), wrong)
        self.ok(self.prop('code_rule.customer', 'CUS-#### | CUS-0001'))
        self.assertEqual(code_rules.rule(self.org, 'customer')['format'], 'CUS-숫자 4자리')

    def test_a_rule_waits_for_the_approval_of_settings_and_other_properties_do_not(self):
        in_force(self.org, self.admin, 'settings.approval', use='ON')
        self.assertEqual(self.prop('code_rule.customer', 'CUS-### | CUS-001').status_code, 202)
        self.assertFalse(SystemProperty.objects.filter(key='code_rule.customer').exists())
        self.assertTrue(SettingChange.objects.exists())
        self.ok(self.prop('number.digits', 5))


class RoleScopeTests(Settings):
    def test_roles_of_groups_count_only_while_the_policy_allows_them(self):
        group = Group.objects.create(organization=self.org, name='자산팀', code='ASSET')
        ScopedRoleGrant.objects.create(organization=self.org, group=group, role_key='ASSET_MANAGER')
        Membership.objects.create(organization=self.org, group=group, person=self.employee)
        RoleGrant.objects.filter(person=self.employee, role='ASSET_MANAGER').delete()
        held = lambda: 'ASSET_MANAGER' in json.dumps([str(row) for row in role_rows(self.employee)])
        self.assertTrue(held())
        in_force(self.org, self.admin, 'common.role_scope', scope='PERSON')
        self.assertFalse(held())
        self.assertFalse(grouped_roles(self.org.id))


class IdentityTests(Settings):
    def on(self, **more): return in_force(self.org, self.admin, 'common.identity_check', **{**CHECK, **more})

    def answer(self, password='test-only-password'): return self.client.post('/account/reauth', dict(current_password=password))

    def go(self, key='number'):
        """With the session that is open, which a new login would replace."""
        value = {row['key']: row for row in launch.listing(self.org)}[key]['stored']
        return self.client.post(f'/api/v1/launch-checks/{key}', json.dumps(dict(value=value)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)

    def setUp(self): self.client.force_login(self.admin.user)

    def test_nothing_is_asked_while_the_policy_is_off(self): self.ok(self.go())

    def test_a_check_counts_for_the_period(self):
        self.on()
        refused = self.go()
        self.assertEqual((refused.status_code, self.code(refused)), (403, 'IDENTITY_CHECK_REQUIRED'))
        self.assertEqual(self.answer('wrong').status_code, 422)
        self.assertEqual(self.go().status_code, 403)
        self.assertEqual(self.answer().status_code, 200)
        for key in ('number', 'customers'): self.ok(self.go(key))
        session = self.client.session; session['identity_checked_at'] -= 601; session.save()
        self.assertEqual(self.go('sla').status_code, 403)
        self.assertEqual(SecurityEvent.objects.get(action='REAUTHENTICATED').detail, '비밀번호')

    def test_every_time_means_one_command(self):
        self.on(period='ALWAYS'); self.answer()
        self.ok(self.go()); self.assertEqual(self.go('customers').status_code, 403)

    def test_a_refused_command_does_not_use_the_check_up(self):
        self.on(period='ALWAYS'); self.answer()
        self.assertEqual(self.client.post('/api/v1/launch-checks/number', json.dumps(dict(value='x')), content_type='application/json', HTTP_IDEMPOTENCY_KEY='a').status_code, 409)
        self.ok(self.go())

    def test_a_listed_network_or_task_is_let_through_and_written_down(self):
        for more, label in ((dict(skip=['NETWORK'], networks='127.0.0.0/8'), '허용한 네트워크'), (dict(skip=['TASK'], skip_tasks=['GO_LIVE']), '지정한 작업')):
            with self.subTest(label):
                self.on(**more); self.ok(self.go('number' if 'networks' in more else 'customers'))
                self.assertTrue(SecurityEvent.objects.filter(action='IDENTITY_CHECK_SKIPPED', detail=f'운영 시작 확정 · {label}').exists())
        self.on(skip=['NETWORK'], networks='10.0.0.0/8')
        self.assertEqual(self.go('sla').status_code, 403)

    def test_a_login_with_a_password_alone_is_not_a_reason_to_leave_it_out(self):
        self.on(skip=['LOGIN'])
        self.assertEqual(self.go().status_code, 403)
        session = self.client.session; session['auth_method'] = 'SSO'; session.save()
        self.ok(self.go())

    def test_a_change_of_the_policy_itself_is_always_asked_about(self):
        self.on(skip=['TASK'], skip_tasks=['GO_LIVE'])
        made = self.ok(self.post(self.admin, '/api/v1/policies/common.identity_check', dict(values={**CHECK, 'use': 'OFF'}, reason='끔')), 201)
        send = lambda: self.client.post(f"/api/v1/policies/values/{made['id']}/submit", json.dumps(dict(expected_version=made['row_version'], confirmed=True)), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(self.code(send()), 'IDENTITY_CHECK_REQUIRED')
        self.answer(); self.assertNotEqual(send().status_code, 403)

    def test_values_that_do_not_fit_are_refused(self):
        for wrong in (dict(targets=[]), dict(skip=['NETWORK']), dict(skip=['NETWORK'], networks='0.0.0.0/0'), dict(skip=['TASK']), dict(networks='x')):
            response = self.post(self.admin, '/api/v1/policies/common.identity_check', dict(values={**CHECK, **wrong}, reason='시험'))
            self.assertIn(response.status_code, (400, 422), wrong)
        self.assertFalse(PolicyValue.objects.exists())
