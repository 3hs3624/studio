"""Discovery adapters (kind ``discovery_adapter``, ADR-028): turn a discovery tool's raw output into CMDB
reconciliation records (ADR-008). Pure functions: no I/O, no database; the host authenticates the collector
and runs the normal reconciliation (source priority, identification rules, conflicts).

- ``discovery.ansible``: Ansible ``setup`` facts (one host object, a list, or ``{"hosts": {name: facts}}``).
- ``discovery.aws-ec2``: ``aws ec2 describe-instances`` JSON (Reservations[].Instances[]).
- ``discovery.kubernetes``: ``kubectl get nodes -o json`` (items[] of kind Node).
"""
import json
import re

from .. import services as s

MAX_RAW = 1048576
MAX_RECORDS = 1000


def _config(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        s.fail('INVALID_PLUGIN_CONFIG', '설정 항목을 확인하십시오: ' + ', '.join(sorted(keys)))
    return value


def _json(payload):
    s.check_fields(payload, ['text'], ['text'])
    raw = payload['text']
    if not isinstance(raw, str) or not raw.strip() or len(raw) > MAX_RAW:
        s.fail('INVALID_PLUGIN_INPUT', f'원본은 {MAX_RAW:,}자 이내 문자열이어야 합니다.')
    try:
        return json.loads(raw)
    except ValueError:
        s.fail('INVALID_PLUGIN_INPUT', '원본이 JSON 형식이 아닙니다.')


def _s(value, limit=200):
    if value is None or isinstance(value, (dict, list)): return ''
    return str(value).strip()[:limit]


def _type(value):
    v = value if isinstance(value, str) else ''
    if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,39}', v): s.fail('INVALID_PLUGIN_CONFIG', 'CI 유형은 영문 대문자·숫자·_ 40자 이내입니다.')
    return v


def _attrs(**values):
    return {k: v for k, v in values.items() if v not in (None, '')}


def _done(records):
    if not records: s.fail('INVALID_PLUGIN_INPUT', '수집 대상이 없습니다.')
    if len(records) > MAX_RECORDS: s.fail('INVALID_PLUGIN_INPUT', f'한 번에 {MAX_RECORDS}건까지 받습니다.')
    return {'records': records, 'text': json.dumps({'records': records}, ensure_ascii=False)}  # text: plugin console preview


# ---- Ansible facts ---------------------------------------------------------------------------------------
ANSIBLE_DEFAULTS = dict(ci_type='SERVER', name_from='fqdn')
ANSIBLE_SETTINGS = (dict(key='ci_type', label='CI 유형', type='string', default='SERVER', maxlength=40),
                    dict(key='name_from', label='CI 이름 기준', type='enum', default='fqdn', options=['fqdn', 'hostname']))


def ansible_validate(value):
    v = _config(value, ANSIBLE_DEFAULTS)
    _type(v['ci_type'])
    if v['name_from'] not in ('fqdn', 'hostname'): s.fail('INVALID_PLUGIN_CONFIG', '이름 기준은 fqdn 또는 hostname입니다.')
    return dict(v)


def _ansible_host(facts, label, config):
    if not isinstance(facts, dict): s.fail('INVALID_PLUGIN_INPUT', '호스트 facts는 객체여야 합니다.')
    facts = facts.get('ansible_facts', facts)
    get = lambda key: facts.get('ansible_' + key, facts.get(key))
    name = _s(get(config['name_from'])) or _s(get('hostname')) or _s(label)
    serial = _s(get('product_serial'))
    if serial.lower() in ('na', 'none', 'not specified', 'to be filled by o.e.m.', '0'): serial = ''
    ipv4 = get('default_ipv4') if isinstance(get('default_ipv4'), dict) else {}
    os_name = ' '.join(x for x in (_s(get('distribution'), 60), _s(get('distribution_version'), 40)) if x)
    record = {'name': name, 'type': config['ci_type'],
              'attributes': _attrs(os=os_name, kernel=_s(get('kernel'), 100), ip_address=_s(ipv4.get('address'), 60),
                                   vendor=_s(get('system_vendor'), 100), model=_s(get('product_name'), 100),
                                   cpu_count=get('processor_vcpus') if isinstance(get('processor_vcpus'), int) else None,
                                   memory_mb=get('memtotal_mb') if isinstance(get('memtotal_mb'), int) else None,
                                   virtualization=_s(get('virtualization_type'), 40))}
    if serial: record['serial_number'] = serial
    if not name: s.fail('INVALID_PLUGIN_INPUT', '호스트 이름을 찾을 수 없습니다.')
    return record


def ansible_execute(payload, config):
    data = _json(payload)
    if isinstance(data, dict) and isinstance(data.get('hosts'), dict):
        hosts = list(data['hosts'].items())
    elif isinstance(data, list):
        hosts = [(None, h) for h in data]
    else:
        hosts = [(None, data)]
    return _done([_ansible_host(facts, label, config) for label, facts in hosts[:MAX_RECORDS + 1]])


