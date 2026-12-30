"""Contents of the standard package ITSM_PROCESS_STD (ADR-070): what the agreed standard process sets up in the form
designer and the workflow designer.

The package ships as desk/package_library/ITSM_PROCESS_STD.json like every other standard package (ADR-042): the console
compares it with the organization's own settings (that comparison is the gap list), another person reviews the workflow
definitions, and the install applies them. Nothing here runs by itself. The JSON file is generated from this module, so
the stage nodes always match the stages the product has:

    python manage.py build_standard_process          # after a change here; a test compares both
"""
import json

from .service_desk import STAGES, codes
from .stage_actions import CODES, ENDING, SPEC, _node_defaults, register_settings, standard, statuses

CODE, VERSION = 'ITSM_PROCESS_STD', '1.20.0'
NAMES = {'INCIDENT': '장애 표준 워크플로우', 'SERVICE_REQUEST': '서비스 요청 표준 워크플로우', 'PROBLEM': '문제 표준 워크플로우', 'CHANGE': '변경 표준 워크플로우', 'RELEASE': '릴리스 표준 워크플로우',
         'CI': '구성항목 표준 워크플로우', 'ASSET': '자산 표준 워크플로우', 'KNOWLEDGE': '지식 표준 워크플로우', 'SLA_CONTRACT': 'SLA 계약 표준 워크플로우', 'SLA_EVALUATION': 'SLA 월 평가 표준 워크플로우'}

# common code groups: code -> (name, [(code, label)])
CODES_OF = {
    'STD_INC_CATEGORY': ('장애 분류', [('OUTAGE', '기능 불가'), ('ERROR', '단순 오류'), ('SLOW', '성능 저하'), ('DEFECT', '결함'), ('SECURITY', '보안 사고')]),
    'STD_INC_TARGET': ('장애 대상 구분', [('HARDWARE', '하드웨어'), ('SOFTWARE', '소프트웨어'), ('NETWORK', '네트워크'), ('DATABASE', '데이터베이스'), ('EXTERNAL', '외부 서비스')]),
    'STD_RESOLUTION_CODE': ('해결 코드', [('GUIDE', '안내·사용법'), ('CONFIG', '설정 변경'), ('PATCH', '소프트웨어 수정·패치'), ('REPAIR', '수리·교체'),
                                      ('RESTART', '재기동'), ('WORKAROUND', '임시 조치'), ('NO_FAULT', '이상 없음')]),
    'STD_FIX_KIND': ('임시·영구 구분', [('TEMPORARY', '임시'), ('PERMANENT', '영구')]),
    'STD_INTAKE_PATH': ('접수 경로', [('SCREEN', '화면'), ('PHONE', '전화'), ('MAIL', '메일'), ('TRANSFER', '이관')]),
    'STD_PROBLEM_CATEGORY': ('문제 범주', [('MAJOR', '원인을 모르는 중요 장애'), ('REPEATED', '반복 장애'), ('SERVICE', '서비스 개선'), ('PROCESS', '프로세스 개선')]),
    'STD_CAUSE_CLASS': ('원인 분류', [('SOFTWARE', '소프트웨어 결함'), ('HARDWARE', '하드웨어 고장'), ('CONFIG', '설정 오류'), ('CAPACITY', '용량 부족'), ('CHANGE', '변경 영향'),
                                  ('EXTERNAL', '외부 서비스'), ('USER', '사용자 실수'), ('PROCEDURE', '절차 미비'), ('OTHER', '기타')]),
    'STD_CHANGE_CLASS': ('변경 요청분류', [('INSTALL', '설치·폐기'), ('CONFIG', '설정 변경'), ('DEPLOY', '배포'), ('START_STOP', '기동·중지'), ('INQUIRY', '문의')]),
    'STD_REVIEW_RESULT': ('사후검토 결과', [('GOOD', '적합'), ('FOLLOW_UP', '후속 조치 필요'), ('BAD', '부적합')]),
    'STD_ASSET_TYPE': ('자산 유형', [('PC', 'PC'), ('LAPTOP', '노트북'), ('MONITOR', '모니터'), ('SERVER', '서버'), ('NETWORK', '네트워크'), ('MOBILE', '모바일'), ('PERIPHERAL', '주변기기'),
                                  ('SOFTWARE', '소프트웨어')]),
    'STD_RELEASE_ENV': ('배포 환경', [('PRODUCTION', '운영'), ('STAGING', '검증'), ('RECOVERY', '재해복구')]),
}
# "대상 서비스": the configuration items of the type SERVICE that the person may see
SERVICE = 'STD_SERVICE'

