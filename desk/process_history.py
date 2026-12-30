"""Records in every stage, spread over the last four months, for the installation of desk/process_records.py (ADR-105).

process_records takes a few records of every process to their end on the day it runs. Lists, dashboards, SLA evaluations and
statistics need more than that: records that wait in each stage, different people, groups and priorities, targets kept, nearly
missed and missed, records that lead to one another, and lists of several pages. They are registered through the same business
commands, in the order in which it would have happened, with the clock of this process set back: the time of the installation
and of its other processes stays as it is. What a record waits for is computed from the SLA targets of the installation.
"""
import time
from datetime import timedelta

from django.utils import timezone

from . import services as s
from .business_time import add_business_microseconds, business_microseconds
from .models import Asset, ChangeRequest, Group, KnowledgeArticle, Problem, Release, SLAInstance, SLAPolicy, SlaContract, SlaEvaluation, SlaKpiDefinition, SlaServiceNode, Ticket, TicketResource

MINUTE_US = 60_000_000


class Clock:
    """timezone.now() of this process while the block runs: a moment that was set, going on from there, and never later than the real time."""
    def __enter__(self): self.real, self.behind, timezone.now = timezone.now, timedelta(0), self.now; return self
    def __exit__(self, *_): timezone.now = self.real
    def now(self): return self.real() - self.behind
    def set(self, moment): self.behind = max(timedelta(0), self.real() - moment)
    def on(self, moment):
        """Later, never back: a record cannot be handled before what was done last. A moment that comes within seconds is waited for."""
        ahead = (moment - self.real()).total_seconds()
        if 0 < ahead < 10: time.sleep(ahead)
        if moment > self.now(): self.set(moment)


# title of the symptom, impact, urgency, cause
SYMPTOMS = [('화면 응답 지연', 2, 2, 'DB 조회 문장이 색인을 쓰지 않았습니다.'), ('첨부 파일 내려받기 오류', 3, 2, '저장 공간의 권한 설정이 바뀌어 있었습니다.'), ('세션 끊김', 2, 2, '세션 유지 시간이 짧게 설정되어 있었습니다.'),
            ('검색 결과 누락', 3, 3, '색인 작업이 중간에 멈춰 있었습니다.'), ('야간 배치 실패', 2, 1, '이전 작업이 끝나기 전에 다음 작업이 시작됐습니다.'), ('인쇄 화면 깨짐', 3, 3, '글꼴 파일이 빠져 있었습니다.'),
            ('서비스 전체 중단', 1, 1, 'WAS 메모리가 부족해 프로세스가 멈췄습니다.'), ('권한 오류 메시지 표시', 1, 2, '조직 개편 뒤 권한이 갱신되지 않았습니다.'), ('엑셀 저장 실패', 3, 3, '한 번에 내려받는 행 수 제한을 넘었습니다.'),
            ('모바일 접속 오류', 1, 3, '인증서 갱신이 일부 서버에 빠졌습니다.'), ('메뉴 표시 오류', 3, 3, '화면 캐시가 남아 있었습니다.'), ('외부 연계 수신 지연', 2, 1, '연계 서버의 연결 수가 부족했습니다.')]
SERVICES = ['ERP', '그룹웨어', '홈페이지', '포털']
# what is left open: stage, share of the resolution target that is used up now, title
OPEN_INCIDENTS = [('NEW', .02, 'ERP', '결산 화면 숫자 표시 오류', 3, 2), ('NEW', .05, '포털', '공지 팝업이 닫히지 않음', 3, 3), ('NEW', .3, '홈페이지', '문의 게시판 등록 지연', 2, 2),
                  ('IN_PROGRESS', .2, '그룹웨어', '전자결재 알림 지연', 2, 1), ('IN_PROGRESS', .4, 'ERP', '급여 명세서 조회 오류', 3, 2), ('IN_PROGRESS', .9, '홈페이지', '이미지 업로드 실패', 1, 2),
                  ('IN_PROGRESS', .9, '포털', '일정 동기화 누락', 3, 2), ('IN_PROGRESS', 1.5, 'ERP', '재고 수량 불일치', 1, 2), ('IN_PROGRESS', 1.3, '그룹웨어', '메일 발송 대기 증가', 3, 2),
                  ('PENDING', .5, 'ERP', '외부 업체 확인이 필요한 연계 오류', 2, 2), ('PENDING', .3, '포털', '재현이 되지 않는 로그인 오류', 3, 3), ('RESOLVED', .6, '홈페이지', '회원 가입 메일 미수신', 3, 2),
                  ('RESOLVED', .7, '그룹웨어', '주소록 사진 표시 오류', 3, 3), ('CANCELLED', .1, '포털', '사용자 착오로 등록한 접속 오류', 3, 3)]
