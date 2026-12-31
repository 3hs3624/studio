"""Stage actions ("단계별 액션") of the ITSM processes, defined by the workflow (ADR-063).

A stage action is an occasional action a worker starts with a button: reassignment, a process transfer, knowledge
search and registration, incident broadcast, change work orders. Everything about it is a property of the workflow
stage and is edited in the workflow designer:

- in which stages the action is offered (the button is shown only there and the commands refuse it elsewhere),
- `ask`: an "... 여부(Y/N)" radio comes first; `default`: the preselected answer; N refuses the action,
- `required`: the action has to be done before the record moves on from the stage,
- `roles`: who may run it (assignee, group manager, 접수 담당, group member),
- `types` (work orders): not used / optional / required per change type.

The stage itself is configured on the same node (ADR-064): its name, the label of the button that completes it, and
periods such as how long a closed record can be sent back, and what [접수] asks (assignment mode, ADR-069) (SETTINGS). The stages, their order and the business rule
behind each button are the product's.

The standard workflow of a process is a WORKFLOW definition with the code in CODES whose graph is `stage_only`: its
STAGE nodes describe the statuses of the business record and are never executed as process runs. The latest published
version applies to every record from then on, or only to records registered from then on (`applies_to`, a setting of the
등록 node, ADR-070): a record in progress then keeps the version it started with, looked up by its registration time.
What reads the rules passes the record for work on it and the organization for a new one. Without a published standard workflow the built-in standard applies
(SPEC and standard() below, with the stages an operator saved earlier as transfer routes, ADR-030).

SPEC is what the code supports; closed and cancelled records never offer a transfer or a reassignment.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from . import services as s
from .change_rules import ALLOWED_LIST, CAB_REVIEW, FREEZE, LINE, NO_SELF, POST, REVIEWER, TYPE_AT
from .incident_rules import LEVELS_AT, SWITCH
from .problem_rules import ASK
from .change_steps import CI_PARTIAL, ORDER as CAB_ORDER, REASON as CAB_REASON
from .change_work import RESULT as WORK_RESULT, SCHEDULE
from .release_rules import GATE as RELEASE_GATE, USED, WINDOW
from .knowledge_rules import REVIEW, REVISION, SYMPTOM
from .resource_rules import ASSET_LINK, ASSET_RETIRE, CI_EDIT, ISSUE_TO, RECEIPT, RETIRE_CHECK
from .slm import EVIDENCE as SLM_EVIDENCE, SCORING as SLM_SCORING
from .slm_evaluation import IMPROVE as SLM_IMPROVE, SWITCH as SLM_SWITCH
from .work_groups import MODES as ASSIGN_MODES
from .access_cache import read_cached
from .process_marks import CLOCK, HOLD_REASONS, HOLD_SETTINGS
from .service_desk import status_order as _order
from .models import (IncidentBroadcast, KnowledgeLink, Organization, ProcessDefinition, ProcessLink, ProcessRetirement, ProcessVersion,
                     RecordDecision, TransferRoute)

LABELS = {'ASSIGN': '담당자 이관', 'INCIDENT': '장애 이관', 'CHANGE': '변경 이관', 'PROBLEM': '문제 이관', 'SERVICE_REQUEST': '서비스 요청 이관',
          'KB_SEARCH': '지식 검색', 'KB_REGISTER': '지식 등록', 'BROADCAST': '장애 전파', 'WORK_ORDER': '작업 지시'}
TRANSFERS = ('INCIDENT', 'CHANGE', 'PROBLEM', 'SERVICE_REQUEST')
CODES = {'INCIDENT': 'ITSM_INCIDENT', 'SERVICE_REQUEST': 'ITSM_REQUEST', 'PROBLEM': 'ITSM_PROBLEM', 'CHANGE': 'ITSM_CHANGE', 'RELEASE': 'ITSM_RELEASE', 'KNOWLEDGE': 'ITSM_KNOWLEDGE', 'ASSET': 'ITAM_ASSET', 'CI': 'CMDB_CI', 'SLA_CONTRACT': 'ITSM_SLA', 'SLA_EVALUATION': 'ITSM_SLA_EVALUATION'}
RECORDS = {'KNOWLEDGE': '지식', 'ASSET': '자산', 'CI': '구성항목', 'SLA_CONTRACT': 'SLA 계약', 'SLA_EVALUATION': 'SLA 월 평가'}  # processes without tickets
ROLES = {'ASSIGNEE': '담당자', 'GROUP_MANAGER': '그룹 매니저', 'RECEIVER': '접수 담당', 'GROUP_MEMBER': '그룹 구성원'}
MODES = {'OFF': '사용 안 함', 'OPTIONAL': '선택', 'REQUIRED': '필수'}
ANSWERS = ('', 'Y', 'N')

# process -> action -> (stages the code supports, stages of the built-in standard); PENDING is a pause of the processing stage
SPEC = {
    'INCIDENT': {
        'ASSIGN': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING'], ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']),
        'CHANGE': (['ASSIGNED', 'IN_PROGRESS', 'PENDING'], ['IN_PROGRESS', 'PENDING']),
        'PROBLEM': (['ASSIGNED', 'IN_PROGRESS', 'PENDING', 'CLOSED'], ['IN_PROGRESS', 'PENDING']),
        'SERVICE_REQUEST': (['NEW', 'ASSIGNED'], []),  # off until the workflow turns it on (ADR-073)
        'BROADCAST': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING'], ['NEW', 'ASSIGNED', 'IN_PROGRESS']),
        'KB_SEARCH': (['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'CLOSED'], ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']),
        'KB_REGISTER': (['IN_PROGRESS', 'PENDING', 'CLOSED'], ['CLOSED']),
    },
    'SERVICE_REQUEST': {
        'ASSIGN': (['APPROVED', 'IN_PROGRESS', 'PENDING'], ['APPROVED', 'IN_PROGRESS', 'PENDING']),
        'INCIDENT': (['APPROVED', 'IN_PROGRESS', 'PENDING'], ['APPROVED', 'IN_PROGRESS', 'PENDING']),
        'CHANGE': (['APPROVED', 'IN_PROGRESS', 'PENDING'], ['IN_PROGRESS', 'PENDING']),
        'WORK_ORDER': (['IN_PROGRESS'], []),  # 하위 작업: off until the workflow turns it on (ADR-070)
        'KB_SEARCH': (['APPROVED', 'IN_PROGRESS', 'PENDING', 'FULFILLED', 'CLOSED'], ['APPROVED', 'IN_PROGRESS', 'PENDING']),
        'KB_REGISTER': (['IN_PROGRESS', 'PENDING', 'FULFILLED', 'CLOSED'], ['FULFILLED', 'CLOSED']),
    },
    'PROBLEM': {
        'ASSIGN': (['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'], ['NEW', 'ANALYSIS', 'KNOWN_ERROR']),
        'CHANGE': (['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED'], ['ANALYSIS', 'KNOWN_ERROR']),
        'KB_SEARCH': (['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED', 'CLOSED'], ['NEW', 'ANALYSIS', 'KNOWN_ERROR']),
        'KB_REGISTER': (['KNOWN_ERROR', 'CLOSED'], ['CLOSED']),
    },
    'CHANGE': {
        'ASSIGN': (['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW'], ['DRAFT', 'ASSESSMENT', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW']),
        'WORK_ORDER': (['ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING'], ['ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING']),
        'INCIDENT': (['IMPLEMENTING', 'POST_APPROVAL', 'REVIEW', 'CLOSED'], ['POST_APPROVAL', 'REVIEW']),  # offered when the change failed
    },
    'RELEASE': {
        'WORK_ORDER': (['BUILD', 'TESTING', 'DEPLOYMENT'], []),
        'INCIDENT': (['DEPLOY_REVIEW', 'CLOSED'], ['DEPLOY_REVIEW']),  # offered when the deployment failed
    },
    'KNOWLEDGE': {}, 'ASSET': {}, 'CI': {}, 'SLA_CONTRACT': {}, 'SLA_EVALUATION': {},  # stages with settings and fields, without stage actions
}


# process -> status -> what the workflow can set on that stage besides its name: the button that completes the stage
# (action or actions, standard label), whether the approval stage is used, and periods in days (standard value)
SETTINGS = {
    'INCIDENT': {'NEW': {'button': ('START', '접수'), 'assign': 'BOTH', 'levels': 'REGISTER', 'broadcast_priority': 0},
                 'IN_PROGRESS': {'button': ('RESOLVE', '처리완료'), 'recovery_notice': 'OFF', 'progress_minutes': 0, 'escalate_minutes': 0},
                 'PENDING': dict(HOLD_SETTINGS), 'CLOSED': {'reopen_days': 3}},
    'SERVICE_REQUEST': {'PENDING_APPROVAL': {'button': ('APPROVE', '승인'), 'approval': 'OPTIONAL'}, 'APPROVED': {'button': ('START', '접수'), 'assign': 'BOTH'},
                        'IN_PROGRESS': {'button': ('FULFILL', '처리완료'), 'work_schedule': 'OPTIONAL', 'work_result': 'TEXT'}, 'PENDING': dict(HOLD_SETTINGS),
                        'FULFILLED': {'button': ('CLOSE', '확인 완료'), 'survey_days': 7, 'survey_notice_days': 2}},
    'PROBLEM': {'NEW': {'button': ('START', '접수'), 'assign': 'BOTH', 'levels': 'REGISTER', 'group_at': 'REGISTER'}, 'ANALYSIS': {'button': ('KNOWN_ERROR', '원인분석완료'), 'known_error': 'OFF'},
                'KNOWN_ERROR': {'button': ('RESOLVE', '조치완료')}, 'RESOLVED': {'observe_days': 0, 'recur_incident': 'OPTIONAL'}, 'CLOSED': {'close_confirm': 'OFF', 'reopen_days': 3}},
    'CHANGE': {'DRAFT': {'button': ('SUBMIT', '접수'), 'assign': 'BOTH', 'type_at': 'REGISTER', 'group_at': 'REGISTER', 'plan_at': 'REGISTER', 'allowed_list': 'OFF'},
               'ASSESSMENT': {'button': (('REQUEST_APPROVAL', 'SCHEDULE'), '계획완료'), 'freeze_exception': 'EMERGENCY', 'work_schedule': 'OPTIONAL'},
               'APPROVAL': {'button': ('APPROVE', '승인'), 'approval': 'OPTIONAL', 'approval_line': 'NAMED', 'cab_review': 'AUTO', 'cab_order': 'TOGETHER', 'cab_reason': 'OPTIONAL', 'self_approval': 'REQUESTER'},
               'SCHEDULED': {'button': ('COMPLETE', '처리완료'), 'replan': 'OFF', 'work_result': 'TEXT', 'ci_partial': 'ALL'}, 'POST_APPROVAL': {'post_approval': 'OFF', 'post_days': 3},
               'REVIEW': {'button': ('CLOSE', '검토완료'), 'reviewer': 'ANY'}},
    'RELEASE': {'PLANNING': {'button': ('BUILD', '계획완료'), 'release_window': 'OPTIONAL', 'plan_edit': 'TESTING'}, 'BUILD': {'button': (('BUILT', 'DEPLOY'), '빌드완료'), 'work_schedule': 'OPTIONAL', 'work_result': 'TEXT'},
                'TESTING': {'button': ('TESTED', '시험완료'), 'test_stage': 'OFF'}, 'DEPLOY_APPROVAL': {'button': ('APPROVE', '승인'), 'release_approval': 'OFF', 'release_gate': 'APPROVED'},
                'DEPLOYMENT': {'button': (('DEPLOYED', 'CLOSE'), '배포완료'), 'change_results': 'OFF'}, 'DEPLOY_REVIEW': {'button': ('FINISH', '검토완료'), 'review_stage': 'OFF'}},
    'KNOWLEDGE': {'DRAFT': {'button': ('SUBMIT', '검토 요청'), 'kb_symptom': 'OPTIONAL'}, 'REVIEW': {'button': ('APPROVE', '공개 승인'), 'kb_review': 'OFF'},
                  'PUBLISHED': {'kb_revision': 'DRAFT', 'valid_months': 0, 'kb_rating': 'OFF'}},
    'ASSET': {'UNVERIFIED': {'button': ('VERIFY', '입고 확인'), 'receipt': 'DIRECT', 'asset_model': 'OPTIONAL', 'asset_edit': 'OPEN'}, 'STOCK': {'button': ('ISSUE', '지급'), 'issue_to': 'PERSON'}, 'IN_USE': {'button': ('RETURN', '반납')},
              'IN_REPAIR': {'button': ('REPAIRED', '수리 완료'), 'repair': 'OFF'}, 'RETURNED': {'button': ('CHECK', '반납 확인'), 'return_check': 'OFF'},
              'RETIRED': {'asset_retire': 'OFF'}},
    'CI': {'ACTIVE': {'ci_edit': 'OPEN', 'asset_link': 'MANY', 'ci_owner': 'OPTIONAL'}, 'RETIRED': {'retire_check': 'OFF', 'asset_days': 0}},
    'SLA_CONTRACT': {'DRAFT': {'button': ('APPLY', '적용 요청')}, 'APPLYING': {'button': ('ACTIVATE', '적용'), 'apply_approval': 'OFF'}, 'ACTIVE': {'expiry_days': 0}},
    'SLA_EVALUATION': {'COLLECT': {'button': ('SUBMIT', '승인 요청'), 'monthly_evaluation': 'OFF', 'evidence': 'OPTIONAL'}, 'RESULT_APPROVAL': {'button': ('APPROVE', '승인')},
                       'EVALUATE': {'button': ('REQUEST', '확정 요청'), 'scoring': 'LEVEL'}, 'FINALIZE': {'button': ('FINALIZE', '확정')},
                       'REPORT': {'button': ('COMPLETE', '보고 완료'), 'improvement': 'OPTIONAL'}},
}
# In which stages files are added (C-19, ADR-115): everywhere until the record is over, unless the workflow turns a stage off.
for _key in ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE', 'KNOWLEDGE', 'SLA_EVALUATION'):
    for _status in (*(('REGISTER',) if _key in ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE') else ()), *_order(_key)):
        SETTINGS[_key].setdefault(_status, {})['files'] = 'OFF' if _status in ('CLOSED', 'RETIRED') else 'ON'
# When a published version applies (등록 node). Master records have no end, so a new version always applies to all of them.
REGISTER = 'REGISTER'
APPLIES = {'ALL': '진행 중인 건에도 바로', 'NEW': '새로 등록하는 건부터 · 진행 중인 건은 시작한 버전으로 끝까지'}
ENDING = ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE')
for _key in ENDING: SETTINGS[_key] = {**SETTINGS[_key], REGISTER: {'applies_to': 'ALL', **SETTINGS[_key].get(REGISTER, {})}}
ADDED = {'PENDING', 'RESOLVED', 'POST_APPROVAL'}  # statuses that joined a process later (보류 of service requests, 재발 관찰, 사후 결재, ADR-070)
PERIODS = {'asset_days': '구성항목을 폐기한 뒤 자산 관리자가 연결된 자산을 처리할 기한(일) · 0이면 할 일을 만들지 않음', 'expiry_days': '계약이 끝나기 며칠 전에 서비스 관리자에게 알림(일) · 0이면 알리지 않음', 'valid_months': '유효 기간(개월) · 지나면 검토자에게 확인을 요청, 0이면 요청하지 않음', 'post_days': '사후 결재 기한(업무일) · 넘으면 변경 관리자에게 알림, 0이면 기한 없음', 'observe_days': '재발 관찰 기간(일) · 0이면 해결 즉시 종료', 'broadcast_priority': '접수할 때 전파 여부를 묻고 이 우선순위(1~5)까지는 전파가 기본 · 0이면 묻지 않음',
           'progress_minutes': 'P1 진행 안내 요청 간격(분) · 0이면 요청하지 않음', 'escalate_minutes': '목표 초과 뒤 서비스 관리자에게 알릴 때까지(분) · 0이면 초과 즉시 함께 알림',
           'reopen_days': '종료 후 재처리 가능 기간(일) · 0이면 사용 안 함', 'survey_days': '미응답 자동 종료 기간(일) · 0이면 사용 안 함', 'survey_notice_days': '자동 종료 며칠 전에 요청자에게 알림(일) · 0이면 알리지 않음'}
# use of the approval stage: OPTIONAL follows the catalog item (service requests) or the change type
APPROVAL_LABEL = {'SERVICE_REQUEST': '승인 단계 사용 · 선택은 서비스 항목의 승인 설정을 따름', 'CHANGE': '승인 단계 사용 · 선택은 변경 유형의 승인 설정을 따름'}
MAX_DAYS = 90
LIMITS = {'expiry_days': 365, 'valid_months': 36, 'observe_days': 180, 'broadcast_priority': 5, 'progress_minutes': 1440, 'escalate_minutes': 1440}  # the others: MAX_DAYS
ASSET_EDIT = {'OPEN': '사용 중이 아닐 때', 'RECEIVE': '입고 단계에서만'}
NEED = {'OPTIONAL': '선택', 'REQUIRED': '필수'}
PICKS = {'files': ('파일 첨부', USED), 'group_at': ('담당 그룹을 정하는 때 · 접수할 때면 등록한 건은 기본 접수 그룹으로 감', {'REGISTER': '등록할 때', 'RECEIVE': '접수할 때'}),
         'plan_at': ('작업 계획, 변경 등급, 구성 항목의 바꿀 값을 입력하는 단계', {'REGISTER': '등록할 때부터', 'PLAN': '변경계획에서만'}), 'plan_edit': ('이름, 유형, 설명, 배포 일정을 고칠 수 있는 단계', {'TESTING': '시험 단계까지', 'PLANNING': '계획 단계에서만'}),
         'applies_to': ('이 흐름을 게시할 때 적용 대상', APPLIES), 'levels': ('영향도·긴급도', LEVELS_AT), 'recovery_notice': ('처리완료 때 전파 대상에게 복구 안내', SWITCH), 'known_error': ('알려진 오류 여부', ASK), 'recur_incident': ('재발 장애 번호', {'OPTIONAL': '선택', 'REQUIRED': '필수'}), 'close_confirm': ('문제 관리자의 종료 확인 · 해결 구분을 확인한 뒤 종료', SWITCH),
         'type_at': ('변경 유형을 정하는 때', TYPE_AT), 'allowed_list': ('단순 변경', ALLOWED_LIST), 'freeze_exception': ('변경 동결 기간에 진행할 수 있는 변경', FREEZE),
         'approval_line': ('승인선', LINE), 'cab_review': ('CAB 심의 여부', CAB_REVIEW), 'self_approval': ('승인할 수 없는 사람', NO_SELF), 'post_approval': ('사후 결재', POST), 'reviewer': ('사후검토를 하는 사람', REVIEWER),
         'cab_order': ('CAB 심의 순서', CAB_ORDER), 'cab_reason': ('CAB 심의를 "아니오"로 고르는 사유', CAB_REASON), 'replan': ('승인 뒤 [계획 변경] · 작업을 시작하기 전까지', USED),
         'work_result': ('작업지시의 결과 · 실패하면 다음 작업을 멈춤', WORK_RESULT), 'ci_partial': ('부분 성공한 변경의 구성 정보', CI_PARTIAL),
         'release_gate': ('배포를 올릴 수 있는 변경', RELEASE_GATE), 'change_results': ('배포완료 때 포함 변경마다 결과 입력', USED),
         'work_schedule': ('작업지시의 시작·종료 예정 일시', SCHEDULE), 'release_window': ('배포 시작·종료 예정 일시', WINDOW), 'test_stage': ('시험 단계', USED),
         'release_approval': ('배포 승인 단계 · 책임자가 아닌 변경 관리자가 승인', USED), 'review_stage': ('배포 검토 단계', USED),
         'kb_symptom': ('증상 입력', SYMPTOM), 'kb_review': ('검토 단계 · 작성자와 마지막 수정자가 아닌 관리자가 승인', REVIEW), 'kb_revision': ('공개한 지식을 고치는 방식', REVISION), 'kb_rating': ('평가와 조회수', USED),
         'issue_to': ('지급 대상', ISSUE_TO), 'repair': ('수리 단계', USED), 'return_check': ('반납 확인 단계 · 상태를 확인한 뒤 재고로', USED),
         'ci_edit': ('구성 관리자가 직접 고칠 수 있는 항목', CI_EDIT), 'retire_check': ('폐기 조건', RETIRE_CHECK), 'asset_link': ('자산 연결', ASSET_LINK), 'asset_retire': ('폐기 조건', ASSET_RETIRE), 'receipt': ('자산 등록 · 입고 확인을 거치면 보관 위치는 입고 확인에서 입력', RECEIPT), 'asset_model': ('등록할 때 모델', NEED), 'asset_edit': ('모델·제조사·일련번호를 고치는 때', ASSET_EDIT), 'ci_owner': ('등록할 때 담당 그룹', NEED),
         'apply_approval': ('계약 적용 단계 · 작성자가 아닌 서비스 관리자가 적용', USED), 'monthly_evaluation': ('월 평가', SLM_SWITCH), 'evidence': ('수기 실적의 증빙', SLM_EVIDENCE),
         'scoring': ('점수 계산 · 구간표가 있는 지표는 구간표를 따름', SLM_SCORING), 'improvement': ('개선 조치', SLM_IMPROVE)}
ASSIGN_LABEL = '배정 방식 · 접수할 때 고르는 것 (그룹과 담당자: 담당자를 비우면 그룹 작업함)'


def label_of(key, action):
    """Button name of an action on a record of process `key` (ADR-110). A request goes over to an incident (장애 이관) and ends;
    a failed change or release stays and gets a new incident (장애 등록)."""
    return '장애 등록' if action == 'INCIDENT' and key in ('CHANGE', 'RELEASE') else LABELS[action]


def options_of(key, name):
    """Label and choices of a stage setting that is picked from a list, else None."""
    if name == 'approval': return APPROVAL_LABEL[key], MODES
    if name == 'assign': return ASSIGN_LABEL, ASSIGN_MODES
    if name in PICKS: return PICKS[name]
    if name in HOLD_SETTINGS: return f'보류 사유 "{HOLD_REASONS[name[5:].upper()]}" · 목표 시간', CLOCK
    return None


def _setting(key, name, value):
    """One setting as the designer draws it."""
    if name == 'button': return dict(key=name, value=value, label='완료 버튼 이름')
    found = options_of(key, name)
    if found: return dict(key=name, value=value, label=found[0], options=[dict(id=i, name=n) for i, n in found[1].items()])
    return dict(key=name, value=value, label=PERIODS[name], number=True, max=LIMITS.get(name, MAX_DAYS))


def standard_settings(key, status):
    return {k: v[1] if k == 'button' else v for k, v in SETTINGS[key].get(status, {}).items()}


def standard(action):
    """Built-in rule of one action: transfers, broadcast and work orders ask Y/N first; reassignment and the knowledge
    buttons do not."""
    roles = {'KB_REGISTER': ['ASSIGNEE'], 'BROADCAST': list(ROLES), 'WORK_ORDER': list(ROLES), 'SERVICE_REQUEST': ['RECEIVER']}.get(action, ['ASSIGNEE', 'GROUP_MANAGER'])
    return dict(ask=action not in ('ASSIGN', 'SERVICE_REQUEST') and not action.startswith('KB_'), default='', required=False, roles=roles, types={})


def at_receipt(key, status, found):
    """The rules of a stage; sending a record to the right group before [접수] is always possible (ADR-083), so a workflow
    decides who may do it and not whether."""
    from .itsm_flow import RECEIVING
    return found if status not in RECEIVING.get(key, ()) or 'ASSIGN' in found else {'ASSIGN': standard('ASSIGN'), **found}


def statuses(key):
    """Statuses of a process in stage order; a pause (PENDING) follows the status it interrupts."""
    from .service_desk import status_order
    return status_order(key)


# ---- which rules apply ----

def _organization(source): return source if isinstance(source, Organization) else source.organization


@read_cached('stage_workflow')
def _published(organization, key):
    d = ProcessDefinition.objects.filter(organization=organization, kind='WORKFLOW', code=CODES[key], active=True, published__isnull=False).select_related('published').first()
    if not d or not d.published.graph.get('stage_only') or d.published.graph.get('object_key') != key: return None
    return None if ProcessRetirement.objects.filter(version=d.published).exists() else d.published


@read_cached('stage_versions')
def _versions(organization, key):
    return list(ProcessVersion.objects.filter(organization=organization, definition__kind='WORKFLOW', definition__code=CODES[key]).order_by('-version'))


def workflow(source, key):
    """The standard workflow version that applies to a new record (`source` is the organization) or to this record; None
    is the built-in standard."""
    version = _published(_organization(source), key)
    if version is None or isinstance(source, Organization) or key not in ENDING or not source.created_at or version.created_at <= source.created_at: return version
    start = next((n for n in version.graph['nodes'] if n['type'] == 'START'), {})
    if (start.get('settings') or {}).get('applies_to') != 'NEW': return version
    return next((v for v in _versions(source.organization, key) if v.created_at <= source.created_at), None)


def _built_in(organization, key):
    rows = {r.target_key: r for r in TransferRoute.objects.filter(organization=organization, source_key=key)}
    out = {st: {} for st in statuses(key)}
    for action, (possible, default) in SPEC[key].items():
        row = rows.get(action)
        for st in ((row.from_statuses if row.active else []) if row else default):
            if st in possible: out[st][action] = standard(action)
    return {st: at_receipt(key, st, found) for st, found in out.items()}


def untouched(version):
    """The version [설정 시작] published: a copy of the built-in standard nobody has changed. The built-in standard
    keeps applying, so its later improvements reach the organization (every edited version needs another reviewer)."""
    return version.version == 1 and version.published_by_id == version.reviewed_by_id


def rules(source, key):
    """status -> action -> rule of one process, for a new record (organization) or for this record."""
    return _direct(_organization(source), key, _rules(_organization(source), key, workflow(source, key))) if key in SPEC else {}


def _direct(organization, key, found):
    """The two buttons whose stages an operator sets without publishing the workflow again (INC-14, CHG-21, ADR-085)."""
    from .policies import value
    for action, wanted in ((('KB_REGISTER', value(organization, 'knowledge.register', 'stage')),) if 'KB_REGISTER' in SPEC[key] else (('INCIDENT', value(organization, 'change.failure', 'incident')),) if key == 'CHANGE' else ()):
        if wanted == 'FLOW': continue
        ends = ('CLOSED',)
        stages = [st for st in SPEC[key][action][0] if wanted in ('ON', 'WORK') or wanted == 'CLOSED' and st in ends]
        rule = next((rules_[action] for rules_ in found.values() if action in rules_), None) or standard(action)
        found = {st: {**{a: r for a, r in rules_.items() if a != action}, **({action: rule} if st in stages else {})} for st, rules_ in found.items()}
    return found


@read_cached('stage_actions')
def _rules(organization, key, version):
    if version and not untouched(version): 
        saved = {n['status']: at_receipt(key, n['status'], n['stage_actions']) for n in version.graph['nodes'] if n['type'] == 'STAGE'}
        # a status the product gained after that version was published keeps the built-in rules
        return {**{st: found for st, found in _built_in(organization, key).items() if st not in saved and st in ADDED}, **saved}
    return _built_in(organization, key)


def stage_profile(source, key):
    """What the workflow sets, without the operating policies."""
    return _profile(_organization(source), key, workflow(source, key))


def profile(source, key):
    """The stage settings that apply to a new record (organization) or to this record: the workflow, overlaid by the
    policy values an operator applied on [정책 설정] (ADR-071)."""
    from .policies import overlay
    return overlay(source, key, stage_profile(source, key))


@read_cached('stage_profile')
def _profile(organization, key, version):
    """Stage names, button labels and periods of one process: the standard, overlaid by the published workflow.
    names: stage code -> name; renamed: only the changed ones; buttons: action -> label; periods by their key."""
    from .service_desk import STAGES
    names = {code: label for code, label, _ in STAGES[key]}
    registers = 'REGISTER' in names  # without that stage the 등록 node stands for the form only and has no name of its own
    names.setdefault('REGISTER', STAGES[key][0][1])
    stage_of = {statuses[0]: code for code, _, statuses in STAGES[key] if statuses}
    settings = {st: standard_settings(key, st) for st in SETTINGS[key]}
    renamed = {}
    if version and not untouched(version):
        nodes = version.graph['nodes']
        if any('settings' in n for n in nodes):  # versions published before stages could be configured keep the standard
            for n in nodes:
                code = ('REGISTER' if registers else None) if n['type'] == 'START' else stage_of.get(n.get('status'))
                if code and n['label'] != names[code]: renamed[code] = n['label']
                at = REGISTER if n['type'] == 'START' else n.get('status')
                if n.get('settings') and at in settings: settings[at].update(n['settings'])
    out = dict(names={**names, **renamed}, renamed=renamed, buttons={})
    for st, given in settings.items():
        for name, value in given.items():
            if name == 'button':
                actions = SETTINGS[key][st]['button'][0]
                out['buttons'].update({a: value for a in ((actions,) if isinstance(actions, str) else actions)})
            elif name == 'files': out.setdefault('files', {})[st] = value  # a value of every stage
            else: out[name] = value
    return out


def approval_needed(source, key, own):
    """Is the approval stage used? `own` is the setting of the catalog item or change type, used when it is optional."""
    mode = profile(source, key).get('approval', 'OPTIONAL')
    return own if mode == 'OPTIONAL' else mode == 'REQUIRED'


def configured(organization, key):
    """action -> stages in which it is offered."""
    current = rules(organization, key)
    return {a: [st for st in possible if a in current.get(st, {})] for a, (possible, _) in SPEC.get(key, {}).items()}


def rule(key, obj, action, status=None):
    """The rule of an action for this record in its current (or the given) stage, or None when it is not offered."""
    found = rules(obj, key).get(status or obj.status, {}).get(action)
    if key in ('CHANGE', 'RELEASE') and action == 'INCIDENT' and obj.outcome != 'FAILED': return None
    if found and key == 'INCIDENT' and action in (*TRANSFERS, 'KB_REGISTER'):  # its content stays with the security group (ADR-110)
        from .secret_incidents import secret
        if secret(obj): return None
    if found is None or action != 'WORK_ORDER' or key != 'CHANGE': return found
    mode = found['types'].get(obj.type)
    if mode is None:  # not set for this type in the workflow: the control of the change type decides (ADR-019)
        from .change_work import flags
        if not flags(obj)['work_orders']: return None
        return found
    return None if mode == 'OFF' else dict(found, required=mode == 'REQUIRED')


def permitted(p, key, obj, action):
    """Offered in the current stage and `p` has one of the roles of the rule."""
    found = rule(key, obj, action)
    if not found: return False
    from .itsm_flow import _can_work, acts_for, group_manager
    roles = found['roles']
    if 'ASSIGNEE' in roles and acts_for(p, obj.assignee_id): return True
    if 'RECEIVER' in roles and s.has_permission(p, 'service.receive') and s.in_group(p, obj) and _can_work(p, key, obj): return True
    if 'GROUP_MANAGER' in roles and group_manager(p, key, obj) and (_can_work(p, key, obj) or s.manager(p)): return True
    return 'GROUP_MEMBER' in roles and _can_work(p, key, obj)


def require(p, key, obj, action):
    """Stage and role check of a command."""
    found = rule(key, obj, action)
    if not found:
        s.fail('INVALID_STATE', f'현재 단계에서는 "{label_of(key, action)}"을(를) 할 수 없습니다(워크플로우의 단계별 액션 설정).', 409)
    if not permitted(p, key, obj, action):
        s.fail('FORBIDDEN', f'{label_of(key, action)}: ' + '·'.join(ROLES[r] for r in found['roles']) + '만 할 수 있습니다.', 403)


# ---- Y/N decision on a record ----

def decisions(key, obj):
    return dict(RecordDecision.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).values_list('action', 'value'))


def _answer(found, recorded):
    """Effective answer 'Y', 'N' or '' (undecided)."""
    if found['required'] or not found['ask']: return 'Y'
    if recorded is not None: return 'Y' if recorded else 'N'
    return found['default']


def screen_rules(key, obj):
    """What the record screen needs for each action offered in the current stage."""
    recorded, out = decisions(key, obj), {}
    for action in SPEC.get(key, {}):
        found = rule(key, obj, action)
        if found: out[action] = dict(ask=found['ask'], locked=found['required'], chosen=_answer(found, recorded.get(action)))
    return out


def decide(p, key, obj, action, value, request_id):
    row, created = RecordDecision.objects.get_or_create(organization=p.organization, object_key=key, object_id=obj.id, action=action,
                                                        defaults={'value': value, 'actor': p})
    before = None if created else row.value
    if before == value: return row
    if not created:
        row.value, row.actor = value, p
        row.save()
    s.record(p, obj, 'STAGE_DECISION', request_id, before={'action': action, 'value': before}, after={'action': action, 'value': value})
    return row


def check_answer(key, obj, action, value):
    """A radio answer that the rule or the record's work does not allow."""
    found = rule(key, obj, action)
    if not found['ask']: s.fail('INVALID_FIELD', '여부를 묻지 않는 액션입니다.')
    if value: return
    if found['required']: s.fail('ACTION_REQUIRED', f'이 단계에서 "{label_of(key, action)}"은(는) 필수입니다.', 409)
    if action == 'BROADCAST' and done(key, obj, action):
        s.fail('BROADCAST_SENT', '이미 전파한 장애입니다. N으로 바꿀 수 없습니다. 정정 내용을 다시 전파하십시오.', 409)
    if action == 'WORK_ORDER' and obj.work_orders.filter(status__in=['OPEN', 'IN_PROGRESS']).exists():
        s.fail('WORK_ORDERS_OPEN', '진행 중인 작업지시가 있습니다. 완료하거나 취소한 뒤 N으로 바꾸십시오.', 409)


