# ADR-012 · 설정형 상태 머신 (엔진 P2)

- 상태: 채택 (2026-12-14)
- 관련: [ADR-011](011-metadata-catalog-engine.md), [엔진 전환 계획](../metadata-engine-plan.md), [ADR-005](005-no-code-controls-and-inbound.md)

## 배경

상태 전이는 각 업무 명령(`services`, `catalog`, `assets`, `procurement`, `change_control`)에 코드로 들어 있었고, 운영자는 전이를 끄거나 역할·조건을 붙일 수 없었다. Maximo는 상태를 동의어 도메인으로 관리하고, 상태 변경을 서명 옵션과 조건으로 통제한다.

## 결정

1. **상태는 카탈로그의 동의어 도메인이다(P0).** 전이는 `MetaStatusTransition`(객체, 동작, 출발 상태들, 도착 상태, 표시 이름, 역할, 조건, 사용 여부)으로 카탈로그에 둔다.
2. **전이는 코드 정의에서 등록한다.** `statemachine.TRANSITIONS`가 8개 객체(장애, 서비스요청, 자산, 구매요청, 발주, 문제, 변경, 릴리스)의 전이를 정의하고 `metadata.sync`가 멱등 등록한다. 운영자의 사용 여부·역할·조건·표시 이름은 동기화가 보존한다.
3. **모든 경로에서 한 곳에서 검사한다.** `services.execute`가 서명 옵션 검사 다음에 `statemachine.guard`를 호출한다. 화면 버튼, API, 노코드 동작, 워크플로, 가져오기가 모두 이 경로를 지난다. 중지된 전이는 `TRANSITION_DISABLED`(409), 역할 불충족은 `TRANSITION_FORBIDDEN`(403), 조건 불충족은 `TRANSITION_CONDITION`(409)이다.
4. **설정은 좁힐 수만 있다.** 운영자는 전이를 중지하거나 역할·조건을 추가할 수 있지만, 코드에 없는 새 전이를 만들 수는 없다. 업무 불변식(필수 입력, 승인, 변경 동결 등)은 명령에 남는다. 화면의 허용 동작 목록은 중지된 전이를 뺀다.
5. **역할·조건은 서명 옵션과 같은 형식이다.** 역할 키와 조건식은 `object_security`의 검증·평가를 재사용한다. 저장은 `meta_transition` 명령으로 하며 감사 기록(`STATUS_TRANSITION_SAVED`)을 남긴다.

## 결과

- 운영자는 데이터베이스 구성 화면의 "상태와 전이" 표에서 전이를 켜고 끄고, 역할·조건을 지정한다. API: `POST /api/v1/metadata/objects/<객체>/transitions/<동작>`.
- 제한: 새 상태 값 추가와 사용자 정의 전이(새 동작)는 P3 이후 생성 화면과 함께 다룬다 [추정]. 사용자 객체(엔티티)에는 아직 상태 머신이 없다.
