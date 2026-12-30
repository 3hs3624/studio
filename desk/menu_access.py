from .access_cache import cached
"""One route catalogue drives menu visibility and direct page/API checks."""
# '/tasks/...' (할 일) is not listed on purpose: those pages show only sources whose own menu the reader has.
# key: label, UI prefixes, API prefixes, read capability. Empty capability is self-service.
MENUS={
 'integrations':('콘솔 · API·데이터 연계',('/console/integrations','/console/integration-health','/console/publish-channels','/console/external-systems'),('/api/v1/integrations','/api/v1/groupware','/api/v1/pipelines','/api/v1/integration-health','/api/v1/object-structures','/api/v1/publish-channels','/api/v1/external-systems','/api/v1/chatops/connectors','/api/v1/vuln-feeds','/api/v1/vuln-findings'),'integration.manage'),
 'notification-channels':('콘솔 · 알림 채널',('/console/notification-channels',),('/api/v1/notification-channels',),'integration.manage'),
 'sso':('콘솔 · SSO 연동',('/console/sso',),('/api/v1/sso-providers',),'security.manage'),
 'objects':('콘솔 · 데이터베이스 구성',('/console/objects','/console/domains','/console/apps','/console/packages'),('/api/v1/object-config','/api/v1/metadata'),'config.manage'),
 'properties':('콘솔 · 시스템 속성',('/console/properties',),('/api/v1/system-properties',),'config.manage'),
 'retention':('콘솔 · 데이터 보관·파기',('/console/retention',),('/api/v1/retention',),'retention.manage'),
 'setting-changes':('콘솔 · 설정 변경',('/console/setting-changes',),('/api/v1/setting-changes',),'console.access'),
 'standard-exceptions':('콘솔 · 표준 예외 관리',('/console/standard-exceptions',),(),'console.access'),
 'launch-checks':('콘솔 · 운영 시작 전 확인',('/console/launch-checks',),('/api/v1/launch-checks',),'config.manage'),
 'environment':('콘솔 · 운영 환경 선택',('/console/environment',),('/api/v1/environment',),'security.manage'),
 'policies':('콘솔 · 정책 설정',('/console/policies',),('/api/v1/policies',),'config.manage'),
 'start-centers':('콘솔 · 시작 센터',('/console/start-centers',),('/api/v1/start-centers',),'config.manage'),
 'menus':('콘솔 · 메뉴 구성',('/console/menus',),('/api/v1/menu-layouts',),'config.manage'),
 'conditions':('콘솔 · 조건식',('/console/conditions',),('/api/v1/conditions',),'config.manage'),
 'automation':('콘솔 · 에스컬레이션·액션·템플릿',('/console/automation',),('/api/v1/automation',),'config.manage'),
 'screens':('콘솔 · 화면 관리',('/console/screens',),(),'workflow.manage'),
 'workflow-admin':('콘솔 · 워크플로우 관리',('/console/workflows',),('/api/v1/processes',),'workflow.manage'),
 'approval-lines':('콘솔 · 결재선 관리',('/console/approval-lines',),(),'workflow.manage'),
 'apps':('업무 앱',('/apps',),('/api/v1/apps',),''),
 'workflow-inbox':('결재함 · 워크플로우 업무',('/processes',),('/api/v1/process-runs',),'workflow.use'),
 'service':('IT서비스 현황',('/systems/service',),(),''),
 'catalog':('서비스 카탈로그',('/catalog',),('/api/v1/catalog/items',),''),
 'requests':('내 요청 현황 · 서비스요청',('/portal/requests',),('/api/v1/requests',),''),
 'incidents':('내 요청 현황 · 장애',('/portal/incidents',),('/api/v1/incidents',),''),
 'approvals':('결재함 · 서비스요청 승인',('/approvals',),(),''),
 'work-incidents':('장애 관리',('/work/incidents','/work/cti'),('/api/v1/cti',),'service.work'),
 'work-requests':('서비스요청 관리',('/work/requests',),(),'service.work'),
 'problems':('문제 관리',('/work/problems',),('/api/v1/problems',),'service.work'),
 'changes':('변경 관리',('/work/changes',),('/api/v1/changes','/api/v1/change-freezes','/api/v1/pre-approved-changes','/api/v1/process-variants'),'service.work'),
 'change-tasks':('변경 작업 지시',('/work/change-tasks',),('/api/v1/work-orders',),'service.work'),
 'releases':('릴리스 관리',('/work/releases',),('/api/v1/releases',),'service.work'),
 'documents':('웹 문서함',('/documents',),('/api/v1/documents','/api/v1/document-folders'),''),
 'knowledge':('지식 · FAQ',('/knowledge',),('/api/v1/knowledge',),''),
 'feedback':('피드백 · 개선·결함',('/feedback',),('/api/v1/feedback',),''),
 'notices':('공지',('/notices',),('/api/v1/notices',),''),
 'slm':('서비스 수준 관리',('/slm',),('/api/v1/slm',),'service.manage'),
 'ci':('구성항목 대장',('/cis',),('/api/v1/cis',),''),
 'cmdb':('CMDB 대사·영향·기준선',('/work/cmdb',),('/api/v1/cmdb',),'resource.read'),
 'asset-home':('IT자산 현황',('/systems/asset',),(),''),
 'assets':('자산 대장',('/assets',),('/api/v1/assets',),''),
 'my-assets':('내 지급 자산',('/my-assets',),('/api/v1/my-assets',),''),
 'procurement':('구매 요청·발주·계약',('/procurement','/contracts'),('/api/v1/procurement','/api/v1/contracts'),'procurement.manage'),
 'licenses':('소프트웨어 라이선스',('/work/licenses',),('/api/v1/sam',),'license.manage'),
 'reports':('보고서',('/reports',),('/api/v1/reports',),''),
 'hr-sync':('콘솔 · 인사 연동',('/console/hr',),('/api/v1/hr',),'users.manage'),
 'inventory':('창고·재고',('/inventory',),('/api/v1/inventory',),'inventory.manage'),
 'resource-home':('IT자원 현황',('/systems/resource',),(),''),
 'source':('소스 변경 목록',('/resources/changes',),(),'delivery.read'),
 'deployments':('배포 목록',('/resources/deployments',),(),'delivery.read'),
 'notifications':('알림함',('/notifications',),('/api/v1/notifications',),''),
 'entities':('콘솔 · 엔티티',('/console/entities','/admin/entities'),('/api/v1/admin/entities',),'entity.read'),
 'plugins':('콘솔 · 플러그인',('/console/plugins','/admin/plugins'),('/api/v1/admin/plugins','/api/v1/admin/plugin-runs'),'plugin.read'),
 'codes':('콘솔 · 공통코드',('/console/codes',),('/api/v1/admin/code-groups',),'code.read'),
 'users':('콘솔 · 사용자 관리',('/console/users',),(),'users.manage'),
 'access':('콘솔 · 조직·권한',('/console/access','/console/roles','/console/groups','/admin/access'),('/api/v1/organization-access','/api/v1/admin/persons','/api/v1/admin/groups'),'iam.manage'),
 'security':('콘솔 · 보안 관리',('/console/security','/console/privacy-access'),(),'security.manage'),
 'catalog-admin':('콘솔 · 카탈로그 설정',('/console/catalog','/work/catalog'),('/api/v1/catalog/versions',),'service.manage'),
 'sla':('콘솔 · SLA 설정',('/console/sla','/work/sla','/console/slm','/console/itsm-rules','/console/decision-tables'),('/api/v1/sla','/api/v1/timeliness','/api/v1/intake-channels','/api/v1/itsm-rules','/api/v1/decision-tables'),'service.manage'),
}
PUBLIC={'workflow-inbox','service','catalog','knowledge','documents','feedback','requests','incidents','approvals','asset-home','my-assets','resource-home','notifications','assets','ci','reports','apps','notices'}
# Pages the standard keeps from people who only ask for services (policy menu.resources): menu -> who still sees them
STAFF_ONLY={'ci':{'service.work','service.manage','change.manage','problem.manage','release.manage','resource.read','cmdb.manage','asset.read','asset.manage'},
 'asset-home':{'asset.read','asset.manage','cmdb.manage','procurement.manage','inventory.manage','license.manage'},
 'assets':{'asset.read','asset.manage','cmdb.manage','procurement.manage','inventory.manage','license.manage'},
 'resource-home':{'delivery.read','delivery.manage'}}
