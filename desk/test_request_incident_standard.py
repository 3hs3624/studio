"""Service requests and incidents of the process standard (ADR-073)."""
import json
import uuid
from datetime import timedelta
from unittest import mock

from django.test import Client, override_settings
from django.utils import timezone

from . import catalog, incident_rules, itsm_flow, services as s, standard_process
from .models import (AuditEvent, CatalogProposal, CatalogVersion, CommonCodeGroup, CommonCodeItem, ConfigurationItem, Group, Incident, IncidentParent, IntakeMessage, MajorIncident, Membership,
                     Notification, ObjectAttribute, Problem, ProcessLink, RecommendationFeedback, RequestPriority, RoleGrant, SecurityIncident, Ticket, TimelinessPolicy, TimelinessTarget, TransferRoute)
from .test_common_procedures import CommonCase


@override_settings(SECURE_SSL_REDIRECT=False)
class Case(CommonCase):
    def publication(self, **changes):
        return {'code': 'VPN', 'name': '원격 접속', 'description': '원격 접속 권한', 'fulfillment_group_id': str(self.group.id), 'approval_required': False, 'approver_id': None, 'public_to_org': True,
                'audience_group_ids': [], 'available': True, 'fields': [], 'expected_version': 0, **changes}

    def publish(self, person=None, expected=201, **changes):
        return self.post(person or self.manager, '/api/v1/catalog/versions', expected, **self.publication(**changes))

    def version(self, **changes): return CatalogVersion.objects.get(id=self.publish(**changes)['catalog_version_id'])

    def act(self, person, t, action, expected=200, **data):
        t.refresh_from_db()
        out = self.post(person, f'/api/v1/requests/{t.id}/actions', expected, action=action, expected_version=t.row_version, **data)
        t.refresh_from_db()
        return out

    def run_op(self, person, operation, t, **data):
        t.refresh_from_db()
        out = s.execute(person, operation, {**data, 'expected_version': t.row_version}, uuid.uuid4().hex, uuid.uuid4(), t.id)[0]
        t.refresh_from_db()
        return out

    def major(self, person, t, action, expected=200, **data):
        t.refresh_from_db()
        return self.post(person, f'/api/v1/itsm/incidents/{t.id}/major', expected, action=action, expected_version=t.row_version, **data)

    def children(self, person, t, action, rows):
        t.refresh_from_db()
        return self.post(person, f'/api/v1/itsm/incidents/{t.id}/children', action=action, ticket_ids=[str(x.id) for x in rows], expected_version=t.row_version)

    def install(self):
        """The package of the standard, whose workflow asks for the category at the registration."""
        RoleGrant.objects.get_or_create(organization=self.org, person=self.manager, role='SOLUTION_OPERATOR')
        body = dict(code=standard_process.CODE, reason='표준 적용')
        self.post(self.manager, '/api/v1/metadata/standard-packages/review', 201, **body)
        out = self.post(self.admin, '/api/v1/metadata/standard-packages/install', expected_version=0, **body)
        self.assertTrue(out['applied'], out['results'])
        ConfigurationItem.objects.create(organization=self.org, ci_no='CI-950', name='메일 서비스', type='SERVICE', portal_visible=True)

    def category(self, *codes):
        group = CommonCodeGroup.objects.create(organization=self.org, code='CAT', name='분류')
        for n, code in enumerate(codes or ('ERROR', 'SECURITY')): CommonCodeItem.objects.create(organization=self.org, group=group, code=code, label={'SECURITY': '보안 사고', 'ERROR': '단순 오류'}.get(code, code), sort_order=n)
        return ObjectAttribute.objects.create(organization=self.org, object_key='INCIDENT', key='category', label='분류', type='text', options={'code_group_id': str(group.id)}, active=True, updated_by=self.admin)


