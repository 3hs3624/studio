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

기본 속성(번호·상태·담당자·등록 시각 등)은 화면·워크플로우·조건식에서 읽을 수 있지만 쓸 수 없습니다. 기존 업무의 항목 단위 열람 제한은 노코드 경로에도 그대로 적용됩니다: 발주의 단가·합계·통화, 계약의 금액·통화는 구매 담당(PROCUREMENT_MANAGER)에게만 값 API·추가 정보 패널·조건 미리보기·통신 템플릿 본문에 나타납니다.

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

모든 POST는 `Idempotency-Key`가 필요하며 본인 확인 정책(ADR-094)의 대상 작업이면 먼저 본인 확인이 필요합니다.

## 2. 조건식 (Conditional Expression Manager · 조건부 화면)

콘솔: `/console/conditions` (권한 `config.manage`). 구현: `desk/conditions.py`.

### 형식

조건식은 JSON 트리이며 코드·SQL을 실행하지 않습니다.

| 형식 | 예 |
|---|---|
| 단일 조건 | `{"field":"priority","op":"lte","value":2}` |
| 항목 간 비교 | `{"field":"due_on","op":"lt","value_field":"promised_on"}` (eq~lte만) |
| 그리고 / 또는 | `{"all":[…]}` / `{"any":[…]}` (각 1~20개) |
| 부정 | `{"not":{…}}` |
| 재사용 참조 | `{"ref":"HIGH_RISK"}` |

연산자: `eq ne gt gte lt lte in not_in empty not_empty contains starts_with between`. `contains`·`starts_with`는 문자 항목에서 대소문자 무시, `between`은 숫자·날짜 항목에서 양 끝 포함. 값이 없거나 자료형이 다르면 비교 연산은 거짓입니다(`ne` 제외). 깊이 6단계, 노드 100개, 참조 순환을 거부합니다.

기존 워크플로우의 단일 조건(`eq ne gt gte lt lte in empty`)은 의미가 그대로입니다(형 일치 비교, 고정소수 처리).

### 조건식 라이브러리

- 코드(대문자)·이름·설명·대상 객체(선택)·식·사용 여부. 대상 객체를 지정하면 그 객체 속성 키로 검증합니다.
- 참조하는 쪽(워크플로우·화면)은 **저장·게시할 때 식을 `snapshot`으로 복사해 고정**합니다. 라이브러리를 고쳐도 게시본·진행 건은 바뀌지 않고, 다음 게시부터 반영됩니다.
- 사용처 목록: 워크플로우·화면 초안과 게시본, 다른 조건식, 에스컬레이션.
- 미리보기: `POST /api/v1/conditions/evaluate {expression, object_key?, object_id? | values?}` → `{result, normalized}`. 상태를 바꾸지 않으며 객체는 사용자의 조회 범위 안에서만 읽습니다.
- 저장: `POST /api/v1/conditions/save {code,name,description?,object_key?,expression,active,expected_version,reason}`.

### 사용처

- 워크플로우 `CONDITION` 노드의 `condition`에 복합식 사용.
- 화면 항목(SCREEN·워크플로우 항목)에 `visible_when`, `readonly_when`, `required_when`. 같은 화면에 선언된 항목만 참조합니다(객체 기본 속성도 화면에 넣으면 참조 가능).
- 서버 강제: 숨김 항목은 표시·입력 거부, 조건부 읽기전용 항목 입력 거부, 조건부 필수는 태스크 완료·객체 값 저장 시 검사. 화면은 저장 후 새로고침 때 조건을 다시 적용합니다(입력 중 실시간 전환은 후속).

## 3. 자동화 (Escalations · Actions · Communication Templates · 위임 · 태스크 기한)

콘솔: `/console/automation/<escalations|actions|templates>` (권한 `config.manage`). 구현: `desk/automation.py`. 실행: `run_platform_worker`.

### 커뮤니케이션 템플릿