PROTECTED={'access','users','security','sso'}


def match(path):
    if path.startswith('/api/v1/admin/persons/') and path.endswith(('/account','/revoke-sessions','/handover')):return 'users'
    matches=[]
    for key,(_,pages,apis,_) in MENUS.items():
        for prefix in pages+apis:
            if path==prefix or path.startswith(prefix+'/'):matches.append((len(prefix),key))
    if path.startswith('/api/v1/management/'):
        kind=path.split('/')[4]
        return 'users' if kind.startswith('user') else 'security' if kind.startswith('polic') else 'access'
    return max(matches)[1] if matches else None


@cached('role_menus')
def role_menus(organization,key):
    from .models import RoleMenuPolicy
    from .access_graph import role_capabilities
    saved=RoleMenuPolicy.objects.filter(organization=organization,role_key=key).first()
    if saved:return set(saved.menu_keys),saved.console_button
    if key=='EVERYONE':
        from .policies import value
        return set(PUBLIC)-(set(STAFF_ONLY) if value(organization,'menu.resources','shown')=='STAFF' else set()),False
    caps=role_capabilities(organization,key)
    return {menu for menu,holders in STAFF_ONLY.items() if caps&holders}|{key for key,(_,_,_,cap) in MENUS.items() if cap and (cap in caps or (cap=='service.work' and bool(caps&{'service.manage','change.manage','problem.manage','release.manage'})) or (key=='procurement' and bool(caps&{'inventory.manage','service.manage','asset.manage'})) or (key=='inventory' and 'procurement.manage' in caps) or (key=='cmdb' and 'cmdb.manage' in caps) or (key=='policies' and 'policy.approve' in caps) or (key=='slm' and bool(caps&{'sla.confirm','sla.enter'})))},'console.access' in caps