def require_not_no(key, obj, action):
    if _answer(rule(key, obj, action), decisions(key, obj).get(action)) == 'N':
        s.fail('DECISION_IS_NO', f'"{label_of(key, action)}" 여부가 N입니다. Y로 바꾼 뒤 실행하십시오.', 409)


def confirm(p, key, obj, action, request_id):
    """Running the action needs an answer other than N; an undecided record is recorded as Y (API callers)."""
    require_not_no(key, obj, action)
    if rule(key, obj, action)['ask']: decide(p, key, obj, action, True, request_id)


def clear(key, obj, action):
    """A reassignment answers the question for this time only: the next person decides again."""
    RecordDecision.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id, action=action).delete()


# ---- required actions ----

def done(key, obj, action):
    if action in TRANSFERS:
        return ProcessLink.objects.filter(organization_id=obj.organization_id, source_key=key, source_id=obj.id, target_key=action).exists()
    if action == 'BROADCAST': return IncidentBroadcast.objects.filter(ticket=obj).exists()
    if action == 'KB_SEARCH': return KnowledgeLink.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).exists()
    if action == 'KB_REGISTER':
        from .knowledge import registered
        return registered(key, obj) is not None
    if action == 'WORK_ORDER': return obj.work_orders.exclude(status='CANCELLED').exists()
    return True


