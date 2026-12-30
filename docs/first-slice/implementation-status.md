# 구현 현황

기준일: 2026-12-20, 구현 기준 main `10a5c00` (PR #56까지). 이전 기준 2026-12-16. 상태: 실제 실행 가능한 MVP. 운영 출시 또는 Maximo IT 동등성 검증 완료가 아닙니다.
기능 ID별 상태는 [기능 대응표의 구현 상태 요약](../maximo-feature-matrix.md#구현-상태-요약-2026-12-20), 남은 과제는 [로드맵의 최종 완성 계획](../roadmap.md#최종-완성-계획-klm고객-확정no-2026-12-20)을 봅니다. [구성 개선 진행 기록](../configuration-upgrade-status.md)은 2026-11-16 시점 기록이고, [산출물 목록](../deliverables/README.md)은 2026-12-25 기준입니다.

| 영역 | 구현 |
|---|---|
| 인증 | 비밀번호 로그인·로그아웃, 서버 세션·CSRF, 비활성 계정 차단, TOTP MFA·복구 코드, 계정 잠금·IP 시도 제한, **OIDC SSO(2026-12-13)** |
| 접근 | 조직·부서·그룹·역할, 그룹 수명주기와 접수 배정 방식(2026-12-25, [ADR-069](../adr/069-work-groups.md)), 사용자 정의 역할·위임, 메뉴·데이터 범위, 권한 변경 시 세션 재검증 |
| 보안 정책 | 비밀번호·로그인·세션·계정·관리자 접근·감사 정책, 개인정보 분리 저장·마스킹·접근 이력 |
| 장애 | 등록·목록·조회·접수·처리·대기·종료·재처리 요청([ADR-064](../adr/064-process-stages.md), 2026-12-23) |
| 서비스 요청 | 카탈로그·동적 양식, 부서 승인→접수·배정→조치→사용자 확인→종료 표준 프로세스, 만족도, 단계 버튼·만족도조사완료·미응답 자동 종료([ADR-064](../adr/064-process-stages.md), 2026-12-23) |
| SLA·SLM | 버전 고정 정책·업무 달력(2026-2027 공휴일), 응답·해결 시계, 임박·초과 알림, 적기처리율 KPI |
| 알림 | 앱 알림함 + **이메일·카카오워크·Slack·Teams·서명 웹훅 발송(2026-12-13)** |
| 자산 | 등록·정정·입고 확인·지급·반납·이동·폐기, 요청 연결·변경 이력 |
| 구매·재고·계약 | 지정 구매 승인·발주·부분 입고, 계약 한도, 창고 재고·이동·출고·자산 연동, **재고 실사·공급업체 반품·계약 갱신/만료 알림·비용 현황(2026-12-13, [ADR-009](../adr/009-asset-lifecycle-completion.md))** |
| ITSM 업무 처리 | **작업그룹 할당·담당 접수·담당자 이관(사유·이력), 대결(위임자 담당 건 처리), 프로세스 이관(서비스요청→장애·변경, 장애→변경·문제, 문제→변경)(2026-12-15, [명세](../itsm-process-handling.md)); 변경 유형별 프로세스·작업지시·CI 변경 예약 반영·CI 프로세스 이력(2026-12-15, [ADR-019](../adr/019-change-types-work-orders-ci-updates.md)); 지식관리(FAQ·KEDB)·장애 전파(2026-12-15, [ADR-020](../adr/020-knowledge-and-incident-broadcast.md)); 서비스수준관리(SLA 계약 차수·KPI Pool·월 실적·종합점수)(2026-12-15, [ADR-021](../adr/021-service-level-management.md)); 처리 단계 표시·단계별 댓글·소요시간·요청 우선순위·자동 할당·피드백(2026-12-15, [ADR-022](../adr/022-service-desk-common-functions.md)); 메일·이벤트 접수 채널·CI 기본항목/유형별 속성·요청 유형·CI별 통계(2026-12-15, [ADR-023](../adr/023-intake-channels-ci-attributes-statistics.md), 실제 메일 서버·모니터링 도구 연결 미검증); 접수 어댑터 플러그인(Alertmanager·Zabbix·메일 원문)(2026-12-15, [ADR-024](../adr/024-intake-adapter-plugins.md)); 문자 알림 채널·CTI 발신자 조회(2026-12-15, [ADR-025](../adr/025-sms-channel-and-cti-lookup.md), 실제 게이트웨이·교환기 미검증); 그룹웨어 결재 연계(2026-12-15, [ADR-026](../adr/026-groupware-approval-bridge.md), 실제 그룹웨어 미검증); Jenkins·GitHub Actions 배포 파이프라인 연계(작업지시에서 실행, 서명 회신 기록)(2026-12-15, [ADR-027](../adr/027-deployment-pipelines.md), 실제 도구 미검증); CI 자동 수집기·수집 어댑터(Ansible·AWS EC2·Kubernetes)(2026-12-15, [ADR-028](../adr/028-discovery-collectors.md), 실제 도구 미검증); 웹 문서함·문서 뷰어(2026-12-15, [ADR-029](../adr/029-web-document-box.md)), ITSM 규칙 테이블(우선순위 매트릭스·이관 경로, [ADR-030](../adr/030-itsm-rule-tables.md)), 보고서 디자이너([ADR-031](../adr/031-report-designer.md)), 실시간 SLM([ADR-032](../adr/032-realtime-slm.md)), 연계 운영 콘솔(연계별 상태·실패 건 재처리, 2026-12-16, [ADR-033](../adr/033-integration-operations-console.md)), 연동 샌드박스(실제 SMTP·OIDC·Alertmanager·HTTPS 프로토콜 검증, 2026-12-16, [ADR-034](../adr/034-integration-sandbox.md), 고객 시스템은 미검증), 운영 점검(`/healthz`·`/readyz`·`/metrics`, 백업 복원 리허설, CI 보안 점검, 2026-12-16, [ADR-035](../adr/035-operations-readiness.md), 운영 하드웨어 성능은 미측정), 범용 결정 테이블(우선순위·자동 할당 부하 분산·이관 허용, 2026-12-16, [ADR-036](../adr/036-decision-tables.md)), 예약 작업 콘솔(작업별 주기·중지·즉시 실행·실행 기록·워커 생존 신호, 2026-12-16, [ADR-037](../adr/037-scheduled-job-console.md)), 객체 구조·발행 채널(업무 객체 변경을 외부 시스템으로 웹훅 발행, 2026-12-16, [ADR-038](../adr/038-object-structures-publish-channels.md), 실제 수신 시스템 미검증), 외부 시스템·공통 수신 게이트(수신 경로 일괄 중지·허용 네트워크·호출 기록, 2026-12-20, [ADR-039](../adr/039-external-systems-inbound-gate.md)), 시작 센터(역할별 홈·포틀릿, 2026-12-20, [ADR-040](../adr/040-start-centers.md); 시스템 현황 영역·지표 묶음·업무 메뉴·카드형 바로가기·머리 버튼·패키지·시각 편집기·보고서/실시간 SLA 포틀릿, 표준 대시보드 패키지 `DASHBOARD_STD`로 통합 홈·시스템 현황 전환(기존 화면 `?classic=1`), 2026-12-21, [ADR-060](../adr/060-dashboards-as-start-centers.md)), 보고서 디자이너 확장(확장 속성·관계 속성·교차표·Excel, 2026-12-20, [ADR-041](../adr/041-report-designer-extensions.md)), 표준 패키지·버전 비교·업그레이드 충돌 표시(2026-12-20, [ADR-042](../adr/042-standard-packages.md)), 노코드 실증 앱 2종(접근권한 신청·보안 취약점 조치, 2026-12-20, [실증 기록](../no-code-pilot-apps.md)), 조건식 현재 사용자 비교·본인 건만 보기·선택 항목 기본값(2026-12-20, [ADR-043](../adr/043-current-user-conditions-and-defaults.md)), 앱 역할로 화면 액션·값 변경 허용(2026-12-20, [ADR-044](../adr/044-app-roles-grant-object-actions.md)), 사용자 객체 상태 머신(상태 속성·전이·역할·조건, 2026-12-20, [ADR-045](../adr/045-custom-object-state-machine.md)), 표준 패키지 워크플로 검토 설치·실증 앱 2.0 흐름 패키지(2026-12-20, [ADR-046](../adr/046-reviewed-workflows-in-standard-packages.md)), 동시 사용자 부하 시험 도구·장애 10만 건 100명 측정·목록 병목 개선(2026-12-20, [ADR-047](../adr/047-load-test-and-hot-path-fixes.md), 운영 사양 미측정), 무중단 업그레이드(마이그레이션 안전성 검사·종료 전 drain·이중화 참조 구성, 2026-12-20, [ADR-048](../adr/048-rolling-upgrade-and-ha.md), 컨테이너 실제 기동 미검증), 보안 동적 점검·정적 분석 게이트·개인정보 접속기록 화면(2026-12-20, [ADR-049](../adr/049-security-testing-and-privacy-access-log.md), 외부 기관 진단 미검증), 설치 점검·초기 구축 데이터 적재(2026-12-20, [ADR-050](../adr/050-install-check-and-initial-load.md)), 유사 건·지식·담당자 추천(점수·근거·채택 기록, 2026-12-20, [ADR-051](../adr/051-recommendations.md), 외부 AI 미연결), Teams·Slack 양방향 ChatOps(2026-12-20, [ADR-052](../adr/052-two-way-chatops.md), 실제 워크스페이스 미검증), 취약점 점검 결과 수신·조치 앱 자동 등록(2026-12-20, [ADR-053](../adr/053-vulnerability-feeds.md), 실제 스캐너 미검증), 시연용 예시 데이터 적재(프로세스별 10건·자산 유형별 20건, 2026-12-21, [ADR-054](../adr/054-sample-data.md)), 워크플로우로 설정하는 단계별 액션(이관·전파·작업 지시·지식 버튼, 2026-12-22, [ADR-063](../adr/063-stage-actions.md))** |
| 변경 통제 | **문제·알려진 오류, 변경 요청(표준·일반·긴급)·위험도·CAB 승인·동결 기간·CI 일정 충돌·결과·사후 검토, 릴리스 게이트(2026-12-13, [명세](../change-management.md))**, 단계 버튼(접수·계획완료·승인·처리완료·검토완료, 2026-12-23) |
| 소프트웨어·보고서·인사 | **설치 소프트웨어 정규화·사용권·할당·라이선스 대사, 고정 데이터셋 보고서·예약 실행·CSV, 인사 입사·이동·퇴직 연동(2026-12-13, [ADR-010](../adr/010-sam-reports-hr-sync.md))** |
| CI | 조회·상세·장애 연결/해제, 대상별 접근 제어, **CMDB 관계·수집 출처 대사·충돌 검토·병합·영향 분석·기준선(2026-12-13, [명세](../cmdb.md))** |
| 구성 플랫폼 | 엔티티·공통코드·플러그인, 화면 디자이너, 워크플로우·결재선 버전 관리, **고정 업무 객체 확장 속성·도메인·화면/워크플로우 연결, 복합 조건식·조건부 화면, 에스컬레이션·액션·커뮤니케이션 템플릿, 위임·태스크 기한(2026-12-13, [명세](../no-code-platform.md))** |
| 메타데이터 엔진 | **카탈로그(객체·속성·관계·도메인), 시스템 객체 10종·상태 동의어 도메인 등록, 데이터베이스 구성·도메인·시스템 속성 콘솔·API, 구성 적용(실제 DDL 컬럼·테이블·색인, 값 이관·쓰기 반영), 설정형 상태 머신(전이 사용 여부·역할·조건, [ADR-012](../adr/012-configurable-state-machines.md)), 애플리케이션 디자이너·생성 화면(/apps, [ADR-013](../adr/013-application-designer.md)), 사용자 객체 자동화·보안([ADR-014](../adr/014-custom-objects-in-automation-security.md)), 구성 패키지 내보내기·가져오기([ADR-015](../adr/015-configuration-packages.md), 워크플로·결재선·화면 정의 포함 [ADR-016](../adr/016-workflow-and-screens-in-packages.md)), 시스템 앱 생성 화면(자산·CI·계약·구매 요청·발주·서비스 요청·장애·변경·문제·릴리스, 시스템 앱 10종 전부 전환, [ADR-017](../adr/017-generated-system-screens.md)), 10만 건 목록 p95 0.25초 이하([P6 측정](../perf/2026-12-14-engine-p6.md))(2026-12-14, [ADR-011](../adr/011-metadata-catalog-engine.md), [전환 계획](../metadata-engine-plan.md))** · **시스템 앱 처리 대화상자·등록/수정 양식의 이름·입력 순서·도움말·필수·숨김 설정(2026-12-21, [ADR-055](../adr/055-app-dialog-metadata.md))** · **앱 디자이너 시각 편집·저장 이력 복원([ADR-056](../adr/056-visual-application-designer.md)), 시스템 객체 세부 상태(동의어)·세부 상태 전이([ADR-057](../adr/057-status-detail-synonyms.md)), 관계 정의 기반 관련 표([ADR-058](../adr/058-relationship-related-tables.md)), 숫자·테이블·교차 도메인([ADR-059](../adr/059-numeric-table-crossover-domains.md)), 안전한 수식 기반 계산 속성·기본값·조건부 필수·검증 규칙([ADR-061](../adr/061-safe-formulas.md))(2026-12-21)** |
| 연계 | REST/SOAP/GraphQL/Webhook API 정의·게시·호출, 인증정보 암호화, 허용 호스트, 외부 호출 클라이언트 |
| IT자원 | 소스 변경·배포 현황 수신·조회 |
| 일관성 | row_version·멱등키·원자적 감사/outbox, 조직 경계 DB 트리거 |
| 워커 | API 실행 큐·워크플로우 시간 대기·태스크 기한·에스컬레이션·알림 발송, 지연 재시도·최종 실패 상태 |

기능 ID 기준으로 후보 45개 중 41개를 **부분 구현**했고, COL-01은 단방향 알림 발송만 있으며 AI-01·AI-02·SEC-01은 미구현입니다. 부분 구현을 해당 기능 전체 완료로 집계하지 않습니다. SAML·ERP 연동과 회계 전표·감가상각은 미구현이고, 외부 시스템(고객 IdP·SMTP·메신저·SMS 게이트웨이·그룹웨어·Jenkins/GitHub·모니터링·수집 도구) 연동은 모두 모의 응답으로만 시험했습니다(**실연동 미검증**).

## 검증 기록

- 2026-12-28 많은 사용자의 역할 배정(ADR-088)과 재인증 창(ADR-089): 시험 `desk/test_role_members.py`와 브라우저 E2E `test_02c` 추가. 마이그레이션 없음.
- 2026-12-28 앞의 300·500건만 고를 수 있던 선택 목록을 검색 입력으로 바꿈(ADR-090): 시험 `desk/test_lookups.py`와 E2E `test_11`·`test_14`·`test_20`. 마이그레이션 없음.
- 2026-12-28 PostgreSQL 19 전환(ADR-086): Docker 구성 3종을 19로 변경하고 16 설치본 이전 명령을 추가. CI가 19와 16에서 전체 테스트를, 이전 설치본에서 19로 올리는 과정을 확인.
- 2026-12-28 AP·DB 분리 설치 보완(ADR-087): 환경 표시, 메일·로그인 방식 설정, 표준 대시보드 자동 설치, 인터넷 없는 서버용 `--no-build`, 첫 설치 때 자체 CA 내보내기 재시도를 추가. 로컬 Docker에서 새 설치, `verify`, 다른 UID로 만든 이미지 실행, 인증서 최초 발급 3회를 확인.
- 2026-12-25 그룹 관리(ADR-069): 새 시험 13개(`desk/test_work_groups.py`)와 브라우저 E2E 1개(`test_02b`) 추가. SQLite 전체 866개 실행에서 이전 동작을 기대하던 시험 6개를 새 기준으로 고치고 앱 디자이너 중복 입력 1건을 수정한 뒤 해당 시험 통과, E2E 30개 통과, 로컬 PostgreSQL 16에서 관련 149개 통과. 전체 PostgreSQL 결과는 PR CI에 기록.
- 2026-12-13 로드맵 F단계: SAM·보고서·인사 연동 테스트 7개(`desk/test_sam_reports_hr.py`: 수집 소프트웨어 정규화·대사·재정규화, 사용자 사용권 한도·회수, 보고서 소유자 권한·예약·수신자 알림·권한 상실 시 실패, CSV 수식 무력화, 입사·이동·퇴직·재입사, 기존 사용자 연결·마지막 관리자 보호, 연계 수신 권한)와 브라우저 E2E 1개(`test_14`) 추가. SQLite 전체 436개 통과(31개 건너뜀), 로컬 PostgreSQL 16 전체 436개 통과(14개 건너뜀), E2E 14개 통과. SQLite·PostgreSQL `migrate` → `migrate desk 0029` → `migrate` 왕복과 SQLite 조직 경계 트리거 재설치 확인. 실제 인사 시스템·고객 IdP 연동은 미검증.
- 2026-12-13 로드맵 E단계: 재고 실사·공급업체 반품(수량·장비)·계약 갱신/만료 알림·비용 현황 테스트 6개(`desk/test_lifecycle.py`)와 브라우저 E2E 1개(`test_13`) 추가. SQLite 전체 428개 통과(30개 건너뜀), 로컬 PostgreSQL 16 전체 428개 실행에서 반품 3개가 원장 종류 코드 길이(10자) 초과로 실패 → 코드 `VENDOR_RET`로 수정 후 해당 테스트 재실행 통과. E2E 13개 통과. PostgreSQL `migrate desk 0028` 왕복, SQLite `migrate desk 0027` 왕복 확인.
- 2026-12-13 로드맵 D단계: CMDB 테스트 5개(`desk/test_cmdb.py`: 출처 우선순위·식별·충돌 반영/기각, 식별 모호·중복 병합, 영향 분석·변경 위험도 보정, 기준선 비교·화면, 연동 수신)와 브라우저 E2E 1개(`test_12`) 추가. SQLite 전체 420개 통과(28개 건너뜀), 로컬 PostgreSQL 16 전체 420개 통과(11개 건너뜀), E2E 12개 통과, PostgreSQL·SQLite `migrate` → `migrate desk 0027` → `migrate` 왕복 확인.
- 2026-12-13 로드맵 C단계: 조건식→DB 질의 변환 테스트(`desk/test_condition_query.py`, 단일·복합 식 25종을 Python 평가와 대조, DB 페이지 처리), 기존 장애 목록·API의 ROW 제한, 인바운드 생성(CSV·API) 테스트 추가. SQLite 전체 415개 통과(28개 건너뜀), 로컬 PostgreSQL 16 전체 415개 통과(11개 건너뜀), 브라우저 E2E 11개 통과.
- 2026-12-13 로드맵 B단계: 문제·변경·릴리스 테스트 14개와 브라우저 E2E 1개(`test_11`) 추가. SQLite 전체 409개 통과(27개 건너뜀).
- 2026-12-13 로드맵 A단계: 브라우저 E2E 10개(`desk/test_e2e_browser.py`, 로그인·장애 수명주기·댓글 공개 범위·중복 제출·서비스 요청 승인·자산 등록·콘솔 차단·노코드 속성/목록·7개 역할 메뉴 순회)가 로컬 Chromium에서 통과. 실연동 점검 명령 `check_integrations` 추가(모의 응답 테스트 3개). 실제 고객 IdP·메신저·SMTP 시험은 계정 발급 전이라 미검증. 절차는 [E2E·실연동 인수 시험](../e2e-and-integration-acceptance.md).
- 2026-12-13 노코드 1~4단계(PR #5): SQLite 382개 통과(PostgreSQL 전용 17개 건너뜀), 로컬 PostgreSQL 16에서 382개 전체 통과 및 `migrate` → `migrate desk zero` → `migrate` 확인. 브라우저 수동 확인은 미검증.
- 2026-12-13 자동 테스트: SQLite 351개 실행·통과(PostgreSQL 전용 17개 건너뜀), 로컬 PostgreSQL 16에서 351개 전체 통과. 알림·SSO 신규 24개 포함.
- 2026-11-04 기록: SQLite 153개 중 140개 통과, PostgreSQL 전용 13개 별도. 실제 Chromium으로 장애 접수→배정→처리→종료 흐름 확인.
- 알림·SSO는 자동 테스트에서 외부 전송부(SMTP 제외)와 IdP 응답을 모의 처리했습니다. 실제 고객 SMTP·메신저·IdP와의 연동 시험은 **미검증**입니다.

세부 실행은 [개발 안내](../development.md), 결정은 [ADR-001](../adr/001-application-stack.md)을 참조합니다.

추가 구현의 시간 규칙·API·주기 실행 조건·제한은 [SLA 명세](../sla.md)를 참조하십시오. 브라우저에서 달력·정책 게시, 자동 적용, 시계 정지·재개와 알림 확인을 검증했습니다.

카탈로그·서비스 요청·승인 범위와 검증은 [추가 명세](../service-requests.md)를 참조하십시오. 원격 CI 결과는 PR의 최신 실행에 기록합니다.

자산 수명주기 범위·이관·역할·제한은 [자산 명세](../assets.md)를 참조하십시오.

구매·계약·재고의 범위·API·역할·제한은 [추가 명세](../purchasing-inventory.md)를 참조하십시오. Chromium에서 구매 승인·발주·분할 입고·재고 이동·출고·장비 지급/반납과 계약 잔액을 검증했습니다. 최신 PostgreSQL 결과는 PR CI에 기록합니다.

계정 중지·재활성화·명시적 세션 회수·권한 변경 세션 만료·접속 이력은 [계정 보안 명세](../account-security.md)에 구현했습니다. Workflow·화면·결재선의 초안/게시·버전 고정 실행은 2026-11-14에 구현했습니다([워크플로우 편집기](../workflow-editor.md), 초기 범위는 [버전 관리 범위](../workflow-versioning.md)).

SSO는 2026-12-13에 OIDC로 구현했습니다([SSO 명세](../sso.md)). 실제 고객 IdP 연동 시험 전까지는 [임시 계정·컨테이너 HTTPS 구성](../temporary-local-access.md)을 함께 씁니다. 이메일·메신저 알림은 [알림 명세](../notifications.md)를 참조하십시오. 새 설치용 계정 발급·실제 로그인 검증과 외부 서버 배포/공인 인증서 검증은 구분합니다.

운영 점검 절차(상태 점검 주소, Prometheus 지표, 백업 복원 리허설, 보안 점검, 성능 재측정)는 [운영 준비 절차](../operations-readiness.md)를 참조하십시오.

외부 접속용 [Render Blueprint](../render-deployment.md)는 2026-11-16 기준 main 커밋으로 live 상태가 기록되어 있습니다([진행 기록](../configuration-upgrade-status.md)). 운영 수준의 외부 로그인 검수는 미완료입니다.

IT서비스 메뉴를 프로세스 기준(할 일, 서비스요청·장애·문제·변경 관리의 현황과 관리 목록)으로 바꾸고 메뉴 배치를 콘솔에서 구성하도록 했습니다(2026-12-22, [ADR-062](../adr/062-process-menu-and-layout.md)).

모든 검색·조회 줄은 공통 `search-bar` 클래스로 입력·선택·버튼의 높이(40px)와 아래쪽 줄을 맞춥니다(2026-12-23). 새 검색 화면도 이 클래스를 쓰고, 정렬은 브라우저 E2E `test_search_bars_share_one_bottom_line`이 확인합니다.

업무 단계를 움직이는 워크플로우(2026-12-23, [ADR-065](../adr/065-workflow-driven-stages.md))를 장애·문제·서비스 요청·변경·사용자 객체에 적용했습니다. 내부 상태는 고정하고 단계 안의 업무·분기·병렬·다단계 승인·처리 기한을 디자이너에서 구성합니다. 객체별로 켜고 끄며, 켜지 않은 객체는 기존 단계 버튼 방식으로 동작합니다. 10만 건 측정 결과는 [성능 기록](../perf/2026-12-23-staged-workflow.md)에 있습니다.

루트 `docker-compose.yml`로 PC에 한 번에 설치하고, 두 환경 사이의 구성 패키지 이관을 실제로 확인했습니다(2026-12-24, [안내](../windows-docker.md), [ADR-066](../adr/066-one-command-pc-installation.md)). Windows Docker Desktop 실기는 미검증입니다.

구성 패키지에 부서·그룹·역할, 서비스 카탈로그, SLA, 규칙을 더하고, 운영계에서 비교·승인 후 적용하는 이관 요청을 추가했습니다(2026-12-24, [ADR-067](../adr/067-configuration-releases.md)).

담당자 이관이나 작업그룹 변경으로 담당이 바뀌면 새 담당자 또는 그룹 구성원에게 알림을 보냅니다(2026-12-25, [명세](../itsm-process-handling.md)). 장애·서비스 요청·문제·변경에 적용했습니다. 실제 메일·메신저 발송은 미검증입니다.

사내 표준 프로세스와의 갭을 업무별로 반영하고 있습니다(2026-12-25, [현황](../standard-process-gap.md), [ADR-070](../adr/070-standard-process.md)). 1차로 단계별 입력 항목, 반려·보류 표시, 다시 등록, 대리 등록과 표준 패키지 `ITSM_PROCESS_STD`를 추가했습니다. 2차로 장애의 접수 확정 우선순위·접수 전파·복구 안내·단계별 초과 통보·주요 장애·부모/자식 묶기와 문제의 알려진 오류 여부·해결 구분·재발 관찰·연결 장애 일괄 처리, 공통의 우선순위 수동 조정을 추가했습니다. 3차로 변경의 접수 유형 확정·단순 변경 허용 목록·위험도별 승인선·긴급 변경 사후 결재·검토자 분리·동결 예외·실패 뒤 장애 만들기·변경 달력과 과반 결재를 추가했습니다. 4차로 릴리스의 시험·배포 승인·배포 검토 단계와 배포 결과, 작업지시의 릴리스·서비스요청 사용·선후행·그룹에 되돌리기·작업 묶음을 추가했습니다. 5차로 자산의 수리·반납 확인·부서 지급과 서비스 항목의 자산 처리, 구성항목의 담당 그룹·직접 수정 제한·폐기 조건, 지식의 검토·개정본·그룹 공개·유효 기간·평가를 추가했습니다. 6차로 SLA 계약 적용 단계와 월 평가(실적 승인·평가 확정·정정·개선 조치), 목록의 단계·진행·업무별 열과 필터, 상세의 이번 단계 입력·앞 단계 기록, 휴대전화 화면, 흐름 변경의 적용 시점 설정을 추가했습니다. 이후 변경의 CAB 심의 여부를 [계획완료]에서 예·아니오로 고르는 설정(변경 등급별 기본값, 사용 안 함 포함)을 더했습니다(패키지 1.6.0).

정책 설정 화면에서 정책 20개의 값을 바꿉니다(2026-12-25, [명세](../policies.md), [ADR-071](../adr/071-operating-policies.md)). 값은 버전으로 남고, 진행 중인 건은 시작한 값을 유지합니다.

공통 절차의 기한과 예외 처리를 구현했습니다(2026-12-25, [명세](../common-procedures.md), [ADR-072](../adr/072-common-procedures.md)). 정책 11개를 더했고 표준 값은 표준 패키지 1.7.0이 설치합니다. 여러 단계 결재선의 버전 관리와 악성코드 검사 연동은 없습니다.

서비스 요청과 장애의 표준 규칙을 구현했습니다(2026-12-25, [명세](../request-incident-rules.md), [ADR-073](../adr/073-request-incident-standard.md)). 정책 8개를 더했고 표준 값은 표준 패키지 1.8.0이 설치합니다.

문제의 종료 확인과 위험 수용 재검토, 알려진 오류의 사후 확인을 구현했습니다(2026-12-25, [명세](../problem-knowledge-rules.md), [ADR-074](../adr/074-problem-closing.md)). 표준 값은 표준 패키지 1.9.0이 설치합니다.

변경의 CAB 순서와 위원 명단, 계획 변경, 긴급 기준, 되돌리기 결정, 작업 실패의 처리, 배포와 변경 결과의 연결을 구현했습니다(2026-12-25, [명세](../change-steps.md), [ADR-075](../adr/075-change-steps.md)). 표준 값은 표준 패키지 1.10.0이 설치합니다.

입고 확인과 입고 취소, 사용자 변경과 인수 확인, 분실 신고, 반납 예정 알림, 엑셀 일괄 등록, 구성 정보의 주기적 확인과 정확도, 수집 결과의 차이 목록, 공통 코드로 더하는 관계 종류를 구현했습니다(2026-12-25, [명세](../resource-steps.md), [ADR-076](../adr/076-resource-steps.md)). 표준 값은 표준 패키지 1.11.0이 설치합니다.

표준 지표 12개(K-01~K-12), 월간 서비스 보고서(엑셀·워드), 종합점수 현황·서비스 목록·KPI Pool 화면, 공지, 현황 화면의 월별 추이, 전담 역할 5개, 표준 메뉴 배치, 자동 처리 현황을 구현했습니다(2026-12-25, [명세](../service-levels.md), [ADR-077](../adr/077-service-levels-menu-roles.md)). 표준 값은 표준 패키지 1.12.0이 설치합니다.

보관 기간이 지난 건의 월별 파기 목록과 두 사람 확인, 유예 기간, 보존 지정, 연락처 가리기, 내려받기 기록을 **구현**했습니다(2026-12-25, [ADR-078](../adr/078-retention-privacy.md)). 파기는 꺼진 상태로 제공하며 백업 파일은 지우지 않습니다.

고객사 관리, 고객사 값과 공통 값의 순서, 순번으로 된 건 번호를 **구현**했습니다(2026-12-25, [ADR-079](../adr/079-customers-numbers.md)). 새 건의 번호는 순번이 기본입니다(2026-12-26, [ADR-080](../adr/080-record-number-default.md)). 모든 자료와 설정에 고객사를 두고, 한 사람이 여러 고객사를 맡을 수 있습니다(2026-12-26, [ADR-081](../adr/081-customer-on-every-record.md)).

반영에 실패한 구성정보의 정리, 릴리스의 시험 담당과 취소 시 변경 연결 해제, 계약 차수의 작성 취소, 구성항목의 요청자 공개 화면을 **구현**했습니다(2026-12-27, [ADR-082](../adr/082-closing-gaps-change-release-slm.md)).

이관할 수 있는 역할의 접수 전 단계 설정, 남은 조건의 한꺼번에 알림, 워크플로우 작업 화면의 연락처 가리기, 사용자 자산 반납, 현황의 최근 등록 5건을 **구현**했습니다(2026-12-27, [ADR-083](../adr/083-closing-gaps-screens-permissions.md)).

업무의 승인 단계마다 여러 단계의 결재선 연결(결재·합의·참조, 조건별 적용, 역할과 부서장 결재자, 긴급 릴리스 결재선)을 **구현**했습니다(2026-12-27, [업무별 결재선](../approval-lines.md), [ADR-084](../adr/084-approval-lines-per-process.md)).

표준 묶음을 설치한 조직에서 업무가 이어지는 흐름 23건을 시험으로 만들어 실행했고 모두 통과했습니다(2026-12-25, [시험과 결과](../standard-flows.md)).

설정 화면 변경의 승인(변경 전후 비교, 영향 건수, 적용 예약, 되돌리기)과 바로 바꾸는 정책 2개(지식 등록 시점, 변경 실패 뒤 장애 등록)를 **구현**했습니다(2026-12-27, [설정 변경 승인](../setting-changes.md), [ADR-085](../adr/085-settings-changes-approved.md)).

코드를 직접 입력하는 생성 화면의 작명 안내(입력란 예시, 물음표 안내, 이름으로 코드 추천, 입력 즉시 확인)와 대상별 규칙 설정, 시스템 속성의 한 줄 목록과 수정 창을 **구현**했습니다(2026-12-28, [ADR-091](../adr/091-code-naming-guide.md)). 마이그레이션은 없습니다.

등록·수정·확정을 보던 화면을 유지한 채 모달에서 처리하는 공통 방식을 모든 콘솔·업무 화면에 **구현**했습니다(2026-12-28, [모달 처리 지침](../modal-guidelines.md), [ADR-093](../adr/093-modal-editing.md)). 마이그레이션은 없습니다.

운영 시작 전에 확인할 설정 4개(건 번호 형식만 첫 건 뒤에 잠기고 나머지는 언제든 변경 가능)의 확인(확인 목록, 상태 표시, 첫 건 등록 전 확인, 관리자 알림)을 **구현**했습니다(2026-12-28, [운영 시작 전 확인](../launch-checks.md), [ADR-092](../adr/092-launch-checks.md)). 마이그레이션 0095가 테이블 하나를 더합니다.

첫 건 뒤 잠금(건 번호 형식, 고객사 구분), 운영 환경의 운영 시작 확정, 코드 규칙 지키기, 역할을 주는 범위, 민감 작업의 본인 확인 정책을 **구현**했습니다(2026-12-28, [ADR-094](../adr/094-settings-locks-codes-identity.md)). 마이그레이션 0096, 시험 `desk/test_standard_settings.py`.

모든 화면이 같이 지키는 표시·목록·입력 규칙, 여러 건의 담당 그룹 변경, 건 화면의 첨부, 통합 검색을 **구현**했습니다(2026-12-28, [ADR-095](../adr/095-screen-rules.md), [화면 표시 규칙](../screen-rules.md)). 마이그레이션 0097(휴일 이름), 시험 `desk/test_screen_rules.py`.

건 화면과 등록 양식의 단 나누기, 목록 조회의 [상세 조건], 애플리케이션 디자이너의 화면 배치 설정을 **구현**했습니다(2026-12-28, [ADR-096](../adr/096-block-layout.md)). 마이그레이션 0098, 시험 `desk/test_block_layout.py`.

건을 만드는 화면, 메뉴, 단추의 이름을 모든 업무에서 "등록"으로 맞추고 목록 화면의 제목을 메뉴 이름과 같게 했습니다(2026-12-29, [ADR-097](../adr/097-registration-names.md)). 마이그레이션 0099, 시험 `desk/test_registration_names.py`.

업무별 첫 단계를 표준에 맞추고 현황 카드와 목록 조건을 단계별로 **구현**했습니다(2026-12-29, [ADR-098](../adr/098-stages-of-the-standard.md)). 마이그레이션 없음, 시험 `desk/test_registration_names.py`, `desk/test_menu_layout.py`.

다른 업무로 잇는 단추를 "장애로 전환", "문제 만들기", "변경 만들기"로, 접수 단계의 "작업그룹 변경"을 "담당자 이관"으로 바꿨습니다(2026-12-29, [ADR-099](../adr/099-names-of-the-follow-up-buttons.md)). 동작과 데이터는 그대로이고 마이그레이션 없음, 시험 `desk/test_registration_names.py`.

모든 화면의 맨 위 줄에서 모든 계정으로 바로 전환하는 통합테스트 기능(`admin` 로그인, 개발·검증 환경만)을 **구현**했습니다(2026-12-29, [ADR-100](../adr/100-test-account-switch.md)). 마이그레이션 없음, 시험 `desk/test_account_switch.py`.

표준에서 벗어나는 개발과 설정의 신청, 단계별 승인, 기간과 연장, 긴급 먼저 적용, 근거 문서, 환경 사이의 이관과 표준과 다른 곳의 자동 비교를 **구현**했습니다(2026-12-29, [ADR-101](../adr/101-standard-exceptions.md), [명세](../standard-exceptions.md)). 마이그레이션 0100, 표준 패키지 1.17.0, 시험 `desk/test_standard_exceptions.py`.

설치할 때 만드는 계정의 이름에서 `temp-`를 뺐습니다(2026-12-30, [ADR-104](../adr/104-names-of-the-first-accounts.md)). 이미 설치한 곳은 업데이트할 때 자동으로 바뀝니다. 마이그레이션 없음, 시험 `desk/test_first_accounts.py`.

시험하는 설치본에 기준 데이터(표준 패키지, 부서, 그룹, 카탈로그)와 자산 40건, 구성항목 24건, 프로세스별 10건 이상의 건과 SLA 월 평가를 한 번에 등록하는 명령을 **구현**했습니다(2026-12-30, [ADR-105](../adr/105-process-records.md)). 개발·검증 환경만, 마이그레이션 없음, 시험 `desk/test_process_records.py`.

통합 홈의 묶음을 시작 센터 편집기에서 숨기고 다시 보이게 하고, 기본 홈에서 "업무 시스템"을 숨기고, "내가 할 일"을 메뉴의 내 처리 현황과 결재함의 합으로 맞추는 것을 **구현**했습니다(2026-12-30, [ADR-112](../adr/112-hide-home-blocks-and-one-count.md)). 업데이트하면 조직이 바꾸지 않은 표준 대시보드만 새 버전으로 올라갑니다. 마이그레이션 없음, `DASHBOARD_STD` 1.1.0, 시험 `desk/test_dashboard_tasks.py`, `desk/test_start_centers.py`, `desk/test_dashboard_equivalence.py`, `desk/test_e2e_browser.py`.

모든 기록의 상세 화면에 댓글과 처리 이력 탭을 두고 상태 변경, 담당자 이관, 승인, 반려를 함께 보이게 했습니다(2026-12-30, [ADR-111](../adr/111-comments-and-history-on-every-record.md)). 서버 테스트와 브라우저 E2E로 13종의 댓글 등록을 확인했습니다.

설치할 때 만드는 `admin`을 모든 역할, 작업 그룹, 고객사에 자동으로 배정해 모든 건을 보고 처리하게 했습니다(2026-12-30, [ADR-107](../adr/107-admin-in-every-role-and-group.md)). 화면에서 빼면 다시 들어가지 않고, 다른 사람의 배정·승인은 바뀌지 않습니다. 마이그레이션 0103, 시험 `desk/test_admin_access.py`, `desk/test_e2e_browser.py`의 `test_29`.

시스템 관리자가 화면에서 개발·검증·운영 환경을 고르고 최초 설치 때 묻는 기능과 역할별 환경 표시를 **구현**했습니다(2026-12-30, [ADR-102](../adr/102-environment-choice.md)). 마이그레이션 0101, 시험 `desk/test_environments.py`, `desk/test_e2e_browser.py`의 `test_28`.

운영 콘솔과 업무 화면의 저장 단추를 모두 실제 브라우저로 눌러 점검하고, 찾은 결함을 고쳤습니다(2026-12-30, [화면 점검 결과](../audits/2026-12-30-screen-inspection.md)). 자산과 구성항목을 화면에서 연결하고 양쪽에서 볼 수 있으며, 카탈로그의 새 버전을 지금 값으로 시작하고, 구매 입고에서 자산 등록 항목을 함께 입력합니다. 마이그레이션 없음, 시험 `desk/test_console_inspection.py`, `desk/test_e2e_browser.py`의 `test_27`.

워크플로우 흐름도를 업무 단계별 점선 영역과 카드로 그리고, 건 화면에서 진행 상태를 같은 그림으로 보이게 **구현**했습니다(2026-12-30, [ADR-103](../adr/103-workflow-diagram.md)). 마이그레이션 없음, 시험 `desk/test_workflow_diagram.py`, `desk/test_e2e_browser.py`.

표준 예외를 승인받아야만 끌 수 있는 기한과 한도, 진행 흐름도의 일시·기한·예정 표시와 사용 설정, 표준의 이름으로 맞춘 지식 종류·공개 범위·자산 유형·배포 환경을 **구현**했습니다(2026-12-30, [ADR-106](../adr/106-exceptions-and-names-of-the-standard.md)). 마이그레이션 0102, 표준 패키지 1.18.0, 시험 `desk/test_policies.py`, `desk/test_e2e_browser.py`의 `test_29`~`test_31`.

통합시험 재시험에서 찾은 결함을 고쳤습니다(2026-12-30, [ADR-109](../adr/109-findings-of-the-retest.md)). 전담 역할을 주면 누가 그 업무를 못 하게 되는지 역할 화면이 알리고, 작업지시를 시작한 변경은 취소할 수 없습니다. 장애 목표 시간의 임박·초과를 워커가 1분마다 점검하고, 서비스 요청으로 산 물품이 입고되면 담당자에게 알리며, `setup_test_accounts`가 시나리오의 서비스 항목과 구성항목까지 준비합니다. 마이그레이션 없음, 시험 `desk/test_retest_findings.py`, `desk/test_sla.py`, `desk/test_e2e_browser.py`의 `test_32`.

이관 버튼과 창의 이름을 "장애 이관", "문제 이관", "변경 이관", "서비스 요청 이관"으로, 실패한 변경과 릴리스에서는 "장애 등록"으로 통일했습니다. 서비스 요청 이관은 접수 담당만 합니다. 전에 이관한 문제나 변경이 끝나지 않아도 장애 이관과 서비스 요청 이관을 할 수 있습니다(2026-12-30, 표준 패키지 1.19.0): 구현, [ADR-110](../adr/110-names-and-rules-of-transfers.md). 마이그레이션 없음, 시험 `desk/test_registration_names.py`, `desk/test_request_incident_standard.py`, `desk/test_e2e_browser.py`의 `test_33`.
