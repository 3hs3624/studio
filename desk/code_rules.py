"""Naming rules for the codes operators type themselves (ADR-091).

A rule is one system property per target (`code_rule.<target>`): "format | example". The ASCII start of the format is the
prefix; `#` after it stands for a serial number of that many digits ("CUS-### | CUS-001"). What a code may contain is not
configurable: the pattern here repeats what the service of the target accepts, and that service stays the one that decides
on saving.

A code that exists is always refused, also when it is no longer in use (C-45, ADR-094). Whether a new code has to follow the
rule is the property `code_rule.enforce`: without it the rule is advice. `guard`, called by the command pipeline, looks at
new codes only; codes that exist stay as they are, and packages bring their own.
"""
import json
import re
import unicodedata

from . import services as s

UPPER, UPPER2 = r'[A-Z][A-Z0-9_]{0,39}', r'[A-Z][A-Z0-9_]{1,39}'
LOWER, SLUG = r'[a-z][a-z0-9_]{0,39}', r'[a-z0-9][a-z0-9\-]{1,39}'
LEVEL, COLLECT, CATALOG, CUSTOMER, FREE = r'[A-Z0-9][A-Z0-9_\-]{1,39}', r'[A-Z0-9_\-]{2,40}', r'[A-Z][A-Z0-9_\-]{0,39}', r'[A-Z][A-Z0-9_\-]{1,29}', r'.{1,80}'
ALLOWED = {
    UPPER: '영문 대문자로 시작, 대문자·숫자·밑줄(_), 40자 이내', UPPER2: '영문 대문자로 시작, 대문자·숫자·밑줄(_), 2~40자',
    LOWER: '영문 소문자로 시작, 소문자·숫자·밑줄(_), 40자 이내', SLUG: '영문 소문자·숫자·하이픈(-), 2~40자',
    LEVEL: '영문 대문자·숫자·밑줄(_)·하이픈(-), 2~40자', COLLECT: '영문 대문자·숫자·밑줄(_)·하이픈(-), 2~40자',
    CATALOG: '영문 대문자로 시작, 대문자·숫자·밑줄(_)·하이픈(-), 40자 이내', CUSTOMER: '영문 대문자로 시작, 대문자·숫자·밑줄(_)·하이픈(-), 2~30자',
    FREE: '80자 이내. 영문 대문자·숫자·밑줄(_)·하이픈(-) 권장',
}
FIXED, EDITABLE = '저장한 뒤에는 바꿀 수 없습니다.', '저장한 뒤에도 바꿀 수 있습니다.'


def _t(label, format, example, pattern, capability, model='', note=FIXED, reuse=''):
    """model: where a code is looked up ('' = unique only inside its parent, not checked here).
    reuse: what happens when the code exists, for screens where that is allowed."""
    return dict(label=label, format=format, example=example, pattern=pattern, capability=capability, model=model, note=note, reuse=reuse)


