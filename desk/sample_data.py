"""Sample data for a demonstration installation (ADR-054).

Fills one organization with synthetic, clearly-labelled sample records so people can try every screen:

- IT service management: 10 each of incidents, service requests, problems, changes, releases and knowledge articles,
  spread over several states.
- IT asset management: 20 each of servers, network, storage and security equipment (asset + linked CI), 20 software
  products (CI + software catalog entry, some with entitlements), 20 middleware and 20 database CIs on the servers.

Every record goes through the product's own business commands (`services.execute`), so numbering, permissions,
history, audit records and SLA clocks are the same as on screen. A non-login account `sample-loader` performs the
asset, CMDB and licence work (it holds only the roles that need). Loading runs in independent sections; a section
whose first record already exists is skipped and a failing section is rolled back and reported while the others are
kept, so the command can run on every start and fills in what is missing. All names are synthetic.
"""
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import services as s
from .models import Group, Membership, Person, RoleGrant

LOADER = 'sample-loader'
LOADER_ROLES = ['ASSET_MANAGER', 'CONFIGURATION_MANAGER', 'LICENSE_MANAGER', 'RESOURCE_READER']
REASON = '예시 데이터 적재'

# (prefix, CI type, Korean label, [(name, manufacturer, model)] x 20, location)
HARDWARE = [
    ('SRV', 'SERVER', '서버', [
        ('웹 서버 1', 'Dell', 'PowerEdge R660'), ('웹 서버 2', 'Dell', 'PowerEdge R660'), ('WAS 서버 1', 'HPE', 'ProLiant DL380 Gen11'),
        ('WAS 서버 2', 'HPE', 'ProLiant DL380 Gen11'), ('DB 서버 주', 'Lenovo', 'ThinkSystem SR650 V3'), ('DB 서버 보조', 'Lenovo', 'ThinkSystem SR650 V3'),
        ('메일 서버', 'Dell', 'PowerEdge R760'), ('파일 서버', 'HPE', 'ProLiant DL360 Gen11'), ('AD·DNS 서버', 'Dell', 'PowerEdge R450'),
        ('백업 서버', 'HPE', 'ProLiant DL380 Gen11'), ('모니터링 서버', 'Dell', 'PowerEdge R450'), ('로그 수집 서버', 'Lenovo', 'ThinkSystem SR630 V3'),
        ('배치 서버', 'Dell', 'PowerEdge R660'), ('ERP 앱 서버', 'HPE', 'ProLiant DL380 Gen11'), ('그룹웨어 서버', 'Lenovo', 'ThinkSystem SR650 V3'),
        ('가상화 호스트 1', 'Dell', 'PowerEdge R760'), ('가상화 호스트 2', 'Dell', 'PowerEdge R760'), ('가상화 호스트 3', 'Dell', 'PowerEdge R760'),
        ('개발 서버', 'Lenovo', 'ThinkSystem SR630 V3'), ('검색 엔진 서버', 'HPE', 'ProLiant DL360 Gen11')], '본사 전산실'),
    ('NW', 'NETWORK', '네트워크', [
        ('코어 스위치 1', 'Cisco', 'Catalyst 9500'), ('코어 스위치 2', 'Cisco', 'Catalyst 9500'), ('서버팜 스위치 1', 'Arista', '7050X3'),
        ('서버팜 스위치 2', 'Arista', '7050X3'), ('3층 L2 스위치', 'Cisco', 'Catalyst 9200'), ('4층 L2 스위치', 'Cisco', 'Catalyst 9200'),
        ('5층 L2 스위치', 'Cisco', 'Catalyst 9200'), ('6층 L2 스위치', 'Cisco', 'Catalyst 9200'), ('인터넷 라우터 1', 'Juniper', 'MX204'),
        ('인터넷 라우터 2', 'Juniper', 'MX204'), ('WAN 라우터', 'Cisco', 'ISR 4451'), ('L4 스위치 1', 'F5', 'BIG-IP i5800'),
        ('L4 스위치 2', 'F5', 'BIG-IP i5800'), ('무선 컨트롤러', 'Aruba', '9240'), ('무선 AP 3층', 'Aruba', 'AP-635'),
        ('무선 AP 4층', 'Aruba', 'AP-635'), ('무선 AP 5층', 'Aruba', 'AP-635'), ('관리망 스위치', 'Cisco', 'Catalyst 9300'),
        ('DMZ 스위치', 'Cisco', 'Catalyst 9300'), ('지점 라우터', 'Cisco', 'ISR 1100')], '본사 네트워크실'),
    ('STG', 'STORAGE', '스토리지', [
        ('운영 스토리지 1', 'NetApp', 'AFF A400'), ('운영 스토리지 2', 'NetApp', 'AFF A400'), ('DB 전용 스토리지', 'Pure Storage', 'FlashArray//X50'),
        ('가상화 스토리지', 'Dell', 'PowerStore 1200T'), ('파일 스토리지(NAS)', 'NetApp', 'FAS2820'), ('백업 스토리지', 'Dell', 'PowerProtect DD6900'),
        ('아카이브 스토리지', 'HPE', 'StoreOnce 5260'), ('테이프 라이브러리', 'IBM', 'TS4300'), ('SAN 스위치 A', 'Broadcom', 'Brocade G720'),
        ('SAN 스위치 B', 'Broadcom', 'Brocade G720'), ('개발 스토리지', 'Dell', 'PowerVault ME5024'), ('DR 스토리지 1', 'NetApp', 'AFF A250'),
        ('DR 스토리지 2', 'NetApp', 'AFF A250'), ('로그 스토리지', 'HPE', 'MSA 2062'), ('영상 보관 스토리지', 'Synology', 'SA3610'),
        ('오브젝트 스토리지 1', 'Dell', 'ECS EX500'), ('오브젝트 스토리지 2', 'Dell', 'ECS EX500'), ('메일 아카이브', 'HPE', 'MSA 2062'),
        ('VDI 스토리지', 'Pure Storage', 'FlashArray//C60'), ('분석 스토리지', 'NetApp', 'AFF C250')], '본사 전산실'),
    ('SEC', 'SECURITY', '보안 장비', [
        ('외부 방화벽 1', 'Fortinet', 'FortiGate 1800F'), ('외부 방화벽 2', 'Fortinet', 'FortiGate 1800F'), ('내부 방화벽', 'Palo Alto', 'PA-3420'),
        ('침입방지(IPS)', 'Ahnlab', 'AhnLab TrusGuard'), ('웹 방화벽(WAF)', 'Penta Security', 'WAPPLES'), ('SSL VPN', 'Fortinet', 'FortiGate 600F'),
        ('DDoS 대응 장비', 'Radware', 'DefensePro'), ('메일 보안 게이트웨이', 'Cisco', 'Secure Email C395'), ('NAC', 'Genians', 'Genian NAC'),
        ('DB 접근제어', 'PNP Secure', 'DBSAFER'), ('서버 접근제어', 'Hanssak', 'Secure Access'), ('보안관제(SIEM) 수집기', 'IGLOO', 'SPiDER TM'),
        ('APT 대응 장비', 'Fortinet', 'FortiSandbox 3000F'), ('망연계 장비', 'Hanssak', 'SecureGate'), ('DLP 서버', 'Somansa', 'Privacy-i'),
        ('패치관리 서버', 'Ahnlab', 'APC'), ('백신 관리 서버', 'Ahnlab', 'V3 Policy Center'), ('HSM', 'Thales', 'Luna 7'),
        ('통합인증(SSO) 장비', 'Raonsecure', 'OnePass'), ('무선 침입방지(WIPS)', 'Ahnlab', 'AirWatch')], '본사 전산실'),
]

