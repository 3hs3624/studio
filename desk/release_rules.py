"""Rules of the release process (ADR-070): the stages an organization uses, the test result, the approval of the
deployment, its result and the review. The stages 시험, 배포 승인 and 배포 검토 are settings of the workflow (stage_actions);
with all of them off a release goes 계획 → 빌드 → 배포 → 종료 as before."""
from django.utils import timezone

from . import services as s
from .models import RELEASE_TYPES

USED = {'OFF': '사용 안 함', 'ON': '사용'}
WINDOW = {'OPTIONAL': '선택', 'REQUIRED': '계획을 마칠 때 필수'}
TYPES = {'REGULAR': '정기', 'EMERGENCY': '긴급'}
RESULTS = {'PASS': '합격', 'FAIL': '불합격'}
OUTCOMES = {'SUCCESSFUL': '성공', 'PARTIAL': '부분 성공', 'FAILED': '실패'}
SWITCH_OF = {'TESTING': 'test_stage', 'DEPLOY_APPROVAL': 'release_approval', 'DEPLOY_REVIEW': 'review_stage'}
PATH = ['PLANNING', 'BUILD', 'TESTING', 'DEPLOY_APPROVAL', 'DEPLOYMENT', 'DEPLOY_REVIEW', 'CLOSED']


def setting(organization, name):
    from .stage_actions import profile
    return profile(organization, 'RELEASE')[name]


def uses(organization, status): return status not in SWITCH_OF or setting(organization, SWITCH_OF[status]) == 'ON'


def following(r):
    """The status after the current one, without the stages that are not used."""
    return next(st for st in PATH[PATH.index(r.status) + 1:] if uses(r, st))


def approver(p, r):
    """A change manager who does not run the release (본인 승인 금지), or who stands in for one (ADR-120)."""
    from .delegations import by_role
    return bool(by_role(p, 'RELEASE', r, lambda x: approves(x, r)))


def approves(p, r):
    from .change_control import change_manager
    return change_manager(p) and p.id != r.owner_id


def tests(p, r):
    """The named tester, besides the release managers (ADR-082)."""
    return r.tester_id is not None and p.id == r.tester_id


def tester(r): return r.tester or r.owner


def started(r, now=None): return not r.planned_start or (now or timezone.now()) >= r.planned_start or r.type == 'EMERGENCY'


def actions(p, r):
    from .change_control import release_manager
    manager = release_manager(p)
    ahead = following(r) if r.status in PATH[:-1] else ''
    return [a for a, ok in {
        'APPROVE': r.status == 'DEPLOY_APPROVAL' and approver(p, r), 'REJECT': r.status == 'DEPLOY_APPROVAL' and approver(p, r)}.items() if ok] + [a for a, ok in {
        'BUILD': r.status == 'PLANNING', 'BUILT': r.status == 'BUILD' and ahead != 'DEPLOYMENT', 'TESTED': r.status == 'TESTING',
        'DEPLOY': r.status == 'BUILD' and ahead == 'DEPLOYMENT', 'DEPLOYED': r.status == 'DEPLOYMENT' and ahead == 'DEPLOY_REVIEW',
        'CLOSE': r.status == 'DEPLOYMENT' and ahead == 'CLOSED', 'FINISH': r.status == 'DEPLOY_REVIEW',
        'CANCEL': r.status in ('PLANNING', 'BUILD', 'TESTING', 'DEPLOY_APPROVAL') or r.status == 'DEPLOYMENT' and uses(r, 'DEPLOY_APPROVAL') and not started(r) and not begun(r),
    }.items() if ok and (manager or a == 'TESTED' and tests(p, r))]


def begun(r):
    """Work of the deployment itself has started."""
    return bool(r.approved_at) and r.work_orders.filter(status__in=['IN_PROGRESS', 'DONE'], actual_start__gte=r.approved_at).exists()


def waiting(p):
    """Releases whose deployment this person may approve now."""
    from .approval_lines import mine
    from .change_control import change_manager, release_query
    rows = release_query(p).filter(status='DEPLOY_APPROVAL')
    from .delegations import standing_for
    if standing_for(p, 'RELEASE'): return mine(p, 'RELEASE', rows, rows.filter(id__in=[r.id for r in rows if approver(p, r)]))
    return mine(p, 'RELEASE', rows, rows.exclude(owner=p) if change_manager(p) else rows.none())


# ---------------------------------------------------------------- conditions

GATE = {'APPROVED': '승인된 변경(처리가 끝난 변경도 가능), 긴급 릴리스는 동결 기간에도 진행', 'PROCESS': '모두 처리 단계인 변경, 긴급 릴리스도 동결 기간이면 차단'}


def strict(r): return setting(r, 'release_gate') == 'PROCESS'


