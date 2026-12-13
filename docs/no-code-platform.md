# 노코드 업무 구성 기능 명세

기준일: 2026-12-13. 계획·영향도는 [no-code-platform-plan.md](no-code-platform-plan.md), 설계 결정은 [ADR-004](adr/004-no-code-object-extension.md).

## 1. 업무 객체 구성 (Database Configuration · 애플리케이션 디자이너 · 객체 워크플로우)

콘솔: `/console/objects` (권한 `config.manage`, 워크플로우 연결은 `workflow.manage`).

### 대상 객체

| 코드 | 객체 | 조회 범위 | 확장 속성 입력 권한 |
|---|---|---|---|
| INCIDENT | 장애 | 기존 장애 조회 범위 | 담당 그룹 처리자·서비스 관리자 + 데이터 쓰기 범위 |
| SERVICE_REQUEST | 서비스 요청 | 기존 요청 조회 범위 | 요청 처리자(`request_staff`) |
| ASSET | 자산 | 기존 자산 조회 범위 | 자산 관리자 |
| CI | 구성항목 | 기존 CI 조회 범위 | `asset.manage` |
| PURCHASE_REQUISITION | 구매 요청 | 기존 구매 요청 조회 범위 | 구매 관리자 |
| PURCHASE_ORDER | 발주 | 기존 발주 조회 범위 | 구매 관리자 |
| CONTRACT | 계약 | 계약 기준정보 조회 권한 | 구매 관리자 |

기본 속성(번호·상태·담당자·등록 시각 등)은 화면·워크플로우·조건식에서 읽을 수 있지만 쓸 수 없습니다.

### 확장 속성

- 키: 영문 소문자로 시작, 소문자·숫자·밑줄 40자 이내, 기본 속성 키와 중복 불가.
- 자료형: 공통 자료형 카탈로그의 화면 자료형(문자·긴 문자·정수·실수·고정소수·논리·날짜·시간·사용자·이메일·URL 등). 생성 후 변경 불가.
- 옵션: `max_length`, `minimum`/`maximum`, `precision`/`scale`, `default`/`default_function`, `description`.
- 도메인: 문자형에 공통코드 그룹 연결 → 사용 중인 코드만 입력 가능.
- 필수: 사용자가 값을 저장할 때 검사합니다(워크플로우가 쓰는 경우는 해당 값만 검증).
- 삭제 대신 중지. 중지한 속성의 기존 값은 보존되며 화면·조건식에서 제외됩니다.
- 감사: 정의 변경 `OBJECT_ATTRIBUTE_SAVED`, 값 변경 `OBJECT_ATTRIBUTES_CHANGED`(변경 키 목록만 기록, 값 미기록).

### 화면 연결

게시된 SCREEN 버전 하나를 객체에 연결합니다. 화면 항목은 같은 키·같은 자료형의 객체 속성이어야 연결됩니다. 기본 속성 항목과 화면의 읽기 전용 항목은 입력할 수 없고 서버가 거부합니다(`READ_ONLY_FIELD`). 화면을 연결하지 않으면 사용 중인 확장 속성 전체가 상세 화면 "추가 정보" 패널에 표시됩니다. 패널은 장애·서비스 요청·자산·CI·구매 요청·발주 상세에 있습니다.

### 워크플로우 연결

1. 워크플로우 설계에서 `object_key`(대상 객체)를 지정해 게시합니다.
2. `/console/objects/<코드>`에서 그 버전을 연결하고 자동 시작 여부를 고릅니다.
3. 실행 데이터는 워크플로우에 선언한 항목 중 같은 키의 객체 속성 값으로 초기화됩니다.
4. `ACTION` 노드의 `SET_OBJECT_FIELD`(`field` → `attribute`)로 실행 데이터를 객체 확장 속성에 반영합니다.
5. 같은 객체에 진행 중 실행이 있으면 새로 시작할 수 없습니다(`RUN_EXISTS`).
6. 자동 시작이 실패해도 업무 레코드는 생성되고 `OBJECT_WORKFLOW_START_FAILED` 감사가 남습니다.

API

| 메서드·경로 | 용도 |
|---|---|
| `GET /api/v1/object-config/<코드>` | 기본·확장 속성 조회 (`config.manage`) |
| `POST /api/v1/object-config/<코드>/attribute` | 속성 추가·수정 `{key,label,type,required,active,options?,code_group_id?,position?,expected_version,reason}` |
| `POST /api/v1/object-config/<코드>/screen` | 화면 연결 `{version_id|null,expected_version,reason}` |
| `POST /api/v1/object-config/<코드>/workflow` | 워크플로우 연결 `{version_id,auto_start,active,expected_version,reason}` |
| `GET/POST /api/v1/objects/<코드>/<id>/values` | 확장 값 조회·저장 `{values,expected_version}` (`expected_version`=확장 행 버전, 최초 0) |
| `POST /api/v1/objects/<코드>/<id>/workflow` | 연결 워크플로우 수동 시작 |

모든 POST는 `Idempotency-Key`가 필요하며 설정 변경은 최근 재인증이 필요합니다.
