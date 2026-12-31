"""HR synchronization (roadmap phase F, ADR-010): joiner / mover / leaver from an HR feed.

Record: {"employee_id", "status": ACTIVE|LEAVE|TERMINATED, "full_name", "email", "mobile_phone", "office_phone", "department_code", "username"}
(a feed made for one number may still send "phone": phone_numbers.sort decides which of the two it is, an empty one changes nothing)

- The raw employee id is never stored by this module: HRLink keeps an HMAC of it (``employee_key``).
  The first sync links an existing person whose profile employee_id or e-mail matches, otherwise a
  joiner gets a new account without password (invitation/SSO) and without roles.
- Mover: profile fields and department follow HR. Roles and groups never change from HR.
- Leaver (LEAVE/TERMINATED): account stopped, sessions rotated, user license assignments revoked.
  Open work does not block the leaver; it is reported as warnings so operators reassign it.
  The last active system administrator is never stopped (error for that record).
- Rehire: only accounts that HR itself stopped are reactivated by HR.
"""
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone
from django.utils.crypto import salted_hmac

from . import services as s
from .models import Department, HRLink, HRSyncRun, LicenseAssignment, Person, RoleGrant, Ticket, UserProfile

MAX_RECORDS = 1000
STATUSES = ('ACTIVE', 'LEAVE', 'TERMINATED')
FIELDS = {'employee_id', 'status', 'full_name', 'email', 'mobile_phone', 'office_phone', 'phone', 'department_code', 'username'}
CONTACTS = ('email', 'mobile_phone', 'office_phone')


def employee_key(org, employee_id):
    return salted_hmac('desk.hr_sync.employee', f'{org.id}:{employee_id}').hexdigest()


def authorize(p, op, target):
    if not s.has_permission(p, 'users.manage'): s.fail('FORBIDDEN', '사용자 관리 권한이 필요합니다.', 403)


def mutate(p, op, data, request_id, target):
    if op != 'hr_sync': s.fail('INVALID_OPERATION', '지원하지 않는 인사 연동 동작입니다.', 400)
    s.check_fields(data, ['records', 'dry_run', 'confirm_leavers', 'reason'], ['records', 'reason'])
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_INPUT', '검증만 실행 여부를 확인하십시오.')
    confirmed = data.get('confirm_leavers', False)
    if type(confirmed) is not bool: s.fail('INVALID_INPUT', '대량 퇴직 확인 여부를 확인하십시오.')
    run = sync(p, data['records'], dry_run, 'API', request_id, s.text(data, 'reason', 500), confirmed)
    return run_data(run), 200


def run_data(r):
    return {'id': str(r.id), 'source': r.source, 'dry_run': r.dry_run, 'counts': r.counts, 'errors': r.errors[:100], 'warnings': r.warnings[:100],
            'actor': r.actor.display_name, 'created_at': r.created_at.isoformat()}


def _clean(raw):
    if not isinstance(raw, dict): raise ValueError('레코드는 객체입니다.')
    if set(raw) - FIELDS: raise ValueError('지원하지 않는 항목: ' + ', '.join(sorted(set(raw) - FIELDS)))
    emp = raw.get('employee_id')
    if not isinstance(emp, (str, int)) or not str(emp).strip() or len(str(emp)) > 80: raise ValueError('employee_id가 필요합니다.')
    status = raw.get('status', 'ACTIVE')
    if status not in STATUSES: raise ValueError('status는 ACTIVE, LEAVE, TERMINATED입니다.')
    out = {'employee_id': str(emp).strip(), 'status': status}
    for key, limit in (('full_name', 200), ('email', 254), ('mobile_phone', 40), ('office_phone', 40), ('phone', 40), ('department_code', 40), ('username', 150)):
        if key in raw and raw[key] is not None:
            if not isinstance(raw[key], str) or len(raw[key]) > limit: raise ValueError(f'{key} 형식을 확인하십시오.')
            out[key] = raw[key].strip()
    from .phone_numbers import sort
    out = {**sort(out.pop('phone', '')), **out}  # a named field wins
    if out.get('email'):
        try: validate_email(out['email'])
        except ValidationError: raise ValueError('이메일 형식을 확인하십시오.')
    return out


def _match(org, rec):
    key = employee_key(org, rec['employee_id'])
    link = HRLink.objects.filter(organization=org, employee_key=key).select_related('person__user').first()
    if link: return key, link, link.person
    profiles = UserProfile.objects.filter(organization=org, employee_id=rec['employee_id'])
    if profiles.count() != 1 and rec.get('email'):
        profiles = UserProfile.objects.filter(organization=org, email__iexact=rec['email'])
    if profiles.count() > 1: raise ValueError('같은 사번 또는 이메일의 사용자가 여럿입니다. 수동으로 정리하십시오.')
    profile = profiles.select_related('person__user').first()
    person = profile.person if profile else None
    if person and HRLink.objects.filter(person=person).exists(): raise ValueError('이미 다른 사번과 연결된 사용자입니다.')
    return key, None, person


