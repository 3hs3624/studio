"""Detail statuses (user synonyms) of SYSTEM objects (engine R3, ADR-057)."""
import json
import uuid
from django.test import TestCase, override_settings
from .tests import Fixtures
from .models import RecordStatusDetail, AuditEvent, Ticket
from . import status_detail


@override_settings(SECURE_SSL_REDIRECT=False)
class StatusDetailTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def write(self, p, path, data, status=200, key=None):
        self.client.force_login(p.user)
        response = self.client.post(path, data=json.dumps(data), content_type='application/json', HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(response.status_code, status, response.content.decode()[:500])
        return response.json()

    def get(self, p, url, status=200):
        self.client.force_login(p.user)
        response = self.client.get(url)
        self.assertEqual(response.status_code, status, response.content.decode()[:300])
        return response

    def synonym(self, value, internal='PENDING', label=None, status=200, key='INCIDENT', active=True):
        return self.write(self.admin, f'/api/v1/metadata/objects/{key}/synonyms/{value}',
                          dict(internal_value=internal, label=label or value, active=active, reason='세부 상태'), status)

    def in_progress(self):
        t = self.write(self.employee, '/api/v1/incidents', {'title': '접속 장애', 'description': '연결 안 됨', 'impact': 3, 'urgency': 2}, 201)
        t = self.write(self.manager, f"/api/v1/incidents/{t['id']}/assign", {'group_id': str(self.group.id), 'assignee_id': str(self.agent.id), 'expected_version': t['version']})
        return self.write(self.agent, f"/api/v1/incidents/{t['id']}/transitions", {'action': 'START', 'expected_version': t['version']})

    def act(self, t, action, status=200, **data):
        return self.write(self.agent, f"/api/v1/incidents/{t['id']}/transitions", dict(action=action, expected_version=t['version'], **data), status)

    def test_objects_and_status_domains_match(self):
        from .objects import STATUS_DETAIL_OBJECTS, fields
        from .metadata import STATUS_DOMAINS
        self.assertEqual(set(STATUS_DETAIL_OBJECTS), set(STATUS_DOMAINS))
        self.assertIn('status_detail', [f['key'] for f in fields(self.org, 'INCIDENT')])

    def test_synonym_values_are_validated(self):
        self.synonym('WAIT_CUSTOMER', label='고객 대기')
        self.assertEqual(self.synonym('PENDING', status=409)['error']['code'], 'INVALID_SYNONYM')  # product value
        self.assertEqual(self.synonym('bad', status=422)['error']['code'], 'INVALID_SYNONYM')
        self.assertEqual(self.synonym('WAIT_X', internal='NOPE', status=422)['error']['code'], 'INVALID_SYNONYM')
        self.assertEqual(self.synonym('WAIT_X', key='CONTRACT', status=409)['error']['code'], 'UNSUPPORTED_OBJECT')
        self.assertEqual(self.write(self.agent, '/api/v1/metadata/objects/INCIDENT/synonyms/WAIT_Y',
                                    dict(internal_value='PENDING', label='x', active=True, reason='x'), 403)['error']['code'], 'MENU_FORBIDDEN')
        page = self.get(self.admin, '/console/objects/INCIDENT')
        self.assertContains(page, 'WAIT_CUSTOMER'); self.assertContains(page, 'data-synonyms')
        # the catalog sync keeps operator synonyms
        from .metadata import sync
        sync(self.org)
        self.assertEqual([v.value for v in status_detail.synonyms(self.org, 'INCIDENT')], ['WAIT_CUSTOMER'])

    def test_business_action_sets_detail_and_it_follows_the_status(self):
        self.synonym('WAIT_CUSTOMER', label='고객 대기'); self.synonym('WAIT_VENDOR', label='공급사 대기')
        t = self.in_progress()
        page = self.get(self.agent, f"/work/incidents/{t['id']}")
        wait = next(a for a in page.context['actions'] if a['action'] == 'WAIT')
        detail_input = next(f for f in wait['inputs'] if f['key'] == 'status_detail')
        self.assertEqual([o['value'] for o in detail_input['options']], ['WAIT_CUSTOMER', 'WAIT_VENDOR'])
        self.assertNotIn('status_detail', [f['key'] for a in page.context['actions'] if a['action'] == 'RESOLVE' for f in a['inputs']])
        # a detail value of another status is refused and nothing changes
        self.act(t, 'WAIT', 422, reason='대기', hold_reason='REQUESTER', resume_on='2099-12-31', status_detail='NOPE')
        self.assertEqual(Ticket.objects.get(id=t['id']).status, 'IN_PROGRESS')
        t = self.act(t, 'WAIT', reason='고객 회신 대기', hold_reason='REQUESTER', resume_on='2099-12-31', status_detail='WAIT_CUSTOMER')
        ticket = Ticket.objects.get(id=t['id'])
        self.assertEqual((ticket.status, status_detail.value_of('INCIDENT', ticket)), ('PENDING', 'WAIT_CUSTOMER'))
        self.assertTrue(AuditEvent.objects.filter(action='STATUS_DETAIL_CHANGED', entity_id=ticket.id).exists())
        page = self.get(self.agent, f"/work/incidents/{t['id']}")
        self.assertEqual(page.context['heading']['detail_label'], '고객 대기')
        self.assertContains(page, 'data-status-detail')
        from .objects import values
        self.assertEqual(values(self.org, 'INCIDENT', ticket)['status_detail'], 'WAIT_CUSTOMER')
        # moving on with a business action ends the detail status
        t = self.write(self.manager, f"/api/v1/incidents/{t['id']}/transitions", dict(action='RESUME', expected_version=t['version']))
        ticket.refresh_from_db()
        self.assertIsNone(status_detail.value_of('INCIDENT', ticket))
        self.assertIsNone(self.get(self.agent, f"/work/incidents/{t['id']}").context['heading']['detail_label'])

    def test_detail_transitions_move_within_one_status(self):
        self.synonym('WAIT_CUSTOMER'); self.synonym('WAIT_VENDOR'); self.synonym('WORKING', internal='IN_PROGRESS')
        def transition(action, payload, status=200, version=0):
            return self.write(self.admin, f'/api/v1/metadata/objects/INCIDENT/transitions/{action}',
                              dict(dict(label=action, label_override='', roles=[], condition=None, active=True, expected_version=version, reason='세부 전이'), **payload), status)
        self.assertEqual(transition('BAD_MOVE', dict(from_values=['IN_PROGRESS'], to_value='WAIT_VENDOR'), 422)['error']['code'], 'INVALID_TRANSITION')
        self.assertEqual(transition('BAD_MOVE', dict(from_values=['WAIT_CUSTOMER'], to_value='PENDING'), 422)['error']['code'], 'INVALID_TRANSITION')
        transition('TO_VENDOR', dict(from_values=['PENDING', 'WAIT_CUSTOMER'], to_value='WAIT_VENDOR', roles=['SERVICE_MANAGER']))
        # the business guard ignores detail transitions, even with role limits
        t = self.in_progress()
        t = self.act(t, 'WAIT', reason='대기', hold_reason='REQUESTER', resume_on='2099-12-31', status_detail='WAIT_CUSTOMER')
        url = f"/api/v1/objects/INCIDENT/{t['id']}/transitions"
        self.assertEqual(self.write(self.agent, url, dict(action='TO_VENDOR'), 403)['error']['code'], 'TRANSITION_FORBIDDEN')
        page = self.get(self.manager, f"/work/incidents/{t['id']}")
        command = next(c for c in page.context['commands'] if c['key'] == 'status_detail')
        self.assertEqual([o['value'] for o in command['inputs'][0]['options']], ['TO_VENDOR'])
        self.assertNotIn('status_detail', [c['key'] for c in self.get(self.agent, f"/work/incidents/{t['id']}").context['commands']])
        result = self.write(self.manager, url, dict(action='TO_VENDOR'))
        self.assertEqual((result['status'], result['status_detail']), ('PENDING', 'WAIT_VENDOR'))
        self.assertEqual(self.write(self.manager, url, dict(action='TO_VENDOR'), 409)['error']['code'], 'TRANSITION_NOT_ALLOWED')
        # conditions can use the detail status
        from .object_security import _holds
        ticket = Ticket.objects.get(id=t['id'])
        self.assertTrue(_holds({'field': 'status_detail', 'op': 'eq', 'value': 'WAIT_VENDOR'}, self.org, 'INCIDENT', ticket))
        # a synonym in use keeps its internal status
        self.assertEqual(self.synonym('WAIT_VENDOR', internal='IN_PROGRESS', status=409)['error']['code'], 'SYNONYM_IN_USE')
        # a deactivated synonym no longer applies
        self.synonym('WAIT_VENDOR', active=False)
        self.assertIsNone(status_detail.value_of('INCIDENT', ticket))

    def test_packages_carry_synonyms_and_detail_transitions(self):
        self.synonym('WAIT_CUSTOMER', label='고객 대기')
        self.write(self.admin, '/api/v1/metadata/objects/INCIDENT/transitions/TO_CUSTOMER',
                   dict(label='고객 대기로', label_override='', roles=[], condition=None, active=True, expected_version=0, reason='x',
                        from_values=['PENDING'], to_value='WAIT_CUSTOMER'))
        from .packages import components, ORDER
        rows = {(r[0], r[1]): r[3] for r in components(self.org)}
        self.assertEqual(rows[('synonym', 'INCIDENT.WAIT_CUSTOMER')], dict(internal_value='PENDING', label='고객 대기', active=True))
        self.assertEqual(rows[('transition', 'INCIDENT.TO_CUSTOMER')]['to_value'], 'WAIT_CUSTOMER')
        self.assertLess(ORDER.index('synonym'), ORDER.index('transition'))