class CatalogItemTests(Case):
    def test_priority_and_target_of_the_item_go_to_new_requests(self):
        version = self.version(category='ACCOUNT', priority=2, target_minutes=120)
        t = self.request(version)
        self.assertEqual(RequestPriority.objects.get(ticket=t).priority, 2)
        target = TimelinessTarget.objects.get(ticket=t)
        self.assertEqual(target.item_minutes, 120)
        self.assertEqual(target.due_at - target.received_at, timedelta(minutes=120))
        self.publish(expected_version=1, category='ACCOUNT', priority=3, target_minutes=60)
        target.refresh_from_db()
        self.assertEqual(target.item_minutes, 120)
        self.assertFalse(RequestPriority.objects.filter(ticket=self.request(self.plain)).exists())
        for wrong in ({'category': 'X'}, {'priority': 9}, {'target_minutes': 0}): self.publish(expected='INVALID_CATALOG', expected_version=2, **wrong)

    def test_a_second_manager_reviews_what_changes_more_than_the_words(self):
        self.policy('catalog.review', use='ON')
        waiting = self.publish(expected=202)
        self.assertFalse(CatalogVersion.objects.filter(item__code='VPN').exists())
        self.assertEqual(self.told(self.admin, '요청 항목 게시 승인 요청'), 1)
        self.publish(expected='CATALOG_WAITING')
        self.assertContains(self.get(self.admin, '/console/catalog'), '승인을 기다리는 게시')
        path = f"/api/v1/catalog/proposals/{waiting['id']}"
        self.post(self.manager, path, 'SELF_APPROVAL', decision='APPROVE')
        self.post(self.agent, path, 403, decision='APPROVE')
        self.post(self.admin, path, 'INVALID_FIELD', decision='REJECT')
        self.post(self.admin, path, decision='APPROVE')
        self.assertEqual(CatalogVersion.objects.get(item__code='VPN').version, 1)
        self.post(self.admin, path, 'INVALID_STATE', decision='APPROVE')
        self.publish(expected_version=1, name='원격 접속 신청')  # words only: published at once
        self.assertEqual(CatalogProposal.objects.count(), 1)
        self.publish(expected=202, expected_version=2, target_minutes=60)

    def test_the_clock_starts_at_the_receiving_stage(self):
        TimelinessPolicy.objects.create(organization=self.org, ticket_type='SERVICE_REQUEST', version=1, name='표준', basis='STAGE', target_minutes=60, published_by=self.manager, reason='시험')
        plain = TimelinessTarget.objects.get(ticket=self.request(self.plain))
        self.assertEqual(plain.due_at, plain.received_at + timedelta(minutes=60))
        t = self.request(self.asked)
        self.assertIsNone(TimelinessTarget.objects.get(ticket=t).due_at)
        with self.ahead(hours=5): self.run_op(self.manager, 'req_decision', t, decision='APPROVE')
        target = TimelinessTarget.objects.get(ticket=t)
        self.assertEqual(target.stage_at, self.start + timedelta(hours=5))
        self.assertEqual(target.due_at, self.start + timedelta(hours=6))


class OwnRequestTests(Case):
    def test_forbidden_category_needs_somebody_else(self):
        version = self.version(category='ACCOUNT')
        mine = Ticket.objects.get(id=self.post(self.agent, '/api/v1/requests', 201, catalog_version_id=str(version.id), values={})['id'])
        self.policy('request.self', use='ON', device='OFF', network='OFF', software='OFF', inquiry='OFF')
        mine.refresh_from_db()
        self.assertNotIn('START', catalog.allowed_actions(self.agent, mine))
        self.act(self.agent, mine, 'START', 'ACTION_NOT_ALLOWED')
        self.act(self.lead, mine, 'START', 'OWN_REQUEST', assignee_id=str(self.agent.id))
        self.act(self.lead, mine, 'START', assignee_id=str(self.peer.id))
        self.command(self.lead, mine, 'assign', 'OWN_REQUEST', kind='requests', group_id=str(self.group.id), assignee_id=str(self.agent.id), reason='이관')
        self.act(self.peer, mine, 'FULFILL', reason='완료')

    def test_a_category_that_is_not_forbidden_is_marked(self):
        self.policy('request.self', use='ON', device='OFF', network='OFF', software='OFF', inquiry='OFF')
        version = self.version(category='SOFTWARE')
        mine = Ticket.objects.get(id=self.post(self.agent, '/api/v1/requests', 201, catalog_version_id=str(version.id), values={})['id'])
        self.act(self.agent, mine, 'START')
        self.act(self.agent, mine, 'FULFILL', reason='설치 완료')
        reasons = list(mine.statushistory_set.filter(to_status__in=['IN_PROGRESS', 'FULFILLED']).values_list('reason', flat=True))
        self.assertTrue(all('본인 요청 처리' in r for r in reasons) and len(reasons) == 2, reasons)