- 제목(200자)·본문(4,000자)에 `{{속성키}}`, `{{object_label}}`, `{{object_url}}` 치환만 허용. 알 수 없는 키는 저장 시 거부. 사용자 속성은 표시 이름으로 치환합니다.
- 수신자 규칙(1~20개): `USER`·`ROLE`·`GROUP`·`DEPARTMENT`(워크플로우 할당 규칙과 같은 형식), `OBJECT_ROLE`(장애·요청 `requester`/`assignee`, 자산 `custodian`, 구매요청 `requester`/`approver`, 발주 `requester`), `ATTRIBUTE`(사용자 자료형 속성).
- 발송: 수신자마다 앱 알림(`Notification.kind='TEMPLATE'`)을 만들고, PR #4 알림 채널이 워커에서 이메일·메신저로 보냅니다. 개인 채널(이메일·카카오워크)은 제목·본문을 받고, 공유 채널(Slack·Teams·웹훅)은 **템플릿 이름과 링크만** 받습니다(1회 발송당 1건). 채널의 알림 종류 필터에 `TEMPLATE`을 쓸 수 있습니다.

### 액션 · 액션 그룹

| 유형 | params | 동작 |
|---|---|---|
| SET_ATTRIBUTE | `{attribute, value}` | 확장 속성 값 설정(정의로 검증) |
| NOTIFY | `{template}` | 같은 객체의 템플릿 발송 |
| START_WORKFLOW | `{}` | 객체에 연결된 워크플로우 시작(진행 중이면 건너뜀) |
| GROUP | `{actions:[코드]}` | 같은 객체의 단일 액션 1~20개를 순서대로(중첩 그룹 불가) |

업무 상태 변경 액션은 제공하지 않습니다(ADR-004, 4단계 후속).

### 에스컬레이션

- 정의: 대상 객체, 공통 조건식(선택), 실행 주기(5분~7일), 지점 1~10개.
- 지점: `elapsed_attribute`(날짜·시각 속성, 기본·확장 모두 가능), `elapsed_minutes`(기준 시각 + 분, 음수는 기준 이전), `repeat_minutes`(0=1회, 5분~30일 반복), 지점 조건식, 액션 코드 목록, 템플릿.
- 지점·객체별 실행은 `EscalationLog`(고유 키: 에스컬레이션·지점·객체·회차)로 한 번만 기록됩니다. 지점 하나가 실패하면 그 지점만 롤백되고 오류 코드가 `last_error`에 남습니다.
- 실행 계정: 마지막으로 저장한 사람. 계정이 비활성이면 실행하지 않고 `RUN_AS_INACTIVE`를 남깁니다.
- 한 번에 객체 2,000건까지 평가하고, 마지막으로 본 객체 위치(`scan_cursor`, 등록 시각·ID 순)를 저장해 다음 실행이 이어서 평가합니다. 묶음이 가득 찼으면 다음 작업자 주기에 바로 이어 실행하고, 끝까지 돌면 커서를 비우고 주기(`interval_minutes`)대로 다시 시작합니다.
- 콘솔 "지금 1회 실행"(`POST /api/v1/automation/escalations/<코드>/run`)으로 즉시 점검할 수 있습니다.

### 워크플로우 위임

- 내 정보의 [대결 설정] 또는 `POST /api/v1/delegations {delegate_id?, processes?: {"CHANGE": 사람 ID}, starts_at, ends_at, reason, person_id?}`([ADR-120](adr/120-stand-in-from-the-profile.md)). 워크플로우 단계는 그 워크플로우가 붙은 프로세스의 대결자를 따릅니다. 다른 사람의 위임 등록은 `users.manage`(사용자 관리의 대결 탭)나 `workflow.manage`([ADR-121](adr/121-cab-deputy-first-and-delegation-for-others.md)).
- 기간 동안 새로 만들어지는 업무·결재에 원 담당자와 대리인이 함께 배정됩니다. 대리인은 원 담당자의 몫을 대신합니다: 전원 합의(ALL)에서 필요한 표 수는 원래 담당자 수(`required_ids`)이고, 원 담당자와 대리인 중 한 명만 그 몫을 처리할 수 있습니다(`represents`). 이미 열린 단계는 `DELEGATIONS` 작업(1분)이 대결의 시작과 끝에 맞춰 넘기고 돌려줍니다. 위임이 끝난 뒤에는 원 담당자가 처리합니다. 결재 시작자 본인은 결재자가 될 수 없고, 시작자가 다른 결재자의 대결자일 때는 정책 `delegation.own`(기본 가능)을 따릅니다.
- 종료: `POST /api/v1/delegations/<id>/end`.

