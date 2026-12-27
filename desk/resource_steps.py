"""What the process standard adds for assets in use and for the periodic check of configuration items (ADR-076).

Assets
- 사용자 변경 (`asset.reassign`): the asset goes to another holder without a return. The hand-over closes one custody and
  opens the next; the new holder confirms it.
- 분실 (`asset.lost`): the holder or an asset manager reports it. The asset stays in use, marked, until it is found or
  retired. After the period the asset managers are asked to decide; nothing is retired by itself.
- 사용자 반납 (`asset.holder_return`): the holder gives the asset back with a reason. It waits in the stage 반납 until an asset
  manager has checked it; an asset of a warehouse is put on stock by that check.
- 반납 예정일 (`asset.return_notice`): the holder hears of it some days before.
- A retired CI leaves its asset to the asset managers, who find it in 내 할 일 until they do something with it.

Configuration items
- 구성 정보 확인 (`ci.review`): a round for each period. A person or a collection says for each CI whether the register is
  right. When the round ends, whatever nobody checked is a difference too, and each difference needs an answer.
- 자동 수집 (`ci.collect`): LIST puts whatever a collection found on the list of differences instead of writing it.
"""
from datetime import timedelta

from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from . import services as s
from .models import Asset, AssetCustody, AssetHistory, CICheck, CIReview, ConfigurationItem, Department, Organization, Person, ReconciliationConflict

LIVE = ('ACTIVE', 'INACTIVE')
RESULTS = {'SAME': '일치', 'DIFFERENT': '차이 있음', 'MISSING': '확인 안 됨', 'FAILED': '수집 실패'}


def managers(organization, permission='asset.manage'):
    from .permissions import people_with
    return list(people_with(organization, permission))


# ---------------------------------------------------------------- assets in use

def holds(p, a): return a.custodian_id == p.id or bool(a.department_id and a.department_id == p.department_id)


def holder_actions(a):
    """What the holder may do without being an asset manager."""
    from . import policies
    from .resource_rules import returned_status
    from .statemachine import disabled
    back = policies.on(a, 'asset.holder_return') and a.status == 'IN_USE' and returned_status(a) == 'RETURNED' and 'RETURN' not in disabled(a.organization, 'ASSET')
    return ('RETURN', 'ACCEPT', 'LOSE') if back else ('ACCEPT', 'LOSE')


def custody_of(a): return AssetCustody.objects.filter(asset=a, returned_at__isnull=True).first()


def in_use(a):
    from . import policies
    out = []
    if policies.on(a, 'asset.reassign'): out.append('REASSIGN')
    if policies.on(a, 'asset.lost'): out.append('LOSE')
    if out:
        custody = custody_of(a)
        if custody and custody.accept_asked and not custody.accepted_at: out.append('ACCEPT')
    return out


def recipient(p, a, payload):
    """(person, department) an asset is given to; exactly one of them."""
    from .resource_rules import setting
    if payload.get('department_id'):
        if setting(a.organization, 'ASSET', 'issue_to') != 'DEPARTMENT': s.fail('INVALID_RECIPIENT', '부서 지급을 사용하지 않는 조직입니다. 수령자를 선택하십시오.')
        if payload.get('person_id'): s.fail('INVALID_RECIPIENT', '받는 사람과 부서 중 하나만 고르십시오.')
        department = Department.objects.filter(id=s.identifier(payload['department_id']), organization=p.organization, active=True).first()
        if not department: s.fail('INVALID_RECIPIENT', '사용 중인 부서를 선택하십시오.')
        return None, department
    person = Person.objects.filter(id=s.identifier(payload.get('person_id')), organization=p.organization, active=True, user__is_active=True).first()
    if not person: s.fail('INVALID_RECIPIENT', '같은 조직의 활성 수령자를 선택하십시오.')
    return person, None


