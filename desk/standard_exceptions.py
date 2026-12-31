"""표준 예외: a deviation from the process standard is registered, approved for a scope and a time, and reviewed (ADR-101).

A deviation is something the policies and the designers do not offer as a choice: a policy value outside its range, a
workflow, approval line, screen or code made differently from the standard, or a feature developed differently. Choosing
another value inside the range is an adjustment and needs no exception.

  DRAFT      written; the documents that give the reason are named
  REVIEW     asked for; an approval line of 결재선 관리 decides (approval_lines, `STD_EXCEPTION`)
  APPROVED   may be built or set now, inside the scope and until the end date
  APPLIED    in use, and written down in the documents
  EXTENDING  in use; a later end date waits for the same approval line
  EXPIRED    past its end date: only an extension or the way back to the standard is left
  CLOSED     returned to the standard, taken over by a new version of it, or cancelled

Everything that was done stands in ExceptionLog, which nobody can change. An urgent exception that belongs to an emergency
change may be used first (`first`) and is submitted afterwards; a refusal takes the value back.

How long, how many days and by whom are settings: the policies `exception.approval` and `exception.period`, and the
approval lines. What can never be left is in NEVER.
"""
import re
import uuid
from datetime import date, timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import services as s, tenancy
from .models import ChangeRequest, ExceptionDocument, ExceptionLog, Notification, Person, StandardException

KEY = 'STD_EXCEPTION'
KINDS = {'DEV': '개발', 'SET': '설정'}
GRADES = {'NORMAL': '일반', 'MAJOR': '중요'}
STAGES = {'DRAFT': '등록', 'REVIEW': '승인', 'APPROVED': '적용', 'APPLIED': '적용', 'EXTENDING': '적용', 'EXPIRED': '적용', 'CLOSED': '종료'}
LABELS = {'DRAFT': '작성 중', 'REVIEW': '승인 대기', 'APPROVED': '적용 준비', 'APPLIED': '진행 중', 'EXTENDING': '연장 승인 대기', 'EXPIRED': '기한 초과', 'CLOSED': '종료'}
RESULTS = {'RETURNED': '표준 복귀', 'REVISED': '표준 개정', 'CANCELLED': '신청 취소'}
ENVIRONMENTS = {'development': '개발', 'staging': '검증', 'production': '운영', 'unspecified': '환경 미지정'}
DOCUMENTS = {'DESIGN': '설계서', 'CONFIG': '설정 정의서', 'STANDARD_COPY': '표준 설계서의 사업 복사본', 'LEDGER': '표준 예외 대장', 'TEST': '시험 결과서', 'CHANGE_PLAN': '변경계획·릴리스 계획', 'GUIDE': '운영·사용자 안내서',
             'STANDARD': '표준 설계서 원본', 'OTHER': '그 밖의 문서'}
ACTIONS = {'CREATED': '등록', 'UPDATED': '내용 수정', 'SUBMITTED': '상신', 'WITHDRAWN': '회수', 'VOTED': '단계 승인', 'APPROVED': '승인', 'REJECTED': '승인 반려', 'FIRST_APPLIED': '먼저 적용', 'VALUE_APPLIED': '값 적용', 'TAKEN_BACK': '원래 값으로 되돌림',
           'APPLIED': '적용 완료', 'EXTENSION_ASKED': '연장 신청', 'EXTENDED': '연장 승인', 'EXTENSION_REFUSED': '연장 반려', 'EXPIRED': '기한 초과', 'CLOSED': '종료', 'DOCUMENT': '근거 문서 등록', 'DOCUMENT_UPDATED': '근거 문서 수정',
           'DOCUMENT_CHECKED': '근거 문서 확인', 'IMPORTED': '설정 이관으로 등록'}
IN_USE = ('APPROVED', 'APPLIED', 'EXTENDING', 'EXPIRED')
# numbers no exception can be asked for: 본인 승인 금지, 서버 검사, 이력 보존, 고객사 분리, 첫 건 뒤에 잠긴 값, 이 절차
NEVER = {'P-06': '본인 승인 금지', 'C-09': '본인 승인 금지', 'P-09': '서버 검사', 'P-11': '이력 보존', 'C-20': '이력 보존', 'P-17': '고객사 분리', 'C-40': '고객사 분리', 'P-18': '첫 건 뒤에 잠긴 값', 'C-39': '첫 건 뒤에 잠긴 값', 'C-44': '첫 건 뒤에 잠긴 값',
         'P-19': '표준 예외 절차', 'C-49': '표준 예외 절차'}
# policies whose values decide on approvals, permissions, personal data, target or retention times: always 중요
WEIGHTY = {'approval.deadline', 'approval.substitute', 'request.approver', 'request.response', 'common.role_scope', 'common.identity_check', 'privacy.contacts', 'settings.approval', 'incident.security', 'retention', 'exception.approval', 'exception.period', 'exception.check'}
TEXTS = {'standard_text': ('표준 내용', 2000), 'applied_text': ('실제 적용 내용', 2000), 'reason': ('사유', 2000), 'alternatives': ('검토한 대안', 2000), 'risk': ('영향과 위험을 줄이는 방법', 2000), 'scope': ('적용 범위(업무·화면)', 500)}
FIELDS = ['kind', 'grade', 'standards', *TEXTS, 'environments', 'starts_on', 'expires_on', 'urgent', 'change', 'responsible_id', 'policy_key', 'policy_values', 'covers']
LEDGER = ['예외 번호', '구분', '중요도', '벗어난 표준 번호', '표준 내용', '실제 적용 내용', '사유와 검토한 대안', '적용 범위', '신청자·신청일', '승인자·승인일', '만료일(연장 횟수)', '근거 문서·버전·위치', '변경·릴리스 번호', '단계', '종료일과 결과']


# ---------------------------------------------------------------- who

def _allowed(p, *codes):
    from .permissions import allowed
    return any(allowed(p, code) for code in codes)


def may_ask(p): return _allowed(p, 'config.manage', 'workflow.manage', 'service.manage', 'standard.review')


def sees_all(p): return may_ask(p) or _allowed(p, 'policy.approve', 'sla.confirm')


def may_open(p): return _allowed(p, 'console.access') and sees_all(p)


def require_reader(p):
    if not may_open(p): s.fail('FORBIDDEN', '표준 예외를 볼 권한이 없습니다.', 403)


def visible(p):
    from .approval_lines import involved
    rows = StandardException.objects.filter(organization=p.organization)
    return rows if sees_all(p) else rows.filter(Q(created_by=p) | Q(responsible=p) | involved(p, KEY))


def managers(organization):
    from .permissions import people_with
    return list(people_with(organization, 'standard.review'))


def owners(organization):
    from . import duties
    return duties.people(organization, 'SLA_CONFIRM')


