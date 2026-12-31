"""Monthly evaluation of an SLA contract (ADR-070): 실적 수집 → 실적 승인 → 평가 작성 → 평가 확정 → 보고·개선.

- Used when the workflow of the evaluation (ITSM_SLA_EVALUATION) switches it on. The worker opens the evaluation of a
  month when the month begins; a service manager can also open one for an earlier month.
- Results are entered and calculated while the evaluation is in 실적 수집 only. Who entered or submitted them does not
  approve them; a refusal goes back one stage and keeps what was approved before it.
- With the approval the scores are written to the evaluation. A KPI without cases in the period (대상 0건) or left out
  with a reason (제외) does not count and its weight is spread over the others; a KPI without a result is held (보류)
  and stops the confirmation.
- A confirmed evaluation never changes. [정정] opens the next revision (정정 차수) with a reason; until that one is
  confirmed the earlier revision stays in force.
- For every KPI that missed its target an improvement (개선 조치) is registered, on its own or as a new or existing
  problem or change, before the report is completed.
"""
import uuid
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.db import transaction
from django.utils import timezone

from . import numbers, services as s, slm
from .models import (ChangeRequest, Notification, Organization, Problem, SlaContract, SlaEvaluation, SlaImprovement, SlaKpiResult)

KEY = 'SLA_EVALUATION'
STATUS_LABELS = {'COLLECT': '실적 수집', 'RESULT_APPROVAL': '실적 승인', 'EVALUATE': '평가 작성', 'FINALIZE': '평가 확정', 'REPORT': '보고·개선', 'CLOSED': '보고 완료'}
SWITCH = {'OFF': '사용 안 함 (실적을 바로 반영)', 'ON': '매월 실적 승인과 평가 확정을 거침'}
IMPROVE = {'OPTIONAL': '선택', 'REQUIRED': '목표에 못 미친 지표마다 필수'}
NEXT = {'SUBMIT': 'RESULT_APPROVAL', 'APPROVE': 'EVALUATE', 'REJECT': 'COLLECT', 'REQUEST': 'FINALIZE', 'FINALIZE': 'REPORT', 'SEND_BACK': 'EVALUATE', 'COMPLETE': 'CLOSED'}
MISSED = ('MINIMUM', 'BELOW')
FOLLOW_UPS = {'PROBLEM': '새 문제로 등록', 'CHANGE': '새 변경으로 등록', 'LINK': '기존 문제·변경에 연결'}


def used(organization): return slm.setting(organization, 'monthly_evaluation') == 'ON'


# ---------------------------------------------------------------- access

def query(p):
    from .object_security import row_filter
    qs = SlaEvaluation.objects.filter(contract__in=slm.query(p)).select_related('contract', 'organization')
    return row_filter(p, KEY, qs)


def get(p, ident, lock=False):
    qs = query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '월 평가를 찾을 수 없습니다.', 404)
    return row


# ---------------------------------------------------------------- months and revisions

def current(contract, month):
    """The latest revision for a month, or None."""
    return SlaEvaluation.objects.filter(contract=contract, month=month).order_by('-revision').first()


def collecting(contract, month):
    """May the results of this month change? Without an evaluation they may, as before ADR-070."""
    row = current(contract, month)
    return row is None or row.status == 'COLLECT'


def period_of(e): return e.month.year, e.month.month
def month_end(e): return slm._month_end(*period_of(e))


def confirmed(contract, year):
    """month -> score of the confirmed evaluations of a year; the latest confirmed revision counts."""
    out = {}
    for e in SlaEvaluation.objects.filter(contract=contract, month__year=year, finalized_at__isnull=False).order_by('revision'):
        out.pop(e.month.month, None)
        if e.score is None: continue
        total = sum((Decimal(l['weight']) for l in e.lines), Decimal(0))
        counted = sum((Decimal(l['weight']) for l in e.lines if l['score'] is not None), Decimal(0))
        out[e.month.month] = dict(score=e.score, coverage=(counted * slm.HUNDRED / total).quantize(slm.TWO, ROUND_HALF_UP) if total else None)
    return out