def return_date(raw):
    from datetime import date
    if raw in (None, ''): return None
    try: day = date.fromisoformat(raw)
    except (TypeError, ValueError): s.fail('INVALID_DATE', '반납 예정일을 확인하십시오.')
    if day < timezone.localdate(): s.fail('INVALID_DATE', '반납 예정일은 오늘부터 고르십시오.')
    return day


def close_custody(p, a, custody, reason):
    now = timezone.now()
    if now < custody.created_at: s.fail('INVALID_CUSTODY_TIME', '반납 시각은 지급 시각보다 이전일 수 없습니다.', 409)
    custody.returned_at, custody.returned_by, custody.return_location, custody.return_reason = now, p, a.location, reason
    custody.save()


def reassign(p, a, custody, payload, reason):
    """The asset goes on to another holder; answers the new custody."""
    person, department = recipient(p, a, payload)
    if (person and person.id == a.custodian_id) or (department and department.id == a.department_id): s.fail('INVALID_RECIPIENT', '지금과 다른 사용자나 부서를 고르십시오.')
    if payload.get('location'): a.location = s.text(payload, 'location', 200)
    close_custody(p, a, custody, '사용자 변경: ' + reason)
    a.custodian, a.department = person, department
    return AssetCustody.objects.create(organization=p.organization, asset=a, person=person, department=department, issued_by=p, issue_location=a.location,
                                       issue_reason=reason, return_due=return_date(payload.get('return_due')), accept_asked=True)


def accept(p, a, custody):
    if not holds(p, a): s.fail('FORBIDDEN', '새 사용자만 인수를 확인할 수 있습니다.', 403)
    custody.accepted_at, custody.accepted_by = timezone.now(), p
    custody.save(update_fields=['accepted_at', 'accepted_by'])


def lose(a, payload):
    from django.utils.dateparse import parse_datetime
    raw = payload.get('lost_at')
    at = parse_datetime(raw) if isinstance(raw, str) else None
    if at is None: s.fail('INVALID_DATE', '분실 일시를 입력하십시오.')
    if timezone.is_naive(at): at = timezone.make_aware(at)
    if at > timezone.now(): s.fail('INVALID_DATE', '분실 일시는 지금보다 늦을 수 없습니다.')
    a.lost_at, a.lost_note = at, s.text(payload, 'reason')


def found(a): a.lost_at, a.lost_note = None, ''


def holders(a):
    if a.custodian_id: return [a.custodian]
    return list(Person.objects.filter(organization_id=a.organization_id, department_id=a.department_id, active=True)[:200]) if a.department_id else []


def announce(p, a, action, custody, reason):
    from .assets import manager
    from .process_marks import tell
    cis = list(ConfigurationItem.objects.filter(asset=a, status__in=LIVE).select_related('owner_group'))
    if action == 'REASSIGN': tell('ASSET', a, holders(a), '자산 인수 확인', f'사용자가 바뀌었습니다. 자산을 받았으면 [인수 확인]을 누르십시오.\n사유: {reason}', skip=p.id)
    if action == 'LOSE':
        tell('ASSET', a, managers(a.organization), '자산 분실', f'분실 일시 {timezone.localtime(a.lost_at):%Y-%m-%d %H:%M}\n경위: {reason}\n저장 장치가 있는 자산이면 보안 사고 장애로도 등록하십시오.', skip=p.id)
    if action == 'RETURN' and not manager(p): tell('ASSET', a, managers(a.organization), '자산 반납', f'{p.display_name}님이 자산을 반납했습니다. 받은 자산의 상태를 보고 [반납 확인]을 누르십시오.\n사유: {reason}', skip=p.id)
    if action == 'FOUND': tell('ASSET', a, holders(a), '분실 자산을 찾음', reason, skip=p.id)
    if action == 'REPAIR' and cis: tell('ASSET', a, _keepers(cis), '구성항목의 자산 수리', f"수리를 시작했습니다: {', '.join(c.ci_no for c in cis)}\n증상: {reason}", skip=p.id)
    if action == 'RETIRE':
        linked = list(ConfigurationItem.objects.filter(asset=a).values_list('ci_no', flat=True)[:5])
        tell('ASSET', a, managers(a.organization, 'cmdb.manage'), '자산 폐기', (f"연결된 구성항목: {', '.join(linked)}\n" if linked else '') + f'사유: {reason}', skip=p.id)