# (name, publisher, version, metric, licensed quantity or 0)
SOFTWARE = [
    ('Windows Server Datacenter', 'Microsoft', '2022', 'DEVICE', 12), ('Red Hat Enterprise Linux', 'Red Hat', '9', 'DEVICE', 10),
    ('Microsoft 365 E3', 'Microsoft', '', 'USER', 300), ('vSphere Enterprise Plus', 'VMware', '8', 'DEVICE', 3),
    ('Acrobat Pro', 'Adobe', '2024', 'USER', 50), ('AutoCAD', 'Autodesk', '2025', 'USER', 10), ('한컴오피스', '한글과컴퓨터', '2024', 'USER', 200),
    ('V3 Endpoint Security', 'Ahnlab', '9.0', 'DEVICE', 320), ('Veeam Backup & Replication', 'Veeam', '12', 'DEVICE', 20),
    ('Jira Software', 'Atlassian', 'Data Center 9', 'USER', 80), ('Confluence', 'Atlassian', 'Data Center 8', 'USER', 80),
    ('Visual Studio Professional', 'Microsoft', '2022', 'USER', 30), ('IntelliJ IDEA Ultimate', 'JetBrains', '2024', 'USER', 25),
    ('Zabbix', 'Zabbix', '7.0', 'DEVICE', 0), ('Splunk Enterprise', 'Splunk', '9.2', 'DEVICE', 2), ('SQL Server Standard', 'Microsoft', '2022', 'DEVICE', 4),
    ('Tableau Creator', 'Salesforce', '2024', 'USER', 10), ('Zoom Workplace', 'Zoom', '', 'USER', 100), ('Slack Business+', 'Salesforce', '', 'USER', 0),
    ('Windows 11 Enterprise', 'Microsoft', '23H2', 'DEVICE', 300),
]