# process -> [(attribute, label, type, code group or domain, {stage code: rule})]. A stage without a rule shows the
# attribute read-only once it is behind the stage that asks for it, and hides it before (see _spread).
R, I, H, READ = 'REQUIRED', 'INPUT', 'HIDDEN', 'READ'
FIELDS = {
    'INCIDENT': [
        ('service', '대상 서비스', 'text', SERVICE, {'REGISTER': R}),
        ('occurred_at', '발생 일시', 'datetime', None, {'REGISTER': I, 'RECEIVE': I}),
        ('broadcast_wish', '전파 희망', 'boolean', None, {'REGISTER': I}),
        ('category', '분류', 'text', 'STD_INC_CATEGORY', {'REGISTER': I, 'RECEIVE': R, 'PROCESS': I}),
        ('target_kind', '대상 구분', 'text', 'STD_INC_TARGET', {'RECEIVE': I, 'PROCESS': I}),
        ('resolution_code', '해결 코드', 'text', 'STD_RESOLUTION_CODE', {'PROCESS': R}),
        ('fix_kind', '임시·영구 구분', 'text', 'STD_FIX_KIND', {'PROCESS': R}),
        ('cause', '원인', 'textarea', None, {'PROCESS': I}),
        ('prevention', '재발 방지', 'textarea', None, {'PROCESS': I}),
        ('work_started_at', '실제 시작', 'datetime', None, {'PROCESS': I}),
        ('work_ended_at', '실제 종료', 'datetime', None, {'PROCESS': I}),
    ],
    'SERVICE_REQUEST': [
        ('intake_path', '접수 경로', 'text', 'STD_INTAKE_PATH', {'REGISTER': I}),
        ('desired_date', '희망 완료일', 'date', None, {'REGISTER': I}),
        ('work_minutes', '작업 시간(분)', 'integer', None, {'PROCESS': I}),
    ],
    'PROBLEM': [
        ('service', '대상 서비스', 'text', SERVICE, {'REGISTER': R}),
        ('category', '문제 범주', 'text', 'STD_PROBLEM_CATEGORY', {'REGISTER': I, 'RECEIVE': I}),
        ('target_date', '목표일', 'date', None, {'RECEIVE': R}),
        ('cause_class', '원인 분류', 'text', 'STD_CAUSE_CLASS', {'ANALYSE': R}),
        ('analysis_from', '분석 시작일', 'date', None, {'ANALYSE': I}),
        ('analysis_until', '분석 종료일', 'date', None, {'ANALYSE': I}),
    ],
    'CHANGE': [
        ('service', '대상 서비스', 'text', SERVICE, {'REGISTER': R}),
        ('desired_date', '희망 일정', 'date', None, {'REGISTER': R}),
        ('request_class', '요청분류', 'text', 'STD_CHANGE_CLASS', {'REGISTER': I, 'RECEIVE': I}),
        ('outage', '서비스 중단 여부', 'boolean', None, {'PLAN': I}),
        ('review_result', '검토 결과', 'text', 'STD_REVIEW_RESULT', {'REVIEW': R}),
        ('improvement', '개선 사항', 'textarea', None, {'REVIEW': I}),
    ],
    'RELEASE': [
        ('environment', '배포 환경', 'text', 'STD_RELEASE_ENV', {'PLAN': R}),
        ('build_version', '배포본 버전', 'text', None, {'BUILD': R}),
        ('build_location', '배포본 보관 위치', 'text', None, {'BUILD': R}),
        ('build_notes', '빌드 기록', 'textarea', None, {'BUILD': I}),
        ('defects', '결함', 'textarea', None, {'TEST': I}),
        ('improvement', '개선 사항', 'textarea', None, {'REVIEW': I}),
    ],
    'CI': [('replaced_by', '대체 항목', 'text', None, {'REGISTER': H, 'OPERATE': H, 'RETIRE': I})],
    'ASSET': [('asset_type', '자산 유형', 'text', 'STD_ASSET_TYPE', {'REGISTER': R}), ('purchased_on', '구입일', 'date', None, {'REGISTER': I}), ('warranty_until', '보증 만료일', 'date', None, {'REGISTER': I}),
              ('stock_note', '상태 메모', 'textarea', None, {'REGISTER': H, 'RECEIVE': H, 'STOCK': I, 'USE': READ, 'REPAIR': READ, 'RETURN': READ, 'DISPOSE': READ}),
              ('damage', '파손 내용', 'textarea', None, {'REGISTER': H, 'RECEIVE': H, 'STOCK': READ, 'USE': READ, 'REPAIR': READ, 'RETURN': I, 'DISPOSE': READ}),
              *((name, label, 'text', None, {'REGISTER': H, 'RECEIVE': H, 'STOCK': H, 'USE': H, 'REPAIR': H, 'RETURN': H, 'DISPOSE': I}) for name, label in (('disposal_method', '폐기 방법'), ('disposal_evidence', '폐기 증빙')))],
    'KNOWLEDGE': [('replaced_by', '대체 지식', 'text', None, {'REGISTER': H, 'WRITE': H, 'REVIEW': H, 'PUBLISH': H, 'RETIRE': I})],
    'SLA_CONTRACT': [], 'SLA_EVALUATION': [],
}
OPEN = ('CI', 'ASSET', 'KNOWLEDGE', 'SLA_CONTRACT', 'SLA_EVALUATION')  # records without an end: what registration asks for stays editable afterwards
# process -> status -> settings that differ from the product's own standard (stage_actions.SETTINGS)
SETTINGS = {
    'INCIDENT': {'NEW': {'levels': 'RECEIVE', 'broadcast_priority': 2}, 'IN_PROGRESS': {'recovery_notice': 'ON', 'progress_minutes': 60, 'escalate_minutes': 240},
                 'CLOSED': {'reopen_days': 7}},
    'PROBLEM': {'NEW': {'levels': 'RECEIVE', 'assign': 'STRICT', 'group_at': 'RECEIVE'}, 'ANALYSIS': {'known_error': 'ASK'}, 'KNOWN_ERROR': {'button': '조치완료'}, 'RESOLVED': {'observe_days': 14, 'recur_incident': 'REQUIRED'}, 'CLOSED': {'close_confirm': 'ON', 'reopen_days': 0}},
    'CHANGE': {'DRAFT': {'assign': 'STRICT', 'type_at': 'RECEIVE', 'group_at': 'RECEIVE', 'plan_at': 'PLAN', 'allowed_list': 'ON'}, 'ASSESSMENT': {'freeze_exception': 'MANAGER', 'work_schedule': 'REQUIRED'},
               'APPROVAL': {'approval_line': 'RISK', 'cab_review': 'ASK', 'cab_order': 'AFTER', 'cab_reason': 'REQUIRED', 'self_approval': 'BOTH'}, 'SCHEDULED': {'replan': 'ON', 'work_result': 'OUTCOME', 'ci_partial': 'PICK'}, 'POST_APPROVAL': {'post_approval': 'EMERGENCY', 'post_days': 3}, 'REVIEW': {'reviewer': 'OTHER'}},
    'SERVICE_REQUEST': {'IN_PROGRESS': {'work_schedule': 'REQUIRED', 'work_result': 'OUTCOME'}, 'FULFILLED': {'button': '확인 완료'}},
    'RELEASE': {'PLANNING': {'button': '계획완료', 'release_window': 'REQUIRED', 'plan_edit': 'PLANNING'}, 'BUILD': {'button': '빌드완료', 'work_schedule': 'REQUIRED', 'work_result': 'OUTCOME'}, 'TESTING': {'test_stage': 'ON'},
                'DEPLOY_APPROVAL': {'release_approval': 'ON', 'release_gate': 'PROCESS'}, 'DEPLOYMENT': {'button': '배포완료', 'change_results': 'ON'}, 'DEPLOY_REVIEW': {'review_stage': 'ON'}},
    'CI': {'ACTIVE': {'ci_edit': 'CHANGE_ONLY', 'asset_link': 'ONE', 'ci_owner': 'REQUIRED'}, 'RETIRED': {'retire_check': 'SERVICE', 'asset_days': 14}},
    'ASSET': {'UNVERIFIED': {'receipt': 'CHECK', 'asset_model': 'REQUIRED', 'asset_edit': 'RECEIVE'}, 'STOCK': {'issue_to': 'DEPARTMENT'}, 'IN_REPAIR': {'repair': 'ON'}, 'RETURNED': {'return_check': 'ON'}, 'RETIRED': {'asset_retire': 'CI'}},
    'KNOWLEDGE': {'DRAFT': {'kb_symptom': 'REQUIRED'}, 'REVIEW': {'kb_review': 'ASK'}, 'PUBLISHED': {'kb_revision': 'COPY', 'valid_months': 12, 'kb_rating': 'ON'}},
    'SLA_CONTRACT': {'APPLYING': {'apply_approval': 'ON'}, 'ACTIVE': {'expiry_days': 60}},
    'SLA_EVALUATION': {'COLLECT': {'monthly_evaluation': 'ON', 'evidence': 'REQUIRED'}, 'EVALUATE': {'scoring': 'RATIO'}, 'REPORT': {'improvement': 'REQUIRED'}},
}
# stages in which files are added, where the product allows more (C-19): the matrices of the processes, stage by stage
NO_FILES = {'SERVICE_REQUEST': ['PENDING_APPROVAL'], 'CHANGE': ['APPROVAL', 'POST_APPROVAL'], 'RELEASE': [st for st in statuses('RELEASE') if st != 'TESTING'],
            'KNOWLEDGE': ['REVIEW', 'PUBLISHED'], 'SLA_EVALUATION': ['EVALUATE', 'FINALIZE', 'REPORT']}