def mine(p, row): return p.id in (row.created_by_id, row.responsible_id)


def handles(p, row): return mine(p, row) or _allowed(p, 'standard.review', 'config.manage')


def waiting(p):
    """Records whose approval line asks for this person."""
    from .approval_lines import asked
    return StandardException.objects.filter(organization=p.organization, status__in=('REVIEW', 'EXTENDING'), id__in=asked(p, KEY))


def tasks(p):
    """What the applicant and the person responsible still have to do."""
    today = timezone.localdate()
    soon = Q(status='APPLIED', expires_on__lte=today + timedelta(days=30)) | Q(status='EXPIRED')
    return StandardException.objects.filter(Q(created_by=p) | Q(responsible=p), organization=p.organization).filter(Q(status__in=('DRAFT', 'APPROVED')) | soon)


# ---------------------------------------------------------------- reading

def environment():
    from .environments import current
    return current()


def _here(row): return not row.environments or environment() in row.environments


def usable(row, today=None):
    """Its value and its deviations are accepted now, in this environment."""
    today = today or timezone.localdate()
    if not _here(row) or not row.starts_on <= today <= row.expires_on: return False
    return row.status in ('APPROVED', 'APPLIED', 'EXTENDING') or bool(row.first_applied_at) and row.status in ('DRAFT', 'REVIEW')


def overdue(row, today=None): return row.status in IN_USE and row.expires_on < (today or timezone.localdate())


def _for_policy(organization, tenant_id, key):
    with tenancy.everything():
        return list(StandardException.objects.filter(organization=organization, tenant_id=tenant_id, policy_key=key).exclude(status='CLOSED').order_by('-created_at'))


def allows(organization, tenant_id, key, values):
    """The exception that lets a policy have exactly these values, or None."""
    return next((x for x in _for_policy(organization, tenant_id, key) if usable(x) and x.policy_values == values), None)


def expired_for(organization, tenant_id, key): return next((x for x in _for_policy(organization, tenant_id, key) if overdue(x) and _here(x)), None)


def refuse_expired(row):
    s.fail('EXCEPTION_EXPIRED', f'표준 예외 {row.number}의 기한({row.expires_on.isoformat()})이 지났습니다. 표준 예외 관리에서 연장을 승인받거나 표준으로 되돌리십시오.', 409, dict(exception=row.number, expires_on=row.expires_on.isoformat(), url=f'/standard-exceptions/{row.id}'))


def by_policy(organization, tenant_id=None):
    """{policy key: exception} of the values in use, for the policy list."""
    out = {}
    with tenancy.everything():
        for row in StandardException.objects.filter(organization=organization, tenant_id=tenant_id).exclude(policy_key='').exclude(status='CLOSED').order_by('created_at'):
            if row.status in IN_USE or row.first_applied_at: out[row.policy_key] = row
    return out


def covering(organization):
    """{deviation: exception} of what may stand differently now; the expired ones are told apart by overdue()."""
    out = {}
    with tenancy.everything():
        for row in StandardException.objects.filter(organization=organization).exclude(status='CLOSED').order_by('created_at'):
            if usable(row) or overdue(row) and _here(row): out.update({ident: row for ident in row.covers if ident not in out or usable(row)})
    return out


# ---------------------------------------------------------------- history and notices

def _log(actor, row, action, request_id, before=None, after=None, note=''):
    ExceptionLog.objects.create(organization_id=row.organization_id, exception=row, action=action, actor=actor, before=before or {}, after=after or {}, note=note)
    s.record(actor or row.created_by, row, f'STD_EXCEPTION_{action}', request_id, before=before, after=dict(after or {}, number=row.number))


def _tell(row, people, what, body, skip=None, dispatch=None):
    from .process_marks import tell
    tell(KEY, row, [x for x in people if x], what, body, skip=skip, dispatch=dispatch)


def _once(row, people, what, body, *parts):
    dispatch = uuid.uuid5(row.id, ':'.join(map(str, parts))).hex
    if Notification.objects.filter(object_id=row.id, dispatch_key=dispatch).exists(): return 0
    _tell(row, people, what, body, dispatch=dispatch)
    return 1


# ---------------------------------------------------------------- shown

def _name(person): return person.display_name if person else ''


def _day(at): return timezone.localtime(at).date().isoformat() if at else ''


def policy_text(row, values):
    from .policies import POLICIES, text_of
    return text_of(row.policy_key, values) if values and row.policy_key in POLICIES else ''


def approvals(row):
    """[(name, day, text)] of the decisions on the last request that was approved here or where it came from."""
    from .models import ApprovalSeat
    if row.origin: return [(x.get('name', ''), x.get('day', ''), x.get('step', '')) for x in row.origin.get('approvals', [])]
    seats = ApprovalSeat.objects.filter(round__object_key=KEY, round__object_id=row.id, round__state='APPROVED', state='APPROVED').select_related('decided_by', 'round').order_by('round__created_at', 'step')
    return [(x.decided_by.display_name, _day(x.decided_at), x.label) for x in seats]


def data(row, detail=False):
    out = dict(id=str(row.id), number=row.number, title=row.title, kind=row.kind, kind_label=KINDS[row.kind], grade=row.grade, grade_label=GRADES[row.grade], status=row.status, stage=STAGES[row.status],
               status_label='기한 초과' if overdue(row) and row.status in ('APPROVED', 'APPLIED') else LABELS[row.status], standards=row.standards, scope=row.scope, starts_on=row.starts_on.isoformat(), expires_on=row.expires_on.isoformat(), overdue=overdue(row),
               extensions=row.extensions, urgent=row.urgent, references=row.references, created_by=_name(row.created_by), created_on=_day(row.created_at), customer=row.tenant.name if row.tenant_id else '', row_version=row.row_version,
               result=RESULTS.get(row.result, ''), closed_on=row.closed_on.isoformat() if row.closed_on else '', policy_key=row.policy_key, documents=[dict(name=d.name, version=d.version) for d in sorted(row.documents.all(), key=lambda d: d.created_at)])
    if detail:
        out.update({k: getattr(row, k) for k in ('standard_text', 'applied_text', 'reason', 'alternatives', 'risk', 'test_result', 'result_note', 'extension', 'covers', 'origin')}, responsible=_name(row.responsible), responsible_id=str(row.responsible_id),
                   environments=row.environments, environment_text=', '.join(ENVIRONMENTS.get(x, x) for x in row.environments) or '모든 환경', change=dict(number=row.change.number, url=f'/work/changes/{row.change_id}') if row.change_id else None,
                   policy_text=policy_text(row, row.policy_values), before_text=policy_text(row, row.before_values), first_applied_at=row.first_applied_at.isoformat() if row.first_applied_at else None,
                   documents=[_document(d) for d in row.documents.select_related('written_by', 'checked_by').order_by('created_at', 'id')],
                   approvals=[dict(name=n, day=d, step=t) for n, d, t in approvals(row)],
                   history=[dict(at=timezone.localtime(x.created_at).strftime('%Y-%m-%d %H:%M'), action=ACTIONS.get(x.action, x.action), actor=_name(x.actor) or '자동 처리', before=_pairs(x.before), after=_pairs(x.after), note=x.note) for x in row.logs.select_related('actor').order_by('-created_at', '-id')])
    return out