_free = ContextVar('status_change_without_requirements', default=False)


@contextmanager
def without_requirements():
    """A record finished as part of another one, or ended without a result: nobody answers the questions of its stage."""
    token = _free.set(True)
    try: yield
    finally: _free.reset(token)


def requirements_off(): return _free.get()


def requirements(key, obj, old):
    """Names the required actions of the stage of status `old` that are not done, or ''."""
    from .service_desk import STAGES, stage_index
    here = stage_index(key, old)
    if here is None: return ''
    # a change can be completed from either status of its processing stage, so what one of them requires holds for the stage
    left = STAGES[key][here][2] if key == 'CHANGE' else [old]
    missing = [label_of(key, a) for a in SPEC[key] if any((rule(key, obj, a, st) or {}).get('required') for st in left) and not done(key, obj, a)]
    return '다음 단계로 가기 전에 필요한 업무가 있습니다: ' + ', '.join(missing) if missing else ''


def leaving(key, obj, old):
    """Every status change: moving forward from a stage needs its required actions. Going back, pausing, cancelling
    and rejecting do not; service requests run by an executable workflow follow that workflow."""
    if key not in SPEC or not old or old == obj.status: return
    from .itsm_flow import workflow_managed
    from .service_desk import complete, stage_index
    from .process_marks import moved
    moved(key, obj, old)
    here, there = stage_index(key, old), stage_index(key, obj.status)
    from . import stage_fields
    if old == 'RETURNED' and there is not None: stage_fields.check(key, obj, stage_fields.REGISTER)
    observing = key == 'PROBLEM' and obj.status == 'RESOLVED' or complete(key, obj.status)  # 재발 관찰, an applied contract and a reported evaluation stay in the stage, but its questions are answered now
    if key == 'PROBLEM' and old == 'RESOLVED' or _free.get(): return
    if here is None or there is None or there <= here and not observing or workflow_managed(key, obj): return
    stage_fields.check(key, obj, stage_fields.stage_code(key, old))
    message = requirements(key, obj, old)
    if message: s.fail('ACTION_REQUIRED', message, 409)


