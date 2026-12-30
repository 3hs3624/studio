"""Records of every process for an installation that is being tested (ADR-105): `python manage.py setup_process_records`.

What the screen inspection of 2026-12-30 registered by hand, made again on an installation: ten and more records of every
process taken from the registration to the end, ten monthly SLA evaluations, twenty hardware and twenty software assets, and
twenty configuration items that stand on them, with their relations.

Nothing is written past the product. A record is walked the way a person does it: the detail screen is asked which buttons this
person has, the inputs of the button are filled, and the business command behind it runs. So numbers, permissions, histories,
approvals and SLA clocks are those of the installation, whatever process it has set up. A record that already exists (by its
title) is left as it is, and one that cannot go on is rolled back and reported while the others stay.
"""
import time
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import app_runtime, services as s
from .access_cache import CACHE, READS
from .models import (Asset, CatalogItem, CatalogVersion, ChangeRequest, ChangeWorkOrder, CIRelation, ConfigurationItem, Group, KnowledgeArticle, Membership, Person, Problem, ProcessBinding, Release,
                     SlaContract, SlaEvaluation, SlaKpiDefinition, Ticket)

REASON = '시험 데이터 등록'
# buttons that do not lead to the end of a record
ASIDE = ('CANCEL HOLD WAIT RETURN REOPEN REJECT RESUME FAIL ROLLBACK BACK RETIRE REVISE WITHDRAW EXPIRE REANALYSE REPLAN RESCHEDULE RATE GIVE_UP ACCEPT_RISK RECUR '
         'DECIDE CONFIRM_CONTINUE KEEP UPDATE').split()
# object -> (command of the action buttons, command of the approval buttons)
COMMANDS = {'INCIDENT': ('transition', None), 'SERVICE_REQUEST': ('req_action', 'req_decision'), 'PROBLEM': ('prb_action', None), 'CHANGE': ('chg_action', 'chg_decide'), 'RELEASE': ('rel_action', None),
            'WORK_ORDER': ('wo_action', None), 'KNOWLEDGE': ('kb_action', None), 'SLA_CONTRACT': ('slm_action', None), 'SLA_EVALUATION': ('slm_eval_action', None)}


@contextmanager
def reading(reads=True):
    """The caches a web request has: without them every page works out the rights of a person again and again."""
    token, kept = CACHE.set({}), READS.set({} if reads else None)
    try: yield
    finally: READS.reset(kept); CACHE.reset(token)


class Stuck(Exception):
    """A record that has no button left before its last stage."""


class Walker:
    def __init__(self, people):
        self.people = people  # login name -> Person, in the order they are asked
        self.request_id = uuid.uuid4()
        self.trace = []

    def call(self, who, op, data, target=None):
        actor = self.people[who] if isinstance(who, str) else who
        with reading(False): return s.execute(actor, op, data, f'records:{uuid.uuid4().hex}', self.request_id, target)[0]

    def page(self, who, key, ident):
        try:
            with reading(): return app_runtime.detail_page(self.people[who], key, ident, {'_background': True})
        except s.BusinessError: return None  # not a reader of this record

    def fill(self, inputs, wanted):
        """The inputs of a dialog: what is wanted, else what the dialog shows, else something plausible for a required one."""
        data, bags = {}, {}
        for f in inputs:
            key, value = f['key'], f.get('value')
            name = key.split('.', 1)[-1]
            if name in wanted: value = wanted[name]
            elif value in (None, '', []) and f.get('required'): value = self.plausible(f)
            if value in (None, '', []): continue
            if f.get('number'): value = int(value)
            bag, name = (f['bag'], key) if f.get('bag') else key.split('.', 1) if '.' in key else (None, key)
            if bag: bags.setdefault(bag, {})[name] = value
            else: data[name] = value
        return {**data, **bags}

    def plausible(self, f):
        options = [o.get('value', o.get('code')) for o in (f.get('options') or f.get('choices') or []) if isinstance(o, dict)]
        options = [o for o in options if o not in (None, '')]
        kind = f.get('type')
        if options: return [options[0]] if kind == 'multiselect' else options[0]
        if kind == 'date': return (timezone.localdate() + timedelta(days=1)).isoformat()
        if kind in ('datetime', 'datetime-local'): return timezone.now().isoformat()
        if kind in ('integer', 'number', 'decimal'): return 1
        if kind in ('boolean', 'checkbox'): return True
        return '시험 데이터 확인'

    def step(self, key, ident, order, wanted):
        """One button on the way to the end, pressed by the first person who may. None when nobody has one; the refusal when all were refused."""
        refused = None
        for who in order:
            page = self.page(who, key, ident) if who in self.people else None
            for button in (page and (page['stage_buttons'] or page['actions'])) or ():
                if button['blocked'] or any(part in button['action'] for part in ASIDE): continue
                op = COMMANDS[key][button['field'] == 'decision']
                try:
                    self.call(who, op, {**self.fill(button['inputs'], wanted), button['field']: button['action'], 'expected_version': page['version']}, ident)
                    return button['action']
                except s.BusinessError as error: refused = f'{button["action"]}: {error.message}'
        if refused: raise Stuck(refused)
        return None

    def walk(self, key, ident, model, order, wanted, until, between=None):
        """From one stage to the next until the record is closed. `between(row)` does what a stage waits for and says whether it did something."""
        for _ in range(24):
            row = model.objects.get(id=ident)
            if row.status in until: return row
            try: moved = self.step(key, ident, order, wanted)
            except Stuck:
                if not (between and between(row)): raise
                continue
            if not moved and not (between and between(row)): break
        raise Stuck(f'{model.objects.get(id=ident).status} 단계에서 더 진행할 단추가 없습니다.')


