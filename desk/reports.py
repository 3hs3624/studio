"""Operational reports (roadmap phase F, ADR-010): a fixed dataset catalogue, saved definitions,
manual and scheduled runs, CSV export and REPORT_READY notifications.

Security rules
- A dataset is computed with the scoped query of the person it runs as (the definition owner), so a
  report never shows more than the owner could see on the matching screen.
- Running checks the owner's capability for the dataset each time; a scheduled run whose owner lost
  the capability or was deactivated fails and records why.
- Recipients are notified only while they hold the dataset capability themselves; the notice carries
  the report name and a link, the link re-checks access.
"""
import csv
import io
from collections import Counter
from datetime import timedelta

from django.db.models import Count
from django.utils import timezone

from . import services as s, tenancy
from .models import ReportDefinition, ReportRun, Notification, Person, REPORT_SCHEDULES

MAX_ROWS = 2000


def _incidents(p, params):
    qs = s.ticket_query(p, True)
    rows = qs.values('status', 'incident__priority').annotate(n=Count('id')).order_by('status', 'incident__priority')
    return ['상태', '우선순위', '건수'], [[r['status'], r['incident__priority'], r['n']] for r in rows]


def _incident_aging(p, params):
    now, buckets = timezone.now(), Counter()
    for created in s.ticket_query(p, True).exclude(status__in=['RESOLVED', 'CLOSED', 'CANCELLED', 'TRANSFERRED']).values_list('created_at', flat=True)[:50000]:
        days = (now - created).days
        buckets['0-1일' if days < 1 else '1-3일' if days < 3 else '3-7일' if days < 7 else '7일 이상'] += 1
    return ['경과', '건수'], [[k, buckets[k]] for k in ['0-1일', '1-3일', '3-7일', '7일 이상']]


def _changes(p, params):
    from .change_control import change_query
    rows = change_query(p).values('status', 'risk').annotate(n=Count('id')).order_by('status', 'risk')
    return ['상태', '위험도', '건수'], [[r['status'], r['risk'], r['n']] for r in rows]


def _assets(p, params):
    from .assets import query
    rows = query(p).values('status').annotate(n=Count('id')).order_by('status')
    return ['상태', '건수'], [[r['status'], r['n']] for r in rows]


def _cmdb(p, params):
    from .cmdb import ci_query
    rows = ci_query(p).values('type', 'status').annotate(n=Count('id')).order_by('type', 'status')
    return ['유형', '상태', '건수'], [[r['type'], r['status'], r['n']] for r in rows]


def _licenses(p, params):
    from .sam import position
    data = position(p.organization)
    return (['제품', '측정 기준', '보유', '사용', '차이', '판정'],
            [[x['product']['label'], x['metric'], x['entitled'], x['consumed'], x['position'], x['status']] for x in data['products']])


def _contracts(p, params):
    from .models import Contract
    from .lifecycle import contract_state
    days = params.get('days', 90)
    today = timezone.localdate()
    qs = Contract.objects.filter(organization=p.organization, ends_on__gte=today, ends_on__lte=today + timedelta(days=days)).select_related('supplier').order_by('ends_on')
    return ['계약', '공급업체', '종료일', '남은 일수', '상태'], [[c.code, c.supplier.name, c.ends_on.isoformat(), (c.ends_on - today).days, contract_state(c)] for c in qs[:MAX_ROWS]]


def _since(params):
    return timezone.now() - timedelta(days=params.get('days', 90))


def _requests_by_type(p, params):
    """Service requests by catalog item (요청 유형) and status, created in the last ``days`` days (ADR-023)."""
    from .catalog import request_query
    rows = (request_query(p).filter(created_at__gte=_since(params)).order_by()
            .values('service_request__catalog_version__item__code', 'service_request__catalog_version__name', 'status').annotate(n=Count('id', distinct=True)))
    merged = Counter()
    names = {}
    for r in rows:
        code = r['service_request__catalog_version__item__code'] or '—'
        names.setdefault(code, r['service_request__catalog_version__name'] or code)
        merged[(code, r['status'])] += r['n']
    return ['요청 유형', '서비스 이름', '상태', '건수'], [[code, names[code], status, n] for (code, status), n in sorted(merged.items())][:MAX_ROWS]