# ---- AWS EC2 ---------------------------------------------------------------------------------------------
EC2_DEFAULTS = dict(ci_type='VIRTUAL_SERVER', include_terminated=False)
EC2_SETTINGS = (dict(key='ci_type', label='CI 유형', type='string', default='VIRTUAL_SERVER', maxlength=40),
                dict(key='include_terminated', label='종료된 인스턴스 포함', type='boolean', default=False))


def ec2_validate(value):
    v = _config(value, EC2_DEFAULTS)
    _type(v['ci_type'])
    if type(v['include_terminated']) is not bool: s.fail('INVALID_PLUGIN_CONFIG', '종료 인스턴스 포함 여부는 참/거짓입니다.')
    return dict(v)


def ec2_execute(payload, config):
    data = _json(payload)
    reservations = data.get('Reservations') if isinstance(data, dict) else None
    if not isinstance(reservations, list): s.fail('INVALID_PLUGIN_INPUT', 'describe-instances 결과(Reservations)가 아닙니다.')
    records = []
    for reservation in reservations:
        for inst in (reservation.get('Instances') or []) if isinstance(reservation, dict) else []:
            if not isinstance(inst, dict) or not _s(inst.get('InstanceId')): continue
            state = _s((inst.get('State') or {}).get('Name') if isinstance(inst.get('State'), dict) else '', 40)
            if state in ('terminated', 'shutting-down') and not config['include_terminated']: continue
            tags = {t.get('Key'): t.get('Value') for t in inst.get('Tags') or [] if isinstance(t, dict)}
            iid = _s(inst['InstanceId'], 80)
            records.append({'name': _s(tags.get('Name')) or iid, 'type': config['ci_type'], 'serial_number': iid,
                            'attributes': _attrs(instance_type=_s(inst.get('InstanceType'), 40), state=state,
                                                 ip_address=_s(inst.get('PrivateIpAddress'), 60), public_ip=_s(inst.get('PublicIpAddress'), 60),
                                                 availability_zone=_s((inst.get('Placement') or {}).get('AvailabilityZone') if isinstance(inst.get('Placement'), dict) else '', 40),
                                                 image_id=_s(inst.get('ImageId'), 80), platform=_s(inst.get('PlatformDetails'), 80),
                                                 vpc_id=_s(inst.get('VpcId'), 80))})
    return _done(records)


# ---- Kubernetes nodes ------------------------------------------------------------------------------------
K8S_DEFAULTS = dict(ci_type='K8S_NODE', cluster='')
K8S_SETTINGS = (dict(key='ci_type', label='CI 유형', type='string', default='K8S_NODE', maxlength=40),
                dict(key='cluster', label='클러스터 이름 (속성 cluster)', type='string', default='', maxlength=80))


def k8s_validate(value):
    v = _config(value, K8S_DEFAULTS)
    _type(v['ci_type'])
    if not isinstance(v['cluster'], str) or len(v['cluster']) > 80: s.fail('INVALID_PLUGIN_CONFIG', '클러스터 이름은 80자 이내입니다.')
    return dict(v)


def k8s_execute(payload, config):
    data = _json(payload)
    items = data.get('items') if isinstance(data, dict) else None
    if not isinstance(items, list): s.fail('INVALID_PLUGIN_INPUT', 'kubectl get nodes -o json 결과(items)가 아닙니다.')
    records = []
    for node in items:
        if not isinstance(node, dict) or node.get('kind', 'Node') != 'Node': continue
        meta = node.get('metadata') if isinstance(node.get('metadata'), dict) else {}
        status = node.get('status') if isinstance(node.get('status'), dict) else {}
        info = status.get('nodeInfo') if isinstance(status.get('nodeInfo'), dict) else {}
        capacity = status.get('capacity') if isinstance(status.get('capacity'), dict) else {}
        name = _s(meta.get('name'))
        if not name: continue
        address = next((_s(a.get('address'), 60) for a in status.get('addresses') or [] if isinstance(a, dict) and a.get('type') == 'InternalIP'), '')
        record = {'name': name, 'type': config['ci_type'],
                  'attributes': _attrs(cluster=config['cluster'], os=_s(info.get('osImage'), 100), kubelet=_s(info.get('kubeletVersion'), 40),
                                       container_runtime=_s(info.get('containerRuntimeVersion'), 80), architecture=_s(info.get('architecture'), 20),
                                       cpu=_s(capacity.get('cpu'), 20), memory=_s(capacity.get('memory'), 40), ip_address=address)}
        serial = _s(info.get('systemUUID'), 200)
        if serial: record['serial_number'] = serial
        records.append(record)
    return _done(records)
