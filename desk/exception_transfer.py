"""Standard exceptions in a configuration package (C-52, ADR-101).

A value outside its range, or a setting that differs from the standard, leaves an environment together with the exception
that allows it: the manifest carries `exceptions` beside its components. The importing environment makes its own record of
each one, with the number, the scope, the end date, the documents and who approved it where (`origin`), and only then
applies the components. An environment that is not in the scope of an exception refuses the package.

What the manifest says about an approval cannot be proven here. Therefore the exceptions are part of the digest that a
reviewer approves, and a package that has any is never applied without another person's review.
"""
import re
import uuid
from datetime import date

from django.db.models import Q
from django.utils import timezone

from . import services as s, tenancy
from .models import ExceptionDocument, StandardException

COPIED = ('kind', 'grade', 'standards', 'standard_text', 'applied_text', 'reason', 'alternatives', 'risk', 'scope', 'environments', 'urgent', 'references', 'policy_key', 'policy_values', 'before_values', 'covers', 'extensions')
DOCUMENT = ('kind', 'name', 'version', 'place', 'address')
SUFFIX = {'development': 'D', 'staging': 'S', 'production': 'P', 'unspecified': 'U'}
MOST = 200


def exported(organization, rows):
    """What belongs to the exported components: exceptions of policy values in force and of deviations that are there."""
    from .standard_checks import present
    from .standard_exceptions import approvals, environment, in_force, overdue
    policies = {key for kind, key, _, _ in rows if kind == 'policy'}
    out = []
    with tenancy.everything():
        for row in StandardException.objects.filter(organization=organization, tenant__isnull=True, status__in=('APPROVED', 'APPLIED', 'EXTENDING')).select_related('created_by', 'responsible').prefetch_related('documents').order_by('number'):
            if overdue(row): continue
            if not (row.policy_key in policies and in_force(row) or row.covers and present(organization, row.covers)): continue
            source = row.origin or {}
            out.append(dict({k: getattr(row, k) for k in COPIED}, id=source.get('id') or str(row.id), number=source.get('number') or row.number, starts_on=row.starts_on.isoformat(), expires_on=row.expires_on.isoformat(),
                            source=source.get('source') or organization.name, environment=source.get('environment') or environment(), applicant=source.get('applicant') or row.created_by.display_name,
                            approvals=[dict(name=n, day=d, step=t) for n, d, t in approvals(row)], documents=[{k: getattr(d, k) for k in DOCUMENT} for d in sorted(row.documents.all(), key=lambda d: d.created_at)]))
    return out


def validate(manifest):
    """The exceptions of a manifest, checked like everything else that comes from outside."""
    from .standard_exceptions import DOCUMENTS, ENVIRONMENTS, GRADES, KINDS, TEXTS, standards
    rows = manifest.get('exceptions') or []
    wrong = lambda why: s.fail('INVALID_PACKAGE', f'표준 예외를 확인하십시오: {why}', 422)
    if not isinstance(rows, list) or len(rows) > MOST: wrong(f'{MOST}건 이하의 목록이어야 합니다.')
    known = {*COPIED, 'id', 'number', 'starts_on', 'expires_on', 'source', 'environment', 'applicant', 'approvals', 'documents'}
    for x in rows:
        if not isinstance(x, dict) or set(x) != known: wrong('항목이 다릅니다.')
        try: uuid.UUID(x['id']); ends = date.fromisoformat(x['expires_on']); starts = date.fromisoformat(x['starts_on'])
        except (ValueError, TypeError, AttributeError): wrong('번호나 날짜가 올바르지 않습니다.')
        if starts > ends or not isinstance(x['number'], str) or not re.fullmatch(r'EXC-[0-9A-Z-]{1,30}', x['number']): wrong('번호나 날짜가 올바르지 않습니다.')
        if x['kind'] not in KINDS or x['grade'] not in GRADES or x['environment'] not in ENVIRONMENTS or type(x['urgent']) is not bool or type(x['extensions']) is not int or not 0 <= x['extensions'] <= 1000: wrong(x['number'])
        if not isinstance(x['environments'], list) or any(e not in ENVIRONMENTS for e in x['environments']): wrong(x['number'])
        for name, limit in [*((k, v[1]) for k, v in TEXTS.items()), ('source', 200), ('applicant', 200)]:
            if not isinstance(x[name], str) or len(x[name]) > limit: wrong(f"{x['number']} {name}")
        if not isinstance(x['references'], str) or len(x['references']) > 200 or not isinstance(x['covers'], list) or any(not isinstance(c, str) or len(c) > 310 for c in x['covers']): wrong(x['number'])
        if not isinstance(x['standards'], list): wrong(x['number'])
        standards(x['standards'])
        if not isinstance(x['approvals'], list) or not x['approvals'] or any(not isinstance(a, dict) or set(a) != {'name', 'day', 'step'} or any(not isinstance(v, str) or len(v) > 200 for v in a.values()) for a in x['approvals']): wrong(f"{x['number']}의 승인 기록이 없습니다.")
        if not isinstance(x['documents'], list) or any(not isinstance(d, dict) or set(d) != set(DOCUMENT) or d['kind'] not in DOCUMENTS or any(not isinstance(v, str) or len(v) > 500 for v in d.values()) for d in x['documents']): wrong(f"{x['number']}의 근거 문서")
        if not isinstance(x['policy_key'], str) or x['policy_key'] and not isinstance(x['policy_values'], dict): wrong(x['number'])
        if x['policy_key']:
            from .policies import outside
            outside(x['policy_key'], x['policy_values'])
    return rows


