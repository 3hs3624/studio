"""Moving a configuration package into this environment: compare, approve, apply (ADR-067).

  DRAFT      the package is uploaded and compared with this environment; nothing has changed yet
  SUBMITTED  validated without failures and waiting for another person's decision
  APPROVED   may be applied, by anyone who manages configuration except the approver
  REJECTED   may be adjusted and submitted again
  APPLIED / CANCELLED   final

An approval covers exactly what the approver saw: the package, the components left out and this environment's current
data of the selected components. If that data changes afterwards, deciding and applying are refused until the release is
compared and submitted again. Applying runs the normal import (packages.apply), so every component goes through its own
business command with the permissions of the person who applies, all or nothing.
"""
import hashlib
import json

from django.utils import timezone

from . import package_business as business, packages, services as s

LABELS = {'DRAFT': '비교', 'SUBMITTED': '승인 대기', 'APPROVED': '승인됨', 'REJECTED': '반려', 'APPLIED': '적용 완료', 'CANCELLED': '취소'}
OPEN = ('DRAFT', 'SUBMITTED', 'APPROVED', 'REJECTED')
CHANGE_LABELS = {'NEW': '신규', 'CHANGED': '변경', 'SAME': '동일'}
KIND_LABELS = {
    'code_group': '공통코드', 'department': '부서', 'group': '그룹', 'role': '역할', 'entity': '엔티티', 'domain': '도메인', 'attribute': '확장 속성',
    'relationship': '관계', 'condition': '조건식', 'state': '상태 속성', 'synonym': '세부 상태', 'transition': '상태 전이', 'template': '통신 템플릿',
    'action': '액션', 'escalation': '에스컬레이션', 'list': '목록', 'signature': '서명 옵션', 'restriction': '데이터 제한', 'app': '앱 화면',
    'start_center': '시작 센터', 'menu_layout': '메뉴 배치', 'property': '시스템 속성', 'policy': '정책 값', 'sla_policy': 'SLA 정책', 'timeliness_policy': '적기처리 기준',
    'slm_kpi': 'SLM KPI', 'ci_attribute': 'CI 유형 속성', 'priority_matrix': '우선순위 표', 'transfer_route': '이관 경로',
    'process': '워크플로·결재선·화면', 'object_screen': '화면 연결', 'object_workflow': '워크플로 연결', 'process_binding': '업무 연결',
    'process_variant': '유형별 프로세스', 'catalog': '서비스 카탈로그', 'assignment_rule': '자동 할당 규칙', 'decision_table': '결정 테이블',
    'group_scope': '그룹별 부서', 'role_scope': '역할 부여(부서·그룹)', 'role_menu': '역할별 메뉴·데이터 범위'}
# What the command of a kind asks for, so that a missing permission is told before the import fails on it.
NEEDS = {
    'code_group': 'code.write', 'entity': 'entity.write', 'process': 'workflow.manage', 'object_screen': 'workflow.manage',
    'object_workflow': 'workflow.manage', 'process_binding': 'workflow.manage', 'ci_attribute': 'cmdb.manage',
    **{kind: 'iam.manage' for kind in (*business.FIRST, *business.ACCESS)},
    **{kind: 'service.manage' for kind in ('sla_policy', 'timeliness_policy', 'slm_kpi', 'priority_matrix', 'transfer_route', 'catalog', 'assignment_rule', 'decision_table')}}
MAX_DIFF = 200


def ref(item):
    return f"{item['kind']}:{item['key']}"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _current(organization):
    return {f'{kind}:{key}': data for (kind, key), data in packages._current(organization).items()}


def selected(release):
    left_out = set(release.excluded)
    return [item for item in release.manifest['components'] if ref(item) not in left_out]


def _fingerprint(release, current):
    return _digest({ref(item): current.get(ref(item)) for item in selected(release)})


def drifted(release):
    """This environment's data of the selected components is no longer what was compared."""
    return release.status in ('SUBMITTED', 'APPROVED') and _fingerprint(release, _current(release.organization)) != release.target_digest


def needed(items):
    """Permissions the commands of these components ask for."""
    out = {'config.manage'}
    for item in items:
        if item['kind'] == 'process_variant': out.add('change.manage' if item['key'].startswith('CHANGE.') else 'config.manage')
        elif item['kind'] in NEEDS: out.add(NEEDS[item['kind']])
    return out


# ---- differences ----

def _named(rows):
    """Lists of objects with a unique key or code are compared by it, so moving one row does not mark every row."""
    for name in ('key', 'code'):
        names = [row.get(name) if isinstance(row, dict) else None for row in rows]
        if rows and all(isinstance(n, str) for n in names) and len(set(names)) == len(names): return dict(zip(names, rows))
    return None


