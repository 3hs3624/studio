"""Common procedures of the process standard (ADR-072): duplicates, holds, rework, corrections, dates, handover, mail, attachments."""
import json
import uuid
from datetime import timedelta
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase
from django.utils import timezone

from . import catalog, change_control, documents, hr_sync, mail_rules, notification_delivery, record_deadlines, services as s
from .business_time import window
from .models import (BusinessCalendar, CatalogItem, CatalogVersion, ChangeRequest, Delegation, Department, DocumentFolder, Group, GroupDepartment, Membership, Notification, NotificationChannel,
                     NotificationDelivery, Organization, Person, RecordCorrection, RecordHold, RecordReturn, RequestApproval, RoleGrant, ScheduledJob, Ticket, UserProfile)
from .test_policies import in_force


class CommonCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = Organization.objects.create(name='Common org')
        cls.dept = Department.objects.create(organization=cls.org, code='IT', name='IT')
        def person(name, *roles):
            found = Person.objects.create(user=User.objects.create_user(name, password='x'), organization=cls.org, display_name=name, department=cls.dept)
            UserProfile.objects.filter(person=found).update(email=f'{name}@example.com')
            for role in roles: RoleGrant.objects.create(organization=cls.org, person=found, role=role)
            return found
        cls.admin = person('admin', 'ORG_ADMIN', 'SERVICE_MANAGER')
        cls.manager = person('manager', 'SERVICE_MANAGER', 'AGENT')
        cls.lead = person('lead', 'AGENT', 'INTAKE')
        cls.agent = person('agent', 'AGENT', 'INTAKE')
        cls.peer = person('peer', 'AGENT')
        cls.employee, cls.other, cls.head = person('employee'), person('other'), person('head')
        cls.group = Group.objects.create(organization=cls.org, name='Desk', code='DESK', triage=True)
        for who, manages in ((cls.lead, True), (cls.agent, False), (cls.peer, False)): Membership.objects.create(organization=cls.org, group=cls.group, person=who, manager=manages)
        heads = Group.objects.create(organization=cls.org, name='Heads', code='HEADS')
        Membership.objects.create(organization=cls.org, group=heads, person=cls.head, manager=True)
        GroupDepartment.objects.create(organization=cls.org, group=heads, department=cls.dept)
        item = CatalogItem.objects.create(organization=cls.org, code='R')
        cls.plain = CatalogVersion.objects.create(organization=cls.org, item=item, version=1, name='r', description='r', fulfillment_group=cls.group, approval_required=False, public_to_org=True, available=True, fields=[])
        item = CatalogItem.objects.create(organization=cls.org, code='A')
        cls.asked = CatalogVersion.objects.create(organization=cls.org, item=item, version=1, name='a', description='a', fulfillment_group=cls.group, approval_required=True, approver=cls.manager, public_to_org=True, available=True, fields=[])

    def setUp(self):
        self.start = timezone.now()

    def post(self, person, path, expected=200, **data):
        c = Client(); c.force_login(person.user)
        r = c.post(path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        got = r.status_code if isinstance(expected, int) else r.json()['error']['code']
        self.assertEqual(got, expected, r.content.decode())
        return r.json()

    def get(self, person, path):
        c = Client(); c.force_login(person.user)
        return c.get(path)

    def policy(self, key, at=None, **values): return in_force(self.org, self.admin, key, at or self.start - timedelta(days=60), **values)

    def incident(self, by=None):
        made = self.post(by or self.employee, '/api/v1/incidents', 201, title='메일이 안 됨', description='오류', impact=2, urgency=2)
        return Ticket.objects.get(id=made['id'])

    def move(self, person, t, action, expected=200, **data):
        t.refresh_from_db()
        out = self.post(person, f'/api/v1/incidents/{t.id}/transitions', expected, action=action, expected_version=t.row_version, **data)
        t.refresh_from_db()
        return out

    def command(self, person, t, action, expected=200, kind='incidents', **data):
        t.refresh_from_db()
        out = self.post(person, f'/api/v1/itsm/{kind}/{t.id}/{action}', expected, expected_version=t.row_version, **data)
        t.refresh_from_db()
        return out

    def working(self):
        t = self.incident()
        self.move(self.agent, t, 'START')
        return t

    def request(self, version, expected=201):
        made = self.post(self.employee, '/api/v1/requests', expected, catalog_version_id=str(version.id), values={})
        return Ticket.objects.get(id=made['id']) if expected == 201 else made

    def told(self, person, what, **where): return Notification.objects.filter(recipient=person, subject__startswith=f'[{what}]', **where).count()

    def ahead(self, **delta): return patch('django.utils.timezone.now', return_value=self.start + timedelta(**delta))


class DuplicateTests(CommonCase):
    def test_closed_as_duplicate_and_the_requester_hears_the_result(self):
        self.policy('record.duplicate', use='ON')
        first, second = self.incident(self.other), self.incident()
        self.command(self.agent, second, 'duplicate', 'ORIGINAL_REQUIRED', original=' ')
        self.command(self.agent, second, 'duplicate', 'INVALID_ORIGINAL', original=second.number)
        self.command(self.agent, second, 'duplicate', original=first.number, reason='같은 메일 장애')
        self.assertEqual(second.status, 'CANCELLED')
        from .process_marks import close_kind
        self.assertEqual(close_kind('INCIDENT', second), '중복')
        self.assertEqual(self.told(self.employee, '중복 종료'), 1)
        self.command(self.agent, first, 'duplicate', 'HAS_CHILDREN', original=second.number)
        self.move(self.agent, first, 'START')
        self.move(self.agent, first, 'RESOLVE', resolution='서버 재시작')
        note = Notification.objects.get(recipient=self.employee, subject__startswith='[원래 건의 결과]')
        self.assertIn('서버 재시작', note.body)
        self.assertIsNotNone(second.duplicate.told_at)

    def test_off_by_default_and_only_for_new_records(self):
        first, second = self.incident(self.other), self.incident()
        self.command(self.agent, second, 'duplicate', 'INVALID_STATE', original=first.number)
        in_force(self.org, self.admin, 'record.duplicate', use='ON')
        self.command(self.agent, second, 'duplicate', 'INVALID_STATE', original=first.number)
        third = self.incident()
        self.command(self.employee, third, 'duplicate', 'INVALID_STATE', original=first.number)
        self.command(self.agent, third, 'duplicate', original=first.number)


class HoldTests(CommonCase):
    def hold(self, t, who, days, expected=200, code='REQUESTER', reason=''):
        return self.move(who, t, 'WAIT', expected, hold_reason=code, resume_on=(timezone.localdate() + timedelta(days=days)).isoformat(), reason=reason)

    def test_limit_and_extension(self):
        self.policy('record.hold', stored=True, max_days=2, ask_days=0, ask_times=3)
        t = self.working()
        self.hold(t, self.agent, 20, 'HOLD_TOO_LONG')
        self.hold(t, self.agent, 0)
        later = (timezone.localdate() + timedelta(days=30)).isoformat()
        self.command(self.agent, t, 'hold', 'HOLD_TOO_LONG', resume_on=later, reason='업체 일정')
        self.command(self.lead, t, 'hold', resume_on=later, reason='업체 일정')
        self.assertEqual(RecordHold.objects.get(object_id=t.id).resume_on.isoformat(), later)
        self.command(self.lead, t, 'hold', 'NO_CHANGE', resume_on=later, reason='업체 일정')
        with self.ahead(days=6): self.assertEqual(record_deadlines.holds(), 1)
        self.assertEqual((self.told(self.agent, '보류 한도'), self.told(self.lead, '보류 한도')), (1, 1))
        with self.ahead(days=7): self.assertEqual(record_deadlines.holds(), 0)

    def test_a_running_clock_has_no_limit(self):
        self.policy('record.hold', stored=True, max_days=2, ask_days=0, ask_times=3)
        self.hold(self.working(), self.agent, 60, code='VENDOR')

    def test_requester_is_asked_again_then_the_assignee(self):
        self.policy('record.hold', stored=True, max_days=0, ask_days=1, ask_times=2)
        t = self.working()
        self.hold(t, self.agent, 0)
        for days in range(1, 12):
            with self.ahead(days=days): record_deadlines.holds()
        self.assertEqual((self.told(self.employee, '답변 다시 요청'), self.told(self.agent, '답변 없음')), (2, 1))

    def test_resume_date_is_told_once_a_day(self):
        t = self.working()
        self.hold(t, self.agent, 1)
        self.assertEqual(record_deadlines.resuming(), 0)
        for days, sent in ((1, 1), (1, 0), (2, 1)):
            self.assertEqual(record_deadlines.resuming(self.start + timedelta(days=days)), sent)
        self.assertEqual(Ticket.objects.get(id=t.id).status, 'PENDING')


class ReworkTests(CommonCase):
    def test_second_time_tells_the_lead_and_third_needs_a_cause(self):
        self.policy('record.rework', notice_from=2, cause_from=3)
        t = self.working()
        for times in (1, 2, 3):
            self.move(self.agent, t, 'RESOLVE', resolution='조치')
            self.move(self.employee, t, 'REOPEN', reason='또 발생')
            self.assertEqual(self.told(self.lead, '재처리 되풀이'), max(0, times - 1))
        self.assertEqual(self.told(self.agent, '재처리 요청'), 3)
        self.move(self.agent, t, 'RESOLVE', 'REWORK_CAUSE_REQUIRED', resolution='조치')
        self.command(self.agent, t, 'rework', 'FORBIDDEN', cause='원인')
        self.command(self.lead, t, 'rework', cause='디스크 부족을 늘리지 않음')
        self.move(self.agent, t, 'RESOLVE', resolution='디스크 증설')


class CorrectionTests(CommonCase):
    def test_two_people_correct_a_step(self):
        self.policy('record.correction', stage='ON', close_kind='ON', assignee='ON')
        t = self.working()
        self.command(self.agent, t, 'correct', 'FORBIDDEN', correction='STAGE:NEW', reason='잘못 누름')
        self.command(self.admin, t, 'correct', 'INVALID_CORRECTION', correction='STAGE:CLOSED', reason='잘못 누름')
        self.command(self.admin, t, 'correct', correction='STAGE:NEW', reason='잘못 누름')
        self.assertEqual(self.told(self.manager, '교정 승인 요청'), 1)
        self.command(self.admin, t, 'correction', 'SELF_APPROVAL', decision='APPROVE')
        self.command(self.manager, t, 'correction', decision='APPROVE')
        self.assertEqual(t.status, 'NEW')
        self.assertEqual(self.told(self.employee, '관리자 교정'), 1)
        self.command(self.admin, t, 'correct', 'INVALID_CORRECTION', correction='STAGE:IN_PROGRESS', reason='다시')

    def test_assignee_and_close_kind(self):
        self.policy('record.correction', stage='OFF', close_kind='ON', assignee='ON')
        t = self.working()
        self.command(self.admin, t, 'correct', correction=f'ASSIGNEE:{self.peer.id}', reason='담당 오류')
        self.command(self.manager, t, 'correction', 'INVALID_FIELD', decision='REJECT')
        self.command(self.manager, t, 'correction', decision='APPROVE')
        self.assertEqual(t.assignee_id, self.peer.id)
        self.move(self.peer, t, 'RESOLVE', resolution='조치')
        self.command(self.admin, t, 'correct', correction='CLOSE_KIND:CANCELLED', reason='취소할 건')
        self.command(self.manager, t, 'correction', decision='REJECT', reason='완료가 맞음')
        self.assertEqual(t.status, 'CLOSED')
        self.assertEqual(RecordCorrection.objects.filter(status='REJECTED').count(), 1)

    def test_off_by_default(self):
        t = self.working()
        self.command(self.admin, t, 'correct', 'INVALID_CORRECTION', correction='STAGE:NEW', reason='잘못 누름')


class ReturnedTests(CommonCase):
    def test_notice_then_cancelled_without_an_answer(self):
        self.policy('record.return', notice_days=7, cancel_days=14)
        t = self.incident()
        self.move(self.agent, t, 'RETURN', reason='내용 부족')
        for days, count, status in ((6, 0, 'RETURNED'), (7, 1, 'RETURNED'), (8, 0, 'RETURNED'), (14, 1, 'CANCELLED')):
            with self.ahead(days=days, minutes=1): self.assertEqual(record_deadlines.returned(), count, days)
            t.refresh_from_db()
            self.assertEqual(t.status, status)
        self.assertIn('미응답', t.statushistory_set.order_by('-created_at').first().reason)
        self.assertEqual((self.told(self.employee, '반려된 건 확인'), self.told(self.employee, '자동 취소')), (1, 1))

    def test_a_shorter_period_does_not_reach_records_already_returned(self):
        t = self.incident()
        self.move(self.agent, t, 'RETURN', reason='내용 부족')
        in_force(self.org, self.admin, 'record.return', notice_days=0, cancel_days=1)
        with self.ahead(days=30): self.assertEqual(record_deadlines.returned(), 0)

    def test_registered_again_is_left_alone(self):
        self.policy('record.return', notice_days=1, cancel_days=2)
        t = self.incident()
        self.move(self.agent, t, 'RETURN', reason='내용 부족')
        self.move(self.employee, t, 'RESUBMIT')
        with self.ahead(days=5): self.assertEqual(record_deadlines.returned(), 0)


class ApprovalTests(CommonCase):
    def test_reminders_and_overdue_never_approve(self):
        self.policy('approval.deadline', days=2, cab_days=3, remind_days=1, return_late='ON')
        t = self.request(self.asked)
        for days in range(1, 9):
            with self.ahead(days=days): record_deadlines.approvals()
        t.refresh_from_db()
        self.assertEqual(t.status, 'PENDING_APPROVAL')
        self.assertGreaterEqual(self.told(self.manager, '결재 다시 알림'), 2)
        self.assertEqual((self.told(self.head, '결재 기한 초과'), self.told(self.admin, '결재 기한 초과')), (1, 1))

    def test_unapproved_change_past_its_start_goes_back_to_the_plan(self):
        change = ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='c', description='c', requested_by=self.employee, assignee=self.agent, group=self.group, status='APPROVAL',
                                              planned_start=self.start + timedelta(hours=1), planned_end=self.start + timedelta(hours=2))
        change_control.ChangeApproval.objects.create(organization=self.org, change=change, approver=self.manager)
        with self.ahead(hours=2): self.assertEqual(record_deadlines.approvals(), 0)
        self.policy('approval.deadline', stored=True, days=0, cab_days=0, remind_days=0, return_late='ON')
        with self.ahead(hours=2): self.assertEqual(record_deadlines.approvals(), 1)
        change.refresh_from_db()
        self.assertEqual((change.status, change.approvals.get().decision), ('ASSESSMENT', 'REJECTED'))
        self.assertEqual(self.told(self.agent, '변경계획으로 되돌림'), 1)

    def test_head_of_the_department_and_substitute(self):
        self.assertEqual(self.request(self.asked).request_approval.approver, self.manager)
        Delegation.objects.create(organization=self.org, person=self.manager, delegate=self.lead, starts_at=self.start - timedelta(days=1), ends_at=self.start + timedelta(days=1), reason='휴가', created_by=self.manager)
        self.assertEqual(self.request(self.asked).request_approval.approver, self.manager)
        self.policy('approval.substitute', to='HEAD')
        self.assertEqual(self.request(self.asked).request_approval.approver, self.manager)  # the delegate decides (ADR-120)
        User.objects.filter(person=self.manager).update(is_active=False)
        self.assertEqual(self.request(self.asked).request_approval.approver, self.head)
        User.objects.filter(person=self.manager).update(is_active=True)
        # the only delegate is the requester, and the company does not let them decide
        Delegation.objects.update(delegate=self.employee)
        self.assertEqual(self.request(self.asked).request_approval.approver, self.manager)
        self.policy('delegation.own', own='DENY')
        self.assertEqual(self.request(self.asked).request_approval.approver, self.head)
        Membership.objects.filter(person=self.head).delete()
        self.assertEqual(self.request(self.asked, 422)['error']['code'], 'INVALID_APPROVER')
        self.policy('approval.substitute', to='NONE')
        self.policy('request.approver', who='HEAD')
        self.assertEqual(self.request(self.asked, 422)['error']['code'], 'INVALID_APPROVER')
        Membership.objects.create(organization=self.org, group=Group.objects.get(code='HEADS'), person=self.head, manager=True)
        self.assertEqual(self.request(self.asked).request_approval.approver, self.head)