TARGETS = {
    'workflow': _t('워크플로우', 'WF_업무_용도', 'WF_SR_NORMAL', UPPER, 'workflow.manage', 'ProcessDefinition'),
    'approval_line': _t('결재선', 'APR_업무_용도', 'APR_SR_DEPT', UPPER, 'workflow.manage', 'ProcessDefinition'),
    'screen': _t('화면', 'SCR_업무_용도', 'SCR_INC_REGISTER', UPPER, 'workflow.manage', 'ProcessDefinition'),
    'object_list': _t('목록', 'LST_업무_용도', 'LST_INC_OPEN', UPPER, 'config.manage', 'ObjectList'),
    'data_restriction': _t('데이터 제한', 'RST_업무_대상', 'RST_INC_DEPT', UPPER, 'config.manage', 'DataRestriction'),
    'start_center': _t('시작 센터', 'SC_대상_용도', 'SC_SERVICE_DESK', UPPER, 'config.manage', 'StartCenter'),
    'group': _t('그룹', 'GRP_조직_역할', 'GRP_INFRA_OPERATOR', UPPER, 'iam.manage', 'Group', note=EDITABLE),
    'role': _t('역할', 'ROLE_업무_권한', 'ROLE_SR_APPROVER', UPPER, 'iam.manage', 'RoleDefinition'),
    'department': _t('부서', '본부_팀', 'IT_INFRA', UPPER, 'iam.manage', 'Department'),
    'customer': _t('고객사', '고객사약어', 'ACME', CUSTOMER, 'iam.manage', 'Tenant', note=EDITABLE),
    'code_group': _t('공통코드 그룹', 'CD_업무_항목', 'CD_INC_CATEGORY', UPPER, 'code.write', 'CommonCodeGroup'),
    'code_item': _t('공통코드 값', '값의뜻', 'NETWORK', UPPER, 'code.write'),
    'catalog': _t('서비스 카탈로그', 'SVC_분야_서비스', 'SVC_PC_LAPTOP', CATALOG, 'service.manage', 'CatalogItem', reuse='이미 있는 코드입니다. 게시하면 그 서비스의 새 버전이 됩니다.'),
    'service_ci': _t('대상 서비스 번호', 'SVC_업무', 'SVC_HR', FREE, 'cmdb.manage', 'ConfigurationItem'),
    'entity': _t('엔티티', '업무_대상', 'VENDOR_RISK', UPPER, 'entity.write', 'EntityDefinition'),
    'application': _t('업무 앱', '업무_대상', 'VENDOR_RISK', UPPER, 'config.manage', 'MetaApp'),
    'field_key': _t('항목 식별자', '대상_항목', 'desired_date', LOWER, ''),
    'relationship': _t('관계 키', '대상_관계', 'related_assets', LOWER, ''),
    'domain': _t('도메인', 'DOM_업무_항목', 'DOM_ASSET_DISK', UPPER2, 'config.manage', 'MetaDomain'),
    'condition': _t('조건식', 'COND_업무_조건', 'COND_INC_URGENT', UPPER, 'config.manage', 'ConditionDefinition'),
    'escalation': _t('에스컬레이션', 'ESC_업무_조건', 'ESC_INC_DELAY', UPPER, 'config.manage', 'Escalation'),
    'action': _t('액션', 'ACT_업무_동작', 'ACT_INC_NOTICE', UPPER, 'config.manage', 'ActionDefinition'),
    'template': _t('커뮤니케이션 템플릿', 'TPL_업무_용도', 'TPL_INC_ASSIGN', UPPER, 'config.manage', 'CommTemplate'),
    'decision_table': _t('결정 테이블', 'DT_업무_결정', 'DT_INC_ASSIGN', UPPER, 'service.manage', 'DecisionTable'),
    'transition': _t('상태 전이', 'TO_상태', 'TO_VENDOR_WAIT', UPPER2, ''),
    'status_value': _t('세부 상태', '상태_사유', 'WAIT_CUSTOMER', UPPER2, ''),
    'report': _t('보고서', 'RPT_업무_내용', 'RPT_INC_WEEKLY', UPPER, '', 'ReportDefinition'),
    'object_structure': _t('객체 구조', 'OS_업무_방향', 'OS_INC_OUT', UPPER, 'integration.manage', 'ObjectStructure'),
    'publish_channel': _t('발행 채널', 'PUB_업무_대상', 'PUB_INC_ERP', UPPER, 'integration.manage', 'PublishChannel'),
    'external_system': _t('외부 시스템', 'EXT_시스템', 'EXT_ERP', UPPER, 'integration.manage', 'ExternalSystem'),
    'integration': _t('API 연계', 'API_시스템_기능', 'API_ERP_ORDER', UPPER, 'integration.manage', 'IntegrationDefinition'),
    'pipeline': _t('배포 파이프라인', 'PL_도구_환경', 'PL_JENKINS_PROD', UPPER2, 'integration.manage', 'PipelineConnector'),
    'vuln_feed': _t('취약점 수신 경로', 'VF_점검도구', 'VF_NESSUS', UPPER, 'integration.manage', 'VulnFeed'),
    'sso_provider': _t('SSO 식별자', '회사-용도', 'corp-azure', SLUG, 'security.manage', 'IdentityProvider'),
    'intake_channel': _t('접수 채널', 'INT_종류_용도', 'INT_MAIL_HELPDESK', COLLECT, 'service.manage', 'IntakeChannel'),
    'cmdb_source': _t('수집 출처', 'SRC_도구', 'SRC_SCCM', UPPER, 'cmdb.manage', 'DiscoverySource'),
    'cmdb_collector': _t('수집기', 'COL_도구_환경', 'COL_ANSIBLE_PROD', COLLECT, 'cmdb.manage', 'DiscoveryCollector'),
    'sla_contract': _t('SLA 계약', 'SLA_고객_서비스', 'SLA_ACME_INFRA', LEVEL, 'service.manage', 'SlaContract', note='다음 차수의 계약도 같은 코드를 씁니다.'),
    'sla_kpi': _t('KPI', 'KPI_업무_지표', 'KPI_INC_ONTIME', LEVEL, 'service.manage', 'SlaKpiDefinition'),
    'contract': _t('계약', 'CT_연도_업체', 'CT_2026_ACME', FREE, 'procurement.manage', 'Contract'),
    'supplier': _t('공급업체', 'SUP_업체', 'SUP_ACME', FREE, 'procurement.manage', 'Supplier'),
    'stockroom': _t('창고', 'WH_위치', 'WH_SEOUL', FREE, 'inventory.manage', 'Stockroom'),
    'stock_item': _t('재고 품목', 'ITEM_분류_품목', 'ITEM_CABLE_USB', FREE, 'inventory.manage', 'StockItem'),
}
GLOBAL = ('IdentityProvider',)  # unique in the whole installation, field `slug`
SERIAL = re.compile(r'#{2,8}')  # the whole format after the prefix
# operation -> target: the commands that take a code people type, in the field `code` unless FIELD says otherwise
GUARDED = {
    'cus_create': 'customer', 'cus_update': 'customer', 'manage_group_save': 'group', 'manage_role_save': 'role', 'manage_org_department': 'department', 'code_group': 'code_group',
    'catalog_publish': 'catalog', 'cond_save': 'condition', 'dt_create': 'decision_table', 'sc_create': 'start_center', 'pub_structure_create': 'object_structure', 'pub_channel_create': 'publish_channel',
    'xs_create': 'external_system', 'rpt_save': 'report', 'slm_create': 'sla_contract', 'slm_kpidef_create': 'sla_kpi', 'buy_supplier': 'supplier', 'buy_contract': 'contract', 'buy_contract_renew': 'contract',
    'stock_room': 'stockroom', 'stock_item': 'stock_item', 'entity_save': 'entity', 'cmdb_source': 'cmdb_source', 'dc_create': 'cmdb_collector', 'in_create': 'intake_channel', 'vf_save': 'vuln_feed',
    'pl_save': 'pipeline', 'int_save': 'integration', 'sso_provider': 'sso_provider', 'flow_save': '', 'cmdb_ci_create': 'service_ci',
}
FIELD = {'cmdb_ci_create': 'ci_no', 'sso_provider': 'slug'}
FLOWS = {'WORKFLOW': 'workflow', 'APPROVAL': 'approval_line', 'SCREEN': 'screen'}
# the same command changes what has the code already, or (slm_create) goes on with the code of a first draft that was cancelled
UPSERTS = ('catalog_publish', 'cond_save', 'entity_save', 'cmdb_source', 'slm_create')

