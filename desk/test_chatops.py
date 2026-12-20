"""Two-way ChatOps with Slack and Teams (COL-01, ADR-052)."""
import base64
import json
import re
import time
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from urllib.parse import urlencode

from django.test import TestCase, override_settings

from . import chatops as cx, services as s
from .models import ChatAccountLink, ChatEvent, ChatOpsConnector, Comment, ExternalSystem, ExternalSystemEndpoint, Ticket
from .tests import Fixtures

SLACK_SECRET = 'slack-signing-secret-0123456789'
TEAMS_SECRET = base64.b64encode(b'teams-outgoing-webhook-token-32b').decode()


@override_settings(SECURE_SSL_REDIRECT=False, STUDIO_BASE_URL='https://itsm.example.test')
class ChatOpsTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def api(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get': r = self.client.get(path)
        else: r = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def setUp(self):
        self.slack = self.api(self.admin, '/api/v1/chatops/connectors', {'kind': 'SLACK', 'name': '운영 Slack', 'secret': SLACK_SECRET, 'active': True, 'expected_version': 0})
        self.teams = self.api(self.admin, '/api/v1/chatops/connectors', {'kind': 'TEAMS', 'name': '운영 Teams', 'secret': TEAMS_SECRET, 'active': True, 'expected_version': 0})
        self.client.logout()

    def slack_cmd(self, text, user='U100', event=None, secret=SLACK_SECRET, stamp=None, expected=200):
        body = urlencode({'user_id': user, 'text': text, 'trigger_id': event or uuid.uuid4().hex, 'command': '/itsm'}).encode()
        stamp = stamp or str(int(time.time()))
        self.client.logout()
        r = self.client.post(f'/api/chatops/{self.slack["id"]}', data=body, content_type='application/x-www-form-urlencoded',
                             HTTP_X_SLACK_REQUEST_TIMESTAMP=stamp, HTTP_X_SLACK_SIGNATURE=cx.slack_signature(secret, stamp, body))
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def teams_cmd(self, text, user='aad-1', event=None, secret=TEAMS_SECRET, at=None, expected=200):
        at = at or datetime.now(dt_timezone.utc)
        body = json.dumps({'type': 'message', 'id': event or uuid.uuid4().hex, 'timestamp': at.isoformat().replace('+00:00', 'Z'),
                           'from': {'id': '29:x', 'aadObjectId': user}, 'text': f'<at>ITSM</at> {text}'}).encode()
        self.client.logout()
        r = self.client.post(f'/api/chatops/{self.teams["id"]}', data=body, content_type='application/json', HTTP_AUTHORIZATION=cx.teams_signature(secret, body))
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def incident(self, title='메일 서버 응답 지연', group=None):
        t, _ = s.execute(self.employee, 'create', {'title': title, 'description': '본문', 'impact': 2, 'urgency': 2}, uuid.uuid4().hex, uuid.uuid4())
        t, _ = s.execute(self.manager, 'itsm_assign', {'object': 'INCIDENT', 'group_id': str((group or self.group).id), 'expected_version': t['version']},
                         uuid.uuid4().hex, uuid.uuid4(), t['id'])
        return Ticket.objects.get(id=t['id'])

    def link(self, person, kind='slack', user=None):
        code = cx.issue_code(person)
        if kind == 'slack': return self.slack_cmd(f'link {code}', user=user or 'U100')
        return self.teams_cmd(f'link {code.lower()}', user=user or 'aad-1')

    def test_signature_age_and_unknown_connector_are_refused(self):
        self.slack_cmd('help', secret='wrong-secret-wrong-secret-0000', expected=401)
        self.slack_cmd('help', stamp=str(int(time.time()) - 600), expected=401)
        self.teams_cmd('help', secret=base64.b64encode(b'another-token-another-token-0000').decode(), expected=401)
        self.teams_cmd('help', at=datetime.now(dt_timezone.utc) - timedelta(minutes=10), expected=401)
        self.assertEqual(self.client.post(f'/api/chatops/{uuid.uuid4()}', data=b'x', content_type='text/plain').status_code, 401)
        self.assertIn('명령:', self.slack_cmd('help')['text'])
        self.assertEqual(ChatEvent.objects.count(), 1)

    def test_link_and_work_from_slack(self):
        self.assertIn('연결된 계정이 없습니다', self.slack_cmd('mine')['text'])
        self.assertIn('연결했습니다', self.link(self.agent)['text'])
        link = ChatAccountLink.objects.get(active=True)
        self.assertEqual((link.person_id, link.external_user), (self.agent.id, 'U100'))
        t = self.incident()
        out = self.slack_cmd(f'show {t.number.lower()}')
        self.assertEqual(out['response_type'], 'ephemeral')
        self.assertIn('메일 서버 응답 지연', out['text'])  # ephemeral: only the caller sees the title
        self.assertIn(f'https://itsm.example.test/work/incidents/{t.id}', out['text'])
        hidden = self.incident('다른 그룹 장애', self.other_group)
        self.assertIn('찾을 수 없습니다', self.slack_cmd(f'show {hidden.number}')['text'])
        # take: assigned as the linked person; a re-delivered event changes nothing more
        first = self.slack_cmd(f'take {t.number}', event='evt-take-1')
        self.assertIn('담당으로 접수했습니다', first['text'])
        t.refresh_from_db()
        self.assertEqual(t.assignee_id, self.agent.id)
        again = self.slack_cmd(f'take {t.number}', event='evt-take-1')
        self.assertTrue(again['duplicate'])
        self.assertEqual(again['text'], first['text'])
        self.assertIn(t.number, self.slack_cmd('mine')['text'])
        self.slack_cmd(f'comment {t.number} 메일 큐 재기동 중입니다')
        c = Comment.objects.filter(ticket=t, author=self.agent).latest('created_at')
        self.assertEqual(c.visibility, 'INTERNAL')
        self.assertIn('[메신저]', c.body)
        self.assertIn('모르는 명령', self.slack_cmd('delete everything')['text'])
        refused = ChatEvent.objects.get(command='delete')
        self.assertEqual((refused.status, refused.error_code, refused.person_id), ('REFUSED', 'INVALID_COMMAND', None))
        self.assertIn('해제했습니다', self.slack_cmd('unlink')['text'])
        self.assertIn('연결된 계정이 없습니다', self.slack_cmd('mine')['text'])

    def test_codes_are_single_use_and_people_cannot_act_beyond_rights(self):
        code = cx.issue_code(self.employee)
        self.assertIn('연결했습니다', self.slack_cmd(f'link {code}', user='U200')['text'])
        self.assertIn('만료', self.slack_cmd(f'link {code}', user='U201')['text'])
        t = self.incident()
        # the requester sees their own incident but may not take it or write internal comments
        self.assertIn(t.number, self.slack_cmd(f'show {t.number}', user='U200')['text'])
        self.assertNotIn('접수했습니다', self.slack_cmd(f'take {t.number}', user='U200')['text'])
        self.assertIn('권한', self.slack_cmd(f'comment {t.number} 내부 메모', user='U200')['text'])
        self.assertIsNone(Ticket.objects.get(id=t.id).assignee_id)
        # a new code makes the older one unusable
        old = cx.issue_code(self.peer); cx.issue_code(self.peer)
        self.assertIn('만료', self.slack_cmd(f'link {old}', user='U300')['text'])

    def test_teams_reply_is_shared_and_deactivated_people_are_unlinked(self):
        self.link(self.agent, 'teams')
        t = self.incident()
        out = self.teams_cmd(f'show {t.number}')
        self.assertEqual(out['type'], 'message')
        self.assertIn(t.number, out['text'])
        self.assertNotIn('메일 서버 응답 지연', out['text'])  # posted in the channel: no title
        self.agent.active = False
        self.agent.save(update_fields=['active'])
        self.assertIn('연결을 해제했습니다', self.teams_cmd('mine')['text'])
        link = ChatAccountLink.objects.get(person=self.agent)
        self.assertEqual((link.active, link.revoked_reason), (False, 'PERSON_INACTIVE'))

    def test_connector_admin_links_and_external_system_switch(self):
        self.api(self.agent, '/api/v1/chatops/connectors', method='get', expected=403)
        self.api(self.agent, '/api/v1/chatops/connectors', {'kind': 'SLACK', 'name': 'x', 'secret': SLACK_SECRET, 'active': True, 'expected_version': 0}, 403)
        items = self.api(self.admin, '/api/v1/chatops/connectors', method='get')['items']
        self.assertEqual([i['kind'] for i in items], ['SLACK', 'TEAMS'])
        self.assertNotIn(SLACK_SECRET, json.dumps(items))
        self.assertFalse(any('secret' in i for i in items))
        self.api(self.admin, '/api/v1/chatops/connectors', {'kind': 'SLACK', 'name': 'dup', 'secret': SLACK_SECRET, 'active': True, 'expected_version': 0}, 409)
        self.api(self.admin, f'/api/v1/chatops/connectors/{self.teams["id"]}', {'name': 'Teams', 'secret': 'not base64 !!!!!!!!', 'active': True, 'expected_version': 1}, 422)
        self.link(self.agent)
        self.link(self.manager, user='U900')
        mine = self.api(self.agent, '/api/v1/chatops/links', method='get')['items']
        self.assertEqual([x['person']['id'] for x in mine], [str(self.agent.id)])
        self.assertEqual(len(self.api(self.admin, '/api/v1/chatops/links', method='get')['items']), 2)
        other = ChatAccountLink.objects.get(person=self.manager)
        self.api(self.agent, f'/api/v1/chatops/links/{other.id}/revoke', expected=404)
        self.api(self.admin, f'/api/v1/chatops/links/{other.id}/revoke')
        self.assertEqual(ChatAccountLink.objects.get(id=other.id).revoked_reason, 'ADMIN_REVOKED')
        # switching the connector off, or suspending the external system it is bound to, refuses commands
        x = ExternalSystem.objects.create(organization=self.org, code='SLACK', name='Slack', active=False, updated_by=self.admin)
        ExternalSystemEndpoint.objects.create(organization=self.org, system=x, kind='CHATOPS', endpoint_id=self.slack['id'])
        self.slack_cmd('help', expected=403)
        ExternalSystemEndpoint.objects.all().delete()
        self.api(self.admin, f'/api/v1/chatops/connectors/{self.slack["id"]}', {'name': '운영 Slack', 'active': False, 'expected_version': 1})
        self.slack_cmd('help', expected=401)

    def test_account_page_creates_code_and_unlinks(self):
        self.client.force_login(self.agent.user)
        page = self.client.post('/account/security', {'action': 'chat_code', 'current_password': 'test-only-password'}).content.decode()
        self.assertIn('메신저 연결 코드를 만들었습니다', page)
        code = re.search(r'연결 코드: <code>([A-Z0-9]{8})</code>', page).group(1)
        self.assertIn('연결했습니다', self.slack_cmd(f'link {code}')['text'])
        link = ChatAccountLink.objects.get(active=True)
        self.client.force_login(self.agent.user)
        page = self.client.post('/account/security', {'action': 'chat_unlink', 'link_id': str(link.id), 'current_password': 'wrong'}).content.decode()
        self.assertTrue(ChatAccountLink.objects.get(id=link.id).active)
        self.client.post('/account/security', {'action': 'chat_unlink', 'link_id': str(link.id), 'current_password': 'test-only-password'})
        self.assertFalse(ChatAccountLink.objects.get(id=link.id).active)
