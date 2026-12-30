"""Accounts, roles, groups, catalog items and configuration items of the integration test on an installation (ADR-100): `python manage.py setup_test_accounts`.

Adds what is missing and never removes or renames anything, so it may be run again. New accounts have no password: they
are entered through the account switcher until an administrator sets one. Development and staging only.

--start is what every start of an installation runs: only the role that the assets account needs, and the roles of the duties
that manager cannot do any more because somebody else was given their role (ADR-109). Each is given once: an administrator
who takes it away later is not overruled by the next start."""
import uuid

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from desk import account_switch, services as s
from desk.access_cache import clear
from desk.first_accounts import ADMIN, current
from desk.metadata import prop
from desk.models import Department, Group, GroupDepartment, Membership, Organization, Person, RoleGrant, SecurityEvent
from desk.security import evidence
from desk.standard_process import CAB, SECURITY

START = ('assets', 'CONFIGURATION_MANAGER')
DONE = 'TEST_ROLE_SET'
REASON = '통합테스트 계정 준비'
ACCOUNTS = {'user1': '요청자', 'user_auth1': '요청부서 승인자', 'worker1': '운영자1', 'worker2': '운영자2', 'worker3': '운영자3'}
MANAGER = {'PROBLEM': 'PROBLEM_MANAGER', 'RELEASE': 'RELEASE_MANAGER', 'KNOWLEDGE': 'KNOWLEDGE_REVIEWER'}  # duty -> its role; the scenarios have manager do them
ROLES = {'admin': ['ORG_ADMIN', 'SERVICE_MANAGER', 'POLICY_APPROVER'],
         'manager': ['SERVICE_MANAGER', 'AGENT', 'INTAKE', 'RESOURCE_READER', 'SOLUTION_OPERATOR', 'POLICY_APPROVER', *MANAGER.values()],
         'assets': ['ASSET_MANAGER', 'STOCK_MANAGER', 'RESOURCE_READER', 'CONFIGURATION_MANAGER'],
         'buyer': ['PROCUREMENT_MANAGER'], 'worker1': ['AGENT'], 'worker2': ['AGENT'], 'worker3': ['AGENT']}
DEPARTMENT = ('SR_REQUEST_DEPT', '요청부서', ['user1', 'user_auth1', 'employee'])


def groups(organization):
    """(codes to look for, the first one is given to a new group; values of a new group; members; managers)"""
    return [(['SR_INTAKE', 'SR_DEMO_INTAKE'], dict(name='서비스요청 접수그룹', description='서비스요청을 접수하고 처리하는 사람들'), ['manager', 'worker1', 'worker2', 'worker3'], ['manager']),
            ([prop(organization, 'change.cab_group')], CAB, ['manager', 'worker1', 'worker2'], []),
            (['SECURITY'], SECURITY, ['manager', 'worker3'], []),
            (['SR_DEPT_HEAD'], dict(name='요청부서장', description='요청부서의 서비스요청을 승인하는 사람'), ['user_auth1'], ['user_auth1']),
            (['SR_REQUESTERS'], dict(name='서비스요청 신청대상', description='서비스요청을 신청할 수 있는 사람들'), ['user1', 'employee'], [])]