# ---- workflow designer ----

def designer(key, organization=None):
    """What the workflow designer offers for the START and STAGE nodes of this process."""
    from .change_work import DEFAULTS
    from .itsm_flow import RECEIVING
    from .service_desk import STAGES, _label
    main = {statuses[0] for _, _, statuses in STAGES[key] if statuses}
    from .objects import attributes
    from .stage_fields import RULES
    settings = {st: [_setting(key, k, v) for k, v in standard_settings(key, st).items()] for st in (REGISTER, *statuses(key))}
    fields = [dict(key=a.key, label=a.label, calculated='formula' in a.options) for a in attributes(organization, key)] if organization else []
    return dict(settings=settings, fields=fields, field_rules=[dict(id=k, name=v) for k, v in RULES.items()], unnamed=[st for st in statuses(key) if st not in main], statuses=[dict(id=st, name=_label(key, st)) for st in statuses(key)], roles=[dict(id=k, name=v) for k, v in ROLES.items()],
                modes=[dict(id=k, name=v) for k, v in MODES.items()],
                actions=[dict(key=a, label=label_of(key, a), possible=possible, requirable=a != 'ASSIGN', always=RECEIVING.get(key, []) if a == 'ASSIGN' else [], standard=standard(a),
                              types=[dict(id=t['value'], name=t['name']) for t in DEFAULTS['CHANGE']] if a == 'WORK_ORDER' and key == 'CHANGE' else [])
                         for a, (possible, _) in SPEC[key].items()])