class PriorityTests(Case):
    def test_levels_give_the_priority_and_a_missed_target_keeps_it(self):
        t = self.working()
        self.command(self.lead, t, 'priority', 'INVALID_FIELD', impact=1, urgency=1, reason='x')
        self.policy('priority.adjust', use='ON', problem='ON', by='LEVELS')
        self.command(self.lead, t, 'priority', 'INVALID_FIELD', priority=1, reason='x')
        self.command(self.lead, t, 'priority', impact=1, urgency=1, reason='전사 영향')
        self.assertEqual((t.incident.impact, t.incident.urgency, t.incident.priority), (1, 1, 1))
        seen = AuditEvent.objects.get(action='INCIDENT_PRIORITY_ADJUSTED')
        self.assertEqual((seen.before_data['impact'], seen.after_data['impact']), (2, 1))
        self.policy('priority.adjust', use='OFF', problem='OFF', by='LEVELS')
        self.command(self.lead, t, 'priority', 'POLICY_OFF', impact=3, urgency=3, reason='x')

    def test_a_missed_request_cannot_be_lowered(self):
        t = self.request(self.version(priority=2, target_minutes=1))
        self.act(self.lead, t, 'START')
        TimelinessTarget.objects.filter(ticket=t).update(due_at=self.start - timedelta(hours=1))
        self.command(self.lead, t, 'priority', 'TARGET_MISSED', kind='requests', priority=3, reason='늦음')
        self.command(self.lead, t, 'priority', kind='requests', priority=1, reason='급함')
        self.assertEqual(RequestPriority.objects.get(ticket=t).priority, 1)