### 태스크 기한

업무·결재 노드에 `timeout_minutes`(1분~30일)와 `timeout_action`을 지정합니다.

| timeout_action | 추가 설정 | 동작(기한 경과 시 1회) |
|---|---|---|
| NOTIFY | `timeout_template` | 대상 객체 템플릿을 현재 담당자와 템플릿 수신자에게 발송(대상 객체가 있는 워크플로우만) |
| REASSIGN | `timeout_selector` | 지정 대상으로 재할당(이미 결정한 사람이 있으면 건너뜀) |
| ROUTE | `timeout`(노드 키) | 현재 업무를 취소하고 기한 경로로 진행 |

결재선(APPROVAL) 노드의 기한은 단계마다 적용됩니다. 처리 시 `TASK_TIMEOUT` 이벤트가 남습니다.

## 4. 통제·화면·연계 (4단계: Signature Options · Data Restrictions · 상태 변경 액션 · 목록/대화상자 · 관계 · 인바운드 · 검색 색인)

설계 결정은 [ADR-005](adr/005-no-code-controls-and-inbound.md). 모든 설정은 `/console/objects/<객체>` 아래 섹션에서 하며 `config.manage` 권한이 필요합니다. 저장 API는 `POST /api/v1/object-config/<객체>/<signature|restriction|relationship|list|import>`이고, 모든 저장은 `expected_version`(신규 0)과 `reason`을 받아 감사 기록을 남깁니다.

### 상태 변경 액션 (업무 명령 어댑터)

노코드 계층은 상태 열을 직접 쓰지 않습니다. 상태 변경은 객체의 기존 업무 명령을 **실행자 본인의 권한으로** 호출합니다. 상태 전이 규칙, 권한, 상태 이력, 감사 기록이 사람이 버튼을 누를 때와 같습니다.

| 객체 | 동작 | 호출하는 업무 명령 | 입력 |
|---|---|---|---|
| 장애 | START, WAIT, RESUME, RESOLVE, CLOSE, REOPEN | `transition` | reason(WAIT·REOPEN 필수), resolution(RESOLVE 필수) |
| 서비스 요청 | START, FULFILL, CLOSE, REOPEN, EXPIRE, CANCEL / APPROVE, REJECT | `req_action` / `req_decision` | reason(FULFILL·REOPEN·EXPIRE·CANCEL·REJECT 필수), assignee_id(START), satisfaction(CLOSE 필수)·comment |
| 자산 | VERIFY, MOVE, RETIRE | `asset_action` | location(VERIFY·MOVE), reason(필수) |
| 구매 요청 | APPROVE, REJECT, CANCEL | `buy_decide` / `buy_cancel_request` | reason |
| 발주 | RELEASE, CANCEL | `buy_order_action` | reason(필수) |
| CI·계약 | 없음 | 상태 변경 업무 명령이 없음 | — |

사용처:
- 액션 `CHANGE_STATUS {action, inputs}` — 에스컬레이션 지점, 액션 그룹, 화면 액션에서 사용. 에스컬레이션은 저장한 사람의 권한으로 실행됩니다.
- 워크플로우 `ACTION` 노드 `action: CHANGE_OBJECT_STATUS`, `status_action`, `inputs: {"resolution": {"field": "업무항목키"}}`. 해당 단계에 도달시킨 사람(앞 업무 처리자 또는 시작자)의 권한으로 실행되며, 거부되면 그 사람의 처리가 함께 취소됩니다.

### 화면 액션과 대화상자 디자이너

액션에 `"invocable": true`를 주면 객체 상세의 "추가 정보" 패널에 버튼으로 나타납니다. `"dialog"`에는 화면 항목과 같은 형식(key, label, type, required, visible_when·required_when 등, 최대 10개)으로 입력 항목을 둡니다. 입력값은 `{"dialog": "항목키"}`로 SET_ATTRIBUTE 값이나 CHANGE_STATUS 입력에 연결합니다. 실행 API: `POST /api/v1/objects/<객체>/<id>/actions {code, values}`. 객체 변경 권한, 서명 옵션 `ACTION:<코드>`(상태 변경이면 `STATUS:<동작>`도)를 확인한 뒤 실행하고 `OBJECT_ACTION_INVOKED` 감사 기록을 남깁니다.

