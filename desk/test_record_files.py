"""Files on a record by stage (C-19, ADR-115)."""
import uuid
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from . import record_files as rf, stage_actions as sa, standard_process
from .models import ChangeRequest, ChangeWorkOrder, Document, DocumentFolder, Incident, KnowledgeArticle, Ticket
from .test_incident_problem_standard import Base


class RecordFileTests(Base):
    def attach(self, person, key, obj, name='a.txt', expected=201, **more):
        self.client.force_login(person.user)
        r = self.client.post('/api/v1/documents/attach', {'kind': key, 'object_id': str(obj.id), 'file': SimpleUploadedFile(name, b'hello'), **more}, HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:300])
        return r.json()

    def ticket(self, **more):
        t = Ticket.objects.create(organization=self.org, number=f'INC-{uuid.uuid4().hex[:6]}', type='INCIDENT', title='x', description='x', requested_by=self.employee, group=self.group, **more)
        Incident.objects.create(ticket=t, impact=3, urgency=3, priority=3)
        return t

    def change(self, status):
        return ChangeRequest.objects.create(organization=self.org, number=f'CHG-{uuid.uuid4().hex[:6]}', title='x', description='x', type='NORMAL', impact=2, likelihood=2, status=status, requested_by=self.manager, group=self.group,
                                            planned_start=timezone.now(), planned_end=timezone.now() + timedelta(hours=1))

    def test_the_standard_says_in_which_stages(self):
        for key in ('CHANGE', 'RELEASE', 'KNOWLEDGE', 'SERVICE_REQUEST', 'SLA_EVALUATION'): self.standard(key)
        def on(key, *more): return [st for st, v in sa.profile(self.org, key)['files'].items() if v == 'ON']
        self.assertEqual(set(on('CHANGE')), {'REGISTER', 'DRAFT', 'ASSESSMENT', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW'})
        self.assertEqual(set(on('SERVICE_REQUEST')), {'REGISTER', 'APPROVED', 'IN_PROGRESS', 'PENDING', 'FULFILLED'})
        self.assertEqual((on('RELEASE'), on('KNOWLEDGE'), on('SLA_EVALUATION')), (['TESTING'], ['DRAFT'], ['COLLECT', 'RESULT_APPROVAL']))
        waiting = self.change('APPROVAL')
        ChangeRequest.objects.filter(id=waiting.id).update(created_at=timezone.now() - rf.REGISTERING * 2)
        self.assertEqual(self.attach(self.manager, 'CHANGE', waiting, expected=409)['error']['code'], 'FILES_CLOSED')
        self.attach(self.manager, 'CHANGE', waiting, expected=409, registering='1')  # long after it was registered
        self.assertContains(self.page(self.manager, f'/work/changes/{waiting.id}'), '이 단계에서는 파일을 올리지 않습니다.')
        new = self.change('APPROVAL')
        self.attach(self.manager, 'CHANGE', new, expected=409)
        self.attach(self.manager, 'CHANGE', new, registering='1')  # what the registration form carries
        self.assertContains(self.page(self.manager, f'/work/changes/{new.id}'), 'a.txt')

    def page(self, person, url):
        self.client.force_login(person.user)
        return self.client.get(url)

    def test_nothing_is_added_when_it_is_over(self):
        for key, obj in (('INCIDENT', self.ticket(status='CLOSED')), ('INCIDENT', self.ticket(status='CANCELLED')), ('CHANGE', self.change('CLOSED')), ('CHANGE', self.change('REJECTED'))):
            self.assertIn('종료된 건', self.attach(self.manager, key, obj, expected=409)['error']['message'])

    def test_who_sees_the_record_opens_the_file(self):
        t = self.ticket(status='NEW')
        self.attach(self.employee, 'INCIDENT', t)
        d = Document.objects.get()
        url = f'/api/v1/documents/{d.id}/versions/{d.current_id}/content'
        self.assertEqual([self.page(who, url).status_code for who in (self.employee, self.manager, self.other_agent)], [200, 200, 404])
        self.attach(self.other_agent, 'INCIDENT', t, expected=404)
        self.assertTrue(DocumentFolder.objects.get().system)
        self.assertNotContains(self.page(self.manager, '/documents'), '건 첨부')
        self.assertEqual(self.page(self.manager, '/api/v1/documents').json()['items'], [])
        # taken down by who added it, while the record takes files
        def put(person, data, expected):
            r = self.client.post(f'/api/v1/documents/{d.id}', data=data, content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex); self.assertEqual(r.status_code, expected, r.content.decode()[:200])
        self.client.force_login(self.employee.user)
        self.assertContains(self.client.get(f'/documents/{d.id}'), '문서 정보 수정')
        put(self.employee, {'status': 'ARCHIVED', 'expected_version': Document.objects.get().row_version}, 200)
        self.assertNotContains(self.page(self.employee, f'/portal/incidents/{t.id}'), 'a.txt')
        Ticket.objects.filter(id=t.id).update(status='CLOSED')
        self.client.force_login(self.employee.user)
        put(self.employee, {'status': 'ACTIVE', 'expected_version': Document.objects.get().row_version}, 403)

    def test_work_orders_and_knowledge(self):
        c = self.change('SCHEDULED')
        w = ChangeWorkOrder.objects.create(organization=self.org, number='WO-1', change=c, title='x', instructions='x', group=self.group, assignee=self.agent, created_by=self.manager)
        self.attach(self.agent, 'WORK_ORDER', w)
        self.assertContains(self.page(self.agent, f'/work/change-tasks/{w.id}'), 'a.txt')
        ChangeWorkOrder.objects.filter(id=w.id).update(status='DONE', result='끝', actual_start=timezone.now(), actual_end=timezone.now())
        self.attach(self.agent, 'WORK_ORDER', w, expected=409)
        self.standard('KNOWLEDGE')
        a = KnowledgeArticle.objects.create(organization=self.org, number='KB-1', title='x', resolution='x', created_by=self.agent, edited_by=self.agent)
        self.attach(self.agent, 'KNOWLEDGE', a)
        KnowledgeArticle.objects.filter(id=a.id).update(status='PUBLISHED', published_at=timezone.now())
        self.attach(self.agent, 'KNOWLEDGE', a, expected=409)
        self.assertContains(self.page(self.agent, f'/knowledge/{a.id}'), 'a.txt')

    def test_registration_forms_offer_files(self):
        for url in ('/portal/incidents/new', '/work/problems/new', '/work/changes/new', '/knowledge/new'):
            self.assertContains(self.page(self.manager, url), 'data-register-files', msg_prefix=url)
        self.assertNotContains(self.page(self.manager, '/work/releases/new'), 'data-register-files')
