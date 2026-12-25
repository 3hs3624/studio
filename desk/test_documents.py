"""PR-6f (ADR-029): web document box, versions, viewer and links."""
import hashlib
import json
import uuid

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from . import documents as docs
from .models import DocumentVersion, Ticket
from .tests import Fixtures

PDF = b'%PDF-1.7\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF'
PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 32


@override_settings(SECURE_SSL_REDIRECT=False)
class DocumentTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get': r = self.client.get(path)
        else: r = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json() if 'json' in r.get('Content-Type', '') else r

    def folder(self, name='운영 매뉴얼', **extra):
        return self.call(self.manager, '/api/v1/document-folders', {'name': name, 'expected_version': 0, **extra}, 201)

    def upload(self, person, doc, name, content, key=None, expected=201, note='초안'):
        self.client.force_login(person.user)
        r = self.client.post(f'/api/v1/documents/{doc["id"]}/versions', {'file': SimpleUploadedFile(name, content, content_type='text/html'), 'note': note},
                             HTTP_IDEMPOTENCY_KEY=key or uuid.uuid4().hex)
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def test_folders_documents_versions_and_viewer(self):
        self.call(self.agent, '/api/v1/document-folders', {'name': 'x', 'expected_version': 0}, 403)
        shared = self.folder()
        restricted = self.folder('보안 점검', group_id=str(self.other_group.id))
        self.call(self.employee, '/api/v1/documents', {'folder_id': shared['id'], 'title': 'x'}, 403)
        self.call(self.agent, '/api/v1/documents', {'folder_id': restricted['id'], 'title': 'x'}, 422)  # not their group
        doc = self.call(self.agent, '/api/v1/documents', {'folder_id': shared['id'], 'title': 'DB 백업 절차', 'description': '야간 백업'}, 201)
        v1 = self.upload(self.agent, doc, '절차.pdf', PDF)
        self.assertEqual((v1['number'], v1['content_type'], v1['sha256']), (1, 'application/pdf', hashlib.sha256(PDF).hexdigest()))
        key = 'k' * 100  # longest accepted key still fits the stored per-person scope
        v2 = self.upload(self.agent, doc, 'page.html', b'<script>alert(1)</script>', key=key)
        self.assertEqual(v2['content_type'], 'application/octet-stream')  # client type and HTML never trusted
        self.assertEqual(self.upload(self.agent, doc, 'page.html', b'other', key=key, expected=200)['id'], v2['id'])  # idempotent
        self.upload(self.agent, doc, 'big.pdf', b'%PDF' + b'0' * (10 * 1024 * 1024 + 1), expected=413)
        detail = self.call(self.agent, f'/api/v1/documents/{doc["id"]}', method='get')
        self.assertEqual([v['number'] for v in detail['versions']], [2, 1]); self.assertEqual(detail['current']['number'], 2)
        # content: PDF inline without sandbox, HTML download-only and sandboxed
        r = self.call(self.agent, v1['url'], method='get')
        self.assertEqual((r['Content-Type'], r['X-Content-Type-Options']), ('application/pdf', 'nosniff'))
        self.assertTrue(r['Content-Disposition'].startswith('inline')); self.assertEqual(r.content, PDF)
        self.assertIn("default-src 'none'", r['Content-Security-Policy'])
        r = self.call(self.agent, v2['url'], method='get')
        self.assertEqual(r['Content-Type'], 'application/octet-stream'); self.assertTrue(r['Content-Disposition'].startswith('attachment'))
        self.assertTrue(r['Content-Security-Policy'].startswith('sandbox'))
        # text versions are shown escaped in the page
        self.upload(self.agent, doc, 'notes.txt', '점검 결과 <b>정상</b>'.encode())
        page = self.call(self.agent, f'/documents/{doc["id"]}', method='get')
        self.assertContains(page, '점검 결과 &lt;b&gt;정상&lt;/b&gt;')
        # other group agent cannot see a restricted folder's documents; employees see only portal folders
        secret = self.call(self.other_agent, '/api/v1/documents', {'folder_id': restricted['id'], 'title': '점검표'}, 201)
        self.call(self.agent, f'/api/v1/documents/{secret["id"]}', expected=404, method='get')
        self.call(self.employee, f'/api/v1/documents/{doc["id"]}', expected=404, method='get')
        folder = self.call(self.manager, f'/api/v1/document-folders/{shared["id"]}', {'name': shared['name'], 'portal': True, 'expected_version': shared['version']})
        self.assertTrue(folder['portal'])
        self.assertEqual(self.call(self.employee, f'/api/v1/documents/{doc["id"]}', method='get')['can_write'], False)
        self.upload(self.employee, doc, 'x.txt', b'x', expected=403)
        self.assertContains(self.call(self.employee, '/documents', method='get'), 'DB 백업 절차')
        # versions are append-only
        with self.assertRaises(IntegrityError), transaction.atomic():
            DocumentVersion.objects.filter(id=v1['id']).update(note='changed')

    def test_links_follow_object_visibility_and_archive(self):
        shared = self.folder()
        doc = self.call(self.agent, '/api/v1/documents', {'folder_id': shared['id'], 'title': '장애 보고서'}, 201)
        self.upload(self.agent, doc, 'r.png', PNG)
        incident = self.call(self.employee, '/api/v1/incidents', {'title': '메일 장애', 'description': 'x', 'impact': 2, 'urgency': 2}, 201)
        self.call(self.manager, f'/api/v1/documents/{doc["id"]}/links', {'kind': 'INCIDENT', 'object_id': str(uuid.uuid4())}, 404)
        linked = self.call(self.manager, f'/api/v1/documents/{doc["id"]}/links', {'kind': 'INCIDENT', 'object_id': incident['id']})
        self.assertEqual([l['kind'] for l in linked['links']], ['INCIDENT'])
        self.call(self.agent, f'/api/v1/documents/{doc["id"]}/links', {'kind': 'CI', 'object_id': str(self.ci.id)})
        self.assertIn(f'/cis/{self.ci.id}', [l['url'] for l in self.call(self.agent, f'/api/v1/documents/{doc["id"]}', method='get')['links']])
        self.assertContains(self.call(self.agent, f'/cis/{self.ci.id}', method='get'), '장애 보고서')
        page = self.call(self.manager, f'/work/incidents/{incident["id"]}', method='get')
        self.assertContains(page, '관련 문서'); self.assertContains(page, '장애 보고서')
        # a reader who cannot see the incident does not see the link either
        self.call(self.other_agent, f'/api/v1/incidents/{incident["id"]}', expected=404, method='get')
        self.assertEqual(self.call(self.other_agent, f'/api/v1/documents/{doc["id"]}', method='get')['links'], [])
        # archived documents leave lists and object screens but stay readable by id
        current = self.call(self.agent, f'/api/v1/documents/{doc["id"]}', method='get')
        self.call(self.agent, f'/api/v1/documents/{doc["id"]}', {'status': 'ARCHIVED', 'expected_version': current['version']})
        self.assertNotContains(self.call(self.manager, f'/work/incidents/{incident["id"]}', method='get'), '장애 보고서')
        self.assertEqual(self.call(self.agent, '/api/v1/documents', method='get')['items'], [])
        self.upload(self.agent, doc, 'r2.png', PNG, expected=409)
        unlinked = self.call(self.agent, f'/api/v1/documents/{doc["id"]}/links', {'kind': 'CI', 'object_id': str(self.ci.id), 'remove': True})
        self.assertEqual(unlinked['links'], [])  # the agent cannot see the incident, so its link is not shown to them
        self.assertEqual(docs.detect('a.txt', b'\xea\xb0'), 'text/plain')  # multi-byte cut at the sniff boundary
        self.assertEqual(docs.detect('a.svg', b'<svg>'), 'application/octet-stream')