@cached('menu_keys')
def menu_keys(person):
    from .access_graph import role_rows
    value=set()
    for role in role_rows(person):value.update(role_menus(person.organization,role['key'])[0])
    # Recovery access cannot be removed from a directly assigned system administrator.
    if person.rolegrant_set.filter(role='ORG_ADMIN').exists():value.update(PROTECTED)
    return value


@cached('console_access')
def console_access(person):
    from .access_graph import role_rows
    return any(role_menus(person.organization,row['key'])[1] for row in role_rows(person))


def holds_asset(person,path):
    """The page of an asset this person holds: '내 지급 자산' opens it, and 인수 확인, 반납 and 분실 신고 are done there."""
    from uuid import UUID
    from .models import Asset
    if 'my-assets' not in menu_keys(person):return False
    try:key=UUID(path.removeprefix('/api/v1').split('/')[2])
    except (ValueError,IndexError):return False
    return Asset.objects.filter(organization=person.organization,custodian=person,id=key).exists()


def path_allowed(person,path):
    key=match(path)
    if key in {'sla','catalog-admin'} and path.startswith('/api/'):
        from .models import RoleMenuPolicy
        from .access_graph import role_rows
        if not RoleMenuPolicy.objects.filter(organization=person.organization,role_key__in=[r['key'] for r in role_rows(person)]).exists():return True
    if (key in {'integrations','notification-channels','sso','objects','properties','policies','retention','start-centers','menus','conditions','automation','screens','workflow-admin','approval-lines','entities','plugins','codes','users','access','security','catalog-admin','sla'} or path=='/console' or path.startswith(('/console/','/admin/','/work/catalog','/work/sla'))) and not console_access(person):return False
    if not key or key in menu_keys(person):return True
    if key=='assets' and holds_asset(person,path):return True
    if path.startswith('/api/'):
        from .models import RoleMenuPolicy
        from .access_graph import role_rows
        if not RoleMenuPolicy.objects.filter(organization=person.organization,role_key__in=[r['key'] for r in role_rows(person)]).exists():return True
    return False


@cached('mapped_capabilities')
def mapped_capabilities(organization,key):
    from .models import RoleMenuPolicy
    saved=RoleMenuPolicy.objects.filter(organization=organization,role_key=key).first()
    if not saved:return set()
    return {MENUS[menu][3] for menu in saved.menu_keys if menu in MENUS and MENUS[menu][3]}|({'console.access'} if saved.console_button else set())