def _keepers(cis):
    """The members of the owner groups, or the configuration managers for a CI without one."""
    people = list(Person.objects.filter(membership__group_id__in=[c.owner_group_id for c in cis if c.owner_group_id], active=True).distinct())
    return people + (managers(cis[0].organization, 'cmdb.manage') if any(not c.owner_group_id for c in cis) else [])


def retired(p, ci, note=''):
    """Called when a CI was retired: the asset managers decide about its asset."""
    from .process_marks import tell
    from .resource_rules import setting
    if not ci.asset_id or ci.asset.status in ('RETIRED', 'CANCELLED'): return
    days = setting(ci.organization, 'CI', 'asset_days')
    tell('ASSET', ci.asset, managers(ci.organization), '구성항목 폐기', f'연결된 구성항목 {ci.ci_no}을(를) 폐기했습니다. 자산을 재고로 돌리거나 폐기하십시오.' + (f' 기한: {days}일' if days else '') + (f'\n{note}' if note else ''), skip=p.id)


def tasks(p):
    """Assets that wait for the asset managers, for 내 할 일: lost ones, returned ones to check and those left by a retired CI."""
    from . import policies
    from .assets import manager, query
    from .resource_rules import setting
    if not manager(p): return Asset.objects.none()
    days = setting(p.organization, 'CI', 'asset_days')
    waiting = Q(status='IN_USE', lost_at__isnull=False) if policies.on(p.organization, 'asset.lost') else Q(pk__in=[])
    if policies.on(p.organization, 'asset.holder_return'): waiting |= Q(status='RETURNED')
    if days:
        touched = AssetHistory.objects.filter(asset=OuterRef('asset'), created_at__gt=OuterRef('retired_at'))
        left = ConfigurationItem.objects.filter(organization=p.organization, status='RETIRED', retired_at__isnull=False, asset__isnull=False).filter(~Exists(touched))
        waiting |= Q(id__in=left.values('asset_id')) & ~Q(status__in=['RETIRED', 'CANCELLED'])
    return query(p).filter(waiting)


def task_row(a):
    from . import policies
    from .resource_rules import setting
    if a.lost_at: label, due = '분실 확인', a.lost_at + timedelta(days=policies.value(a, 'asset.lost', 'days'))
    elif a.status == 'RETURNED' and policies.on(a, 'asset.holder_return'): label, due = '반납 확인', None
    else:
        gone = a.cis.filter(status='RETIRED', retired_at__isnull=False).order_by('-retired_at').first()
        label, due = '구성항목 폐기 뒤 처리', gone.retired_at + timedelta(days=setting(a.organization, 'CI', 'asset_days')) if gone else None
    owner = a.custodian.display_name if a.custodian_id else a.department.name if a.department_id else '—'
    return dict(type='자산', number=a.asset_no, title=a.name, url=f'/assets/{a.id}', status=a.status, status_label=label, owner=owner, created_at=a.created_at, due=due)


def times(now=None):
    """The dates of assets in use: the day of return coming near, and a loss nobody cleared up."""
    from . import policies
    from .record_deadlines import _each, _once
    now = now or timezone.now()
    today = timezone.localdate(now)

    def back(c):
        days = policies.value(c, 'asset.return_notice', 'days')
        if not days or not today <= c.return_due <= today + timedelta(days=days): return 0
        return _once('ASSET', c.asset, holders(c.asset), '자산 반납 예정', f'반납 예정일은 {c.return_due}입니다. 계속 쓰려면 자산 관리자에게 알리십시오.', 'return', c.id, c.return_due)

    def lost(a):
        given = policies.values(a, 'asset.lost')
        if given['use'] != 'ON' or now < a.lost_at + timedelta(days=given['days']): return 0
        return _once('ASSET', a, managers(a.organization), '분실 자산 확인', f"신고한 지 {given['days']}일이 지났습니다. 찾았으면 [찾음]을, 찾지 못했으면 [폐기]를 누르십시오.", 'lost', a.lost_at.isoformat())
    return (_each(AssetCustody.objects.filter(returned_at__isnull=True, return_due__gte=today, return_due__lte=today + timedelta(days=30)).select_related('organization', 'asset__custodian', 'asset__department'), back)
            + _each(Asset.objects.filter(status='IN_USE', lost_at__isnull=False).select_related('organization'), lost))


