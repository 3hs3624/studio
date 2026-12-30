"""Catalog items and configuration items that the integration test scenarios name (docs/integration-test/README.md, section 5).

Part of `setup_test_accounts`. Everything goes through the business commands, what exists by name is left as it is, and one
that is refused is reported while the others stay.
"""
from .models import CatalogItem, CatalogVersion, ConfigurationItem, Group, ProcessDefinition, ProcessVersion
from .process_records import REASON, Loader

NEEDED = ['admin', 'manager', 'assets', 'user_auth1']
REASON_FIELD = ('reason', '신청 사유', 'textarea', None)
# code (the next free one is taken), name, approval, what happens to an asset, inputs
CATALOG = [('REQ-101', '소프트웨어 설치 요청', False, 'NONE', [REASON_FIELD]), ('REQ-102', 'VPN 권한 신청', True, 'NONE', [REASON_FIELD]),
           ('REQ-103', '노트북 지급 신청', False, 'ISSUE', [REASON_FIELD]), ('REQ-104', '노트북 반납 신청', False, 'RETURN', [REASON_FIELD])]
OWN_FLOW = ('REQ-105', '서비스 요청')
# Five services at least are open to requesters: a scenario picks several of them at once.
CIS = [('SVC-001', 'ERP 서비스', 'SERVICE', None), ('SVC-002', 'VPN 서비스', 'SERVICE', None), ('SVC-003', '메일 서비스', 'SERVICE', None), ('SVC-004', '메신저 서비스', 'SERVICE', None),
       ('SVC-005', '파일 공유 서비스', 'SERVICE', None), ('CI-SRV-001', 'ERP 서버', 'SERVER', None)]


def prepare(admin, say, warn):
    loader = Loader(admin, lambda text: None)
    missing = [name for name in NEEDED if name not in loader.people]
    if missing: warn('사용 중인 계정이 없어 서비스 항목과 구성항목을 준비하지 않았습니다: ' + ', '.join(missing)); return
    org = admin.organization
    group = Group.objects.filter(organization=org, code__in=['SR_INTAKE', 'SR_DEMO_INTAKE'], deleted_at__isnull=True, active=True).first()
    named = lambda name: CatalogVersion.objects.filter(organization=org, name=name).exists()

    def free(code):
        used = set(CatalogItem.objects.filter(organization=org).values_list('code', flat=True))
        return code if code not in used else next(f'REQ-{n}' for n in range(106, 1000) if f'REQ-{n}' not in used)

    def make(row):
        loader.publish((free(row[0]), *row[1:]), group)
        say(f'서비스 항목 만듦: {row[1]}')

    def make_ci(row):
        loader.make_ci(row)
        say(f'구성항목 만듦: {row[1]}')

    def own_flow(row):
        from .service_request_setup import standard_flow
        code, name = row
        fields = [dict(key=key, label=label, type='text', required=True) for key, label in [('title', '요청 제목'), ('description', '요청 내용')]]
        flow = ProcessVersion.objects.filter(organization=org, definition__code='SR_STANDARD', definition__kind='WORKFLOW').order_by('-version').first()
        if not flow: flow = standard_flow(org, admin, group, loader.people['user_auth1'], REASON)[2]
        loader.publish((free(code), name, False, 'NONE', []), group, fields=fields, workflow_version_id=str(flow.id))
        say(f'서비스 항목 만듦: {name} (자체 흐름형)')

    if group:
        there = lambda r: named(r[1])
        loader.each('서비스 항목', CATALOG, there, make)
        loader.each('서비스 항목', [OWN_FLOW], there, own_flow)
    else: warn('서비스요청 접수그룹이 없어 서비스 항목을 준비하지 않았습니다.')
    loader.each('구성항목', CIS, lambda r: ConfigurationItem.objects.filter(organization=org, name=r[1]).exists(), make_ci)
    for line in loader.problems: warn(line)