for _key, _given in NO_FILES.items():
    for _status in _given: SETTINGS[_key].setdefault(_status, {})['files'] = 'OFF'
# list columns of the standard: the common ones around the columns of each process (process_lists.columns)
COLUMNS = {
    'INCIDENT': ('장애', 'title', ['group', 'assignee'], ['priority', 'service', 'remaining']),
    'SERVICE_REQUEST': ('서비스 요청', 'title', ['group', 'assignee'], ['item', 'due']),
    'PROBLEM': ('문제', 'title', ['group', 'assignee'], ['priority', 'target_date', 'incident_count']),
    'CHANGE': ('변경 요청', 'title', ['group', 'assignee'], ['type', 'risk', 'planned_start']),
    'RELEASE': ('릴리스', 'name', ['owner'], ['type', 'planned_start', 'change_count']),
    'WORK_ORDER': ('작업지시', 'title', ['group', 'assignee'], ['parent', 'position', 'planned_start']),
}
# steps of the emergency change: no approval before the work, 사후 결재 and 사후검토 after it
EMERGENCY = dict(name='긴급', description='승인 없이 먼저 처리 → 사후 결재 → 사후검토 → 종료. 긴급 사유와 착수 보고 필수', active=True, workflow=None,
                 approval=False, full_plan=False, work_orders=True, expedite=True, review_required=True, ci_required=True)