# (name, server index in the SRV list, 0-based): middleware runs on a server
MIDDLEWARE = [
    ('Apache HTTP Server 2.4 (웹1)', 0), ('Apache HTTP Server 2.4 (웹2)', 1), ('WebtoB 5 (웹1)', 0), ('WebtoB 5 (웹2)', 1),
    ('JEUS 8 (WAS1)', 2), ('JEUS 8 (WAS2)', 3), ('Apache Tomcat 10 (WAS1)', 2), ('Apache Tomcat 10 (개발)', 18),
    ('JBoss EAP 8 (그룹웨어)', 14), ('WebLogic 14c (ERP)', 13), ('Redis 7 (세션)', 3), ('Apache Kafka 3.7 (로그)', 11),
    ('RabbitMQ 3.13 (배치)', 12), ('Elasticsearch 8 (검색)', 19), ('IBM MQ 9.3 (ERP 연계)', 13), ('Nginx 1.26 (개발)', 18),
    ('Microsoft Exchange Server 2019', 6), ('Microsoft IIS 10 (그룹웨어)', 14), ('Tmax AnyLink 7 (연계)', 12), ('Kubernetes 1.30 (개발)', 18),
]
# (database name, DBMS, server index): database instances; the DB servers host most of them
DATABASES = [
    ('ERP 운영 DB', 'Oracle Database 19c', 4), ('ERP 대기 DB', 'Oracle Database 19c', 5), ('인사 DB', 'Oracle Database 19c', 4),
    ('회계 DB', 'Tibero 7', 13), ('그룹웨어 DB', 'MySQL 8.0', 14), ('홈페이지 DB', 'PostgreSQL 16', 4), ('고객 포털 DB', 'PostgreSQL 16', 5),
    ('배치 DB', 'Microsoft SQL Server 2022', 12), ('메일 아카이브 DB', 'Microsoft SQL Server 2022', 6), ('모니터링 DB', 'PostgreSQL 16', 10),
    ('로그 분석 DB', 'MariaDB 11', 11), ('개발 DB', 'PostgreSQL 16', 18), ('테스트 DB', 'Oracle Database 19c', 18),
    ('DW(분석) DB', 'Oracle Database 19c', 5), ('결재 DB', 'Tibero 7', 14), ('보안 로그 DB', 'MariaDB 11', 11),
    ('자산 관리 DB', 'PostgreSQL 16', 4), ('검색 색인 메타 DB', 'MySQL 8.0', 19), ('백업 카탈로그 DB', 'Microsoft SQL Server 2022', 9),
    ('세션 저장 DB', 'MongoDB 7', 3),
]

