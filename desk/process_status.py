"""The conditions and counts of the process status lists (OO 현황) and of 자산현황, and the default period of a management list
(ADR-062, ADR-117).

The numbers count the list's own query, so they follow the reader's access, and every card opens the same list filtered to exactly
those records. count_board arranges them into the board an operator chose.
"""
from datetime import timedelta

from django.db.models import CharField, Count, Q
from django.db.models.fields.json import KT
from django.db.models.functions import Cast
from django.utils import timezone

from .slm_live import WARN_HOURS  # one meaning of "SLA due soon" across the product

PRIORITY = {'INCIDENT': 'incident__priority', 'SERVICE_REQUEST': 'request_priority__priority', 'PROBLEM': 'priority'}
# Open target clocks: incident SLA (paused clocks do not run) and the request's timeliness target.
SLA = {'INCIDENT': (Q(sla_instance__resolved_at__isnull=True, sla_instance__paused_at__isnull=True), 'sla_instance__resolution_due_at'),
       'SERVICE_REQUEST': (Q(timelinesstarget__completed_at__isnull=True) & ~Q(status='RETURNED'), 'timelinesstarget__due_at')}
SLA_LABELS = {'SOON': f'SLA 임박 ({WARN_HOURS}시간 이내)', 'OVER': 'SLA 초과'}
TARGET_LABELS = {'SOON': '목표일 임박', 'OVER': '목표일 초과'}  # 임박: the days of the notice to the assignee (policy problem.due)
SCHEDULE_LABELS = {'CHANGE': {'WEEK': '7일 안에 시작', 'LATE': '예정 종료 초과'}, 'WORK_ORDER': {'TODAY': '오늘 시작할 작업', 'LATE': '지연 (예정 종료 초과)'}}
TODO = {'SERVICE_REQUEST': ['assignee.NONE', 'rework.YES'], 'INCIDENT': ['assignee.NONE', 'rework.YES'], 'PROBLEM': ['assignee.NONE'],
        'CHANGE': ['assignee.NONE', 'schedule.WEEK', 'schedule.LATE'], 'WORK_ORDER': ['assignee.NONE', 'schedule.TODAY', 'schedule.LATE']}
STATES = {'SOON': 'WARN', 'OVER': 'ALARM', 'LATE': 'ALARM', 'NONE': 'WARN'}  # a number above zero that asks for attention
TYPE_ORDER, RISK_ORDER = ('NORMAL', 'EMERGENCY', 'STANDARD'), ('HIGH', 'MEDIUM', 'LOW', 'NONE')
KEPT = ('UNVERIFIED', 'STOCK', 'IN_USE', 'IN_REPAIR', 'RETURNED')  # an asset the organization still has
WARRANTY_DAYS = 60
WARRANTY_LABELS = {'SOON': f'보증 만료 임박 ({WARRANTY_DAYS}일 이내)', 'OVER': '보증 만료'}
STAGE_LISTS = ('SERVICE_REQUEST', 'INCIDENT', 'PROBLEM', 'CHANGE')
PERIODS = {'3M': ('최근 3개월', 92), '6M': ('최근 6개월', 183), '1Y': ('최근 1년', 365), 'ALL': ('전체 기간', None)}


def priorities(key): return ['1', '2', '3', '4', '5'] + (['NONE'] if key == 'SERVICE_REQUEST' else [])


def marks(key):
    return [*(['PENDING'] if key in ('INCIDENT', 'SERVICE_REQUEST') else []), 'RETURNED', *(['OBSERVING'] if key == 'PROBLEM' else [])]


def _priority_label(value):
    return '우선순위 미지정' if value == 'NONE' else f'P{value}'


def _by_priority(field):
    return lambda p, qs, chosen: qs.filter(**({field + '__isnull': True} if chosen == 'NONE' else {field: int(chosen)}))


def _by_sla(key):
    running, due = SLA[key]

    def apply(p, qs, chosen):
        now = timezone.now()
        qs = qs.filter(running)
        if key == 'SERVICE_REQUEST':
            from .process_marks import stopped_tickets
            qs = qs.exclude(id__in=stopped_tickets(p.organization))
        if chosen == 'OVER': return qs.filter(**{due + '__lte': now})
        return qs.filter(**{due + '__gt': now, due + '__lte': now + timedelta(hours=WARN_HOURS)})
    return apply


def _readable(person, key, attribute):
    from .object_security import hidden_candidates
    return attribute not in hidden_candidates(person, key)


def _unassigned(key):
    """Nobody has the record although somebody could: not one its registrant has to correct, nor a request that waits for its approval."""
    return lambda p, qs, chosen: qs.filter(assignee__isnull=True).exclude(status__in=['RETURNED'] + (['PENDING_APPROVAL'] if key == 'SERVICE_REQUEST' else []))