class ConversionTests(Case):
    def setUp(self):
        super().setUp()
        TransferRoute.objects.create(organization=self.org, source_key='INCIDENT', target_key='SERVICE_REQUEST', active=True, from_statuses=['NEW', 'ASSIGNED'], updated_by=self.admin)

    def convert(self, t, version, expected=201, person=None):
        return self.command(person or self.agent, t, 'transfer', expected, to='SERVICE_REQUEST', catalog_version_id=str(version.id), values={}, reason='장애가 아니라 요청')

    def test_an_incident_becomes_a_request_of_the_same_person(self):
        t = self.incident()
        page = self.get(self.agent, f'/work/incidents/{t.id}')
        self.assertContains(page, f'/catalog?from_incident={t.id}')
        self.assertContains(self.get(self.agent, f'/catalog/items/{self.plain.item_id}?from_incident={t.id}'), '이관 사유')
        self.convert(t, self.plain)
        self.assertEqual(t.status, 'TRANSFERRED')
        from .process_marks import close_kind
        self.assertEqual(close_kind('INCIDENT', t), '이관')
        made = Ticket.objects.get(id=ProcessLink.objects.get(source_id=t.id).target_id)
        self.assertEqual((made.status, made.requested_by_id, made.title), ('APPROVED', self.employee.id, t.title))
        self.assertIn(t.number, made.description)
        self.assertEqual(self.told(self.employee, '서비스 요청 이관'), 1)
        self.assertContains(self.get(self.agent, f'/work/incidents/{t.id}'), '이관')
        self.assertContains(self.get(self.employee, f'/portal/incidents/{t.id}'), '이관')
        self.convert(t, self.plain, 'INVALID_STATE')

    def test_an_approval_comes_first_and_events_stay_incidents(self):
        t = self.incident()
        self.convert(t, self.asked)
        self.assertEqual(Ticket.objects.get(type='SERVICE_REQUEST').status, 'PENDING_APPROVAL')
        event = self.incident()
        Incident.objects.filter(ticket=event).update(channel='EVENT')
        self.convert(event, self.plain, 'INVALID_TRANSFER')
        started = self.working()
        self.convert(started, self.plain, 'INVALID_STATE')
        self.assertEqual(self.get(self.agent, f'/catalog?from_incident={started.id}').status_code, 409)

    def offered(self, person, t): return f'/catalog?from_incident={t.id}' in self.get(person, f'/work/incidents/{t.id}').content.decode()

    def test_only_who_receives_incidents_may_do_it(self):
        """INC-17, ADR-110: neither the assignee nor the group manager nor a member without the role 접수 담당."""
        Membership.objects.filter(person=self.peer).update(manager=True)
        t = self.incident()
        self.command(self.lead, t, 'assign', group_id=str(self.group.id), assignee_id=str(self.peer.id), reason='확인')
        self.assertEqual((t.status, t.assignee_id), ('ASSIGNED', self.peer.id))
        self.assertFalse(self.offered(self.peer, t))
        self.assertEqual(self.get(self.peer, f'/catalog?from_incident={t.id}').status_code, 409)
        self.convert(t, self.plain, 'FORBIDDEN', self.peer)
        self.assertTrue(self.offered(self.agent, t))
        self.convert(t, self.plain)
        self.assertEqual(t.status, 'TRANSFERRED')

    def test_a_problem_that_goes_on_does_not_keep_the_incident(self):
        TransferRoute.objects.create(organization=self.org, source_key='INCIDENT', target_key='PROBLEM', active=True, from_statuses=['ASSIGNED'], updated_by=self.admin)
        t = self.incident()
        self.command(self.lead, t, 'assign', group_id=str(self.group.id), assignee_id=str(self.agent.id), reason='확인')
        self.command(self.agent, t, 'transfer', 201, to='PROBLEM', group_id=str(self.group.id), reason='원인 확인')
        link = ProcessLink.objects.get(source_id=t.id, target_key='PROBLEM')
        self.assertTrue(self.offered(self.agent, t))
        self.convert(t, self.plain)
        self.assertEqual(t.status, 'TRANSFERRED')
        problem = Problem.objects.get(id=link.target_id)
        self.assertNotIn(problem.status, ('CLOSED', 'CANCELLED'))
        problem.status = 'CLOSED'; problem.save(update_fields=['status'])
        itsm_flow.status_changed(self.agent, 'PROBLEM', problem)  # its result still comes back, the incident stays finished
        link.refresh_from_db(); t.refresh_from_db()
        self.assertIsNotNone(link.finished_at)
        self.assertEqual(t.status, 'TRANSFERRED')
        page = self.get(self.agent, f'/work/incidents/{t.id}').content.decode()
        self.assertIn(f'[이관 결과] 문제 {problem.number} 종료', page)
        self.assertIn(f'문제 {problem.number}(으)로 이관 · 종료', page)
        self.assertNotIn('CLOSED', page.split('이관 기록')[1][:600])

    def test_a_security_incident_stays_one(self):
        t = self.incident()
        SecurityIncident.objects.create(organization=self.org, ticket=t, marked_by=self.admin)
        Group.objects.filter(id=self.group.id).update(security=True)
        self.assertFalse(self.offered(self.agent, t))
        self.convert(t, self.plain, 'SECURITY_INCIDENT')

    def test_the_package_gives_it_to_the_receivers(self):
        self.install()
        from .stage_actions import rules
        found = rules(self.org, 'INCIDENT')
        self.assertEqual({st: r['SERVICE_REQUEST']['roles'] for st, r in found.items() if 'SERVICE_REQUEST' in r}, {'NEW': ['RECEIVER'], 'ASSIGNED': ['RECEIVER']})

    def test_the_package_gives_the_other_transfers_to_the_assignee(self):
        """An incident from a request may also be made by the receivers; a release is not named by the standard and keeps the default."""
        self.install()
        from .stage_actions import rules
        found = {(kind, target): roles['roles'] for kind in ('SERVICE_REQUEST', 'INCIDENT', 'PROBLEM', 'CHANGE') for row in rules(self.org, kind).values()
                 for target, roles in row.items() if target in ('INCIDENT', 'PROBLEM', 'CHANGE')}
        self.assertEqual(found, {('SERVICE_REQUEST', 'INCIDENT'): ['ASSIGNEE', 'RECEIVER'], ('SERVICE_REQUEST', 'CHANGE'): ['ASSIGNEE'], ('INCIDENT', 'PROBLEM'): ['ASSIGNEE'],
                                 ('INCIDENT', 'CHANGE'): ['ASSIGNEE'], ('PROBLEM', 'CHANGE'): ['ASSIGNEE'], ('CHANGE', 'INCIDENT'): ['ASSIGNEE']})