# --- what is registered ------------------------------------------------------------------------------------------------
SERVICES = ['ERP', '그룹웨어', '홈페이지', '포털']
SERVICE_CI = {'ERP': 'ERP 서비스', '그룹웨어': '그룹웨어 서비스', '홈페이지': '홈페이지 서비스', '포털': '업무 포털 서비스'}
DEPARTMENTS = [('ITOPS', 'IT운영팀'), ('SALES', '영업팀')]
GROUPS = [('인프라 운영', '서버, 네트워크, 데이터베이스를 운영하는 사람들', ['manager', 'worker1', 'worker2']),
          ('응용 운영', '업무 시스템을 운영하는 사람들', ['manager', 'worker2', 'worker3'])]
# asset number, name, maker, model, serial number, location, kind
HARDWARE = ([(f'HW-SRV-{i:03}', f'물리 서버 {i}호', 'Dell', 'PowerEdge R760', f'SRV2026{i:02}', '전산실 A열', 'SERVER') for i in range(1, 6)]
            + [(f'HW-NET-{i:03}', f'{i}층 스위치', 'Cisco', 'Catalyst 9300', f'NET2026{i:02}', '전산실 A열', 'NETWORK') for i in range(1, 4)]
            + [(f'HW-NB-{i:03}', f'업무용 노트북 {i}', 'LG', 'gram 16', f'NB2026{i:02}', 'IT 창고', 'LAPTOP') for i in range(1, 5)]
            + [(f'HW-PC-{i:03}', f'사무용 PC {i}', 'HP', 'EliteDesk 800', f'PC2026{i:02}', 'IT 창고', 'PC') for i in range(1, 4)]
            + [(f'HW-MON-{i:03}', f'27인치 모니터 {i}', 'Dell', 'U2724D', f'MON2026{i:02}', 'IT 창고', 'MONITOR') for i in range(1, 3)]
            + [(f'HW-MOB-{i:03}', f'업무용 태블릿 {i}', 'Samsung', 'Galaxy Tab S9', f'MOB2026{i:02}', 'IT 창고', 'MOBILE') for i in range(1, 3)]
            + [('HW-PRN-001', '레이저 프린터 1', 'HP', 'LaserJet M611', 'PRN202601', 'IT 창고', 'PERIPHERAL')])
SOFTWARE = [('Rocky Linux 9', 'Rocky', '9.4'), ('Windows Server 2022', 'Microsoft', '2022'), ('VMware vSphere 8', 'Broadcom', '8.0'), ('Oracle Database 19c', 'Oracle', '19c'), ('PostgreSQL 16', 'PostgreSQL', '16'),
            ('MySQL 8.0', 'Oracle', '8.0'), ('Apache Tomcat 10', 'Apache', '10.1'), ('Nginx', 'F5', '1.26'), ('JBoss EAP 8', 'Red Hat', '8.0'), ('Redis 7', 'Redis', '7.2'), ('Kafka 3', 'Apache', '3.7'),
            ('Microsoft 365', 'Microsoft', 'E3'), ('Hancom Office 2024', '한글과컴퓨터', '2024'), ('Adobe Acrobat', 'Adobe', '2024'), ('V3 Endpoint Security', '안랩', '9.0'), ('Veeam Backup', 'Veeam', '12'),
            ('Zabbix 7', 'Zabbix', '7.0'), ('GitLab EE', 'GitLab', '17'), ('Jenkins LTS', 'Jenkins', '2.4'), ('MS SQL Server 2022', 'Microsoft', '2022')]
# CI number, name, type, asset it stands on
CIS = [('SVC-001', 'ERP 서비스', 'SERVICE', None), ('SVC-002', '그룹웨어 서비스', 'SERVICE', None), ('SVC-003', '홈페이지 서비스', 'SERVICE', None), ('SVC-004', '업무 포털 서비스', 'SERVICE', None),
       ('CI-APP-001', 'ERP 애플리케이션', 'APPLICATION', None), ('CI-APP-002', '그룹웨어 애플리케이션', 'APPLICATION', None), ('CI-APP-003', '홈페이지 애플리케이션', 'APPLICATION', None), ('CI-APP-004', '포털 애플리케이션', 'APPLICATION', None),
       ('CI-SRV-001', 'ERP 운영 WAS 서버', 'SERVER', 'HW-SRV-001'), ('CI-SRV-002', 'ERP 운영 DB 서버', 'SERVER', 'HW-SRV-002'), ('CI-SRV-003', '그룹웨어 WAS 서버', 'SERVER', 'HW-SRV-003'),
       ('CI-SRV-004', '그룹웨어 DB 서버', 'SERVER', 'HW-SRV-004'), ('CI-SRV-005', '홈페이지 웹 서버', 'SERVER', 'HW-SRV-005'), ('CI-SRV-006', '홈페이지 DB 서버', 'SERVER', 'SW-003'),
       ('CI-SRV-007', '포털 WAS 서버', 'SERVER', None), ('CI-SRV-008', '포털 DB 서버', 'SERVER', None),
       ('CI-MW-001', 'ERP Tomcat', 'MIDDLEWARE', 'SW-007'), ('CI-MW-002', '그룹웨어 JBoss', 'MIDDLEWARE', 'SW-009'), ('CI-MW-003', '홈페이지 Nginx', 'MIDDLEWARE', 'SW-008'), ('CI-MW-004', '포털 Tomcat', 'MIDDLEWARE', None),
       ('CI-DB-001', 'ERP Oracle DB', 'DATABASE', 'SW-004'), ('CI-DB-002', '그룹웨어 PostgreSQL', 'DATABASE', 'SW-005'), ('CI-DB-003', '홈페이지 MySQL', 'DATABASE', 'SW-006'), ('CI-DB-004', '포털 PostgreSQL', 'DATABASE', None)]
RELATIONS = [row for i in range(1, 5) for row in ((f'SVC-{i:03}', 'DEPENDS_ON', f'CI-APP-{i:03}'), (f'CI-APP-{i:03}', 'RUNS_ON', f'CI-MW-{i:03}'), (f'CI-APP-{i:03}', 'USES', f'CI-DB-{i:03}'),
                                                  (f'CI-MW-{i:03}', 'RUNS_ON', f'CI-SRV-{2 * i - 1:03}'), (f'CI-DB-{i:03}', 'RUNS_ON', f'CI-SRV-{2 * i:03}'))]
