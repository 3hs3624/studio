# 개발 로드맵

기준일: 2026-12-20 (main `10a5c00`). 현재 상태는 [구현 현황](first-slice/implementation-status.md)과 [기능 대응표 요약](maximo-feature-matrix.md#구현-상태-요약-2026-12-20), 남은 과제는 이 문서 끝의 [최종 완성 계획](#최종-완성-계획-klm고객-확정no-2026-12-20)을 우선합니다. 아래 초기 단계표는 전체 제품 확장 방향이며 현재 미구현 목록으로 읽지 않습니다.

## 계획 원칙

전체 범위를 기능 대응표로 관리하고 업무 흐름 단위로 출시합니다. 아래 단계는 순서이며 계약 일정이 아닙니다. 기존 8~12명·12~18개월 추정은 검증되지 않은 가정으로, 범위·인력·연동 확인 후 다시 산정합니다.

| 단계 | 산출물·범위 | 선행 조건 | 통과 기준 |
|---|---|---|---|
| 0. 범위·근거 확정 | IBM 대응 근거, 대상 고객·운영 방식, 우선순위, ADR | 현재 문서 검토 | 필수 기능·연동·제외 범위·성능·복구 목표 명시 |
| 1. 공통 플랫폼 | PLT-01~07, 인증, 스키마·설정·감사·워커 | 0단계 결정 | 조직 간 접근 차단, 버전 고정 승인, 중복 이벤트 안전성 검증 |
| 2. 서비스 운영 | ITSM-01~10, AST-01/02, CFG-01/02 | 권한·워크플로·이력 | 포털→장애 처리→SLA→종료, 자산·CI 연결 시범 운영 |
| 3. 자산 수명주기 | PRC·INV·CTR·FIN | 자산·승인·재고 규칙 | 신청→구매→부분 입고→지급→반납·폐기 시나리오 |
| 4. 통제·구성 | ITSM-11, CHG·REL, CFG-03/04 | 티켓·CI·설정 버전 | 문제→변경→실패·복구→검토와 대사 충돌 처리 |
| 5. 고급 관리 | SAM·INT·RPT | 계약·수집·규칙 기반 | 사용권 계산 근거, 증분 연동·복구, 권한 적용 보고 |

## 첫 구현 묶음

우선 인증·조직·역할, 최소 Ticket·Incident·StatusHistory, 담당 그룹, 공개·내부 댓글, 감사, 최소 Asset·CI 연결을 만듭니다. 이 묶음의 인수 기준은 직원 접수→허용된 그룹 배정→담당자 해결→직원 확인·종료이며, 권한 위반·재개방·동시 수정도 확인합니다. 전체 제품 완성으로 표시하지 않습니다.

화면·권한, API 계약, DB 명세와 인수 계획은 [첫 구현 명세](first-slice/screens.md)에 초안을 작성했습니다. 기술 스택 ADR·실행 마이그레이션·첫 장애 관리 코드를 추가했습니다. [구현 현황](first-slice/implementation-status.md)에서 지원 범위와 검증 한계를 확인할 수 있습니다. 메뉴 초안은 직원 포털 / 내 업무 / 서비스 데스크 / 변경·릴리스 / 자산 / 구성 / 구매·재고 / 계약·라이선스 / 지식 / 보고서 / 관리입니다. 아직 구현하지 않은 메뉴는 운영 화면에서 완료 기능처럼 노출하지 않습니다.

## 단계별 공통 완료 조건

- 기능 ID별 정상·예외·권한·동시성 검증과 증거가 있습니다.
- 데이터 마이그레이션·복원·감사·연동 실패 복구를 확인합니다.
- 운영 안내·설정 변경 절차와 알려진 제한을 문서화합니다.
- 성능은 합의된 데이터량·동시성에서 측정합니다.
- 필수 업무의 미해결 결함이 있으면 다음 운영 출시를 막습니다.

## 주요 위험과 대응

| 위험 | 대응 |
|---|---|
| IBM 대응 범위가 불명확 | 대상 버전·모듈을 확정하고 행별 공식 근거 기록 |
| 공통 엔진 과대 개발 | 실제 업무 2개 이상에서 필요한 설정부터 일반화 |
| CMDB 데이터 품질 | 식별·출처·중복·대사·담당자 정책을 수집 전에 정의 |
| 라이선스 계산 복잡성 | 측정 규칙별 지원 범위와 미지원 상태 표시 |
| 여러 배포 방식의 비용 | 초기 운영 방식을 선택하고 나머지는 ADR로 유보 |
| 연동·이관 지연 | 초기 샘플·샌드박스·오류 계약으로 검증 |

## 초기 계획 기록(현재 상태는 상단 링크 참조)

1. 45개 기능의 부분 근거와 미검증 목록을 기준으로 공식 상세 검증을 계속합니다. [근거 기록](ibm-evidence.md)에 CD·9.1 차이를 남깁니다.
2. 배포 방식·대상 조직·필수 연동·규모를 결정 기록으로 고정합니다.
3. 작성된 첫 구현 명세의 동시성·권한·상태 규칙을 기술 스택 ADR·실행 스키마로 전환합니다.
4. 개발 환경·CI·마이그레이션을 구성하고 첫 업무 흐름을 구현합니다.

첫 장애 관리 흐름의 부분 구현은 완료했으나 단계 1·2 전체 완료 또는 IBM 동등성 확인을 의미하지 않습니다.

## 9.1 확장 범위

AI-01/02, COL-01, SEC-01은 5단계 이후 확장 후보입니다. 서비스 토폴로지는 CFG-02/04, 관리자 승인은 ITSM-04/05·PLT-04의 인수 범위를 확장합니다. 이 추가 범위의 비용·일정은 이전 가정에 포함된 것으로 보지 않습니다.

## 다음 구현 묶음 (2026-11 기록)

아래 첫 문단은 2026-11 시점 기록입니다. 그 뒤 반품·실사·계약 만료(E단계), 이메일·메신저 알림, SSO는 구현했습니다.

SLA·업무 달력·애플리케이션 알림함의 부분 구현을 추가했습니다. 서비스 요청·카탈로그·지정 승인도 부분 구현했습니다. 자산 등록·지급·반납·이동·폐기 이력과 서비스 요청 연결도 부분 구현했습니다. 구매·계약·부분 입고·재고 이동·출고도 부분 구현했습니다. 다음 묶음은 공급업체 반품·실사 조정·계약 만료 관리입니다. SLA 운영에는 주기 평가 작업 설정이 필요합니다. 2026-12-13에 운영 최소 요건으로 이메일·메신저 알림([ADR-002](adr/002-outbound-notifications.md))과 OIDC SSO([ADR-003](adr/003-sso-oidc-first.md))를 부분 구현했습니다. 대상 고객·배포 방식, 고객 IdP·메신저와의 실제 연동 시험, SAML 필요 여부는 출시 전 확정해야 합니다. 다음 묶음은 문제 관리·변경 관리입니다.

2026-12-13 사용자 지시로 Maximo식 노코드 구성(고정 객체 확장 속성·화면/워크플로우 연결, 복합 조건식·조건부 화면, 에스컬레이션·액션·템플릿, 위임·태스크 기한)을 1~3단계로 부분 구현했습니다([계획](no-code-platform-plan.md), [명세](no-code-platform.md), [ADR-004](adr/004-no-code-object-extension.md)). 같은 날 4단계(서명 옵션, 조건식 데이터 제한, 업무 명령 경유 상태 변경 액션, 목록·대화상자 디자이너, 관계 구성, CSV·API 인바운드, 확장 속성 검색 색인)도 구현했습니다([ADR-005](adr/005-no-code-controls-and-inbound.md)). 남은 과제: 기존 화면 전체에 데이터 제한 적용, 목록 조건식의 DB 질의 변환, 인바운드 객체 생성.

### 2026-12-13 승인된 후속 로드맵 (A~F)

PR #5 병합 후 사용자가 아래 순서와 권고 기본값(시험 대상 Entra ID·메신저 1종·사내 SMTP, 데이터 목표 티켓 10만 건·목록 1초)을 승인했습니다. 단계마다 별도 PR로 냅니다. 규모는 개발자 1명 기준 [추정]입니다.

| 단계 | 범위 | 규모 [추정] | 상태 |
|---|---|---|---|
| A | 검증·안정화: 브라우저 E2E, 실연동 점검 명령·인수 절차 | 2~3주 | 완료(고객 실연동 시험은 계정 발급 대기) ([절차](e2e-and-integration-acceptance.md)) |
| B | 문제·알려진 오류(ITSM-11), 변경 요청·위험·승인·일정·동결·복구·검토(CHG-01~03), 릴리스(REL-01) | 8~11주 | 부분 구현 ([명세](change-management.md)) |
| C | 노코드 잔여 한계: 기존 화면 데이터 제한, 목록 조건 DB 질의, 인바운드 생성 | 3~5주 | 구현([ADR-007](adr/007-condition-query-and-inbound-create.md)); 상세 화면 HIDDEN 기본 속성은 생성 화면 전환으로 해소([ADR-044](adr/044-app-roles-grant-object-actions.md)) |
| D | CMDB 대사(CFG-03)·영향 분석·기준선(CFG-04) | 5~7주 | 부분 구현 ([명세](cmdb.md), [ADR-008](adr/008-cmdb-reconciliation-impact-baseline.md)) |
| E | 재고 실사(INV-02)·반품(PRC-02)·계약 만료(CTR-01)·비용 집계(FIN-01) | 3~4주 | 부분 구현 ([ADR-009](adr/009-asset-lifecycle-completion.md)) |
| F | SAM(SAM-01~03)·보고서(RPT-01)·인사·ERP 연동(INT-03) | 6~8주 | 부분 구현([ADR-010](adr/010-sam-reports-hr-sync.md)); ERP·SAML·직무 기반 역할 부여는 후속 |

서비스요청의 부서 승인→접수/배정→조치→사용자 확인→종료 및 워크플로우 결재선·SLA/KPI는 구현했습니다. 외부 프로비저닝의 실제 현장 연계는 별도입니다. [표준 프로세스](service-request-standard-process.md)를 따릅니다.

자산은 단위 장비의 보관·사용 상태를 관리합니다. 다중 창고·수량 재고·구매 원장은 추가 부분 구현했으며 실사·반품·회계는 후속입니다. [구매·재고 명세](purchasing-inventory.md)를 참조하십시오. [자산 명세](assets.md)를 참조하십시오.

## 메타데이터 엔진 전환 (2026-12-14~)

사용자가 Maximo와 같은 메타데이터 엔진 구조로 전환을 지시했습니다. 단계 P0~P6과 진행 상태는 [엔진 전환 계획](metadata-engine-plan.md), 결정은 [ADR-011](adr/011-metadata-catalog-engine.md)에 있습니다. 저장 방식은 실제 DDL(구성 적용)로 확정했습니다. P0(카탈로그 기반), P1(구성 적용 DDL), P2(설정형 상태 머신, [ADR-012](adr/012-configurable-state-machines.md)), P3(애플리케이션 디자이너, [ADR-013](adr/013-application-designer.md)), P4(사용자 객체 자동화·보안, [ADR-014](adr/014-custom-objects-in-automation-security.md)), P5(구성 패키지, [ADR-015](adr/015-configuration-packages.md))를 구현했고 P6에서 PostgreSQL 10만 건 목록 p95 0.25초 이하를 확인했습니다([측정](perf/2026-12-14-engine-p6.md)). 이후 사용자 결정(2026-12-14 "전부 전환")에 따라 워크플로·화면 정의를 패키지에 포함했고([ADR-016](adr/016-workflow-and-screens-in-packages.md)), 고정 화면을 디자이너 생성 화면으로 바꿨습니다(계획의 후속 단계 Q2~Q4 완료, 2026-12-14: 시스템 앱 10종의 목록·상세·등록 화면 전부, [ADR-017](adr/017-generated-system-screens.md)). 대시보드·카탈로그·재고·보고서 등 특수 화면은 객체 레코드 화면이 아니어서 고정 화면으로 둡니다. 운영 하드웨어 재측정은 남아 있습니다.

## ITSM 핵심 프로세스 기능 (2026-12-15~)

사용자 요청 10개 기능을 3개 PR로 구현한다. 근거는 첨부 교육자료(K-ECP ITSM 교육 v1)의 기능 요건.

| 단계 | 범위 | 상태 |
|---|---|---|
| PR-1 | 그룹 할당·담당자 이관·대결·프로세스 이관 ([ADR-018](adr/018-itsm-work-handling.md)) | 구현 |
| PR-2 | 변경 유형별 프로세스(일반·긴급·단순)·작업지시·CI 변경 예약 반영·CI 프로세스 이력 ([ADR-019](adr/019-change-types-work-orders-ci-updates.md)) | 구현 |
| PR-3 | 지식관리(FAQ·KEDB·가이드, 관련 지식, 지식 등록 선택)·장애 전파 ([ADR-020](adr/020-knowledge-and-incident-broadcast.md)) | 구현 |
| PR-4 | 서비스수준관리: SLA 계약 차수·서비스그룹/서비스/KPI 3단계 카탈로그·KPI Pool·월 실적 자동 집계와 수기 입력·계약 종합점수 ([ADR-021](adr/021-service-level-management.md)) | 구현 |
| PR-5a | 처리 단계 표시·단계별 댓글·처리 소요시간·서비스 요청 우선순위·규칙 기반 자동 할당과 통보·피드백 ([ADR-022](adr/022-service-desk-common-functions.md)) | 구현 |
| PR-5b | 메일 접수·이벤트 수신→장애 자동 등록(중복 억제)·CI 기본항목/유형별 속성·요청 유형·CI별 통계 ([ADR-023](adr/023-intake-channels-ci-attributes-statistics.md)). 웹 문서함은 PR-6+로 이동 | 구현 |
| PR-6a | 플러그인 종류 `intake_adapter` 추가, 접수 어댑터 3종(Alertmanager·Zabbix·메일 원문) ([ADR-024](adr/024-intake-adapter-plugins.md)) | 구현 |
| PR-6b | 문자(SMS·LMS) 알림 채널, CTI 발신자 조회 화면·API ([ADR-025](adr/025-sms-channel-and-cti-lookup.md)) | 구현 |
| PR-6c | 그룹웨어 결재 연계(서비스 요청·변경 승인 문서 발송, 서명 회신을 지정 승인자 결정으로 반영) ([ADR-026](adr/026-groupware-approval-bridge.md)) | 구현 |
| PR-6d | 배포 파이프라인 연계(Jenkins·GitHub Actions를 변경 작업지시에서 실행, 서명 회신으로 결과 기록) ([ADR-027](adr/027-deployment-pipelines.md)) | 구현 |
| PR-6e | CI 자동 수집기(전용 토큰 수신 주소, Ansible·AWS EC2·Kubernetes 수집 어댑터 플러그인, 기존 대사 규칙 적용) ([ADR-028](adr/028-discovery-collectors.md)) | 구현 |
| PR-6f | 웹 문서함·문서 뷰어(폴더 권한, 버전·SHA-256, PDF·이미지·텍스트 브라우저 보기, 업무 연결) ([ADR-029](adr/029-web-document-box.md)) | 구현 |
| PR-6g | ITSM 규칙 테이블(장애·서비스 요청 우선순위 매트릭스, 이관 경로 사용 여부·이관 가능 상태) ([ADR-030](adr/030-itsm-rule-tables.md)) | 구현 |
| PR-6h | 보고서 디자이너(업무 객체·그룹 기준 2개·날짜 단위·집계·조건식·막대/선 그래프, 소유자·수신자별 권한·숨김 속성 재검사) ([ADR-031](adr/031-report-designer.md)) | 구현 |
| PR-6i | 실시간 SLM(측정 기간 진행 중 KPI 현재 값·점수, 위험·위반 장애, 1분 갱신 화면, 기간 중 미달 경보) ([ADR-032](adr/032-realtime-slm.md)) | 구현 |

## 다음 단계 G→H→I→J (2026-12-16)

ITSM 요건 구현 후 사용자 승인(2026-12-16)으로 엔진 공통화와 실환경 준비를 진행한다. 계획 문서: [Studio 다음 단계 계획](https://claude.ai/artifact/3ULhh4wH4tMKHAHSurtdRv). 규모는 개발자 1명 기준 14~19주 [추정].

| 단계 | 범위 | 상태 |
|---|---|---|
| G1 | 연계 운영 콘솔(연계별 최근 성공·실패·대기, 실패 건 안전 재처리) ([ADR-033](adr/033-integration-operations-console.md)) | 구현 |
| G2 | 연동 샌드박스(Mailpit·Dex·Alertmanager·Caddy HTTPS, 인수 테스트 5개, 주간 CI)와 `check_integrations` 커넥터 점검 ([ADR-034](adr/034-integration-sandbox.md)). Jenkins·kind는 제외 | 구현 |
| G3 | 운영 점검: `/healthz`·`/readyz`·`/metrics`, `backup_rehearsal`(SQLite 백업 API, PostgreSQL pg_dump/pg_restore), CI 보안 작업(pip-audit, `check --deploy`), Django 5.2.20 보안 패치, 성능 재측정 절차 ([ADR-035](adr/035-operations-readiness.md)). 운영 하드웨어 측정은 고객 환경 확정 후 | 구현 |
| H1 | 범용 결정 테이블: 조건식 행(FIRST)으로 우선순위·자동 할당·이관 허용, 순환·최소 부하 배정, 기존 규칙 가져오기·기록 시험 ([ADR-036](adr/036-decision-tables.md)) | 구현 |
| H2 | 예약 작업 콘솔: 등록 작업 11종의 사용·주기·즉시 실행·실행 기록, 다중 워커 임대, 워커 생존 신호·지표 ([ADR-037](adr/037-scheduled-job-console.md)). 조직별 파라미터는 제외 | 구현 |
| H3a | 객체 구조·발행 채널: 업무 객체 변경을 정한 항목만 담아 게시된 REST·GraphQL 연계로 발행(동작·조건 필터, 실행 계정 권한, 중복 방지), 내부 이벤트 큐를 워커 `OUTBOX` 작업으로 처리 ([ADR-038](adr/038-object-structures-publish-channels.md)). MQ·사용자 정의 객체는 제외 | 구현 |
| H3b | 외부 시스템·공통 수신 게이트: 기존 수신 경로 5종(게시 API·접수 채널·CI 수집기·파이프라인·그룹웨어 회신)을 외부 시스템 단위로 묶어 일괄 중지·발신 네트워크 제한·호출 기록, Bearer 인증 공통화 ([ADR-039](adr/039-external-systems-inbound-gate.md)). 수신 데이터 반영은 기존 게시 API가 담당, 외부 시스템 단위 합산 한도·mTLS는 제외 | 구현 |
| I1 | 시작 센터: 역할별 홈 탭, 포틀릿 5종(내가 할 일·목록 결과·KPI·바로가기·공지), 목록 설계를 읽는 사람 권한으로 실행 ([ADR-040](adr/040-start-centers.md)). 개인화·차트 포틀릿은 제외. 2026-12-21 대시보드 전환 D1~D5로 확장: 통합 홈·IT서비스·IT자산·IT자원 현황을 표준 패키지 `DASHBOARD_STD` 시작 센터로 전환, 기존 화면은 `?classic=1`로 한 릴리스 유지([계획](dashboard-transition-plan.md), [ADR-060](adr/060-dashboards-as-start-centers.md)) | 구현 |
| I2 | 보고서 디자이너 확장: 적용된 확장 속성(`x_` 컬럼)·1:1 관계 속성으로 그룹·집계, 교차표 배치, 모든 보고서 Excel 내려받기 ([ADR-041](adr/041-report-designer-extensions.md)). 다대다 관계·관계 조건식·Excel 서식은 제외 | 구현 |
| J1 | 표준 패키지 분리·버전 비교: 제품 제공 표준 구성(`ITSM_STD`·`ITAM_STD`) 설치 기준본, 기준본·제공본·현재 구성 3자 비교(신규·업그레이드·로컬 변경·충돌·제공 중단), 충돌 항목 선택 덮어쓰기, 하향 설치 거부 ([ADR-042](adr/042-standard-packages.md)). 필드 단위 자동 병합은 제외 | 구현 |
| J2 | 노코드 실증 앱 2종: 접근권한 신청(`ACCESS_REQUEST_APP`)·보안 취약점 조치(`VULN_REMEDIATION_APP`)를 코드 없이 구성해 표준 패키지로 제공, 시나리오 테스트로 검증. 확인된 한계(선택 항목 기본값, 현재 사용자 조건, 앱 역할과 액션 권한, 사용자 객체 상태 전이)는 [실증 기록](no-code-pilot-apps.md) | 구현 |

## 최종 완성 계획 K→L→M→(고객 확정)→N→O (2026-12-20)

사용자가 2026-12-20 최종 완성(v1.0) 계획을 승인했다([계획 문서](https://claude.ai/artifact/DybUPBxLAvcQ4zx22EPJP5)). K·L·M은 고객 없이, N·O는 고객 확정 후 진행한다. 규모는 개발자 1명 기준 [추정]이다.

| 단계 | 범위 | 상태 |
|---|---|---|
| K1 | 조건식 현재 사용자 비교(ME·MY_GROUP_MEMBERS·MY_DEPARTMENT), 본인 건만 보기(ROW), 선택 항목 기본값·CURRENT_USER 자동 기본값 ([ADR-043](adr/043-current-user-conditions-and-defaults.md)) | 구현 |
| K2 | 권한 일원화: 사용자 객체 앱 역할로 화면 액션·워크플로·값 변경 허용, 상세 화면 기본 속성 숨김은 생성 화면(ADR-017)으로 해소 확인 ([ADR-044](adr/044-app-roles-grant-object-actions.md)) | 구현 |
| K3 | 사용자 객체 상태 머신: 상태 속성 지정, 전이(시작·결과 상태·역할·조건) 정의, 모든 쓰기 경로 강제, 상태 변경 버튼·노코드 액션·워크플로 노드, 패키지 이관 ([ADR-045](adr/045-custom-object-state-machine.md)) | 구현 |
| K4 | 표준 패키지에 워크플로 정의 포함(제공 버전 독립 검토 후 설치, 선행 패키지 지정), 실증 앱 2.0 흐름 패키지 `ACCESS_REQUEST_FLOW`·`VULN_REMEDIATION_FLOW` ([ADR-046](adr/046-reviewed-workflows-in-standard-packages.md)) | 구현 |
| L1 | 부하 시험 도구(`seed_load`·`load_test`, 표준 라이브러리), 장애 10만 건·100명 측정, 목록 색인·구성 조회 캐시 등 병목 개선 ([ADR-047](adr/047-load-test-and-hot-path-fixes.md), [측정](perf/2026-12-20-load-test.md)) | 구현 |
| L2 | 무중단 업그레이드: 마이그레이션 안전성 검사(CI), expand/contract 규칙, 종료 전 drain, 이중화 참조 구성(웹 2·작업자 2·프록시) ([ADR-048](adr/048-rolling-upgrade-and-ha.md), [절차](zero-downtime-upgrade.md), [훈련](perf/2026-12-20-rolling-upgrade-drill.md)) | 구현 |
| L3 | 보안·개인정보: 동적 점검(`security_probe`, 8개 항목), 시큐어코딩 정적 분석 CI 게이트, 개인정보 접속기록(접속지 IP·조회·내려받기·월 점검 기록) ([ADR-049](adr/049-security-testing-and-privacy-access-log.md), [요건 대응](security-privacy-requirements.md)) | 구현 |
| L4 | 설치 점검(`check_install`), 초기 구축 적재(`initial_load`, 엑셀 양식 10개 시트, 업무 명령 경유·검증 실행·재실행 안전) ([ADR-050](adr/050-install-check-and-initial-load.md), [절차](installation-and-initial-load.md)) | 구현 |
| M1 | 유사 건·지식·담당자 추천(점수·근거, 채택·부적합 기록, 담당자 채택 시 할당, 외부 AI는 옵트인 확장점) ([ADR-051](adr/051-recommendations.md), [명세](recommendations.md)) | 구현(화면은 2026-12-23부터 기본 숨김) |
| M2 | Teams·Slack 양방향 ChatOps(서명 검증, 1회용 코드 계정 연결, 연결 사용자 권한 실행, 중복 이벤트, 해제) ([ADR-052](adr/052-two-way-chatops.md), [절차](chatops.md)) | 구현 |
| M3 | 취약점 점검 결과 수신(표준 JSON·Trivy), 자산 매핑, 중복·재발 처리, 조치 앱 자동 등록 ([ADR-053](adr/053-vulnerability-feeds.md), [절차](vulnerability-feeds.md)) | 구현 |
| N1~N4 | 고객 실연동 인수, SAML·인사, ERP·감가상각, 고객 선택 기능(다국어·모바일 등) | 고객 확정 후 |
| O1 | 파일럿·인수·v1.0 출시 | 고객 확정 후 |

고객·실환경이 필요한 잔여 항목은 [별도 목록](remaining-customer-items.md)에 정리했다(2026-12-21).

## 엔진 잔여 격차 개선 계획 R1~R6 (2026-12-21 승인, 구현 완료)

Maximo 대비 남은 엔진 격차(앱 디자이너 시각 편집, 처리 대화상자 메타데이터화, 시스템 객체 상태 확장, 도메인 확장, 관계 기반 관련 표, 수식·검증 규칙)와 단계는 [엔진 잔여 격차 개선 계획](engine-gap-plan.md)에 있다.

- R2 처리 대화상자 메타데이터화: [ADR-055](adr/055-app-dialog-metadata.md).
- R1 애플리케이션 디자이너 시각 편집: [ADR-056](adr/056-visual-application-designer.md).
- R3 시스템 객체 세부 상태(동의어)·세부 상태 전이: [ADR-057](adr/057-status-detail-synonyms.md).
- R5 관계 정의 기반 관련 표: [ADR-058](adr/058-relationship-related-tables.md).
- R4 숫자·테이블·교차 도메인: [ADR-059](adr/059-numeric-table-crossover-domains.md).
- R6 안전한 수식(계산 속성·기본값 수식·조건부 필수·검증 규칙): [ADR-061](adr/061-safe-formulas.md). R1~R6 전체 구현 완료.

프로세스 기준 메뉴(현황·관리 목록), 할 일, 콘솔 메뉴 구성: [ADR-062](adr/062-process-menu-and-layout.md) (2026-12-22). 접은 메뉴의 아이콘과 통합 홈 줄 설정: [ADR-114](adr/114-icons-on-the-folded-side-menu.md) (2026-12-30).
워크플로우로 설정하는 단계별 액션(이관·장애 전파·작업 지시·지식 버튼의 노출 단계·Y/N·필수·역할, 2026-12-22): 구현, [ADR-063](adr/063-stage-actions.md).
처리 단계 개편(단계별 완료 버튼, 접수로 담당자 확정, 재처리 기간, 워크플로우에서 명칭·버튼·기간 설정, 2026-12-23): 승인 단계 사용 여부, 만족도 조사와 미응답 자동 종료 포함 구현, [ADR-064](adr/064-process-stages.md).
통합 워크플로우(고정 상태 위의 자유 흐름, 2026-12-23): 실행 엔진·디자이너·모의 실행·장애·문제·서비스 요청·변경 적용, 구성 패키지 구현, [ADR-065](adr/065-workflow-driven-stages.md).
Windows PC용 한 줄 Docker 설치와 개발계→운영계 이관 확인(2026-12-24): 구현, [ADR-066](adr/066-one-command-pc-installation.md). 이관 대상 확대(카탈로그·SLA·규칙·역할)와 비교·승인·적용(2026-12-24): 구현, [ADR-067](adr/067-configuration-releases.md). 애플리케이션 디자이너의 섹션 한도 확대(10→50)와 접기·찾기·순서 편집(2026-12-24): 구현, [ADR-068](adr/068-designer-many-sections.md).
역할 → 그룹 → 담당자 그룹 관리(활성/비활성, 인계 후 삭제, 접수 배정 방식, 접수 담당 역할, 2026-12-25): 구현, [ADR-069](adr/069-work-groups.md). 담당자 이관·작업그룹 변경 시 새 담당자 알림(장애·서비스 요청·문제·변경, 2026-12-25): 구현.

표준 프로세스 반영(2026-12-25): 1차 공통·서비스 요청과 2차 장애·문제, 3차 변경, 4차 릴리스·작업지시, 5차 구성·자산·지식, 6차 서비스수준·목록·상세·작은 화면과 흐름 적용 시점, 변경의 CAB 심의 여부 선택 구현, [ADR-070](adr/070-standard-process.md), [갭 현황](standard-process-gap.md).
운영 정책(값의 버전·승인·예약 적용·되돌리기)과 정책 설정 화면(2026-12-25): 구현, [ADR-071](adr/071-operating-policies.md), [명세](policies.md).
공통 절차(중복 종료, 반려·결재·보류 기한, 재처리 원인, 관리자 교정, 인계, 알림 메일, 첨부 정책)(2026-12-25): 구현, [ADR-072](adr/072-common-procedures.md), [명세](common-procedures.md).
서비스 요청·장애의 표준 규칙(요청 항목 목표와 게시 승인, 본인 요청, 전환, 접수 경로, 주요 장애, 이벤트 묶기, 보안 사고, 추천)(2026-12-25): 구현, [ADR-073](adr/073-request-incident-standard.md), [명세](request-incident-rules.md).
문제의 종료 확인, 위험 수용 재검토, 목표일 알림, 알려진 오류의 사후 확인(2026-12-25): 구현, [ADR-074](adr/074-problem-closing.md), [명세](problem-knowledge-rules.md).
변경 승인의 순서와 CAB 위원, 되돌리기 결정, 작업 실패의 처리, 배포와 변경 결과의 연결(2026-12-25): 구현, [ADR-075](adr/075-change-steps.md), [명세](change-steps.md).
자산의 인계·분실·엑셀 등록과 구성 정보의 주기적 확인(2026-12-25): 구현, [ADR-076](adr/076-resource-steps.md), [명세](resource-steps.md).

표준 지표와 월간 서비스 보고서, 공지, 표준 메뉴와 전담 역할(2026-12-25): 구현, [ADR-077](adr/077-service-levels-menu-roles.md), [명세](service-levels.md).

보관 기간이 지난 건의 파기, 연락처 가리기, 내려받기 기록(2026-12-25): 구현, [ADR-078](adr/078-retention-privacy.md), [명세](retention-privacy.md).

고객사 관리와 공통 정책 값, 건 번호 형식(2026-12-25): 구현, [ADR-079](adr/079-customers-numbers.md), [명세](customers-numbers.md). 순번 번호를 기본값으로 변경(2026-12-26, [ADR-080](adr/080-record-number-default.md)). 모든 자료에 고객사를 두고 한 사람이 여러 고객사를 처리하는 구조로 변경(2026-12-26, [ADR-081](adr/081-customer-on-every-record.md)).

남은 차이 1차: 반영에 실패한 구성정보의 정리, 릴리스의 시험 담당과 취소 시 변경 연결 해제, 계약 차수의 작성 취소, 구성항목의 요청자 공개 화면(2026-12-27): 구현, [ADR-082](adr/082-closing-gaps-change-release-slm.md).

남은 차이 2차: 이관할 수 있는 역할의 접수 전 단계 설정, 남은 조건의 한꺼번에 알림, 워크플로우 작업 화면의 연락처 가리기, 사용자 자산 반납, 현황의 최근 등록 5건(2026-12-27): 구현, [ADR-083](adr/083-closing-gaps-screens-permissions.md).

남은 차이 3차: 업무의 승인 단계마다 여러 단계의 결재선 연결(결재·합의·참조, 조건별 적용, 역할과 부서장 결재자, 긴급 릴리스 결재선)(2026-12-27): 구현, [업무별 결재선](approval-lines.md), [ADR-084](adr/084-approval-lines-per-process.md).

남은 차이 4차: 설정 화면 변경의 승인(변경 전후 비교, 영향 건수, 적용 예약, 되돌리기)과 바로 바꾸는 정책 2개(지식 등록 시점, 변경 실패 뒤 장애 등록)(2026-12-27): 구현, [ADR-085](adr/085-settings-changes-approved.md), [명세](setting-changes.md).

사용자가 많을 때의 화면 개선: 역할을 가진 사용자만 보여 주는 역할 화면과 검색 선택 창, 사용자 상세의 보유 역할, 역할 복사, CSV 일괄 배정, 민감 작업 재인증 창(2026-12-28): 완료, [ADR-088](adr/088-role-assignment-at-scale.md), [ADR-089](adr/089-reauth-dialog.md). 이름순 앞의 300~500명만 고를 수 있는 화면에 검색 선택 창을 적용하는 일이 남아 있습니다.

선택 목록의 300·500건 제한을 없애는 검색 입력(2026-12-28): 완료, [ADR-090](adr/090-search-fields.md)

표준 프로세스 전체 흐름 시험 23건(2026-12-25): 모두 통과, [결과](standard-flows.md).

코드를 직접 입력하는 생성 화면의 작명 안내(입력란 예시, 물음표 안내, 이름으로 코드 추천, 입력 즉시 확인)와 대상별 규칙 설정, 시스템 속성의 한 줄 목록과 수정 창(2026-12-28): 구현, [ADR-091](adr/091-code-naming-guide.md).

등록·수정·확정을 화면을 유지한 채 모달에서 처리(2026-12-28): 구현, [ADR-093](adr/093-modal-editing.md), [지침](modal-guidelines.md).

운영 시작 전에 확인할 설정 4개(건 번호 형식만 첫 건 뒤에 잠기고 나머지는 언제든 변경 가능)의 확인(확인 목록, 상태 표시, 첫 건 등록 전 확인, 관리자 알림)(2026-12-28): 구현, [ADR-092](adr/092-launch-checks.md), [명세](launch-checks.md).

첫 건 뒤 잠금(건 번호 형식, 고객사 구분), 운영 환경의 운영 시작 확정, 코드 규칙 지키기, 역할을 주는 범위, 민감 작업의 본인 확인 정책(2026-12-28): 구현, [ADR-094](adr/094-settings-locks-codes-identity.md).

모든 화면이 같이 지키는 표시·목록·입력 규칙, 여러 건의 담당 그룹 변경, 건 화면의 첨부, 통합 검색(2026-12-28): 구현, [ADR-095](adr/095-screen-rules.md).

건 화면과 등록 양식의 단 나누기, 목록 조회의 [상세 조건], 애플리케이션 디자이너의 화면 배치 설정을 **구현**했습니다(2026-12-28, [ADR-096](adr/096-block-layout.md)).

건을 만드는 화면, 메뉴, 단추의 이름을 모든 업무에서 "등록"으로 맞추고, 목록 화면의 제목을 메뉴 이름과 같게 했습니다(2026-12-29): 구현, [ADR-097](adr/097-registration-names.md).

업무마다 표준의 첫 단계로 시작하고(릴리스 계획, 지식 작성, 자산 입고, 서비스수준 계약 작성·실적 수집), 현황 카드와 목록 조건을 단계별로 세게 했습니다(2026-12-29): 구현, [ADR-098](adr/098-stages-of-the-standard.md).

다른 업무로 잇는 단추를 "장애로 전환", "문제 만들기", "변경 만들기"로, 접수 단계의 "작업그룹 변경"을 "담당자 이관"으로 바꿨습니다(2026-12-29): 구현, [ADR-099](adr/099-names-of-the-follow-up-buttons.md).

통합테스트에서 계정을 바로 바꾸는 기능(2026-12-29): 구현, [ADR-100](adr/100-test-account-switch.md).

표준에서 벗어나는 개발과 설정의 신청, 단계별 승인, 기간과 연장, 긴급 먼저 적용, 근거 문서, 환경 사이의 이관과 표준과 다른 곳의 자동 비교(2026-12-29): 구현, [ADR-101](adr/101-standard-exceptions.md), [명세](standard-exceptions.md).

시스템 관리자가 화면에서 개발·검증·운영 환경을 고르고 최초 설치 때 묻는 기능, 역할별 환경 표시(2026-12-30): 구현, [ADR-102](adr/102-environment-choice.md).

통합 홈의 묶음 숨기기, "내가 할 일"과 메뉴의 같은 건수(2026-12-30): 구현, [ADR-112](adr/112-hide-home-blocks-and-one-count.md).

모든 기록의 댓글과 처리 이력 탭(2026-12-30): 구현, [ADR-111](adr/111-comments-and-history-on-every-record.md).

`admin`을 모든 역할과 작업 그룹에 자동 배정(2026-12-30): 구현, [ADR-107](adr/107-admin-in-every-role-and-group.md).

운영 콘솔과 업무 화면의 저장 단추를 모두 실제 브라우저로 눌러 점검하고, 찾은 결함을 고쳤습니다(2026-12-30, [화면 점검 결과](audits/2026-12-30-screen-inspection.md)). 자산과 구성항목을 화면에서 연결하고 양쪽에서 볼 수 있으며, 카탈로그의 새 버전을 지금 값으로 시작하고, 구매 입고에서 자산 등록 항목을 함께 입력합니다. 마이그레이션 없음, 시험 `desk/test_console_inspection.py`, `desk/test_e2e_browser.py`의 `test_27`.

워크플로우 흐름도를 업무 단계별 점선 영역과 카드로 그리고, 건 화면에서 진행 상태를 같은 그림으로 봅니다(2026-12-30): 구현, [ADR-103](adr/103-workflow-diagram.md).

표준 예외를 승인받아야만 끌 수 있는 기한과 한도, 진행 흐름도의 일시·기한·예정 표시와 사용 설정, 표준의 이름으로 맞춘 지식 종류·공개 범위·자산 유형·배포 환경(2026-12-30): 구현, [ADR-106](adr/106-exceptions-and-names-of-the-standard.md).

통합시험 재시험에서 찾은 결함과 표준의 남은 차이(전담 역할의 업무 이동 안내, 작업을 시작한 변경의 취소 차단, 장애 목표 시간의 예약 점검, 입고 알림, 시나리오 자료 준비 명령)(2026-12-30): 구현, [ADR-109](adr/109-findings-of-the-retest.md).

이관 버튼과 창의 이름을 "장애 이관", "문제 이관", "변경 이관", "서비스 요청 이관"으로, 실패한 변경과 릴리스에서는 "장애 등록"으로 통일했습니다. 표준 패키지에서 서비스 요청 이관은 접수 담당이, 문제 이관과 변경 이관은 담당자가, 요청의 장애 이관은 담당자와 접수 담당이 합니다. 전에 이관한 문제나 변경이 끝나지 않아도 장애 이관과 서비스 요청 이관을 할 수 있습니다(2026-12-30, 표준 패키지 1.19.0): 구현, [ADR-110](adr/110-names-and-rules-of-transfers.md). 마이그레이션 없음, 시험 `desk/test_registration_names.py`, `desk/test_request_incident_standard.py`, `desk/test_e2e_browser.py`의 `test_33`.

애플리케이션 디자이너에서 숨긴 버튼의 처리는 서버도 거부합니다. 예약 작업, 워크플로우, 외부 연계의 자동 처리는 계속됩니다. "화면에서 숨김"을 체크하면 확인 창이 먼저 열려, 막히는 것과 계속되는 것, 단계를 끝내는 버튼이면 어느 단계가 막히는지 알립니다. 전에 숨긴 버튼도 이 판부터 서버에서 막힙니다. 수정·등록 버튼은 숨길 수 없는 까닭을 (?)로 보이고, 워크플로우의 "버튼 노출"에는 처리까지 막힌다는 설명을 더했습니다(2026-12-30, [ADR-113](adr/113-notice-before-hiding-a-button.md)). 데이터 구조는 바뀌지 않습니다.

표준의 업무별 표를 한 칸씩 대조해 단계마다 받는 것을 맞추었습니다(2026-12-31, 표준 패키지 1.20.0). 첨부는 등록 화면부터 종료 전까지 등록한 사람과 처리하는 사람이 올리고 종료와 승인 단계에서는 받지 않습니다. 작업지시와 지식에도 첨부가 있습니다. 표준에서는 문제와 변경을 등록할 때 담당 그룹과 계획을 받지 않고, 변경 등급과 구성항목의 바꿀 값은 변경계획에서만 정합니다. 버튼이 보이는 단계(담당자 이관, 지식 등록, 장애 전파, 장애 등록, 그룹에 되돌리기), 자산의 모델과 보관 위치, 구성항목의 담당 그룹과 유형별 입력란도 맞추었습니다: 구현, [ADR-115](adr/115-what-each-stage-takes.md). 마이그레이션 0105, 시험 `desk/test_record_files.py`, `desk/test_matrix_cells.py`, `desk/test_e2e_browser.py`의 `test_36`.

시작 화면의 지표 묶음과 카드형 바로가기에서 한 행의 카드 수(1~8개)를 시작 센터 편집기에서 고르고, 지표 묶음의 지표를 8개까지 두는 것을 **구현**했습니다(2026-12-31, [ADR-116](adr/116-cards-per-row.md)). 고르지 않으면 전과 같습니다. 마이그레이션 없음, 시험 `desk/test_start_centers.py`, `desk/test_e2e_browser.py`.