def _open(contract, month, actor, previous=None, reason=''):
    from .change_control import history
    e = SlaEvaluation.objects.create(organization=contract.organization, contract=contract, number=numbers.new(contract.organization, 'SLE', 8), month=month,
                                     revision=previous.revision + 1 if previous else 1, previous=previous, correction_reason=reason, created_by=actor)
    history(actor, KEY, e, '', reason)
    return e


def open_months(first):
    """Worker: the evaluations of the month that begins on `first` and of the month before it."""
    made = 0
    for org in Organization.objects.filter(active=True, id__in=SlaContract.objects.filter(status='ACTIVE').values('organization_id')):
        if not used(org): continue
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=org.pk)
            for contract in SlaContract.objects.filter(organization=org, status='ACTIVE').select_related('organization', 'created_by'):
                for month in ((first - timedelta(days=1)).replace(day=1), first):
                    if slm._month_end(month.year, month.month) < contract.starts_on or month > contract.ends_on or current(contract, month): continue
                    e = _open(contract, month, contract.created_by)
                    s.record(contract.created_by, e, 'SLA_EVALUATION_OPENED', uuid.uuid4(), after={'number': e.number, 'month': month.isoformat(), 'automatic': True})
                    made += 1
    return made


# ---------------------------------------------------------------- lines and score

def measured(e):
    """The KPIs whose period ends in this month with their results as they are now."""
    out = []
    for line in e.contract.kpis.select_related('kpi', 'service').order_by('created_at'):
        period = slm.period_for(line.kpi, *period_of(e))
        if not period: continue
        r = SlaKpiResult.objects.filter(contract_kpi=line, period_start=period[0]).select_related('recorded_by').first()
        level = r.level if r else 'HELD'
        out.append(dict(line_id=str(line.id), service=line.service.name, kpi=line.kpi.name, code=line.kpi.code, unit=line.kpi.unit, measure=line.kpi.measure,
                        target=slm._dec(line.target), minimum=slm._dec(line.minimum), weight=slm._dec(line.weight), value=slm.shown(line.kpi, r.value) if r else None,
                        numerator=slm._dec(r.numerator) if r else None, denominator=slm._dec(r.denominator) if r else None, score=slm._dec(r.score) if r else None,
                        level=level, excluded=r.excluded if r else '', evidence=r.evidence if r else '', note=r.note if r else '',
                        by=str(r.recorded_by_id) if r and r.recorded_by_id and r.source == 'MANUAL' else None))
    return out


def lines(e): return e.lines if scored(e) else measured(e)


def total(rows):
    """Weighted average of the KPIs that count, or None."""
    counted = [(Decimal(l['score']), Decimal(l['weight'])) for l in rows if l['score'] is not None]
    weight = sum((w for _, w in counted), Decimal(0))
    return (sum(x * w for x, w in counted) / weight).quantize(slm.TWO, ROUND_HALF_UP) if weight else None


def held(rows): return [l for l in rows if l['level'] == 'HELD']
def missed(rows): return [l for l in rows if l['level'] in MISSED]


def scored(e): return e.status not in ('COLLECT', 'RESULT_APPROVAL')
def level_label(level): return {'HELD': '보류 (미수집)', 'ENTERED': '수집됨'}.get(level) or slm.LEVEL_LABELS.get(level, level)


def _shown(line, scored):
    """A line for the reader: the score and the level appear with the evaluation, not while results are collected."""
    out = {k: v for k, v in line.items() if k != 'by'}
    return out if scored or line['level'] in ('HELD', 'EXCLUDED', 'NODATA') else {**out, 'score': None, 'level': 'ENTERED'}


# ---------------------------------------------------------------- who may do what

def entered(e, rows=None):
    """Who typed or submitted the results: they do not approve them."""
    return {str(e.submitted_by_id)} | {l['by'] for l in rows or measured(e) if l['by']}


def approver(p, e): return slm.can_manage(p) and str(p.id) not in entered(e)
def finalizer(p, e): return slm.confirms(p) and p.id != e.requested_by_id
def decider(e): return (lambda x: approver(x, e)) if e.status == 'RESULT_APPROVAL' else lambda x: finalizer(x, e)


