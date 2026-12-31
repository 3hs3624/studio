import re
from django import template
register=template.Library()

@register.simple_tag
def menu_icon(name):
    """The drawing of a side menu group (desk/menu_icons.py); its name stands beside it in the button."""
    from django.utils.html import format_html
    from desk.menu_icons import ICONS
    return format_html('<svg class="nav-icon" width="20" height="20" viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="{}"/></svg>',ICONS.get(name,ICONS['folder'])[1])

@register.filter
def state_label(value):
    return {'NEW':'접수','ASSIGNED':'접수 · 배정됨','IN_PROGRESS':'처리','PENDING':'보류','RETURNED':'반려됨',
            'RESOLVED':'해결','CLOSED':'종료','PENDING_APPROVAL':'요청승인','APPROVED':'접수',
            'FULFILLED':'요청자 확인','REJECTED':'반려','CANCELLED':'취소','TRANSFERRED':'이관'}.get(value,value)

@register.filter
def sla_label(value):
    from desk.sla import GOAL_STATES
    return GOAL_STATES.get(value,value)

@register.filter
def goals(summary):return [('응답',summary['response']),('해결',summary['resolution'])]

def _moment(value):
    from django.utils.dateparse import parse_datetime
    from django.utils import timezone
    moment=parse_datetime(value) if isinstance(value,str) else value
    return timezone.localtime(moment) if moment else None

@register.filter
def local_time(value):
    """2026-12-28 21:05; the name of the time zone only where a customer lives in another one."""
    moment=_moment(value)
    if not moment:return '-'
    from desk.clock import elsewhere
    return f'{moment:%Y-%m-%d %H:%M}'+(f' ({moment:%Z})' if elsewhere() else '')

@register.filter
def local_input(value):
    """The value of a datetime-local input: 2026-12-28T21:05."""
    moment=_moment(value)
    return f'{moment:%Y-%m-%dT%H:%M}' if moment else ''

@register.filter
def local_date(value):
    if isinstance(value,str) and len(value)==10:return value
    moment=_moment(value)
    return f'{moment:%Y-%m-%d}' if moment else '-'

@register.filter
def local_seconds(value):
    """Histories and access logs keep the seconds."""
    moment=_moment(value)
    return f'{moment:%Y-%m-%d %H:%M:%S}' if moment else '-'

@register.filter
def ago(value):
    """3분 전, within a day; notices and comments only. The template shows the moment itself on hover."""
    from django.utils import timezone
    moment=_moment(value)
    if not moment:return '-'
    seconds=(timezone.now()-moment).total_seconds()
    if not 0<=seconds<86400:return local_time(value)
    return '방금' if seconds<60 else f'{int(seconds//60)}분 전' if seconds<3600 else f'{int(seconds//3600)}시간 전'

@register.filter
def report_lines(block):
    from desk.slm_report import drawn
    return drawn(block)

@register.filter
def figure(value):
    """1,234. A text stays as it is, so a number of a record or a year never gets a comma."""
    if value is None or value=='':return '-'
    if isinstance(value,bool) or isinstance(value,str):return value
    return f'{value:,}'

@register.filter
def money(value,currency='KRW'):
    from decimal import Decimal, InvalidOperation
    if value is None or value=='':return '-'
    try:amount=Decimal(str(value))
    except InvalidOperation:return value
    return f'{amount:,.0f}원' if (currency or 'KRW')=='KRW' else f'{currency} {amount:,.2f}'

@register.filter
def ratio(value):
    """One decimal; nothing to measure is not zero."""
    return '대상 없음' if value is None or value=='' else f'{float(value):.1f}%'

@register.filter
def unread(value):return '99+' if value and value>99 else value

@register.filter
def asset_label(value):
    return {'UNVERIFIED':'입고','STOCK':'재고','IN_USE':'사용','IN_REPAIR':'수리','RETURNED':'반납','RETIRED':'폐기','CANCELLED':'입고 취소','CANCEL':'입고 취소',
        'REASSIGN':'사용자 변경','ACCEPT':'인수 확인','LOSE':'분실 신고','FOUND':'찾음',
        'REPAIR':'수리 시작','REPAIRED':'수리 완료','CHECK':'반납 확인',
        'REGISTER':'등록','UPDATE':'정보 수정','VERIFY':'입고 확인','ISSUE':'지급','RETURN':'반납',
        'MOVE':'위치 이동','RETIRE':'폐기 처리'}.get(value,value)

