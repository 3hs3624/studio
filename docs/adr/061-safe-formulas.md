# ADR-061 안전한 수식: 계산 속성·기본값 수식·조건부 필수·검증 규칙 (엔진 R6)

- 상태: 채택 (2026-12-21)
- 관련: [ADR-059 도메인](059-numeric-table-crossover-domains.md), [ADR-046 표준 패키지 프로세스](046-reviewed-processes-in-standard-packages.md), [엔진 잔여 격차 개선 계획](../engine-gap-plan.md)

## 배경

Maximo는 속성 검증·계산을 자동화 스크립트(Jython·JavaScript)로 붙인다. Studio는 보안 원칙상 실행 중 코드 업로드를 허용하지 않으므로(ADR-005, plugin 정책) 계산·검증은 코드 등록형 플러그인뿐이었다.

## 결정

1. **제한된 수식 언어(`desk/formulas.py`).** Python `ast`로 구문만 분석하고 허용 목록에 있는 요소만 자체 평가기로 계산한다. `eval`·`exec`·`compile`은 쓰지 않는다. 허용: 상수(숫자·문자·True/False/None), 객체 속성 이름, `+ - * / %`(문자 `+`는 문자끼리만), 비교와 상수 목록 `in`, `and/or/not`, `x if c else y`, 함수 18종(ROUND, ABS, MIN, MAX, NUMBER, TEXT, LEN, UPPER, LOWER, TRIM, CONCAT, COALESCE, ISBLANK, CONTAINS, STARTS_WITH, TODAY, ADD_DAYS, DAYS_BETWEEN). 속성 접근·첨자·거듭제곱·람다·컴프리헨션·키워드 인수·그 밖의 이름은 저장 시 거부한다(`INVALID_FORMULA`).
2. **한도.** 수식 1000자, 구문 요소 200개, 깊이 20, 문자 결과 4000자, 숫자 절댓값 10^18, in 목록 50개, 일수 ±36500. 반복 구문이 없으므로 평가 시간은 요소 수에 비례하고 별도 타이머가 필요 없다. 숫자는 Decimal로 계산한다. 값이 없거나 실행 오류(0으로 나누기 등)면 결과는 None이다.
3. **속성 옵션.** 시스템 객체 확장 속성 옵션과 사용자 객체 필드에 다음을 둔다.
   - `formula`: 계산 속성. 저장할 때마다 다시 계산하고 입력값은 덮어쓴다. 화면에서는 읽기 전용. 필수·기본값·조건부 필수와 함께 둘 수 없다. 자기 자신을 참조할 수 없다.
   - `default_formula`: 레코드 생성 시 비어 있으면 채운다. 입력값이 우선한다. 기본값·자동 기본값과 함께 둘 수 없다.
   - `required_when`: 참이면 필수(`REQUIRED_FIELD`).
   - `validation`: `{"expression", "message"}`. 값이 있을 때 `value`(자기 값)와 다른 속성으로 평가해 거짓이면 422 `VALIDATION_RULE`과 메시지.
4. **적용 위치.** `objects.store`(시스템 객체 확장 값), `objects._store_record`(사용자 객체 수정), `entity_service.validate_values`(사용자 객체 생성·수정)에서 순서대로 실행한다: 도메인 교차 복사 → 기본값 수식(생성) → 계산 속성(정의 순서) → 조건부 필수 → 검증 규칙. 화면·API·액션·가져오기 모두 이 경로를 지난다. 수식의 문맥은 레코드의 기본 속성과 확장 값이다.
5. **시험 API.** `POST /api/v1/metadata/formulas/check`(config.manage)는 객체·수식·예시 값을 받아 문법 검사와 결과를 돌려준다. 저장하지 않는다.
6. **실증 앱 보강.** 보안 취약점 조치 앱에서 조치 기한(위험도별 7일/30일)을 기본값 수식으로, 조치 완료일을 조건부 필수·검증 규칙으로 바꿀 수 있음을 시험으로 확인했다(표준 패키지 파일은 바꾸지 않음).

## 결과

- 마이그레이션 없음(속성 옵션 JSON).
- 시험: `desk/test_formulas.py`(허용·거부 구문 21종, 평가 의미, 한도, 시스템 객체 계산·기본값·조건부 필수·검증·읽기 전용, 시험 API 권한, 사용자 객체 생성·수정 재계산), `desk/test_nocode_pilot_apps.py`(취약점 앱 수식 적용).
- 보안 점검: CI와 같은 bandit 1.8.6 `-ll -ii` 결과 지적 0건.
- 한계: 계산 속성은 레코드의 속성 값이 저장될 때 다시 계산된다. 업무 명령(상태 변경·배정 등)만으로 기본 속성이 바뀌면 다음 저장까지 이전 값이 남는다. 수식은 config.manage 권한자가 정의하며, 계산 결과가 숨김 속성 값을 드러내지 않도록 정의자가 관리해야 한다(데이터 제한은 결과 속성에 따로 적용). 관계 경로(`rel.attr`)는 수식에서 쓸 수 없다.
