# 화면 목록 (화면설계서 2.27)

기준: 표준 프로세스 반영본(마이그레이션 0107), 2026-12-31. 화면마다의 배치, 구성, 항목은 [화면설계서.pptx](README.md)에 있다. 관련 기능 ID는 [기능명세서](functional-spec.md)를 본다. "표준 프로세스"가 붙은 화면과 월 평가 화면은 표준 패키지를 설치하거나 월 평가를 켜야 나온다.

| 화면 ID | 영역 | 화면 이름 | 주소 | 권한 | 관련 기능 |
|---|---|---|---|---|---|
| COM-01 | 공통·포털 | 로그인 | `/login/` | 공개 | SEC-02, SEC-03 |
| COM-02 | 공통·포털 | 통합 포털 | `/` | 로그인 사용자 | COMMON-01, COMMON-02, COMMON-03 |
| COM-03 | 공통·포털 | IT서비스 현황 | `/systems/service` | 로그인 사용자 | COMMON-01, COMMON-03 |
| COM-04 | 공통·포털 | IT자산 현황 | `/systems/asset` | 로그인 사용자 | COMMON-01, COMMON-03 |
| COM-04-1 | 공통·포털 | IT자산 현황(건수 현황을 편 상태) | `/systems/asset` | 로그인 사용자 | COMMON-01, COMMON-03 |
| COM-05 | 공통·포털 | IT자원 현황 | `/systems/resource` | 로그인 사용자 | COMMON-01, ITRM-01 |
| COM-06 | 공통·포털 | 내가 할 일 | `/tasks/todo` | 로그인 사용자 | COMMON-02 |
| COM-07 | 공통·포털 | 알림함 | `/notifications` | 로그인 사용자 | COMMON-05 |
| COM-08 | 공통·포털 | 피드백 목록 | `/feedback` | 로그인 사용자 | COMMON-07 |
| COM-09 | 공통·포털 | 사용자 정보 | `상단 이름 단추` | 로그인 사용자 | IAM-01, IAM-04, IAM-06 |
| COM-10 | 공통·포털 | 계정 보안 | `/account/security` | 로그인 사용자 | SEC-02 |
| COM-11 | 공통·포털 | 대결 설정 | `/account/delegation` | 로그인 사용자 | IAM-06 |
| COM-11-1 | 공통·포털 | 대결 설정(프로세스별 지정) | `/account/delegation` | 로그인 사용자 | IAM-06 |
| COM-12 | 공통·포털 | 공지 | `/notices` | 로그인 사용자. 등록은 service.manage | COMMON-08 |
| COM-13 | 공통·포털 | 코드 작명 안내 | 코드를 직접 입력하는 생성 화면 | 화면마다의 생성 권한 | OPS-02 |
| COM-14 | 공통·포털 | 등록·수정 모달 | 목록과 상세 화면의 등록·수정 | 화면마다의 등록·수정 권한 | 공통 규칙 |
| COM-15 | 공통·포털 | 저장 전 확인 창 | 입력한 모달을 닫을 때 | 화면마다의 등록·수정 권한 | 공통 규칙 |
| COM-16 | 공통·포털 | 통합 검색 | `/search` | 로그인 사용자 | COMMON-09 |
| COM-17 | 공통·포털 | 로그인 종료 알림 | 로그인이 끝나기 전 | 로그인 사용자 | SEC-01 |
| COM-18 | 공통·포털 | 열 수 없는 화면 | 없거나 볼 수 없는 주소 | 로그인 사용자 | 공통 규칙 |
| COM-19 | 공통·포털 | 접은 왼쪽 메뉴 | 모든 업무 화면 | 로그인 사용자 | COMMON-04 |
| COM-20 | 공통·포털 | 전화번호 수정 | `/account/contacts` | 로그인 사용자 | IAM-01 |
| SVC-01 | IT서비스 관리 | 서비스 카탈로그 | `/catalog` | 로그인 사용자 | ITSM-01 |
| SVC-02 | IT서비스 관리 | 요청 등록 | `/catalog/items/{id}` | 공개 대상 | ITSM-01, ITSM-02 |
| SVC-03 | IT서비스 관리 | 내 서비스 요청 | `/portal/requests` | 로그인 사용자 | ITSM-02 |
| SVC-04 | IT서비스 관리 | 서비스 요청 관리 | `/work/requests` | service.work | ITSM-02, ITSM-08 |
| SVC-05 | IT서비스 관리 | 서비스 요청 상세 | `/portal/requests/{id}` | 요청자, service.work | ITSM-02, ITSM-08, COMMON-06 |
| SVC-06 | IT서비스 관리 | 장애 등록 | `/portal/incidents/new` | 로그인 사용자 | ITSM-03 |
| SVC-07 | IT서비스 관리 | 장애 관리 | `/work/incidents` | service.work | ITSM-03 |
| SVC-07-1 | IT서비스 관리 | 장애 관리(표준 프로세스) | `/work/incidents` | service.work | ITSM-03, OPS-05 |
| SVC-07-2 | IT서비스 관리 | 담당 그룹 일괄 변경 | `/work/incidents의 담당 그룹 변경` | service.work | ITSM-08 |
| SVC-08 | IT서비스 관리 | 장애 상세 | `/work/incidents/{id}` | service.work | ITSM-03, SLM-01, COMMON-06 |
| SVC-08-1 | IT서비스 관리 | 장애 담당자 이관 | `/work/incidents/{id}의 담당자 이관` | 담당자, 그룹 매니저 | ITSM-08 |
| SVC-08-2 | IT서비스 관리 | 장애 처리완료 | `/work/incidents/{id}의 처리완료` | 담당자 | ITSM-03, ITSM-13 |
| SVC-08-3 | IT서비스 관리 | 지식 검색 | `/work/incidents/{id}의 지식 검색` | service.work | ITSM-13, ITSM-15 |
| SVC-08-4 | IT서비스 관리 | 장애 접수 | `/work/incidents/{id}의 접수` | 접수 담당, 처리 담당자, 그룹 매니저 | ITSM-03, ITSM-08 |
| SVC-08-5 | IT서비스 관리 | 장애 상세(표준 프로세스) | `/work/incidents/{id}` | service.work | ITSM-10, ITSM-17 |
| SVC-08-6 | IT서비스 관리 | 장애 처리완료(표준 프로세스) | `/work/incidents/{id}의 처리완료` | service.work | ITSM-10, ITSM-03 |
| SVC-09 | IT서비스 관리 | 문제 관리 | `/work/problems` | service.work | ITSM-04 |
| SVC-09-1 | IT서비스 관리 | 문제 등록 | `/work/problems/new` | service.work | ITSM-04 |
| SVC-10 | IT서비스 관리 | 문제 상세 | `/work/problems/{id}` | service.work | ITSM-04, ITSM-09 |
| SVC-11 | IT서비스 관리 | 변경 관리 | `/work/changes` | service.work | ITSM-05 |
| SVC-12 | IT서비스 관리 | 변경 등록 | `/work/changes/new` | service.work, change.manage | ITSM-05 |
| SVC-13 | IT서비스 관리 | 변경 상세 | `/work/changes/{id}` | service.work, change.manage | ITSM-05, ITSM-06 |
| SVC-13-1 | IT서비스 관리 | 변경 달력 | `/work/changes/calendar` | service.work | ITSM-05 |
| SVC-13-2 | IT서비스 관리 | 변경 계획완료(표준 프로세스) | `/work/changes/{id}의 계획완료` | 담당자, 변경 관리자 | ITSM-05, OPS-05 |
| SVC-13-3 | IT서비스 관리 | 변경 승인(업무별 결재선) | `/work/changes/{id}` | service.work, change.manage | ITSM-05, WF-04 |
| SVC-13-4 | IT서비스 관리 | 진행 흐름도 창 | `/work/changes/{id}` 등 업무 상세 | 그 건을 볼 수 있는 사람 | WF-03 |
| SVC-13-5 | IT서비스 관리 | 변경 승인(부재 위원의 대리자) | `/work/changes/{id}` | service.work, change.manage | ITSM-05, IAM-06 |
| SVC-14 | IT서비스 관리 | 변경 작업 지시 | `/work/change-tasks` | service.work, change.manage | ITSM-06 |
| SVC-15 | IT서비스 관리 | 릴리스 관리 | `/work/releases` | service.work, change.manage | ITSM-07 |
| SVC-16 | IT서비스 관리 | 릴리스 상세 | `/work/releases/{id}` | service.work, change.manage | ITSM-07 |
| SVC-17 | IT서비스 관리 | 지식·FAQ 목록 | `/knowledge` | 로그인 사용자 | ITSM-13 |
| SVC-18 | IT서비스 관리 | 지식 상세 | `/knowledge/{id}` | 로그인 사용자 | ITSM-13 |
| SVC-19 | IT서비스 관리 | 웹 문서함 | `/documents` | 로그인 사용자 | ITSM-14 |
| SVC-20 | IT서비스 관리 | 문서 상세 | `/documents/{id}` | 문서 열람 대상 | ITSM-14 |
| SVC-21 | IT서비스 관리 | 결재함 | `/approvals` | 로그인 사용자 | ITSM-02, WF-03 |
| SVC-22 | IT서비스 관리 | 워크플로우 업무 | `/processes` | workflow.use | WF-03, FORM-02 |
| SVC-23 | IT서비스 관리 | 서비스 수준 계약 | `/slm/contracts` | service.manage | SLM-03 |
| SVC-24 | IT서비스 관리 | 서비스 수준 계약 상세 | `/slm/contracts/{id}` | service.manage | SLM-03 |
| SVC-25 | IT서비스 관리 | 실시간 SLA | `/slm/live` | service.manage | SLM-04 |
| SVC-26 | IT서비스 관리 | 전화 접수(CTI) | `/work/cti` | service.work | ITSM-16 |
| SVC-27 | IT서비스 관리 | SLA 월 평가 목록 | `/slm/evaluations` | service.manage | SLM-05, SLM-03 |
| SVC-28 | IT서비스 관리 | SLA 월 평가 상세 | `/slm/evaluations/{id}` | service.manage | SLM-05, SLM-03 |
| SVC-29 | IT서비스 관리 | 종합점수 현황 | `/slm/scores` | service.manage | SLM-03, SLM-05 |
| SVC-30 | IT서비스 관리 | 서비스 목록 | `/slm/services` | service.manage | SLM-03 |
| SVC-31 | IT서비스 관리 | KPI Pool | `/slm/kpis` | service.manage | SLM-03 |
| SVC-32 | IT서비스 관리 | 월간 서비스 보고서 | `/slm/evaluations/{id}/report` | service.manage | SLM-06 |
| SVC-33 | IT서비스 관리 | 서비스요청 현황 | `/work/requests/open` | service.work | COMMON-01, ITSM-02 |
| SVC-33-1 | IT서비스 관리 | 서비스요청 현황(건수 현황을 편 상태) | `/work/requests/open` | service.work | COMMON-01, ITSM-02 |
| SVC-34 | IT서비스 관리 | 장애 현황 | `/work/incidents/open` | service.work | COMMON-01, ITSM-03 |
| SVC-34-1 | IT서비스 관리 | 장애 현황(건수 현황을 편 상태) | `/work/incidents/open` | service.work | COMMON-01, ITSM-03 |
| SVC-35 | IT서비스 관리 | 문제 현황 | `/work/problems/open` | service.work | COMMON-01, ITSM-04 |
| SVC-35-1 | IT서비스 관리 | 문제 현황(건수 현황을 편 상태) | `/work/problems/open` | service.work | COMMON-01, ITSM-04 |
| SVC-36 | IT서비스 관리 | 변경 현황 | `/work/changes/open` | service.work | COMMON-01, ITSM-05 |
| SVC-36-1 | IT서비스 관리 | 변경 현황(건수 현황을 편 상태) | `/work/changes/open` | service.work | COMMON-01, ITSM-05 |
| SVC-37 | IT서비스 관리 | 작업 현황 | `/work/change-tasks/open` | service.work, change.manage | COMMON-01, ITSM-06 |
| SVC-37-1 | IT서비스 관리 | 작업 현황(건수 현황을 편 상태) | `/work/change-tasks/open` | service.work, change.manage | COMMON-01, ITSM-06 |
| AST-01 | IT자산·구매 | 자산 대장 | `/assets` | asset.manage, resource.read | ITAM-01 |
| AST-02 | IT자산·구매 | 자산 등록 | `/assets/new` | asset.manage | ITAM-01 |
| AST-03 | IT자산·구매 | 자산 상세 | `/assets/{id}` | asset.manage, resource.read | ITAM-01, ITAM-03 |
| AST-03-1 | IT자산·구매 | 자산 입고 확인 | `/assets/{id}의 입고 확인` | asset.manage | ITAM-01 |
| AST-04 | IT자산·구매 | 내 지급 자산 | `/my-assets` | 로그인 사용자 | ITAM-01 |
| AST-05 | IT자산·구매 | 소프트웨어 라이선스 | `/work/licenses` | license.manage | ITAM-06 |
| AST-06 | IT자산·구매 | 구매 요청 목록 | `/procurement/requisitions` | procurement.manage 등 | ITAM-02 |
| AST-07 | IT자산·구매 | 구매 요청 등록 | `/procurement/requisitions/new` | service.manage 등 | ITAM-02 |
| AST-08 | IT자산·구매 | 구매 요청 상세 | `/procurement/requisitions/{id}` | procurement.manage 등 | ITAM-02 |
| AST-09 | IT자산·구매 | 발주 목록 | `/procurement/orders` | procurement.manage 등 | ITAM-02 |
| AST-10 | IT자산·구매 | 발주 상세 | `/procurement/orders/{id}` | procurement.manage 등 | ITAM-02, ITAM-04 |
| AST-11 | IT자산·구매 | 비용 현황 | `/procurement/costs` | procurement.manage | ITAM-05 |
| AST-12 | IT자산·구매 | 창고·재고 | `/inventory` | inventory.manage | ITAM-04 |
| AST-13 | IT자산·구매 | 재고 이동 이력 | `/inventory/movements` | inventory.manage | ITAM-04 |
| AST-14 | IT자산·구매 | 재고 실사 | `/inventory/counts` | inventory.manage | ITAM-04 |
| AST-15 | IT자산·구매 | 재고 실사 상세 | `/inventory/counts/{id}` | inventory.manage | ITAM-04 |
| AST-16 | IT자산·구매 | 계약 목록 | `/contracts` | procurement.manage | ITAM-03 |
| AST-17 | IT자산·구매 | 계약 상세 | `/contracts/{id}` | procurement.manage | ITAM-03 |
| AST-18 | IT자산·구매 | 자산 엑셀 일괄 등록 | `/assets/import` | asset.manage | ITAM-01 |
| RES-01 | IT자원·CMDB | 구성항목 대장 | `/cis` | resource.read | CMDB-01 |
| RES-02 | IT자원·CMDB | 구성항목 상세 | `/cis/{id}` | resource.read | CMDB-01, CMDB-02 |
| RES-03 | IT자원·CMDB | CMDB 대사·기준선 | `/work/cmdb` | resource.read, cmdb.manage | CMDB-02, CMDB-03 |
| RES-03-1 | IT자원·CMDB | 구성항목 등록 | `/work/cmdb의 구성항목 등록` | cmdb.manage | CMDB-01 |
| RES-04 | IT자원·CMDB | CI 관계와 영향 분석 | `/work/cmdb/cis/{id}` | resource.read, cmdb.manage | CMDB-02 |
| RES-05 | IT자원·CMDB | 기준선 비교 | `/work/cmdb/baselines/{id}` | resource.read | CMDB-02 |
| RES-06 | IT자원·CMDB | 소스 변경 목록 | `/resources/changes` | delivery.read | ITRM-01 |
| RES-07 | IT자원·CMDB | 배포 목록 | `/resources/deployments` | delivery.read | ITRM-01 |
| RPT-01 | 보고서·업무 앱 | 보고서 목록 | `/reports` | 로그인 사용자 | RPT-01 |
| RPT-02 | 보고서·업무 앱 | 보고서 상세 | `/reports/{id}` | 로그인 사용자 | RPT-01 |
| APP-01 | 보고서·업무 앱 | 업무 앱 목록 | `/apps` | 로그인 사용자 | FORM-04 |
| APP-02 | 보고서·업무 앱 | 업무 앱 레코드 목록 | `/apps/{code}` | 앱 권한 | FORM-04, DATA-02 |
| APP-03 | 보고서·업무 앱 | 업무 앱 레코드 등록 | `/apps/{code}/new` | 앱 권한 | FORM-04, DATA-02 |
| CON-01 | 운영 콘솔: 조직·보안 | 콘솔 홈 | `/console` | 콘솔 접근 | COMMON-01 |
| CON-01-1 | 운영 콘솔: 조직·보안 | 운영 시작 전 확인 창 | `/?launch=open`, `/console?launch=open` | config.manage | OPS-09 |
| CON-02 | 운영 콘솔: 조직·보안 | 사용자 관리 | `/console/users` | 콘솔 접근, users.manage | IAM-01, IAM-02 |
| CON-02-1 | 운영 콘솔: 조직·보안 | 사용자 등록 창 | `/console/users의 사용자 등록` | 콘솔 접근, users.manage | IAM-01 |
| CON-03 | 운영 콘솔: 조직·보안 | 사용자 상세 | `/console/users/{id}` | 콘솔 접근, users.manage | IAM-01, SEC-05 |
| CON-03-1 | 운영 콘솔: 조직·보안 | 사용자 정보 수정 창 | `/console/users/{id}의 정보 수정` | 콘솔 접근, users.manage | IAM-01, SEC-05 |
| CON-04 | 운영 콘솔: 조직·보안 | 조직·권한: 부서 | `/console/access?tab=departments` | 콘솔 접근, iam.manage | IAM-03 |
| CON-05 | 운영 콘솔: 조직·보안 | 조직·권한: 메뉴와 데이터 범위 | `/console/access?tab=menus` | 콘솔 접근, iam.manage | IAM-05 |
| CON-05-1 | 운영 콘솔: 조직·보안 | 조직·권한: 역할 | `/console/access?tab=roles` | 콘솔 접근, iam.manage | IAM-04 |
| CON-05-5 | 운영 콘솔: 조직·보안 | 조직·권한: 역할 부여 창 | `/console/access?tab=roles의 역할 부여` | 콘솔 접근, iam.manage | IAM-04 |
| CON-05-2 | 운영 콘솔: 조직·보안 | 조직·권한: 일괄 배정 | `/console/access?tab=bulk` | 콘솔 접근, iam.manage | IAM-04 |
| CON-05-3 | 운영 콘솔: 조직·보안 | 사용자 상세: 보유 역할 | `/console/users/{id}?tab=roles` | 콘솔 접근, users.manage. 변경은 iam.manage | IAM-01, IAM-04 |
| CON-05-6 | 운영 콘솔: 조직·보안 | 사용자 상세: 대결 | `/console/users/{id}?tab=delegation` | 콘솔 접근, users.manage | IAM-01, IAM-06 |
| CON-05-7 | 운영 콘솔: 조직·보안 | 대결 등록 창 | `/console/users/{id}?tab=delegation의 대결 등록` | 콘솔 접근, users.manage | IAM-01, IAM-06 |
| CON-05-4 | 운영 콘솔: 조직·보안 | 민감 작업 재인증 창 | 재인증이 필요한 화면 | 로그인 사용자 | SEC-02 |
| CON-06 | 운영 콘솔: 조직·보안 | 역할 관리 | `/console/roles` | 콘솔 접근, iam.manage | IAM-04 |
| CON-07 | 운영 콘솔: 조직·보안 | 그룹 관리 | `/console/groups` | 콘솔 접근, iam.manage | IAM-04, ITSM-08 |
| CON-07-1 | 운영 콘솔: 조직·보안 | 그룹 상세 | `/console/groups/{id}` | 콘솔 접근, iam.manage | IAM-04, ITSM-08 |
| CON-07-2 | 운영 콘솔: 조직·보안 | 그룹 등록 | `/console/groups/new` | 콘솔 접근, iam.manage | IAM-04, ITSM-08 |
| CON-07-3 | 운영 콘솔: 조직·보안 | 그룹 삭제 | `/console/groups/{id}의 삭제` | 콘솔 접근, iam.manage | IAM-04, ITSM-08 |
| CON-08 | 운영 콘솔: 조직·보안 | 보안 정책 | `/console/security` | 콘솔 접근, security.manage | SEC-01 |
| CON-08-1 | 운영 콘솔: 조직·보안 | 보안 정책 상세 | `/console/security/{category}` | 콘솔 접근, security.manage | SEC-01 |
| CON-09 | 운영 콘솔: 조직·보안 | 개인정보 접속기록 | `/console/privacy-access` | 콘솔 접근, security.manage | SEC-05 |
| CON-10 | 운영 콘솔: 조직·보안 | SSO 연동 | `/console/sso` | 콘솔 접근, security.manage | SEC-03 |
| CON-11 | 운영 콘솔: 조직·보안 | 인사 연동 | `/console/hr` | 콘솔 접근, users.manage | INT-05 |
| CON-12 | 운영 콘솔: 조직·보안 | 데이터 보관·파기 | `/console/retention` | retention.manage | SEC-07 |
| CFG-01 | 운영 콘솔: 구성 | 데이터베이스 구성 목록 | `/console/objects` | 콘솔 접근, config.manage | DATA-01 |
| CFG-02 | 운영 콘솔: 구성 | 데이터베이스 구성 상세 | `/console/objects/{key}` | 콘솔 접근, config.manage | DATA-01, DATA-04, DATA-05, SEC-04 |
| CFG-02-1 | 운영 콘솔: 구성 | 목록 조건 만들기 | `/console/objects/{code}의 목록 등록` | 콘솔 접근, config.manage | DATA-05, AUTO-01 |
| CFG-03 | 운영 콘솔: 구성 | 도메인 | `/console/domains` | 콘솔 접근, config.manage | DATA-03 |
| CFG-04 | 운영 콘솔: 구성 | 공통코드 | `/console/codes/{id}` | 콘솔 접근, code.read | CODE-01 |
| CFG-05 | 운영 콘솔: 구성 | 엔티티 | `/console/entities/{id}` | 콘솔 접근, entity.read | DATA-02 |
| CFG-06 | 운영 콘솔: 구성 | 애플리케이션 목록 | `/console/apps` | 콘솔 접근, config.manage | FORM-03 |
| CFG-07 | 운영 콘솔: 구성 | 애플리케이션 디자이너 | `/console/apps/{code}` | 콘솔 접근, config.manage | FORM-03 |
| CFG-07-1 | 운영 콘솔: 구성 | 건수 현황 설정 | `/console/apps/{code}의 건수 현황` | 콘솔 접근, config.manage | FORM-03 |
| CFG-08 | 운영 콘솔: 구성 | 화면 관리 | `/console/screens` | 콘솔 접근, workflow.manage | FORM-01 |
| CFG-09 | 운영 콘솔: 구성 | 화면 상세와 디자이너 | `/console/screens/{id}` | 콘솔 접근, workflow.manage | FORM-01 |
| CFG-09-1 | 운영 콘솔: 구성 | 화면 디자이너 | `/console/screens/{id}의 화면 디자이너 열기` | 콘솔 접근, workflow.manage | FORM-01 |
| CFG-10 | 운영 콘솔: 구성 | 워크플로우 목록 | `/console/workflows` | 콘솔 접근, workflow.manage | WF-01 |
| CFG-11 | 운영 콘솔: 구성 | 워크플로우 상세와 디자이너 | `/console/workflows/{id}` | 콘솔 접근, workflow.manage | WF-01, WF-06, FORM-02 |
| CFG-11-1 | 운영 콘솔: 구성 | 워크플로우 모의 실행 | `/console/workflows/{id}의 모의 실행` | 콘솔 접근, workflow.manage | WF-01 |
| CFG-12 | 운영 콘솔: 구성 | 결재선 | `/console/approval-lines` | 콘솔 접근, workflow.manage | WF-04 |
| CFG-12-1 | 운영 콘솔: 구성 | 업무별 결재선 | `/console/approval-lines/{id}` | 콘솔 접근, workflow.manage | WF-04 |
| CFG-13 | 운영 콘솔: 구성 | 조건식 | `/console/conditions/{code}` | 콘솔 접근, config.manage | AUTO-01 |
| CFG-14 | 운영 콘솔: 구성 | 자동화: 에스컬레이션·액션·템플릿 | `/console/automation` | 콘솔 접근, config.manage | AUTO-02, AUTO-03 |
| CFG-15 | 운영 콘솔: 구성 | 결정 테이블 | `/console/decision-tables` | 콘솔 접근, service.manage | ITSM-12 |
| CFG-16 | 운영 콘솔: 구성 | ITSM 규칙 | `/console/itsm-rules` | 콘솔 접근, service.manage | ITSM-12, ITSM-09 |
| CFG-17 | 운영 콘솔: 구성 | 스케줄러 | `/console/scheduler` | 콘솔 접근, 플랫폼 운영자 | AUTO-04 |
| CFG-18 | 운영 콘솔: 구성 | 시작 센터 | `/console/start-centers/{id}` | 콘솔 접근, config.manage | COMMON-03 |
| CFG-19 | 운영 콘솔: 구성 | 메뉴 구성 | `/console/menus` | 콘솔 접근, config.manage | COMMON-04 |
| CFG-20 | 운영 콘솔: 구성 | 시스템 속성 | `/console/properties` | 콘솔 접근, config.manage | OPS-02 |
| CFG-20-1 | 운영 콘솔: 구성 | 시스템 속성 수정 창 | `/console/properties의 수정` | 콘솔 접근, config.manage | OPS-02, IAM-01 |
| CFG-21 | 운영 콘솔: 구성 | 카탈로그 설정 | `/console/catalog` | 콘솔 접근, service.manage | ITSM-01 |
| CFG-22 | 운영 콘솔: 구성 | SLA 설정 | `/console/sla` | 콘솔 접근, service.manage | SLM-01 |
| CFG-23 | 운영 콘솔: 구성 | 적기처리율 관리 | `/console/slm` | 콘솔 접근, service.manage | SLM-02 |
| CFG-24 | 운영 콘솔: 구성 | 구성 패키지와 이관 | `/console/packages` | 콘솔 접근, config.manage | OPS-01 |
| CFG-25 | 운영 콘솔: 구성 | 표준 패키지 비교 | `/console/packages/standard/{code}` | 콘솔 접근, config.manage | OPS-01 |
| CFG-26 | 운영 콘솔: 구성 | 플러그인 | `/console/plugins` | 콘솔 접근, plugin.read | PLUG-01 |
| CFG-27 | 운영 콘솔: 구성 | 정책 설정 | `/console/policies` | config.manage, policy.approve | OPS-06 |
| CFG-28 | 운영 콘솔: 구성 | 정책 상세 | `/console/policies/{key}` | config.manage, policy.approve | OPS-06 |
| CFG-28-1 | 운영 콘솔: 구성 | 정책 상세: 부재 위임 | `/console/policies/delegation` | config.manage, policy.approve | OPS-06, IAM-06 |
| CFG-29 | 운영 콘솔: 구성 | 고객사 관리 | `/console/customers` | iam.manage | IAM-07 |
| CFG-30 | 운영 콘솔: 구성 | 설정 변경 승인 | `/console/setting-changes` | 콘솔 접근, 각 설정의 권한 | OPS-08 |
| CFG-31 | 운영 콘솔: 구성 | 설정 변경 상세 | `/console/setting-changes/{id}` | 각 설정의 권한, 승인은 policy.approve | OPS-08 |
| CFG-32 | 운영 콘솔: 구성 | 운영 시작 전 확인 | `/console/launch-checks` | config.manage | OPS-09 |
| CFG-33 | 운영 콘솔: 구성 | 표준 예외 관리 | `/console/standard-exceptions` | 콘솔 접근, 설정 권한이나 standard.review | OPS-10 |
| CFG-33-1 | 운영 콘솔: 구성 | 표준 예외 신청 | `/console/standard-exceptions의 표준 예외 신청` | config.manage, workflow.manage, service.manage, standard.review | OPS-10 |
| CFG-34 | 운영 콘솔: 구성 | 표준 예외 상세 | `/console/standard-exceptions/{id}` | 콘솔 접근, 설정 권한이나 standard.review. 승인자는 /standard-exceptions/{id} | OPS-10 |
| CFG-35 | 운영 콘솔: 구성 | 운영 환경 선택 | `/console/environment` | 시스템 관리자 역할 | OPS-11 |
| CFG-35-1 | 운영 콘솔: 구성 | 운영 환경 선택 창 | `/`, `/console`(최초 설치 때) | 시스템 관리자 역할 | OPS-11 |
| LNK-01 | 운영 콘솔: 연계 | API·데이터 연계 | `/console/integrations` | 콘솔 접근, integration.manage | API-01, API-02, API-03 |
| LNK-02 | 운영 콘솔: 연계 | 연계 상태 | `/console/integration-health` | 콘솔 접근, integration.manage | API-06 |
| LNK-03 | 운영 콘솔: 연계 | 외부 시스템 | `/console/external-systems/{id}` | 콘솔 접근, integration.manage | API-04 |
| LNK-04 | 운영 콘솔: 연계 | 발행 채널 | `/console/publish-channels` | 콘솔 접근, integration.manage | API-05 |
| LNK-05 | 운영 콘솔: 연계 | 외부 알림 채널 | `/console/notification-channels` | 콘솔 접근, integration.manage | INT-06 |