def _document(d):
    return dict(id=str(d.id), kind=d.kind, kind_label=DOCUMENTS.get(d.kind, d.kind), name=d.name, version=d.version, place=d.place, address=d.address, link=d.address if re.match(r'(https?://|/)', d.address) else '',
                written_by=_name(d.written_by), checked_by=_name(d.checked_by), checked_at=d.checked_at.isoformat() if d.checked_at else None, row_version=d.row_version)


NAMES = {**{k: v for k, (v, _) in TEXTS.items()}, 'kind': '구분', 'grade': '중요도', 'standards': '벗어난 표준 번호', 'environments': '환경', 'starts_on': '적용 시작일', 'expires_on': '만료일', 'urgent': '긴급', 'change': '긴급 변경', 'responsible': '맡은 사람',
         'status': '진행 값', 'values': '값', 'environment': '적용한 환경', 'references': '변경·릴리스 번호', 'test_result': '시험 결과', 'document': '문서', 'version': '버전', 'place': '적은 위치', 'address': '주소', 'step': '결재 단계', 'result': '종료 결과',
         'documents': '문서 버전', 'extensions': '연장 횟수', 'keep_reason': '표준으로 돌아가지 못하는 이유', 'revision': '표준 개정 검토', 'covers': '자동 비교 항목', 'scope': '적용 범위'}


def _pairs(values): return ' · '.join(f'{NAMES.get(k, k)}: {", ".join(map(str, v)) if isinstance(v, list) else v}' for k, v in (values or {}).items() if v not in ('', None, []))


def ledger(rows):
    """The lines of the 표준 예외 대장, in the columns of the standard."""
    out = []
    for row in rows:
        d = data(row)
        out.append([row.number, d['kind_label'], d['grade_label'], ', '.join(row.standards), row.standard_text, row.applied_text + (f' ({policy_text(row, row.policy_values)})' if row.policy_values else ''),
                    f'{row.reason}\n대안: {row.alternatives}', ', '.join(x for x in (d['customer'], row.scope, ', '.join(ENVIRONMENTS.get(x, x) for x in row.environments)) if x), f"{d['created_by']} / {d['created_on']}",
                    ', '.join(dict.fromkeys(n for n, _, _ in approvals(row))) + (f' / {approvals(row)[-1][1]}' if approvals(row) else ''), f"{d['expires_on']} ({row.extensions})",
                    '\n'.join(f'{x.name} {x.version}, {x.place}'.replace(' ,', ',') for x in row.documents.all()), ', '.join(x for x in (row.change.number if row.change_id else '', row.references) if x),
                    f"{d['stage']}, {d['status_label']}", f"{d['closed_on']} {d['result']}".strip()])
    return out


def export(rows):
    import csv, io
    from .privacy_log import _cell
    out = io.StringIO(); writer = csv.writer(out); writer.writerow(LEDGER)
    for line in ledger(rows): writer.writerow([_cell(x) for x in line])
    return ('\ufeff' + out.getvalue()).encode('utf-8')


def find(p, ident):
    row = visible(p).select_related('created_by', 'responsible', 'change', 'tenant').filter(id=s.identifier(ident)).first()
    if not row: s.fail('NOT_FOUND', '표준 예외를 찾을 수 없습니다.', 404)
    return row


def detail(p, ident):
    from .approval_lines import may_vote, names, panel
    from .policies import value
    row = find(p, ident)
    own, open_ = handles(p, row), row.status != 'CLOSED'
    urgent = row.urgent and not row.first_applied_at and row.status in ('DRAFT', 'REVIEW') and value(row, 'exception.approval', 'urgent') == 'ON'
    out = dict(data(row, True), approval=panel(KEY, row), waits_for=names(KEY, row),
               can=dict(edit=own and row.status == 'DRAFT' and not row.first_applied_at, submit=own and row.status == 'DRAFT', withdraw=mine(p, row) and row.status == 'REVIEW', first=own and urgent,
                        decide=row.status in ('REVIEW', 'EXTENDING') and may_vote(p, KEY, row), apply=own and row.status == 'APPROVED' and bool(row.policy_values) and not in_force(row), complete=own and row.status == 'APPROVED',
                        extend=own and row.status in ('APPLIED', 'EXPIRED'), close=own and row.status in ('DRAFT', 'APPROVED', 'APPLIED', 'EXPIRED') and not (row.status == 'DRAFT' and row.first_applied_at),
                        document=own and open_, check=open_ and _allowed(p, 'standard.review') and not mine(p, row)))
    out['blocked'] = [text for ok, text in ((row.documents.exists(), '근거 문서를 하나 이상 등록하십시오.'),) if not ok] if row.status == 'DRAFT' else [f'{d.name}: 고친 문서의 버전을 적으십시오.' for d in row.documents.all() if not d.version] if row.status == 'APPROVED' else []
    if row.status == 'APPROVED' and row.policy_values and not in_force(row): out['blocked'].insert(0, '승인된 값이 아직 적용되지 않았습니다.')
    out['months'] = months(row)
    out['last_day'] = add_months(row.expires_on, months(row)).isoformat()
    out['review_from'] = value(row, 'exception.period', 'review_from')
    out['needs_revision'] = row.extensions + 1 >= out['review_from']
    out['results'] = [(k, RESULTS[k]) for k in (('CANCELLED',) if row.status == 'DRAFT' else ('RETURNED', 'REVISED', 'CANCELLED') if row.status == 'APPROVED' else ('RETURNED', 'REVISED'))]
    return out


def in_force(row):
    """The approved policy value is the one that applies now."""
    from .policies import POLICIES, held
    return row.policy_key in POLICIES and held(row.organization, row.tenant, row.policy_key) == row.policy_values


# ---------------------------------------------------------------- checks

def add_months(day, n):
    from calendar import monthrange
    month = day.month - 1 + n
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def months(row):
    from .policies import value
    return value(row, 'exception.period', 'setting_months' if row.kind == 'SET' else 'develop_months')


def _date(raw, label, required=True):
    if raw in (None, '') and not required: return None
    try: return date.fromisoformat(raw)
    except (TypeError, ValueError): s.fail('INVALID_DATE', f'{label}을(를) 확인하십시오.')


