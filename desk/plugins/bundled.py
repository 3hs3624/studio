from hashlib import sha256
from pathlib import Path
from . import text_normalizer, number_generator, intake_adapters as ia, discovery_adapters as da
from .registry import Plugin, build_registry

# Hash actual bundled implementation and contract modules, not a client-supplied digest.
_code = sha256(b''.join(Path(__file__).with_name(name).read_bytes() for name in
                       ['text_normalizer.py', 'registry.py', 'bundled.py'])).hexdigest()
_discovery = sha256(b''.join(Path(__file__).with_name(name).read_bytes() for name in ['discovery_adapters.py', 'registry.py'])).hexdigest()
_adapters = sha256(b''.join(Path(__file__).with_name(name).read_bytes() for name in ['intake_adapters.py', 'registry.py'])).hexdigest()
REGISTRY = build_registry((Plugin(
    plugin_id='text.normalize', version='1.0.0', name='텍스트 정규화',
    description='앞뒤 공백과 연속 공백을 설정에 따라 정리합니다. 외부 호출은 수행하지 않습니다.',
    api_version='1.0', code_digest=_code, dependencies=(),
    configuration_schema='{"trim":"boolean","collapse_spaces":"boolean"}',
    validate_configuration=text_normalizer.validate_configuration,
    execute=text_normalizer.execute,
    settings_fields=(dict(key='trim',label='앞뒤 공백 제거',type='boolean',default=True),
                     dict(key='collapse_spaces',label='연속 공백 합치기',type='boolean',default=True)),
    input_fields=(dict(key='text',label='입력 텍스트',type='textarea',default=''),),
), Plugin(
    plugin_id='number.generate', version='1.0.0', name='업무번호 생성',
    description='조직별 업무번호를 미리 확인하거나 중복 없이 발급합니다. 미리보기는 순번을 소비하지 않습니다.',
    api_version='1.0', code_digest=sha256(Path(number_generator.__file__).read_bytes()).hexdigest(), dependencies=(),
    configuration_schema='number-generator-v1', validate_configuration=number_generator.validate_configuration,
    execute=number_generator.execute, settings_fields=number_generator.SETTINGS, input_fields=(),
    kind='numbering', capabilities=('plugin.preview','plugin.issue'),
), *(Plugin(
    plugin_id=pid, version='1.0.0', name=name, description=desc, api_version='1.0', code_digest=_adapters, dependencies=(),
    configuration_schema=schema, validate_configuration=validate, execute=execute, settings_fields=settings,
    input_fields=(dict(key='text', label='원본 (JSON 또는 메일 원문)', type='textarea', default=''),),
    kind='intake_adapter', intake_kind=kind) for pid, name, desc, schema, validate, execute, settings, kind in (
    ('intake.alertmanager', 'Alertmanager 경보 어댑터', 'Prometheus Alertmanager 웹훅(v4)의 경보를 이벤트 접수 항목으로 바꿉니다. firing은 발생, resolved는 해소입니다.',
     'intake-alertmanager-v1', ia.am_validate, ia.am_execute, ia.AM_SETTINGS, 'EVENT'),
    ('intake.zabbix', 'Zabbix 문제 어댑터', 'Zabbix 웹훅 미디어 타입 JSON(event_id·trigger_id·status·severity·host·name·message)을 이벤트 접수 항목으로 바꿉니다.',
     'intake-zabbix-v1', ia.zb_validate, ia.zb_execute, ia.ZB_SETTINGS, 'EVENT'),
    ('intake.mime', '메일 원문 어댑터', '메일 게이트웨이가 넘긴 메일 원문(RFC 5322)에서 보낸 사람·Message-ID·제목·텍스트 본문을 꺼내 메일 접수 항목으로 바꿉니다.',
     'intake-mime-v1', ia.mime_validate, ia.mime_execute, ia.MIME_SETTINGS, 'EMAIL'),
)), *(Plugin(
    plugin_id=pid, version='1.0.0', name=name, description=desc, api_version='1.0', code_digest=_discovery, dependencies=(),
    configuration_schema=schema, validate_configuration=validate, execute=execute, settings_fields=settings,
    input_fields=(dict(key='text', label='수집 원본 (JSON)', type='textarea', default=''),),
    kind='discovery_adapter') for pid, name, desc, schema, validate, execute, settings in (
    ('discovery.ansible', 'Ansible facts 수집 어댑터', 'Ansible setup 모듈 facts(호스트 1개, 목록, 또는 {"hosts": {이름: facts}})를 CI 수집 레코드로 바꿉니다. 일련번호는 product_serial입니다.',
     'discovery-ansible-v1', da.ansible_validate, da.ansible_execute, da.ANSIBLE_SETTINGS),
    ('discovery.aws-ec2', 'AWS EC2 수집 어댑터', 'aws ec2 describe-instances 결과를 CI 수집 레코드로 바꿉니다. 인스턴스 ID를 일련번호로 써서 같은 인스턴스를 다시 식별합니다.',
     'discovery-aws-ec2-v1', da.ec2_validate, da.ec2_execute, da.EC2_SETTINGS),
    ('discovery.kubernetes', 'Kubernetes 노드 수집 어댑터', 'kubectl get nodes -o json 결과를 CI 수집 레코드로 바꿉니다. 노드 systemUUID를 일련번호로 씁니다.',
     'discovery-kubernetes-v1', da.k8s_validate, da.k8s_execute, da.K8S_SETTINGS),
))))
