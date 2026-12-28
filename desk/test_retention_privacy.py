"""보관과 파기 (C-35) and 개인정보 가리기 (C-36), ADR-078."""
import json
import re
from datetime import timedelta
from unittest import mock

from django.db import IntegrityError, connection, transaction
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from . import contacts, db_guards, retention
from .models import (AuditEvent, ChangeHistory, ChangeRequest, ChangeWorkOrder, Comment, DestructionBatch, DestructionItem, Document, DocumentFolder, DocumentLink, DocumentVersion, DownloadLog, Membership, Notification, PrivacyAccessEvent, Problem, Release, RetentionHold,
                     RoleGrant, StatusHistory, Ticket)
from .test_catalog import VALUES, CatalogFixtures
from .test_incident_problem_standard import Base
from .test_objects import NoCodeHelpers
from .test_policies import in_force

CONTACT = '연락처 010-1234-5678, hong@example.com'


class MaskTests(SimpleTestCase):
    def test_a_telephone_number_and_a_mail_address_lose_their_middle(self):
        self.assertEqual(contacts.text(CONTACT, 'BOTH'), '연락처 010-****-5678, h***@example.com')
        self.assertEqual(contacts.text(CONTACT, 'PHONE'), '연락처 010-****-5678, hong@example.com')
        self.assertEqual(contacts.text('02-123-4567 / 01012345678 / +82 10 1234 5678', 'PHONE'), '02-****-4567 / 010****5678 / +82 10 **** 5678')

    def test_other_numbers_stay(self):
        for value in ('INC-20261225-0001', '2026-12-25 10:30', '서버 10.0.0.12', '1234567890123', '금액 12,000,000'): self.assertEqual(contacts.text(value, 'BOTH'), value)
        # the id of a record may hold digits like a telephone number
        for value in ('13ee0745-59cf-4b04-8761-1878f9b75b97', '/portal/requests/13ee0745-0212-4567-8761-1878f9b75b97', '13ee074502123456789a4b041878f9b7'):
            self.assertEqual(contacts.text(value, 'BOTH'), value)
        self.assertEqual(contacts.text('tel010-1234-5678', 'PHONE'), 'tel010-****-5678')


class CoverageTests(SimpleTestCase):
    """A new text column of a table that belongs to a record has to be erased or kept on purpose."""
    ROOTS = {'Ticket', 'Problem', 'ChangeRequest', 'Release', 'ServiceRequest', 'Incident', 'ProcessRun', 'ProcessTask', 'RequestApproval', 'TimelinessTarget', 'ChangeWorkOrder', 'MajorIncident', 'SLAInstance'}
    ELSEWHERE = {'ObjectExtension': {'values'}, 'ObjectAttributeIndex': {'text_value'}, 'IntegrationJob': set(retention.SEALED)}  # erased by code of their own

    def test_every_text_of_a_record_is_named(self):
        from django.apps import apps
        named = {k: set(v) for k, v in self.ELSEWHERE.items()}
        for part in (retention.TICKET, retention.RUN, retention.CHANGE, retention.RELEASE, retention.ANY):
            for name, (path, names) in part.items(): named.setdefault(name, set()).update(names)
        for part in (retention.OWN, retention.KEEP):
            for name, names in part.items(): named.setdefault(name, set()).update(names)
        left = []
        for model in apps.get_app_config('desk').get_models():
            fields = model._meta.fields
            if model.__name__ not in retention.OWN and not any(f.is_relation and f.related_model and f.related_model.__name__ in self.ROOTS or f.name == 'object_id' for f in fields): continue
            texts = {f.name for f in fields if f.get_internal_type() in ('TextField', 'JSONField') or f.get_internal_type() == 'CharField' and (f.max_length or 0) > 40}
            left += [f'{model.__name__}.{name}' for name in sorted(texts - named.get(model.__name__, set()))]
        self.assertEqual(left, [])


    def test_every_name_and_path_exists(self):
        from django.apps import apps
        for part in (retention.TICKET, retention.RUN, retention.CHANGE, retention.RELEASE, retention.ANY):
            for name, (path, names) in part.items():
                model = apps.get_model('desk', name)
                str(model.objects.filter(**{f'{path}__isnull': False}).query)
                for column in names: model._meta.get_field(column)
        for part in (retention.OWN, retention.KEEP):
            for name, names in part.items():
                for column in names: apps.get_model('desk', name)._meta.get_field(column)