# ---------------------------------------------------------------- 구성 정보 확인

def period_of(day, months):
    """Name of the period a day is in: 2026-Q4 for three months."""
    index = (day.month - 1) // months + 1
    return {1: f'{day.year}-{day.month:02d}', 3: f'{day.year}-Q{index}', 6: f'{day.year}-H{index}', 12: str(day.year)}[months]


def open_review(organization): return CIReview.objects.filter(organization=organization, closed_at__isnull=True).first()


def unchecked(review): return ConfigurationItem.objects.filter(organization_id=review.organization_id, status__in=LIVE, created_at__lte=review.created_at).exclude(checks__review=review)


def review_data(review):
    found = {k: 0 for k in RESULTS}
    for result in review.checks.values_list('result', flat=True): found[result] += 1
    counted = sum(found.values()) - found['FAILED']
    left = 0 if review.closed_at else unchecked(review).count()
    return dict(id=str(review.id), period=review.period, due_on=review.due_on.isoformat(), version=review.row_version, closed=bool(review.closed_at), started_at=review.created_at.isoformat(),
                total=review.total, checked=sum(found.values()) - (found['MISSING'] if review.closed_at else 0), left=left, results=found, differences=found['DIFFERENT'] + found['MISSING'],
                accuracy=round(found['SAME'] * 100 / counted, 1) if counted else None)


def start(organization, today, months, days):
    from .process_marks import inform
    review = CIReview.objects.create(organization=organization, period=period_of(today, months), due_on=today + timedelta(days=days))
    review.total = unchecked(review).count()
    review.save(update_fields=['total'])
    inform(review, managers(organization, 'cmdb.manage'), '구성 정보 확인 시작', f'{review.period} · 구성항목 {review.total}건을 {review.due_on}까지 실물이나 수집 결과와 비교하십시오.', '/work/cmdb')
    return review


def finish(review, by=None):
    """What nobody checked is a difference like the others; the round is over, its differences wait for their answers."""
    from .process_marks import inform
    left = list(unchecked(review))
    CICheck.objects.bulk_create([CICheck(organization_id=review.organization_id, review=review, ci=c, result='MISSING', note='기한까지 확인하지 않음') for c in left])
    waiting = set(ReconciliationConflict.objects.filter(organization_id=review.organization_id, kind='MISSING', status='OPEN').values_list('ci_id', flat=True))
    ReconciliationConflict.objects.bulk_create([ReconciliationConflict(organization_id=review.organization_id, kind='MISSING', ci=c, record={'period': review.period}) for c in left if c.id not in waiting])
    review.closed_at, review.closed_by = timezone.now(), by
    s.bump(review); review.save()
    d = review_data(review)
    inform(review, managers(review.organization, 'cmdb.manage'), '구성 정보 확인 종료',
           f"{review.period} · 일치 {d['results']['SAME']}건, 차이 {d['differences']}건, 정확도 {'—' if d['accuracy'] is None else str(d['accuracy']) + '%'}. 차이마다 처리 결과를 기록하십시오.", '/work/cmdb')