class Command(BaseCommand):
    help = 'Prepare the accounts, roles, groups, catalog items and configuration items of the integration test; development and staging only.'

    def add_arguments(self, parser):
        parser.add_argument('--start', action='store_true', help='only the roles that the accounts assets and manager need, once; run at every start')

    @transaction.atomic
    def handle(self, *args, **options):
        if not account_switch.enabled():
            if options['start']: return
            raise CommandError('개발·검증 환경에서만, 운영 환경에서 건을 등록한 적이 없을 때만 쓸 수 있습니다(운영 콘솔의 [운영 환경 선택]). 바꾼 것이 없습니다.')
        self.admin = Person.objects.filter(user__username=current(ADMIN), rolegrant__role='ORG_ADMIN', active=True).select_related('organization').first()
        if not self.admin:
            if options['start']: return
            raise CommandError('시스템 관리자 역할의 admin 계정이 없습니다. 바꾼 것이 없습니다.')
        self.org = Organization.objects.select_for_update().get(id=self.admin.organization_id)
        self.lines = 0
        if options['start']: return self.start()
        people = self.people()
        self.departments(people)
        for username, keys in ROLES.items():
            if username in people: self.roles(people[username], keys)
        for given in groups(self.org): self.group(people, *given)
        clear()
        from desk.scenario_data import prepare
        prepare(self.admin, self.say, lambda text: self.stdout.write(f'주의: {text}'))
        self.stdout.write('통합테스트 계정, 역할, 그룹, 서비스 항목, 구성항목이 준비됐습니다.' if self.lines else '이미 모두 준비되어 있어 바꾼 것이 없습니다.')

    def start(self):
        username, role = START
        person = Person.objects.filter(organization=self.org, user__username=current(username)).first()
        if person and not self.given(person, role): self.roles(person, [role])
        from desk.duties import may
        manager = Person.objects.filter(organization=self.org, user__username=current('manager'), active=True, user__is_active=True, rolegrant__role='SERVICE_MANAGER').first()
        for duty, role in MANAGER.items():
            if manager and not may(manager, duty) and not self.given(manager, role):
                self.roles(manager, [role])
                clear()

    def given(self, person, role): return SecurityEvent.objects.filter(person=person, action=DONE, detail=role).exists()

    def say(self, text):
        self.lines += 1
        self.stdout.write(text)

    def record(self, obj, action, before=None, after=None): s.record(self.admin, obj, action, uuid.uuid4(), before, {**(after or {}), 'reason': REASON})

    def people(self):
        found = {}
        for username in {**dict.fromkeys(ROLES), 'employee': None, **ACCOUNTS}:
            user = get_user_model().objects.filter(username=current(username)).first()
            person = Person.objects.filter(user=user, organization=self.org).select_related('user').first() if user else None
            if user and not person: raise CommandError(f'{username} 계정이 다른 조직에 있습니다. 바꾼 것이 없습니다.')
            if not user:
                if username not in ACCOUNTS: self.stdout.write(f'주의: {username} 계정이 없어 건너뜁니다.'); continue
                user = get_user_model().objects.create_user(username=username, password=None)
                person = Person.objects.create(organization=self.org, user=user, display_name=ACCOUNTS[username])
                self.record(person, 'USER_CREATED', after={'username': username})
                self.say(f'계정 만듦: {username} ({ACCOUNTS[username]}), 비밀번호 없음')
            elif not person.active or not user.is_active:
                self.stdout.write(f'주의: {username} 계정이 중지되어 있어 건너뜁니다.'); continue
            found[username] = person
        return found

    def changed(self, person):
        person.session_epoch = uuid.uuid4()
        s.bump(person)

    def departments(self, people):
        code, name, usernames = DEPARTMENT
        self.department = Department.objects.filter(organization=self.org, code=code).first() or Department.objects.filter(organization=self.org, name=name).first()
        if not self.department:
            self.department = Department.objects.create(organization=self.org, code=code, name=name)
            self.record(self.department, 'DEPARTMENT_DEFINED', after={'code': code, 'name': name})
            self.say(f'부서 만듦: {name}')
        for username in usernames:
            person = people.get(username)
            if not person or person.department_id == self.department.id: continue
            if person.department_id: self.stdout.write(f'주의: {username}은 이미 "{person.department.name}" 부서에 있어 그대로 둡니다.'); continue
            person.department = self.department
            self.changed(person)
            self.record(person, 'USER_PROFILE_CHANGED', after={'department': name})
            self.say(f'부서 지정: {username} → {name}')

    def roles(self, person, keys):
        from desk.templatetags.desk_tags import role_label
        before = set(RoleGrant.objects.filter(person=person).values_list('role', flat=True))
        missing = [key for key in keys if key not in before]
        for key in missing: RoleGrant.objects.create(organization=self.org, person=person, role=key)
        if missing:
            self.changed(person)
            self.record(person, 'ROLES_CHANGED', {'roles': sorted(before)}, {'roles': sorted(before | set(missing))})
            self.say(f'역할 추가: {person.user.username} → ' + ', '.join(role_label(key) for key in missing))
        once = [START[1]] if person.user.username == current(START[0]) else list(MANAGER.values()) if person.user.username == current('manager') else []
        for key in once:
            if key in keys and not self.given(person, key): evidence(DONE, person, detail=key)

    def group(self, people, codes, values, members, managers):
        live = Group.objects.filter(organization=self.org, deleted_at__isnull=True)
        group = next((x for x in (live.filter(code=code).first() for code in codes) if x), None) or live.filter(name=values['name']).first()
        if not group:
            group = Group.objects.create(organization=self.org, code=codes[0], **values)
            self.record(group, 'GROUP_DEFINED', after={'code': group.code, 'name': group.name})
            self.say(f'그룹 만듦: {group.name}')
        if not group.active: self.stdout.write(f'주의: "{group.name}" 그룹이 사용 안 함이어서 건너뜁니다.'); return
        if values.get('security') and not group.security:
            group.security = True
            self.record(group, 'GROUP_SECURITY_SET'); s.bump(group)
            self.say(f'보안 그룹으로 지정: {group.name}')
        for username in members:
            person = people.get(username)
            if not person: continue
            row, made = Membership.objects.get_or_create(organization=self.org, group=group, person=person)
            lead = username in managers and not row.manager
            if lead: row.manager = True; row.save(update_fields=['manager'])
            if not made and not lead: continue
            self.changed(person); s.bump(group)
            self.record(group, 'MEMBERSHIP_CHANGED', after={'person_id': str(person.id), 'active': True, 'manager': bool(row.manager)})
            self.say(f'그룹 구성원: {group.name} ← {username}' + (' (그룹 관리자)' if row.manager else ''))
        if group.code == 'SR_DEPT_HEAD' or group.name == '요청부서장':
            if GroupDepartment.objects.get_or_create(organization=self.org, group=group, department=self.department)[1]: self.say(f'승인 그룹 연결: {self.department.name} ← {group.name}')