class HandoverTests(CommonCase):
    def account(self, person, active, expected=200):
        person.refresh_from_db()
        return self.post(self.admin, f'/api/v1/admin/persons/{person.id}/account', expected, active=active, reason='퇴직', expected_version=person.row_version)

    def hand(self, person, expected=200, **data):
        person.refresh_from_db()
        return self.post(self.admin, f'/api/v1/admin/persons/{person.id}/handover', expected, reason='퇴직', expected_version=person.row_version, **data)

    def test_account_stays_on_until_everything_is_handed_over(self):
        t = self.working()
        change = ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='c', description='c', requested_by=self.employee, assignee=self.agent, group=self.group, status='ASSESSMENT')
        self.account(self.agent, False, 'OPEN_ASSIGNMENTS')
        page = self.get(self.admin, f'/console/users/{self.agent.id}?tab=handover').content.decode()
        self.assertIn(t.number, page)
        self.assertIn(change.number, page)
        done = self.hand(self.agent, records_to=str(self.peer.id))
        self.assertEqual((done['records'], done['left']), (2, []))
        t.refresh_from_db(); change.refresh_from_db()
        self.assertEqual((t.assignee_id, change.assignee_id), (self.peer.id, self.peer.id))
        self.hand(self.agent, 'NO_CHANGE')
        self.account(self.agent, False)

    def test_approvals_go_to_the_head_never_to_the_requester(self):
        t = self.request(self.asked)
        self.account(self.manager, False, 'PENDING_APPROVALS')
        self.hand(self.manager)
        self.assertEqual(RequestApproval.objects.get(ticket=t).approver, self.head)
        self.assertEqual(self.told(self.head, '인계'), 1)
        self.hand(self.head, approvals_to=str(self.employee.id))
        self.assertNotEqual(RequestApproval.objects.get(ticket=t).approver_id, self.employee.id)

    def leavers(self, *people, **more):
        for x in people: UserProfile.objects.filter(person=x).update(employee_id=f'E-{x.display_name}')
        return hr_sync.sync(self.admin, [dict(employee_id=f'E-{x.display_name}', status='TERMINATED') for x in people], False, 'API', uuid.uuid4(), '퇴직', **more)

    def test_hr_feed_hands_over_by_the_policy(self):
        t = self.working()
        waiting = self.request(self.asked)
        self.policy('person.leave', records='GROUP', approvals='HEAD', stop_percent=0)
        run = self.leavers(self.agent, self.manager)
        self.assertEqual((run.counts['leaver'], run.warnings), (2, []))
        t.refresh_from_db()
        self.assertEqual((t.assignee_id, t.group_id), (None, self.group.id))
        self.assertEqual(RequestApproval.objects.get(ticket=waiting).approver, self.head)

    def test_mass_leavers_stop_the_feed_until_confirmed(self):
        self.policy('person.leave', records='KEEP', approvals='KEEP', stop_percent=10)
        with self.assertRaises(s.BusinessError) as caught: self.leavers(self.other, self.peer)
        self.assertEqual(caught.exception.code, 'TOO_MANY_LEAVERS')
        self.assertTrue(Person.objects.get(id=self.peer.id).active)
        self.assertEqual(self.leavers(self.other, self.peer, confirmed=True).counts['leaver'], 2)