# catalog item, title, values
WISHES = [('REQ-001', 'ERP 재무 조회 권한 신청', {'target': 'ERP', 'right': '재무제표 조회'}), ('REQ-001', '그룹웨어 부서함 권한 신청', {'target': '그룹웨어', 'right': '부서 문서함'}), ('REQ-004', '협력사 접속 허용 신청', {'source': '협력사 VPN', 'dest': '개발 서버'}),
          ('REQ-004', '회의실 무선망 접속 신청', {'source': '회의실', 'dest': '업무망'}), ('REQ-005', '한글 뷰어 설치', {'software': 'Hancom Office 2024'}), ('REQ-005', '백신 재설치', {'software': 'V3 Endpoint Security'}),
          ('REQ-006', '화상회의 사용 방법 문의', {}), ('REQ-006', '보안 메일 열람 문의', {})]
TEAMS = ['영업1팀', '영업2팀', '회계팀', '인사팀']  # who the request is for
OPEN_REQUESTS = [('PENDING_APPROVAL', 0.1), ('PENDING_APPROVAL', 1), ('PENDING_APPROVAL', 3), ('APPROVED', 0.2), ('APPROVED', 1), ('IN_PROGRESS', 0.3), ('IN_PROGRESS', 1), ('IN_PROGRESS', 4), ('PENDING', 2), ('FULFILLED', 1), ('FULFILLED', 2), ('REJECTED', 6), ('CANCELLED', 5)]
# stage, days since it was registered, title
OPEN_PROBLEMS = [('NEW', 1, '반복되는 화면 응답 지연'), ('NEW', 3, '인증서 만료 관리 누락'), ('ANALYSIS', 5, '야간 배치 겹침'), ('ANALYSIS', 9, '색인 작업 중단'), ('ANALYSIS', 20, 'WAS 메모리 증가'), ('KNOWN_ERROR', 14, '모바일 세션 유지 오류'),
                 ('KNOWN_ERROR', 30, '연계 서버 연결 부족'), ('RESOLVED', 6, '글꼴 파일 누락'), ('CLOSING', 40, '권한 갱신 누락')]
# stage, days since it was registered, title, service, impact, likelihood, CI, outcome
MORE_CHANGES = [('CLOSED', 100, 'ERP 색인 재구성', 'ERP', 2, 1, 'CI-DB-001', 'SUCCESSFUL'), ('CLOSED', 85, '그룹웨어 세션 시간 변경', '그룹웨어', 1, 1, 'CI-MW-002', 'SUCCESSFUL'), ('CLOSED', 70, '홈페이지 인증서 교체', '홈페이지', 2, 1, 'CI-MW-003', 'SUCCESSFUL'),
                ('CLOSED', 55, '포털 캐시 설정 변경', '포털', 1, 2, 'CI-MW-004', 'FAILED'), ('CLOSED', 40, 'ERP 배치 시간 조정', 'ERP', 1, 1, 'CI-APP-001', 'SUCCESSFUL'), ('CLOSED', 28, '그룹웨어 저장 공간 확장', '그룹웨어', 2, 1, 'CI-SRV-004', 'PARTIAL'),
                ('DRAFT', 1, '홈페이지 접속 기록 보관 기간 변경', '홈페이지', 1, 1, 'CI-SRV-005', None), ('DRAFT', 2, 'ERP 연계 연결 수 확대', 'ERP', 2, 1, 'CI-APP-001', None), ('ASSESSMENT', 3, '포털 DB 버전 올림', '포털', 2, 2, 'CI-DB-004', None),
                ('ASSESSMENT', 6, '그룹웨어 WAS 이중화', '그룹웨어', 2, 1, 'CI-SRV-003', None), ('APPROVAL', 4, 'ERP DB 보안 패치', 'ERP', 2, 2, 'CI-SRV-002', None), ('APPROVAL', 7, '홈페이지 WAF 정책 적용', '홈페이지', 1, 2, 'CI-APP-003', None),
                ('SCHEDULED', 8, '포털 WAS 재배치', '포털', 1, 1, 'CI-SRV-007', None), ('SCHEDULED', 9, '그룹웨어 메일 서버 교체', '그룹웨어', 2, 1, 'CI-APP-002', None), ('IMPLEMENTING', 5, 'ERP 접속 기록 분석 도구 적용', 'ERP', 1, 1, 'CI-MW-001', None),
                ('REVIEW', 10, '홈페이지 압축 전송 적용', '홈페이지', 1, 1, 'CI-SRV-006', 'SUCCESSFUL'), ('CANCELLED', 15, '포털 통계 서버 이전', '포털', 1, 1, 'CI-SRV-008', None)]