CATALOG = [('REQ-001', '계정·권한 신청', True, 'NONE', [('target', '대상 시스템', 'choice', ['ERP', '그룹웨어', '홈페이지']), ('right', '필요 권한', 'text', None)]),
           ('REQ-002', '업무용 장비 신청', True, 'ISSUE', [('kind', '장비 종류', 'choice', ['노트북', '모니터', '주변기기'])]), ('REQ-003', '장비 반납', False, 'RETURN', []),
           ('REQ-004', '네트워크 접속 신청', True, 'NONE', [('source', '출발지', 'text', None), ('dest', '목적지', 'text', None)]),
           ('REQ-005', '소프트웨어 설치', True, 'NONE', [('software', '소프트웨어 이름', 'text', None)]), ('REQ-006', 'IT 이용 문의', False, 'NONE', [])]
# catalog item, title, values
REQUESTS = [('REQ-001', 'ERP 조회 권한 신청', {'target': 'ERP', 'right': '전표 조회'}), ('REQ-001', '그룹웨어 신규 계정 신청', {'target': '그룹웨어', 'right': '일반 사용자'}), ('REQ-001', '홈페이지 관리자 권한 신청', {'target': '홈페이지', 'right': '게시판 관리'}),
            ('REQ-002', '신규 입사자 노트북 신청', {'kind': '노트북'}), ('REQ-003', '교체 노트북 반납', {}), ('REQ-004', 'ERP 서버 접속 허용 신청', {'source': '영업팀 PC', 'dest': 'ERP 운영 WAS 서버'}),
            ('REQ-004', '홈페이지 배포 서버 접속 신청', {'source': '개발 PC', 'dest': '홈페이지 웹 서버'}), ('REQ-004', 'VPN 접속 신청', {'source': '외부', 'dest': '업무망'}), ('REQ-005', '한컴오피스 설치', {'software': 'Hancom Office 2024'}),
            ('REQ-005', 'Acrobat 설치', {'software': 'Adobe Acrobat'}), ('REQ-006', '비밀번호 변경 방법 문의', {}), ('REQ-006', '메일 용량 문의', {}), ('REQ-006', '프린터 연결 문의', {})]
# title, service, impact, urgency, stage it is left at (None: closed)
INCIDENTS = [('ERP 로그인 화면이 열리지 않음', 'ERP', 1, 2, None), ('ERP 전표 저장 오류', 'ERP', 2, 2, None), ('그룹웨어 메일 수신 지연', '그룹웨어', 2, 1, None), ('결재 문서 첨부 오류', '그룹웨어', 2, 3, None), ('홈페이지 접속 불가', '홈페이지', 1, 2, None),
             ('게시판 글쓰기 오류', '홈페이지', 3, 3, None), ('포털 알림 표시 누락', '포털', 3, 2, None), ('포털 로그인 지연 발생', '포털', 2, 2, None), ('ERP 보고서 출력 지연', 'ERP', 2, 2, None), ('그룹웨어 조직도 표시 오류', '그룹웨어', 3, 3, None),
             ('그룹웨어 첨부 열림 지연', '그룹웨어', 2, 2, 'NEW'), ('VPN 접속 간헐 끊김', '포털', 1, 1, 'IN_PROGRESS'), ('ERP 조회 화면 지연', 'ERP', 1, 1, 'IN_PROGRESS')]
PROBLEMS = [('반복되는 ERP 로그인 장애', 'ERP'), ('ERP 전표 저장 오류 원인', 'ERP'), ('그룹웨어 메일 지연 원인', '그룹웨어'), ('그룹웨어 첨부 오류', '그룹웨어'), ('홈페이지 접속 불가 원인', '홈페이지'), ('게시판 글쓰기 오류 원인', '홈페이지'), ('포털 알림 누락', '포털'),
            ('포털 로그인 지연', '포털'), ('ERP 배치 지연', 'ERP'), ('그룹웨어 검색 오류', '그룹웨어')]
# title, service, impact, likelihood, type, CI
CHANGES = [('ERP WAS 메모리 증설', 'ERP', 3, 2, 'NORMAL', 'CI-SRV-001'), ('그룹웨어 DB 버전 올림', '그룹웨어', 2, 2, 'NORMAL', 'CI-DB-002'), ('홈페이지 웹 서버 보안 설정', '홈페이지', 1, 1, 'NORMAL', 'CI-SRV-005'), ('포털 WAS 세션 설정 변경', '포털', 1, 2, 'NORMAL', 'CI-SRV-007'),
           ('방화벽 정책 추가', '포털', 2, 1, 'NORMAL', 'CI-SRV-008'), ('ERP DB 긴급 재기동', 'ERP', 2, 2, 'EMERGENCY', 'CI-DB-001'), ('홈페이지 취약점 긴급 조치', '홈페이지', 2, 2, 'EMERGENCY', 'CI-MW-003'), ('그룹웨어 메일 큐 설정', '그룹웨어', 1, 1, 'NORMAL', 'CI-MW-002'),
           ('ERP Tomcat 버전 올림', 'ERP', 1, 2, 'NORMAL', 'CI-MW-001'), ('홈페이지 DB 백업 주기 변경', '홈페이지', 1, 1, 'NORMAL', 'CI-DB-003')]
RELEASES = [('ERP 1월 정기 배포', 'ERP', 'CI-APP-001'), ('ERP 로그인 모듈 수정', 'ERP', 'CI-APP-001'), ('그룹웨어 메일 큐 수정', '그룹웨어', 'CI-APP-002'), ('그룹웨어 결재 첨부 수정', '그룹웨어', 'CI-APP-002'), ('홈페이지 개편 1차', '홈페이지', 'CI-APP-003'),
            ('홈페이지 게시판 수정', '홈페이지', 'CI-APP-003'), ('포털 알림 수정', '포털', 'CI-APP-004'), ('포털 로그인 성능 개선', '포털', 'CI-APP-004'), ('ERP 배치 스케줄 변경', 'ERP', 'CI-APP-001'), ('보안 패치 긴급 배포', '홈페이지', 'CI-MW-003')]