def differences(before, after, path=''):
    """[(path, before, after)] of every value that differs; None where one side has no such value."""
    if before == after: return []
    if isinstance(before, dict) and isinstance(after, dict):
        out = []
        for key in sorted(set(before) | set(after)):
            out += differences(before.get(key), after.get(key), f'{path}.{key}' if path else key)
        return out or [(path, before, after)]  # a key that is null on one side and missing on the other
    if isinstance(before, list) and isinstance(after, list):
        left, right = _named(before), _named(after)
        if left is not None and right is not None:
            out = []
            for key in [*left, *(k for k in right if k not in left)]: out += differences(left.get(key), right.get(key), f'{path}[{key}]')
            return out or [(path + ' 순서', list(left), list(right))]
        if len(before) == len(after) and any(isinstance(v, (dict, list)) for v in before):
            return [d for i, (b, a) in enumerate(zip(before, after)) for d in differences(b, a, f'{path}[{i + 1}]')]
    return [(path, before, after)]


def _show(value):
    if value is None: return '-'
    return value if isinstance(value, str) and value else json.dumps(value, ensure_ascii=False)


def rows(release):
    """Every component of the package with its state against this environment at the last compare."""
    left_out, out = set(release.excluded), []
    for item in release.manifest['components']:
        name = ref(item)
        before = release.before.get(name)
        state = 'SAME' if name not in release.before else 'NEW' if before is None else 'CHANGED'
        changes = [] if state == 'SAME' else differences(before or {}, item['data'])
        out.append(dict(ref=name, kind=item['kind'], kind_label=KIND_LABELS[item['kind']], key=item['key'], state=state, state_label=CHANGE_LABELS[state],
                        excluded=name in left_out, more=max(len(changes) - MAX_DIFF, 0),
                        changes=[dict(path=p, before=_show(b), after=_show(a)) for p, b, a in changes[:MAX_DIFF]]))
    return out


# ---- evaluation ----

def _evaluate(actor, release):
    """Compare with this environment and validate the selected components without keeping anything."""
    current = _current(actor.organization)
    items = release.manifest['components']
    release.before = {ref(item): current.get(ref(item)) for item in items if current.get(ref(item)) != item['data']}
    release.target_digest = _fingerprint(release, current)
    names = {ref(item) for item in items}
    only_here = sorted(set(current) - names) if release.manifest.get('packages') == ['ALL'] else []
    result, _ = packages.apply(actor, dict(manifest=dict(release.manifest, components=selected(release)), dry_run=True, reason='이관 검증'), None)
    _store(release, result, only_here)
    return result


def _store(release, result, only_here):
    release.checks = dict(counts=result['counts'], only_here=only_here,
                          failed=[dict(ref=f"{r['kind']}:{r['key']}", code=r['code'], message=r['message']) for r in result['results'] if r['status'] == 'FAILED'])


def get(actor, ident, lock=False):
    from .models import PackageRelease
    query = PackageRelease.objects.select_for_update() if lock else PackageRelease.objects.select_related('created_by', 'submitted_by', 'decided_by', 'applied_by')
    row = query.filter(organization=actor.organization, id=s.identifier(ident)).first()
    if not row: s.fail('NOT_FOUND', '이관 요청을 찾을 수 없습니다.', 404)
    return row


def require_reader(actor):
    """Those who prepare a release and those who approve one."""
    from .permissions import allowed, require
    if not allowed(actor, 'workflow.review'): require(actor, 'config.manage')


def summary(release):
    name = lambda person: person.display_name if person else None
    at = lambda value: value.isoformat() if value else None
    return dict(id=str(release.id), title=release.title, status=release.status, status_label=LABELS[release.status], version=release.row_version,
                created_by=name(release.created_by), created_at=at(release.created_at), submitted_by=name(release.submitted_by), submitted_at=at(release.submitted_at),
                submit_reason=release.submit_reason, decided_by=name(release.decided_by), decided_at=at(release.decided_at), decision_reason=release.decision_reason,
                applied_by=name(release.applied_by), applied_at=at(release.applied_at))


def listing(organization, limit=50):
    from .models import PackageRelease
    query = PackageRelease.objects.filter(organization=organization).select_related('created_by', 'submitted_by', 'decided_by', 'applied_by')
    return [summary(r) for r in query.defer('manifest', 'before', 'checks', 'excluded').order_by('-created_at')[:limit]]