# Korean word -> code word, longest match first. '' = says nothing in a code. Organizations add theirs in `code_rule.terms`.
TERMS = {
    '서비스 요청': 'SR', '서비스요청': 'SR', '서비스데스크': 'SERVICE_DESK', '서비스': 'SVC', '요청': 'REQ', '장애': 'INC', '인시던트': 'INC', '문제': 'PRB', '변경': 'CHG',
    '릴리스': 'REL', '배포': 'DEPLOY', '작업지시': 'WO', '작업': 'WORK', '자산': 'ASSET', '구성항목': 'CI', '구성': 'CONFIG', '지식': 'KB', '계약': 'CONTRACT', '구매': 'PURCHASE', '발주': 'PO',
    '예산': 'BUDGET', '재고': 'STOCK', '공급업체': 'SUPPLIER', '업체': 'VENDOR', '협력사': 'PARTNER', '고객사': 'CUSTOMER', '고객': 'CUSTOMER', '라이선스': 'LICENSE',
    '부서장': 'DEPT_HEAD', '부서': 'DEPT', '본부': 'HQ', '팀장': 'TEAM_LEAD', '팀': 'TEAM', '담당자': 'OWNER', '담당': 'OWNER', '관리자': 'MANAGER', '승인자': 'APPROVER', '승인': 'APPROVAL', '결재': 'APPROVAL',
    '운영자': 'OPERATOR', '운영': 'OPS', '개발자': 'DEVELOPER', '개발': 'DEV', '검증': 'TEST', '검토': 'REVIEW', '요청자': 'REQUESTER', '사용자': 'USER', '임원': 'EXEC', '대표': 'CEO',
    '인사': 'HR', '재무': 'FINANCE', '회계': 'ACCOUNT', '총무': 'GA', '영업': 'SALES', '기술': 'TECH', '지원': 'SUPPORT', '솔루션': 'SOLUTION', '클라우드': 'CLOUD', '기획': 'PLAN',
    '인프라': 'INFRA', '네트워크': 'NETWORK', '서버': 'SERVER', '데이터베이스': 'DB', '데이터': 'DATA', '보안': 'SECURITY', '시스템': 'SYSTEM', '애플리케이션': 'APP', '응용': 'APP', '스토리지': 'STORAGE',
    '백업': 'BACKUP', '취약점': 'VULN', '권한': 'ACCESS', '계정': 'ACCOUNT', '비밀번호': 'PASSWORD', '메일': 'MAIL', '이메일': 'EMAIL', '전화': 'PHONE', '포털': 'PORTAL', '노트북': 'LAPTOP',
    '모니터': 'MONITOR', '프린터': 'PRINTER', '장비': 'DEVICE', '소프트웨어': 'SW', '하드웨어': 'HW', '케이블': 'CABLE', '모바일': 'MOBILE',
    '긴급': 'URGENT', '일반': 'NORMAL', '표준': 'STD', '중요': 'MAJOR', '기본': 'BASIC', '신규': 'NEW', '등록': 'REGISTER', '접수': 'RECEIVE', '처리': 'PROCESS', '종료': 'CLOSE', '완료': 'DONE',
    '신청': 'REQUEST', '지급': 'ISSUE', '반납': 'RETURN', '교체': 'REPLACE', '설치': 'INSTALL', '폐기': 'DISPOSE', '점검': 'CHECK', '배정': 'ASSIGN', '이관': 'TRANSFER', '전파': 'BROADCAST', '알림': 'NOTICE',
    '지연': 'DELAY', '초과': 'OVERDUE', '임박': 'DUE_SOON', '대기': 'WAIT', '미처리': 'OPEN', '진행': 'PROGRESS', '분류': 'CATEGORY', '유형': 'TYPE', '종류': 'KIND', '상태': 'STATUS',
    '우선순위': 'PRIORITY', '원인': 'CAUSE', '결과': 'RESULT', '희망': 'DESIRED', '일자': 'DATE', '일시': 'AT', '날짜': 'DATE', '금액': 'AMOUNT', '수량': 'QTY', '사유': 'REASON', '위치': 'LOCATION',
    '현황': 'STATUS', '통계': 'STATS', '추이': 'TREND', '일간': 'DAILY', '주간': 'WEEKLY', '월간': 'MONTHLY', '연간': 'YEARLY', '만족도': 'SATISFACTION', '준수율': 'ONTIME', '가동률': 'UPTIME', '평균': 'AVG',
    '위험': 'RISK', '연계': 'LINK', '수신': 'IN', '발행': 'OUT', '송신': 'OUT', '수집': 'COLLECT', '중앙': 'MAIN', '본사': 'HQ', '지사': 'BRANCH', '창고': 'STORE', '서울': 'SEOUL', '부산': 'BUSAN',
    '관리': '', '정의': '', '전용': '', '용': '', '및': '', '의': '',
}
_INITIAL = 'G KK N D TT R M B PP S SS  J JJ CH K T P H'.split(' ')
_VOWEL = 'A AE YA YAE EO E YEO YE O WA WAE OE YO U WO WE WI YU EU UI I'.split(' ')
_FINAL = ' K K K N N N T L K M L L L P L M P P T T NG T T K T P T'.split(' ')