SECURITY = dict(name='보안 그룹', description='보안 사고로 분류한 장애를 보고 처리하는 사람들. 설치한 뒤 구성원을 등록', active=True, security=True)
CAB = dict(name='변경자문위원회(CAB)', description='위험도 중·상 변경을 승인하는 사람들. 설치한 뒤 구성원을 2명 이상 등록', active=True)
# process -> action -> statuses in which the standard offers it, where that differs from the product's own standard
OFFERED = {'INCIDENT': {'PROBLEM': ['IN_PROGRESS', 'PENDING', 'CLOSED'], 'SERVICE_REQUEST': ['NEW', 'ASSIGNED'], 'BROADCAST': ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']},
           'SERVICE_REQUEST': {'WORK_ORDER': ['IN_PROGRESS'], 'KB_REGISTER': ['CLOSED']},
           'PROBLEM': {'ASSIGN': ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'], 'CHANGE': ['ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'], 'KB_SEARCH': ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED']},
           'CHANGE': {'ASSIGN': ['DRAFT', 'ASSESSMENT', 'SCHEDULED', 'IMPLEMENTING'], 'INCIDENT': ['IMPLEMENTING', 'REVIEW']}, 'RELEASE': {'WORK_ORDER': ['BUILD', 'TESTING', 'DEPLOYMENT']}}