def approves(p, e):
    from .delegations import by_role
    return bool(by_role(p, KEY, e, lambda x: approver(x, e)))


def finalizes(p, e):
    from .delegations import by_role
    return bool(by_role(p, KEY, e, lambda x: finalizer(x, e)))


def actions(p, e):
    manages = slm.can_manage(p)
    from .statemachine import disabled
    off = disabled(e.organization, KEY)
    acts = {'COLLECT': ['SUBMIT'] if manages else [], 'RESULT_APPROVAL': ['APPROVE', 'REJECT'] if e.status == 'RESULT_APPROVAL' and approves(p, e) else [], 'EVALUATE': ['REQUEST'] if manages else [],
            'FINALIZE': ['FINALIZE', 'SEND_BACK'] if finalizes(p, e) else [], 'REPORT': ['COMPLETE'] if manages else [], 'CLOSED': []}[e.status]
    from .approval_lines import adjust
    return [a for a in adjust(p, KEY, e, acts) if a not in off]


def waiting(p):
    """Evaluations this person may approve or confirm now."""
    from .approval_lines import mine
    rows = query(p).filter(status__in=['RESULT_APPROVAL', 'FINALIZE'])
    return mine(p, KEY, rows, rows.filter(id__in=[e.id for e in rows if (approves if e.status == 'RESULT_APPROVAL' else finalizes)(p, e)]))


def data(p, e, detail=False):
    from . import process_marks as marks
    c, rows = e.contract, lines(e)
    score, manages = e.score, slm.can_manage(p)  # there is no score before the results are approved
    latest = current(c, e.month).id == e.id
    d = dict(id=str(e.id), number=e.number, title=e.title, month=f'{e.month:%Y-%m}',
             revision=e.revision, status=e.status, contract=dict(id=str(c.id), number=c.number, title=f'{c.name} ({c.degree}차)'), customer=c.customer,
             score=slm._dec(score), grade=slm.grade(score), held=len(held(rows)), missed=len(missed(rows)) if scored(e) else None, latest=latest, created_at=e.created_at.isoformat(),
             updated_at=e.updated_at.isoformat(), finalized_at=e.finalized_at.isoformat() if e.finalized_at else None, summary=e.summary, customer_opinion=e.customer_opinion,
             correction_reason=e.correction_reason, version=e.row_version, allowed_actions=actions(p, e), mark=marks.mark(KEY, e),
             can_enter=slm.enters(p) and e.status == 'COLLECT', can_manage=manages, can_improve=manages and e.status == 'REPORT' and bool(missed(rows)),
             can_correct=slm.confirms(p) and e.finalized_at is not None and latest)
    returned = marks.open_return(KEY, e)
    if returned: d['returned'] = dict(kind=returned.kind, reason=returned.reason, actor=returned.actor.display_name, at=returned.created_at.isoformat())
    if detail:
        d['lines'] = [_shown(l, scored(e)) for l in rows]
        d['improvements'] = [improvement_data(i) for i in e.improvements.select_related('owner', 'problem', 'change', 'contract_kpi__kpi').order_by('created_at')]
        d['open_improvements'] = any(not i['done_at'] for i in d['improvements']) and manages
    return d


def improvement_data(i):
    from .itsm_flow import url
    key, target = ('PROBLEM', i.problem) if i.problem_id else ('CHANGE', i.change) if i.change_id else (None, None)
    return dict(id=str(i.id), line_id=str(i.contract_kpi_id), kpi=i.contract_kpi.kpi.name, plan=i.plan, owner=i.owner.display_name, due_on=i.due_on.isoformat(),
                link=dict(object=key, number=target.number, url=url(key, target.id), status=target.status) if target else None,
                result=i.result, done_at=i.done_at.isoformat() if i.done_at else None)


# ---------------------------------------------------------------- commands

