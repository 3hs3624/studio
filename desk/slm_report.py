"""The monthly service report of an SLA contract (ADR-077): nine parts built from the records and the evaluation.

It is a draft until the evaluation of the month ends ([보고 완료]); then everything it showed is kept and never changes. A
correction of the evaluation opens a report of its own. The service manager writes the summary, up to three points to
watch and why records missed their target. Security incidents are counted but not named. The figures are those of the
whole organization, as an evaluation has no other scope than its indicators.
"""
import re
from collections import Counter
from datetime import timedelta

from django.db.models import F, Max, Q
from django.utils import timezone

from . import services as s, slm, slm_evaluation as ev, tenancy
from .models import (ChangeRequest, MajorIncident, Problem, RecordHold, Release, SlaEvaluation, SlaReport, SLAInstance, Ticket, TimelinessTarget)
from .process_marks import HOLD_REASONS
from .slm_metrics import STANDARD

MONTHS, MAX_ROWS, HOUR = 6, 200, 3_600_000_000
KINDS = {'SERVICE_REQUEST': '서비스 요청', 'INCIDENT': '장애', 'PROBLEM': '문제', 'CHANGE': '변경', 'RELEASE': '릴리스'}


def _text(at): return timezone.localtime(at).strftime('%Y-%m-%d %H:%M') if at else '-'
def _day(day): return day.isoformat() if day else '-'


def _month(e, back=0):
    """Year and month of the evaluation, `back` months earlier."""
    n = e.month.year * 12 + e.month.month - 1 - back
    return n // 12, n % 12 + 1


def _bounds(y, m): return slm._bounds(slm.date(y, m, 1), slm._month_end(y, m))


def _records(org, key):
    if key in ('SERVICE_REQUEST', 'INCIDENT'): return Ticket.objects.filter(organization=org, type=key)
    return {'PROBLEM': Problem, 'CHANGE': ChangeRequest, 'RELEASE': Release}[key].objects.filter(organization=org)


def _counts(org, key, until):
    """(registered, ended) moments of every record of a process until a time; `ended` is None while it is open."""
    from .models import ChangeHistory, StatusHistory
    from .my_work import FINAL
    rows = _records(org, key).filter(created_at__lt=until).values_list('id', 'created_at', 'status')
    if key in ('SERVICE_REQUEST', 'INCIDENT'): history = StatusHistory.objects.filter(organization=org, ticket__type=key, to_status__in=FINAL[key]).values_list('ticket_id')
    else: history = ChangeHistory.objects.filter(organization=org, object_key=key, to_status__in=FINAL[key]).values_list('object_id')
    ends = dict(history.annotate(last=Max('created_at')))
    return [(at, ends.get(ident) if status in FINAL[key] else None) for ident, at, status in rows]


def _volume(e):
    org, months = e.organization, [_month(e, n) for n in reversed(range(MONTHS))]
    this, trend, charts = [], [], []
    for key, label in KINDS.items():
        rows = _counts(org, key, _bounds(*months[-1])[1])
        within = lambda at, span: at is not None and span[0] <= at < span[1]
        numbers = [(sum(within(a, span) for a, _ in rows), sum(within(b, span) for _, b in rows)) for span in (_bounds(*m) for m in months)]
        last = _bounds(*months[-1])[1]
        this.append([label, numbers[-1][0], numbers[-1][1], sum(b is None or b >= last for _, b in rows)])
        trend.append([label, *[f'{a} / {b}' for a, b in numbers]])
        charts.append(dict(title=label, lines=[['등록', [a for a, _ in numbers]], ['완료', [b for _, b in numbers]]]))
    names = [f'{y}-{m:02d}' for y, m in months]
    return [dict(kind='table', columns=['업무', '등록', '완료', '남은 건'], rows=this), dict(kind='table', caption='6개월 추이 (등록 / 완료)', columns=['업무', *names], rows=trend),
            dict(kind='lines', caption='6개월 추이 꺾은선', labels=names, charts=charts)]


