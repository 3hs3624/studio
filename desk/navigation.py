"""Three application areas sharing identity and organization boundaries."""
SYSTEMS = [
    {'key':'service','name':'IT서비스','code':'ITSM','url':'/systems/service','icon':'01'},
    {'key':'asset','name':'IT자산','code':'ITAM','url':'/systems/asset','icon':'02'},
    {'key':'resource','name':'IT자원','code':'ITRM','url':'/systems/resource','icon':'03'},
]


def navigation(path, c, counts=False):
    """Side menu of the area `path` belongs to; `counts` adds the 할 일 badge numbers (only where the menu is drawn)."""
    key = 'portal'
    if path.startswith('/work/licenses'): key='asset'
    elif path.startswith(('/systems/service','/portal/','/work/','/catalog','/approvals','/cis','/knowledge','/documents','/slm','/feedback','/tasks','/notices')): key='service'
    elif path.startswith(('/systems/asset','/assets','/my-assets','/procurement','/inventory','/contracts','/work/licenses')): key='asset'
    elif path.startswith(('/systems/resource','/resources/')): key='resource'
    elif path.startswith('/admin/'): key='admin'
    elif path.startswith('/processes'): key='service'
    elif path.startswith('/notifications'): key='notifications'
    from .menu_layout import KEYS, build
    groups=build(KEYS.get(key,'HOME'),path,c)
    if counts:
        from .my_work import count
        for link in (link for section in groups for link in section['links'] if link['counter']): link['count']=count(c['actor'],link['counter'])
    common=[{'label':'알림함','url':'/notifications','active':key=='notifications'},{'label':'업무 앱','url':'/apps','active':path.startswith('/apps')},{'label':'보고서','url':'/reports','active':path.startswith('/reports')}]
    system=next((s for s in SYSTEMS if s['key']==key),None)
    from .menu_access import path_allowed
    placed={link['url'] for section in groups for link in section['links']}  # an entry the menu layout already shows is not repeated
    common=[link for link in common if link['url'] not in placed and path_allowed(c['actor'],link['url'])]
    return {'systems':[system for system in SYSTEMS if path_allowed(c['actor'],system['url'])],'active_area':key,'active_system':system,'area_name':system['name'] if system else {'admin':'통합 관리','notifications':'공통 알림'}.get(key,'통합 포털'),'nav_groups':groups,'common_links':common}


LEGACY_CONSOLE_PATHS = ('/admin/', '/work/catalog', '/work/sla')