def start(p, payload, request_id, target):
    """Opens the evaluation of a month by hand (a month before the evaluation was switched on)."""
    slm.require(p)
    s.check_fields(payload, ['month', 'expected_version'], ['month', 'expected_version'])
    c = slm._measurable(p, payload, target)
    if not used(c.organization): s.fail('EVALUATION_OFF', '월 평가를 사용하지 않습니다. 월 평가 표준 워크플로우의 실적 수집 단계에서 켜십시오.', 409)
    y, m = slm._month(payload['month'])
    slm._check_month(c, y, m)
    if current(c, date(y, m, 1)): s.fail('DUPLICATE_EVALUATION', '이 달의 평가가 이미 있습니다. 확정한 평가는 [정정]으로 고칩니다.', 409)
    e = _open(c, date(y, m, 1), p)
    s.record(p, e, 'SLA_EVALUATION_OPENED', request_id, after={'number': e.number, 'month': payload['month']})
    return data(p, e, True), 201


def _collect(p, payload, target):
    e = get(p, target, True); s.version(e, payload)
    if e.status != 'COLLECT': s.fail('RESULTS_LOCKED', '실적 수집 단계에서만 실적을 넣거나 제외합니다.', 409)
    return e


def result(p, payload, request_id, target):
    slm.require_entry(p)
    s.check_fields(payload, ['line_id', 'value', 'note', 'evidence', 'expected_version'], ['line_id', 'value', 'expected_version'])
    e = _collect(p, payload, target)
    slm.enter(p, e.contract, payload, *period_of(e), request_id)
    s.bump(e)
    return data(p, e, True), 200


def aggregate(p, payload, request_id, target):
    slm.require(p)
    s.check_fields(payload, ['expected_version'], ['expected_version'])
    e = _collect(p, payload, target)
    slm._check_month(e.contract, *period_of(e))
    rows = slm.aggregate_month(e.contract, *period_of(e), p)
    s.bump(e)
    s.record(p, e, 'SLA_RESULTS_AGGREGATED', request_id, after={'month': f'{e.month:%Y-%m}', 'results': len(rows)})
    return data(p, e, True), 200


def exclude(p, payload, request_id, target):
    """Leaves a KPI out of the score of this month with a coded reason, or takes it in again (no reason)."""
    slm.require(p)
    s.check_fields(payload, ['line_id', 'excluded', 'note', 'expected_version'], ['line_id', 'expected_version'])
    e = _collect(p, payload, target)
    line = e.contract.kpis.select_related('kpi').filter(id=s.identifier(payload['line_id'])).first()
    period = line and slm.period_for(line.kpi, *period_of(e))
    if not period: s.fail('NOT_FOUND', '이 달에 평가하는 KPI를 선택하십시오.', 404)
    why = payload.get('excluded') or ''
    if why and why not in slm.EXCLUSIONS: s.fail('INVALID_FIELD', '제외 사유를 확인하십시오.')
    note = s.text(payload, 'note', 500, bool(why))
    row = SlaKpiResult.objects.filter(contract_kpi=line, period_start=period[0]).first()
    if not why:
        if not row or not row.excluded: s.fail('INVALID_STATE', '제외한 KPI가 아닙니다.', 409)
        if row.value is None and row.source == 'MANUAL': row.delete(); row = None  # it was left out before anything was entered
        else: row.score, row.level = slm.score(line, row.value)
    else: row = row or SlaKpiResult(organization=e.organization, contract_kpi=line, period_start=period[0], period_end=period[1], source=line.kpi.measure)
    if row:
        if why: row.score, row.level = None, 'EXCLUDED'
        row.excluded, row.note, row.recorded_by = why, note, p
        row.save()
    s.bump(e)
    s.record(p, e, 'SLA_RESULT_EXCLUDED', request_id, after={'kpi': line.kpi.code, 'excluded': why, 'note': note})
    return data(p, e, True), 200


def _submit(p, e):
    if month_end(e) >= timezone.localdate(): s.fail('MONTH_OPEN', '평가 월이 끝난 뒤 승인을 요청하십시오.', 409)
    slm.aggregate_month(e.contract, *period_of(e), p)  # the automatic results of the whole month
    rows = measured(e)
    empty = [l['kpi'] for l in rows if l['level'] == 'HELD' and l['measure'] == 'MANUAL']
    if empty: s.fail('RESULTS_MISSING', '실적을 입력하거나 제외 사유를 적으십시오: ' + ', '.join(empty), 409)
    if slm.setting(e.organization, 'evidence') == 'REQUIRED':
        bare = [l['kpi'] for l in rows if l['measure'] == 'MANUAL' and not l['excluded'] and not l['evidence']]
        if bare: s.fail('EVIDENCE_REQUIRED', '증빙이 없는 실적이 있습니다: ' + ', '.join(bare), 409)
    e.submitted_by = p


