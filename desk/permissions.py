from .access_cache import cached
"""Fixed capability catalogue; operators compose roles, never executable rules."""
PERMISSIONS = {
 'integration.manage':('API·데이터 연계 관리','조직'),'integration.invoke':('게시 API 호출','허용된 API'),
 'workflow.manage':('워크플로우·결재선 구성','조직'),'workflow.review':('워크플로우 독립 검토','조직'),'workflow.use':('워크플로우 업무·결재 처리','본인·할당 건'),
 'delivery.read':('소스·배포 현황 조회','조직'),'delivery.manage':('소스·배포 현황 수신','조직'),
 'console.access':('운영 콘솔 접근','조직'),
 'policy.approve':('운영 정책 값 승인','조직'),'standard.review':('표준 예외 검토·승인','조직'),
 'config.manage':('업무 객체·조건식·에스컬레이션 구성','조직'),
 'entity.read':('엔티티 조회','조직'),'entity.write':('엔티티 구성·게시·데이터 등록','조직'),
 'plugin.read':('플러그인 조회','조직'),'plugin.configure':('플러그인 설정','조직'),'plugin.execute':('플러그인 실행·번호 발급','조직'),
 'code.read':('공통코드 조회','조직'),'code.write':('공통코드 구성','조직'),
 'asset.read':('자산 전체 조회','조직'),'asset.manage':('자산 등록·변경','조직'),
 'resource.read':('구성항목 전체 조회','조직'),'cmdb.manage':('CMDB 구성·대사·기준선 관리','조직'),'license.manage':('소프트웨어 사용권·라이선스 대사 관리','조직'),'report.manage':('전체 보고서 관리','조직'),
 'service.work':('소속 그룹 업무 처리','그룹·담당 건'),'service.receive':('소속 그룹의 신규 건 접수','그룹·신규 장애'),'service.manage':('서비스 운영 관리','조직'),
 'procurement.manage':('구매 관리','조직'),'change.manage':('문제·변경·릴리스 관리·변경 승인','조직'),'inventory.manage':('재고 관리','조직'),
 'problem.manage':('문제 관리','조직'),'release.manage':('릴리스 관리','조직'),'knowledge.review':('지식 검토·공개','조직'),
 'sla.confirm':('SLA 계약 적용·평가 확정','조직'),'sla.enter':('SLA 실적 입력','조직'),
 'account.switch':('통합테스트 계정 전환(temp-admin 전용)','조직'),
 'users.manage':('사용자·개인정보 관리','조직'),'iam.manage':('역할·그룹 관리','조직'),'security.manage':('보안 정책 관리','조직'),'retention.manage':('데이터 보존 지정·파기 확인','조직'),
}
CORE = {'config.manage','integration.manage','integration.invoke','workflow.manage','workflow.review','delivery.read','delivery.manage','console.access','entity.read','entity.write','plugin.read','plugin.configure','plugin.execute','code.read','code.write'}
BUILTIN = {
 'EVERYONE':{'workflow.use'},
 'ORG_ADMIN': CORE | {'users.manage','iam.manage','security.manage','report.manage','retention.manage','account.switch'},
 'DEVELOPER': CORE, 'SOLUTION_OPERATOR': CORE,
 'SERVICE_MANAGER': {'service.manage','change.manage','console.access'}, 'AGENT': {'service.work'}, 'INTAKE': {'service.work','service.receive'},
 'CHANGE_MANAGER': {'change.manage'}, 'POLICY_APPROVER': {'policy.approve','console.access'},
 'CONFIGURATION_MANAGER': {'resource.read','cmdb.manage'},
 'LICENSE_MANAGER': {'license.manage'},
 'RESOURCE_READER': {'asset.read','resource.read'}, 'ASSET_MANAGER': {'asset.read','asset.manage'},
 'PROCUREMENT_MANAGER': {'procurement.manage'}, 'STOCK_MANAGER': {'inventory.manage'},
 # duties that others stand in for while nobody has the role (duties.py)
 'PROBLEM_MANAGER': {'problem.manage'}, 'RELEASE_MANAGER': {'release.manage'}, 'KNOWLEDGE_REVIEWER': {'knowledge.review'},
 'SERVICE_OWNER': {'sla.confirm'}, 'RESULT_ENTRY': {'sla.enter'},
 'STANDARD_MANAGER': {'standard.review','console.access'},
}
ALIASES = {'service.manage':'SERVICE_MANAGER','service.work':'AGENT','asset.manage':'ASSET_MANAGER',
           'asset.read':'ASSET_READER','resource.read':'CI_READER','procurement.manage':'PROCUREMENT_MANAGER','change.manage':'CHANGE_MANAGER','cmdb.manage':'CONFIGURATION_MANAGER','license.manage':'LICENSE_MANAGER','inventory.manage':'STOCK_MANAGER'}


def custom_grants(person):
    from .models import CustomRoleGrant
    return CustomRoleGrant.objects.filter(person=person,organization_id=person.organization_id,active=True,role__active=True)


@cached('effective')
def effective(person):
    from .access_graph import role_rows,role_capabilities
    from .menu_access import mapped_capabilities,console_access
    value=set()
    for row in role_rows(person):value.update(role_capabilities(person.organization,row['key'])|mapped_capabilities(person.organization,row['key']))
    if not console_access(person):value.discard('console.access')
    return value


def allowed(person, permission):
    return permission in effective(person)


def require(person, permission):
    if not allowed(person,permission):
        from .services import fail
        fail('FORBIDDEN','해당 기능에 대한 권한이 없습니다.',403)


def people_with(organization,permission):
    from .models import Person
    people=Person.objects.filter(organization=organization,active=True,user__is_active=True)
    ids=[person.id for person in people if allowed(person,permission)]
    return people.filter(id__in=ids)