def standards(raw):
    """'C-30, G-09' or a list -> the numbers, each once; those no exception exists for are refused."""
    parts = raw if isinstance(raw, list) else re.split(r'[,\n]', raw) if isinstance(raw, str) else []
    if any(not isinstance(x, str) for x in parts): parts = []
    out = list(dict.fromkeys(x.strip() for x in parts if x.strip()))
    if not out or len(out) > 20 or any(len(x) > 40 for x in out): s.fail('INVALID_FIELD', '벗어난 표준 번호를 하나 이상 적으십시오. 여러 개는 쉼표로 잇습니다.')
    never = [x for x in out if x.upper() in NEVER]
    if never: s.fail('NO_EXCEPTION', f'{", ".join(f"{x} {NEVER[x.upper()]}" for x in never)}은(는) 예외로도 벗어날 수 없습니다.', 422, dict(standards=never, exception_allowed=False))
    return out


def weighty(numbers, policy_key='', covers=()):
    """Why this has to be 중요, or ''."""
    from .policy_rules import FIXED
    fixed = {d['no'] for d in FIXED}
    found = [x for x in numbers if x.upper().startswith('P-') or x in fixed]
    if found: return f'{", ".join(found)}은(는) 설계 원칙이나 고정 원칙입니다'
    if policy_key in WEIGHTY: return '승인, 권한, 개인정보, 목표 시간, 보관 기간을 정하는 설정입니다'
    if any(x.startswith('LINE:') for x in covers): return '결재선을 벗어납니다'
    return ''


def _policy_part(p, row, given):
    from . import policies
    key, values = given.get('policy_key') or '', given.get('policy_values')
    if not key: return
    definition = policies._definition(key)
    if row.kind != 'SET': s.fail('INVALID_FIELD', '정책 값은 설정 예외로 신청하십시오.')
    row.policy_key, row.policy_values = key, policies.outside(key, values)
    if definition.get('shared'): row.tenant = None
    row.before_values = policies.held(p.organization, row.tenant, key)
    if definition['no'] not in row.standards: row.standards = [definition['no'], *row.standards]


def _change(p, raw):
    from .change_control import change_query
    row = change_query(p).filter(number=str(raw).strip()).first()
    if not row: s.fail('NOT_FOUND', '긴급 변경을 찾을 수 없습니다. 변경 번호를 확인하십시오.', 404)
    if row.type != 'EMERGENCY' or row.status in ('CLOSED', 'CANCELLED', 'REJECTED'): s.fail('NOT_EMERGENCY', '끝나지 않은 긴급 변경만 연결할 수 있습니다.', 422)
    return row


def _fill(p, row, given):
    s.check_fields(given, [*FIELDS, 'expected_version'], ['grade', 'standards', *TEXTS, 'expires_on', 'responsible_id'])
    if given.get('kind', row.kind) not in KINDS or given['grade'] not in GRADES: s.fail('INVALID_FIELD', '구분과 중요도를 고르십시오.')
    row.kind, row.grade = given.get('kind') or row.kind, given['grade']
    row.standards = standards(given['standards'])
    for name, (label, limit) in TEXTS.items():
        raw = given[name]
        if not isinstance(raw, str) or not raw.strip() or len(raw) > limit: s.fail('INVALID_FIELD', f'{label}을(를) {limit}자 안으로 입력하십시오.')
        setattr(row, name, raw.strip())
    chosen = given.get('environments') or []
    if not isinstance(chosen, list) or any(x not in ENVIRONMENTS for x in chosen): s.fail('INVALID_FIELD', '적용할 환경을 고르십시오.')
    row.environments = [x for x in ENVIRONMENTS if x in chosen]
    covers = given.get('covers') or []
    if isinstance(covers, str): covers = [x for x in covers.split('\n') if x.strip()]
    if not isinstance(covers, list) or len(covers) > 50 or any(not isinstance(x, str) or not re.fullmatch(r'(FLOW|LINE|SCREEN|CODE):[^\n]{1,300}', x.strip()) for x in covers): s.fail('INVALID_FIELD', '자동 비교 항목을 확인하십시오.')
    row.covers = [x.strip() for x in covers]
    _policy_part(p, row, dict(policy_key=given.get('policy_key', row.policy_key), policy_values=given.get('policy_values', row.policy_values)))
    why = weighty(row.standards, row.policy_key, row.covers)
    if why and row.grade != 'MAJOR': s.fail('MAJOR_REQUIRED', f'중요도를 중요로 고르십시오. {why}.', 422)
    today = timezone.localdate()
    row.starts_on, row.expires_on = _date(given.get('starts_on'), '적용 시작일', False) or today, _date(given['expires_on'], '만료일')
    if row.starts_on < today and row._state.adding: s.fail('INVALID_DATE', '적용 시작일은 오늘부터 고르십시오.')
    row.organization = p.organization if row._state.adding else row.organization
    _within(row)
    row.urgent = given.get('urgent') is True
    row.change = _change(p, given.get('change')) if row.urgent else None
    row.responsible = Person.objects.filter(organization=p.organization, active=True, id=s.identifier(given['responsible_id'])).first()
    if not row.responsible: s.fail('NOT_FOUND', '개발이나 설정을 맡은 사람을 고르십시오.', 404)


def _within(row):
    n = months(row)
    last = add_months(max(row.starts_on, timezone.localdate()), n)
    if not row.starts_on <= row.expires_on or row.expires_on < timezone.localdate(): s.fail('INVALID_DATE', '만료일은 적용 시작일 뒤의 날짜여야 합니다.')
    if row.expires_on > last: s.fail('EXCEPTION_TOO_LONG', f'{KINDS[row.kind]} 예외는 최대 {n}개월입니다. 만료일은 {last.isoformat()}까지 고를 수 있습니다.')


def _shot(row):
    out = {k: getattr(row, k) for k in ('kind', 'grade', 'standards', *TEXTS, 'environments', 'urgent', 'covers')}
    out.update(kind=KINDS[row.kind], grade=GRADES[row.grade], starts_on=row.starts_on.isoformat(), expires_on=row.expires_on.isoformat(), environments=[ENVIRONMENTS[x] for x in row.environments], urgent='예' if row.urgent else '아니오',
               change=row.change.number if row.change_id else '', responsible=_name(row.responsible))
    if row.policy_values: out['values'] = policy_text(row, row.policy_values)
    return out


# ---------------------------------------------------------------- commands

def _get(p, ident, given, statuses, fields=(), required=()):
    s.check_fields(given, [*fields, 'expected_version'], [*required, 'expected_version'])
    row = visible(p).select_for_update(of=('self',)).filter(id=s.identifier(ident)).first()
    if not row: s.fail('NOT_FOUND', '표준 예외를 찾을 수 없습니다.', 404)
    s.version(row, given)
    if row.status not in statuses: s.fail('INVALID_STATE', f'{LABELS[row.status]} 상태에서는 할 수 없습니다.', 409)
    return row