def _request(p, e):
    waiting_for = [l['kpi'] for l in held(e.lines)]
    if waiting_for: s.fail('RESULTS_HELD', '보류(미수집)인 지표가 있어 확정할 수 없습니다: ' + ', '.join(waiting_for), 409)
    e.requested_by = p


def _complete(p, e):
    if slm.setting(e, 'improvement') != 'REQUIRED': return
    covered = {str(x) for x in e.improvements.values_list('contract_kpi_id', flat=True)}
    left = [l['kpi'] for l in missed(e.lines) if l['line_id'] not in covered]
    if left: s.fail('IMPROVEMENT_REQUIRED', '목표에 못 미친 지표의 개선 조치를 등록하십시오: ' + ', '.join(left), 409)


def action(p, payload, request_id, target):
    slm.require_read(p)
    s.check_fields(payload, ['action', 'reason', 'summary', 'customer_opinion', 'expected_version'], ['action', 'expected_version'])
    e = get(p, target, True); s.version(e, payload)
    act, old = payload['action'], e.status
    if act not in actions(p, e): s.fail('INVALID_TRANSITION', '현재 단계에서 할 수 없는 동작이거나 권한이 없습니다. 입력하거나 요청한 사람은 승인할 수 없습니다.', 409)
    reason = s.text(payload, 'reason', 2000, act in ('REJECT', 'SEND_BACK'))
    from .approval_lines import decide
    if act == 'FINALIZE': _request_check(e)  # nobody confirms what cannot be confirmed
    if act in ('APPROVE', 'REJECT', 'FINALIZE', 'SEND_BACK'):
        from .delegations import said_by_role
        reason = said_by_role(p, KEY, e, decider(e), reason)
    act = decide(p, KEY, e, act, reason, request_id)
    if not act:
        s.bump(e)
        return data(p, e, True), 200
    if act == 'SUBMIT': _submit(p, e)
    elif act == 'APPROVE': e.approved_by, e.lines = p, measured(e); e.score = total(e.lines)
    elif act == 'REQUEST':
        _request(p, e)
        e.summary = s.text(payload, 'summary', 10000, False) or e.summary
    elif act == 'FINALIZE': _request_check(e); e.finalized_by, e.finalized_at = p, timezone.now()
    elif act == 'COMPLETE':
        _complete(p, e)
        e.customer_opinion = s.text(payload, 'customer_opinion', 10000, False) or e.customer_opinion
        from .slm_report import close
        close(p, e)
    from .change_control import move
    move(p, KEY, e, NEXT[act], request_id, reason, f'SLA_EVALUATION_{act}', {'score': slm._dec(e.score)} if act in ('APPROVE', 'FINALIZE') else None)
    _tell(p, e, act, old, reason)
    return data(p, e, True), 200


def _request_check(e):
    if held(e.lines): s.fail('RESULTS_HELD', '보류(미수집)인 지표가 있어 확정할 수 없습니다.', 409)


def _tell(p, e, act, old, reason):
    from .process_marks import record_return, tell
    people, why = slm.managers(e.organization), f'\n사유: {reason}' if reason else ''
    if act in ('REJECT', 'SEND_BACK'): record_return(p, KEY, e, 'APPROVAL', old, reason)
    from .approval_lines import open_round
    from .delegations import with_deputies
    if act in ('SUBMIT', 'REQUEST') and open_round(KEY, e): return  # the line asks its people itself
    if act == 'SUBMIT': tell(KEY, e, with_deputies([x for x in people if approver(x, e)], 'SLM'), '실적 승인 요청', f'{p.display_name}님이 {e.month:%Y-%m} 실적의 승인을 요청했습니다.{why}')
    elif act == 'REQUEST': tell(KEY, e, with_deputies([x for x in slm.owners(e.organization) if finalizer(x, e)], 'SLM'), '평가 확정 요청', f'{p.display_name}님이 평가 확정을 요청했습니다. 점수 {slm._dec(e.score) or "없음"}{why}')
    elif act in ('APPROVE', 'REJECT'): tell(KEY, e, [e.submitted_by], '실적 승인' if act == 'APPROVE' else '실적 승인 반려', f'{p.display_name}님이 처리했습니다.{why}', skip=p.id)
    elif act in ('FINALIZE', 'SEND_BACK'): tell(KEY, e, [e.requested_by], '평가 확정' if act == 'FINALIZE' else '평가 확정 반려', f'{p.display_name}님이 처리했습니다.{why}', skip=p.id)