class ChannelTests(Case):
    def channel(self, kind):
        return self.post(self.manager, '/api/v1/intake-channels', 201, code=kind + '1', name=kind, kind=kind, run_as_id=str(self.agent.id), accept_unknown=True)

    def send(self, ch, **data):
        r = Client().post(ch['endpoint'], json.dumps(data), content_type='application/json', HTTP_AUTHORIZATION='Bearer ' + ch['token'])
        self.assertIn(r.status_code, (200, 201), r.content.decode())
        return r.json()

    def alert(self, ch, n, key=None, status='PROBLEM'): return self.send(ch, event_id=f'e{n}', alert_key=key or f'k{n}', severity='MAJOR', summary=f'경보 {n}', status=status)

    def test_every_way_in_is_recorded_and_can_be_closed(self):
        mail, event = self.channel('EMAIL'), self.channel('EVENT')
        self.send(mail, message_id='m1', **{'from': 'employee@example.com', 'subject': '메일', 'body': '본문'})
        self.alert(event, 1)
        self.post(self.agent, '/api/v1/incidents', 201, title='전화', description='전화', impact=2, urgency=2, channel='PHONE')
        self.assertEqual(sorted(Incident.objects.values_list('channel', flat=True)), ['EVENT', 'MAIL', 'PHONE'])
        self.assertEqual(self.incident().incident.channel, 'SCREEN')
        self.post(self.employee, '/api/v1/incidents', 403, title='전화', description='전화', impact=2, urgency=2, channel='PHONE')
        self.policy('incident.channels', phone='OFF', mail='OFF', event='OFF')
        self.assertEqual(self.send(mail, message_id='m2', **{'from': 'employee@example.com', 'subject': '메일', 'body': '본문'})['outcome'], 'REJECTED')
        self.assertEqual(self.alert(event, 2)['outcome'], 'IGNORED')
        self.post(self.agent, '/api/v1/incidents', 'CHANNEL_OFF', title='전화', description='전화', impact=2, urgency=2, channel='PHONE')

    def test_a_storm_of_events_is_one_incident_and_recovery_is_told(self):
        self.policy('incident.events', count=3, minutes=10, recovery='ON')
        event = self.channel('EVENT')
        for n in range(3): self.assertEqual(self.alert(event, n)['outcome'], 'CREATED')
        found = [self.alert(event, n) for n in range(3, 6)]
        self.assertEqual({x['outcome'] for x in found}, {'COMMENTED'})
        self.assertEqual({x['ticket']['id'] for x in found}, {str(Ticket.objects.order_by('created_at').first().id)})
        self.assertEqual(Ticket.objects.count(), 3)
        self.alert(event, 9, key='k4', status='OK')
        self.assertEqual(self.told(self.agent, '복구 이벤트'), 1)
        self.assertEqual(Ticket.objects.order_by('created_at').first().status, 'NEW')


class MajorTests(Case):
    def test_candidate_declaration_report_and_review(self):
        self.policy('incident.major', priority=1, critical='ON', by='MANAGER', report_minutes=60, review_days=5)
        made = self.post(self.employee, '/api/v1/incidents', 201, title='전체 중단', description='x', impact=1, urgency=1)
        t = Ticket.objects.get(id=made['id'])
        self.move(self.agent, t, 'START')
        self.assertFalse(incident_rules.major_data(self.manager, t)['major_candidate'])
        ci = ConfigurationItem.objects.create(organization=self.org, ci_no='CI-1', name='메일', type='SERVICE', critical=True)
        t.resources.create(organization=self.org, ci=ci)
        self.assertTrue(incident_rules.major_data(self.manager, t)['major_candidate'])
        self.major(self.lead, t, 'DECLARE', 403, lead_id=str(self.agent.id), reason='전사 영향')
        self.major(self.manager, t, 'DECLARE', lead_id=str(self.agent.id), reason='전사 영향')
        with self.ahead(minutes=61): self.assertEqual((incident_rules.major_reminders(), incident_rules.major_reminders()), (1, 0))
        with self.ahead(minutes=121): self.assertEqual(incident_rules.major_reminders(), 1)
        self.move(self.agent, t, 'RESOLVE', resolution='복구')
        self.assertEqual(incident_rules.major_reminders(), 0)
        with self.ahead(days=9): incident_rules.major_reminders()
        self.assertEqual((self.told(self.agent, '주요 장애 검토 보고서'), self.told(self.manager, '주요 장애 검토 보고서')), (1, 1))
        self.major(self.agent, t, 'END', review='원인과 재발 방지')  # the person in charge writes it
        self.assertIsNotNone(MajorIncident.objects.get().ended_at)

    def test_family_after_a_reopening(self):
        parent, child = self.working(), self.incident()
        self.move(self.agent, child, 'START')
        self.children(self.agent, parent, 'LINK', [child])
        self.move(self.agent, parent, 'RESOLVE', resolution='복구')
        self.move(self.manager, parent, 'REOPEN', reason='다시 발생')
        child.refresh_from_db()
        self.assertEqual((child.status, self.told(self.agent, '부모 장애 재처리', object_id=child.id)), ('CLOSED', 1))
        self.assertTrue(IncidentParent.objects.filter(child=child).exists())
        self.move(self.agent, parent, 'RESOLVE', resolution='복구')
        self.move(self.manager, child, 'REOPEN', reason='이 건만')
        self.assertFalse(IncidentParent.objects.filter(child=child).exists())