def _levels(e):
    rows = [[l['service'], l['kpi'], f"{l['target']} {l['unit']}", f"{l['value']} {l['unit']}" if l['value'] is not None else '대상 없음' if l['level'] == 'NODATA' else '-',
             ev.level_label(l['level']), l['score'] or '-', l['note'] or '-'] for l in (ev._shown(x, ev.scored(e)) for x in ev.lines(e))]
    return [dict(kind='table', columns=['서비스', '지표', '목표', '실적', '달성 여부', '점수', '비고'], rows=rows), dict(kind='text', text=f"종합점수 {slm._dec(e.score) or '미확정'}" + (f' ({slm.grade(e.score)})' if e.score is not None else ''))]


def _late(e, causes):
    """Records finished in the month beyond their target, and open ones whose target passed."""
    lo, hi = _bounds(*_month(e))
    asked, rows = min(hi, timezone.now()), []
    seen = lambda qs: qs.exclude(ticket__status__in=['CANCELLED', 'REJECTED', 'TRANSFERRED']).select_related('ticket')
    clocks = [(x.ticket, x.resolution_due_at, x.resolved_at) for x in seen(SLAInstance.objects.filter(organization=e.organization, ticket__secret__isnull=True, resolution_due_at__lt=hi))
              .filter(Q(resolved_at__gte=lo, resolved_at__lt=hi, resolved_at__gt=F('resolution_due_at')) | Q(resolved_at__isnull=True, paused_at__isnull=True))]
    clocks += [(x.ticket, x.due_at, x.completed_at) for x in seen(TimelinessTarget.objects.filter(organization=e.organization, ticket__type='SERVICE_REQUEST', due_at__lt=hi))
               .filter(Q(completed_at__gte=lo, completed_at__lt=hi, completed_at__gt=F('due_at')) | Q(completed_at__isnull=True)).exclude(ticket__status='RETURNED')]
    for t, due, done in sorted(clocks, key=lambda x: x[1]):
        end = done or asked
        if end <= due: continue
        rows.append([t.number, t.title, f'{(end - due).total_seconds() / 3600:.1f}시간' + ('' if done else ' (진행 중)'), causes.get(t.number, '-')])
    return [dict(kind='table', columns=['번호', '제목', '넘긴 시간', '이유와 조치'], rows=rows[:MAX_ROWS], empty='목표를 넘긴 건이 없습니다.'), *_cut(rows)]


def _cut(rows): return [dict(kind='text', text=f'전체 {len(rows)}건 가운데 {MAX_ROWS}건을 적었습니다.')] if len(rows) > MAX_ROWS else []


def _holds(e):
    lo, hi = _bounds(*_month(e))
    found, spent = Counter(), Counter()
    own = Q(object_id__in=Ticket.objects.filter(organization=e.organization).values('id'))
    for kind in ('PROBLEM', 'CHANGE', 'RELEASE'): own |= Q(object_id__in=_records(e.organization, kind).values('id'))
    for row in RecordHold.objects.filter(own, organization=e.organization, created_at__lt=hi).filter(Q(ended_at__isnull=True) | Q(ended_at__gte=lo)):
        found[row.reason_code] += 1
        if row.stops_clock: spent[row.reason_code] += (min(row.ended_at or timezone.now(), hi) - max(row.created_at, lo)).total_seconds() / 3600
    return [dict(kind='table', columns=['사유', '건수', '시계가 멈춘 시간'], rows=[[label, found[k], f'{spent[k]:.1f}시간'] for k, label in HOLD_REASONS.items() if found[k]], empty='보류한 건이 없습니다.')]


def _majors(e):
    lo, hi = _bounds(*_month(e))
    out = []
    for m in MajorIncident.objects.filter(organization=e.organization, ticket__secret__isnull=True, created_at__gte=lo, created_at__lt=hi).select_related('ticket__incident').order_by('created_at'):
        t = m.ticket
        problems = ', '.join(t.problem_links.values_list('problem__number', flat=True))
        clock = SLAInstance.objects.filter(ticket=t).first()
        out.append([f'{t.number} {t.title}', f"등록 {_text(t.created_at)}\n지정 {_text(m.created_at)}\n복구 {_text(clock.resolved_at if clock else None)}", m.reason, m.review or '검토 보고서 작성 전', problems or '-'])
    return [dict(kind='table', columns=['장애', '시간 순서', '개요와 영향', '원인과 재발 방지', '문제 번호'], rows=out, empty='주요 장애가 없습니다.')]