def ready(r):
    """Every change of the release is approved; needed before the approval of the deployment and the deployment.
    With `release_gate` = PROCESS every change has to be in 처리, whatever its type."""
    from .change_control import APPROVED_CHANGE
    changes = r.changes.all()
    if strict(r):
        away = changes.exclude(status__in=['SCHEDULED', 'IMPLEMENTING', 'CANCELLED', 'REJECTED'])
        if away.exists(): s.fail('CHANGES_NOT_READY', '처리 단계가 아닌 변경이 있습니다: ' + ', '.join(away.values_list('number', flat=True)[:5]), 409)
    pending = changes.exclude(status__in=APPROVED_CHANGE + ['POST_APPROVAL', 'CANCELLED', 'REJECTED'])
    if pending.exists():
        s.fail('CHANGES_NOT_APPROVED', '승인·일정 확정되지 않은 변경이 있습니다: ' + ', '.join(pending.values_list('number', flat=True)[:5]), 409)
    if not changes.exclude(status__in=['CANCELLED', 'REJECTED']).exists(): s.fail('RELEASE_EMPTY', '배포할 승인 변경이 없습니다.', 409)


def not_frozen(r):
    from .change_control import freezes
    if r.type == 'EMERGENCY' and not strict(r) or not r.planned_start or not r.planned_end: return
    blocked = list(freezes(r, r.planned_start, r.planned_end)[:3])
    if blocked: s.fail('CHANGE_FREEZE', '변경 동결 기간과 겹칩니다: ' + ', '.join(f.name for f in blocked) + '. 배포 일정을 옮기' + ('십시오.' if strict(r) else '거나 긴급 릴리스로 진행하십시오.'), 409)


def changes_ended(r):
    open_ = r.changes.exclude(status__in=['CLOSED', 'CANCELLED', 'REJECTED'])
    if open_.exists(): s.fail('CHANGES_OPEN', '종료되지 않은 변경이 있습니다: ' + ', '.join(open_.values_list('number', flat=True)[:5]), 409)


def settled(r):
    """Nothing of the release is still open."""
    changes_ended(r)
    from .change_work import no_open_work
    no_open_work(r)


def edit(r, data):
    """Fields of the plan."""
    from .change_control import moment
    if 'name' in data: r.name = s.text(data, 'name', 200)
    if 'description' in data: r.description = s.text(data, 'description', 10000, False)
    if 'type' in data:
        if data['type'] not in RELEASE_TYPES: s.fail('INVALID_FIELD', '릴리스 유형을 확인하십시오.')
        r.type = data['type']
    for name in ('planned_start', 'planned_end'):
        if name in data: setattr(r, name, moment(data[name], name))
    if r.planned_start and r.planned_end and r.planned_end <= r.planned_start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')


# ---------------------------------------------------------------- completing a stage

def has_changes(r):
    if not r.changes.exists(): s.fail('RELEASE_EMPTY', '변경을 1건 이상 포함해야 합니다.', 409)


def has_window(r):
    if setting(r, 'release_window') == 'REQUIRED' and not (r.planned_start and r.planned_end):
        s.fail('WINDOW_REQUIRED', '배포 시작·종료 예정 일시를 입력하십시오.')


def _plan(p, r, data): has_changes(r); has_window(r)


def buildable(r):
    """The changes may go to the stage that follows the build or the test."""
    if following(r) in ('DEPLOYMENT', 'DEPLOY_APPROVAL'): ready(r)
    if following(r) == 'DEPLOY_APPROVAL': not_frozen(r)


def _built(p, r, data):
    buildable(r)
    r.test_result = r.test_notes = ''


def _tested(p, r, data):
    if data.get('test_result') not in RESULTS: s.fail('INVALID_FIELD', '시험 결과를 합격과 불합격 중에서 고르십시오.')
    r.test_result, r.test_notes = data['test_result'], s.text(data, 'test_notes', 10000)
    if r.test_result == 'FAIL': return 'BUILD'
    buildable(r)


def deployable(r):
    ready(r); not_frozen(r)


def _approved(p, r, data):
    deployable(r)  # a change or a freeze may have moved while the approval waited
    r.approved_by, r.approved_at = p, timezone.now()


def _rejected(p, r, data): return 'TESTING' if uses(r, 'TESTING') else 'BUILD'


def in_window(r):
    if not started(r): s.fail('WINDOW_NOT_OPEN', '배포 시작 예정 시각 전에는 배포를 완료할 수 없습니다.', 409)


def _deployed(p, r, data):
    from .change_control import moment
    in_window(r)
    if data.get('outcome') not in OUTCOMES: s.fail('INVALID_FIELD', '배포 결과를 고르십시오.')
    backout, now = data.get('backout_performed', False), timezone.now()
    if type(backout) is not bool: s.fail('INVALID_FIELD', 'backout_performed는 참/거짓입니다.')
    if backout and data['outcome'] == 'SUCCESSFUL': s.fail('INVALID_OUTCOME', '되돌림을 수행했으면 결과는 부분 성공이나 실패입니다.')
    from .change_work import no_open_work
    no_open_work(r)
    r.outcome, r.backout_performed = data['outcome'], backout
    r.outcome_notes = s.text(data, 'outcome_notes', 10000, r.outcome != 'SUCCESSFUL')
    start, end = moment(data.get('actual_start'), 'actual_start'), moment(data.get('actual_end'), 'actual_end')
    done = r.work_orders.filter(status='DONE', actual_start__isnull=False)
    first, last = done.order_by('actual_start').first(), done.order_by('-actual_end').first()
    r.actual_start = start or (first.actual_start if first else min(r.planned_start or now, now))
    r.actual_end = end or (last.actual_end if last else now)
    if r.actual_end > now or r.actual_start > r.actual_end: s.fail('INVALID_WINDOW', '실제 배포 시작·종료 일시를 확인하십시오.')
    from .change_steps import share_results
    share_results(r, data)