# who moves a record to another group or person, before and after it is received
MOVERS = ['ASSIGNEE', 'GROUP_MANAGER', 'RECEIVER']
# who hands work over to another process (SR-11, SR-12, INC-12, INC-13, INC-17, PRB-06, CHG-21, ADR-110); the standard names nobody for a release
TRANSFERS = {('SERVICE_REQUEST', 'INCIDENT'): ['ASSIGNEE', 'RECEIVER'], ('INCIDENT', 'SERVICE_REQUEST'): ['RECEIVER'],
             **{pair: ['ASSIGNEE'] for pair in (('SERVICE_REQUEST', 'CHANGE'), ('INCIDENT', 'PROBLEM'), ('INCIDENT', 'CHANGE'), ('PROBLEM', 'CHANGE'), ('CHANGE', 'INCIDENT'))}}
# work orders: needed before a normal or emergency change is completed and before a deployment is, free elsewhere
WORK = {('CHANGE', st): dict(types={'NORMAL': mode, 'EMERGENCY': mode, 'STANDARD': 'OPTIONAL'}) for st, mode in
        (('ASSESSMENT', 'OPTIONAL'), ('APPROVAL', 'OPTIONAL'), ('SCHEDULED', 'REQUIRED'), ('IMPLEMENTING', 'REQUIRED'))} | {('RELEASE', 'DEPLOYMENT'): dict(required=True)}