class SecurityTests(Case):
    def setUp(self):
        super().setUp()
        self.vault = Group.objects.create(organization=self.org, name='보안', code='SEC')
        Membership.objects.create(organization=self.org, group=self.vault, person=self.peer)
        self.vault.security = True
        self.vault.save()
        self.policy('incident.security', use='ON')

    def test_registered_as_a_security_incident(self):
        self.install()
        made = self.post(self.employee, '/api/v1/incidents', 201, title='비밀번호 유출', description='고객 정보', impact=1, urgency=1, fields={'service': '메일 서비스', 'category': 'SECURITY'})
        t = Ticket.objects.get(id=made['id'])
        self.assertEqual((t.group_id, t.status), (self.vault.id, 'ASSIGNED'))
        self.assertTrue(SecurityIncident.objects.filter(ticket=t).exists())
        for person in (self.manager, self.lead, self.agent, self.admin):
            self.assertEqual(self.get(person, f'/api/v1/incidents/{t.id}').status_code, 404, person.display_name)
            self.assertNotContains(self.get(person, '/work/incidents'), '비밀번호 유출')
        self.assertEqual(self.get(self.peer, f'/api/v1/incidents/{t.id}').status_code, 200)
        self.assertEqual(self.get(self.employee, f'/api/v1/incidents/{t.id}').status_code, 200)
        for to in ('PROBLEM', 'CHANGE'): self.command(self.peer, t, 'transfer', 'SECURITY_INCIDENT', to=to, reason='x')
        self.assertFalse(Notification.objects.exclude(recipient__in=[self.employee, self.peer]).filter(subject__contains='유출').exists())
        self.assertFalse(Notification.objects.exclude(recipient__in=[self.employee, self.peer]).filter(body__contains='유출').exists())

    def test_handed_over_by_the_people_who_work_it(self):
        t = self.working()
        self.command(self.employee, t, 'security', 'INVALID_STATE', reason='x')
        out = self.post(self.agent, f'/api/v1/itsm/incidents/{t.id}/security', reason='계정 도용', expected_version=t.row_version)
        t.refresh_from_db()
        self.assertEqual((t.group_id, t.assignee_id, out['version']), (self.vault.id, None, t.row_version))
        self.assertEqual(self.get(self.agent, f'/api/v1/incidents/{t.id}').status_code, 404)
        self.assertFalse(Notification.objects.filter(recipient=self.agent, subject__contains=t.title).exists())
        self.command(self.peer, t, 'assign', 'SECURITY_GROUP_ONLY', group_id=str(self.group.id), assignee_id=None, reason='x')
        self.command(self.peer, t, 'assign', group_id=str(self.vault.id), assignee_id=str(self.peer.id))
        self.move(self.peer, t, 'RESOLVE', resolution='비밀번호 초기화')
        self.assertEqual(self.told(self.employee, '처리 결과'), 0)
        self.assertEqual(Notification.objects.filter(recipient=self.employee, subject__startswith='[보안 사고]').exists(), True)

    def test_nothing_is_offered_that_would_carry_its_content_out(self):
        from .stage_actions import requirements, rule
        def shown(t):
            page = self.get(t.assignee, f'/work/incidents/{t.id}').content.decode()
            return [w for w in ('itsm_transfer_problem', 'itsm_transfer_change', 'kb_register') if f'dialog-{w}' in page]
        other = self.working()
        self.assertEqual(shown(other), ['itsm_transfer_problem', 'itsm_transfer_change'])
        self.move(self.agent, other, 'RESOLVE', resolution='초기화')
        other.refresh_from_db()
        self.assertIn('kb_register', shown(other))
        t = self.working()
        self.command(self.agent, t, 'security', reason='계정 도용')
        self.command(self.peer, t, 'assign', group_id=str(self.vault.id), assignee_id=str(self.peer.id))
        t.refresh_from_db()
        self.assertEqual((t.status, t.assignee_id, shown(t)), ('IN_PROGRESS', self.peer.id, []))
        for to in ('PROBLEM', 'CHANGE'):
            self.assertIsNone(rule('INCIDENT', t, to))
            self.command(self.peer, t, 'transfer', 'SECURITY_INCIDENT', to=to, reason='x')
            self.post(self.peer, f'/api/v1/itsm/incidents/{t.id}/decisions', 'INVALID_STATE', action=to, value=True)
        with mock.patch('desk.stage_actions.rules', return_value={'IN_PROGRESS': {'PROBLEM': dict(ask=True, default='', required=True, roles=['ASSIGNEE'], types={})}}):
            self.assertEqual(requirements('INCIDENT', t, 'IN_PROGRESS'), '')  # a transfer that a stage requires does not hold it
        self.move(self.peer, t, 'RESOLVE', resolution='비밀번호 초기화')
        t.refresh_from_db()
        self.assertEqual((t.status, shown(t)), ('CLOSED', []))
        self.command(self.peer, t, 'knowledge', 'SECURITY_INCIDENT', title='x', resolution='y')

    def test_the_only_security_group_stays(self):
        from .secret_incidents import only_group
        self.assertTrue(only_group(self.vault))
        self.post(self.admin, f'/api/v1/management/group-security/{self.vault.id}', 'SECURITY_GROUP_REQUIRED', security=False, reason='x', expected_version=self.vault.row_version)
        Membership.objects.filter(group=self.vault).delete()
        t = self.working()
        self.command(self.agent, t, 'security', 'SECURITY_GROUP_REQUIRED', reason='x')


