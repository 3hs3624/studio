"""Current-user conditions, own-record row restrictions and field defaults (K1, ADR-043)."""
import json
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .test_objects import NoCodeHelpers
from .models import Department, EntityRecord, MetaApp
from . import conditions, condition_query, objects


@override_settings(SECURE_SSL_REDIRECT=False)
class CurrentUserConditionTests(NoCodeHelpers, Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def entity(self, fields, code='ACCESS_ASK'):
        self.client.force_login(self.admin.user)
        post = lambda path, data: self.client.post('/api/v1/admin/entities' + path, json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        draft = post('', dict(code=code, name='신청', fields=fields, expected_version=0, reason='초안'))
        if draft.status_code != 201: return draft
        return post('/' + draft.json()['id'] + '/publish', dict(expected_version=1, reason='게시'))

    def access_app(self):
        self.ok(self.post(self.admin, '/api/v1/metadata/standard-packages/install', dict(code='ACCESS_REQUEST_APP', expected_version=0, reason='설치')))

    def request(self, actor, system):
        return self.ok(self.post(actor, '/api/v1/apps/ACCESS_REQ/records', dict(values=dict(
            target_system=system, account='a', access_level='READ', justification='업무', valid_until='2030-01-01',
            approver=str(self.manager.id), state='REQUESTED'))), 201)

    def total(self, actor):
        self.client.force_login(actor.user)
        return self.client.get('/api/v1/apps/ACCESS_REQ/records').json()['total']

    def test_validation(self):
        fields = objects.fields(self.org, 'INCIDENT')
        ok = conditions.validate({'field': 'assignee', 'op': 'eq', 'value_context': 'ME'}, fields, self.admin)
        self.assertEqual(ok, {'field': 'assignee', 'op': 'eq', 'value_context': 'ME'})
        for bad in ({'field': 'title', 'op': 'eq', 'value_context': 'ME'},               # not a person field
                    {'field': 'assignee', 'op': 'in', 'value_context': 'ME'},            # ME takes eq/ne
                    {'field': 'assignee', 'op': 'eq', 'value_context': 'MY_DEPARTMENT'}, # list contexts take in/not_in
                    {'field': 'assignee', 'op': 'eq', 'value_context': 'YOU'},
                    {'field': 'assignee', 'op': 'eq', 'value_context': 'ME', 'value': 'x'}):
            with self.assertRaises(conditions.s.BusinessError): conditions.validate(bad, fields, self.admin)

    def test_binding(self):
        dept = Department.objects.create(organization=self.org, code='OPS', name='운영')
        for p in (self.agent, self.employee): p.department = dept; p.save(update_fields=['department'])
        mine = {'field': 'assignee', 'op': 'eq', 'value_context': 'ME'}
        team = {'field': 'assignee', 'op': 'in', 'value_context': 'MY_GROUP_MEMBERS'}
        dept_expr = {'field': 'assignee', 'op': 'in', 'value_context': 'MY_DEPARTMENT'}
        self.assertTrue(conditions.evaluate(conditions.bind(mine, self.agent), {'assignee': str(self.agent.id)}))
        self.assertFalse(conditions.evaluate(conditions.bind(mine, self.manager), {'assignee': str(self.agent.id)}))
        # agent and manager share a work group; other_agent does not
        self.assertTrue(conditions.evaluate(conditions.bind(team, self.manager), {'assignee': str(self.agent.id)}))
        self.assertFalse(conditions.evaluate(conditions.bind(team, self.manager), {'assignee': str(self.other_agent.id)}))
        self.assertTrue(conditions.evaluate(conditions.bind(dept_expr, self.employee), {'assignee': str(self.agent.id)}))
        self.assertFalse(conditions.evaluate(conditions.bind(dept_expr, self.employee), {'assignee': str(self.manager.id)}))
        self.assertFalse(conditions.evaluate(conditions.bind(dept_expr, self.manager), {'assignee': str(self.agent.id)}))  # no department: only self
        # Unbound (no person: escalations, publishing) never matches, in Python and in the database alike.
        self.assertFalse(conditions.evaluate(mine, {'assignee': str(self.agent.id)}))
        self.assertFalse(conditions.evaluate(conditions.bind(mine, None), {'assignee': str(self.agent.id)}))
        fields = objects.fields(self.org, 'INCIDENT')
        q, exact = condition_query.translate(self.org, 'INCIDENT', conditions.bind({'not': mine}, None), fields)
        self.assertTrue(exact)
        q, exact = condition_query.translate(self.org, 'INCIDENT', conditions.bind(mine, self.agent), fields)
        self.assertTrue(exact)
        self.assertEqual(conditions.bind({'all': [{'ref': 'X', 'snapshot': mine}]}, self.agent)['all'][0]['snapshot']['value'], str(self.agent.id))

    def test_own_records_row_restriction(self):
        self.access_app()
        self.request(self.agent, 'ERP'); self.request(self.manager, 'HR')
        self.assertEqual((self.total(self.agent), self.total(self.manager), self.total(self.admin)), (2, 2, 2))
        # Operators see only what they asked for; the org admin (no AGENT role) still sees everything.
        self.ok(self.post(self.admin, '/api/v1/object-config/ENT_ACCESS_REQUEST/restriction', dict(
            code='OWN_ACCESS', kind='ROW', roles=['AGENT'], active=True, expected_version=0, reason='본인 건',
            condition={'field': 'created_by', 'op': 'ne', 'value_context': 'ME'})))
        self.assertEqual((self.total(self.agent), self.total(self.manager), self.total(self.admin)), (1, 1, 2))
        other = EntityRecord.objects.get(values__target_system='HR')
        self.client.force_login(self.agent.user)
        self.assertEqual(self.client.get(f'/api/v1/apps/ACCESS_REQ/records/{other.id}').status_code, 404)

    def test_list_condition_binds_reader(self):
        self.access_app()
        self.request(self.agent, 'ERP'); self.request(self.manager, 'HR')
        self.ok(self.post(self.admin, '/api/v1/object-config/ENT_ACCESS_REQUEST/list', dict(
            code='MINE', name='내 신청', columns=['target_system', 'state'], sort_key='created_at', sort_desc=True, page_size=25, active=True,
            condition={'field': 'created_by', 'op': 'eq', 'value_context': 'ME'}, expected_version=0, reason='목록')))
        for actor, system in ((self.agent, 'ERP'), (self.manager, 'HR')):
            self.client.force_login(actor.user)
            body = self.client.get('/api/v1/objects/ENT_ACCESS_REQUEST/lists/MINE').json()
            self.assertEqual(body['total'], 1, body)
            self.assertIn(system, json.dumps(body['rows'], ensure_ascii=False))

    def test_field_defaults(self):
        bad = self.entity([{'key': 'state', 'label': '상태', 'type': 'choice', 'required': True, 'options': ['NEW', 'DONE'], 'default': 'LOST'}], 'BAD_DEFAULT')
        self.assertEqual(bad.status_code, 422, bad.content)
        published = self.entity([
            {'key': 'title', 'label': '제목', 'type': 'text', 'required': True},
            {'key': 'state', 'label': '상태', 'type': 'choice', 'required': True, 'options': ['NEW', 'DONE'], 'default': 'NEW'},
            {'key': 'requester', 'label': '신청자', 'type': 'person', 'required': True, 'default_function': 'CURRENT_USER'}])
        self.assertEqual(published.status_code, 201, published.content)
        self.ok(self.post(self.admin, '/api/v1/metadata/apps/ASK', dict(object='ENT_ACCESS_ASK', title='신청', roles=['AGENT'], expected_version=0, reason='앱')), 201)
        created = self.ok(self.post(self.agent, '/api/v1/apps/ASK/records', dict(values={'title': '권한'})), 201)
        record = EntityRecord.objects.get(id=created['id'])
        self.assertEqual((record.values['state'], record.values['requester']), ('NEW', str(self.agent.id)))
        # A later edit by someone else keeps the requester.
        self.ok(self.post(self.manager, f"/api/v1/apps/ASK/records/{record.id}", dict(values={'state': 'DONE'}, expected_version=record.row_version)))
        record.refresh_from_db()
        self.assertEqual((record.values['state'], record.values['requester']), ('DONE', str(self.agent.id)))
        self.assertTrue(MetaApp.objects.filter(code='ASK').exists())