def _tickets_by_ci(p, params):
    """Incidents and changes per configuration item in the last ``days`` days, busiest first (ADR-023)."""
    from .cmdb import ci_query
    from .change_control import change_query
    from .models import TicketResource, ChangeCI
    since, cis = _since(params), ci_query(p)
    incidents = Counter(dict(TicketResource.objects.filter(ticket__in=s.ticket_query(p, True).filter(created_at__gte=since), ci__in=cis)
                             .order_by().values_list('ci_id').annotate(n=Count('ticket_id', distinct=True))))
    open_ = Counter(dict(TicketResource.objects.filter(ticket__in=s.ticket_query(p, True).filter(created_at__gte=since).exclude(status__in=['RESOLVED', 'CLOSED', 'CANCELLED', 'TRANSFERRED']), ci__in=cis)
                         .order_by().values_list('ci_id').annotate(n=Count('ticket_id', distinct=True))))
    changes = Counter(dict(ChangeCI.objects.filter(change__in=change_query(p).filter(created_at__gte=since), ci__in=cis)
                           .order_by().values_list('ci_id').annotate(n=Count('change_id', distinct=True))))
    ids = sorted(set(incidents) | set(changes), key=lambda i: (-(incidents[i] + changes[i]), str(i)))[:MAX_ROWS]
    info = {c.id: c for c in cis.filter(id__in=ids)}
    return (['CI 번호', 'CI 이름', '유형', '장애', '미해결 장애', '변경'],
            [[info[i].ci_no, info[i].name, info[i].type, incidents[i], open_[i], changes[i]] for i in ids if i in info])


# key: (label, capability, builder, parameter schema {name: (min, max, default)})
DATASETS = {
    'INCIDENTS_BY_STATUS': ('장애 상태·우선순위별 건수', 'service.work', _incidents, {}),
    'INCIDENT_AGING': ('미해결 장애 경과 기간', 'service.work', _incident_aging, {}),
    'CHANGES_BY_STATUS': ('변경 상태·위험도별 건수', 'service.work', _changes, {}),
    'ASSETS_BY_STATUS': ('자산 상태별 건수', 'asset.read', _assets, {}),
    'CIS_BY_TYPE': ('CI 유형·상태별 건수', 'resource.read', _cmdb, {}),
    'LICENSE_POSITION': ('소프트웨어 라이선스 보유·사용 현황', 'license.manage', _licenses, {}),
    'CONTRACTS_EXPIRING': ('만료 예정 계약', 'procurement.manage', _contracts, {'days': (1, 365, 90)}),
    'REQUESTS_BY_TYPE': ('요청 유형(서비스)별 서비스 요청 건수', 'service.work', _requests_by_type, {'days': (1, 730, 90)}),
    'TICKETS_BY_CI': ('CI별 장애·변경 건수', 'resource.read', _tickets_by_ci, {'days': (1, 730, 90)}),
    # report designer (ADR-031): object, grouping, measure and filter chosen by the operator; params checked per person
    'DESIGNER': ('보고서 디자이너(사용자 정의)', None, lambda p, params: _designer().build(p, params), None),
}


def _designer():
    from . import report_designer
    return report_designer
# Capabilities that also satisfy a dataset requirement (same rule as the matching menus).
EQUIVALENT = {'service.work': {'service.manage', 'change.manage'}, 'resource.read': {'cmdb.manage'}, 'asset.read': {'asset.manage'}}


def can_read(p, dataset, params=None):
    """Whether this person may read the dataset; for DESIGNER reports pass the definition params
    (None asks whether the person may design reports at all)."""
    if dataset == 'DESIGNER': return _designer().can_read(p, params)
    cap = DATASETS[dataset][1]
    if dataset == 'ASSETS_BY_STATUS': return True  # the asset query itself narrows to what the person may see
    return s.has_permission(p, cap) or any(s.has_permission(p, c) for c in EQUIVALENT.get(cap, ()))


def available(p):
    return [{'key': k, 'label': v[0], 'params': {n: {'min': a, 'max': b, 'default': d} for n, (a, b, d) in v[3].items()}}
            for k, v in DATASETS.items() if k != 'DESIGNER' and can_read(p, k)]


