"""Roadmap phase D: CMDB reconciliation, impact analysis and baselines (ADR-008)."""
import json
import uuid
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings

from .models import (AuditEvent, ChangeCI, CIBaseline, CIRelation, ConfigurationItem, Person, ReconciliationConflict,
                     RoleGrant, TicketResource)
from .tests import Fixtures
from . import cmdb


@override_settings(SECURE_SSL_REDIRECT=False)
class CmdbTests(Fixtures, TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.build_fixtures()
        user = get_user_model().objects.create_user(username='cmdb', password='test-only-password')
        cls.cfg = Person.objects.create(user=user, organization=cls.org, display_name='cfg')
        RoleGrant.objects.create(organization=cls.org, person=cls.cfg, role='CONFIGURATION_MANAGER')

    def call(self, person, path, data=None, expected=200, method='post'):
        self.client.force_login(person.user)
        if method == 'get': response = self.client.get(path)
        else: response = self.client.post(path, data=json.dumps(data or {}), content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, expected, response.content.decode())
        return response.json()

    def make_ticket(self):
        from .models import Ticket
        created = self.call(self.employee, '/api/v1/incidents', {'title': '장애', 'description': 'x', 'impact': 2, 'urgency': 2}, 201)
        return Ticket.objects.get(id=created['id'])

    def source(self, code, priority):
        return self.call(self.cfg, '/api/v1/cmdb/sources', dict(code=code, name=code, priority=priority, active=True, expected_version=0, reason='출처'))

    def reconcile(self, code, records, expected=200, **extra):
        return self.call(self.cfg, '/api/v1/cmdb/reconcile', dict(source=code, records=records, reason='수집', **extra), expected)

    def relate(self, source, target, type_='DEPENDS_ON', expected=201):
        return self.call(self.cfg, '/api/v1/cmdb/relations', dict(action='ADD', source_id=str(source.id), target_id=str(target.id), type=type_, reason='관계'), expected)

    def test_reconciliation_identifies_creates_and_respects_source_priority(self):
        self.source('SCCM', 10); self.source('AGENT', 50)
        self.call(self.agent, '/api/v1/cmdb/sources', dict(code='X', name='x', priority=1, active=True, expected_version=0, reason='x'), 403)
        records = [{'ci_no': 'SRV-01', 'serial_number': 'SN-1', 'name': '웹 서버', 'type': 'SERVER', 'attributes': {'os': 'Linux', 'ram_gb': 16}},
                   {'serial_number': 'SN-2', 'name': 'DB 서버', 'type': 'SERVER', 'relations': [{'type': 'USES', 'target_ci_no': 'SRV-01'}]},
                   {'name': '식별 불가'}]
        dry = self.reconcile('AGENT', records, dry_run=True)
        self.assertEqual((dry['counts']['created'], dry['counts']['failed']), (2, 1))
        self.assertFalse(ConfigurationItem.objects.filter(ci_no='SRV-01').exists())
        result = self.reconcile('AGENT', records)
        self.assertEqual((result['counts']['created'], result['counts']['relations']), (2, 1))
        web = ConfigurationItem.objects.get(ci_no='SRV-01')
        self.assertEqual((web.source, web.attributes['os'], web.attribute_sources['os']), ('AGENT', 'Linux', 'AGENT'))
        db = ConfigurationItem.objects.get(serial_number='SN-2')
        self.assertTrue(CIRelation.objects.filter(source=db, target=web, type='USES', origin='AGENT').exists())
        # identified by serial number; higher-priority source overwrites, lower-priority source raises a conflict
        self.reconcile('SCCM', [{'serial_number': 'SN-1', 'attributes': {'os': 'Linux 9'}}])
        web.refresh_from_db()
        self.assertEqual((web.attributes['os'], web.attribute_sources['os']), ('Linux 9', 'SCCM'))
        again = self.reconcile('AGENT', [{'ci_no': 'SRV-01', 'attributes': {'os': 'Linux', 'ram_gb': 32}}])
        self.assertEqual((again['counts']['conflicts'], again['counts']['updated']), (1, 1))  # ram_gb still owned by AGENT
        web.refresh_from_db()
        self.assertEqual((web.attributes['os'], web.attributes['ram_gb']), ('Linux 9', 32))
        conflict = ReconciliationConflict.objects.get(kind='ATTRIBUTE')
        self.assertEqual((conflict.current_value, conflict.incoming_value), ('Linux 9', 'Linux'))
        self.assertEqual(self.reconcile('AGENT', [{'ci_no': 'SRV-01', 'attributes': {'os': 'Linux'}}])['counts']['conflicts'], 0)  # not raised twice
        # manual edits own the attribute with priority 0
        self.call(self.cfg, f'/api/v1/cmdb/cis/{web.id}', dict(attributes={'ram_gb': 64}, expected_version=web.row_version, reason='실사'))
        self.assertEqual(self.reconcile('SCCM', [{'ci_no': 'SRV-01', 'attributes': {'ram_gb': 8}}])['counts']['conflicts'], 1)
        web.refresh_from_db(); self.assertEqual(web.attributes['ram_gb'], 64)
        # reject keeps the value and suppresses the same value next time; accept applies it
        listing = self.call(self.cfg, '/api/v1/cmdb/conflicts', method='get')['items']
        self.assertEqual(len(listing), 2)
        os_conflict = next(x for x in listing if x['attribute'] == 'os')
        self.call(self.cfg, f"/api/v1/cmdb/conflicts/{os_conflict['id']}", dict(decision='REJECT', expected_version=os_conflict['version'], reason='SCCM 값이 정확'))
        self.assertEqual(self.reconcile('AGENT', [{'ci_no': 'SRV-01', 'attributes': {'os': 'Linux'}}])['counts']['conflicts'], 0)
        ram = next(x for x in listing if x['attribute'] == 'ram_gb')
        self.call(self.cfg, f"/api/v1/cmdb/conflicts/{ram['id']}", dict(decision='ACCEPT', expected_version=ram['version'], reason='증설 반영'))
        web.refresh_from_db(); self.assertEqual((web.attributes['ram_gb'], web.attribute_sources['ram_gb']), (8, 'SCCM'))
        self.assertTrue(AuditEvent.objects.filter(action='CMDB_CONFLICT_RESOLVED').exists())
        self.call(self.agent, '/api/v1/cmdb/reconcile', dict(source='SCCM', records=records, reason='x'), 403)

    def test_ambiguous_and_duplicate_conflicts_and_merge(self):
        self.source('AGENT', 50)
        a = ConfigurationItem.objects.create(organization=self.org, ci_no='A', name='앱', type='APP')
        b = ConfigurationItem.objects.create(organization=self.org, ci_no='B', name='앱', type='APP')
        result = self.reconcile('AGENT', [{'name': '앱', 'type': 'APP', 'attributes': {'version': '2'}}])
        self.assertEqual(result['counts']['conflicts'], 1)
        ambiguous = ReconciliationConflict.objects.get(kind='AMBIGUOUS')
        self.assertEqual(sorted(ambiguous.candidates), sorted([str(a.id), str(b.id)]))
        self.call(self.cfg, f'/api/v1/cmdb/conflicts/{ambiguous.id}', dict(decision='ACCEPT', ci_id=str(self.ci.id), expected_version=1, reason='x'), 422)
        self.call(self.cfg, f'/api/v1/cmdb/conflicts/{ambiguous.id}', dict(decision='ACCEPT', ci_id=str(b.id), expected_version=1, reason='B가 맞음'))
        b.refresh_from_db(); self.assertEqual(b.attributes, {'version': '2'})
        # same serial on two CIs -> duplicate conflict -> merge keeps links, relations and a tombstone
        a.serial_number = 'DUP'; a.save()
        ticket = self.make_ticket()
        TicketResource.objects.create(organization=self.org, ticket=ticket, ci=a)
        self.relate(a, self.ci)
        result = self.reconcile('AGENT', [{'ci_no': 'B', 'serial_number': 'DUP'}])
        self.assertEqual(result['counts']['conflicts'], 1)
        dup = ReconciliationConflict.objects.get(kind='DUPLICATE')
        self.call(self.cfg, f'/api/v1/cmdb/conflicts/{dup.id}', dict(decision='ACCEPT', survivor_id=str(b.id), expected_version=1, reason='중복 병합'))
        a.refresh_from_db()
        self.assertEqual((a.status, a.merged_into_id), ('MERGED', b.id))
        self.assertTrue(TicketResource.objects.filter(ticket=ticket, ci=b).exists())
        self.assertTrue(CIRelation.objects.filter(source=b, target=self.ci).exists())
        self.assertFalse(CIRelation.objects.filter(source=a).exists())
        # a merged CI resolves to its survivor during identification
        self.reconcile('AGENT', [{'ci_no': 'A', 'attributes': {'owner': 'ops'}}])
        b.refresh_from_db(); self.assertEqual(b.attributes['owner'], 'ops')
        self.call(self.cfg, f'/api/v1/cmdb/cis/{a.id}', dict(status='ACTIVE', expected_version=a.row_version, reason='x'), 409)
        with transaction.atomic(), self.assertRaises(IntegrityError):
            ConfigurationItem.objects.filter(id=b.id).update(status='MERGED')  # MERGED needs merged_into

    def test_impact_analysis_and_change_risk(self):
        db = ConfigurationItem.objects.create(organization=self.org, ci_no='DB', name='DB', type='DB')
        app = ConfigurationItem.objects.create(organization=self.org, ci_no='APP', name='APP', type='APP')
        web = ConfigurationItem.objects.create(organization=self.org, ci_no='WEB', name='WEB', type='WEB')
        lb = ConfigurationItem.objects.create(organization=self.org, ci_no='LB', name='LB', type='NET')
        self.relate(app, db); self.relate(web, app, 'RUNS_ON'); self.relate(lb, web, 'CONNECTS_TO')
        self.relate(db, web, expected=409)  # cycle
        self.relate(db, db, expected=422)
        self.relate(app, db, expected=409)  # duplicate
        TicketResource.objects.create(organization=self.org, ticket=self.make_ticket(), ci=web)
        impact = self.call(self.cfg, f'/api/v1/cmdb/cis/{db.id}/impact?direction=impacted&depth=4', method='get')
        self.assertEqual([(n['ci_no'], n['depth']) for n in impact['nodes']], [('APP', 1), ('WEB', 2), ('LB', 3)])
        self.assertEqual(next(n for n in impact['nodes'] if n['ci_no'] == 'WEB')['open_tickets'], 1)
        shallow = self.call(self.cfg, f'/api/v1/cmdb/cis/{db.id}/impact?depth=1', method='get')
        self.assertEqual([n['ci_no'] for n in shallow['nodes']], ['APP'])
        deps = self.call(self.cfg, f'/api/v1/cmdb/cis/{web.id}/impact?direction=dependencies', method='get')
        self.assertEqual({n['ci_no'] for n in deps['nodes']}, {'APP', 'DB', 'LB'})
        self.call(self.employee, f'/api/v1/cmdb/cis/{db.id}/impact', method='get', expected=403)
        self.call(self.cfg, f'/api/v1/cmdb/cis/{db.id}/impact?depth=9', method='get', expected=400)
        # change risk counts CIs that depend on the linked CIs
        self.assertEqual(cmdb.impacted_ids(self.org, [db.id]), {app.id, web.id, lb.id})
        from .change_control import risk, affected_count
        RoleGrant.objects.create(organization=self.org, person=self.agent, role='CHANGE_MANAGER')
        for i in range(2):
            leaf = ConfigurationItem.objects.create(organization=self.org, ci_no=f'L{i}', name='leaf', type='APP')
            self.relate(leaf, db)
        change = self.call(self.agent, '/api/v1/changes', {'title': 'DB 패치', 'description': 'x', 'group_id': str(self.group.id), 'ci_ids': [str(db.id)],
                                                           'impact': 2, 'likelihood': 2}, 201)
        self.assertEqual(change['risk'], 'HIGH')  # MEDIUM (2x2) raised: 1 linked + 5 dependent CIs
        self.assertEqual(risk(2, 2, 1), 'MEDIUM')
        detail = self.call(self.agent, f"/api/v1/changes/{change['id']}", method='get')
        self.assertEqual(detail['affected_cis'], 6)

    def test_baseline_compare_and_pages(self):
        web = ConfigurationItem.objects.create(organization=self.org, ci_no='WEB', name='WEB', type='WEB', attributes={'os': 'A'})
        first = self.call(self.cfg, '/api/v1/cmdb/baselines', dict(name='1차'), 201)
        self.call(self.agent, '/api/v1/cmdb/baselines', dict(name='x'), 403)
        self.call(self.cfg, f'/api/v1/cmdb/cis/{web.id}', dict(attributes={'os': 'B'}, status='INACTIVE', expected_version=1, reason='변경'))
        new = self.call(self.cfg, '/api/v1/cmdb/cis', dict(ci_no='NEW', name='신규', type='APP', reason='등록'), 201)
        self.call(self.cfg, '/api/v1/cmdb/cis', dict(ci_no='NEW', name='중복', type='APP', reason='등록'), 409)
        self.relate(ConfigurationItem.objects.get(id=new['id']), web)
        diff = self.call(self.cfg, f"/api/v1/cmdb/baselines/{first['id']}/compare", method='get')
        self.assertEqual(diff['counts'], {'added': 1, 'removed': 0, 'changed': 1, 'relations_added': 1, 'relations_removed': 0})
        changed = diff['changed'][0]
        self.assertEqual({c['field'] for c in changed['changes']}, {'status', 'attributes.os'})
        second = self.call(self.cfg, '/api/v1/cmdb/baselines', dict(name='2차'), 201)
        between = self.call(self.cfg, f"/api/v1/cmdb/baselines/{first['id']}/compare?with={second['id']}", method='get')
        self.assertEqual(between['counts']['added'], 1)
        self.assertEqual(CIBaseline.objects.get(id=first['id']).counts['cis'], 2)  # fixture CI + WEB
        self.client.force_login(self.cfg.user)
        for path in ('/work/cmdb', f'/work/cmdb/cis/{web.id}', f"/work/cmdb/baselines/{first['id']}", f"/work/cmdb/baselines/{first['id']}?with={second['id']}"):
            self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertContains(self.client.get(f'/work/cmdb/cis/{web.id}'), '영향 분석')
        self.client.force_login(self.employee.user)
        self.assertIn(self.client.get('/work/cmdb').status_code, (302, 403))

    def test_row_restricted_cis_are_hidden_in_relations_and_baseline_compare(self):
        visible = ConfigurationItem.objects.create(organization=self.org, ci_no='VIS', name='공개', type='WEB')
        first = self.call(self.cfg, '/api/v1/cmdb/baselines', dict(name='기준'), 201)
        hidden = ConfigurationItem.objects.create(organization=self.org, ci_no='HID', name='비공개', type='SECRET')
        self.relate(visible, hidden)
        self.client.force_login(self.admin.user)
        response = self.client.post('/api/v1/object-config/CI/restriction', data=json.dumps(dict(code='HIDE_SECRET', kind='ROW', roles=['RESOURCE_READER'],
                                    condition={'field': 'type', 'op': 'eq', 'value': 'SECRET'}, active=True, expected_version=0, reason='제한')),
                                    content_type='application/json', HTTP_IDEMPOTENCY_KEY=uuid.uuid4().hex)
        self.assertEqual(response.status_code, 200, response.content.decode())
        self.call(self.agent, f'/api/v1/cmdb/cis/{hidden.id}', expected=404, method='get')
        detail = self.call(self.agent, f'/api/v1/cmdb/cis/{visible.id}', method='get')
        self.assertEqual(detail['outgoing'], [])
        self.assertEqual(len(self.call(self.cfg, f'/api/v1/cmdb/cis/{visible.id}', method='get')['outgoing']), 1)
        diff = self.call(self.agent, f"/api/v1/cmdb/baselines/{first['id']}/compare", method='get')
        self.assertNotIn('HID', json.dumps(diff, ensure_ascii=False))
        self.assertEqual((diff['counts']['added'], diff['counts']['relations_added']), (0, 0))

    def test_imported_relations_cannot_close_a_dependency_cycle(self):
        self.source('SCAN', 10)
        self.reconcile('SCAN', [{'ci_no': 'A', 'name': 'A', 'type': 'APP'}, {'ci_no': 'B', 'name': 'B', 'type': 'APP', 'relations': []}])
        a, b = ConfigurationItem.objects.get(ci_no='A'), ConfigurationItem.objects.get(ci_no='B')
        self.relate(a, b)
        result = self.reconcile('SCAN', [{'ci_no': 'B', 'name': 'B', 'type': 'APP', 'relations': [{'type': 'DEPENDS_ON', 'target_ci_no': 'A'}]}])
        self.assertEqual(result['counts']['relations'], 0)
        self.assertEqual(result['errors'][0]['code'], 'RELATION_CYCLE')
        self.assertFalse(CIRelation.objects.filter(source=b, target=a).exists())

    def test_pre_migration_values_are_owned_by_the_ci_source(self):
        legacy = ConfigurationItem.objects.create(organization=self.org, ci_no='OLD-1', name='수기 이름', type='SERVER', source='MANUAL', attribute_sources={})
        self.source('SCAN', 10)
        result = self.reconcile('SCAN', [{'ci_no': 'OLD-1', 'name': '수집 이름', 'type': 'SERVER'}])
        self.assertEqual(result['counts']['conflicts'], 1)
        legacy.refresh_from_db(); self.assertEqual(legacy.name, '수기 이름')

    def test_integration_sink_runs_reconciliation(self):
        self.source('SCAN', 20)
        job = SimpleNamespace(id='j', organization=self.org)
        counts = cmdb.integration_sink(job, {'items': [{'ci_no': 'NET-1', 'name': '스위치', 'type': 'NET'}]}, {'cmdb_source': 'SCAN', 'items_path': 'items'}, self.cfg)
        self.assertEqual(counts['created'], 1)
        from .integrations.mapping import MappingError
        with self.assertRaises(MappingError):
            cmdb.integration_sink(job, {'items': []}, {'cmdb_source': 'SCAN', 'items_path': 'items'}, self.agent)