MATRIX = [[1, 2, 3], [2, 3, 4], [3, 4, 4]]  # impact x urgency, P1 to P4
OFFICE = dict(name='표준 업무시간', timezone='Asia/Seoul', weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00', holidays=[])
ALWAYS = dict(OFFICE, name='24시간 365일', weekdays=[0, 1, 2, 3, 4, 5, 6], starts_at='00:00', ends_at='24:00')
TARGETS = {1: (15, 240, ALWAYS), 2: (30, 480, OFFICE), 3: (240, 1080, OFFICE), 4: (480, 2700, OFFICE)}  # minutes: response, resolution


def _spread(key, given):
    """The rule of every stage: hidden before the first stage that asks for the attribute, read-only after it."""
    if key in OPEN: return dict(given)
    out, asked = {}, False
    for code in codes(key):
        asked = asked or code in given
        out[code] = given.get(code) or ('READ' if asked else 'HIDDEN')
    return out


def workflow(key):
    """Stage graph of a process: the product's stages and actions with the standard's fields and settings."""
    asked = {name: _spread(key, given) for name, _, _, _, given in FIELDS[key]}
    code_of = {st[0]: code for code, _, st in STAGES[key] if st}
    path = statuses(key)

    def fields(code):
        given = {name: rules[code] for name, rules in asked.items() if code in rules}
        return dict(fields=given) if given else {}
    nodes = [dict(key='start', label='등록', type='START', next=path[0].lower(), **fields('REGISTER'),
                  **({'settings': {**register_settings(key)['settings'], 'applies_to': 'NEW'}} if key in ENDING else {}))]
    for i, status in enumerate(path):
        base = _node_defaults(key, status)
        node = dict(key=status.lower(), label=base['label'], type='STAGE', next=path[i + 1].lower() if i + 1 < len(path) else 'end', status=status,
                    stage_actions={a: {**standard(a), **(WORK.get((key, status), {}) if a == 'WORK_ORDER' else {}), **(dict(roles=MOVERS) if a == 'ASSIGN' else dict(roles=TRANSFERS[key, a]) if (key, a) in TRANSFERS else {})} for a, (_, used) in SPEC[key].items() if status in OFFERED.get(key, {}).get(a, used)},
                    settings={**base['settings'], **SETTINGS.get(key, {}).get(status, {})})
        if status in code_of: node.update(fields(code_of[status]))
        nodes.append(node)
    # the last four keys are what saving a workflow adds: with them an untouched installation compares as equal
    return dict(object_key=key, stage_only=True, start='start', fields=[], catalog_only=False, close_on_complete=False, ticket_assignee_field='', positions={},
                nodes=[*nodes, dict(key='end', label='끝', type='END')])


# codes of the master data (C-45, ADR-094): kept to, not only recommended
CODE_RULES = {'customer': 'CUS-### | CUS-001', 'service_ci': 'SVC-### | SVC-001', 'catalog': 'REQ-### | REQ-001', 'group': 'GRP_### | GRP_001'}

# values of the operating policies (ADR-071, ADR-072): installed as policy versions, changed afterwards in 정책 설정
POLICY_VALUES = {
    'screen.progress': dict(use='ON'),
    'common.role_scope': dict(scope='GROUP'),
    'record.return': dict(notice_days=7, cancel_days=14),
    'approval.deadline': dict(days=2, cab_days=3, remind_days=1, return_late='ON'),
    'record.hold': dict(max_days=10, ask_days=3, ask_times=3),
    'person.leave': dict(records='GROUP', approvals='HEAD', stop_percent=10),
    'approval.substitute': dict(to='HEAD'),
    'request.approver': dict(who='HEAD'),
    'record.duplicate': dict(use='ON'),
    'record.correction': dict(stage='ON', close_kind='ON', assignee='ON'),
    'notice.mail': dict(attempts=4, bundle_minutes=10, after_hours='URGENT'),  # the first mail and three retries
    'record.rework': dict(notice_from=2, cause_from=3),
    'priority.adjust': dict(use='ON', by='LEVELS', problem='OFF'),
    'knowledge.register': dict(stage='FLOW', at_done='OFF', times=1),
    'work.give_back': dict(use='OPEN'),
    'assist.recommend': dict(use='OFF'),
    'catalog.review': dict(use='ON'),
    'request.self': dict(use='ON', device='OFF', network='OFF', software='OFF', inquiry='OFF'),
    'menu.resources': dict(shown='STAFF'),
    'privacy.contacts': dict(mask='BOTH', viewers='HANDLER'),
    'sla.report': dict(days=5),
    'request.response': dict(minutes=240),
    'incident.channels': dict(phone='ON', mail='ON', event='ON'),
    'incident.major': dict(priority=1, critical='ON', by='MANAGER', report_minutes=60, review_days=5),
    'incident.events': dict(count=50, minutes=10, recovery='ON'),
    'incident.security': dict(use='ON'),
    'problem.due': dict(days=3),
    'problem.risk': dict(use='ON', months=6),
    'knowledge.known_error': dict(mode='DIRECT', days=3),
    'change.allowed': dict(review='ON'),
    'change.freeze': dict(mode='BLOCK'),
    'change.cab': dict(cab_review='ASK', cab_order='AFTER'),
    'change.cab_members': dict(review='ON'),
    'change.emergency': dict(use='ON', incident='ON', security='ON', legal='ON', percent=10),
    'change.backout': dict(use='REQUIRED'),
    'attachment': dict(size=10, count=20, types='DOCS'),
    'ci.review': dict(months='3', days=14),
    'ci.collect': dict(apply='LIST'),
    'asset.return_notice': dict(days=1),
    'asset.reassign': dict(use='ON'),
    'asset.holder_return': dict(use='ON'),
    'settings.approval': dict(use='ON'),
    'asset.lost': dict(use='ON', days=30),
    'exception.approval': dict(days=3, urgent='ON', submit_days=1),
    'exception.period': dict(setting_months=6, develop_months=12, notice_days=30, after='KEEP', review_from=2),
    'exception.check': dict(when=['SAVE', 'PACKAGE'], targets=['FLOW', 'LINE', 'SCREEN', 'CODE']),
}

# approval lines of 표준 예외 (C-50, ADR-101): code -> (name, kind, grade, roles that decide one after another)
STEP = {'STANDARD_MANAGER': '표준 관리자', 'POLICY_APPROVER': '정책 승인자', 'SERVICE_OWNER': '서비스 책임자'}
EXCEPTION_LINES = {
    'STD_EXC_DEV_NORMAL': ('표준 예외 · 개발 · 일반', 'DEV', 'NORMAL', ['STANDARD_MANAGER']),
    'STD_EXC_DEV_MAJOR': ('표준 예외 · 개발 · 중요', 'DEV', 'MAJOR', ['STANDARD_MANAGER', 'SERVICE_OWNER']),
    'STD_EXC_SET_NORMAL': ('표준 예외 · 설정 · 일반', 'SET', 'NORMAL', ['STANDARD_MANAGER', 'POLICY_APPROVER']),
    'STD_EXC_SET_MAJOR': ('표준 예외 · 설정 · 중요', 'SET', 'MAJOR', ['STANDARD_MANAGER', 'POLICY_APPROVER', 'SERVICE_OWNER']),
}


def approval_line(kind, grade, roles):
    return dict(stages=[dict(key=role.lower(), label=STEP[role], mode='ANY', kind='APPROVE', refuse='RETURN', selector=dict(kind='ROLE', ids=[role], include_children=False)) for role in roles],
                use=dict(object='STD_EXCEPTION', status='REVIEW', order=100, when=dict(kind=[kind], grade=[grade])))


# menu entries per area: group -> [entry or (entry, label)] (menu_layout.ITEMS)
TODO = ('나의 할일', [('my-requests', '나의 요청현황'), ('my-work', '나의 처리현황'), 'my-approvals', 'notifications'])
MENUS = {
    'HOME': [TODO, ('자산관리', ['my-assets']), ('보고·공지', ['reports', 'notices'])],
    'SERVICE': [TODO,
                ('서비스요청', [('request-open', '요청현황'), ('request-all', '요청목록'), ('catalog', '요청 신청')]),
                ('장애관리', [('incident-open', '장애현황'), ('incident-all', '장애목록'), 'incident-new', 'cti']),
                ('문제관리', [('problem-open', '문제현황'), ('problem-all', '문제목록'), 'kedb']),
                ('변경관리', [('change-open', '변경현황'), ('change-all', '변경목록'), 'change-calendar', ('change-tasks-open', '작업현황'), ('change-tasks', '작업목록'), ('releases', '릴리스목록')]),
                ('구성관리', [('ci', '구성조회'), ('cmdb', '관계·영향, 대사·기준선')]),
                ('지식관리', [('knowledge', '지식 검색')]),
                ('서비스수준관리', ['sla-scores', ('sla-evaluations', '실적관리'), ('sla-contracts', 'SLA 계약관리'), 'sla-services', 'kpi-pool', 'sla-live']),
                ('보고·공지', ['reports', 'notices', 'documents', 'feedback'])],
    'ASSET': [('자산관리', [('asset-home', '자산현황'), ('assets', '자산목록'), 'my-assets']),
              ('구매·재고', ['requisitions', 'orders', 'contracts', 'costs', 'inventory', 'movements', 'counts', 'licenses'])],
}


def menu_groups(area):
    entry = lambda x: dict(key=x) if isinstance(x, str) else dict(key=x[0], label=x[1])
    return [dict(title=title, items=[entry(x) for x in rows]) for title, rows in MENUS[area]]


def components():
    out = []
    for code, (name, items) in CODES_OF.items():
        out.append(('code_group', code, '', dict(code=code, name=name, description='표준 프로세스', active=True, items=[
            dict(code=c, label=label, description='', sort_order=n * 10, active=True) for n, (c, label) in enumerate(items, 1)])))
    out.append(('domain', SERVICE, 'CI', dict(name='대상 서비스', type='TABLE', active=True, definition=dict(
        object='CI', value_attribute='name', label_attribute='name', condition=dict(field='type', op='eq', value='SERVICE')))))
    out.append(('group', 'CAB', '', CAB))
    out.append(('group', 'SECURITY', '', SECURITY))
    out.append(('process_variant', 'CHANGE.type.EMERGENCY', 'CHANGE', EMERGENCY))
    for key, rows in FIELDS.items():
        for n, (name, label, kind, source, _) in enumerate(rows, 1):
            data = dict(key=name, label=label, type=kind, required=False, active=True, options={}, position=n * 10)
            if source == SERVICE: data['options'] = dict(domain=SERVICE)
            elif source: data['code_group_id'] = '@code:' + source
            out.append(('attribute', f'{key}.{name}', key, data))
    for priority, (response, resolution, calendar) in TARGETS.items():
        out.append(('sla_policy', f'P{priority}', 'INCIDENT', dict(name=f'장애 P{priority} 표준 목표', response_minutes=response, resolution_minutes=resolution,
                                                                   warning_percent=80, pause_on_pending=True, calendar=calendar)))
    out.append(('timeliness_policy', 'SERVICE_REQUEST', 'SERVICE_REQUEST', dict(name='서비스 요청 표준 목표', basis='STAGE', target_minutes=540, calendar=OFFICE)))
    from .slm_metrics import STANDARD
    out += [('slm_kpi', code, 'INCIDENT', dict(name=f'{label} (표준)', description='', formula=formula, measure='AUTO', metric=code, unit=unit, direction=direction, period='MONTHLY', active=True))
            for code, (label, unit, direction, _, formula) in STANDARD.items()]
    out += [('priority_matrix', key, key, dict(matrix=MATRIX)) for key in ('INCIDENT', 'SERVICE_REQUEST')]
    out += [('process', CODES[key], key, dict(kind='WORKFLOW', name=NAMES[key], active=True, graph=workflow(key))) for key in FIELDS]
    out += [('process', code, '', dict(kind='APPROVAL', name=name, active=True, graph=approval_line(kind, grade, roles))) for code, (name, kind, grade, roles) in EXCEPTION_LINES.items()]
    for key, (title, name, owners, own) in COLUMNS.items():
        out.append(('app', key, key, dict(object=key, title=title, description='', roles=[], menu=True, active=True, sections=[],
                                          list_columns=['number', 'stage', 'progress', name, *own, *owners, 'registrar', 'created_at'])))
    out += [('policy', key, '', dict(values=given)) for key, given in POLICY_VALUES.items()]
    out += [('property', f'code_rule.{key}', '', dict(value=value)) for key, value in [*CODE_RULES.items(), ('enforce', 'true')]]
    out += [('menu_layout', area, '', dict(groups=menu_groups(area))) for area in MENUS]
    return [dict(kind=kind, key=key, object_key=obj, data=data) for kind, key, obj, data in out]


def manifest():
    return dict(format='studio-package', version=1, package_code=CODE, package_version=VERSION, name='ITSM 표준 프로세스',
                description='서비스 요청·장애·문제·변경·릴리스·구성항목·자산·지식·서비스수준의 단계별 입력 항목, 선택 값, 목표 시간, 우선순위 표, 단계 설정, 목록에 보이는 열, 왼쪽 메뉴의 배치, 표준 지표 12개, 운영 정책 값(기한, 한도, 알림 메일), 기준 정보의 코드 규칙. 설치 전에 비교 화면에서 현재 설정과의 차이를 확인하십시오. '
                            '설치하면 적용 중인 SLA 계약마다 월 평가가 시작됩니다. 변경 승인에 쓰는 작업그룹 CAB과 보안 그룹은 빈 그룹으로 만들어지므로 구성원을 등록해야 합니다. '
                            '대상 서비스는 구성항목 중 종류가 SERVICE인 항목에서 고르므로 먼저 등록하고 요청자에게 보이도록 공개해야 합니다. 설치한 뒤 새로 만드는 코드는 코드 규칙을 따라야 저장됩니다.',
                components=components())


def text(): return json.dumps(manifest(), ensure_ascii=False, indent=1) + '\n'