def _params(dataset, raw, person=None):
    if dataset == 'DESIGNER': return _designer().validate(person, raw)
    if not isinstance(raw, dict): s.fail('INVALID_PARAMS', '보고서 조건은 객체입니다.')
    schema = DATASETS[dataset][3]
    if set(raw) - set(schema): s.fail('INVALID_PARAMS', '지원하지 않는 보고서 조건입니다.')
    out = {}
    for name, (low, high, default) in schema.items():
        value = raw.get(name, default)
        if type(value) is not int or not low <= value <= high: s.fail('INVALID_PARAMS', f'{name}은(는) {low}~{high} 사이 정수입니다.')
        out[name] = value
    return out


def next_run(defn, after=None):
    if defn.schedule == 'NONE' or not defn.active: return None
    now = timezone.localtime(after or timezone.now())
    candidate = now.replace(hour=defn.hour, minute=0, second=0, microsecond=0)
    if defn.schedule == 'WEEKLY':
        candidate += timedelta(days=(defn.weekday - candidate.weekday()) % 7)
        if candidate <= now: candidate += timedelta(days=7)
    elif candidate <= now: candidate += timedelta(days=1)
    return candidate


def definition_data(d, p=None):
    last = d.runs.order_by('-created_at').first()
    label = _designer().describe(d.params) if d.dataset == 'DESIGNER' else DATASETS.get(d.dataset, ('?',))[0]
    return {'id': str(d.id), 'code': d.code, 'name': d.name, 'dataset': d.dataset, 'dataset_label': label,
            'params': d.params, 'owner': d.owner.display_name, 'owner_id': str(d.owner_id), 'schedule': d.schedule, 'hour': d.hour,
            'weekday': d.weekday, 'recipients': d.recipients, 'active': d.active, 'version': d.row_version,
            'next_run_at': d.next_run_at.isoformat() if d.next_run_at else None,
            'last_run': run_data(last, False) if last else None,
            'can_edit': bool(p and (p.id == d.owner_id or s.has_permission(p, 'report.manage')))}


def run_data(r, full=True):
    data = {'id': str(r.id), 'definition': str(r.definition_id), 'trigger': r.trigger, 'status': r.status, 'row_count': r.row_count,
            'error': r.error, 'actor': r.actor.display_name, 'created_at': r.created_at.isoformat()}
    if full: data.update(columns=r.columns, rows=r.rows)
    return data


def visible(p):
    """Definitions the person may see: own reports, reports they receive, or all with report.manage."""
    qs = ReportDefinition.objects.filter(organization=p.organization).select_related('owner')
    if s.has_permission(p, 'report.manage'): return qs
    from django.db.models import Q
    return qs.filter(Q(owner=p) | Q(recipients__contains=[str(p.id)])) if _json_contains() else qs.filter(id__in=[d.id for d in qs if d.owner_id == p.id or str(p.id) in d.recipients])


def _json_contains():
    from django.db import connection
    return connection.vendor == 'postgresql'


def get(p, ident, edit=False):
    d = visible(p).filter(id=s.identifier(ident)).first()
    if not d: s.fail('NOT_FOUND', '보고서를 찾을 수 없습니다.', 404)
    if edit and d.owner_id != p.id and not s.has_permission(p, 'report.manage'): s.fail('FORBIDDEN', '보고서 소유자만 바꿀 수 있습니다.', 403)
    return d


def get_results(p, ident):
    """A report whose stored results the person may read now: visibility plus the dataset capability,
    for owners too (losing the capability revokes access to earlier results)."""
    d = get(p, ident)
    if not can_read(p, d.dataset, d.params): s.fail('FORBIDDEN', '이 보고서의 데이터를 볼 권한이 없습니다.', 403)
    if not tenancy.covers(p, d.owner): s.fail('FORBIDDEN', '이 보고서에는 맡지 않은 고객사의 자료가 있습니다.', 403)
    return d


# ---------------------------------------------------------------- commands