class NoticeTests(CommonCase):
    def test_registration_receipt_comment_and_end(self):
        t = self.incident()
        self.assertEqual((self.told(self.employee, '등록 완료'), self.told(self.agent, '새 장애'), self.told(self.peer, '새 장애')), (1, 1, 0))
        self.move(self.agent, t, 'START')
        self.post(self.agent, f'/api/v1/incidents/{t.id}/comments', 201, body='확인 중', visibility='PUBLIC', expected_version=t.row_version)
        t.refresh_from_db()
        self.post(self.agent, f'/api/v1/incidents/{t.id}/comments', 201, body='내부', visibility='INTERNAL', expected_version=t.row_version)
        self.assertEqual((self.told(self.employee, '댓글'), self.told(self.agent, '댓글')), (1, 0))
        self.move(self.agent, t, 'RESOLVE', resolution='재시작')
        self.assertIn('재시작', Notification.objects.get(recipient=self.employee, subject__startswith='[처리 결과]').body)

    def test_refusal_names_who_saved_first(self):
        t = self.working()
        out = self.post(self.agent, f'/api/v1/incidents/{t.id}/transitions', 'VERSION_CONFLICT', action='RESOLVE', resolution='x', expected_version=1)
        self.assertIn('agent님이', out['error']['message'])
        self.assertIn('단계', out['error']['message'])

    def test_job_watch(self):
        from .scheduler import ensure
        ensure()
        ScheduledJob.objects.update(next_run_at=self.start)
        self.assertEqual(record_deadlines.watch(self.start), 0)
        ScheduledJob.objects.filter(code='NOTIFICATIONS').update(next_run_at=self.start - timedelta(hours=1))
        self.assertEqual((record_deadlines.watch(self.start), record_deadlines.watch(self.start)), (1, 0))
        self.assertEqual(self.told(self.admin, '자동 처리 확인', object_key='SYSTEM'), 1)