def _changes(e):
    from .templatetags.desk_tags import change_label
    lo, hi = _bounds(*_month(e))
    done = ChangeRequest.objects.filter(organization=e.organization, first_completed_at__gte=lo, first_completed_at__lt=hi).exclude(status='CANCELLED')
    kinds = Counter(done.values_list('type', flat=True))
    figure = lambda code: STANDARD[code][3](e.organization, lo, hi, None)[2]
    value = lambda code: f'{figure(code)}%' if figure(code) is not None else '대상 없음'
    after = hi + timedelta(days=31)
    planned = ChangeRequest.objects.filter(organization=e.organization, planned_start__gte=hi, planned_start__lt=after).exclude(status__in=['CANCELLED', 'REJECTED', 'CLOSED']).order_by('planned_start')[:MAX_ROWS]
    return [dict(kind='table', columns=['유형', '완료 건수'], rows=[[change_label(k), n] for k, n in sorted(kinds.items())], empty='완료한 변경이 없습니다.'),
            dict(kind='text', text=f"변경 성공률 {value('K-07')} · 긴급 변경 비율 {value('K-08')}"),
            dict(kind='table', caption='다음 달 일정', columns=['번호', '제목', '유형', '예정 시작', '예정 종료'], rows=[[c.number, c.title, change_label(c.type), _text(c.planned_start), _text(c.planned_end)] for c in planned], empty='예정한 변경이 없습니다.')]


def _problems(e):
    from .models import ObjectExtension
    from .app_runtime import status_labels
    names, today = status_labels(e.organization, 'PROBLEM'), min(slm._month_end(*_month(e)), timezone.localdate()).isoformat()
    running = list(Problem.objects.filter(organization=e.organization).exclude(status__in=['CLOSED', 'CANCELLED']).order_by('created_at')[:MAX_ROWS])
    dates = dict(ObjectExtension.objects.filter(organization=e.organization, object_key='PROBLEM', object_id__in=[p.id for p in running]).values_list('object_id', 'values'))
    due = lambda p: dates.get(p.id, {}).get('target_date') or ''
    risks = Problem.objects.filter(organization=e.organization, status='CLOSED', resolution_kind='RISK_ACCEPTED').order_by('review_on')[:MAX_ROWS]
    return [dict(kind='table', caption='진행 중인 문제', columns=['번호', '제목', '단계', '목표일', '목표일 초과'],
                 rows=[[p.number, p.title, names.get(p.status, p.status), due(p) or '-', '초과' if due(p) and due(p) < today and p.status in ('NEW', 'ANALYSIS', 'KNOWN_ERROR') else '-'] for p in running], empty='진행 중인 문제가 없습니다.'),
            dict(kind='table', caption='위험 수용', columns=['번호', '제목', '재검토일'], rows=[[p.number, p.title, _day(p.review_on)] for p in risks], empty='위험을 수용한 문제가 없습니다.')]


def _improvements(e):
    show = lambda i: [i.contract_kpi.kpi.name, i.plan, i.owner.display_name, _day(i.due_on), i.result if i.done_at else '진행 중']
    head = ['지표', '조치', '담당', '기한', '결과']
    from .models import SlaImprovement
    before = SlaImprovement.objects.filter(evaluation__contract=e.contract, evaluation__month__lt=e.month).select_related('contract_kpi__kpi', 'owner').order_by('-evaluation__month', 'created_at')[:20]
    return [dict(kind='table', caption='이번 달 미달 지표의 조치', columns=head, rows=[show(i) for i in e.improvements.select_related('contract_kpi__kpi', 'owner').order_by('created_at')], empty='등록한 개선 조치가 없습니다.'),
            dict(kind='table', caption='지난 조치의 결과', columns=head, rows=[show(i) for i in before], empty='지난 개선 조치가 없습니다.')]


def _compared(e):
    """The score of the month before in one sentence."""
    y, m = _month(e, 1)
    before = SlaEvaluation.objects.filter(contract__code=e.contract.code, organization=e.organization, month=slm.date(y, m, 1), finalized_at__isnull=False).order_by('-revision').values_list('score', flat=True).first()
    if e.score is None or before is None: return '지난달과 비교할 확정 점수가 없습니다.'
    gap = e.score - before
    return f"종합점수 {slm._dec(e.score)}점, 지난달 {slm._dec(before)}점" + (f"보다 {slm._dec(abs(gap))}점 {'올랐습니다' if gap > 0 else '내렸습니다'}." if gap else '과 같습니다.')


