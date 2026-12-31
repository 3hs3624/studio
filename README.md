# Studio — 통합 IT 관리 솔루션

IBM Maximo IT가 다루는 업무 영역을 참고하여 IT 서비스·자산·구성·변경·구매·계약을 연결하는 독립 제품을 설계합니다. IBM의 공식 제품이나 제휴 프로젝트가 아닙니다.

**현재 상태 (2026-12-20): 메타데이터 엔진 위에 ITSM·ITAM·CMDB·구매 업무 앱을 구성해 실행할 수 있는 MVP입니다.** 후보 기능 45개 중 41개를 부분 구현했고, 외부 시스템 실연동과 운영 출시 검수는 아직입니다. 일부 IBM 공식 기능 근거를 확인했으며, 전체 동등성·라이선스 포함 여부는 검증 전입니다. 기능별 상태는 [기능 대응표 요약](docs/maximo-feature-matrix.md#구현-상태-요약-2026-12-16)을 봅니다.

## 실행과 구현 현황

[Render에서 외부 임시 접속 환경 만들기](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2F3hs3624%2Fstudio%2Ftree%2Fmain) — 서버·DB·HTTPS·계정 자동 구성. 사용자 Render 로그인/배포 승인 필요. 무료 DB 30일 제한 등은 [배포 안내](docs/render-deployment.md)를 확인하십시오.


- [계정·세션 통제 구현](docs/account-security.md)
- [메타데이터 엔진 전환 계획](docs/metadata-engine-plan.md) · [노코드 구성 명세](docs/no-code-platform.md): 데이터베이스 구성·도메인·상태 머신·애플리케이션 디자이너·구성 패키지
- [ITSM 업무 처리](docs/itsm-process-handling.md) · [변경·문제·릴리스](docs/change-management.md) · [CMDB](docs/cmdb.md)
- [워크플로우 편집기](docs/workflow-editor.md) · [Workflow 버전 관리 범위](docs/workflow-versioning.md)
- [통합시험 시나리오](docs/integration-test/README.md)
- [E2E·실연동 인수 절차](docs/e2e-and-integration-acceptance.md)
- [SSO 전 임시 계정·HTTPS 기동](docs/temporary-local-access.md)
- [설치 매뉴얼](docs/manuals/installation-manual.md): 직접 설치와 Docker 설치 방법 선택, 순서, 고려사항, 문제 해결
- [Windows PC에서 Docker로 실행 · 개발계→운영계 배포](docs/windows-docker.md): `docker compose up -d --build --wait`
- [로컬 실행 안내](docs/development.md)
- [구현 범위·검증·제한](docs/first-slice/implementation-status.md)
- [구매·계약·입고·재고](docs/purchasing-inventory.md)
- [자산 등록·지급·반납·이력](docs/assets.md)
- [카탈로그·서비스 요청·승인](docs/service-requests.md)
- [서비스요청 표준 프로세스(개발 분기·만족도) 구성](docs/service-request-satisfaction.md) · [운영자·사용자 매뉴얼](docs/manuals/README.md): 역할별 사용자, 화면 템플릿, 워크플로우, 초기 기준값, 예시 요청 5건 (`setup_service_request_demo`)
- [SLA·달력·알림 구현](docs/sla.md)
- [이메일·메신저 알림](docs/notifications.md)
- [SSO (OIDC)](docs/sso.md)
- [기술 결정 기록(ADR-001~049)](docs/adr/)
- [기술 스택 결정](docs/adr/001-application-stack.md): Django 5.2 LTS, 서버 렌더링 UI, PostgreSQL 운영 기준·SQLite 로컬 개발

주요 구현 범위(모두 부분 구현):

- 플랫폼: 조직·역할·데이터 범위, OIDC SSO·MFA, 메타데이터 카탈로그(객체·속성·도메인)와 구성 적용(실제 DDL), 설정형 상태 머신, 화면·워크플로우·애플리케이션 디자이너, 복합 조건식, 에스컬레이션·액션·통신 템플릿, 구성 패키지, 이메일·메신저·SMS 알림
- 서비스 운영: 장애·서비스 요청·문제·변경·릴리스, 그룹 할당·이관·대결, 지식(FAQ·KEDB), SLA와 서비스수준관리(SLM)·실시간 현황, 메일·이벤트 접수, 문서함, 우선순위 규칙, 보고서 디자이너
- 자산·구성: 자산 수명주기, CMDB 관계·대사·영향 분석·기준선, CI 자동 수집기, 소프트웨어 라이선스
- 구매·재고·계약: 구매 요청·승인·발주·부분 입고·반품, 창고·실사, 계약 한도·갱신·만료 알림, 비용 집계
- 연계: REST 등 API 정의·호출, 그룹웨어 결재, Jenkins·GitHub Actions, 인사 연동 (외부 시스템 실연동은 미검증)

주기 작업(알림 발송·에스컬레이션·연계 큐·장애 목표 시간 점검 등)은 `run_platform_worker` 워커가 실행합니다.

## 설계 문서

- [기능 대응표](docs/maximo-feature-matrix.md): 기능 ID, 범위, 단계, 인수 기준
- [요구사항](docs/requirements.md): 사용자·업무 흐름·운영 조건
- [시스템 아키텍처 정의서](docs/architecture.md): 구성, 엔진, 데이터, 보안, 연계, 설치, 구현 상태
- [데이터 모델](docs/domain-model.md): 핵심 엔터티와 정합성
- [로드맵](docs/roadmap.md): 의존성·완료 조건·다음 작업

## 첫 구현 상세 설계

- [IBM 공식 근거·차이](docs/ibm-evidence.md)
- [화면·권한·상태 전이](docs/first-slice/screens.md)
- [API 계약](docs/first-slice/api-contract.md)
- [DB 명세](docs/first-slice/database.md)
- [인수 계획](docs/first-slice/acceptance.md)

총 45개 후보 기능을 관리합니다. 위 문서는 2026-11-04 첫 구현 묶음(장애 접수·배정·해결·확인, 조직·그룹 권한, 자산·CI 조회·연결)의 상세 설계이며, 이후 범위는 영역별 명세와 ADR에 있습니다. 현재 상세 현황은 [구현 현황](docs/first-slice/implementation-status.md)을 참조하십시오.

## 제품 방향

기능 전체 체계를 먼저 설계하고, 공통 플랫폼→서비스 운영→자산 수명주기→변경·구성 통제→소프트웨어·연동 고도화 순으로 구현합니다. 대표 흐름은 장비 신청부터 구매·지급·반납까지, 장애 접수부터 문제 분석·변경·해결까지입니다.

## 초기 가정

한국어 우선 웹 서비스, 단일 기업 내 다중 조직, 단일 배포를 출발점으로 합니다. SaaS 고객사 격리와 내부 설치형 배포의 동시 지원은 미확정입니다. 초기 기술 스택은 ADR-001에 기록했습니다. 성능 수치·운영 SLA·전체 일정은 확정되지 않았습니다. 공개 저장소에는 실사용자 정보·자격증명·고객사 문서를 저장하지 않습니다.

문서 기준일: 2026-12-20 (최초 2026-11-04). 기능 변경은 대응표 ID와 인수 기준을 함께 갱신합니다.
