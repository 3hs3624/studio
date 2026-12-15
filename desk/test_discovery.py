"""PR-6e (ADR-028): CI auto-discovery collectors and discovery adapter plugins."""
import json
import uuid
from unittest import mock

from django.test import TestCase, override_settings

from . import services as s
from . import test_cmdb as tc
from .models import ConfigurationItem, DiscoveryCollector, PluginBinding, ReconciliationConflict, ReconciliationRun
from .plugins import discovery_adapters as da
from .plugins.bundled import REGISTRY
from .tests import Fixtures

ANSIBLE = {'hosts': {'web01': {'ansible_facts': {'ansible_fqdn': 'web01.example.test', 'ansible_hostname': 'web01', 'ansible_product_serial': 'SN-100',
                                                 'ansible_distribution': 'Rocky', 'ansible_distribution_version': '9.4', 'ansible_kernel': '5.14',
                                                 'ansible_default_ipv4': {'address': '10.0.0.5'}, 'ansible_processor_vcpus': 8, 'ansible_memtotal_mb': 15890}},
                     'db01': {'ansible_fqdn': 'db01.example.test', 'ansible_product_serial': 'NA'}}}
EC2 = {'Reservations': [{'Instances': [
    {'InstanceId': 'i-0abc', 'InstanceType': 't3.large', 'State': {'Name': 'running'}, 'PrivateIpAddress': '10.1.0.9',
     'Placement': {'AvailabilityZone': 'ap-northeast-2a'}, 'Tags': [{'Key': 'Name', 'Value': 'api-1'}]},
    {'InstanceId': 'i-0dead', 'State': {'Name': 'terminated'}}]}]}
NODES = {'kind': 'List', 'items': [{'kind': 'Node', 'metadata': {'name': 'node-a'},
                                    'status': {'nodeInfo': {'systemUUID': 'UUID-A', 'osImage': 'Ubuntu 24.04', 'kubeletVersion': 'v1.33.1'},
                                               'capacity': {'cpu': '4', 'memory': '16Gi'}, 'addresses': [{'type': 'InternalIP', 'address': '10.2.0.4'}]}}]}


class AdapterTests(TestCase):
    def run_adapter(self, pid, raw, config=None):
        p = REGISTRY[pid]
        return p.execute({'text': json.dumps(raw)}, p.validate_configuration(config or {f['key']: f['default'] for f in p.settings_fields}))['records']

    def test_adapters_map_tool_output_to_records(self):
        self.assertEqual(REGISTRY['discovery.ansible'].kind, 'discovery_adapter')
        web, db = self.run_adapter('discovery.ansible', ANSIBLE)
        self.assertEqual((web['name'], web['type'], web['serial_number']), ('web01.example.test', 'SERVER', 'SN-100'))
        self.assertEqual(web['attributes'], {'os': 'Rocky 9.4', 'kernel': '5.14', 'ip_address': '10.0.0.5', 'cpu_count': 8, 'memory_mb': 15890})
        self.assertNotIn('serial_number', db)  # placeholder serials are dropped
        records = self.run_adapter('discovery.aws-ec2', EC2)
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0]['name'], records[0]['serial_number'], records[0]['attributes']['availability_zone']), ('api-1', 'i-0abc', 'ap-northeast-2a'))
        self.assertEqual(len(self.run_adapter('discovery.aws-ec2', EC2, {'ci_type': 'VM', 'include_terminated': True})), 2)
        node, = self.run_adapter('discovery.kubernetes', NODES, {'ci_type': 'K8S_NODE', 'cluster': 'prod'})
        self.assertEqual((node['serial_number'], node['attributes']['cluster'], node['attributes']['ip_address']), ('UUID-A', 'prod', '10.2.0.4'))
        out = REGISTRY['discovery.kubernetes'].execute({'text': json.dumps(NODES)}, da.K8S_DEFAULTS)
        self.assertEqual(json.loads(out['text'])['records'], out['records'])  # console preview shows the converted records
        with self.assertRaises(s.BusinessError): self.run_adapter('discovery.kubernetes', {'items': []})
        with self.assertRaises(s.BusinessError): REGISTRY['discovery.ansible'].validate_configuration({'ci_type': 'bad type', 'name_from': 'fqdn'})
        with self.assertRaises(s.BusinessError): da.ec2_execute({'text': 'not json'}, da.EC2_DEFAULTS)