def _own(p, row):
    if not handles(p, row): s.fail('FORBIDDEN', '신청한 사람과 맡은 사람, 표준 관리자만 할 수 있습니다.', 403)


def _save(row):
    with tenancy.everything(): s.bump(row)  # a decision on a common exception is not a change of the common value itself
    return row


def _said(given, name, label, limit=2000, required=True):
    raw = given.get(name) or ''
    if not isinstance(raw, str) or len(raw) > limit or required and not raw.strip(): s.fail('INVALID_FIELD', f'{label}을(를) {limit}자 안으로 입력하십시오.')
    return raw.strip()


def create(p, given, request_id, target):
    if not may_ask(p): s.fail('FORBIDDEN', '표준 예외를 신청할 권한이 없습니다.', 403)
    from .numbers import new
    row = StandardException(organization=p.organization, tenant_id=tenancy.current() if tenancy.several(p.organization_id) else None, kind=given.get('kind') or 'DEV', created_by=p)
    _fill(p, row, given)
    if row.policy_key and any(x.policy_key == row.policy_key for x in _for_policy(p.organization, row.tenant_id, row.policy_key)):
        found = next(x for x in _for_policy(p.organization, row.tenant_id, row.policy_key))
        s.fail('EXCEPTION_OPEN', f'같은 설정의 표준 예외 {found.number}이(가) 있습니다. 먼저 종료하거나 그 건을 쓰십시오.', 409)
    row.number = new(p.organization, 'EXC')
    with tenancy.everything(): row.save()  # its customer was chosen above; an exception of a common policy has none
    _log(p, row, 'CREATED', request_id, after=_shot(row))
    return dict(id=str(row.id), number=row.number), 201


def update(p, given, request_id, target):
    row = visible(p).select_for_update(of=('self',)).filter(id=s.identifier(target)).first()
    if not row: s.fail('NOT_FOUND', '표준 예외를 찾을 수 없습니다.', 404)
    s.version(row, given); _own(p, row)
    if row.status != 'DRAFT' or row.first_applied_at: s.fail('INVALID_STATE', '등록 단계에서만 고칠 수 있습니다.', 409)
    before = _shot(row)
    _fill(p, row, given)
    _save(row)
    after = _shot(row)
    changed = [k for k in after if before.get(k) != after[k]]
    if not changed: s.fail('NOTHING_CHANGED', '바뀐 내용이 없습니다.', 409)
    _log(p, row, 'UPDATED', request_id, {k: before.get(k) for k in changed}, {k: after[k] for k in changed})
    return data(row), 200


def _start_line(p, row):
    from . import approval_lines as lines
    version = lines.find(KEY, 'REVIEW', row)
    if not version:
        s.fail('EXCEPTION_LINE_REQUIRED', f'표준 예외({KINDS[row.kind]}, {GRADES[row.grade]})에 적용하는 결재선이 없습니다. 결재선 관리에서 "표준 예외 · 승인"의 결재선을 게시하거나 표준 패키지를 설치하십시오.', 409)
    lines.start(p, KEY, row, version)


def submit(p, given, request_id, target):
    row = _get(p, target, given, ('DRAFT',)); _own(p, row)
    if not row.documents.exists(): s.fail('DOCUMENT_REQUIRED', '근거 문서가 없습니다. 예외의 근거를 적은 문서와 위치를 먼저 등록하십시오.', 409)
    _within(row)
    if row.policy_key:
        from .policies import held, outside
        outside(row.policy_key, row.policy_values)  # the range may have been changed meanwhile
        if not row.first_applied_at: row.before_values = held(row.organization, row.tenant, row.policy_key)
    row.status, row.submitted_at = 'REVIEW', timezone.now()
    _save(row)
    _start_line(p, row)
    _log(p, row, 'SUBMITTED', request_id, dict(status=LABELS['DRAFT']), dict(status=LABELS['REVIEW']))
    return data(row), 200


def withdraw(p, given, request_id, target):
    from .approval_lines import approvers_so_far, withdraw as stop
    row = _get(p, target, given, ('REVIEW',), ['reason'], ['reason'])
    if not mine(p, row): s.fail('FORBIDDEN', '신청한 사람과 맡은 사람만 회수할 수 있습니다.', 403)
    note = _said(given, 'reason', '사유', 500)
    asked = approvers_so_far(KEY, row)
    stop(KEY, row)
    row.status = 'DRAFT'
    _save(row)
    _log(p, row, 'WITHDRAWN', request_id, note=note)
    _tell(row, [*asked, row.created_by, row.responsible], '표준 예외 회수', f'{p.display_name}이(가) 승인 요청을 회수했습니다. 결정할 필요가 없습니다. 고쳐서 다시 상신하면 새로 알립니다.\n사유: {note}', skip=p.id)  # N-87
    return data(row), 200


def decide(p, given, request_id, target):
    from . import approval_lines as lines
    row = _get(p, target, given, ('REVIEW', 'EXTENDING'), ['decision', 'reason'], ['decision'])
    if given['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_INPUT', '승인 또는 승인 반려를 선택하십시오.')
    if str(p.id) in lines.barred(KEY, row.status, row) and not lines.may_vote(p, KEY, row): s.fail('SELF_APPROVAL', '신청한 사람과 그 개발이나 설정을 맡은 사람은 승인할 수 없습니다.', 403)
    note, extending = _said(given, 'reason', '반려 사유', 2000, given['decision'] == 'REJECT'), row.status == 'EXTENDING'
    round_ = lines.open_round(KEY, row)
    step = next((x.label for x in lines.waiting_seats(round_)), '') if round_ else ''
    done = lines.decide(p, KEY, row, given['decision'], note, request_id)
    concerned = [row.created_by, row.responsible]
    if not done:
        _save(row)
        _log(p, row, 'VOTED', request_id, after=dict(step=step), note=note)
        return data(row), 200
    asked = row.extension or {}
    if done == 'APPROVE' and extending:
        before = dict(expires_on=row.expires_on.isoformat(), extensions=row.extensions)
        row.expires_on, row.extensions, row.extension, row.status = date.fromisoformat(asked['expires_on']), row.extensions + 1, None, 'APPLIED'
        _save(row)
        _log(p, row, 'EXTENDED', request_id, before, dict(step=step, expires_on=row.expires_on.isoformat(), extensions=row.extensions), note)
        _tell(row, concerned, '표준 예외 연장 승인', f'만료일이 {row.expires_on.isoformat()}로 바뀌었습니다.' + (f'\n의견: {note}' if note else ''), skip=p.id)
    elif extending:
        row.extension = None
        row.status = 'EXPIRED' if row.expires_on < timezone.localdate() else 'APPLIED'
        _save(row)
        _log(p, row, 'EXTENSION_REFUSED', request_id, after=dict(step=step), note=note)
        _tell(row, concerned, '표준 예외 연장 반려', f'만료일은 {row.expires_on.isoformat()} 그대로입니다. 그 전에 표준으로 되돌리십시오.\n사유: {note}', skip=p.id)
    elif done == 'APPROVE':
        row.status = 'APPROVED'
        _save(row)
        _log(p, row, 'APPROVED', request_id, dict(status=LABELS['REVIEW']), dict(step=step, status=LABELS['APPROVED']), note)
        _tell(row, concerned, '표준 예외 승인', '승인된 범위와 기간 안에서만 적용하십시오. 고친 문서의 버전을 적으면 적용 완료로 바꿀 수 있습니다.' + (f'\n의견: {note}' if note else ''), skip=p.id)
    else:
        row.status = 'DRAFT'
        _save(row)
        _log(p, row, 'REJECTED', request_id, dict(status=LABELS['REVIEW']), dict(step=step, status=LABELS['DRAFT']), note)
        back = _take_back(p, row, request_id) if row.first_applied_at else ''
        _tell(row, concerned, '표준 예외 승인 반려', f'사유: {note}' + (f'\n{back}' if back else ''), skip=p.id)
    return data(row), 200