class Kept(Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        RoleGrant.objects.create(organization=cls.org, person=cls.peer, role='ORG_ADMIN')

    def setUp(self):
        super().setUp()
        in_force(self.org, self.admin, 'record.retention', use='ON', years=5, log_years=1, grace_days=30)

    def closed(self, title='메일 안 됨'):
        """A closed incident with a comment, a file and a contact in its text."""
        t = self.dispatched(title, description=CONTACT, impact=2, urgency=2)
        Comment.objects.create(organization=self.org, ticket=t, author=self.agent, visibility='INTERNAL', body='홍길동에게 전화함')
        doc = Document.objects.create(organization=self.org, number=f'DOC-{t.number}', title='화면 사진', folder=DocumentFolder.objects.get_or_create(organization=self.org, name='첨부', defaults=dict(updated_by=self.agent))[0], created_by=self.agent)
        DocumentVersion.objects.create(organization=self.org, document=doc, number=1, filename='화면.png', content_type='image/png', content=b'png', size=3, sha256='0' * 64, uploaded_by=self.agent, upload_key=str(t.id))
        DocumentLink.objects.create(organization=self.org, document=doc, kind='INCIDENT', object_id=t.id, created_by=self.agent)
        self.act(self.agent, t, 'START'); self.act(self.agent, t, 'RESOLVE', resolution='홍길동 계정을 다시 만듦')
        return t

    def run_job(self, years=6, days=0): return retention.due(timezone.now() + timedelta(days=366 * years + days))

    def listed(self):
        self.run_job()
        return DestructionBatch.objects.get(organization=self.org)

    def press(self, person, batch, what, expected=200, **data):
        batch.refresh_from_db()
        out = self.ok(self.post(person, f'/api/v1/retention/batches/{batch.id}/{what}', dict(expected_version=batch.row_version, **data)), expected)
        batch.refresh_from_db()
        return out

    def confirmed(self):
        batch = self.listed()
        self.press(self.admin, batch, 'confirm'); self.press(self.peer, batch, 'confirm')
        return batch


class DestructionTests(Kept):
    def test_nothing_is_listed_while_the_policy_is_off(self):
        in_force(self.org, self.admin, 'record.retention', use='OFF', years=5, log_years=1, grace_days=30)
        self.closed(); self.run_job()
        self.assertFalse(DestructionBatch.objects.exists())

    def test_only_records_whose_time_is_over_are_listed_once_a_month(self):
        t = self.closed(); self.dispatched('진행 중', impact=2, urgency=2)
        self.run_job(years=4)
        self.assertFalse(DestructionItem.objects.exists())
        DestructionBatch.objects.all().delete()
        self.run_job(); self.run_job()
        self.assertEqual(list(DestructionItem.objects.values_list('number', flat=True)), [t.number])
        self.assertEqual(self.told('RECORD_NOTICE', object_key='SYSTEM'), {self.admin.id, self.peer.id})

    def test_one_person_is_not_enough(self):
        t = self.closed(); batch = self.listed()
        self.press(self.agent, batch, 'confirm', 403)
        self.press(self.admin, batch, 'confirm')
        self.assertEqual(self.press(self.admin, batch, 'confirm', 409)['error']['code'], 'SAME_PERSON')
        self.run_job(days=90)
        t.refresh_from_db()
        self.assertEqual((batch.status, t.title), ('LISTED', '메일 안 됨'))
        with self.assertRaises(IntegrityError), transaction.atomic(): DestructionBatch.objects.filter(id=batch.id).update(second_by=self.admin)
        with self.assertRaises(Exception), transaction.atomic(): DestructionItem.objects.filter(batch=batch).update(status='RUNNING')

    def test_two_people_and_the_waiting_time(self):
        t = self.closed(); batch = self.confirmed()
        retention.due(timezone.now() + timedelta(days=29))
        t.refresh_from_db(); self.assertEqual(t.title, '메일 안 됨')
        self.run_job(days=31)
        t.refresh_from_db(); t.incident.refresh_from_db(); batch.refresh_from_db()
        self.assertEqual(batch.error, '')
        self.assertEqual((batch.status, t.title, t.description, t.incident.resolution), ('DONE', '[파기됨]', '[파기됨]', '[파기됨]'))
        self.assertEqual((t.status, t.incident.impact, t.group_id, t.assignee_id), ('CLOSED', 2, self.group.id, self.agent.id))
        self.assertEqual(set(Comment.objects.filter(ticket=t).values_list('body', flat=True)), {'[파기됨]'})
        self.assertFalse(DocumentLink.objects.filter(object_id=t.id).exists())
        version = DocumentVersion.objects.get()
        self.assertEqual((bytes(version.content), version.filename, version.document.title), (b'', '[파기됨]', '[파기됨]'))
        self.assertEqual(StatusHistory.objects.filter(ticket=t, to_status='CLOSED').count(), 1)
        left = json.dumps([list(AuditEvent.objects.filter(entity_id=t.id).values_list('before_data', 'after_data')), list(Notification.objects.filter(object_id=t.id).values_list('subject', 'body'))], ensure_ascii=False)
        self.assertNotIn('홍길동', left); self.assertNotIn('메일 안 됨', left); self.assertNotIn('010-1234', left)
        item = DestructionItem.objects.get(object_id=t.id)
        self.assertEqual((item.status, item.files), ('DONE', 1))
        self.assertTrue(AuditEvent.objects.filter(action='DATA_DESTROYED').exists())
        # the page of the record still opens, and it is not listed again
        self.client.force_login(self.manager.user)
        self.assertContains(self.client.get(f'/work/incidents/{t.id}'), '[파기됨]')
        self.assertEqual(retention.expired(self.org, 5, timezone.now() + timedelta(days=3000)), [])

    def test_history_stays_closed_to_everybody_else(self):
        t = self.closed(); self.confirmed()
        with self.assertRaises(Exception), transaction.atomic(): Comment.objects.filter(ticket=t).update(body='x')
        self.run_job(days=31)
        with self.assertRaises(Exception), transaction.atomic(): Comment.objects.filter(ticket=t).update(body='x')
        with self.assertRaises(Exception), transaction.atomic(): PrivacyAccessEvent.objects.all().delete() if PrivacyAccessEvent.objects.exists() else self.fail('no log')

    def test_the_guards_know_the_exception(self): self.assertEqual(db_guards.missing(connection), [])

    def test_a_held_record_is_left_out(self):
        first, second = self.closed('첫 건'), self.closed('둘째 건')
        self.ok(self.post(self.admin, '/api/v1/retention/holds', dict(number=first.number, reason='소송')), 201)
        batch = self.listed()
        self.assertEqual(list(batch.items.values_list('number', flat=True)), [second.number])
        self.press(self.admin, batch, 'confirm'); self.press(self.peer, batch, 'confirm')
        self.ok(self.post(self.admin, '/api/v1/retention/holds', dict(number=second.number, reason='감사')), 201)
        self.run_job(days=31)
        second.refresh_from_db()
        item = batch.items.get()
        self.assertEqual((item.status, item.note, second.title), ('KEPT', '보존 지정', '둘째 건'))
        hold = RetentionHold.objects.get(number=second.number)
        self.ok(self.post(self.admin, f'/api/v1/retention/holds/{hold.id}/release', dict(reason='감사 끝남', expected_version=hold.row_version)))
        self.assertIn(second.number, [row[2] for row in retention.expired(self.org, 5, timezone.now() + timedelta(days=3000))])

    def test_a_failure_leaves_the_rest_and_is_tried_again(self):
        first, second = self.closed('첫 건'), self.closed('둘째 건'); batch = self.confirmed()
        real = retention.erase
        def broken(key, obj):
            if obj.id == first.id: raise RuntimeError('저장소 오류')
            return real(key, obj)
        with mock.patch.object(retention, 'erase', broken): self.run_job(days=31)
        batch.refresh_from_db(); first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual((batch.status, first.title, second.title), ('CONFIRMED', '첫 건', '[파기됨]'))
        self.assertIn('저장소 오류', batch.error)
        self.run_job(days=31)
        batch.refresh_from_db(); first.refresh_from_db()
        self.assertEqual((batch.status, batch.error, first.title), ('DONE', '', '[파기됨]'))

    def test_a_list_can_be_cancelled(self):
        self.closed(); batch = self.confirmed()
        self.press(self.admin, batch, 'cancel', reason='다시 검토')
        self.run_job(days=31)
        self.assertEqual(batch.status, 'CANCELLED')
        self.assertFalse(DestructionItem.objects.filter(status='DONE').exists())

    def test_old_access_logs_go_and_the_longer_rule_counts(self):
        DownloadLog.objects.create(organization=self.org, actor=self.agent, target='LIST:INCIDENT', label='장애', count=1)
        from .security_policy import policy
        kept = policy(self.org, 'audit')['access_log_retention_days']
        given = dict(log_years=1)
        now = timezone.now()
        self.assertLessEqual(retention._logs_before(self.org, given, now), now - timedelta(days=max(kept, 365)))
        batch = self.confirmed(); self.assertEqual(batch.logs_listed, 1 + PrivacyAccessEvent.objects.count())
        self.run_job(days=31); batch.refresh_from_db()
        self.assertEqual((batch.status, DownloadLog.objects.count(), PrivacyAccessEvent.objects.count()), ('DONE', 0, 0))

    def test_a_problem_and_a_change_are_erased_too(self):
        p = Problem.objects.create(organization=self.org, number='PRB-1', title='원인', description='홍길동', impact=2, urgency=2, priority=3, status='CLOSED', group=self.group, created_by=self.manager)
        ChangeHistory.objects.create(organization=self.org, object_key='PROBLEM', object_id=p.id, actor=self.manager, from_status='RESOLVED', to_status='CLOSED', reason='홍길동 확인')
        self.confirmed(); self.run_job(days=31); p.refresh_from_db()
        self.assertEqual((p.title, p.description, p.root_cause, p.status), ('[파기됨]', '[파기됨]', '', 'CLOSED'))
        self.assertEqual(ChangeHistory.objects.get(object_id=p.id).reason, '[파기됨]')

    def test_a_change_and_a_release_with_their_work_orders(self):
        rows = {}
        for key, obj in (('CHANGE', ChangeRequest.objects.create(organization=self.org, number='CHG-1', title='교체', description='홍길동 요청', implementation_plan='순서', requested_by=self.agent, group=self.group, status='CLOSED', planned_start=timezone.now() - timedelta(hours=2), planned_end=timezone.now() - timedelta(hours=1))),
                         ('RELEASE', Release.objects.create(organization=self.org, number='REL-1', name='배포', description='홍길동 배포', owner=self.manager, status='CLOSED'))):
            ChangeHistory.objects.create(organization=self.org, object_key=key, object_id=obj.id, actor=self.manager, from_status='REVIEW', to_status='CLOSED', reason='확인')
            rows[key] = obj, ChangeWorkOrder.objects.create(organization=self.org, **{key.lower(): obj}, number=f'WO-{key}', title='홍길동 PC', instructions='방문', group=self.group, created_by=self.agent, status='DONE', outcome='SUCCESS', actual_start=timezone.now(), actual_end=timezone.now())
        self.confirmed(); self.run_job(days=31)
        for obj, work in rows.values():
            obj.refresh_from_db(); work.refresh_from_db()
            self.assertEqual((obj.title, obj.description, work.title, work.instructions, work.result), ('[파기됨]', '[파기됨]', '[파기됨]', '[파기됨]', ''))
        self.assertEqual(rows['CHANGE'][0].implementation_plan, '[파기됨]')

    def test_the_pages(self):
        self.closed(); batch = self.listed()
        for person, status in ((self.admin, 200), (self.agent, 403)):
            self.client.force_login(person.user)
            for path in ('/console/retention', f'/console/retention/{batch.id}'): self.assertEqual(self.client.get(path).status_code, status, path)
        self.client.force_login(self.admin.user)
        self.assertContains(self.client.get(f'/console/retention/{batch.id}'), '첫 확인')
        self.assertEqual(len(self.client.get(f'/api/v1/retention/batches/{batch.id}/items').json()['items']), 1)


@override_settings(SECURE_SSL_REDIRECT=False)
class RequestDestructionTests(NoCodeHelpers, CatalogFixtures, TestCase):
    @classmethod
    def setUpTestData(cls): cls.build_catalog()

    def test_the_answers_of_a_request_go_and_its_type_stays(self):
        r = self.ok(self.post(self.employee, '/api/v1/requests', dict(catalog_version_id=self.version_id, values=VALUES)), 201)
        t = Ticket.objects.get(id=r['id'])
        self.ok(self.post(self.employee, f'/api/v1/requests/{t.id}/actions', dict(action='CANCEL', reason='홍길동 퇴사', expected_version=t.row_version)))
        in_force(self.org, self.admin, 'record.retention', use='ON', years=5, log_years=1, grace_days=30)
        later = timezone.now() + timedelta(days=366 * 6)
        retention.due(later)
        DestructionBatch.objects.update(status='CONFIRMED', first_by=self.admin, second_by=self.peer, run_after=later)
        retention.due(later)
        self.assertEqual(DestructionBatch.objects.get().error, '')
        t.refresh_from_db()
        self.assertEqual((t.service_request.values, t.title, t.status), ({}, '[파기됨]', 'CANCELLED'))
        self.assertNotIn('홍길동', ' '.join(StatusHistory.objects.filter(ticket=t).values_list('reason', flat=True)))
        self.client.force_login(self.employee.user)
        self.assertEqual(self.client.get(f'/portal/requests/{t.id}').status_code, 200)


@override_settings(SECURE_SSL_REDIRECT=False)
class ContactTests(Base):
    def setUp(self):
        super().setUp()
        in_force(self.org, self.admin, 'privacy.contacts', mask='BOTH', viewers='HANDLER')
        Membership.objects.filter(person=self.manager, group=self.group).update(manager=True)
        Membership.objects.get_or_create(organization=self.org, group=self.group, person=self.other_agent)
        self.t = self.dispatched(description=CONTACT, impact=2, urgency=2)
        Comment.objects.create(organization=self.org, ticket=self.t, author=self.agent, visibility='INTERNAL', body=CONTACT)

    def seen(self, person, path=''):
        self.client.force_login(person.user)
        r = self.client.get(f'/api/v1/incidents/{self.t.id}{path}')
        self.assertEqual(r.status_code, 200, r.content.decode()[:200])
        return json.dumps(r.json(), ensure_ascii=False)

    def test_the_assignee_the_manager_and_the_registrant_see_everything(self):
        for person in (self.agent, self.manager, self.employee):
            with self.subTest(person=person.display_name): self.assertIn('010-1234-5678', self.seen(person))

    def test_a_colleague_of_the_group_sees_it_hidden_everywhere(self):
        for path in ('', '/comments'):
            shown = self.seen(self.other_agent, path)
            self.assertNotIn('010-1234-5678', shown); self.assertNotIn('hong@', shown); self.assertIn('010-****-5678', shown)
        page = self.client.get(f'/work/incidents/{self.t.id}').content.decode()
        self.assertNotIn('010-1234-5678', page); self.assertNotIn('hong@example.com', page)
        in_force(self.org, self.admin, 'privacy.contacts', mask='BOTH', viewers='GROUP')
        self.assertIn('010-1234-5678', self.seen(self.other_agent))

    def test_an_edit_by_a_reader_of_hidden_contacts_keeps_the_original(self):
        given = contacts.restore(self.other_agent, self.t.id, dict(description='[추가] ' + contacts.text(CONTACT, 'BOTH')))
        self.assertEqual(given['description'], '[추가] ' + CONTACT)

    def test_a_download_is_recorded(self):
        Ticket.objects.filter(id=self.t.id).update(title='문의 010-1234-5678')
        self.client.force_login(self.other_agent.user)
        r = self.client.get('/work/incidents?export=xlsx')
        self.assertEqual(r.status_code, 200)
        import io, zipfile
        text = ''.join(zipfile.ZipFile(io.BytesIO(r.content)).read(n).decode('utf-8', 'ignore') for n in zipfile.ZipFile(io.BytesIO(r.content)).namelist())
        self.assertNotIn('010-1234-5678', text); self.assertIn('010-****-5678', text)
        log = DownloadLog.objects.get()
        self.assertEqual((log.actor_id, log.target, log.count, log.client_ip), (self.other_agent.id, 'LIST:INCIDENT', 1, '127.0.0.1'))
        with self.assertRaises(Exception), transaction.atomic(): DownloadLog.objects.all().delete()
        self.client.force_login(self.admin.user)
        self.assertTrue(re.search(r'data-download-log.*장애', self.client.get('/console/privacy-access').content.decode(), re.S))

    def test_a_notice_hides_it_too(self):
        from .process_marks import tell
        Ticket.objects.filter(id=self.t.id).update(title='문의 010-1234-5678'); self.t.refresh_from_db()
        tell('INCIDENT', self.t, [self.other_agent, self.agent], '확인', CONTACT)
        got = {n.recipient_id: n.subject + n.body for n in Notification.objects.filter(kind='RECORD_NOTICE', object_id=self.t.id, subject__startswith='[확인]')}
        self.assertNotIn('010-1234', got[self.other_agent.id]); self.assertIn('010-1234', got[self.agent.id])