def _build(e, report):
    with tenancy.only(tenancy.of(e.contract)): return _sections(e, report)


def _sections(e, report):
    points = report.points if report else []
    first = [dict(kind='text', text=e.summary or '요약을 쓰지 않았습니다.'), dict(kind='text', text=_compared(e)), *([dict(kind='text', text='주의할 점\n' + '\n'.join(f'{n}. {x}' for n, x in enumerate(points, 1)))] if points else [])]
    parts = [('요약', first), ('건수', _volume(e)), ('서비스수준', _levels(e)), ('목표를 넘긴 건', _late(e, report.causes if report else {})), ('보류', _holds(e)), ('주요 장애', _majors(e)),
             ('변경', _changes(e)), ('문제', _problems(e)), ('개선 조치', _improvements(e))]
    return [dict(no=n, title=title, blocks=blocks) for n, (title, blocks) in enumerate(parts, 1)]


def data(p, e):
    """What the page and the files show: the closed report as it was, or the draft as of now."""
    report = SlaReport.objects.filter(evaluation=e).first()
    closed = report is not None and report.closed_at is not None
    return dict(title=f'{e.contract.name} 월간 서비스 보고서', month=f'{e.month:%Y-%m}', customer=e.contract.customer, provider=e.contract.provider, number=e.number, revision=e.revision,
                state='확정본' if closed else '초안', closed=closed, closed_at=_text(report.closed_at) if closed else '', as_of=_text(report.closed_at if closed else timezone.now()),
                sections=report.content if closed else _build(e, report), can_write=not closed and slm.can_manage(p), summary=e.summary,
                points='\n'.join(report.points) if report else '', causes='\n'.join(f'{k}: {v}' for k, v in report.causes.items()) if report else '', version=e.row_version)


def write(p, payload, request_id, target):
    """The written parts of the draft."""
    slm.require(p)
    s.check_fields(payload, ['summary', 'points', 'causes', 'expected_version'], ['expected_version'])
    e = ev.get(p, target, True); s.version(e, payload)
    report = SlaReport.objects.filter(evaluation=e).first() or SlaReport(organization=e.organization, evaluation=e, row_version=0)
    if e.status == 'CLOSED': s.fail('REPORT_CLOSED', '확정한 보고서는 고칠 수 없습니다. 평가를 정정하면 정정본을 만듭니다.', 409)
    if 'summary' in payload: e.summary = s.text(payload, 'summary', 10000, False)
    if 'points' in payload:
        report.points = [x.strip()[:500] for x in s.text(payload, 'points', 2000, False).splitlines() if x.strip()]
        if len(report.points) > 3: s.fail('INVALID_FIELD', '주의할 점은 3개까지 적습니다.')
    if 'causes' in payload:
        causes = {}
        for line in s.text(payload, 'causes', 10000, False).splitlines():
            if not line.strip(): continue
            found = re.fullmatch(r'\s*([A-Za-z0-9-]{3,40})\s*:\s*(.+)', line)
            if not found: s.fail('INVALID_FIELD', '이유와 조치는 한 줄에 "번호: 내용"으로 적습니다.')
            causes[found.group(1).upper()] = found.group(2).strip()[:1000]
        report.causes = causes
    report.updated_by, report.row_version = p, report.row_version + 1
    report.save()
    s.bump(e)
    s.record(p, e, 'SLA_REPORT_WRITTEN', request_id, after={'points': report.points, 'causes': list(report.causes)})
    return dict(id=str(e.id), version=e.row_version), 200


def close(p, e):
    """The end of the evaluation keeps the report as it is now."""
    report = SlaReport.objects.filter(evaluation=e).first() or SlaReport(organization=e.organization, evaluation=e)
    report.content, report.closed_at, report.updated_by = _build(e, report), timezone.now(), p
    report.save()