INCIDENTS = [
    ('메일 발송 지연', '오전 9시부터 외부 메일 발송이 30분 이상 지연됩니다.', 2, 1), ('ERP 로그인 오류', '일부 사용자가 ERP 로그인 시 세션 오류가 발생합니다.', 1, 2),
    ('3층 무선 접속 불가', '3층 회의실에서 사내 무선망 접속이 되지 않습니다.', 2, 2), ('그룹웨어 결재 화면 느림', '결재함 조회에 10초 이상 걸립니다.', 2, 3),
    ('VPN 접속 끊김', '재택 근무자 VPN 연결이 10분마다 끊깁니다.', 2, 2), ('프린터 출력 불가(4층)', '4층 공용 복합기 출력 대기열이 멈췄습니다.', 3, 3),
    ('파일 서버 용량 부족', '부서 공유 폴더 저장 시 용량 부족 오류가 납니다.', 2, 2), ('백업 작업 실패', '야간 DB 백업 작업이 실패로 끝났습니다.', 1, 2),
    ('웹 사이트 응답 지연', '대외 홈페이지 응답 시간이 평소의 3배입니다.', 1, 1), ('노트북 블루스크린', '업무용 노트북이 부팅 중 블루스크린이 발생합니다.', 3, 2),
]
# per incident index: how far to progress (0 new, 1 assigned, 2 in progress, 3 resolved, 4 closed)
INCIDENT_STEPS = [4, 3, 2, 2, 1, 1, 0, 3, 2, 0]
PROBLEMS = [
    ('메일 발송 지연 반복', 'MTA 큐 적체가 주 2회 이상 반복됩니다.'), ('ERP 세션 만료 오류', 'WAS 세션 복제 설정 오류로 추정됩니다.'),
    ('무선 AP 간헐 재부팅', '펌웨어 버그로 AP가 재부팅됩니다.'), ('야간 백업 실패 반복', '백업 창 내 작업이 끝나지 않습니다.'),
    ('VPN 세션 끊김', '세션 타임아웃 정책 불일치로 추정됩니다.'), ('홈페이지 응답 지연', 'DB 인덱스 누락 의심.'),
    ('파일 서버 용량 급증', '중복 파일과 오래된 데이터가 누적됩니다.'), ('그룹웨어 성능 저하', '결재 조회 쿼리가 느립니다.'),
    ('프린터 대기열 정지', '드라이버 버전 혼재가 원인으로 보입니다.'), ('노트북 블루스크린 반복', '특정 모델 그래픽 드라이버 문제입니다.'),
]
PROBLEM_STEPS = [3, 2, 2, 1, 1, 1, 0, 0, 0, 4]  # 0 new, 1 analysis, 2 known error, 3 resolved, 4 closed
CHANGES = [
    ('메일 서버 큐 설정 변경', 'NORMAL'), ('WAS 세션 복제 설정 변경', 'NORMAL'), ('무선 AP 펌웨어 업그레이드', 'NORMAL'),
    ('백업 정책 변경', 'STANDARD'), ('VPN 타임아웃 정책 변경', 'STANDARD'), ('홈페이지 DB 인덱스 추가', 'EMERGENCY'),
    ('파일 서버 용량 증설', 'NORMAL'), ('그룹웨어 DB 튜닝', 'NORMAL'), ('프린터 드라이버 일괄 배포', 'STANDARD'), ('방화벽 정책 정비', 'NORMAL'),
]
CHANGE_SUBMIT = {0, 2, 3, 4, 6, 8}
CHANGE_SCHEDULE = {3, 4, 8}  # standard changes: no approval round, scheduled straight after assessment
RELEASES = [
    'ERP 1분기 정기 배포', '그룹웨어 v5.2', '홈페이지 개편 1차', '모바일 앱 3.0', '인사 시스템 패치', '보안 정책 일괄 적용',
    '사내 포털 개선', '메일 시스템 업그레이드', '백업 체계 개선', '네트워크 장비 OS 업데이트',
]
RELEASE_STEPS = [2, 2, 1, 1, 1, 0, 0, 0, 0, 0]  # 0 planning, 1 build, 2 deployment
RELEASE_CHANGE = [3, 4, 8, 0, 1, 2, 5, 6, 7, 9]  # index into CHANGES; deployment needs a scheduled change
KNOWLEDGE = [
    ('VPN 접속이 자주 끊길 때', 'VPN 연결이 10분마다 끊김', '세션 타임아웃 정책', 'VPN 클라이언트를 최신으로 업데이트하고 재접속합니다.', 'FAQ', 'PUBLIC'),
    ('프린터 대기열 초기화 방법', '출력이 대기 상태에서 멈춤', '스풀러 정지', '인쇄 스풀러 서비스를 재시작합니다.', 'FAQ', 'PUBLIC'),
    ('무선망 접속 설정', '사내 무선망에 연결되지 않음', '인증서 미설치', '포털에서 무선 인증서를 내려받아 설치합니다.', 'FAQ', 'PUBLIC'),
    ('메일 용량 정리 방법', '메일함 용량 초과 경고', '보관 용량 초과', '오래된 메일을 보관함으로 옮깁니다.', 'FAQ', 'PUBLIC'),
    ('비밀번호 초기화 절차', '로그인 5회 실패로 잠김', '계정 잠금 정책', '셀프서비스 포털에서 본인 인증 후 초기화합니다.', 'FAQ', 'PUBLIC'),
    ('메일 발송 지연(알려진 오류)', '외부 메일 발송 30분 이상 지연', 'MTA 큐 적체', '큐 재처리 후 동시 연결 수를 늘립니다.', 'KEDB', 'INTERNAL'),
    ('ERP 세션 오류(알려진 오류)', 'ERP 로그인 후 세션 오류', 'WAS 세션 복제 설정', 'WAS 재기동으로 임시 조치합니다.', 'KEDB', 'INTERNAL'),
    ('백업 실패 조치', '야간 백업 작업 실패', '백업 창 초과', '대상 분할 후 수동 재실행합니다.', 'KEDB', 'INTERNAL'),
    ('무선 AP 재부팅 대응', 'AP 간헐 재부팅', '펌웨어 버그', '권고 펌웨어로 업그레이드합니다.', 'KEDB', 'INTERNAL'),
    ('블루스크린 발생 시 조치', '노트북 부팅 중 블루스크린', '그래픽 드라이버', '안전 모드에서 드라이버를 재설치합니다.', 'KEDB', 'INTERNAL'),
]
REQUESTS = [
    ('업무용 노트북 교체', '배터리 수명 저하로 교체 요청합니다.'), ('모니터 추가 지급', '듀얼 모니터 작업이 필요합니다.'),
    ('신규 입사자 PC 준비', '다음 주 월요일 입사자 2명분입니다.'), ('VPN 계정 신청', '재택 근무용 VPN 계정이 필요합니다.'),
    ('공유 폴더 권한 요청', '재무팀 공유 폴더 읽기 권한이 필요합니다.'), ('소프트웨어 설치 요청', 'AutoCAD 설치를 요청합니다.'),
    ('메일 그룹 생성', '프로젝트 메일 그룹을 만들어 주십시오.'), ('회의실 화상장비 점검', '7층 회의실 카메라 점검 요청입니다.'),
    ('휴대폰 업무 앱 설정', '그룹웨어 모바일 앱 설정을 도와주십시오.'), ('외부 저장장치 사용 승인', '고객 자료 전달용 USB 사용 승인이 필요합니다.'),
]