@register.filter
def role_label(value):
    return {'SERVICE_MANAGER':'서비스 관리자','AGENT':'처리 담당자','INTAKE':'접수 담당','POLICY_APPROVER':'정책 승인자','ORG_ADMIN':'시스템 관리자','DEVELOPER':'개발자','SOLUTION_OPERATOR':'솔루션 운영자',
            'RESOURCE_READER':'자산·구성 조회','ASSET_MANAGER':'자산 관리자','PROCUREMENT_MANAGER':'구매 관리자','STOCK_MANAGER':'재고 관리자','CHANGE_MANAGER':'변경 관리자','CONFIGURATION_MANAGER':'구성 관리자','LICENSE_MANAGER':'라이선스 관리자',
            'PROBLEM_MANAGER':'문제 관리자','RELEASE_MANAGER':'릴리스 관리자','KNOWLEDGE_REVIEWER':'지식 검토자','SERVICE_OWNER':'서비스 책임자','RESULT_ENTRY':'실적 입력자','STANDARD_MANAGER':'표준 관리자'}.get(value,value)

@register.filter
def purchase_label(value):
    return {'PENDING':'승인 대기','APPROVED':'승인 완료','REJECTED':'반려','ORDERED':'발주 확정',
        'CANCELLED':'취소','DRAFT':'초안','PART_RECEIVED':'부분 입고','RECEIVED':'입고 완료'}.get(value,value)

@register.filter
def tracking_label(value): return {'BULK':'수량 품목','SERIALIZED':'일련번호 장비'}.get(value,value)

@register.filter
def movement_label(value): return {'RECEIPT':'입고','ISSUE':'출고·지급','RETURN':'반납 입고','TRANSFER':'창고 이동','RETIRE':'폐기 출고','ADJUST_IN':'실사 조정 입고','ADJUST_OUT':'실사 조정 출고','VENDOR_RET':'공급업체 반품'}.get(value,value)


@register.filter
def change_label(value):
    """Labels for problem/change/release statuses, change types and risk levels."""
    from desk.change_views import STATUS_LABELS, TYPE_LABELS, RISK_LABELS
    return {**STATUS_LABELS, **TYPE_LABELS, **RISK_LABELS, 'SUCCESSFUL': '성공', 'FAILED': '실패', 'PARTIAL': '부분 성공',
            'PENDING': '대기', 'APPROVED': '승인', 'OPEN': '대기', 'IN_PROGRESS': '작업 중', 'DONE': '완료', 'PUBLISHED': '게시', 'RETIRED': '폐기', 'ACTIVE': '적용 중'}.get(value, value)


@register.filter
def cmdb_label(value):
    return {'ACTIVE': '가동', 'INACTIVE': '중지', 'RETIRED': '폐기', 'MERGED': '병합됨', 'AMBIGUOUS': '식별 모호', 'ATTRIBUTE': '속성 충돌',
            'DUPLICATE': '중복 의심', 'DEPENDS_ON': '의존', 'RUNS_ON': '실행 기반', 'USES': '사용', 'HOSTED_BY': '호스팅', 'CONNECTS_TO': '연결',
            'NEW': '새 항목', 'RELATION': '관계 차이', 'FAILED': '수집 실패', 'MISSING': '확인 안 됨', 'CHECK': '확인에서 차이', 'MANUAL': '수동 입력'}.get(value, value)


@register.filter
def contract_label(value):
    return {'ACTIVE': '유효', 'EXPIRING': '만료 임박', 'EXPIRED': '만료', 'PLANNED': '시작 전', 'RENEWED': '갱신됨'}.get(value, value)


@register.filter
def count_label(value):
    return {'OPEN': '진행 중', 'POSTED': '반영 완료', 'CANCELLED': '취소'}.get(value, value)


@register.filter
def weekday_label(value):
    return '월화수목금토일'[value] + '요일' if isinstance(value, int) and 0 <= value <= 6 else ''


@register.filter
def json_attr(value):
    """JSON for an HTML attribute value (autoescaped by the template)."""
    import json
    return json.dumps(value, ensure_ascii=False)


@register.filter
def none_text(value):
    """An empty block says "없음" (G-39, G-72); what a text tells to do next stays behind it."""
    text = str(value or '')
    return re.sub(r'^[^.]*없습니다\.(?=\s|$)', lambda m: '없음' if m.end() == len(text) else '없음.', text)

@register.inclusion_tag('desk/workflow-diagram.html')
def workflow_diagram(model):
    """Workflow drawn as cards (ADR-103); the page also loads desk/workflow-diagram.js."""
    return {'model':model}