class RecommendTests(Case):
    def test_category_group_draft_and_the_switch(self):
        from .objects import store
        self.category('ERROR', 'SLOW')
        for _ in range(2):
            done = self.post(self.employee, '/api/v1/incidents', 201, title='메일 발송 오류', description='메일 발송 안 됨', impact=2, urgency=2)
            t = Ticket.objects.get(id=done['id'])
            store(self.agent, 'INCIDENT', t, {'category': 'ERROR'}, source='API', request_id=uuid.uuid4())
            self.move(self.agent, t, 'START')
            self.move(self.agent, t, 'RESOLVE', resolution='메일 서비스 재시작')
        made = self.post(self.employee, '/api/v1/incidents', 201, title='메일 발송 오류', description='메일 발송 안 됨', impact=2, urgency=2)
        t = Ticket.objects.get(id=made['id'])
        self.assertEqual(self.get(self.agent, f'/api/v1/recommendations/{t.id}').json()['drafts'], [])  # nothing to answer yet
        self.move(self.agent, t, 'START')
        found = self.get(self.agent, f'/api/v1/recommendations/{t.id}').json()
        self.assertEqual([x['id'] for x in found['categories']], ['ERROR'])
        self.assertEqual(found['drafts'][0]['label'], '메일 서비스 재시작')
        self.post(self.agent, f'/api/v1/recommendations/{t.id}', kind='CATEGORY', target_id='ERROR', outcome='ADOPTED', expected_version=t.row_version)
        from .objects import extension
        self.assertEqual(extension(self.org, 'INCIDENT', t.id).values['category'], 'ERROR')
        self.assertEqual(RecommendationFeedback.objects.get().kind, 'CATEGORY')
        self.assertEqual(AuditEvent.objects.get(action='RECOMMENDATION_ADOPTED').after_data['engine'], 'studio-rules-1')
        self.assertNotContains(self.get(self.agent, f'/work/incidents/{t.id}'), '추천 채택')
        self.policy('assist.recommend', use='ON')
        self.assertContains(self.get(self.agent, f'/work/incidents/{t.id}'), '메일 서비스 재시작')
        self.policy('assist.recommend', use='OFF')
        self.assertEqual(self.get(self.agent, f'/api/v1/recommendations/{t.id}').status_code, 409)

    def test_similar_records_while_registering(self):
        self.incident(self.employee), self.incident(self.other)
        path = '/api/v1/recommendations/similar?object=INCIDENT&text=메일이 안 됨'
        self.assertEqual(len(self.get(self.employee, path).json()['similar']), 1)  # only what the person may see
        self.assertEqual(self.get(self.employee, '/api/v1/recommendations/similar?object=INCIDENT&text=').json()['similar'], [])
        self.assertContains(self.get(self.employee, '/portal/incidents/new'), 'data-registration-hints')