def _take_back(p, row, request_id, action='TAKEN_BACK'):
    """What was used before the approval goes: the policy value returns by itself, a deployment is put back by the people."""
    row.first_applied_at = None
    if row.policy_values and in_force(row):
        from .policies import exceptional
        now, before = policy_text(row, row.policy_values), row.before_values
        exceptional(p, row, before, f'{row.number} 되돌림', request_id, linked=False, restored=True)
        _save(row)
        _log(p, row, action, request_id, dict(values=now), dict(values=policy_text(row, before)))
        return '먼저 적용한 값은 원래 값으로 되돌렸습니다.'
    _save(row)
    return '' if row.policy_values else '먼저 배포한 내용은 이전 버전으로 되돌리십시오.'


def first(p, given, request_id, target):
    """긴급: used now, submitted within the time the policy allows."""
    from .policies import value
    row = _get(p, target, given, ('DRAFT', 'REVIEW')); _own(p, row)
    if not row.urgent or value(row, 'exception.approval', 'urgent') != 'ON': s.fail('NOT_EMERGENCY', '긴급 변경과 연결된 긴급 예외만 승인 전에 먼저 적용할 수 있습니다.', 409)
    if row.first_applied_at: s.fail('INVALID_STATE', '이미 먼저 적용했습니다.', 409)
    if not row.change_id or row.change.status in ('CANCELLED', 'REJECTED'): s.fail('NOT_EMERGENCY', '연결한 긴급 변경이 취소되었습니다.', 409)
    if not _here(row): s.fail('OUT_OF_SCOPE', f'이 환경({ENVIRONMENTS[environment()]})은 적용 범위에 없습니다.', 409)
    row.first_applied_at = timezone.now()
    _save(row)
    if row.policy_values: _set_value(p, row, request_id)
    _log(p, row, 'FIRST_APPLIED', request_id, after=dict(change=row.change.number, environment=ENVIRONMENTS[environment()]))
    days = value(row, 'exception.approval', 'submit_days')
    _tell(row, managers(row.organization), '긴급 표준 예외 먼저 적용', f'{_name(p)}님이 긴급 변경 {row.change.number}과(와) 함께 먼저 적용했습니다. {days}영업일 안에 상신해야 합니다.', skip=p.id)
    return data(row), 200


def _set_value(p, row, request_id):
    from .policies import exceptional
    before = policy_text(row, row.before_values)
    exceptional(p, row, row.policy_values, f'표준 예외 {row.number}', request_id)
    _log(p, row, 'VALUE_APPLIED', request_id, dict(values=before), dict(values=policy_text(row, row.policy_values), environment=ENVIRONMENTS[environment()]))


def apply_value(p, given, request_id, target):
    row = _get(p, target, given, ('APPROVED',)); _own(p, row)
    if not row.policy_values: s.fail('INVALID_STATE', '정책 값과 연결된 예외가 아닙니다.', 409)
    if not usable(row): s.fail('OUT_OF_SCOPE', '승인된 기간이나 환경이 아니어서 값을 적용할 수 없습니다.', 409)
    if in_force(row): s.fail('NOTHING_CHANGED', '이미 적용된 값입니다.', 409)
    _set_value(p, row, request_id)
    _save(row)
    return data(row), 200


def complete(p, given, request_id, target):
    row = _get(p, target, given, ('APPROVED',), ['references', 'test_result'], ['test_result']); _own(p, row)
    documents = list(row.documents.all())
    empty = [d.name for d in documents if not d.version]
    if not documents or empty: s.fail('DOCUMENT_VERSION_REQUIRED', f'고친 문서의 버전이 비어 있습니다: {", ".join(empty) or "근거 문서 없음"}', 409)
    row.references, row.test_result = _said(given, 'references', '변경·릴리스 번호', 200, False), _said(given, 'test_result', '시험 결과', 500)
    if row.kind == 'DEV' and 'production' in (row.environments or ENVIRONMENTS) and not row.references: s.fail('RELEASE_REQUIRED', '운영에 배포한 변경이나 릴리스의 번호를 적으십시오.', 409)
    if row.policy_values and _here(row) and not in_force(row): s.fail('VALUE_NOT_APPLIED', f'승인된 값({policy_text(row, row.policy_values)})이 아직 적용되지 않았습니다. 먼저 값을 적용하십시오.', 409)
    row.status, row.applied_at = 'APPLIED', timezone.now()
    _save(row)
    _log(p, row, 'APPLIED', request_id, dict(status=LABELS['APPROVED']), dict(status=LABELS['APPLIED'], references=row.references, test_result=row.test_result, documents=[f'{d.name} {d.version}' for d in documents], environment=ENVIRONMENTS[environment()]))
    _tell(row, managers(row.organization), '표준 예외 적용 완료', f'{row.expires_on.isoformat()}까지 적용합니다. 근거 문서를 확인하십시오.', skip=p.id)
    return data(row), 200