def authorize(p, op, target):
    # Runs before idempotent replays too, so revoked readers cannot recover cached results.
    if op == 'rpt_run': get_results(p, target)
    elif op == 'rpt_save' and target: get(p, target, edit=True)


def mutate(p, op, data, request_id, target):
    handlers = {'rpt_save': save, 'rpt_run': run_command}
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 보고서 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)


def save(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'dataset', 'params', 'schedule', 'hour', 'weekday', 'recipients', 'active', 'expected_version', 'reason'],
                   ['name', 'dataset', 'expected_version', 'reason'] + ([] if target else ['code']))
    d = get(p, target, edit=True) if target else None
    if type(data['expected_version']) is not int or data['expected_version'] != (d.row_version if d else 0): s.fail('VERSION_CONFLICT', '보고서가 변경되었습니다.', 409)
    dataset = data['dataset']
    if dataset not in DATASETS: s.fail('INVALID_DATASET', '지원하지 않는 데이터셋입니다.')
    # Stored results keep the permission of the dataset they were computed from.
    if d and d.dataset != dataset and d.runs.exists(): s.fail('DATASET_LOCKED', '실행 결과가 있는 보고서의 데이터셋은 바꿀 수 없습니다. 새 보고서를 만드십시오.', 409)
    owner = d.owner if d else p
    params = _params(dataset, data.get('params', {}), owner)  # DESIGNER: validated with the owner's permissions
    # A designed report's stored results are read under its current design: keep the design once it has run.
    if d and dataset == 'DESIGNER' and d.params != params and d.runs.exists():
        s.fail('DATASET_LOCKED', '실행 결과가 있는 디자인 보고서의 설계는 바꿀 수 없습니다. 새 보고서를 만드십시오.', 409)
    if not can_read(owner, dataset, params): s.fail('FORBIDDEN', '소유자가 이 데이터셋을 볼 권한이 없습니다.', 403)
    schedule = data.get('schedule', 'NONE')
    if schedule not in REPORT_SCHEDULES: s.fail('INVALID_SCHEDULE', '일정은 NONE, DAILY, WEEKLY입니다.')
    hour, weekday = data.get('hour', 8), data.get('weekday', 0)
    if type(hour) is not int or not 0 <= hour <= 23 or type(weekday) is not int or not 0 <= weekday <= 6: s.fail('INVALID_SCHEDULE', '시각(0~23)과 요일(0=월~6=일)을 확인하십시오.')
    recipients = data.get('recipients', [])
    if not isinstance(recipients, list) or len(recipients) > 50: s.fail('INVALID_RECIPIENTS', '수신자는 최대 50명입니다.')
    ids = []
    for raw in recipients:
        person = Person.objects.filter(organization=p.organization, id=s.identifier(raw), active=True).first()
        if not person: s.fail('INVALID_RECIPIENTS', '활성 사용자만 수신자로 지정할 수 있습니다.')
        if not can_read(person, dataset, params): s.fail('INVALID_RECIPIENTS', f'{person.display_name}님은 이 데이터셋을 볼 권한이 없습니다.')
        if not tenancy.covers(person, owner): s.fail('INVALID_RECIPIENTS', f'{person.display_name}님은 이 보고서에 들어가는 고객사를 모두 맡고 있지 않습니다.')
        if str(person.id) not in ids: ids.append(str(person.id))
    active = data.get('active', True)
    if type(active) is not bool: s.fail('INVALID_INPUT', '사용 여부를 확인하십시오.')
    if d is None:
        code = s.text(data, 'code', 40).upper()
        if ReportDefinition.objects.filter(organization=p.organization, code=code).exists(): s.fail('DUPLICATE_CODE', '같은 코드의 보고서가 있습니다.', 409)
        d = ReportDefinition(organization=p.organization, code=code, owner=p, row_version=0)
    d.name, d.dataset, d.params = s.text(data, 'name', 200), dataset, params
    d.schedule, d.hour, d.weekday, d.recipients, d.active = schedule, hour, weekday, ids, active
    d.next_run_at = next_run(d); d.row_version += 1; d.save()
    s.record(p, d, 'REPORT_SAVED', request_id, after={'code': d.code, 'dataset': dataset, 'schedule': schedule, 'recipients': len(ids), 'reason': s.text(data, 'reason', 500)})
    return definition_data(d, p), 200