def validate_node(key, status, raw):
    """Properties of a STAGE node, normalized."""
    if status not in statuses(key): s.fail('INVALID_STAGE', '단계의 업무 상태를 선택하십시오.')
    if not isinstance(raw, dict): s.fail('INVALID_STAGE_ACTION', '단계별 액션 설정을 확인하십시오.')
    from .itsm_flow import RECEIVING
    out = {}
    for action, value in raw.items():
        if action not in SPEC[key] or status not in SPEC[key][action][0]:
            s.fail('INVALID_STAGE_ACTION', f'{status} 단계에서 지원하지 않는 액션입니다: {LABELS.get(action, action)}')
        if not isinstance(value, dict): s.fail('INVALID_STAGE_ACTION', '단계별 액션 설정을 확인하십시오.')
        s.check_fields(value, ['ask', 'default', 'required', 'roles', 'types'], ['ask', 'default', 'required', 'roles'])
        name, roles, types = label_of(key, action), value['roles'], value.get('types') or {}
        if type(value['ask']) is not bool or type(value['required']) is not bool or value['default'] not in ANSWERS:
            s.fail('INVALID_STAGE_ACTION', f'{name}: 여부 선택·기본값·필수 설정을 확인하십시오.')
        if not isinstance(roles, list) or not roles or any(not isinstance(r, str) or r not in ROLES for r in roles) or len(set(roles)) != len(roles):
            s.fail('INVALID_STAGE_ACTION', f'{name}: 실행할 수 있는 역할을 하나 이상 고르십시오.')
        if not isinstance(types, dict) or types and (action != 'WORK_ORDER' or key != 'CHANGE') or any(m not in MODES for m in types.values()):
            s.fail('INVALID_STAGE_ACTION', f'{name}: 유형별 설정을 확인하십시오.')
        if value['required'] and action == 'ASSIGN': s.fail('INVALID_STAGE_ACTION', '담당자 이관은 필수로 지정할 수 없습니다.')
        if value['required'] and value['default'] == 'N': s.fail('INVALID_STAGE_ACTION', f'{name}: 필수인 액션의 기본값은 N일 수 없습니다.')
        if value['default'] and not value['ask']: s.fail('INVALID_STAGE_ACTION', f'{name}: 기본값은 여부(Y/N)를 물을 때만 지정합니다.')
        if action == 'ASSIGN' and value['ask'] and status in RECEIVING.get(key, ()): s.fail('INVALID_STAGE_ACTION', '접수 전의 담당자 이관은 여부(Y/N)를 묻지 않습니다.')
        out[action] = dict(ask=value['ask'], default=value['default'], required=value['required'], roles=[r for r in ROLES if r in roles], types=dict(types))
    return at_receipt(key, status, out)