MORE_RELEASES = [('PLANNING', 'ERP 2월 정기 배포', 'ERP', 'CI-APP-001'), ('PLANNING', '그룹웨어 모바일 개선', '그룹웨어', 'CI-APP-002'), ('BUILD', '홈페이지 개편 2차', '홈페이지', 'CI-APP-003'), ('BUILD', '포털 첫 화면 개선', '포털', 'CI-APP-004')]
MORE_KNOWLEDGE = [('DRAFT', '무선망 접속 방법', 'HOWTO'), ('DRAFT', '배치 실패 재처리 절차', 'GUIDE'), ('REVIEW', '보안 메일 여는 방법', 'HOWTO'), ('REVIEW', '세션이 끊길 때 확인할 것', 'FAQ'), ('PUBLISHED', '화상회의 사용 방법', 'HOWTO'), ('PUBLISHED', '인증서 교체 절차', 'GUIDE')]
RATINGS = ['5', '4', '5', '3', '4', '5', '2']


class History:
    """What is added to the records of a Loader."""
    def __init__(self, loader):
        self.l, self.org, self.people = loader, loader.org, loader.people
        self.requesters = [name for name in ('user1', 'employee', 'assets', 'buyer') if name in self.people]
        self.teams = [g for g in Group.objects.filter(organization=self.org, name__in=['인프라 운영', '응용 운영'], active=True, deleted_at__isnull=True).order_by('name')] or [loader.team]
        self.workers = {g.id: [name for name in ('worker1', 'worker2', 'worker3', 'manager') if name in self.people and g.membership_set.filter(person=self.people[name]).exists()] for g in self.teams}

    def run(self):
        with Clock() as self.clock:
            for part in (self.incidents, self.requests, self.problems, self.changes, self.releases, self.knowledge, self.assets, self.contract): part()

    # --- time -------------------------------------------------------------------------------------------------------------
    def start(self, days, n=0, open_key=None):
        """A working day that many days ago, during office hours; for a record that stays open not before the workflow of today."""
        moment = timezone.localtime(self.clock.real() - timedelta(days=days)).replace(hour=9 + n % 8, minute=n * 7 % 60, second=n * 13 % 60, microsecond=0)
        while moment.weekday() > 4: moment -= timedelta(days=1)
        self.clock.set(self.current(open_key, moment) if open_key else moment)

    def current(self, key, moment):
        """That moment, or the publication of the workflow when that is later: a record from before it keeps the rules of before,
        and what is left open here should have the stages and buttons of today."""
        from .stage_actions import CODES, workflow
        version = workflow(self.org, key) if key in CODES else None
        return max(moment, version.created_at + timedelta(seconds=1)) if version else moment

    def used(self, priority, share):
        """The moment at which a record of this priority has to be registered so that this share of its target is used up now."""
        now = self.clock.real()
        policy = SLAPolicy.objects.filter(organization=self.org, tenant__isnull=True, priority=priority).select_related('calendar').order_by('-version').first()
        if not policy: return now - timedelta(hours=8 * share)
        calendar = {k: getattr(policy.calendar, k) for k in ('timezone', 'weekdays', 'starts_at', 'ends_at', 'holidays')}
        moment, wanted = now, policy.resolution_minutes * MINUTE_US * share
        for _ in range(24 * 60):
            if business_microseconds(moment, now, calendar) >= wanted: break
            moment -= timedelta(minutes=30)
        return moment

    def spent(self, ticket, share, response=False):
        """The moment at which this share of the target of a registered incident is used up."""
        sla = SLAInstance.objects.filter(ticket=ticket).first()
        if not sla: return ticket.created_at + timedelta(hours=8 * share)
        minutes = sla.snapshot['response_minutes' if response else 'resolution_minutes']
        return add_business_microseconds(ticket.created_at, int(minutes * MINUTE_US * share), sla.snapshot['calendar'])

    # --- one record -------------------------------------------------------------------------------------------------------
    def crew(self, n):
        team = self.teams[n % len(self.teams)]
        names = self.workers[team.id] or ['manager']
        name = names[n // len(self.teams) % len(names)]
        return name, {'group_id': str(team.id), 'assignee_id': str(self.people[name].id)}

    def go(self, key, ident, model, until, order, values, at=None, between=None):
        """Stage by stage; `at(row)` says when the next step is taken (an hour later when it says nothing)."""
        for _ in range(24):
            row = model.objects.get(id=ident)
            if row.status in until: return row
            self.clock.on((at and at(row)) or timezone.now() + timedelta(hours=1))
            from .process_records import Stuck
            try: moved = self.l.step(key, ident, order, values)
            except Stuck:
                if not (between and between(row)): raise
                continue
            if not moved and not (between and between(row)): break
        raise Stuck(f'{model.objects.get(id=ident).status} 단계에서 더 진행할 단추가 없습니다.')

    def press(self, key, ident, action, values):
        """One named button, by the first person who has it."""
        from .process_records import COMMANDS, Stuck
        for who in self.l.everyone:
            page = self.l.page(who, key, ident)
            for button in (page and (page['stage_buttons'] or page['actions'])) or ():
                if button['action'] == action and not button['blocked']:
                    return self.l.call(who, COMMANDS[key][button['field'] == 'decision'], {**self.l.fill(button['inputs'], values), button['field']: action, 'expected_version': page['version']}, ident)
        raise Stuck(f'{action} 단추가 없습니다.')

    def say(self, ticket, who, body, visibility='PUBLIC'):
        ticket.refresh_from_db()
        self.l.call(who, 'comment' if ticket.type == 'INCIDENT' else 'req_comment', {'body': body, 'visibility': visibility, 'expected_version': ticket.row_version}, ticket.id)

    def on_ci(self, ticket, number):
        """The configuration item the incident is about."""
        from .models import ConfigurationItem
        ci = ConfigurationItem.objects.filter(organization=self.org, ci_no=number).first()
        ticket.refresh_from_db()
        if ci and not TicketResource.objects.filter(ticket=ticket, ci=ci).exists():
            self.l.call('manager', 'attach', {'resource_type': 'CI', 'resource_id': str(ci.id), 'expected_version': ticket.row_version}, ticket.id)

    def there(self, kind): return lambda r: Ticket.objects.filter(organization=self.org, type=kind, title=r[0]).exists()

    # --- incidents --------------------------------------------------------------------------------------------------------
    def incident(self, n, title, service, impact, urgency, cause, until, share):
        from .process_records import SERVICE_CI
        worker, crew = self.crew(n)
        values = self.l.wanted(title=title, description=f'{service}에서 "{title}" 현상이 계속됩니다. 확인을 부탁드립니다.', service=SERVICE_CI[service], impact=impact, urgency=urgency, root_cause=cause, cause=cause,
                               resolution=f'{cause} 바로잡은 뒤 정상 동작을 확인했습니다.', hold_reason='VENDOR' if n % 2 else 'REQUESTER', resume_on=(timezone.localdate(self.clock.real()) + timedelta(days=3)).isoformat(), **crew)
        ident = self.l.create(self.requesters[n % len(self.requesters)], 'INCIDENT', 'create', values, {'impact': impact, 'urgency': urgency})
        ticket = Ticket.objects.get(id=ident)
        if until == 'CANCELLED': self.clock.on(timezone.now() + timedelta(minutes=20)); self.press('INCIDENT', ident, 'CANCEL', values); return ticket
        at = lambda row: {'NEW': self.spent(ticket, .5 if share <= 1.2 else 1.1, True), 'IN_PROGRESS': self.spent(ticket, share), 'RESOLVED': timezone.now() + timedelta(hours=20)}.get(row.status)
        order = [worker, *self.l.everyone]
        if until == 'NEW': return ticket
        self.go('INCIDENT', ident, Ticket, ('IN_PROGRESS',), order, values, at)
        if n % 3 == 0: self.on_ci(ticket, f'CI-APP-{SERVICES.index(service) + 1:03}')
        if n % 4 == 0: self.say(ticket, worker, '접수했습니다. 원인을 확인하고 있습니다.')
        if until == 'PENDING': self.clock.on(timezone.now() + timedelta(minutes=30)); self.press('INCIDENT', ident, 'WAIT', values)
        elif until != 'IN_PROGRESS':
            problem = self.problem_of(ticket, crew) if until == 'CLOSED' and n % 6 == 1 else None
            self.go('INCIDENT', ident, Ticket, (until, 'CLOSED'), order, values, at)  # a workflow may end a resolved incident at once
            if problem: self.go('PROBLEM', problem.id, Problem, ('CLOSED',), order, values, lambda row: timezone.now() + timedelta(days=3 if row.status == 'ANALYSIS' else 1))
        return ticket

    def problem_of(self, ticket, crew):
        """The problem that looks for the cause of an incident, made while the incident is handled."""
        ticket.refresh_from_db()
        title = f'{ticket.title} 원인 분석'
        self.l.call('manager', 'itsm_transfer', {'object': 'INCIDENT', 'to': 'PROBLEM', 'title': title, 'group_id': crew['group_id'], 'reason': '같은 장애가 다시 나지 않도록 원인을 찾습니다.', 'expected_version': ticket.row_version}, ticket.id)
        return Problem.objects.get(organization=self.org, title=title)

    def incidents(self):
        rows = [(f'{service} {symptom}', symptom, service, impact, urgency, cause) for symptom, impact, urgency, cause in SYMPTOMS for service in SERVICES]

        def past(row):
            n = rows.index(row)
            title, _, service, impact, urgency, cause = row
            self.start(118 - n * 2.2, n)
            self.incident(n, title, service, impact, urgency, cause, 'CLOSED', 1.4 if n % 8 == 5 else .95 if n % 8 == 2 else .3 + n % 5 / 10)

        def now(row):
            from .itsm_rules import priority
            title, until, share, service, impact, urgency = row
            moment = self.used(priority(self.org, 'INCIDENT', impact, urgency), share)
            self.clock.set(moment if share >= .8 else self.current('INCIDENT', moment))  # nearly missed and missed targets need the time that has passed
            self.incident(names.index(title), title, service, impact, urgency, '설정 값이 잘못 적용되어 있었습니다.', until, share * .8 if until == 'RESOLVED' else share)
        self.l.each('지난 장애(넉 달, 8건은 문제로 이어짐)', rows, self.there('INCIDENT'), past)
        names = [f'{r[2]} {r[3]}' for r in OPEN_INCIDENTS]
        self.l.each('진행 중인 장애(단계별, SLA 여유·임박·초과)', [(name, r[0], r[1], r[2], r[4], r[5]) for name, r in zip(names, OPEN_INCIDENTS)], self.there('INCIDENT'), now)

    # --- service requests -------------------------------------------------------------------------------------------------
    def requests(self):
        done = [(f'{title} ({team})', 'CLOSED', 110 - n * 3.2, code, values) for n, (code, title, values, team) in enumerate((*w, t) for t in TEAMS for w in WISHES)]
        approved = [w for w in WISHES if w[0] != 'REQ-006']
        still = [(f'{approved[n % len(approved)][1]} (구매팀 {n + 1})', until, days, approved[n % len(approved)][0], approved[n % len(approved)][2]) for n, (until, days) in enumerate(OPEN_REQUESTS)]

        def make(rows, row):
            from .models import CatalogVersion
            from .process_records import Stuck
            n, (title, until, days, code, answers) = rows.index(row), row
            if days < 1: self.clock.set(self.current('SERVICE_REQUEST', self.clock.real() - timedelta(days=days)))
            else: self.start(days, n, None if until == 'CLOSED' else 'SERVICE_REQUEST')
            version = CatalogVersion.objects.filter(organization=self.org, item__code=code).order_by('-version').first()
            if not version: raise Stuck(f'서비스 카탈로그 {code} 항목이 없습니다.')
            worker, crew = self.crew(n)
            who = 'employee' if n % 2 and 'employee' in self.people else 'user1'
            ident = s.identifier(self.l.call(who, 'req_create', {'catalog_version_id': str(version.id), 'values': {'title': title, **answers}})['id'])
            values = self.l.wanted(reason='처리했습니다.', resolution='신청한 대로 처리했습니다.', satisfaction=RATINGS[n % len(RATINGS)], rating=RATINGS[n % len(RATINGS)], comment='확인했습니다.', hold_reason='REQUESTER',
                                   resume_on=(timezone.localdate(self.clock.real()) + timedelta(days=2)).isoformat(), **crew)
            pace = lambda row: timezone.now() + (timedelta(minutes=20) if days < 1 else timedelta(hours={'PENDING_APPROVAL': 3, 'APPROVED': 2, 'IN_PROGRESS': 60 if n % 7 == 6 else 5}.get(row.status, 4)))
            before = {'PENDING': 'IN_PROGRESS', 'REJECTED': 'PENDING_APPROVAL', 'CANCELLED': 'PENDING_APPROVAL'}.get(until, until)
            row = self.go('SERVICE_REQUEST', ident, Ticket, (before,), ['user_auth1', worker, *self.l.everyone], values, pace)
            if n % 5 == 0 and before != 'PENDING_APPROVAL' and until != 'CLOSED': self.say(row, worker, '신청 내용을 확인했습니다. 순서대로 처리하겠습니다.')
            if before != until: self.clock.on(timezone.now() + timedelta(minutes=40)); self.press('SERVICE_REQUEST', ident, {'PENDING': 'WAIT', 'REJECTED': 'REJECT', 'CANCELLED': 'CANCEL'}[until], values)
        self.l.each('지난 서비스 요청(넉 달)', done, self.there('SERVICE_REQUEST'), lambda r: make(done, r))
        self.l.each('진행 중인 서비스 요청(단계별)', still, self.there('SERVICE_REQUEST'), lambda r: make(still, r))

    # --- problems, and the change that solves one -------------------------------------------------------------------------
    def problems(self):
        from .process_records import SERVICE_CI
        there = lambda r: Problem.objects.filter(organization=self.org, title=r[0]).exists()
        def make(row):
            title, until, days = row
            n = [r[2] for r in OPEN_PROBLEMS].index(title)
            self.start(days, n, 'PROBLEM')
            worker, crew = self.crew(n)
            values = self.l.wanted(title=title, description=f'{title} 현상이 여러 번 보고되어 원인을 분석합니다.', service=SERVICE_CI[SERVICES[n % len(SERVICES)]], priority=2 + n % 3, impact=1 + n % 3, urgency=2,
                                   target_date=(timezone.localdate(self.clock.real()) + timedelta(days=(-2 if n % 4 == 3 else 10))).isoformat(), **crew)
            self.go('PROBLEM', self.l.create('manager', 'PROBLEM', 'prb_create', values), Problem, (until, 'RESOLVED', 'CLOSED') if until in ('RESOLVED', 'CLOSING') else (until,), [worker, *self.l.everyone], values, lambda row: timezone.now() + timedelta(hours=6))
        self.l.each('진행 중인 문제(단계별)', [(r[2], r[0], r[1]) for r in OPEN_PROBLEMS], there, make)

        def solve(row):
            """A known error whose solution is a change that is being worked on."""
            title, source = row
            problem = Problem.objects.filter(organization=self.org, title=source).first()
            from .process_records import Stuck
            if not problem: raise Stuck(f'"{source}" 문제가 없습니다.')
            self.clock.set(problem.updated_at + timedelta(days=1))
            self.l.call('manager', 'itsm_transfer', {'object': 'PROBLEM', 'to': 'CHANGE', 'title': title, 'change_type': 'NORMAL', 'group_id': str(problem.group_id), 'reason': '원인을 없애려면 설정을 바꿔야 합니다.', 'expected_version': problem.row_version}, problem.id)
        self.l.each('문제에서 만든 변경', [(f'{r[2]} 해결 작업', r[2]) for r in OPEN_PROBLEMS if r[0] == 'KNOWN_ERROR'], lambda r: ChangeRequest.objects.filter(organization=self.org, title=r[0]).exists(), solve)

    # --- changes and releases ---------------------------------------------------------------------------------------------
    def change(self, title, service, impact, likelihood, ci, until, days, outcome, n):
        from .process_records import SERVICE_CI
        self.start(days, n, None if until == 'CLOSED' else 'CHANGE')
        worker, crew = self.crew(n)
        begin = (timezone.localtime(self.clock.real()) + timedelta(days=5 + n % 7)).replace(hour=21, minute=0, second=0, microsecond=0) if until in ('DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED') else timezone.now() + timedelta(days=2)
        if until in ('IMPLEMENTING', 'REVIEW'): begin = min(begin, self.clock.real() + timedelta(seconds=6))  # it has begun by now
        values = self.l.wanted(title=title, description=f'{title} 작업을 요청합니다.', service=SERVICE_CI[service], impact=impact, likelihood=likelihood, type='NORMAL', desired_date=timezone.localdate(begin).isoformat(),
                               request_class='CONFIG', ci_ids=[str(self.l.ci(ci).id)], planned_start=begin.isoformat(), planned_end=(begin + timedelta(hours=3)).isoformat(), decide_by=(begin + timedelta(hours=2)).isoformat(),
                               outcome=outcome or 'SUCCESSFUL', backout_performed=outcome == 'FAILED', actual_start=begin.isoformat(), **crew,
                               **({'outcome_notes': '적용 뒤 오류가 있어 되돌렸습니다.', 'review_notes': '시험 범위를 넓혀 다시 합니다.', 'review_result': 'POOR'} if outcome == 'FAILED' else {}))
        ident = self.l.create('manager', 'CHANGE', 'chg_create', values)

        def between(row):
            if row.status == 'SCHEDULED' and row.planned_start and row.planned_start > timezone.now(): self.clock.on(row.planned_start + timedelta(seconds=1)); return True
            return self.l.do_work(row, title)

        def at(row): return row.planned_start + timedelta(seconds=1) if row.status == 'SCHEDULED' and row.planned_start else timezone.now() + timedelta(hours=2 if row.status != 'IMPLEMENTING' else 1)
        self.go('CHANGE', ident, ChangeRequest, ({'CANCELLED': 'ASSESSMENT', 'IMPLEMENTING': 'SCHEDULED'}.get(until, until),), [worker, *self.l.everyone], values, at, between)
        if until == 'IMPLEMENTING': self.clock.on(begin + timedelta(seconds=1)); self.l.do_work(ChangeRequest.objects.get(id=ident), title, last='IN_PROGRESS')
        if until == 'CANCELLED': self.press('CHANGE', ident, 'CANCEL', values)
        return ident

    def changes(self):
        rows = [(r[2], r) for r in MORE_CHANGES]
        self.l.each('변경(단계별, 성공·실패·취소)', rows, lambda r: ChangeRequest.objects.filter(organization=self.org, title=r[0]).exists(),
                    lambda r: self.change(r[0], r[1][3], r[1][4], r[1][5], r[1][6], r[1][0], r[1][1], r[1][7], rows.index(r)))

    def releases(self):
        def make(row):
            from .change_control import release_manager
            from .process_records import Stuck
            title, until, service, ci = row
            n = [r[1] for r in MORE_RELEASES].index(title)
            change = self.change(f'{title} 변경', service, 1, 1, ci, 'SCHEDULED', 9, None, n)
            begin = ChangeRequest.objects.get(id=change).planned_start
            owner = self.l.first(release_manager, ['manager'])
            if not owner: raise Stuck('릴리스를 등록할 권한이 있는 사람이 없습니다.')
            values = self.l.wanted(name=title, description=f'{title}입니다.', type='REGULAR', planned_start=begin.isoformat(), planned_end=(begin + timedelta(hours=3)).isoformat(), test_result='PASS', test_notes='주요 기능이 정상입니다.',
                                   tester_id=str(self.people['worker2'].id))
            ident = self.l.create(owner, 'RELEASE', 'rel_create', values)
            self.l.call(owner, 'rel_change', {'change_id': str(change), 'expected_version': Release.objects.get(id=ident).row_version}, ident)
            self.go('RELEASE', ident, Release, (until,), self.l.everyone, values, None, lambda row: self.l.do_work(row, title, key='RELEASE'))
        self.l.each('진행 중인 릴리스(단계별)', [(r[1], r[0], r[2], r[3]) for r in MORE_RELEASES], lambda r: Release.objects.filter(organization=self.org, name=r[0]).exists(), make)

    # --- knowledge, assets, SLA -------------------------------------------------------------------------------------------
    def knowledge(self):
        from .knowledge import writer as writes
        writer = self.l.writer(writes, 'KNOWLEDGE', ['manager', 'worker1']) or 'manager'

        def make(row):
            title, until, kind = row
            n = [r[1] for r in MORE_KNOWLEDGE].index(title)
            self.start(3 + n * 9, n, None if until == 'PUBLISHED' else 'KNOWLEDGE')
            values = self.l.wanted(title=title, kind=kind, audience='PUBLIC', symptom=title, cause='사용 방법을 확인해야 합니다.', resolution='1. 상태 확인 2. 안내에 따라 조치 3. 정상 동작 확인', keywords=title.split()[0])
            self.go('KNOWLEDGE', self.l.create(writer, 'KNOWLEDGE', 'kb_create', values), KnowledgeArticle, (until,), self.l.everyone, values)
        self.l.each('지식(작성·검토·게시)', [(r[1], r[0], r[2]) for r in MORE_KNOWLEDGE], lambda r: KnowledgeArticle.objects.filter(organization=self.org, title=r[0]).exists(), make)

    def assets(self):
        """Assets that somebody uses and one that is being repaired; only those of this command that are still in the store."""
        def make(row):
            number, action, extra = row
            asset = Asset.objects.get(organization=self.org, asset_no=number)
            self.l.call('assets', 'asset_action', {'action': action, 'expected_version': asset.row_version, **extra}, asset.id)
        use = lambda name: ('ISSUE', {'person_id': str(self.people[name].id), 'location': '사무실', 'reason': '업무용 지급'})
        rows = [('HW-PC-001', *use('worker1')), ('HW-PC-002', *use('worker2')), ('HW-MON-001', *use('worker1')), ('HW-MOB-001', *use('manager')), ('HW-MON-002', 'REPAIR', {'vendor': '제조사 서비스센터', 'reason': '화면이 깜박여 수리를 맡깁니다.'})]
        self.clock.set(self.clock.real())
        self.l.each('자산 지급·수리', rows, lambda r: not Asset.objects.filter(organization=self.org, asset_no=r[0], status='STOCK').exists(), make)

    def contract(self):
        """A contract that has been running for three months: two evaluations closed, the last one at work."""
        from . import slm
        self.clock.set(self.clock.real())
        writer = self.l.writer(slm.can_manage, 'SLA_CONFIRM', ['admin', 'manager'])
        first = timezone.localdate().replace(day=1)
        months = []
        for _ in range(3): first = (first - timedelta(days=1)).replace(day=1); months.insert(0, first)

        def make(row):
            from .process_records import KPIS, Stuck
            if not writer: raise Stuck('작성하는 서비스 관리자와 확정하는 사람이 서로 다른 두 사람이어야 합니다.')
            ident = s.identifier(self.l.call(writer, 'slm_create', {'code': row[0], 'name': row[1], 'customer': '경영지원본부', 'provider': 'IT운영팀', 'starts_on': months[0].isoformat(),
                                                                    'ends_on': (months[0].replace(year=months[0].year + 1) - timedelta(days=1)).isoformat(), 'description': '전체 서비스를 월마다 평가합니다.'})['id'])
            version = lambda: SlaContract.objects.get(id=ident).row_version
            self.l.call(writer, 'slm_node', {'level': 'GROUP', 'name': 'IT 운영', 'expected_version': version()}, ident)
            self.l.call(writer, 'slm_node', {'level': 'SERVICE', 'name': '통합 운영', 'parent_id': str(SlaServiceNode.objects.get(contract_id=ident).id), 'expected_version': version()}, ident)
            service = SlaServiceNode.objects.get(contract_id=ident, name='통합 운영')
            for kpi, target, minimum, weight in KPIS:
                found = SlaKpiDefinition.objects.filter(organization=self.org, code=kpi, active=True).first()
                if found: self.l.call(writer, 'slm_kpi', {'service_id': str(service.id), 'kpi_id': str(found.id), 'target': target, 'minimum': minimum, 'weight': weight, 'expected_version': version()}, ident)
            self.l.walk('SLA_CONTRACT', ident, SlaContract, [writer, *self.l.everyone], self.l.wanted(), ('ACTIVE',))

        self.l.each('석 달째 운영하는 SLA 계약', [('SLA_ALL', 'IT 서비스 통합 SLA')], lambda r: SlaContract.objects.filter(organization=self.org, code=r[0]).exists(), make)
        self.l.each('통합 SLA 월 평가(완료 2, 진행 중 1)', [(f'{m.year}년 {m.month}월', m) for m in months],
                    lambda r: SlaEvaluation.objects.filter(contract__organization=self.org, contract__code='SLA_ALL', month=r[1]).exists(), lambda r: self.l.evaluate(writer, 'SLA_ALL', r[1], 'EVALUATE' if r[1] == months[-1] else 'CLOSED'))