def execute(d, trigger):
    """Compute one run as the owner. Never raises for business errors: a failed run is recorded."""
    owner = d.owner
    try:
        if not owner.active or not owner.user.is_active: s.fail('OWNER_INACTIVE', '보고서 소유자 계정이 중지되었습니다.')
        if not can_read(owner, d.dataset, d.params): s.fail('FORBIDDEN', '보고서 소유자에게 데이터셋 권한이 없습니다.')
        with tenancy.acting(owner): columns, rows = DATASETS[d.dataset][2](owner, _params(d.dataset, d.params, owner))
        from .contacts import in_report
        from .metadata import prop
        rows = [[v if isinstance(v, (int, float, str)) or v is None else str(v) for v in row] for row in rows[:min(MAX_ROWS, prop(d.organization, 'report.max_rows'))]]
        rows = in_report(d.organization, rows)
        return ReportRun.objects.create(organization=d.organization, definition=d, actor=owner, trigger=trigger, status='OK', columns=columns, rows=rows, row_count=len(rows))
    except s.BusinessError as exc:
        return ReportRun.objects.create(organization=d.organization, definition=d, actor=owner, trigger=trigger, status='FAILED', error=exc.message[:300])


def run_command(p, data, request_id, target):
    s.check_fields(data, ['reason'], [])
    d = get_results(p, target)
    r = execute(d, 'MANUAL')
    s.record(p, d, 'REPORT_RUN', request_id, after={'run': str(r.id), 'status': r.status, 'rows': r.row_count})
    return run_data(r), 201


def notify(d, r):
    created = 0
    for raw in d.recipients:
        person = Person.objects.filter(organization=d.organization, id=s.identifier(raw), active=True, user__is_active=True).first()
        if not person or not can_read(person, d.dataset, d.params) or not tenancy.covers(person, d.owner): continue
        _, made = Notification.objects.get_or_create(organization=d.organization, recipient=person, kind='REPORT_READY', dispatch_key=str(r.id),
                                                     defaults=dict(subject=f'보고서 · {d.name}'[:200], body=f'{d.name} 보고서가 준비되었습니다 ({r.row_count}행).' if r.status == 'OK' else f'{d.name} 보고서 실행이 실패했습니다: {r.error}',
                                                                   link=f'/reports/{d.id}', object_key='REPORT', object_id=d.id))
        created += int(made)
    return created


def run_due(now=None):
    """Worker job: run scheduled reports whose next_run_at has passed, then notify recipients."""
    from django.db import transaction
    now = now or timezone.now()
    done = 0
    for ident in list(ReportDefinition.objects.filter(active=True, next_run_at__lte=now, organization__active=True).values_list('id', flat=True)[:20]):
        with transaction.atomic():
            d = ReportDefinition.objects.select_for_update(of=('self',)).select_related('owner__user', 'organization').filter(id=ident, active=True, next_run_at__lte=now).first()
            if not d: continue
            r = execute(d, 'SCHEDULE')
            d.next_run_at = next_run(d, now); d.save(update_fields=['next_run_at'])
            notify(d, r); done += 1
    return done


def xlsx_bytes(d, r):
    """The run as an Excel workbook (ADR-041): sheet 1 the result rows, sheet 2 the cross tab of a CROSSTAB design."""
    from .xlsx import workbook
    sheets = [('결과', [list(r.columns)] + [list(row) for row in r.rows])]
    if d.dataset == 'DESIGNER':
        from .report_designer import crosstab
        pivot = crosstab(d.params, dict(status=r.status, columns=r.columns, rows=r.rows))
        if pivot: sheets.append(('교차표', [pivot['heads']] + pivot['rows'] + ([pivot['footer']] if pivot['footer'] else [])))
    return workbook(sheets)


def csv_bytes(r):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(r.columns)
    for row in r.rows:
        # Neutralize spreadsheet formulas in exported text cells.
        writer.writerow(["'" + v if isinstance(v, str) and v[:1] in ('=', '+', '-', '@') else v for v in row])
    return ('﻿' + out.getvalue()).encode('utf-8')