def validate_settings(key, status, raw):
    """Button label and periods of a stage, completed with the standard values."""
    known = standard_settings(key, status)
    if not isinstance(raw, dict) or set(raw) - set(known): s.fail('INVALID_STAGE_SETTING', '이 단계에서 지원하지 않는 단계 설정입니다.')
    out = dict(known, **raw)
    for name, value in out.items():
        if name == 'button':
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 40: s.fail('INVALID_STAGE_SETTING', '완료 버튼 이름은 1~40자입니다.')
            out[name] = value.strip()
        elif options_of(key, name):
            title, allowed = options_of(key, name)
            if not isinstance(value, str) or value not in allowed: s.fail('INVALID_STAGE_SETTING', f'{title.split(" · ")[0]}: 목록에서 선택하십시오.')
        elif type(value) is not int or not 0 <= value <= LIMITS.get(name, MAX_DAYS): s.fail('INVALID_STAGE_SETTING', f'{PERIODS[name].split(" · ")[0]}: 0~{LIMITS.get(name, MAX_DAYS)} 사이로 입력하십시오.')
    return out


def check_publish(organization, graph):
    """A required approval stage needs an approver on every service people can request."""
    if graph.get('object_key') != 'SERVICE_REQUEST' or not any((n.get('settings') or {}).get('approval') == 'REQUIRED' for n in graph['nodes']): return
    from .models import CatalogVersion
    from .catalog import own_flow
    latest = {}
    for v in CatalogVersion.objects.filter(organization=organization).select_related('workflow_version').order_by('item_id', 'version'): latest[v.item_id] = v
    missing = sorted(v.name for v in latest.values() if v.available and not own_flow(v) and not v.approver_id)
    if missing:
        s.fail('APPROVER_REQUIRED', '승인 단계를 필수로 하려면 서비스마다 승인자가 있어야 합니다. 승인자가 없는 서비스: ' + ', '.join(missing[:5])
               + (f' 외 {len(missing) - 5}건' if len(missing) > 5 else ''), 409)