@override_settings(SECURE_SSL_REDIRECT=False)
class CollectorTests(Fixtures, TestCase):
    setUpTestData = tc.CmdbTests.__dict__['setUpTestData']
    call, source = tc.CmdbTests.__dict__['call'], tc.CmdbTests.__dict__['source']

    def collector(self, adapter='', expected=201, person=None, **extra):
        data = {'code': 'ANSIBLE-PROD', 'name': '수집기', 'source': 'ANSIBLE', 'adapter': adapter, 'run_as_id': str(self.cfg.id), **extra}
        return self.call(person or self.cfg, '/api/v1/cmdb/collectors', data, expected)

    def push(self, c, raw, token=None, expected=200):
        self.client.logout()
        r = self.client.post(c['endpoint'], data=json.dumps(raw), content_type='application/json', HTTP_AUTHORIZATION='Bearer ' + (token or c['token']))
        self.assertEqual(r.status_code, expected, r.content.decode()[:400])
        return r.json()

    def bind(self, pid, config):
        p = REGISTRY[pid]
        PluginBinding.objects.update_or_create(organization=self.org, plugin_id=pid, defaults=dict(
            plugin_version=p.version, manifest_digest=p.manifest()['digest'], configuration=config, enabled=True))

    def test_collector_token_and_normalized_records(self):
        self.source('ANSIBLE', 20)
        self.collector(expected=403, person=self.agent)
        self.collector(expected=422, run_as_id=str(self.agent.id))  # run-as needs cmdb.manage
        c = self.collector()
        self.assertTrue(c['issued']); self.assertTrue(c['token'])
        stored = DiscoveryCollector.objects.get(id=c['id'])
        self.assertNotIn(c['token'], json.dumps(self.call(self.cfg, '/api/v1/cmdb/collectors', method='get')))
        self.assertEqual(len(stored.token_hash), 64)
        self.push(c, {'records': []}, token='wrong', expected=401)
        self.push(c, {'records': []}, expected=422)
        out = self.push(c, {'records': [{'name': 'app01', 'type': 'SERVER', 'serial_number': 'S-9', 'attributes': {'os': 'Linux'}}]})
        self.assertEqual(out['counts']['created'], 1)
        ci = ConfigurationItem.objects.get(serial_number='S-9')
        self.assertEqual((ci.source, ci.attributes['os']), ('ANSIBLE', 'Linux'))
        self.assertEqual(ReconciliationRun.objects.get(id=out['run']).actor, self.cfg)
        self.assertEqual(DiscoveryCollector.objects.get(id=c['id']).last_run_id, uuid.UUID(out['run']))
        # rotation revokes the old token and issues a new one once
        # a call that passed the first token check while a rotation was committing is refused on the locked row
        from . import discovery
        real = DiscoveryCollector.objects.select_for_update

        def rotate_meanwhile(*a, **k):
            DiscoveryCollector.objects.filter(id=c['id']).update(token_hash='0' * 64)
            return real(*a, **k)
        with mock.patch.object(DiscoveryCollector.objects, 'select_for_update', side_effect=rotate_meanwhile):
            self.push(c, {'records': [{'name': 'x', 'type': 'SERVER'}]}, expected=401)
        DiscoveryCollector.objects.filter(id=c['id']).update(token_hash=stored.token_hash)
        rotated = self.call(self.cfg, f'/api/v1/cmdb/collectors/{c["id"]}', dict(rotate=True, expected_version=c['version']))
        self.push(c, {'records': [{'name': 'x', 'type': 'SERVER'}]}, expected=401)
        self.assertEqual(self.push(c, {'records': [{'name': 'app01', 'type': 'SERVER', 'serial_number': 'S-9'}]}, token=rotated['token'])['counts']['unchanged'], 1)
        self.client.force_login(self.cfg.user)
        self.assertContains(self.client.get('/work/cmdb'), 'CI 자동 수집기')

    def test_adapter_collector_reconciles_with_source_priority_and_rate_limit(self):
        self.source('ANSIBLE', 20)
        self.source('CLOUD', 10)
        c = self.collector('discovery.ansible', rate_limit=3)
        self.push(c, ANSIBLE, expected=409)  # adapter plugin not enabled yet
        self.bind('discovery.ansible', {'ci_type': 'SERVER', 'name_from': 'fqdn'})
        out = self.push(c, ANSIBLE)
        self.assertEqual(out['counts']['created'], 2)
        self.assertEqual(ConfigurationItem.objects.get(serial_number='SN-100').attributes['memory_mb'], 15890)
        # a higher-priority source owns the OS value: the lower-priority collector raises a conflict instead
        cloud = self.collector(code='CLOUD-1', source='CLOUD')
        self.push(cloud, {'records': [{'serial_number': 'SN-100', 'name': 'web01.example.test', 'type': 'SERVER', 'attributes': {'os': 'Rocky 9.5'}}]})
        changed = json.loads(json.dumps(ANSIBLE)); changed['hosts']['web01']['ansible_facts']['ansible_distribution_version'] = '9.3'
        self.push(c, changed)
        self.assertEqual(ConfigurationItem.objects.get(serial_number='SN-100').attributes['os'], 'Rocky 9.5')
        self.assertTrue(ReconciliationConflict.objects.filter(attribute='os', status='OPEN').exists())
        self.push(c, ANSIBLE, expected=429)  # 3 calls per hour, failed calls included