def _department(org, code):
    dep = Department.objects.filter(organization=org, code=code.upper(), active=True).first()
    if not dep: raise ValueError(f'활성 부서 코드 {code}를 찾을 수 없습니다.')
    return dep


def _open_work(person):
    from .models import RequestApproval, PurchaseRequisition
    notes = []
    if Ticket.objects.filter(assignee=person).exclude(status__in=['CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED']).exists(): notes.append('열린 배정 건')
    if RequestApproval.objects.filter(approver=person, status='PENDING').exists() or PurchaseRequisition.objects.filter(approver=person, status='PENDING').exists():
        notes.append('대기 중인 승인')
    return notes


def apply(p, rec, request_id, dry_run, counts, warnings):
    org, now = p.organization, timezone.now()
    key, link, person = _match(org, rec)
    dep = _department(org, rec['department_code']) if rec.get('department_code') else None
    label = f'사번 {rec["employee_id"][:4]}…' if len(rec['employee_id']) > 4 else '사번'
    if person is None:
        if rec['status'] != 'ACTIVE': counts['skipped'] += 1; return
        if not rec.get('full_name'): raise ValueError('신규 입사자는 full_name이 필요합니다.')
        username = rec.get('username') or (rec.get('email') or '').split('@')[0]
        User = get_user_model()
        try: User._meta.get_field('username').run_validators(username)
        except ValidationError: raise ValueError('로그인 ID를 만들 수 없습니다. username을 지정하십시오.')
        if not username or User.objects.filter(username=username).exists(): raise ValueError('로그인 ID가 비었거나 이미 사용 중입니다.')
        counts['created'] += 1
        if dry_run: return
        user = User.objects.create_user(username=username, password=None)
        person = Person.objects.create(organization=org, user=user, display_name=rec['full_name'], department=dep)
        UserProfile.objects.filter(person=person).update(**{k: rec[k] for k in CONTACTS if k in rec}, employee_id=rec['employee_id'])
        HRLink.objects.create(organization=org, employee_key=key, person=person, status='ACTIVE', synced_at=now)
        s.record(p, person, 'HR_JOINER', request_id, after={'department': dep.code if dep else None})
        return
    changes = {}
    profile = UserProfile.objects.filter(person=person).first()
    for field in ('full_name', *CONTACTS):
        if rec.get(field) is not None and profile and getattr(profile, field) != rec[field]: changes[field] = rec[field]
    if dep and person.department_id != dep.id: changes['department'] = dep.code
    leaving = rec['status'] != 'ACTIVE'
    hr_stopped = bool(link and link.deactivated_by_hr)
    if leaving and person.active:
        if RoleGrant.objects.filter(person=person, role='ORG_ADMIN').exists() and not RoleGrant.objects.filter(
                organization=org, role='ORG_ADMIN', person__active=True, person__user__is_active=True).exclude(person=person).exists():
            raise ValueError('마지막 활성 시스템 관리자는 인사 연동으로 중지할 수 없습니다.')
        if person.id == p.id: raise ValueError('연동 실행자 본인 계정은 중지할 수 없습니다.')
        open_work = _open_work(person)  # what the policy does not hand over
        from .policies import values
        place = values(org, 'person.leave')
        given = {'열린 배정 건': place['records'] == 'GROUP', '대기 중인 승인': place['approvals'] == 'HEAD'}
        open_work = [x for x in open_work if not given[x]]
        if open_work: warnings.append(f'{label}: 퇴직·휴직 처리됨, 재배정 필요 ({", ".join(open_work)})')
        changes['active'] = False
    elif not leaving and not person.active:
        if hr_stopped: changes['active'] = True
        else: warnings.append(f'{label}: 관리자가 중지한 계정이라 인사 연동으로 재활성화하지 않았습니다.')
    kind = 'leaver' if changes.get('active') is False else 'rehired' if changes.get('active') else 'updated' if changes else ('linked' if not link else 'unchanged')
    counts[kind] += 1
    if dry_run: return
    if link is None:
        link = HRLink.objects.create(organization=org, employee_key=key, person=person, status=rec['status'], synced_at=now)
        if profile and not profile.employee_id: UserProfile.objects.filter(person=person).update(employee_id=rec['employee_id'])
    if not changes:
        link.status, link.synced_at = rec['status'], now; link.save(update_fields=['status', 'synced_at']); return
    before = {'active': person.active, 'department': person.department.code if person.department_id else None}
    profile_updates = {k: v for k, v in changes.items() if k in ('full_name', *CONTACTS)}
    if profile_updates: UserProfile.objects.filter(person=person).update(**profile_updates)
    if 'department' in changes: person.department = dep
    revoked = 0
    if 'active' in changes:
        person.active = changes['active']
        person.session_epoch = uuid.uuid4()
        if not person.active:
            from .sam import revoke_row
            for row in LicenseAssignment.objects.select_for_update().filter(person=person, revoked_at__isnull=True):
                revoke_row(p, row, '인사 연동: 퇴직·휴직', request_id); revoked += 1
    s.bump(person)
    if changes.get('active') is False:
        from .handover import give
        done = give(p, person, 'AUTO' if place['records'] == 'GROUP' else None, 'AUTO' if place['approvals'] == 'HEAD' else None, '인사 연동: 퇴직·휴직', request_id)
        if done['left']: warnings.append(f'{label}: 넘겨받을 사람이 없어 남은 건: {", ".join(done["left"][:20])}')
    link.status, link.synced_at = rec['status'], now
    link.deactivated_by_hr = (not person.active) if 'active' in changes else link.deactivated_by_hr
    link.save(update_fields=['status', 'synced_at', 'deactivated_by_hr'])
    s.record(p, person, 'HR_LEAVER' if kind == 'leaver' else 'HR_REHIRED' if kind == 'rehired' else 'HR_MOVER', request_id, before=before,
             after={'fields': sorted(changes), 'active': person.active, 'licenses_revoked': revoked})