def console_navigation(path, context):
    groups = []
    from .permissions import allowed
    from .scheduler import operator as platform_operator
    from .setting_changes import may_open
    from .standard_exceptions import may_open as exceptions_open
    actor=context['actor']
    can_configure=allowed(actor,'console.access')
    rows = [
        ('업무 구성', 'settings', [('데이터베이스 구성','/console/objects',allowed(actor,'config.manage')),('도메인','/console/domains',allowed(actor,'config.manage')),('애플리케이션 디자이너','/console/apps',allowed(actor,'config.manage')),('시작 센터','/console/start-centers',allowed(actor,'config.manage')),('메뉴 구성','/console/menus',allowed(actor,'config.manage')),('구성 패키지','/console/packages',allowed(actor,'config.manage')),('시스템 속성','/console/properties',allowed(actor,'config.manage')),('조건식','/console/conditions',allowed(actor,'config.manage')),('에스컬레이션 · 액션 · 템플릿','/console/automation',allowed(actor,'config.manage')),('화면 관리','/console/screens',allowed(actor,'workflow.manage')),('워크플로우 관리','/console/workflows',allowed(actor,'workflow.manage')),('결재선 관리','/console/approval-lines',allowed(actor,'workflow.manage')),('엔티티 관리', '/console/entities', allowed(actor,'entity.read')),
                     ('서비스 카탈로그', '/console/catalog', context['is_service_manager'])]),
        ('플랫폼 운영', 'link', [('연계 · 자동 처리 현황','/console/integration-health',allowed(actor,'integration.manage')),('예약 작업','/console/scheduler',platform_operator(actor)),('API · 데이터 연계','/console/integrations',allowed(actor,'integration.manage')),('객체 구조 · 발행 채널','/console/publish-channels',allowed(actor,'integration.manage')),('외부 시스템','/console/external-systems',allowed(actor,'integration.manage')),('알림 채널','/console/notification-channels',allowed(actor,'integration.manage')),('플러그인 관리', '/console/plugins', allowed(actor,'plugin.read'))]),
        ('서비스 기준', 'scale', [('SLA · 업무 달력', '/console/sla', context['is_service_manager']),('SLM · 적기처리율','/console/slm',context['is_service_manager']),('ITSM 규칙 (우선순위·이관)','/console/itsm-rules',context['is_service_manager']),('결정 테이블','/console/decision-tables',context['is_service_manager'])]),
        ('시스템 관리', 'security', [('운영 환경 선택','/console/environment','ORG_ADMIN' in context['roles']),('운영 시작 전 확인','/console/launch-checks',allowed(actor,'config.manage')),('정책 설정','/console/policies',allowed(actor,'config.manage') or allowed(actor,'policy.approve')),('설정 변경 승인','/console/setting-changes',may_open(actor)),('표준 예외 관리','/console/standard-exceptions',exceptions_open(actor)),('고객사 관리','/console/customers',allowed(actor,'iam.manage')),('사용자 관리','/console/users',allowed(actor,'users.manage')),('인사 연동','/console/hr',allowed(actor,'users.manage')),
                     ('조직 · 권한 관리', '/console/access', allowed(actor,'iam.manage')),
                     ('역할 관리','/console/access?tab=roles',allowed(actor,'iam.manage')),
                     ('그룹 관리','/console/access?tab=groups',allowed(actor,'iam.manage')),
                     ('보안 관리','/console/security',allowed(actor,'security.manage')),('데이터 보관 · 파기','/console/retention',allowed(actor,'retention.manage')),
                     ('SSO 연동','/console/sso',allowed(actor,'security.manage')),
                     ('공통코드 관리', '/console/codes', allowed(actor,'code.read'))]),
    ]
    canonical = path
    for old, new in [('/admin/entities','/console/entities'),('/admin/plugins','/console/plugins'),
                     ('/admin/access','/console/access'),('/work/catalog','/console/catalog'),('/work/sla','/console/sla')]:
        if path == old or path.startswith(old+'/'):
            canonical = new + path[len(old):]
            break
    for title, icon, links in rows:
        visible = [dict(label=label, url=url, active=canonical==url or canonical.startswith(url+'/'))
                   for label,url,allowed in links if allowed and __import__('desk.menu_access',fromlist=['path_allowed']).path_allowed(actor,url)]
        if visible:
            groups.append({'title':title,'icon':icon,'links':visible})
    return groups


def person_flags(p):
    """Role and permission flags that decide which menus a person sees (shared by every page and the MENU portlet)."""
    from . import services as s, slm
    from .duties import process_manager
    roles = s.roles(p)
    return {'actor': p, 'roles': roles, 'org': p.organization, 'can_work': bool(s.group_ids(p)) or s.manager(p),
            'can_change': process_manager(p) or s.has_permission(p, 'service.work'),
            'can_slm': slm.reads(p),
            'can_cmdb': s.has_permission(p, 'resource.read') or s.has_permission(p, 'cmdb.manage'), 'can_license': s.has_permission(p, 'license.manage'),
            'is_admin': 'ORG_ADMIN' in roles, 'is_service_manager': s.manager(p), 'is_asset_manager': 'ASSET_MANAGER' in roles,
            'is_buyer': 'PROCUREMENT_MANAGER' in roles, 'is_stock_manager': 'STOCK_MANAGER' in roles,
            'can_purchase_request': bool(roles & {'PROCUREMENT_MANAGER', 'SERVICE_MANAGER'}),
            'can_stock_read': bool(roles & {'PROCUREMENT_MANAGER', 'STOCK_MANAGER'}),
            'can_contract_read': bool(roles & {'PROCUREMENT_MANAGER', 'ASSET_MANAGER'}),
            'delivery_can_read': s.has_permission(p, 'delivery.read')}