def _reworked(p, qs, chosen):
    """Finished once and sent back to work, as the indicator K-04 sees it."""
    from .models import StatusHistory
    from .slm_metrics import DONE
    return qs.filter(id__in=StatusHistory.objects.filter(organization=p.organization, from_status__in=DONE, to_status='IN_PROGRESS').values('ticket_id'))


def _by_schedule(key):
    """Planned times as the notices of a late change or work order see them (change_steps)."""
    def apply(p, qs, chosen):
        now = timezone.now()
        if chosen == 'LATE': return qs.filter(planned_end__lte=now, status__in=['SCHEDULED', 'IMPLEMENTING'] if key == 'CHANGE' else ['OPEN', 'IN_PROGRESS'])
        if chosen == 'WEEK': return qs.filter(planned_start__gt=now, planned_start__lte=now + timedelta(days=7), actual_start__isnull=True).exclude(status='RETURNED')
        start = timezone.localtime(now).replace(hour=0, minute=0, second=0, microsecond=0)
        return qs.filter(planned_start__gte=start, planned_start__lt=start + timedelta(days=1), status='OPEN')
    return apply


def filters(person, key):
    """Priority (first) and the other conditions the board counts; an attribute that may be hidden from the reader is not offered."""
    out = []
    if key in PRIORITY and _readable(person, key, 'priority'):
        out.append(dict(param='priority', label='우선순위', values=priorities(key), apply=_by_priority(PRIORITY[key]), error='우선순위를 확인하십시오.', labels=_priority_label))
    if key == 'PROBLEM':
        out.append(dict(param='target', label='목표일', values=list(TARGET_LABELS), apply=lambda p, qs, chosen: qs.filter(id__in=_by_target(p.organization, chosen)), error='목표일 조건을 확인하십시오.', labels=TARGET_LABELS.get))
    if key in SLA:
        out.append(dict(param='sla', label='SLA', values=list(SLA_LABELS), apply=_by_sla(key), error='SLA 조건을 확인하십시오.', labels=SLA_LABELS.get))
    if _readable(person, key, 'assignee'):
        out.append(dict(param='assignee', label='담당자', values=['NONE'], apply=_unassigned(key), error='담당자 조건을 확인하십시오.', labels={'NONE': '담당자 미지정'}.get))
    if key in ('INCIDENT', 'SERVICE_REQUEST'):
        out.append(dict(param='rework', label='재처리', values=['YES'], apply=_reworked, error='재처리 조건을 확인하십시오.', labels={'YES': '재처리'}.get))
    if key in SCHEDULE_LABELS and _readable(person, key, 'planned_start') and _readable(person, key, 'planned_end'):
        out.append(dict(param='schedule', label='일정', values=list(SCHEDULE_LABELS[key]), apply=_by_schedule(key), error='일정 조건을 확인하십시오.', labels=SCHEDULE_LABELS[key].get))
    return out


def made_filters(person, key):
    """The lists an operator made for this object, as one condition of its status list and as cards of the board (ADR-118)."""
    from .models import ObjectList
    from .object_lists import matching
    found = {row.code: row for row in ObjectList.objects.filter(organization=person.organization, object_key=key, active=True).order_by('name', 'code')}
    if not found: return []
    return [dict(param='made', label='직접 만든 항목', values=list(found), apply=lambda p, qs, chosen: matching(p, found[chosen], qs), error='직접 만든 항목을 확인하십시오.', labels=lambda v: found[v].name)]


def _made_group(person, qs, by, url='?'):
    """Its cards show only where the operator put them."""
    if 'made' not in by: return []
    return [dict(key='made', cards=[dict(_card(f'made.{v}', by['made']['labels'](v), f'{url}made={v}', lambda v=v: by['made']['apply'](person, qs, v).count()), chosen_only=True) for v in by['made']['values']])]


def _by_stage(key):
    from .service_desk import STAGES, STOPPED
    behind = {code: list(statuses) for code, _, statuses in STAGES[key]}
    behind['REGISTER'] = ['RETURNED']  # registration ends when a record is saved; only a returned one is there again
    behind['CLOSE'] += sorted(STOPPED)
    return behind


def stage_filters(person, key, status):
    """The stage filter of a process list, from the values its status filter offers. A stage is what the reader sees on the
    record; a hold and a recurrence watch are marks on a stage (process_lists), not stages of their own (ADR-098)."""
    from .service_desk import STAGES, stage_names
    if key not in STAGE_LISTS or not _readable(person, key, 'status'): return []
    behind, offered = _by_stage(key), set(status['values'])
    names = stage_names(person.organization, key)
    out = [dict(param='stage', label='단계', values=[c for c, _, _ in STAGES[key] if offered & set(behind[c])], labels=lambda v: names.get(v, v) + (' · 반려됨' if v == 'REGISTER' else ''),
                apply=lambda p, qs, chosen: qs.filter(status__in=behind[chosen]), error='단계를 확인하십시오.')]
    return out