def _finished(p, r, data):
    settled(r)
    r.review_notes = s.text(data, 'review_notes', 10000)


def release_changes(p, r, request_id):
    """A cancelled release lets go of its open changes, so another release can take them; the ones that ended keep the link."""
    from .process_marks import tell
    freed = list(r.changes.select_for_update(of=('self',)).exclude(status__in=['CLOSED', 'CANCELLED', 'REJECTED']).order_by('id'))
    for c in freed:
        c.release = None
        s.bump(c)
        s.record(p, c, 'CHANGE_RELEASE_CANCELLED', request_id, before={'release': r.number}, after={'release': None})
        if c.assignee_id: tell('CHANGE', c, [c.assignee], '릴리스 취소', f'포함되어 있던 릴리스 {r.number}이(가) 취소되어 연결을 풀었습니다. 다른 릴리스에 넣거나 변경 일정으로 진행하십시오.', skip=p.id)
    if freed: s.record(p, r, 'RELEASE_CHANGE_REMOVED', request_id, after={'changes': [c.number for c in freed], 'reason': '릴리스 취소'})


STEPS = {'BUILD': _plan, 'BUILT': _built, 'DEPLOY': _built, 'TESTED': _tested, 'APPROVE': _approved, 'REJECT': _rejected, 'DEPLOYED': _deployed,
         'CLOSE': lambda p, r, data: settled(r), 'FINISH': _finished, 'CANCEL': lambda p, r, data: 'CANCELLED'}


def act(p, r, action, data):
    """Checks one action and returns the status it leads to."""
    return STEPS[action](p, r, data) or following(r)


def after(p, r, action, old, reason, request_id):
    """Records and notices that follow the move."""
    from .process_marks import record_return, tell
    from .permissions import people_with
    from .approval_lines import open_round
    from .delegations import with_deputies
    if r.status == 'DEPLOY_APPROVAL' and open_round('RELEASE', r): pass  # the line asks its people itself
    elif r.status == 'DEPLOY_APPROVAL':
        tell('RELEASE', r, with_deputies(people_with(r.organization, 'change.manage').exclude(id=r.owner_id), 'RELEASE'), '배포 승인 요청', f'{r.name}의 배포를 승인하십시오.\n시험 결과: {RESULTS.get(r.test_result, "—")}', skip=p.id)
    elif action == 'REJECT':
        record_return(p, 'RELEASE', r, 'APPROVAL', old, reason)
        tell('RELEASE', r, [r.owner, *([r.tester] if r.tester_id and r.status == 'TESTING' else [])], '배포 승인 반려', f'{p.display_name}님이 반려했습니다.\n사유: {reason}', skip=p.id)
    elif action == 'APPROVE': tell('RELEASE', r, [r.owner], '배포 승인', f'{p.display_name}님이 배포를 승인했습니다.', skip=p.id)
    elif r.status == 'TESTING': tell('RELEASE', r, [tester(r)], '시험 요청', f'{r.name}의 빌드가 끝났습니다. 시험하고 결과를 등록하십시오.', skip=p.id)
    elif r.status == 'BUILD' and action == 'TESTED': tell('RELEASE', r, [r.owner], '시험 불합격', f'{r.name}이(가) 빌드로 돌아갔습니다.\n{r.test_notes}', skip=p.id)
    elif r.status == 'DEPLOY_REVIEW':
        from .duties import people
        tell('RELEASE', r, [r.owner, *people(r.organization, 'RELEASE')], '배포 검토 요청', f'{r.name}의 배포가 끝났습니다. 결과: {OUTCOMES[r.outcome]}. 검토 의견을 등록하십시오.', skip=p.id)
        for c in r.changes.exclude(deploy_outcome='').select_related('assignee'):
            tell('CHANGE', c, [c.assignee], '배포 결과', f'릴리스 {r.number}의 배포가 끝났습니다. 이 변경의 결과: {OUTCOMES[c.deploy_outcome]}. 확인하고 처리완료하십시오.', skip=p.id)
    elif r.status == 'CANCELLED':
        from .change_work import cancel_open_work
        cancel_open_work(p, r, request_id, '릴리스 취소')
        release_changes(p, r, request_id)
    elif r.status == 'CLOSED':
        people = {c.assignee_id: c.assignee for c in r.changes.select_related('assignee') if c.assignee_id}
        tell('RELEASE', r, list(people.values()), '릴리스 종료', f'{r.name} 릴리스가 끝났습니다.' + (f' 결과: {OUTCOMES[r.outcome]}' if r.outcome else ''), skip=p.id)