def correct(p, payload, request_id, target):
    """[정정]: the next revision of a confirmed evaluation, from 실적 수집 on. The confirmed one stays as it is."""
    if not slm.confirms(p): s.fail('FORBIDDEN', '확정한 평가는 서비스 책임자가 정정합니다.', 403)
    s.check_fields(payload, ['reason', 'expected_version'], ['reason', 'expected_version'])
    e = get(p, target, True); s.version(e, payload)
    if e.finalized_at is None or current(e.contract, e.month).id != e.id: s.fail('INVALID_STATE', '확정한 마지막 평가만 정정할 수 있습니다.', 409)
    reason = s.text(payload, 'reason', 2000)
    s.bump(e)
    n = _open(e.contract, e.month, p, e, reason)
    s.record(p, n, 'SLA_EVALUATION_CORRECTION', request_id, after={'number': n.number, 'revision': n.revision, 'corrects': e.number, 'reason': reason})
    return data(p, n, True), 201


# ---------------------------------------------------------------- improvements

def _follow_up(p, e, line, payload, plan, request_id):
    """The problem or change that carries out the improvement: (problem, change)."""
    kind = payload.get('follow_up') or ''
    if not kind: return None, None
    if kind not in FOLLOW_UPS: s.fail('INVALID_FIELD', '연결 방법을 확인하십시오.')
    from . import change_control as cc
    if kind == 'LINK':
        number = s.text(payload, 'number', 40).upper()
        problem, change = cc.problem_query(p).filter(number=number).first(), cc.change_query(p).filter(number=number).first()
        if not problem and not change: s.fail('NOT_FOUND', '문제 또는 변경 번호를 확인하십시오.', 404)
        return (problem, None) if problem else (None, change)
    if not cc.staff(p): s.fail('FORBIDDEN', '문제·변경 관리 권한이 필요합니다.', 403)
    body = dict(title=f"SLA 미달 개선 · {line['kpi']} {e.month:%Y-%m}"[:200], group_id=payload.get('group_id'),
                description=f"월 평가 {e.number} ({e.contract.name})\n미달 지표: {line['service']} · {line['kpi']}\n실적 {line['value']}{line['unit']} · 목표 {line['target']}{line['unit']}\n개선 조치: {plan}")
    made, _ = (cc.create_problem if kind == 'PROBLEM' else cc.create_change)(p, body, request_id, None)
    model = Problem if kind == 'PROBLEM' else ChangeRequest
    row = model.objects.get(id=made['id'])
    return (row, None) if kind == 'PROBLEM' else (None, row)