def _romanize(text):
    out = ''
    for ch in text:
        n = ord(ch) - 0xAC00
        if 0 <= n < 11172: out += _INITIAL[n // 588] + _VOWEL[n % 588 // 28] + _FINAL[n % 28]
    return out


def rule_parts(raw):
    """'APR_업무_용도 | APR_SR_DEPT' -> (format, example), or None."""
    format, bar, example = str(raw).partition('|')
    format, example = format.strip(), example.strip()
    return (format, example) if bar and format and example and len(raw) <= 200 else None


def prefix_of(format):
    """The ASCII start up to its last separator: 'APR_업무' -> 'APR_', '본부_팀' -> ''."""
    head = re.match(r'[A-Za-z0-9_-]*', format).group()
    return head[:max(head.rfind('_'), head.rfind('-')) + 1]


def digits_of(format):
    """How many digits the serial number of the format has; 0 when it is written in words."""
    rest = format[len(prefix_of(format)):]
    return len(rest) if SERIAL.fullmatch(rest) else 0


def follows(format, code):
    prefix, digits = prefix_of(format), digits_of(format)
    return bool(re.fullmatch(re.escape(prefix) + r'[0-9]{%d}' % digits, code)) if digits else code.startswith(prefix) and len(code) > len(prefix)


def valid_rule(target, raw):
    parts = rule_parts(raw)
    if parts and '#' in parts[0] and not digits_of(parts[0]): return False
    return bool(parts and re.fullmatch(TARGETS[target]['pattern'], parts[1]) and follows(*parts))


def terms_of(raw):
    """'결재=APR, 서비스데스크=DESK' -> dict, or None. An empty right side drops the word."""
    found = {}
    for pair in filter(None, (x.strip() for x in str(raw).split(','))):
        word, equals, code = pair.partition('=')
        word, code = word.strip(), code.strip().upper()
        if not word or not equals or not re.fullmatch(r'[A-Z0-9_]{0,20}', code): return None
        found[word] = code
    return found


def properties():
    """Entries of metadata.PROPERTIES."""
    rows = {f'code_rule.{key}': dict(label=f"{t['label']} 코드 규칙", category='코드 작명 규칙', type='code_rule', target=key, default=f"{t['format']} | {t['example']}",
                                     description=f"'형식 | 예시'로 적습니다. 형식의 첫 한글 앞 영문이 접두어이고, 접두어 뒤에 #을 자릿수만큼 쓰면 일련번호입니다(CUS-### | CUS-001). 쓸 수 있는 문자: {ALLOWED[t['pattern']]}.") for key, t in TARGETS.items()}
    rows['code_rule.enforce'] = dict(label='코드 규칙 지키기', category='코드 작명 규칙', type='boolean', default=False,
                                     description='사용하면 새로 저장하는 코드가 규칙의 접두어와 자릿수를 따라야 합니다. 사용하지 않으면 규칙은 권장입니다. 이미 만든 코드는 그대로 두고, 이미 있는 코드는 언제나 다시 쓸 수 없습니다.')
    rows['code_rule.terms'] = dict(label='코드 추천 용어', category='코드 작명 규칙', type='code_terms', default='',
                                   description="이름으로 코드를 추천할 때 쓰는 우리 조직의 용어입니다. '용어=약어'를 쉼표로 잇습니다(예: 그룹웨어=GW, 전산실=IT). 제품에 들어 있는 용어보다 먼저 씁니다.")
    return rows


def _split(raw):
    format, example = rule_parts(raw)
    prefix = prefix_of(format)
    return dict(prefix=prefix, rest=format[len(prefix):], example=example)


def _case(target):
    pattern = TARGETS[target]['pattern']
    return 'lower' if pattern in (LOWER, SLUG) else '' if pattern == FREE else 'upper'


def settings_rows(rows):
    """The rules among metadata.properties() for the settings screen, prefix, format and example apart, by the name of the target."""
    found = []
    for r in rows:
        if r['type'] != 'code_rule': continue
        key = r['key'].partition('.')[2]
        t = TARGETS[key]
        found.append(dict(r, target=t['label'], **_split(r['value']), data=json.dumps(dict(
            target=t['label'], now=_split(r['value']), default=_split(r['default']), customized=r['customized'], allowed=ALLOWED[t['pattern']],
            pattern=t['pattern'], case=_case(key), joiner='-' if t['pattern'] == SLUG else '_'), ensure_ascii=False)))
    return sorted(found, key=lambda r: r['target'])


def rule(organization, key):
    from .metadata import prop
    t = TARGETS[key]
    format, example = rule_parts(prop(organization, f'code_rule.{key}'))
    digits = digits_of(format)
    return dict(target=key, label=t['label'], format=f'{prefix_of(format)}숫자 {digits}자리' if digits else format, example=example, prefix=prefix_of(format), digits=digits, enforced=prop(organization, 'code_rule.enforce'), rule=format, allowed=ALLOWED[t['pattern']], note=t['note'], case=_case(key))


def words(name, terms):
    """Code words of a name: ASCII stays, known Korean words are translated, the rest is written in Latin letters."""
    known = sorted(terms, key=len, reverse=True)
    text, out, rest = unicodedata.normalize('NFC', name), [], ''
    i = 0
    while i < len(text):
        match = next((w for w in known if text.startswith(w, i)), None)
        # a one-letter word counts only at the end of a word ('노트북용'), so that it does not cut names apart ('용산')
        if match and len(match) == 1 and i + 1 < len(text) and text[i + 1].isalnum(): match = None
        latin = re.match(r'[A-Za-z0-9]+', text[i:])
        if match or latin or not text[i].isalnum():
            out.append(_romanize(rest)); rest = ''
        if match: out.append(terms[match]); i += len(match)
        elif latin: out.append(latin.group().upper()); i += latin.end()
        else:
            if text[i].isalnum(): rest += text[i]
            i += 1
    out.append(_romanize(rest))
    return [w for w in out if w]


def _rows(organization, key):
    from . import models
    name = TARGETS[key]['model']
    if not name: return None, 'code'
    rows = getattr(models, name)._base_manager.all()
    if name in GLOBAL: return rows, 'slug'
    return rows.filter(organization=organization), 'ci_no' if name == 'ConfigurationItem' else 'code'


def exists(organization, key, code):
    if key == 'role':
        from .permissions import BUILTIN
        if code in BUILTIN: return True
    rows, field = _rows(organization, key)
    return rows is not None and rows.filter(**{field: code}).exists()


def suggest(organization, key, name):
    """A free code for the name that follows the rule, or '' when the name gives nothing to work with."""
    from .metadata import prop
    t, r = TARGETS[key], rule(organization, key)
    if r['digits']: return _next(organization, key, r)
    terms = {**TERMS, **{w: '' for w in t['label'].split()}, **(terms_of(prop(organization, 'code_rule.terms')) or {})}
    found = words(name, terms) or words(name, {k: v for k, v in terms.items() if v})
    prefix, joiner = r['prefix'], '-' if t['pattern'] == SLUG else '_'
    head = prefix.rstrip('_-').upper()
    if head and found and found[0] == head: found = found[1:]  # '결재선 APR 부서' does not become APR_APR_
    if not found: return ''
    limit = 30 if t['pattern'] == CUSTOMER else 40
    def build(tail=''):
        body, room = '', limit - len(prefix) - len(tail)
        for word in '_'.join(found).split('_'):
            longer = body + joiner + word if body else word
            if len(longer) > room: break
            body = longer
        code = prefix + (body or found[0][:room]) + tail
        if r['case'] == 'lower': code = code.lower()
        return code
    code = build()
    if not re.fullmatch(t['pattern'], code): return ''  # e.g. a name that starts with a digit where the rule has no prefix
    if t['reuse'] or not exists(organization, key, code): return code
    return next((c for c in (build(f'{joiner}{n}') for n in range(2, 100)) if not exists(organization, key, c)), '')


def _next(organization, key, r):
    """The number after the highest one in use; numbers that were skipped stay unused."""
    rows, field = _rows(organization, key)
    used = [] if rows is None else [int(code[len(r['prefix']):]) for code in rows.filter(**{f'{field}__startswith': r['prefix']}).values_list(field, flat=True) if follows(r['rule'], code)]
    number = max(used, default=0) + 1
    return '' if number >= 10 ** r['digits'] else f"{r['prefix']}{number:0{r['digits']}d}"


def check(organization, key, code):
    """state: ok, warn (against the naming rule, can be saved), error (will be refused). `short` fits on the label line."""
    t, r = TARGETS[key], rule(organization, key)
    if r['case'] == 'upper': code = code.upper()
    answer = lambda state, short, message: dict(state=state, short=short, message=message)
    if not re.fullmatch(t['pattern'], code): return answer('error', '형식 오류', f"쓸 수 없는 형식입니다. {t['label']} 코드: {ALLOWED[t['pattern']]}.")
    if key == 'domain' and code.startswith('CC_'): return answer('error', 'CC_ 사용 불가', 'CC_로 시작하는 코드는 공통코드 도메인이 씁니다.')
    if key == 'cmdb_source' and code == 'MANUAL': return answer('error', '예약된 코드', 'MANUAL은 직접 입력을 뜻하는 예약어입니다.')
    if exists(organization, key, code):
        return answer('warn', '기존 코드', t['reuse']) if t['reuse'] else answer('error', '이미 있는 코드', '이미 있는 코드입니다. 다른 코드를 입력하십시오.')
    if not follows(r['rule'], code):
        short = f"{r['prefix']}숫자 {r['digits']}자리" if r['digits'] else r['prefix']
        said = f"작명 규칙은 {short}{'입니다' if r['digits'] else '로 시작합니다'}(예: {r['example']})."
        return answer('error', f'{short} 필요', f'{said} 규칙에 맞게 입력하십시오.') if r['enforced'] else answer('warn', f'{short} 권장', f'{said} 그대로 저장할 수는 있습니다.')
    return answer('ok', '사용 가능' if t['model'] else '형식 확인', '작명 규칙에 맞는 코드입니다.')


# ---- commands

def guard(p, operation, data, target):
    """Refuses a new code that exists or, where the organization keeps to its rules, one that does not follow them."""
    if operation not in GUARDED or not isinstance(data, dict): return
    key = GUARDED[operation] or FLOWS.get(data.get('kind'))
    code = data.get(FIELD.get(operation, 'code'))
    if not key or not isinstance(code, str) or not code.strip(): return  # the service says what is missing, or makes one
    if operation == 'cmdb_ci_create' and data.get('type') != 'SERVICE': return  # other items have the number of their own source
    code = code.strip().upper() if _case(key) == 'upper' else code.strip()
    rows, field = _rows(p.organization, key)
    if target and rows is not None:
        try: own = rows.filter(id=s.identifier(target)).values_list(field, flat=True).first()
        except s.BusinessError: own = None
        if own == code: return
    if exists(p.organization, key, code):
        if operation in UPSERTS: return
        s.fail('DUPLICATE_CODE', f"이미 있는 코드입니다: {TARGETS[key]['label']} {code}. 사용을 멈춘 코드도 다시 쓸 수 없습니다.", 409, dict(kind=TARGETS[key]['label'], code=code))
    r = rule(p.organization, key)
    if r['enforced'] and re.fullmatch(TARGETS[key]['pattern'], code) and not follows(r['rule'], code):
        s.fail('CODE_RULE', f"{TARGETS[key]['label']} 코드는 규칙을 따라야 합니다: {r['format']} (예: {r['example']}).", 422, dict(kind=TARGETS[key]['label'], format=r['format'], example=r['example']))


# ---- API

def listing(actor, keys):
    keys = [k for k in keys.split(',') if k]
    if not keys or len(keys) > len(TARGETS) or any(k not in TARGETS for k in keys): s.fail('INVALID_QUERY', '코드 대상을 확인하십시오.', 400)
    return {'rules': {k: rule(actor.organization, k) for k in keys}}


def look(actor, key, name, code):
    """Whether a code exists is told only to those who may create the target."""
    if key not in TARGETS: s.fail('NOT_FOUND', '코드 대상을 찾을 수 없습니다.', 404)
    from .permissions import require
    if TARGETS[key]['capability']: require(actor, TARGETS[key]['capability'])
    if len(name) > 200 or len(code) > 80: s.fail('INVALID_QUERY', '조회 조건을 확인하십시오.', 400)
    result = {}
    if name.strip(): result['suggestion'] = suggest(actor.organization, key, name.strip())
    if code.strip(): result['check'] = check(actor.organization, key, code.strip())
    return result