def drawn(block):
    """The charts of a block as SVG geometry, one small chart for every process: their numbers are too far apart for one scale."""
    left, right, top, foot = 34, 256, 12, 132
    step = (right - left) / max(len(block['labels']) - 1, 1)
    out = []
    for c in block['charts']:
        most = max((v for _, values in c['lines'] for v in values), default=0)
        size = next(m * 10 ** n for n in range(12) for m in (2, 4, 6, 8, 10) if m * 10 ** n >= most)
        x, y = lambda i: round(left + i * step, 1), lambda v: round(foot - v / size * (foot - top), 1)
        lines = [dict(name=name, no=n, points=' '.join(f'{x(i)},{y(v)}' for i, v in enumerate(values)), last=values[-1], end=y(values[-1]) + 4,
                      dots=[dict(x=x(i), y=y(v), label=block['labels'][i], value=v) for i, v in enumerate(values)]) for n, (name, values) in enumerate(c['lines'], 1)]
        a, b = lines
        if abs(a['end'] - b['end']) < 12:  # the two numbers at the end stand one above the other
            upper, lower = (a, b) if a['end'] <= b['end'] else (b, a)
            upper['end'], lower['end'] = min(upper['end'], foot - 8), max(lower['end'], min(upper['end'], foot - 8) + 12)
        out.append(dict(title=c['title'], lines=lines, scale=[dict(y=y(v), text=y(v) + 4, value=v) for v in (0, size // 2, size)], months=[dict(x=x(i), label=label) for i, label in enumerate(block['labels'])]))
    return out


def blocks(d):
    """The report for the Word file."""
    out = [('title', d['title']), ('text', f"{d['month']} · {d['customer'] or '-'} · {d['state']} · 기준 {d['as_of']}" + (f" · 정정 {d['revision'] - 1}차" if d['revision'] > 1 else ''))]
    for section in d['sections']:
        out.append(('heading', f"{section['no']}. {section['title']}"))
        for b in section['blocks']:
            if b.get('caption'): out.append(('text', b['caption']))
            if b['kind'] == 'text': out.append(('text', b['text']))
            elif b['kind'] == 'lines': out.append(('lines', [dict(c, labels=b['labels']) for c in b['charts']]))
            elif b['rows']: out.append(('table', b['columns'], b['rows']))
            else: out.append(('text', b.get('empty', '')))
    return out


def sheets(d):
    """The report for the Excel file: a sheet for every part."""
    out = [('표지', [['항목', '내용'], ['보고서', d['title']], ['월', d['month']], ['고객', d['customer']], ['제공자', d['provider']], ['상태', d['state']], ['기준', d['as_of']]])]
    for section in d['sections']:
        rows, charts = [], []
        for b in section['blocks']:
            if rows: rows.append([])
            if b.get('caption'): rows.append([b['caption']])
            if b['kind'] == 'lines':  # the numbers of the lines, and the charts beside each other below them
                head = len(rows)
                rows.append(['업무', '구분', *b['labels']])
                below = head + 2 * len(b['charts']) + 2
                for i, c in enumerate(b['charts']):
                    at = len(rows)
                    rows += [[c['title'], name, *values] for name, values in c['lines']]
                    charts.append(dict(c, labels=b['labels'], head=head, rows=[at, at + 1], name=1, first=2, at=(i % 2 * 5, below + i // 2 * 15), size=(5, 14)))
                continue
            rows += [[b['text']]] if b['kind'] == 'text' else [b['columns'], *b['rows']] if b['rows'] else [[b.get('empty', '')]]
        out.append((f"{section['no']} {section['title']}", rows, charts))
    return out


def remind(once, now=None):
    """Scheduled job: on the working day set by the policy the draft of the month before is due."""
    from .change_rules import business_day_end
    from .models import Organization
    from .policies import value
    now, sent = now or timezone.now(), 0
    first = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month = (first - timedelta(days=1)).date().replace(day=1)
    for org in Organization.objects.filter(active=True):
        days = value(org, 'sla.report', 'days')
        if not days or not business_day_end(org, first - timedelta(days=1), days - 1).date() <= timezone.localdate(now): continue
        for e in SlaEvaluation.objects.filter(organization=org, month=month).exclude(status='CLOSED').select_related('contract', 'organization'):
            if ev.current(e.contract, month).id != e.id or SlaReport.objects.filter(evaluation=e).exists(): continue
            sent += once(ev.KEY, e, slm.managers(org), '월간 보고서 초안', f'{month:%Y-%m} 보고서의 초안을 {days}영업일까지 쓰십시오. 요약과 주의할 점, 목표를 넘긴 이유를 적습니다.', f'report-{month:%Y%m}')
    return sent