class Loader:
    def __init__(self, operator, requester, loader):
        self.operator, self.requester, self.loader = operator, requester, loader
        self.request_id = uuid.uuid4()
        self.counts = {}

    def call(self, actor, op, data, target=None):
        body, _ = s.execute(actor, op, data, f'sample:{uuid.uuid4().hex}', self.request_id, target)
        return body

    def count(self, key, n=1):
        self.counts[key] = self.counts.get(key, 0) + n

    # --- IT asset management ---
    def hardware(self):
        servers = []
        for prefix, ci_type, label, items, location in HARDWARE:
            for i, (name, maker, model) in enumerate(items, 1):
                no = f'{prefix}-{i:04d}'
                asset = self.call(self.loader, 'asset_create', {
                    'asset_no': no, 'name': name, 'model': model, 'manufacturer': maker, 'serial_number': f'SAMPLE-{no}',
                    'location': location, 'portal_visible': False, 'reason': REASON})
                ci = self.call(self.loader, 'cmdb_ci_create', {
                    'ci_no': f'CI-{no}', 'name': name, 'type': ci_type, 'serial_number': f'SAMPLE-{no}', 'asset_id': asset['id'], 'reason': REASON})
                if ci_type == 'SERVER': servers.append(ci)
                self.count(label)
        core = self.call(self.loader, 'cmdb_ci_create', {'ci_no': 'CI-SVC-0001', 'name': '사내 업무 서비스', 'type': 'SERVICE', 'reason': REASON})
        from .models import ConfigurationItem
        nw = ConfigurationItem.objects.get(organization=self.loader.organization, ci_no='CI-NW-0003')
        stg = ConfigurationItem.objects.get(organization=self.loader.organization, ci_no='CI-STG-0001')
        for server in servers[:6]:
            self.relate(core['id'], server['id'], 'DEPENDS_ON')
        for server in servers:
            self.relate(server['id'], str(nw.id), 'CONNECTS_TO')
            self.relate(server['id'], str(stg.id), 'USES')
        return servers

    def relate(self, source, target, kind):
        self.call(self.loader, 'cmdb_relation', {'action': 'ADD', 'source_id': source, 'target_id': target, 'type': kind, 'reason': REASON})

    def software(self, servers):
        year = timezone.localdate().year
        for i, (name, publisher, version, metric, quantity) in enumerate(SOFTWARE, 1):
            product = self.call(self.loader, 'sam_product', {'publisher': publisher, 'name': name, 'version': version, 'metric': metric,
                                                             'expected_version': 0, 'reason': REASON})
            if quantity:
                self.call(self.loader, 'sam_entitlement', {'product_id': product['id'], 'quantity': quantity, 'starts_on': f'{year}-01-01',
                                                           'ends_on': f'{year}-12-31', 'reference': f'SAMPLE-LIC-{i:03d}',
                                                           'expected_version': 0, 'reason': REASON})
            ci = self.call(self.loader, 'cmdb_ci_create', {'ci_no': f'CI-SW-{i:04d}', 'name': f'{publisher} {name} {version}'.strip(),
                                                           'type': 'SOFTWARE', 'reason': REASON})
            if metric == 'DEVICE': self.relate(ci['id'], servers[(i - 1) % len(servers)]['id'], 'RUNS_ON')
            self.count('소프트웨어(SW)')

    def middleware(self, servers):
        for i, (name, server) in enumerate(MIDDLEWARE, 1):
            ci = self.call(self.loader, 'cmdb_ci_create', {'ci_no': f'CI-MW-{i:04d}', 'name': name, 'type': 'MIDDLEWARE', 'reason': REASON})
            self.relate(ci['id'], servers[server]['id'], 'RUNS_ON')
            self.count('미들웨어(MW)')

    def databases(self, servers):
        for i, (name, dbms, server) in enumerate(DATABASES, 1):
            ci = self.call(self.loader, 'cmdb_ci_create', {'ci_no': f'CI-DB-{i:04d}', 'name': f'{name} ({dbms})', 'type': 'DATABASE', 'reason': REASON})
            self.relate(ci['id'], servers[server]['id'], 'RUNS_ON')
            self.count('데이터베이스(DB)')

    # --- IT service management ---
    def itsm(self, group, servers):
        incidents = self.incidents(group)
        problems = self.problems(group, incidents)
        self.releases(self.changes(group, problems, servers))

    def incidents(self, group):
        out = []
        for (title, body, impact, urgency), step in zip(INCIDENTS, INCIDENT_STEPS):
            t = self.call(self.requester, 'create', {'title': title, 'description': body, 'impact': impact, 'urgency': urgency})
            tid = s.identifier(t['id'])
            if step >= 1:
                t = self.call(self.operator, 'assign', {'group_id': str(group.id), 'assignee_id': str(self.operator.id),
                                                        'expected_version': t['version']}, tid)
            for action, n in (('START', 2), ('RESOLVE', 3), ('CLOSE', 4)):
                if step >= n:
                    data = {'action': action, 'expected_version': t['version']}
                    if action == 'RESOLVE': data['resolution'] = '원인 조치 후 정상 동작을 확인했습니다.'
                    t = self.call(self.operator, 'transition', data, tid)
            out.append(t)
            self.count('장애')
        return out

    def problems(self, group, incidents):
        out = []
        for i, ((title, body), step) in enumerate(zip(PROBLEMS, PROBLEM_STEPS)):
            pr = self.call(self.operator, 'prb_create', {'title': title, 'description': body, 'priority': 2 + i % 3, 'group_id': str(group.id),
                                                         'assignee_id': str(self.operator.id), 'incident_ids': [incidents[i]['id']]})
            pid = s.identifier(pr['id'])
            plan = [('START', 1, {}), ('KNOWN_ERROR', 2, {'root_cause': '분석 결과 설정 오류로 확인했습니다.', 'workaround': '서비스 재기동으로 임시 조치합니다.'}),
                    ('RESOLVE', 3, {'resolution': '근본 원인을 제거했습니다.'}), ('CLOSE', 4, {})]
            for action, n, extra in plan:
                if step >= n:
                    pr = self.call(self.operator, 'prb_action', {'action': action, 'expected_version': pr['version'], **extra}, pid)
            out.append(pr)
            self.count('문제')
        return out

    def changes(self, group, problems, cis):
        now = timezone.now()
        out = []
        for i, (title, kind) in enumerate(CHANGES):
            start = now + timedelta(days=3 + i)
            c = self.call(self.operator, 'chg_create', {
                'title': title, 'description': f'{title} 작업입니다.', 'type': kind, 'impact': 1 + i % 3, 'likelihood': 1 + (i + 1) % 3,
                'group_id': str(group.id), 'assignee_id': str(self.operator.id), 'problem_id': problems[i]['id'] if i < 8 else None,
                'ci_ids': [cis[i]['id']], 'planned_start': start.isoformat(), 'planned_end': (start + timedelta(hours=2)).isoformat(),
                'implementation_plan': '1. 사전 점검 2. 설정 적용 3. 동작 확인', 'backout_plan': '변경 전 설정 백업본으로 복원',
                'test_plan': '주요 기능 점검표에 따라 확인'})
            if i in CHANGE_SUBMIT:
                c = self.call(self.operator, 'chg_action', {'action': 'SUBMIT', 'expected_version': c['version']}, s.identifier(c['id']))
            if i in CHANGE_SCHEDULE:
                c = self.call(self.operator, 'chg_action', {'action': 'SCHEDULE', 'expected_version': c['version']}, s.identifier(c['id']))
            out.append(c)
            self.count('변경')
        return out

    def releases(self, changes):
        now = timezone.now()
        for i, (name, step) in enumerate(zip(RELEASES, RELEASE_STEPS)):
            start = now + timedelta(days=7 * (i + 1))
            r = self.call(self.operator, 'rel_create', {'name': name, 'description': f'{name} 릴리스입니다.', 'planned_start': start.isoformat(),
                                                        'planned_end': (start + timedelta(days=1)).isoformat()})
            rid = s.identifier(r['id'])
            r = self.call(self.operator, 'rel_change', {'change_id': changes[RELEASE_CHANGE[i]]['id'], 'expected_version': r['version']}, rid)
            for action, n in (('BUILD', 1), ('DEPLOY', 2)):
                if step >= n:
                    r = self.call(self.operator, 'rel_action', {'action': action, 'expected_version': r['version']}, rid)
            self.count('릴리스')

    def knowledge(self):
        for i, (title, symptom, cause, resolution, kind, audience) in enumerate(KNOWLEDGE):
            a = self.call(self.operator, 'kb_create', {'kind': kind, 'title': title, 'symptom': symptom, 'cause': cause, 'resolution': resolution,
                                                       'keywords': title.split()[0], 'category': '예시', 'audience': audience})
            if i < 8:
                self.call(self.operator, 'kb_action', {'action': 'PUBLISH', 'expected_version': a['version']}, s.identifier(a['id']))
            self.count('지식')

    def requests(self, group):
        from .models import CatalogItem, CatalogVersion, ProcessBinding
        org = self.operator.organization
        if ProcessBinding.objects.filter(organization=org, menu_key='service-request').exists():
            # Service requests run through the organization's bound workflow (e.g. the SR standard process):
            # submit on its published catalog with that screen's fields, as a requester in its audience.
            version = CatalogVersion.objects.filter(organization=org, item__code='SR_STANDARD_REQUEST').order_by('-version').first()
            requester = Person.objects.filter(organization=org, user__username='user1', active=True).first()
            if not version or not requester:
                s.fail('SR_WORKFLOW_BOUND', '서비스 요청이 워크플로우로 연결되어 있으나 표준 요청 카탈로그(SR_STANDARD_REQUEST)·요청자(user1)가 없습니다.')
            categories = ['장비', '장비', '장비', '계정', '권한', '소프트웨어', '계정', '장비', '소프트웨어', '기타']
            for (title, body), category in zip(REQUESTS, categories):
                self.call(requester, 'req_create', {'catalog_version_id': str(version.id), 'values': {
                    'title': f'[예시] {title}', 'category': category, 'service_system': '사내 IT', 'request_priority': 2, 'description': body}})
                self.count('서비스 요청')
            return
        if not CatalogItem.objects.filter(organization=org, code='SAMPLE-IT').exists():
            self.call(self.operator, 'catalog_publish', {
                'code': 'SAMPLE-IT', 'name': 'IT 일반 요청(예시)', 'description': '장비·계정·권한·소프트웨어 등 일반 IT 요청을 접수합니다.',
                'fulfillment_group_id': str(group.id), 'approval_required': False, 'approver_id': None, 'public_to_org': True,
                'audience_group_ids': [], 'available': True, 'expected_version': 0,
                'fields': [{'key': 'subject', 'label': '요청 제목', 'type': 'text', 'required': True},
                           {'key': 'detail', 'label': '요청 내용', 'type': 'textarea', 'required': True}]})
        version = CatalogItem.objects.get(organization=org, code='SAMPLE-IT').versions.order_by('-version').first()
        for title, body in REQUESTS:
            self.call(self.requester, 'req_create', {'catalog_version_id': str(version.id), 'values': {'subject': title, 'detail': body}})
            self.count('서비스 요청')