def reviews(now=None):
    """Starts the round of a new period and ends one whose time is over."""
    from django.db import transaction
    from . import policies
    today, done = timezone.localdate(now or timezone.now()), 0
    for org in Organization.objects.filter(active=True):
        given = policies.values(org, 'ci.review')
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=org.pk)
            review = open_review(org)
            if review and today > review.due_on: finish(review); review = None; done += 1
            months = int(given['months'])
            if months and not review and not CIReview.objects.filter(organization=org, period=period_of(today, months)).exists(): start(org, today, months, given['days']); done += 1
    return done


def note_check(review, ci, result, note='', source='', actor=None):
    """A person's answer replaces the one of a collection, never the other way round."""
    row = CICheck.objects.filter(review=review, ci=ci).first()
    if row and source and not row.source: return row
    row = row or CICheck(organization_id=review.organization_id, review=review, ci=ci)
    row.result, row.note, row.source, row.actor = result, note, source, actor
    row.save()
    return row


def check_ci(p, data, request_id, target):
    """실물 확인 of one CI in the open round."""
    from .cmdb import get_ci
    s.check_fields(data, ['result', 'reason'], ['result'])
    ci, review = get_ci(p, target, lock=True), open_review(p.organization)
    if not review: s.fail('NO_REVIEW', '진행 중인 구성 정보 확인이 없습니다.', 409)
    if ci.status not in LIVE: s.fail('INVALID_STATE', '운영 중인 구성항목만 확인합니다.', 409)
    if data['result'] not in ('SAME', 'DIFFERENT', 'MISSING'): s.fail('INVALID_FIELD', '확인 결과를 고르십시오.')
    note = s.text(data, 'reason', 500, data['result'] != 'SAME')
    row = note_check(review, ci, data['result'], note, actor=p)
    ReconciliationConflict.objects.filter(ci=ci, kind='CHECK', status='OPEN', record__period=review.period).update(status='REJECTED', resolved_by=p, resolved_at=timezone.now(), resolution='다시 확인함')
    if row.result != 'SAME': ReconciliationConflict.objects.create(organization=p.organization, kind='CHECK', ci=ci, attribute='', incoming_value=note, record={'period': review.period, 'result': row.result})
    s.record(p, ci, 'CI_CHECKED', request_id, after={'period': review.period, 'result': row.result, 'note': note})
    return review_data(review), 200


def round_command(p, data, request_id, target):
    """Starts a round before its time, or ends the open one."""
    from . import policies
    s.check_fields(data, ['action', 'expected_version'], ['action'])
    review = open_review(p.organization)
    if data['action'] == 'START':
        if review: s.fail('INVALID_STATE', '진행 중인 확인이 있습니다.', 409)
        given = policies.values(p.organization, 'ci.review')
        if not int(given['months']): s.fail('REVIEW_OFF', '구성 정보의 주기적 확인을 사용하지 않습니다. 정책 설정에서 주기를 정하십시오.', 409)
        if CIReview.objects.filter(organization=p.organization, period=period_of(timezone.localdate(), int(given['months']))).exists(): s.fail('INVALID_STATE', '이 기간의 확인은 이미 끝났습니다.', 409)
        review = start(p.organization, timezone.localdate(), int(given['months']), given['days'])
    elif data['action'] == 'FINISH':
        if not review: s.fail('NO_REVIEW', '진행 중인 구성 정보 확인이 없습니다.', 409)
        s.version(review, data)
        finish(review, p)
    else: s.fail('INVALID_ACTION', 'START 또는 FINISH를 지정하십시오.')
    s.record(p, review, 'CI_REVIEW_' + data['action'], request_id, after=review_data(review))
    return review_data(review), 200


def lists_only(organization):
    from . import policies
    return policies.value(organization, 'ci.collect', 'apply') == 'LIST'


def collected(run):
    """The configuration managers hear once per run that there is something to decide."""
    from .process_marks import inform
    n = run.conflicts.filter(status='OPEN').count()
    if n: inform(run, managers(run.organization, 'cmdb.manage'), '대사 차이', f'{run.source.name} 수집 결과에서 확인할 차이가 {n}건 있습니다.', '/work/cmdb')