def bring(actor, manifest, items, request_id):
    """Makes or renews this environment's record of the exceptions that the chosen components need."""
    from .standard_exceptions import ENVIRONMENTS, environment
    here, today, done = environment(), timezone.localdate(), []
    wanted = {i['key']: i['data'].get('values') for i in items if i['kind'] == 'policy'}
    for x in validate(manifest):
        if x['policy_key'] and not x['covers'] and wanted.get(x['policy_key']) != x['policy_values']: continue  # its component is left out
        if x['environments'] and here not in x['environments']:
            s.fail('EXCEPTION_ENVIRONMENT', f"표준 예외 {x['number']}의 적용 범위({', '.join(ENVIRONMENTS[e] for e in x['environments'])})에 이 환경({ENVIRONMENTS[here]})이 없어 받지 않습니다.", 422, dict(exception=x['number'], environment=here))
        if date.fromisoformat(x['expires_on']) < today: s.fail('EXCEPTION_EXPIRED', f"표준 예외 {x['number']}의 기한({x['expires_on']})이 지나 받지 않습니다.", 409, dict(exception=x['number']))
        done.append(_keep(actor, x, request_id))
    return done


def _number(x):
    """The number it has where it was approved. The local counter goes past it, so that it is never given again."""
    from .models import NumberCounter
    number = x['number']
    parts = re.fullmatch(r'EXC-(?:(\d{4})-)?(\d{1,10})', number)
    if StandardException.objects.filter(number=number).exists():
        number = base = f"{number}-{SUFFIX[x['environment']]}"
        n = 2
        while StandardException.objects.filter(number=number).exists(): number, n = f'{base}{n}', n + 1
    elif parts and int(parts[2]) < 2 ** 31:
        NumberCounter.objects.get_or_create(prefix='EXC', year=int(parts[1] or 0))
        NumberCounter.objects.filter(prefix='EXC', year=int(parts[1] or 0), last__lt=int(parts[2])).update(last=int(parts[2]))
    return number


def _keep(actor, x, request_id):
    from .standard_exceptions import _log
    organization = actor.organization
    with tenancy.everything():
        row = StandardException.objects.select_for_update().filter(Q(id=uuid.UUID(x['id'])) | Q(origin__id=x['id']), organization=organization).first()
        if row and row.status == 'CLOSED': s.fail('EXCEPTION_CLOSED', f'표준 예외 {row.number}은(는) 이 환경에서 이미 종료되었습니다. 새로 신청하십시오.', 409, dict(exception=row.number))
        if row and not row.origin: return row  # it was approved here
        origin = dict(id=x['id'], number=x['number'], environment=x['environment'], source=x['source'], applicant=x['applicant'], approvals=x['approvals'])
        values = dict({k: x[k] for k in COPIED}, starts_on=date.fromisoformat(x['starts_on']), expires_on=date.fromisoformat(x['expires_on']), origin=origin)
        if row and all(getattr(row, k) == v for k, v in values.items()): return row
        before = dict(expires_on=row.expires_on.isoformat(), extensions=row.extensions) if row else None
        if not row: row = StandardException(organization=organization, number=_number(x), status='APPROVED', created_by=actor, responsible=actor, submitted_at=timezone.now())
        elif row.status == 'EXPIRED': row.status = 'APPLIED'
        fresh = row._state.adding
        for k, v in values.items(): setattr(row, k, v)
        if fresh: row.save()
        else: s.bump(row)
        have = {(d.kind, d.name): d for d in row.documents.all()}
        for d in x['documents']:
            found = have.get((d['kind'], d['name']))
            if not found: ExceptionDocument.objects.create(organization=organization, exception=row, written_by=actor, **d)
            elif any(getattr(found, k) != d[k] for k in DOCUMENT):
                for k in DOCUMENT: setattr(found, k, d[k])
                found.written_by, found.checked_by, found.checked_at = actor, None, None
                s.bump(found)
    from .standard_exceptions import ENVIRONMENTS
    _log(actor, row, 'IMPORTED', request_id, before, dict(number=x['number'], environment=f"{ENVIRONMENTS[x['environment']]} {x['source']}", expires_on=x['expires_on'], extensions=x['extensions'],
                                                          approvals=[f"{a['step']} {a['name']} {a['day']}".strip() for a in x['approvals']]))
    return row