def _loader_person(org):
    user = get_user_model().objects.create_user(username=LOADER)
    user.set_unusable_password(); user.save()
    person = Person.objects.create(organization=org, user=user, display_name='예시 데이터 적재')
    for role in LOADER_ROLES: RoleGrant.objects.create(organization=org, person=person, role=role)
    return person


def _done(org):
    """Which sections already exist, by a record each section creates first (so a later run fills only the rest)."""
    from .models import Asset, ConfigurationItem, KnowledgeArticle, Problem, Ticket
    ci = set(ConfigurationItem.objects.filter(organization=org, ci_no__in=['CI-SW-0001', 'CI-MW-0001', 'CI-DB-0001']).values_list('ci_no', flat=True))
    return {
        'hardware': Asset.objects.filter(organization=org, asset_no='SRV-0001').exists(),
        'software': 'CI-SW-0001' in ci, 'middleware': 'CI-MW-0001' in ci, 'database': 'CI-DB-0001' in ci,
        'itsm': Problem.objects.filter(organization=org, title=PROBLEMS[0][0]).exists(),
        'knowledge': KnowledgeArticle.objects.filter(organization=org, title=KNOWLEDGE[0][0]).exists(),
        'requests': Ticket.objects.filter(organization=org, title=f'[예시] {REQUESTS[0][0]}').exists()
                    or Ticket.objects.filter(organization=org, service_request__catalog_version__item__code='SAMPLE-IT').exists(),
    }