def _by_target(organization, chosen):
    """Problems that are not solved and whose target date is over, or as near as the notice to the assignee says."""
    from .incident_rules import _business_days
    from .models import ObjectExtension, Problem
    from .policies import values as policy
    now = timezone.now()
    today = timezone.localtime(now).date().isoformat()
    open_ones = {pr.id: pr for pr in Problem.objects.filter(organization=organization, status__in=['NEW', 'ANALYSIS', 'KNOWN_ERROR']).select_related('organization')}
    dates = {ident: values.get('target_date') for ident, values in ObjectExtension.objects.filter(organization=organization, object_key='PROBLEM', object_id__in=list(open_ones)).values_list('object_id', 'values')}
    if chosen == 'OVER': return [ident for ident, due in dates.items() if due and due < today]

    def near(pr):
        days = policy(pr, 'problem.due')['days']
        return bool(days) and _business_days(now, days, pr).date().isoformat()
    return [ident for ident, due in dates.items() if due and due >= today and (limit := near(open_ones[ident])) and due <= limit]


# ---- assets ----

def _extensions(organization, key):
    from .models import ObjectExtension
    return ObjectExtension.objects.filter(organization=organization, object_key='ASSET').annotate(found=Cast(KT(f'values__{key}'), CharField()))  # plain text: compared as text by every database


def _asset_field(person, key):
    from .objects import fields
    return next((f for f in fields(person.organization, 'ASSET') if f['key'] == key), None) if _readable(person, 'ASSET', key) else None


def _asset_types(person):
    from .objects import domain_options
    field = _asset_field(person, 'asset_type')
    return {str(o['code']): str(o['label']).removeprefix(f"{o['code']} · ") for o in domain_options(field, person.organization, person) or []} if field else {}


def asset_filters(person):
    """유형 and 보증 of the asset list, when the organization has these attributes (the standard package brings them)."""
    out, types = [], _asset_types(person)

    def by_type(p, qs, chosen):
        found = _extensions(p.organization, 'asset_type')
        if chosen == 'NONE': return qs.exclude(id__in=found.filter(found__in=list(types)).values('object_id'))
        return qs.filter(id__in=found.filter(found=chosen).values('object_id'))

    def by_warranty(p, qs, chosen):
        today = timezone.localdate()
        found = _extensions(p.organization, 'warranty_until').exclude(found='')
        found = found.filter(found__lt=today.isoformat()) if chosen == 'OVER' else found.filter(found__gte=today.isoformat(), found__lte=(today + timedelta(days=WARRANTY_DAYS)).isoformat())
        return qs.filter(id__in=found.values('object_id'), status__in=KEPT)
    if types: out.append(dict(param='type', label='유형', values=[*types, 'NONE'], apply=by_type, error='자산 유형을 확인하십시오.', labels={**types, 'NONE': '유형 미지정'}.get))
    if _asset_field(person, 'warranty_until'):
        out.append(dict(param='warranty', label='보증', values=list(WARRANTY_LABELS), apply=by_warranty, error='보증 조건을 확인하십시오.', labels=WARRANTY_LABELS.get))
    return out + made_filters(person, 'ASSET')


def asset_groups(person):
    """(rows of 자산현황, the number of assets the organization still has), for this reader."""
    from . import assets
    from .app_runtime import status_labels
    from .menu_access import path_allowed
    everything = assets.query(person)
    kept, by = everything.filter(status__in=KEPT), {f['param']: f for f in asset_filters(person)}
    names = status_labels(person.organization, 'ASSET')
    still = ','.join(KEPT)
    counts = _counter(kept)
    whole = [('mine.ALL', '조회 가능한 자산', '/assets', everything), ('mine.IN_USE', '사용 중 자산', '/assets?status=IN_USE', everything.filter(status='IN_USE')),
             ('mine.ME', '내 지급 자산', '/my-assets', everything.filter(custodian=person))]
    groups = [dict(key='overview', cards=[_card(code, label, url, qs.count) for code, label, url, qs in whole if path_allowed(person, url.split('?')[0])])]
    if path_allowed(person, '/assets'):
        if _readable(person, 'ASSET', 'status'):
            groups.append(dict(key='stage', cards=[_card(f'status.{st}', names.get(st, st), f'/assets?status={st}', lambda st=st: counts('status').get(st, 0)) for st in KEPT]))
        if 'type' in by:
            groups.append(dict(key='type', cards=[_card(f'type.{v}', by['type']['labels'](v), f'/assets?status={still}&type={v}', lambda v=v: by['type']['apply'](person, kept, v).count(), only_found=v == 'NONE') for v in by['type']['values']]))
        if 'warranty' in by:
            groups.append(dict(key='warranty', cards=[_card(f'warranty.{v}', WARRANTY_LABELS[v], f'/assets?warranty={v}', lambda v=v: by['warranty']['apply'](person, everything, v).count(), STATES[v]) for v in WARRANTY_LABELS]))
        groups += _made_group(person, kept, by, f'/assets?status={still}&')
    return _titled('ASSET', groups), kept.count