def improve(p, payload, request_id, target):
    slm.require(p)
    s.check_fields(payload, ['line_id', 'plan', 'owner_id', 'due_on', 'follow_up', 'group_id', 'number', 'expected_version'], ['line_id', 'plan', 'owner_id', 'due_on', 'expected_version'])
    e = get(p, target, True); s.version(e, payload)
    if e.status != 'REPORT': s.fail('INVALID_STATE', '보고·개선 단계에서 개선 조치를 등록합니다.', 409)
    line = next((l for l in missed(e.lines) if l['line_id'] == str(payload['line_id'])), None)
    if not line: s.fail('NOT_FOUND', '목표에 못 미친 지표를 선택하십시오.', 404)
    owner = next((x for x in slm.managers(e.organization) if str(x.id) == str(payload['owner_id'])), None)
    if not owner: s.fail('INVALID_ASSIGNEE', '담당자는 월 평가를 볼 수 있는 서비스 관리자 중에서 고르십시오. 다른 사람이 할 일은 문제나 변경으로 연결하십시오.')
    due, plan = slm._date(payload, 'due_on'), s.text(payload, 'plan', 10000)
    if due < timezone.localdate(): s.fail('INVALID_FIELD', '기한은 오늘 이후여야 합니다.')
    problem, change = _follow_up(p, e, line, payload, plan, request_id)
    i = SlaImprovement.objects.create(organization=e.organization, evaluation=e, contract_kpi_id=line['line_id'], plan=plan, owner=owner, due_on=due, problem=problem, change=change, created_by=p)
    s.bump(e)
    s.record(p, e, 'SLA_IMPROVEMENT_ADDED', request_id, after={'id': str(i.id), 'kpi': line['code'], 'owner': str(owner.id), 'due_on': due.isoformat(), 'link': (problem or change).number if problem or change else None})
    from .process_marks import tell
    tell(KEY, e, [owner], '개선 조치', f"{line['kpi']} · 기한 {due.isoformat()}\n{plan}", skip=p.id)
    return data(p, e, True), 201


def improved(p, payload, request_id, target):
    """The result of an improvement; it is shown with the evaluation, also after the report."""
    slm.require(p)
    s.check_fields(payload, ['improvement_id', 'result', 'expected_version'], ['improvement_id', 'result', 'expected_version'])
    e = get(p, target, True); s.version(e, payload)
    i = e.improvements.filter(id=s.identifier(payload['improvement_id']), done_at__isnull=True).first()
    if not i: s.fail('NOT_FOUND', '진행 중인 개선 조치를 선택하십시오.', 404)
    i.result, i.done_at = s.text(payload, 'result', 10000), timezone.now()
    i.save(update_fields=['result', 'done_at'])
    s.bump(e)
    s.record(p, e, 'SLA_IMPROVEMENT_DONE', request_id, after={'id': str(i.id), 'result': i.result})
    return data(p, e, True), 200


def write_report(p, payload, request_id, target):
    from .slm_report import write
    return write(p, payload, request_id, target)


# ---------------------------------------------------------------- worker

def notices(now=None):
    """Once each: contracts that end within the period of the workflow, and improvements on their last day."""
    from .process_marks import tell
    from .stage_actions import profile
    today, sent = timezone.localdate(now), 0

    def once(key, obj, people, what, body, dispatch):
        if Notification.objects.filter(organization_id=obj.organization_id, object_id=obj.id, dispatch_key=dispatch).exists(): return 0
        tell(key, obj, people, what, body, dispatch=dispatch)
        return 1
    for c in SlaContract.objects.filter(status='ACTIVE', ends_on__gte=today, organization__active=True).select_related('organization'):
        days = profile(c.organization, 'SLA_CONTRACT')['expiry_days']
        if not days or c.ends_on > today + timedelta(days=days) or SlaContract.objects.filter(organization_id=c.organization_id, code=c.code, degree__gt=c.degree).exists(): continue
        sent += once('SLA_CONTRACT', c, [x for x in slm.managers(c.organization) if slm.query(x).filter(id=c.id).exists()], '계약 만료 예정',
                     f'{c.ends_on.isoformat()}에 끝납니다. 계속하려면 다음 차수를 만드십시오.', f'expiry-{c.ends_on.isoformat()}')
    for i in SlaImprovement.objects.filter(done_at__isnull=True, due_on__lte=today, organization__active=True).select_related('evaluation__contract', 'owner', 'contract_kpi__kpi'):
        sent += once(KEY, i.evaluation, [i.owner], '개선 조치 기한', f'{i.contract_kpi.kpi.name} 개선 조치의 기한({i.due_on.isoformat()})입니다. 결과를 적으십시오.\n{i.plan}', f'improve-{i.id.hex}')
    from .slm_report import remind
    return sent + remind(once, now)


OPS = {'slm_eval_start': start, 'slm_eval_action': action, 'slm_eval_result': result, 'slm_eval_aggregate': aggregate, 'slm_eval_exclude': exclude,
       'slm_eval_correct': correct, 'slm_eval_improve': improve, 'slm_eval_improved': improved, 'slm_eval_report': write_report}