class MailTests(CommonCase):
    def setUp(self):
        super().setUp()
        self.channel = NotificationChannel.objects.create(organization=self.org, name='mail', kind='EMAIL', active=True, updated_by=self.admin)

    def note(self, person, subject='[댓글] x', kind='RECORD_NOTICE', ticket=None):
        ticket = ticket or self.ticket()
        n = Notification.objects.create(organization=self.org, recipient=person, ticket=ticket, kind=kind, subject=subject, body='b', link='/x', object_key='INCIDENT', object_id=ticket.id, dispatch_key=uuid.uuid4().hex)
        return NotificationDelivery.objects.get(notification=n)

    def ticket(self, priority=3):
        from .models import Incident
        t = Ticket.objects.create(organization=self.org, number=uuid.uuid4().hex, title='t', requested_by=self.employee, group=self.group, status='ASSIGNED')
        Incident.objects.create(ticket=t, impact=2, urgency=2, priority=priority)
        return t

    def test_bundle(self):
        self.policy('notice.mail', attempts=3, bundle_minutes=10, after_hours='SEND')
        rows = [self.note(self.employee) for _ in range(3)]
        self.assertEqual(len({r.next_attempt_at for r in rows}), 1)
        self.assertEqual(notification_delivery.drain(), 0)
        with self.ahead(minutes=11): notification_delivery.drain()
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('외 2건', mail.outbox[0].subject)
        self.assertEqual(NotificationDelivery.objects.filter(status='SENT').count(), 3)

    def test_retry_minutes(self):
        self.policy('notice.mail', attempts=3, bundle_minutes=0, after_hours='SEND')
        row, now = self.note(self.employee, '[종료] x'), self.start + timedelta(minutes=1)
        with patch.object(notification_delivery, 'send_mail', side_effect=OSError):
            for wait in (1, 5):
                with patch('django.utils.timezone.now', return_value=now): notification_delivery.process_one(row.id)
                row.refresh_from_db()
                self.assertEqual(row.next_attempt_at, now + timedelta(minutes=wait))
                now = row.next_attempt_at
            with patch('django.utils.timezone.now', return_value=now): notification_delivery.process_one(row.id)
        row.refresh_from_db()
        self.assertEqual((row.status, row.attempts), ('FAILED', 3))

    def test_outside_working_hours_only_urgent_mail(self):
        self.policy('notice.mail', attempts=5, bundle_minutes=0, after_hours='URGENT')
        night = timezone.make_aware(timezone.datetime(2026, 12, 26, 22, 0))  # Saturday
        normal, urgent = self.note(self.employee, '[종료] x').notification, self.note(self.employee, '[종료] x', ticket=self.ticket(1)).notification
        self.assertEqual(timezone.localtime(mail_rules.send_at(normal, self.channel, night)).strftime('%a %H:%M'), 'Mon 09:00')
        self.assertIsNone(mail_rules.send_at(urgent, self.channel, night))
        self.assertIsNone(mail_rules.send_at(normal, self.channel, night + timedelta(days=2, hours=-10)))

    def test_a_person_turns_mail_off_but_not_approvals(self):
        c = Client(); c.force_login(self.employee.user)
        self.assertEqual(c.post('/account/security', {'action': 'notice_mail'}).status_code, 200)
        off, asked = self.note(self.employee, '[종료] x'), self.note(self.employee, '[교정 승인 요청] x')
        notification_delivery.drain()
        off.refresh_from_db(); asked.refresh_from_db()
        self.assertEqual((off.status, off.last_error, asked.status), ('SKIPPED', 'MAIL_OFF', 'SENT'))
        c.post('/account/security', {'action': 'notice_mail', 'mail': 'on'})
        self.assertFalse(UserProfile.objects.get(person=self.employee).mail_off)