KNOWLEDGE = [('ERP 비밀번호 초기화 방법', 'HOWTO', 'PUBLIC'), ('ERP 전표 저장 오류 조치', 'KEDB', 'INTERNAL'), ('메일이 늦게 오는 이유', 'FAQ', 'PUBLIC'), ('그룹웨어 첨부 용량 안내', 'FAQ', 'PUBLIC'), ('홈페이지 접속 장애 처리 가이드', 'GUIDE', 'INTERNAL'),
             ('게시판 글쓰기 오류 대처', 'KEDB', 'INTERNAL'), ('포털 알림 설정 방법', 'HOWTO', 'PUBLIC'), ('VPN 접속 방법', 'HOWTO', 'PUBLIC'), ('프린터 연결 방법', 'HOWTO', 'PUBLIC'), ('노트북 반납 절차', 'GUIDE', 'PUBLIC')]
CONTRACTS = [('ERP', 'ERP'), ('GROUPWARE', '그룹웨어'), ('HOMEPAGE', '홈페이지'), ('PORTAL', '업무 포털'), ('MAIL', '메일'), ('CRM', '고객 관리'), ('SCM', '공급망 관리'), ('HR', '인사'), ('BI', '경영 정보'), ('VPN', 'VPN')]
KPIS = [('INC_RESOLUTION_SLA', 95, 90, 40), ('INC_RESPONSE_SLA', 95, 90, 20), ('CHG_SUCCESS', 95, 90, 20), ('CSAT', 4.5, 4, 20)]
PEOPLE = ['manager', 'worker1', 'worker2', 'worker3', 'admin', 'user_auth1', 'user1', 'employee', 'assets', 'buyer']
NEEDED = ['manager', 'admin', 'assets', 'worker1', 'worker2', 'user1', 'user_auth1']