def extend(p, given, request_id, target):
    from .policies import value
    row = _get(p, target, given, ('APPLIED', 'EXPIRED'), ['expires_on', 'reason', 'keep_reason', 'revision'], ['expires_on', 'reason', 'keep_reason']); _own(p, row)
    until, last = _date(given['expires_on'], '새 만료일'), add_months(row.expires_on, months(row))
    if until <= max(row.expires_on, timezone.localdate()): s.fail('INVALID_DATE', '새 만료일은 지금 만료일과 오늘보다 뒤여야 합니다.')
    if until > last: s.fail('EXCEPTION_TOO_LONG', f'한 번에 최대 {months(row)}개월까지 연장합니다. {last.isoformat()}까지 고를 수 있습니다.')
    n = value(row, 'exception.period', 'review_from')
    asked = dict(expires_on=until.isoformat(), reason=_said(given, 'reason', '연장 사유'), keep_reason=_said(given, 'keep_reason', '표준으로 돌아가지 못하는 이유'), revision=_said(given, 'revision', '표준 개정 검토 내용', 2000, row.extensions + 1 >= n), asked_by=str(p.id))
    row.extension, row.status = asked, 'EXTENDING'
    _save(row)
    _start_line(p, row)
    _log(p, row, 'EXTENSION_ASKED', request_id, dict(expires_on=row.expires_on.isoformat()), {k: v for k, v in asked.items() if k not in ('asked_by', 'reason')}, asked['reason'])
    return data(row), 200


def _still(row):
    """The deviations of this exception that are still there."""
    from .standard_checks import present
    return present(row.organization, row.covers) if row.covers else []


def close(p, given, request_id, target):
    row = _get(p, target, given, ('DRAFT', 'APPROVED', 'APPLIED', 'EXPIRED'), ['result', 'closed_on', 'note', 'document_version'], ['result', 'note']); _own(p, row)
    result, before = given['result'], LABELS[row.status]
    if result not in RESULTS: s.fail('INVALID_FIELD', '종료 결과를 고르십시오.')
    if row.status == 'DRAFT' and (result != 'CANCELLED' or row.first_applied_at): s.fail('INVALID_STATE', '등록 단계에서는 신청 취소만 할 수 있습니다. 먼저 적용한 예외는 상신해 결정을 받으십시오.', 409)
    if result == 'CANCELLED' and (row.status not in ('DRAFT', 'APPROVED') or row.status == 'APPROVED' and (row.first_applied_at or row.policy_values and in_force(row))): s.fail('INVALID_STATE', '이미 적용한 예외는 취소할 수 없습니다. 표준 복귀나 표준 개정으로 종료하십시오.', 409)
    note = _said(given, 'note', '개정한 표준의 버전' if result == 'REVISED' else '종료 내용', 500)
    version = _said(given, 'document_version', '고친 문서의 버전', 200, result != 'CANCELLED')
    on = _date(given.get('closed_on'), '종료일', False) or timezone.localdate()
    if on > timezone.localdate(): s.fail('INVALID_DATE', '종료일은 오늘까지 고르십시오.')
    if result == 'RETURNED':
        if row.policy_values and in_force(row): _return_value(p, row, request_id)
        left = _still(row)
        if left:
            numbers = list(dict.fromkeys(n for x in left for n in x['standards']))
            s.fail('STILL_DIFFERENT', f"아직 표준({', '.join(numbers)})과 다릅니다. 표준대로 고친 뒤 종료하십시오: " + ' '.join(x['text'] for x in left[:5]) + (f' 외 {len(left) - 5}건.' if len(left) > 5 else ''), 409,
                   dict(standards=numbers, deviations=[x['id'] for x in left[:50]]))
    elif result == 'REVISED' and row.policy_values and _outside_now(row): 
        s.fail('STILL_DIFFERENT', f"개정한 표준({', '.join(row.standards)})의 범위가 제품에 반영되지 않아 지금 값이 아직 범위 밖입니다.", 409, dict(standards=row.standards))
    _finish(p, row, result, on, note, version, before, request_id)
    return data(row), 200


def _outside_now(row):
    from .policies import checked
    try: checked(row.policy_key, row.policy_values)
    except s.BusinessError: return in_force(row)
    return False


def _return_value(p, row, request_id):
    """The policy goes back to the value of the standard, or to the one it had before when no standard is installed."""
    from .policies import exceptional, inside
    now, new = policy_text(row, row.policy_values), inside(row.organization, row.policy_key, row.before_values)
    exceptional(p, row, new, f'{row.number} 표준 복귀', request_id, linked=False)
    _log(p, row, 'TAKEN_BACK', request_id, dict(values=now), dict(values=policy_text(row, new)))


def _finish(p, row, result, on, note, version, before, request_id):
    row.status, row.result, row.closed_on, row.result_note = 'CLOSED', result, on, note
    _save(row)
    _log(p, row, 'CLOSED', request_id, dict(status=before), dict(result=RESULTS[result], documents=version), note)
    _tell(row, [row.created_by, row.responsible, *managers(row.organization)], '표준 예외 종료', f'{RESULTS[result]}: {note}', skip=p.id if p else None)


def document(p, given, request_id, target):
    """Names a document, or writes what changed in it (document_id)."""
    fields = ['kind', 'name', 'version', 'place', 'address']
    row = _get(p, target, given, [x for x in LABELS if x != 'CLOSED'], [*fields, 'document_id'], ['kind', 'name', 'place', 'address']); _own(p, row)
    if given['kind'] not in DOCUMENTS: s.fail('INVALID_FIELD', '문서 종류를 고르십시오.')
    values = dict(kind=given['kind'], name=_said(given, 'name', '문서 이름과 번호', 200), version=_said(given, 'version', '버전', 40, False), place=_said(given, 'place', '적은 위치(장·항목)', 200), address=_said(given, 'address', '주소', 500))
    if re.match(r'\s*(javascript|data|vbscript):', values['address'], re.I): s.fail('INVALID_FIELD', '문서의 주소를 확인하십시오.')
    if given.get('document_id'):
        found = row.documents.select_for_update().filter(id=s.identifier(given['document_id'])).first()
        if not found: s.fail('NOT_FOUND', '근거 문서를 찾을 수 없습니다.', 404)
        before = {k: getattr(found, k) for k in fields}
        changed = [k for k in fields if before[k] != values[k]]
        if not changed: s.fail('NOTHING_CHANGED', '바뀐 내용이 없습니다.', 409)
        for k in changed: setattr(found, k, values[k])
        found.written_by, found.checked_by, found.checked_at = p, None, None  # what was checked is no longer what it says
        s.bump(found)
        show = lambda v: {'document': v['name'], **{k: DOCUMENTS[v[k]] if k == 'kind' else v[k] for k in changed if k != 'name'}}
        _log(p, row, 'DOCUMENT_UPDATED', request_id, show(before), show(values))
    else:
        found = ExceptionDocument.objects.create(organization=row.organization, exception=row, written_by=p, **values)
        _log(p, row, 'DOCUMENT', request_id, after=dict(document=f"{DOCUMENTS[values['kind']]} {values['name']}", version=values['version'], place=values['place'], address=values['address']))
    _save(row)
    return dict(data(row), document_id=str(found.id)), 200


