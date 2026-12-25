"""Standard configuration packages: shipped baselines, version compare and upgrade conflicts (ADR-042).

The product ships standard configuration (conditions, lists, communication templates, ...) as package files in
desk/package_library/. Each file is a studio-package manifest (ADR-015) with a package code and a semantic version.
An organization installs a package through the normal package import, so every component runs through the same
business command an operator would use; the installed component list is kept as the baseline.

When a new product version ships a newer package file, a three-way compare of baseline (B), shipped (N) and the
organization's current configuration (C) classifies each component:

- NEW: shipped, not present locally.
- SAME: local definition already equals the shipped one.
- UPGRADE: the vendor changed it and the organization did not (C == B): safe to apply.
- CUSTOMIZED: the organization changed it and the vendor did not (N == B): kept unless the operator overwrites it.
- CONFLICT: both changed it, or a local definition with the same key exists that the package never installed.
  Kept unless the operator explicitly overwrites it.
- REMOVED: in the baseline but no longer shipped. Reported only; the local definition is left in place.

Installing applies NEW and UPGRADE components plus the CUSTOMIZED/CONFLICT components the operator lists in
overwrite, then stores the shipped component list as the new baseline. A downgrade is refused.

Packages may ship workflow, approval and screen definitions and their bindings (K4, ADR-046). Publishing those
needs an independent review like any package import: a person with workflow.review other than the installer
reviews the shipped package version (command pkg_std_review), and the install then publishes the definitions with
that reviewer. A package may name other standard packages it needs (requires); they must be installed first.
"""
import json
import re
from pathlib import Path

from . import services as s
from . import packages

LIBRARY = Path(__file__).resolve().parent / 'package_library'
SEMVER = re.compile(r'^(\d{1,4})\.(\d{1,4})\.(\d{1,4})$')
STATUSES = ('NEW', 'SAME', 'UPGRADE', 'CUSTOMIZED', 'CONFLICT', 'REMOVED')
APPLIED = ('NEW', 'UPGRADE')
OVERRIDABLE = ('CUSTOMIZED', 'CONFLICT')


def version_key(value):
    match = SEMVER.match(value or '')
    if not match: s.fail('INVALID_PACKAGE', '패키지 버전은 주.부.수 형식(예: 1.2.0)이어야 합니다.', 422)
    return tuple(int(part) for part in match.groups())


def _load(path):
    doc = json.loads(path.read_text(encoding='utf-8'))
    packages.validate_manifest(doc)
    code = doc.get('package_code')
    if not isinstance(code, str) or not re.match(r'^[A-Z][A-Z0-9_]{1,39}$', code) or path.stem != code:
        s.fail('INVALID_PACKAGE', f'{path.name}: package_code가 파일 이름과 같아야 합니다.', 422)
    version_key(doc.get('package_version'))
    requires = doc.get('requires', [])
    if not isinstance(requires, list) or any(not isinstance(r, str) or r == code for r in requires):
        s.fail('INVALID_PACKAGE', f'{path.name}: requires는 다른 표준 패키지 코드 목록입니다.', 422)
    keys = [(item['kind'], item['key']) for item in doc['components']]
    if len(keys) != len(set(keys)): s.fail('INVALID_PACKAGE', f'{path.name}: 구성 요소 키가 중복됩니다.', 422)
    return doc


def library():
    """Shipped standard packages by code."""
    return {doc['package_code']: doc for doc in (_load(path) for path in sorted(LIBRARY.glob('*.json')))}


def shipped(code):
    doc = library().get(code)
    if not doc: s.fail('NOT_FOUND', '표준 패키지를 찾을 수 없습니다.', 404)
    return doc


def _index(components):
    return {(item['kind'], item['key']): item for item in components}


def _diff(left, right):
    if left is None or right is None: return []
    return sorted(k for k in set(left) | set(right) if left.get(k) != right.get(k))


def _untouched(item, current, new):
    """A registered application nobody has arranged yet: it always exists, so placing its columns overwrites no local change."""
    return item['kind'] == 'app' and not {'list_columns', 'dialogs'} & set(current) and current == {k: v for k, v in new.items() if k in current}


def compare(organization, code):
    """Three-way compare of the installed baseline, the shipped package and the current configuration."""
    from .models import InstalledPackage
    doc = shipped(code)
    installed = InstalledPackage.objects.filter(organization=organization, code=code).first()
    base = _index(installed.baseline) if installed else {}
    new = _index(doc['components'])
    current = packages._current(organization)
    rows = []
    for key in list(new) + [k for k in base if k not in new]:
        n, b, c = (new.get(key) or {}).get('data'), (base.get(key) or {}).get('data'), current.get(key)
        item = new.get(key) or base.get(key)
        if n is None: status = 'REMOVED'
        elif c is None: status = 'NEW'
        elif c == n: status = 'SAME'
        elif b is None: status = 'NEW' if _untouched(item, c, n) else 'CONFLICT'
        elif c == b: status = 'UPGRADE'
        elif n == b: status = 'CUSTOMIZED'
        else: status = 'CONFLICT'
        rows.append(dict(kind=key[0], key=key[1], object_key=item.get('object_key') or '', status=status,
                         ref=f'{key[0]}:{key[1]}', local_changes=_diff(b, c) if b is not None else [],
                         vendor_changes=_diff(b, n) if b is not None else [], differs=_diff(c, n)))
    counts = {st: sum(1 for r in rows if r['status'] == st) for st in STATUSES}
    shipped_version = doc['package_version']
    installed_version = installed.version if installed else None
    if installed_version is None: state = 'NOT_INSTALLED'
    elif version_key(shipped_version) > version_key(installed_version): state = 'UPGRADE_AVAILABLE'
    elif version_key(shipped_version) < version_key(installed_version): state = 'NEWER_INSTALLED'
    else: state = 'CURRENT'
    return dict(code=code, name=doc.get('name', code), description=doc.get('description', ''), shipped_version=shipped_version,
                installed_version=installed_version, installed_at=installed.installed_at.isoformat() if installed else None,
                row_version=installed.row_version if installed else 0, state=state, counts=counts, rows=rows,
                requires=doc.get('requires', []), review=review_state(organization, doc))