def _exceptions(release):
    """표준 예외 that come with the package: who approves the release sees what was approved elsewhere (C-52)."""
    from .standard_exceptions import ENVIRONMENTS, GRADES, KINDS
    return [dict(number=x['number'], kind=KINDS[x['kind']], grade=GRADES[x['grade']], standards=', '.join(x['standards']), text=x['applied_text'], scope=x['scope'], expires_on=x['expires_on'],
                 environments=', '.join(ENVIRONMENTS[e] for e in x['environments']) or '모든 환경', source=f"{ENVIRONMENTS[x['environment']]} · {x['source']}", approvals=[f"{a['step']} {a['name']} {a['day']}" for a in x['approvals']])
            for x in release.manifest.get('exceptions') or []]


def detail(actor, release):
    from .metadata import CATALOG_VERSION
    from .permissions import PERMISSIONS, allowed
    table = rows(release)
    changing = [item for item in selected(release) if ref(item) in release.before]
    can_manage = allowed(actor, 'config.manage')
    submitter, approver = release.submitted_by_id, release.decided_by_id
    return dict(summary(release), source=release.manifest.get('source') or '', exported_at=release.manifest.get('exported_at') or '',
                packages=release.manifest.get('packages') or [], exceptions=_exceptions(release), same_version=release.manifest.get('catalog_version') == CATALOG_VERSION,
                counts={state: sum(1 for r in table if r['state'] == state) for state in CHANGE_LABELS}, rows=table,
                failed=release.checks.get('failed', []), only_here=release.checks.get('only_here', []), excluded=release.excluded, drifted=drifted(release),
                missing_permissions=[PERMISSIONS[p][0] for p in sorted(needed(changing)) if not allowed(actor, p)] if release.status in OPEN else [],
                can_submit=can_manage and release.status in OPEN, can_cancel=can_manage and release.status in OPEN,
                can_decide=release.status == 'SUBMITTED' and allowed(actor, 'workflow.review') and actor.id != submitter,
                can_apply=release.status == 'APPROVED' and can_manage and actor.id != approver)


def previous(release):
    """What this environment had before the release, as a package: importing it puts the changed components back."""
    if release.status != 'APPLIED': s.fail('INVALID_STATE', '적용한 이관 요청에서만 적용 전 구성을 내려받습니다.', 409)
    items = [dict(item, data=release.before[ref(item)]) for item in selected(release) if release.before.get(ref(item)) is not None]
    return dict(format=packages.FORMAT, version=packages.FORMAT_VERSION, catalog_version=release.manifest.get('catalog_version'),
                exported_at=release.applied_at.isoformat(), source=release.organization.name, packages=['PREVIOUS'], components=items)


# ---- commands ----

def create(actor, data, request_id, target):
    from .models import PackageRelease
    s.check_fields(data, ['title', 'manifest'], ['title', 'manifest'])
    manifest = data['manifest']
    items = packages.validate_manifest(manifest)
    if not items: s.fail('INVALID_PACKAGE', '패키지에 구성 요소가 없습니다.', 422)
    names = [ref(item) for item in items]
    if len(set(names)) != len(names): s.fail('INVALID_PACKAGE', '패키지에 같은 구성 요소가 두 번 있습니다.', 422)
    kept = {key: manifest.get(key) for key in ('format', 'version', 'catalog_version', 'exported_at', 'source', 'packages')}
    if manifest.get('exceptions'): kept['exceptions'] = manifest['exceptions']
    release = PackageRelease(organization=actor.organization, title=s.text(data, 'title', 200), created_by=actor, manifest=dict(kept, components=items))
    _evaluate(actor, release)
    release.save()
    s.record(actor, release, 'PACKAGE_RELEASE_CREATED', request_id, after=dict(title=release.title, digest=packages.manifest_digest(release.manifest), changed=len(release.before)))
    return summary(release), 201