### 서명 옵션

옵션별로 허용 역할(비우면 모든 역할)과 선택 조건식을 지정합니다. 옵션이 설정되지 않은 작업은 기존 권한대로 동작하고, 설정된 작업은 기존 권한 **그리고** 서명 옵션을 모두 만족해야 합니다(`SIGNATURE_REQUIRED`, 403).

| 옵션 | 적용 지점 |
|---|---|
| `STATUS:<동작>` | 노코드 상태 변경과 **기존 화면 버튼·API**(장애 전이, 요청 처리·결재, 자산 동작, 구매 결정, 발주 확정·취소) |
| `EDIT_ATTRIBUTES` | 추가 정보 저장, CSV·API 가져오기 |
| `START_WORKFLOW` | 객체 워크플로우 수동 시작 |
| `ACTION:<코드>` | 화면 액션 실행 |

### 데이터 제한

| 종류 | 효과 | 적용 범위 |
|---|---|---|
| HIDDEN | 속성 숨김(기본·확장 속성 모두) | 값 API, 추가 정보 패널, 목록, 조건 미리보기, 알림 본문, 관계 값 |
| READONLY | 확장 속성 입력 금지 | 추가 정보 저장, CSV·API 가져오기 (운영자가 정의한 액션·워크플로우·에스컬레이션의 SET_ATTRIBUTE는 업무 규칙으로 보고 적용하지 않음) |
| ROW | 객체 자체를 숨김(404) | 값 API, 추가 정보 패널이 있는 상세 화면(장애·서비스 요청·자산·CI·구매 요청·발주), 목록, 검색, 화면 액션, 가져오기 |

역할 목록(비우면 모든 사용자)에 해당하고 조건식이 참일 때 적용됩니다. 모든 사용자에게서 모든 객체를 숨기는 ROW 제한(역할·조건 모두 없음)은 거부합니다. 2026-12-13(로드맵 C단계, [ADR-007](adr/007-condition-query-and-inbound-create.md))부터 ROW 제한은 **기존 업무 목록·API·검색에서도 걸러집니다**(장애·서비스 요청·자산·CI·구매 요청·발주·계약·문제·변경·릴리스 조회 쿼리). 이를 위해 ROW 조건식은 DB 질의로 정확히 바꿀 수 있는 것만 저장할 수 있습니다(관계 속성, 다른 속성 비교, 일시 비교, 문자 확장 속성 포함 검색 등은 `INVALID_RESTRICTION`으로 거부). **남은 한계:** 기존 상세 화면의 고정 항목은 손으로 만든 화면이라 HIDDEN 기본 속성이 그대로 보입니다.

### 관계

| 근거 | 설명 |
|---|---|
| BUILTIN | 기존 외래키: 장애→자산·CI(여러 건), 서비스 요청→구매 요청, 자산→계약·장애, CI→장애, 구매 요청→원 서비스 요청·발주, 발주→구매 요청·계약, 계약→발주·자산 |
| ATTRIBUTE | 문자 확장 속성에 대상 객체의 업무 키(장애·요청·발주 번호, 자산번호, CI 번호, 계약 코드, 구매 요청은 ID)를 담아 연결 |

단건 관계는 `관계키.속성`(대상의 기본·확장 속성 전부), 여러 건 관계는 `관계키.count`로 조건식·목록 열·에스컬레이션 경과 기준·템플릿 치환에 씁니다(예: 자산 에스컬레이션의 `contract.ends_on`). 사람에게 보여 줄 때는 그 사람이 대상 객체를 볼 수 있을 때만 값이 채워지고, 대상 객체의 숨김 속성(예: 비구매 담당자에게 계약 금액)은 빠집니다.

### 목록 디자이너