class Loader(Walker):
    def __init__(self, admin, write):
        from .first_accounts import current
        self.admin, self.org, self.write, self.counts, self.problems = admin, admin.organization, write, {}, []
        found = {p.user.username: p for p in Person.objects.filter(organization=self.org, active=True, user__is_active=True).select_related('user', 'organization')}
        super().__init__({name: found[current(name)] for name in PEOPLE if current(name) in found})
        # A duty that has a role of its own belongs to the people of that role alone (ADR-077): they do that work here too.
        from .duties import DUTIES, people
        known = {p.id for p in self.people.values()}
        for duty in DUTIES:
            for person in people(self.org, duty):
                if person.id not in known and person.user.username in found: known.add(person.id); self.people[person.user.username] = found[person.user.username]
        self.everyone = list(self.people)

    def writer(self, may, duty, order):
        """Who writes something that somebody else has to confirm."""
        from .duties import may as does
        confirmers = {p.id for p in self.people.values() if does(p, duty)}
        return self.first(lambda p: may(p) and confirmers - {p.id}, order)

    def first(self, may, order=()):
        """The first person who may do something; None when nobody may."""
        return next((name for name in [*order, *self.everyone] if name in self.people and may(self.people[name])), None)

    # --- one record at a time -------------------------------------------------------------------------------------------
    def each(self, label, rows, there, make):
        """`make` for every row whose record is not there yet; a refused one is rolled back alone."""
        made = kept = 0
        for row in rows:
            if there(row): kept += 1; continue
            try:
                with transaction.atomic(): make(row)
                made += 1
            except Exception as error: self.problems.append(f'{label} "{row[1] if str(row[0]).isascii() else row[0]}": {getattr(error, "message", None) or error}')
        self.counts[label] = (made, kept, len(rows))
        self.write(f'{label}: 만든 것 {made}건, 이미 있던 것 {kept}건' + (f', 만들지 못한 것 {len(rows) - made - kept}건' if made + kept < len(rows) else ''))

    def create(self, who, key, op, wanted, extra=None):
        with reading(): fields = [f for row in app_runtime.create_page(self.people[who], key)['create']['fields'] for f in (row if isinstance(row, (list, tuple)) else [row])]
        return s.identifier(self.call(who, op, {**self.fill(fields, wanted), **(extra or {})})['id'])

    def near(self, seconds=0, hours=0): return (timezone.now() + timedelta(seconds=seconds, hours=hours)).isoformat()

    def setting(self, who, op, data, target=None):
        """A setting. Where settings are approved by a second person, the other one of admin and manager approves it."""
        other = 'manager' if who == 'admin' else 'admin'
        made = self.call(who, op, data, target)
        if 'setting_change' in made:
            from .models import SettingChange
            ident = s.identifier(made['setting_change'])
            version = lambda: SettingChange.objects.get(id=ident).row_version
            self.call(who, 'stc_submit', {'reason': REASON, 'confirmed': True, 'expected_version': version()}, ident)
            if SettingChange.objects.get(id=ident).status == 'REVIEW': self.call(other, 'stc_decide', {'decision': 'APPROVE', 'reason': REASON, 'expected_version': version()}, ident)
        elif op == 'catalog_publish' and made.get('status') == 'REVIEW': self.call(other, 'catalog_decide', {'decision': 'APPROVE', 'reason': REASON}, s.identifier(made['id']))
        return made

    @property
    def team(self):
        return Group.objects.filter(organization=self.org, name=GROUPS[0][0], active=True, deleted_at__isnull=True).first() or Group.objects.get(organization=self.org, triage=True)

    # --- base data --------------------------------------------------------------------------------------------------------
    def run(self):
        self.standard(); self.organization(); self.codes()
        self.assets(); self.cis(); self.catalog()
        self.relations(); self.incidents(); self.requests(); self.problem_records(); self.changes(); self.releases(); self.knowledge(); self.contracts()
        from .process_history import History
        History(self).run()

    def standard(self):
        """The standard process package: codes, policies, targets, KPIs, workflows and approval lines. A part that was changed here is left as it is."""
        from .models import InstalledPackage
        if InstalledPackage.objects.filter(organization=self.org, code='ITSM_PROCESS_STD').exists(): self.write('표준 프로세스 패키지: 이미 설치되어 있어 그대로 둡니다.'); return
        for person in (self.people['manager'], self.admin): person._recent_auth = time.time()  # the operator at the server's command line
        try:
            with transaction.atomic():
                self.call('manager', 'pkg_std_review', {'code': 'ITSM_PROCESS_STD', 'reason': REASON})
                result = self.call('admin', 'pkg_std_install', {'code': 'ITSM_PROCESS_STD', 'reason': REASON, 'expected_version': 0})
                if not result['applied']: raise Stuck('; '.join(f'{r["kind"]}:{r["key"]} {r.get("message", "")}' for r in result['results'] if r['status'] == 'FAILED')[:400])
            self.write(f'표준 프로세스 패키지: 코드, 정책, SLA 목표, KPI, 워크플로, 결재선 {result["counts"]["CREATED"]}개를 추가했습니다.' + (f' 이미 다르게 정한 {len(result["kept"])}개는 그대로 두었습니다: ' + ', '.join(result['kept'][:20]) if result['kept'] else ''))
        except (s.BusinessError, Stuck) as error: self.problems.append(f'표준 프로세스 패키지: {getattr(error, "message", None) or error}')

    def organization(self):
        from .models import Department
        from .package_business import _access_version

        def department(row): self.setting('admin', 'manage_org_department', {'code': row[0], 'name': row[1], 'description': '', 'parent_id': None, 'active': True, 'expected_version': _access_version(self.admin), 'reason': REASON})

        def group(row):
            used = set(Group.objects.filter(organization=self.org).values_list('code', flat=True))
            code = next(f'GRP_{n:03}' for n in range(1, 1000) if f'GRP_{n:03}' not in used)
            self.setting('admin', 'manage_group_save', {'code': code, 'name': row[0], 'description': row[1], 'active': True, 'expected_version': 0, 'reason': REASON})
            who = [str(self.people[name].id) for name in row[2] if name in self.people]
            value = Group.objects.get(organization=self.org, code=code, deleted_at__isnull=True)
            if who: self.setting('admin', 'manage_group_members', {'add_ids': who, 'remove_ids': [], 'expected_version': value.row_version, 'reason': REASON}, value.id)
        self.each('부서', DEPARTMENTS, lambda r: Department.objects.filter(organization=self.org).filter(Q(code=r[0]) | Q(name=r[1])).exists(), department)
        self.each('작업그룹', GROUPS, lambda r: Group.objects.filter(organization=self.org, deleted_at__isnull=True, name=r[0]).exists(), group)

    def codes(self):
        """The asset type 소프트웨어: the standard list has hardware only."""
        from .models import CommonCodeGroup, CommonCodeItem
        group = CommonCodeGroup.objects.filter(organization=self.org, code='STD_ASSET_TYPE').first()
        if group: self.each('자산 유형 코드', [('SOFTWARE', '소프트웨어')], lambda r: CommonCodeItem.objects.filter(group=group, code=r[0]).exists(), lambda r: self.setting('admin', 'code_items', {
            'expected_version': group.row_version, 'reason': REASON, 'items': [dict(code=r[0], label=r[1], description='', sort_order=80, active=True)]}, group.id))

    # --- assets and configuration items -----------------------------------------------------------------------------------
    def assets(self):
        today = timezone.localdate()
        rows = [*HARDWARE, *((f'SW-{i:03}', name, maker, version, f'LIC-{i:04}', 'IT 창고', 'SOFTWARE') for i, (name, maker, version) in enumerate(SOFTWARE, 1))]

        def make(row):
            no, name, maker, model, serial, place, kind = row
            ident = self.create('assets', 'ASSET', 'asset_create', dict(asset_no=no, name=name, manufacturer=maker, model=model, serial_number=serial, location=place, asset_type=kind, portal_visible=False, reason=REASON,
                                                                        purchased_on=(today - timedelta(days=30)).isoformat(), warranty_until=(today + timedelta(days=1065)).isoformat()), {'portal_visible': False})
            asset = Asset.objects.get(id=ident)
            if asset.status == 'UNVERIFIED': self.call('assets', 'asset_action', {'action': 'VERIFY', 'location': place, 'reason': '실물 확인', 'expected_version': asset.row_version}, ident)
            if kind == 'SERVER' and asset.asset_no <= 'HW-SRV-003' and 'manager' in self.people:
                asset.refresh_from_db()
                self.call('assets', 'asset_action', {'action': 'ISSUE', 'person_id': str(self.people['manager'].id), 'location': place, 'reason': '운영 투입', 'expected_version': asset.row_version}, ident)
        there = lambda r: Asset.objects.filter(organization=self.org, asset_no=r[0]).exists()
        self.each('하드웨어 자산', HARDWARE, there, make)
        self.each('소프트웨어 자산', rows[len(HARDWARE):], there, make)

    def ci(self, number):
        """The item of CIS with this number. It is known by its name: the number may have been taken by an item of somebody else, or changed."""
        found = ConfigurationItem.objects.filter(organization=self.org, name=next(row[1] for row in CIS if row[0] == number)).order_by('created_at').first()
        if not found: raise Stuck(f'구성항목 {number}이(가) 없습니다.')
        return found

    def free_number(self, number):
        used = set(ConfigurationItem.objects.filter(organization=self.org).values_list('ci_no', flat=True))
        head = number.rpartition('-')[0]
        return number if number not in used else next(f'{head}-{n}' for n in range(101, 10000) if f'{head}-{n}' not in used)

    def make_ci(self, row):
        no, name, kind, asset = row
        found = asset and Asset.objects.filter(organization=self.org, asset_no=asset).first()
        self.call('assets', 'cmdb_ci_create', {'ci_no': self.free_number(no), 'name': name, 'type': kind, 'reason': REASON, 'portal_visible': kind == 'SERVICE', 'owner_group_id': str(self.team.id), **({'asset_id': str(found.id)} if found else {})})

    def cis(self):
        def relate(row, change=None): self.call('assets', 'cmdb_relation', {'action': 'ADD', 'source_id': str(self.ci(row[0]).id), 'target_id': str(self.ci(row[2]).id), 'type': row[1], 'reason': REASON, **({'change_id': str(change)} if change else {})})
        self.each('구성항목(서비스, 응용, 논리 서버, MW, DB)', CIS, lambda r: ConfigurationItem.objects.filter(organization=self.org, name=r[1]).exists(), self.make_ci)
        self.relate = relate

    def relations(self):
        """Where the CMDB is changed only by a change, the relations are written during one, as the standard process asks."""
        from .resource_rules import change_only
        there = lambda r: CIRelation.objects.filter(source=self.ci(r[0]), target=self.ci(r[2]), type=r[1]).exists()
        if not change_only(self.org) or all(map(there, RELATIONS)): self.each('구성항목 관계', RELATIONS, there, self.relate); return
        try:
            with transaction.atomic(): self.change('서버·MW·DB 관계 등록', 'ERP', 2, 1, 'NORMAL', None, during=lambda ident: self.each('구성항목 관계', RELATIONS, there, lambda r: self.relate(r, ident)))
        except (s.BusinessError, Stuck) as error: self.problems.append(f'구성항목 관계: {getattr(error, "message", None) or error}')

    # --- service requests -------------------------------------------------------------------------------------------------
    def publish(self, row, intake, **values):
        code, name, approval, asset, fields = row
        self.setting('manager', 'catalog_publish', {
            'code': code, 'name': name, 'description': f'{name} 업무를 신청합니다.', 'fulfillment_group_id': str(intake.id), 'approval_required': approval, 'approver_id': str(self.people['user_auth1'].id) if approval else None,
            'public_to_org': True, 'audience_group_ids': [], 'available': True, 'expected_version': 0, 'asset_action': asset,
            'fields': [dict(key=key, label=label, type=kind, required=True, **({'options': options} if options else {})) for key, label, kind, options in [('title', '요청 제목', 'text', None), *fields]], **values})

    def catalog(self):
        intake = Group.objects.filter(organization=self.org, code__in=['SR_INTAKE', 'SR_DEMO_INTAKE'], deleted_at__isnull=True, active=True).first() or Group.objects.get(organization=self.org, triage=True)

        self.each('서비스 카탈로그', CATALOG, lambda r: CatalogItem.objects.filter(organization=self.org, code=r[0]).exists(), lambda r: self.publish(r, intake))

    def requests(self):
        def make(row):
            code, title, values = row
            version = CatalogVersion.objects.filter(organization=self.org, item__code=code).order_by('-version').first()
            if not version: raise Stuck(f'서비스 카탈로그 {code} 항목이 없습니다.')
            made = self.call('user1', 'req_create', {'catalog_version_id': str(version.id), 'values': {'title': title, **values}})
            ident = s.identifier(made['id'])
            self.walk('SERVICE_REQUEST', ident, Ticket, ['user_auth1', *self.everyone], self.wanted(reason='처리했습니다.', resolution='신청한 대로 처리했습니다.', rating='5', comment='만족합니다.'), ('CLOSED',),
                      lambda t: self.hand_over(t, version.asset_action))
        self.each('서비스 요청', REQUESTS, lambda r: Ticket.objects.filter(organization=self.org, type='SERVICE_REQUEST', title=r[1]).exists(), make)

    def hand_over(self, ticket, kind):
        """The issue or the return that a request for equipment waits for."""
        if kind == 'NONE' or ticket.status != 'IN_PROGRESS': return False
        about = {'service_request_id': str(ticket.id), 'expected_request_version': ticket.row_version, 'reason': '요청에 따라 처리'}
        if kind == 'ISSUE':
            asset = Asset.objects.filter(organization=self.org, asset_no__startswith='HW-NB-', status='STOCK').order_by('asset_no').first()
            if not asset: return False
            self.call('assets', 'asset_action', {'action': 'ISSUE', 'person_id': str(ticket.requested_by_id), 'location': '사무실', 'expected_version': asset.row_version, **about}, asset.id)
            return True
        back = Asset.objects.filter(organization=self.org, status='RETURNED', history__request=ticket).first()
        if back:
            self.call('assets', 'asset_action', {'action': 'CHECK', 'condition': 'GOOD', 'location': 'IT 창고', 'reason': '상태를 확인했습니다.', 'expected_version': back.row_version}, back.id)
            return True
        asset = Asset.objects.filter(organization=self.org, custodian_id=ticket.requested_by_id, status='IN_USE').order_by('-asset_no').first()
        if not asset: return False
        self.call('assets', 'asset_action', {'action': 'RETURN', 'location': 'IT 창고', 'expected_version': asset.row_version, **about}, asset.id)
        return True

    # --- incidents, problems, changes, releases ---------------------------------------------------------------------------
    def wanted(self, **values):
        """What the dialogs of every process ask for. A dialog takes only the inputs it has."""
        return {'group_id': str(self.team.id), 'assignee_id': str(self.people['worker1'].id), 'reason': '확인했습니다.', 'root_cause': '설정 값이 잘못 적용되어 있었습니다.', 'workaround': '서비스를 다시 시작합니다.',
                'resolution': '설정을 바로잡고 정상 동작을 확인했습니다.', 'implementation_plan': '1. 사전 점검 2. 적용 3. 동작 확인', 'backout_plan': '적용 전 백업본으로 되돌립니다.', 'test_plan': '주요 기능을 점검표로 확인합니다.',
                'outcome_notes': '계획대로 끝났습니다.', 'review_notes': '계획대로 끝났고 이상이 없습니다.', 'review_result': 'GOOD', 'outage': False, 'cab_review': 'N', 'cab_skip_reason': '영향이 작은 작업입니다.', **values}

    def incidents(self):
        def make(row):
            title, service, impact, urgency, until = row
            values = self.wanted(title=title, description=f'{title} 현상이 발생했습니다.', service=SERVICE_CI[service], impact=impact, urgency=urgency)
            ident = self.create('user1', 'INCIDENT', 'create', values)
            self.walk('INCIDENT', ident, Ticket, self.everyone, values, (until or 'CLOSED',))
        self.each('장애', INCIDENTS, lambda r: Ticket.objects.filter(organization=self.org, type='INCIDENT', title=r[0]).exists(), make)

    def problem_records(self):
        def make(row):
            title, service = row
            values = self.wanted(title=title, description=f'{title}을 분석합니다.', service=SERVICE_CI[service], priority=3)
            self.walk('PROBLEM', self.create('manager', 'PROBLEM', 'prb_create', values), Problem, self.everyone, values, ('CLOSED',))
        self.each('문제', PROBLEMS, lambda r: Problem.objects.filter(organization=self.org, title=r[0]).exists(), make)

    def do_work(self, record, title, during=None, key='CHANGE', last='DONE'):
        """A work order for the change or the release, taken from its start to its end (or to its start only: `last`)."""
        tasks = ChangeWorkOrder.objects.filter(**{key.lower(): record})
        if not tasks.exists():
            for who in self.everyone:
                page = self.page(who, key, record.id) if who in self.people else None
                if page and any(c['key'] == 'wo_create' for c in [*page['commands'], *page['record_buttons']]):
                    self.call(who, 'wo_create' if key == 'CHANGE' else 'wo_release', {'title': f'{title} 작업', 'instructions': '절차서대로 수행합니다.', 'group_id': str(self.team.id), 'assignee_ids': [str(self.people['worker1'].id)], 'position': 1,
                                                 'planned_start': self.near(-60), 'planned_end': self.near(hours=1), 'expected_version': page['version']}, record.id)
                    break
            else: return False
        open_ = [t for t in tasks if t.status not in ('DONE', 'CANCELLED')]
        for task in open_:
            for until in ('IN_PROGRESS', 'DONE'):
                self.walk('WORK_ORDER', task.id, ChangeWorkOrder, ['worker1', *self.everyone], {'outcome': 'SUCCESS', 'result': '절차대로 끝냈습니다.', 'reason': '확인했습니다.'}, (until, 'DONE'))
                if during and until == 'IN_PROGRESS': during(record.id)
                if until == last: break
        return bool(open_)

    def plan(self, row, values):
        """The grade and the plan are written in 변경계획 where registration does not take them."""
        from .change_control import graded
        if row.status != 'ASSESSMENT' or graded(row): return False
        self.call('manager', 'chg_update', {**{k: values[k] for k in ('impact', 'likelihood', 'implementation_plan', 'backout_plan', 'test_plan')}, 'expected_version': row.row_version}, row.id)
        return True

    def change(self, title, service, impact, likelihood, kind, ci, until='CLOSED', during=None):
        values = self.wanted(title=title, description=f'{title} 작업을 요청합니다.', service=SERVICE_CI[service], impact=impact, likelihood=likelihood, type=kind, desired_date=(timezone.localdate() + timedelta(days=7)).isoformat(),
                             request_class='CONFIG', ci_ids=[str(self.ci(no).id) for no in ([ci] if ci else [row[0] for row in CIS])], planned_start=self.near(4), planned_end=self.near(hours=2), decide_by=self.near(hours=1), cab_review='Y' if impact == 3 else 'N',
                             emergency_kind='SECURITY', emergency_ref='보안 공지', emergency_reason='즉시 조치가 필요합니다.', start_report='담당 팀장에게 전화로 보고했습니다.', outcome='SUCCESSFUL',
                             **({'assignee_id': str(self.people['manager'].id)} if impact == 3 else {}))  # the CAB counts without the requester and the assignee
        ident = self.create('manager', 'CHANGE', 'chg_create', values)

        def between(row):
            if self.plan(row, values): return True
            if row.planned_start and 0 < (row.planned_start - timezone.now()).total_seconds() < 10: time.sleep(1); return True
            return self.do_work(row, title, during)
        def go(until): self.walk('CHANGE', ident, ChangeRequest, self.everyone, values, (until, 'CLOSED'), between)
        go(until)
        return ident, go

    def changes(self): self.each('변경', CHANGES, lambda r: ChangeRequest.objects.filter(organization=self.org, title=r[0]).exists(), lambda r: self.change(*r))

    def releases(self):
        def make(row):
            title, service, ci = row
            change, go_on = self.change(f'{title} 변경', service, 1, 1, 'NORMAL', ci, until='SCHEDULED')
            values = self.wanted(name=title, description=f'{title}입니다.', type='EMERGENCY' if '긴급' in title else 'REGULAR', planned_start=self.near(3), planned_end=self.near(hours=2), test_result='PASS',
                                 test_notes='시험 환경에서 주요 기능이 정상입니다.', outcome='SUCCESSFUL', tester_id=str(self.people['worker2'].id))
            from .change_control import release_manager
            owner = self.first(release_manager, ['manager'])
            if not owner: raise Stuck('릴리스를 등록할 권한이 있는 사람이 없습니다.')
            ident = self.create(owner, 'RELEASE', 'rel_create', values)
            version = lambda: Release.objects.get(id=ident).row_version
            self.call(owner, 'rel_change', {'change_id': str(change), 'expected_version': version()}, ident)

            def between(row):
                if row.planned_start and 0 < (row.planned_start - timezone.now()).total_seconds() < 10: time.sleep(1); return True
                if self.do_work(row, title, key='RELEASE'): return True
                if ChangeRequest.objects.get(id=change).status in ('CLOSED', 'CANCELLED'): return False
                go_on('CLOSED')
                return True
            self.walk('RELEASE', ident, Release, self.everyone, values, ('CLOSED',), between)
        self.each('릴리스', RELEASES, lambda r: Release.objects.filter(organization=self.org, name=r[0]).exists(), make)

    # --- knowledge and SLA ------------------------------------------------------------------------------------------------
    def knowledge(self):
        from .knowledge import writer as writes
        writer = self.writer(writes, 'KNOWLEDGE', ['manager', 'worker1']) or 'manager'

        def make(row):
            title, kind, audience = row
            values = self.wanted(title=title, kind=kind, audience=audience, symptom=title, cause='설정이나 사용 방법을 확인해야 합니다.', resolution='1. 상태 확인 2. 안내에 따라 조치 3. 정상 동작 확인', keywords=title.split()[0])
            self.walk('KNOWLEDGE', self.create(writer, 'KNOWLEDGE', 'kb_create', values), KnowledgeArticle, self.everyone, values, ('PUBLISHED',))
        self.each('지식', KNOWLEDGE, lambda r: KnowledgeArticle.objects.filter(organization=self.org, title=r[0]).exists(), make)

    def evaluate(self, writer, code, month, until='CLOSED'):
        """The evaluation of one month of a contract. What nobody measures (a satisfaction by quarter) is entered in the month in which its period ends."""
        from .slm import period_for
        from .slm_evaluation import period_of
        contract = SlaContract.objects.filter(organization=self.org, code=code).order_by('-degree').first()
        if not contract: raise Stuck('SLA 계약이 없습니다.')
        ident = s.identifier(self.call(writer, 'slm_eval_start', {'month': f'{month:%Y-%m}', 'expected_version': contract.row_version}, contract.id)['id'])
        evaluation = lambda: SlaEvaluation.objects.get(id=ident)
        for line in contract.kpis.filter(kpi__measure='MANUAL').select_related('kpi'):
            if period_for(line.kpi, *period_of(evaluation())): self.call(writer, 'slm_eval_result', {'line_id': str(line.id), 'value': str(line.target), 'note': '분기 설문 결과', 'evidence': '분기 만족도 조사 결과서(문서함)', 'expected_version': evaluation().row_version}, ident)

        def improve(row):
            """A target that was missed asks for an improvement before the report ends."""
            from .slm import managers
            from .slm_evaluation import missed
            covered = {str(x) for x in row.improvements.values_list('contract_kpi_id', flat=True)}
            left = [line for line in missed(row.lines or []) if line['line_id'] not in covered] if row.status == 'REPORT' else []
            for line in left:
                self.call(writer, 'slm_eval_improve', {'line_id': line['line_id'], 'plan': f'{line["kpi"]}: 늦어진 건의 원인을 확인하고 담당자별 처리 현황을 주마다 점검합니다.', 'owner_id': str(managers(self.org)[0].id),
                                                       'due_on': (timezone.localdate() + timedelta(days=30)).isoformat(), 'expected_version': evaluation().row_version}, ident)
            return bool(left)
        self.walk('SLA_EVALUATION', ident, SlaEvaluation, [writer, *self.everyone], self.wanted(summary=f'{month.month}월 실적을 확인했습니다.', customer_opinion='의견 없음'), (until,), improve)

    def contracts(self):
        from . import slm
        writer = self.writer(slm.can_manage, 'SLA_CONFIRM', ['admin', 'manager'])
        if not writer: self.problems.append('SLA 계약: 작성하는 서비스 관리자와 확정하는 사람이 서로 다른 두 사람이어야 합니다.'); return
        last = timezone.localdate().replace(day=1) - timedelta(days=1)  # the month to evaluate: the last one that is over
        start = last.replace(day=1)
        end = start.replace(year=start.year + 1) - timedelta(days=1)

        def make(row):
            code, name = f'SLA_{row[0]}', row[1]
            made = self.call(writer, 'slm_create', {'code': code, 'name': f'{name} 서비스 SLA', 'customer': '영업팀', 'provider': 'IT운영팀', 'starts_on': start.isoformat(), 'ends_on': end.isoformat(), 'description': '표준 지표로 월마다 평가합니다.'})
            ident = s.identifier(made['id'])
            version = lambda: SlaContract.objects.get(id=ident).row_version
            node = lambda level, title, parent: self.call(writer, 'slm_node', {'level': level, 'name': title, 'expected_version': version(), **({'parent_id': parent} if parent else {})}, ident)
            from .models import SlaServiceNode
            node('GROUP', '응용 서비스', None)
            node('SERVICE', f'{name} 운영', str(SlaServiceNode.objects.get(contract_id=ident, name='응용 서비스').id))
            service = SlaServiceNode.objects.get(contract_id=ident, name=f'{name} 운영')
            for kpi, target, minimum, weight in KPIS:
                found = SlaKpiDefinition.objects.filter(organization=self.org, code=kpi, active=True).first()
                if found: self.call(writer, 'slm_kpi', {'service_id': str(service.id), 'kpi_id': str(found.id), 'target': target, 'minimum': minimum, 'weight': weight, 'expected_version': version()}, ident)
            self.walk('SLA_CONTRACT', ident, SlaContract, [writer, *self.everyone], self.wanted(), ('ACTIVE',))

        def evaluate(row): self.evaluate(writer, f'SLA_{row[0]}', start)
        self.each('SLA 계약', CONTRACTS, lambda r: SlaContract.objects.filter(organization=self.org, code=f'SLA_{r[0]}').exists(), make)
        self.each(f'SLA 월 평가({start:%Y-%m})', CONTRACTS, lambda r: SlaEvaluation.objects.filter(contract__organization=self.org, contract__code=f'SLA_{r[0]}', month=start).exists(), evaluate)
