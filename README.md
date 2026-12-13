# Studio — 통합 IT 관리 솔루션

IBM Maximo IT가 다루는 업무 영역을 참고하여 IT 서비스·자산·구성·변경·구매·계약을 연결하는 독립 제품을 설계합니다. IBM의 공식 제품이나 제휴 프로젝트가 아닙니다.

**현재 상태: 서비스 운영·자산·구매·재고 흐름을 실행할 수 있는 초기 버전입니다.** 일부 IBM 공식 기능 근거를 확인했으며, 전체 동등성·라이선스 포함 여부는 검증 전입니다.

## 실행과 구현 현황

[Render에서 외부 임시 접속 환경 만들기](https://render.com/deploy?repo=https%3A%2F%2Fgithub.com%2F3hs3624%2Fstudio%2Ftree%2Fmain) — 서버·DB·HTTPS·계정 자동 구성. 사용자 Render 로그인/배포 승인 필요. 무료 DB 30일 제한 등은 [배포 안내](docs/render-deployment.md)를 확인하십시오.


- [계정·세션 통제 구현](docs/account-security.md)
- [Workflow 버전 관리 개발 범위](docs/workflow-versioning.md)
- [SSO 전 임시 계정·HTTPS 기동](docs/temporary-local-access.md)
- [로컬 실행 안내](docs/development.md)
- [구현 범위·검증·제한](docs/first-slice/implementation-status.md)
- [구매·계약·입고·재고](docs/purchasing-inventory.md)
- [자산 등록·지급·반납·이력](docs/assets.md)
- [카탈로그·서비스 요청·승인](docs/service-requests.md)
- [서비스요청 표준 프로세스(개발 분기·만족도) 구성](docs/service-request-satisfaction.md) · [운영자·사용자 매뉴얼](docs/manuals/README.md): 역할별 사용자, 화면 템플릿, 워크플로우, 초기 기준값, 예시 요청 5건 (`setup_service_request_demo`)
- [SLA·달력·알림 구현](docs/sla.md)
- [이메일·메신저 알림](docs/notifications.md)
- [SSO (OIDC)](docs/sso.md)
- [기술 스택 결정](docs/adr/001-application-stack.md): Django 5.2 LTS, 서버 렌더링 UI, PostgreSQL 운영 기준·SQLite 로컬 개발

직원 접수→관리자 배정→담당자 처리·해결→요청자 확인·종료를 지원합니다. 공개/내부 댓글, 자산·CI 조회·연결, 조직별 접근 제어, 역할·그룹 관리와 감사 기록을 포함합니다. SLA 정책·업무 달력, 응답·해결 시간 계산, 애플리케이션 알림함도 지원합니다. 주기 평가 작업은 별도로 설정해야 합니다. 카탈로그 양식 게시·그룹별 공개, 지정 승인자의 승인·반려, 재신청과 서비스 요청 처리를 추가했습니다. 자산 관리자 권한으로 등록·지급·반납·이동·폐기를 기록하고 서비스 요청과 연결할 수 있습니다. 구매 요청·지정 승인·발주·부분 입고, 계약 한도 통제, 창고 이동·출고와 장비 자산의 재고 연동을 추가했습니다. 알림함 알림의 이메일·카카오워크·Slack·Teams·웹훅 발송과 OIDC SSO를 추가했습니다(2026-12-13).

## 설계 문서

- [기능 대응표](docs/maximo-feature-matrix.md): 기능 ID, 범위, 단계, 인수 기준
- [요구사항](docs/requirements.md): 사용자·업무 흐름·운영 조건
- [아키텍처](docs/architecture.md): 시스템 경계·보안·연동
- [데이터 모델](docs/domain-model.md): 핵심 엔터티와 정합성
- [로드맵](docs/roadmap.md): 의존성·완료 조건·다음 작업

## 첫 구현 상세 설계

- [IBM 공식 근거·차이](docs/ibm-evidence.md)
- [화면·권한·상태 전이](docs/first-slice/screens.md)
- [API 계약](docs/first-slice/api-contract.md)
- [DB 명세](docs/first-slice/database.md)
- [인수 계획](docs/first-slice/acceptance.md)

총 45개 후보 기능을 관리합니다. 첫 구현 묶음은 장애 접수·배정·해결·확인, 조직·그룹 권한과 자산·CI 조회·연결입니다. 해당 기능 ID 전체가 완료된 것은 아니며 상세 현황은 구현 기록을 참조하십시오.

## 제품 방향

기능 전체 체계를 먼저 설계하고, 공통 플랫폼→서비스 운영→자산 수명주기→변경·구성 통제→소프트웨어·연동 고도화 순으로 구현합니다. 대표 흐름은 장비 신청부터 구매·지급·반납까지, 장애 접수부터 문제 분석·변경·해결까지입니다.

## 초기 가정

한국어 우선 웹 서비스, 단일 기업 내 다중 조직, 단일 배포를 출발점으로 합니다. SaaS 고객사 격리와 내부 설치형 배포의 동시 지원은 미확정입니다. 초기 기술 스택은 ADR-001에 기록했습니다. 성능 수치·운영 SLA·전체 일정은 확정되지 않았습니다. 공개 저장소에는 실사용자 정보·자격증명·고객사 문서를 저장하지 않습니다.

문서 기준일: 2026-11-04. 기능 변경은 대응표 ID와 인수 기준을 함께 갱신합니다.