열(1~15개, 관계 속성 포함), 필터 조건식, 정렬 기준·방향, 페이지 건수(5~100)를 정의합니다. 화면 `/objects/<객체>/lists/<코드>`, API `GET /api/v1/objects/<객체>/lists/<코드>?q=&page=`. 사용자가 볼 수 있는 객체만 대상으로 하고, 숨김 속성은 빈 값으로 표시하며, 조건식도 숨김 속성 없이 평가합니다(숨긴 값으로 거르는 우회를 막음). 검색어는 객체별 기본 텍스트 속성(번호·이름 등)과 확장 속성 색인을 DB에서 찾습니다. 조건식이 DB 질의로 정확히 바뀌고 정렬 기준이 DB 열이면 건수·정렬·페이지를 DB에서 처리해 건수 제한이 없습니다. 그렇지 않은 조건(관계 속성, 다른 속성 비교, 일시 비교, 문자 확장 속성 포함 검색, 실수 비교 등)은 DB에서 넓게 미리 거른 뒤 최근 1,000건 안에서 평가하며 넘으면 화면에 표시합니다([ADR-007](adr/007-condition-query-and-inbound-create.md)).

### 확장 속성 검색 색인

확장 속성 저장 시 `ObjectAttributeIndex`(문자 소문자 200자, 숫자, 날짜)를 함께 갱신합니다. `GET /api/v1/objects/<객체>/search?attribute=키&op=contains|eq|gte|lte&value=값`은 볼 수 있고 숨김 대상이 아닌 객체만 돌려줍니다(최대 100건). 기존 데이터는 `python manage.py rebuild_object_index`로 다시 만듭니다.

### 인바운드·파일 연계

인바운드 데이터는 기존 객체의 확장 속성을 갱신하고, 생성 매핑을 주면 없는 객체를 업무 명령으로 만듭니다(상태 변경은 하지 않음). 업무 키로 객체를 찾고, 행마다 객체 조회 범위·데이터 제한·변경 권한·`EDIT_ATTRIBUTES` 서명 옵션·입력 가능 항목·속성 검증을 거칩니다. 실패한 행만 되돌리고 나머지는 저장합니다.

- CSV: 콘솔 "CSV 가져오기" 또는 `POST /api/v1/object-config/<객체>/import {csv, match_column, mapping:{열:속성}, dry_run, reason}`. 최대 1MB·1,000행, "검증만"(dry_run)은 같은 검사를 하고 저장하지 않습니다. 결과는 행 번호별 오류(최대 200개)와 건수(updated·unchanged·not_found·failed).
- API: 기존 연동 관리의 Webhook(데이터 수신) API 정의에 `object_key`, `external_key_path`(업무 키 경로), `items_path`, `record_mapping`(확장 속성 키 → 원본 경로)을 지정합니다. 호출 인증·호출 키·분당 한도·작업 이력은 기존 연동 수신 규칙을 그대로 따르고, 실행 계정(run_as)의 권한으로 반영합니다.
- 생성(로드맵 C단계): CSV는 `create: {CSV열: 생성 항목}`, API는 `create_mapping: {생성 항목: {path, default, transform}}`을 추가합니다. 없는 객체는 해당 객체의 업무 명령을 **가져온 사람(API는 run_as)의 권한으로** 실행해 만들므로 번호 부여·필수값·권한·서명 옵션·감사·SLA·자동 워크플로우가 화면 등록과 같습니다. 같은 배치를 다시 처리해도 행별 멱등키로 중복 생성하지 않습니다. 결과 건수에 `created`가 추가됩니다.

  | 객체 | 업무 명령 | 생성 항목 | 업무 키 |
  |---|---|---|---|
  | 장애 | `create` | title, description, impact, urgency | 빈 행만 생성(번호 자동) |
  | 자산 | `asset_create` | name, model, location, manufacturer, serial_number, portal_visible(기본 false) | 행의 키를 자산번호로 사용 |
  | 문제 | `prb_create` | title, description, priority, group_id | 빈 행만 생성 |
  | 변경 | `chg_create` | title, description, type, impact, likelihood, group_id, planned_start, planned_end | 빈 행만 생성 |

  서비스 요청·구매·발주·CI·계약·릴리스는 생성하지 않습니다(`CREATE_UNSUPPORTED`).
- 모든 배치는 `ObjectImport` 이력과 감사 기록(`OBJECT_IMPORTED`, `OBJECT_IMPORT_DRY_RUN`)을 남깁니다.