def register_settings(key):
    """What the 등록 node carries besides its fields."""
    return dict(settings=standard_settings(key, REGISTER)) if REGISTER in SETTINGS[key] else {}


def _node_defaults(key, status):
    """Name and settings a stage node starts with. A pause or a sub-status is named by its status."""
    from .service_desk import STAGES, _label
    name = next((label for _, label, statuses in STAGES[key] if statuses and statuses[0] == status), None)
    return dict(label=name or _label(key, status), settings=standard_settings(key, status))


def graph(organization, key):
    """Graph of the standard workflow with the rules in force now."""
    current, path = rules(organization, key), statuses(key)
    nodes = [dict(key='start', label='등록', type='START', next=path[0].lower(), **register_settings(key))]
    for i, st in enumerate(path):
        nodes.append(dict(key=st.lower(), **_node_defaults(key, st), type='STAGE', status=st, stage_actions=current.get(st, {}),
                          next=path[i + 1].lower() if i + 1 < len(path) else 'end'))
    return dict(object_key=key, stage_only=True, start='start', fields=[], nodes=[*nodes, dict(key='end', label='끝', type='END')])


def current_draft(definition):
    """The draft as the designer shows it: the built-in standard while nobody has changed it, otherwise the saved draft
    without stages and actions the process no longer has. Saving in the designer stores it."""
    draft, key = definition.draft, definition.draft.get('object_key')
    if key not in SPEC: return draft
    if definition.published_id and untouched(definition.published) and draft == definition.published.graph:
        fresh = graph(definition.organization, key)
        return dict(fresh, positions=_positions(draft, fresh['nodes']))
    known = statuses(key)
    gone = {n['key']: n.get('next') for n in draft['nodes'] if n['type'] == 'STAGE' and n.get('status') not in known}

    def follow(target):
        seen = set()
        while target in gone and target not in seen: seen.add(target); target = gone[target]
        return target
    nodes, plain = [], not any('settings' in n for n in draft['nodes'])
    for n in draft['nodes']:
        if n['key'] in gone: continue
        n = dict(n)
        if plain and n['type'] == 'STAGE': n.update(_node_defaults(key, n['status']))  # its old names were never used
        elif plain and n['type'] == 'START': n['label'] = '등록'
        if n.get('next'): n['next'] = follow(n['next'])
        if n['type'] == 'STAGE': n['stage_actions'] = at_receipt(key, n['status'], {a: r for a, r in n['stage_actions'].items() if a in SPEC[key] and n['status'] in SPEC[key][a][0]})
        nodes.append(n)
    present = {n.get('status') for n in nodes}
    for at, st in enumerate(known):  # statuses the process gained since: after the one they belong to
        before = next((n for n in nodes if at and n.get('status') == known[at - 1]), None)
        if st not in ADDED or st in present or not before or any(n['key'] == st.lower() for n in nodes): continue
        nodes.insert(nodes.index(before) + 1, dict(key=st.lower(), **_node_defaults(key, st), type='STAGE', status=st,
                                                   stage_actions=_built_in(definition.organization, key)[st], next=before['next']))
        before['next'] = st.lower()
    return dict(draft, nodes=nodes, positions=_positions(draft, nodes))


