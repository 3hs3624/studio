# ADR-045 사용자 객체 상태 머신 (K3)

- 상태: 채택 (2026-12-20)
- 관련: [ADR-012 상태 전이 구성](012-configurable-state-machines.md), [ADR-014 사용자 객체](014-custom-objects-in-automation-security.md), [ADR-044 앱 역할 권한](044-app-roles-grant-object-actions.md), [노코드 실증 기록](../no-code-pilot-apps.md) 한계 4

## 배경

시스템 객체(인시던트·변경 등)의 상태는 업무 명령이 바꾸고, 운영자는 그 전이를 끄거나 역할·조건을 붙일 수만 있다(ADR-012). 엔티티로 만든 사용자 객체(`ENT_*`)에는 업무 명령이 없어 상태가 "선택 목록 값"일 뿐이었다. 실증 앱(접근권한 신청)은 `REQUESTED`에서 바로 `GRANTED`로 바꾸는 것을 막을 수 없었다.

## 결정

1. **상태 속성**: 운영자가 사용자 객체의 선택 목록(choice) 또는 공통 코드(code) 속성 하나를 상태 속성으로 지정한다(`MetaObject.status_attribute`, 명령 `meta_status`, `POST /api/v1/metadata/objects/<ENT_코드>/status-attribute`). 카탈로그 동기화는 이 값을 덮어쓰지 않는다. 시스템 객체에는 지정할 수 없다(409).
2. **전이 정의**: 사용자 객체에서는 전이를 새로 만들 수 있다(`MetaStatusTransition`, `system=False`, 명령 `meta_transition`). 코드·이름·시작 상태 목록·결과 상태·허용 역할·조건·사용 여부를 가진다. 상태 값은 상태 속성의 값 목록 안에서만 고를 수 있다. 시작 상태가 빈 전이는 "등록할 때 허용되는 첫 상태"다. 전이가 쓰는 값이 없는 속성으로 상태 속성을 바꾸려 하면 거절한다.
3. **강제 지점**: 사용자 객체 기록을 쓰는 모든 경로(엔티티 등록, 생성 앱 등록·수정, 노코드 값 저장(SET_ATTRIBUTE·워크플로 값 쓰기 포함))가 `statemachine.check_change`를 지난다. 전이가 하나도 없으면 지금처럼 자유롭게 바뀐다. 전이가 있으면
   - 상태가 바뀔 때 "이전 값을 시작 상태로, 새 값을 결과 상태로" 가진 사용 중인 전이가 있어야 하고(없으면 409 `TRANSITION_NOT_ALLOWED`),
   - 그중 하나는 역할(403 `TRANSITION_FORBIDDEN`)과 조건(409 `TRANSITION_CONDITION`, 바뀌기 전 값으로 평가, 현재 사용자 조건 사용 가능)을 만족해야 한다.
   - 등록 전이가 정의되어 있으면 새 기록의 첫 상태도 그중 하나여야 한다.
4. **전이 실행**: 이름 있는 전이는 `statemachine.run`으로 실행한다. 상세 화면 "상태 변경" 버튼(`POST /api/v1/objects/<키>/<id>/transitions`, 명령 `obj_transition`), 노코드 `CHANGE_STATUS` 액션(파라미터 `action`=전이 코드, 입력 없음), 워크플로 `CHANGE_OBJECT_STATUS` 노드가 같은 함수를 쓴다. 서명 옵션 `STATUS:<전이 코드>`도 적용된다. 상태 머신이 있는 앱의 편집 양식에서 상태 항목은 읽기 전용이다.
5. **패키지**: 구성 요소 `state`(상태 속성)와 사용자 객체 전이 전체(시작·결과 상태·이름 포함)를 내보내고 가져온다. 적용 순서는 조건 → 상태 → 전이 → 템플릿·액션으로 바꿔, 전이를 실행하는 액션·워크플로보다 전이가 먼저 만들어지게 했다.

## 결과

- 사용자 객체도 시스템 객체처럼 "정의된 전이로만" 상태가 바뀐다. 업무 담당자는 버튼으로, 자동화는 액션·워크플로로 같은 규칙을 지난다.
- 스키마 변경(마이그레이션) 없음: 기존 `status_attribute`·`MetaStatusTransition.system` 열을 사용한다.

## 한계

- 전이에 입력(사유 등) 대화상자는 없다. 사유가 필요하면 대화상자를 가진 액션 그룹(SET_ATTRIBUTE + CHANGE_STATUS)으로 구성한다.
- 전이 삭제 대신 "사용 중지"를 쓴다.