def period_filter(default='3M'):
    def apply(p, qs, chosen):
        days = PERIODS[chosen][1]
        return qs if days is None else qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    return dict(param='period', label='조회 기간', values=list(PERIODS), default=default, apply=apply, error='조회 기간을 확인하십시오.', labels=lambda v: PERIODS[v][0])


# ---- counts ----

def _counter(qs):
    """Numbers by the value of a column, asked for once."""
    from functools import cache

    @cache
    def counts(field): return {row[field]: row['n'] for row in qs.order_by().values(field).annotate(n=Count('id', distinct=True))}
    return counts


def _card(code, label, url, number, state='OK', only_found=False):
    return dict(key=code, label=label, url=url, number=number, state=state, only_found=only_found)


def _titled(key, groups):
    from .count_board import ROWS
    return [dict(g, title=ROWS[key][g['key']]) for g in sorted(groups, key=lambda g: list(ROWS[key]).index(g['key'])) if g['cards']]


def process_groups(person, key, qs, available):
    """The rows of a process board over the records in progress; a card is a value of a condition of the list."""
    from .app_runtime import status_labels
    by, counts, groups = {f['param']: f for f in available}, _counter(qs), []

    def cards(param, values, number=None, **more):
        return [_card(f'{param}.{v}', by[param]['labels'](v), f'?{param}={v}', (lambda v=v: number(v)) if number else (lambda v=v: by[param]['apply'](person, qs, v).count()), STATES.get(v, 'OK'), **more) for v in values]
    if key == 'WORK_ORDER':
        if _readable(person, key, 'status'):
            names = by['status'].get('labels') or status_labels(person.organization, key).get
            groups.append(dict(key='stage', cards=[_card(f'status.{v}', names(v), f'?status={v}', lambda v=v: counts('status').get(v, 0)) for v in by['status']['values']]))
    elif 'stage' in by:
        behind = _by_stage(key)
        groups.append(dict(key='stage', cards=cards('stage', by['stage']['values'], lambda v: sum(counts('status').get(st, 0) for st in behind[v]))))
    if 'mark' in by: groups.append(dict(key='mark', cards=cards('mark', by['mark']['values'])))
    if 'priority' in by:
        found = [c for v in by['priority']['values'] for c in cards('priority', [v], lambda v: counts(PRIORITY[key]).get(None if v == 'NONE' else int(v), 0), only_found=v == 'NONE')]
        groups.append(dict(key='priority', cards=[dict(c, state='OK') for c in found]))
    if key == 'CHANGE':
        if _readable(person, key, 'type'): groups.append(dict(key='type', cards=cards('type', TYPE_ORDER, lambda v: counts('type').get(v, 0))))
        if _readable(person, key, 'risk'): groups.append(dict(key='risk', cards=[dict(c, state='OK') for c in cards('risk', RISK_ORDER)]))
    for param in ('target', 'sla'):
        if param in by: groups.append(dict(key=param, cards=cards(param, by[param]['values'])))
    groups.append(dict(key='todo', cards=[c for code in TODO[key] for param, v in [code.split('.')] if param in by for c in cards(param, [v])]))
    return _titled(key, groups + _made_group(person, qs, by)), qs.count


def open_conditions(person, key, given):
    """The conditions of a status list: those of the management list, without the final statuses, and the ones the board counts."""
    from .my_work import FINAL
    from .process_lists import filters as list_filters
    given = [dict(f, values=[v for v in f['values'] if v not in FINAL[key]]) if f['param'] == 'status' else f for f in given]
    return given[:1] + stage_filters(person, key, given[0]) + given[1:] + filters(person, key) + list_filters(person, key) + made_filters(person, key) + [period_filter('ALL')]


def open_groups(person, key):
    """The same rows without a list around them, for the Application Designer."""
    from .app_runtime import screen
    from .my_work import in_progress
    sc = screen(key)
    qs = in_progress(key, sc['query'](person))
    return process_groups(person, key, qs, open_conditions(person, key, sc.get('filters') or [sc['filter']]))