def digest(doc):
    """What a reviewer approves: the shipped components of this package version."""
    return packages.manifest_digest(dict(components=doc['components'], package=f"{doc['package_code']}@{doc['package_version']}"))


def has_definitions(doc):
    return any(item['kind'] in packages.PROCESS_KINDS for item in doc['components'])


def review_state(organization, doc):
    from .models import PackageReview
    row = PackageReview.objects.filter(organization=organization, digest=digest(doc), consumed_at__isnull=True).select_related('reviewer').order_by('-created_at').first()
    return dict(required=has_definitions(doc), reviewer=row.reviewer.display_name if row else None, reviewer_id=str(row.reviewer_id) if row else None)


def review(actor, data, request_id):
    """Independent review of a shipped standard package version that publishes definitions (command pkg_std_review)."""
    from .models import PackageReview
    s.check_fields(data, ['code', 'reason'], ['code', 'reason'])
    doc = shipped(s.text(data, 'code', 40))
    if not has_definitions(doc): s.fail('REVIEW_NOT_NEEDED', '워크플로·화면 정의가 없는 패키지는 검토 없이 설치합니다.', 409)
    row = PackageReview.objects.create(organization=actor.organization, digest=digest(doc), reviewer=actor, reason=s.text(data, 'reason', 500))
    s.record(actor, row, 'STANDARD_PACKAGE_REVIEWED', request_id, after=dict(code=doc['package_code'], version=doc['package_version'], digest=row.digest, reason=row.reason))
    return dict(id=str(row.id), code=doc['package_code'], version=doc['package_version']), 201


def overview(organization):
    return [{k: v for k, v in compare(organization, code).items() if k != 'rows'} for code in library()]


def install(actor, data, request_id):
    """Install or upgrade a standard package (command pkg_std_install)."""
    from .models import InstalledPackage
    s.check_fields(data, ['code', 'overwrite', 'dry_run', 'reason', 'expected_version'], ['code', 'reason', 'expected_version'])
    code = s.text(data, 'code', 40)
    reason = s.text(data, 'reason', 500)
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_INPUT', '검증만 실행 여부를 확인하십시오.')
    overwrite = data.get('overwrite', [])
    if not isinstance(overwrite, list) or not all(isinstance(ref, str) for ref in overwrite):
        s.fail('INVALID_INPUT', '덮어쓸 구성 요소는 "종류:키" 목록입니다.')
    doc = shipped(code)
    installed = InstalledPackage.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    view = compare(actor.organization, code)
    if type(data['expected_version']) is not int or (installed.row_version if installed else 0) != data['expected_version']:
        s.fail('VERSION_CONFLICT', '다른 사용자가 이 패키지를 먼저 설치했습니다. 새로 고친 뒤 다시 비교하십시오.', 409)
    if view['state'] == 'NEWER_INSTALLED':
        s.fail('PACKAGE_DOWNGRADE', f'설치된 버전({view["installed_version"]})이 제공 버전({view["shipped_version"]})보다 높아 낮출 수 없습니다.', 409)
    missing = [r for r in doc.get('requires', []) if not InstalledPackage.objects.filter(organization=actor.organization, code=r).exists()]
    if missing: s.fail('PACKAGE_REQUIRES', '먼저 설치해야 하는 표준 패키지: ' + ', '.join(missing), 409)
    status = {r['ref']: r['status'] for r in view['rows']}
    bad = [ref for ref in overwrite if status.get(ref) not in OVERRIDABLE]
    if bad: s.fail('INVALID_INPUT', '덮어쓰기는 로컬 변경·충돌 구성 요소에만 지정할 수 있습니다: ' + ', '.join(bad[:5]), 422)
    chosen = {r['ref'] for r in view['rows'] if r['status'] in APPLIED} | set(overwrite)
    manifest = dict(format=packages.FORMAT, version=packages.FORMAT_VERSION, packages=[code],
                    components=[item for item in doc['components'] if f'{item["kind"]}:{item["key"]}' in chosen])
    result, _ = packages.apply(actor, dict(manifest=manifest, dry_run=dry_run, reason=reason), request_id, review_digest=digest(doc))
    kept = [r['ref'] for r in view['rows'] if r['status'] in OVERRIDABLE and r['ref'] not in chosen]
    result.update(code=code, version=doc['package_version'], previous_version=view['installed_version'], kept=kept,
                  removed=[r['ref'] for r in view['rows'] if r['status'] == 'REMOVED'])
    if not result['applied']: return result, 200
    before = dict(version=installed.version) if installed else None
    if installed:
        installed.version, installed.baseline, installed.installed_by = doc['package_version'], doc['components'], actor
        installed.row_version += 1
        installed.save()
    else:
        installed = InstalledPackage.objects.create(organization=actor.organization, code=code, version=doc['package_version'],
                                                    baseline=doc['components'], installed_by=actor)
    s.record(actor, installed, 'STANDARD_PACKAGE_INSTALLED', request_id, before=before,
             after=dict(code=code, version=installed.version, counts=result['counts'], overwrite=sorted(overwrite), kept=kept, reason=reason))
    result['row_version'] = installed.row_version
    return result, 200