def submit(actor, data, request_id, target):
    """Compare again with the chosen components and, when validation passes, ask for approval."""
    s.check_fields(data, ['excluded', 'reason', 'expected_version'], ['excluded', 'reason', 'expected_version'])
    release = _open(actor, target, data)
    names = {ref(item) for item in release.manifest['components']}
    excluded = data['excluded']
    if not isinstance(excluded, list) or any(not isinstance(name, str) for name in excluded) or not set(excluded) <= names:
        s.fail('INVALID_INPUT', '제외할 구성 요소는 이 패키지에 있는 "종류:키" 목록입니다.')
    release.excluded = sorted(set(excluded))
    result = _evaluate(actor, release)
    if not result['counts']['FAILED'] and not any(ref(item) in release.before for item in selected(release)):
        s.fail('NOTHING_TO_APPLY', '적용할 변경이 없습니다. 선택한 구성 요소가 모두 현재 구성과 같습니다.', 409)
    release.status = 'DRAFT' if result['counts']['FAILED'] else 'SUBMITTED'
    release.submitted_by, release.submitted_at, release.submit_reason = actor, timezone.now(), s.text(data, 'reason', 500)
    release.decided_by, release.decided_at, release.decision_reason = None, None, ''
    s.bump(release)
    s.record(actor, release, 'PACKAGE_RELEASE_SUBMITTED' if release.status == 'SUBMITTED' else 'PACKAGE_RELEASE_CHECK_FAILED', request_id,
             after=dict(excluded=release.excluded, counts=result['counts'], reason=release.submit_reason))
    return dict(summary(release), failed=release.checks['failed']), 200


def decide(actor, data, request_id, target):
    s.check_fields(data, ['decision', 'reason', 'expected_version'], ['decision', 'reason', 'expected_version'])
    release = _open(actor, target, data, ('SUBMITTED',))
    if data['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_INPUT', '승인 또는 반려를 선택하십시오.')
    if release.submitted_by_id == actor.id: s.fail('SELF_APPROVAL', '승인을 요청한 사람은 직접 승인하거나 반려할 수 없습니다.', 403)
    if data['decision'] == 'APPROVE': _check_drift(release)
    release.status = 'APPROVED' if data['decision'] == 'APPROVE' else 'REJECTED'
    release.decided_by, release.decided_at, release.decision_reason = actor, timezone.now(), s.text(data, 'reason', 500)
    s.bump(release)
    s.record(actor, release, 'PACKAGE_RELEASE_' + release.status, request_id, after=dict(reason=release.decision_reason, target_digest=release.target_digest))
    return summary(release), 200


def apply(actor, data, request_id, target):
    s.check_fields(data, ['reason', 'expected_version'], ['reason', 'expected_version'])
    release = _open(actor, target, data, ('APPROVED',))
    if release.decided_by_id == actor.id: s.fail('SELF_APPROVAL', '승인한 사람은 직접 적용할 수 없습니다.', 403)
    if not packages._can_review(release.decided_by): s.fail('APPROVER_INVALID', '승인자가 더 이상 검토 권한을 갖고 있지 않습니다. 다시 승인을 받으십시오.', 409)
    _check_drift(release)
    result, _ = packages.apply(actor, dict(manifest=dict(release.manifest, components=selected(release)), reason=s.text(data, 'reason', 500)), request_id, approver=release.decided_by)
    _store(release, result, release.checks.get('only_here', []))
    if result['applied']: release.status, release.applied_by, release.applied_at = 'APPLIED', actor, timezone.now()
    s.bump(release)
    s.record(actor, release, 'PACKAGE_RELEASE_APPLIED' if result['applied'] else 'PACKAGE_RELEASE_APPLY_FAILED', request_id, after=dict(counts=result['counts'], approver=str(release.decided_by_id)))
    return dict(summary(release), applied=result['applied'], counts=result['counts'], failed=release.checks['failed']), 200


def cancel(actor, data, request_id, target):
    s.check_fields(data, ['reason', 'expected_version'], ['reason', 'expected_version'])
    release = _open(actor, target, data)
    release.status = 'CANCELLED'
    s.bump(release)
    s.record(actor, release, 'PACKAGE_RELEASE_CANCELLED', request_id, after=dict(reason=s.text(data, 'reason', 500)))
    return summary(release), 200


def _open(actor, target, data, statuses=OPEN):
    release = get(actor, target, lock=True)
    s.version(release, data)
    if release.status not in statuses: s.fail('INVALID_STATE', f'{LABELS[release.status]} 상태에서는 할 수 없습니다.', 409)
    return release


def _check_drift(release):
    if drifted(release): s.fail('TARGET_CHANGED', '비교한 뒤 이 환경의 구성이 바뀌었습니다. 다시 비교하고 승인을 요청하십시오.', 409)


OPS = {'pkg_release_create': create, 'pkg_release_submit': submit, 'pkg_release_decide': decide, 'pkg_release_apply': apply, 'pkg_release_cancel': cancel}


def authorize(actor, operation, target):
    from .permissions import require
    if operation not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 패키지 작업입니다.')
    require(actor, 'workflow.review' if operation == 'pkg_release_decide' else 'config.manage')
    if target: get(actor, target)


def mutate(actor, operation, data, request_id, target):
    return OPS[operation](actor, data, request_id, target)