class FileAndListTests(CommonCase):
    def upload(self, name, content=b'%PDF-1.4'):
        doc = getattr(self, 'doc', None)
        if not doc:
            folder = DocumentFolder.objects.get_or_create(organization=self.org, name='f', defaults=dict(updated_by=self.manager))[0]
            made, _ = documents.create(self.manager, {'title': 'd', 'folder_id': str(folder.id)}, uuid.uuid4(), None)
            doc = self.doc = made['id']
        return documents.upload(self.manager, doc, SimpleUploadedFile(name, content), '', uuid.uuid4().hex, uuid.uuid4())

    def refused(self, code, *args):
        with self.assertRaises(s.BusinessError) as caught: self.upload(*args)
        self.assertEqual(caught.exception.code, code)

    def test_programs_are_refused_whatever_the_policy_says(self):
        for name, content in (('a.exe', b'x'), ('a.pdf.EXE', b'x'), ('a.exe.', b'x'), ('a.pdf', b'MZ\x90'), ('a.txt', b'#!/bin/sh'), ('a.txt', b'\x7fELF')): self.refused('FILE_TYPE_REFUSED', name, content)
        self.upload('a.dwg', b'data')
        self.policy('attachment', size=1, count=1, types='DOCS')
        self.refused('FILE_TYPE_REFUSED', 'a.dwg', b'data')
        self.refused('FILE_TOO_LARGE', 'a.pdf', b'%PDF-' + b'0' * 1024 * 1024)
        self.upload('a.pdf')

    def test_number_of_files_per_record(self):
        self.policy('attachment', size=1, count=1, types='DOCS')
        t = self.working()
        self.upload('a.pdf')
        documents.link(self.manager, {'kind': 'INCIDENT', 'object_id': str(t.id)}, uuid.uuid4(), self.doc)
        documents.link(self.manager, {'kind': 'INCIDENT', 'object_id': str(t.id)}, uuid.uuid4(), self.doc)
        self.doc = None
        self.upload('b.pdf')
        with self.assertRaises(s.BusinessError) as caught: documents.link(self.manager, {'kind': 'INCIDENT', 'object_id': str(t.id)}, uuid.uuid4(), self.doc)
        self.assertEqual(caught.exception.code, 'TOO_MANY_FILES')

    def test_list_download_holds_what_the_reader_sees(self):
        t, other = self.incident(), self.incident(self.other)
        r = self.get(self.employee, '/portal/incidents?export=xlsx')
        self.assertIn('spreadsheetml', r['Content-Type'])
        sheet = ZipFile(BytesIO(r.content)).read('xl/worksheets/sheet1.xml').decode()
        self.assertIn(t.number, sheet)
        self.assertNotIn(other.number, sheet)

    def test_work_to_do_is_sorted_by_date(self):
        late = ChangeRequest.objects.create(organization=self.org, number='CHG-L', title='late', description='c', requested_by=self.employee, assignee=self.manager, group=self.group, status='ASSESSMENT', planned_end=self.start + timedelta(days=9))
        soon = ChangeRequest.objects.create(organization=self.org, number='CHG-S', title='soon', description='c', requested_by=self.employee, assignee=self.manager, group=self.group, status='ASSESSMENT', planned_end=self.start + timedelta(days=1))
        ChangeRequest.objects.create(organization=self.org, number='CHG-N', title='none', description='c', requested_by=self.employee, assignee=self.manager, group=self.group, status='ASSESSMENT')
        from .my_work import page
        self.assertEqual([r['number'] for r in page(self.manager, 'todo', {})['rows'] if r['number'].startswith('CHG')], [soon.number, late.number, 'CHG-N'])