def load(operator, requester):
    """Load the sample set into operator's organization, section by section.

    Each section is atomic on its own: a section whose first record exists is skipped, and a failing section is
    rolled back and reported while the others are kept. Returns counts, skipped sections and errors.
    """
    from .models import ConfigurationItem
    org = operator.organization
    if requester.organization_id != org.id: s.fail('INVALID_REQUESTER', '요청자는 운영자와 같은 조직이어야 합니다.')
    group = Group.objects.filter(organization=org, active=True, triage=True, membership__person=operator).first()
    if not group: s.fail('INVALID_OPERATOR', '운영자는 접수 그룹(triage)의 구성원이어야 합니다.')
    with transaction.atomic():
        person = Person.objects.filter(organization=org, user__username=LOADER).first() or _loader_person(org)
    loader = Loader(operator, requester, person)
    done, errors = _done(org), []

    def servers():
        return [{'id': str(i)} for i in ConfigurationItem.objects.filter(organization=org, ci_no__in=[f'CI-SRV-{n:04d}' for n in range(1, 21)])
                .order_by('ci_no').values_list('id', flat=True)]

    sections = [
        ('hardware', lambda: loader.hardware()),
        ('software', lambda: loader.software(servers())),
        ('middleware', lambda: loader.middleware(servers())),
        ('database', lambda: loader.databases(servers())),
        ('itsm', lambda: loader.itsm(group, servers())),
        ('knowledge', loader.knowledge),
        ('requests', lambda: loader.requests(group)),
    ]
    for name, run_section in sections:
        if done[name]: continue
        if name in ('software', 'middleware', 'database', 'itsm') and len(servers()) < 20:
            errors.append({'section': name, 'code': 'NEEDS_SERVERS', 'message': '서버 예시 데이터가 없어 건너뜁니다.'}); continue
        before = dict(loader.counts)
        try:
            with transaction.atomic(): run_section()
        except s.BusinessError as exc:
            loader.counts = before
            errors.append({'section': name, 'code': exc.code, 'message': exc.message})
    return {'counts': loader.counts, 'skipped': [k for k, v in done.items() if v], 'errors': errors}