def _positions(draft, nodes):
    keys = {n['key'] for n in nodes}
    return {k: v for k, v in (draft.get('positions') or {}).items() if k in keys}


def install(p, key, reason, request_id):
    """Creates the standard workflow of a process. Version 1 is what applies already, so it needs no review of its own;
    every later change goes through draft, independent review and publication."""
    from . import process_engine as engine
    from .itsm_flow import LABELS as TICKETS
    PROCESS = {**TICKETS, **RECORDS}
    if key not in SPEC: s.fail('INVALID_PROCESS', '업무 종류를 확인하십시오.')
    found = ProcessDefinition.objects.filter(organization=p.organization, code=CODES[key]).first()
    if found:
        if not found.draft.get('stage_only'): s.fail('CODE_IN_USE', f'같은 코드({CODES[key]})의 다른 정의가 있습니다.', 409)
        return found, False
    value = ProcessDefinition(organization=p.organization, kind='WORKFLOW', code=CODES[key], name=f'{PROCESS[key]} 표준 워크플로우', row_version=0, draft_author=p)
    value.draft = engine.validate(p, 'WORKFLOW', graph(p.organization, key))
    value.save()
    engine.publish_version(p, value, value.draft, engine.digest(value.draft), p, reason, request_id, source='STANDARD')
    return value, True


def overview(organization):
    """Standard workflows on the workflow list page."""
    from .itsm_flow import LABELS as TICKETS
    PROCESS = {**TICKETS, **RECORDS}
    found = {d.code: d for d in ProcessDefinition.objects.filter(organization=organization, code__in=CODES.values()).select_related('published')}
    return [dict(process=k, label=f'{PROCESS[k]} 표준 워크플로우', definition=found.get(code), applied=workflow(organization, k),
                 actions=' · '.join(label_of(k, a) for a in SPEC[k])) for k, code in CODES.items()]