def check_document(p, given, request_id, target):
    row = _get(p, target, given, [x for x in LABELS if x != 'CLOSED'], ['document_id'], ['document_id'])
    if mine(p, row) or not _allowed(p, 'standard.review'): s.fail('FORBIDDEN', '신청하지 않은 표준 관리자가 확인합니다.', 403)
    found = row.documents.select_for_update().filter(id=s.identifier(given['document_id'])).first()
    if not found: s.fail('NOT_FOUND', '근거 문서를 찾을 수 없습니다.', 404)
    found.checked_by, found.checked_at = p, timezone.now()
    s.bump(found)
    _save(row)
    _log(p, row, 'DOCUMENT_CHECKED', request_id, after=dict(document=found.name, version=found.version))
    return data(row), 200


OPS = {'exc_create': create, 'exc_update': update, 'exc_submit': submit, 'exc_withdraw': withdraw, 'exc_decide': decide, 'exc_first': first, 'exc_apply': apply_value, 'exc_complete': complete, 'exc_extend': extend, 'exc_close': close,
       'exc_document': document, 'exc_check': check_document}


def authorize(p, operation, target):
    """Who may do what depends on the record; the commands check it. Here: only people who can see it."""
    if operation not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 표준 예외 작업입니다.')
    if operation == 'exc_create':
        if not may_ask(p): s.fail('FORBIDDEN', '표준 예외를 신청할 권한이 없습니다.', 403)
    elif not visible(p).filter(id=s.identifier(target)).exists(): s.fail('NOT_FOUND', '표준 예외를 찾을 수 없습니다.', 404)


def mutate(p, operation, given, request_id, target): return OPS[operation](p, given, request_id, target)


# ---------------------------------------------------------------- scheduled jobs

def _rows(query):
    """Each row under the lock of its organization, like a command."""
    from .record_deadlines import _each
    return lambda work: _each(query, work)


def _day_end(row, day, n):
    """End of the n-th working day after a date."""
    from datetime import datetime, time
    from .change_rules import business_day_end
    return business_day_end(row, timezone.make_aware(datetime.combine(day, time(12))), n)


def expiry(now=None):
    """J-25: tells before the end date, marks what is past it, and goes on telling until it is extended or returned."""
    from .policies import value
    now = now or timezone.now()
    today = timezone.localtime(now).date()

    def work(row):
        before, left = value(row, 'exception.period', 'notice_days'), (row.expires_on - today).days
        concerned = [row.created_by, row.responsible, *managers(row.organization)]
        if left >= 0:
            if left > before or row.status == 'EXTENDING': return 0
            return _once(row, concerned, '표준 예외 만료 예정', f'{row.expires_on.isoformat()}에 끝납니다. 표준으로 되돌릴지, 연장할지, 표준을 고칠지 정하십시오.', 'soon', row.expires_on)
        done = 0
        if row.status in ('APPROVED', 'APPLIED'):
            old, row.status = LABELS[row.status], 'EXPIRED'
            _save(row)
            _log(None, row, 'EXPIRED', uuid.uuid4(), dict(status=old), dict(status=LABELS['EXPIRED']))
            done = 1
        failed = ''
        if row.status == 'EXPIRED' and row.policy_values and in_force(row) and value(row, 'exception.period', 'after') == 'REVERT':
            try:
                with transaction.atomic():
                    _return_value(row.created_by, row, uuid.uuid4())
                    _finish(None, row, 'RETURNED', today, '기한이 지나 표준값으로 자동으로 되돌림', '', LABELS['EXPIRED'], uuid.uuid4())
                return 1
            except s.BusinessError as exc:
                failed = f'\n표준값으로 되돌리지 못해 값을 유지합니다: {exc.message}'
                row.refresh_from_db()
        step = next((n for n in range(200, 0, -1) if _day_end(row, row.expires_on, n * 5) <= now), 0)  # only the newest one after a pause
        return done + _once(row, [*concerned, *owners(row.organization)], '표준 예외 기한 초과', f'{row.expires_on.isoformat()}에 기한이 지났습니다. 연장을 승인받거나 표준으로 되돌리십시오.{failed}', 'late', row.expires_on, step)
    return _rows(StandardException.objects.filter(status__in=IN_USE).select_related('organization', 'created_by', 'responsible'))(work) + monthly(now)


def monthly(now=None):
    """C-53, every month: what stands differently from the standard without an exception."""
    from .models import Organization
    from .policies import value
    from .standard_checks import uncovered
    now, sent = now or timezone.now(), 0
    month = f'{timezone.localtime(now):%Y-%m}'
    for organization in Organization.objects.filter(active=True):
        if 'MONTHLY' not in value(organization, 'exception.check', 'when'): continue
        people, dispatch = managers(organization), uuid.uuid5(organization.id, f'standard-check:{month}').hex
        if not people or Notification.objects.filter(organization=organization, dispatch_key=dispatch).exists(): continue
        found = uncovered(organization)
        body = f'승인 없이 표준과 다른 곳이 {len(found)}건입니다.\n' + '\n'.join(f"· {x['text']}" for x in found[:20]) if found else '승인 없이 표준과 다른 곳이 없습니다.'
        for person in people:
            Notification.objects.create(organization=organization, recipient=person, kind='RECORD_NOTICE', subject=f'[표준 확인] {month} 표준에서 벗어난 곳 {len(found)}건', body=body, link='/console/standard-exceptions?tab=differences', object_key='SYSTEM',
                                        object_id=organization.id, dispatch_key=dispatch)
        sent += 1
    return sent


def urgent(now=None):
    """J-26: an urgent exception that was used first and is not submitted, or not decided, in time."""
    from .change_rules import business_day_end
    from .policies import value
    now = now or timezone.now()

    def work(row):
        people = [row.created_by, row.responsible, *managers(row.organization)]
        if row.status == 'DRAFT':
            days = value(row, 'exception.approval', 'submit_days')
            if now < business_day_end(row, row.first_applied_at, days): return 0
            return _once(row, people, '긴급 표준 예외 상신 기한 초과', f'먼저 적용한 뒤 {days}영업일 안에 상신하지 않았습니다. 바로 상신하십시오.', 'urgent', row.first_applied_at.isoformat())
        days = value(row, 'exception.approval', 'days')
        if not row.submitted_at or now < business_day_end(row, row.submitted_at, days): return 0
        return _once(row, people, '긴급 표준 예외 결재 기한 초과', f'상신한 뒤 {days}영업일이 지났습니다. 승인자에게 확인하십시오.', 'urgent-late', row.submitted_at.isoformat())
    return _rows(StandardException.objects.filter(status__in=('DRAFT', 'REVIEW'), first_applied_at__isnull=False).select_related('organization', 'created_by', 'responsible'))(work)