def _too_many(p, records):
    """A broken feed looks like everybody left: over the limit of the policy nothing is applied until a person confirms."""
    from .policies import value
    limit = value(p.organization, 'person.leave', 'stop_percent')
    if not limit: return
    leaving = set()
    for raw in records:
        try: rec = _clean(raw); person = _match(p.organization, rec)[2]
        except (ValueError, s.BusinessError): continue
        if rec['status'] != 'ACTIVE' and person and person.active: leaving.add(person.id)
    active = Person.objects.filter(organization=p.organization, active=True).count()
    if leaving and len(leaving) * 100 > active * limit:
        s.fail('TOO_MANY_LEAVERS', f'활성 계정 {active}개 가운데 {len(leaving)}개가 꺼집니다. 한도({limit}%)를 넘어 아무것도 적용하지 않았습니다. 자료를 확인한 뒤 대량 퇴직 확인을 선택해 다시 실행하십시오.', 409)


def sync(p, records, dry_run, source, request_id, reason, confirmed=False):
    if not isinstance(records, list) or not records: s.fail('INVALID_RECORDS', '인사 레코드 목록이 필요합니다.')
    if len(records) > MAX_RECORDS: s.fail('TOO_MANY_RECORDS', f'한 번에 최대 {MAX_RECORDS}건입니다.')
    if not dry_run and not confirmed: _too_many(p, records)
    from django.db import transaction
    counts = {k: 0 for k in ('created', 'linked', 'updated', 'leaver', 'rehired', 'unchanged', 'skipped', 'failed')}
    errors, warnings, seen = [], [], set()
    for index, raw in enumerate(records, 1):
        try:
            rec = _clean(raw)
            if rec['employee_id'] in seen: raise ValueError('같은 사번이 목록에 두 번 있습니다.')
            seen.add(rec['employee_id'])
            with transaction.atomic():
                apply(p, rec, request_id, dry_run, counts, warnings)
        except (ValueError, s.BusinessError) as exc:
            counts['failed'] += 1
            errors.append({'row': index, 'error': str(exc) if isinstance(exc, ValueError) else exc.message})
    run = HRSyncRun.objects.create(organization=p.organization, actor=p, source=source, dry_run=dry_run, counts=counts, errors=errors[:500], warnings=warnings[:500])
    s.record(p, run, 'HR_SYNC_RUN', request_id, after={'dry_run': dry_run, 'counts': counts, 'reason': reason})
    return run


def integration_sink(job, data, settings, actor):
    """Integration (webhook) target ``hr_sync``: the HR system posts employee records with run_as rights."""
    from .integrations.mapping import path, MISSING, MappingError
    if not s.has_permission(actor, 'users.manage'): raise MappingError('HR_FORBIDDEN')
    rows = path(data, settings.get('items_path', ''))
    if rows is MISSING: raise MappingError('MISSING_ITEMS')
    if not isinstance(rows, list): rows = [rows]
    if len(rows) > MAX_RECORDS: raise MappingError('ITEM_LIMIT')
    return sync(actor, rows, False, 'WEBHOOK', job.id, '인사 연동 수신').counts
