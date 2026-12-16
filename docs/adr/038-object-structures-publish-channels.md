# ADR-038 객체 구조·발행 채널

- 상태: 채택 (2026-12-16)
- 관련: [ADR-033 연계 운영 콘솔](033-integration-operations-console.md), [ADR-037 예약 작업 콘솔](037-scheduled-job-console.md), API·데이터 연계 프레임워크(`desk/integrations/`)

## 배경

업무 객체가 바뀌면 `services.record`가 감사 기록과 함께 내부 이벤트(`OutboxEvent`)를 남기지만, `outbox.deliver`는 로그만 남겼고 이 큐를 처리하는 명령(`process_outbox`)도 워커에 들어 있지 않았다. 외부 시스템(ERP, 모니터링, 데이터 허브)에 "장애가 생기거나 바뀌면 알려 달라"는 요구를 받으려면 코드를 고쳐야 했다. Maximo는 이를 객체 구조(보낼 항목의 모양)와 발행 채널(어느 변경을 어느 엔드포인트로)로 설정한다. Studio에는 이미 REST·GraphQL·SOAP 연계 정의, 버전 게시, 실행 계정, 재시도, 실행 기록이 있으므로 이 위에 얹는다.

## 결정

1. **객체 구조** `ObjectStructure`(migration 0053): 조직·코드·시스템 업무 객체(`objects.OBJECTS` 키)·보낼 항목 목록(기본 속성, 확장 `x_` 속성, `관계.항목` 형식 관계 항목, 최대 100개). 항목은 저장할 때 객체 항목 정의로 검증한다.
2. **발행 채널** `PublishChannel`: 객체 구조 + 대상 연계(게시된 REST·GraphQL, 변경 API(`effect=WRITE`, GET 아님), "임의 JSON 입력" 허용) + 보낼 동작 목록(감사 동작 코드, 비우면 모든 변경) + 조건식(`conditions`, 비우면 항상). 새 채널은 꺼진 상태로 만들고 상세 화면에서 미리 보기 후 켠다.
3. **처리 흐름**: 예약 작업 `OUTBOX`(내부 이벤트 처리·발행 채널, 2초)가 `outbox.drain`을 돌린다. 이벤트마다 같은 조직의 켜진 채널 중 객체가 맞는 채널을 고르고, 동작·조건을 확인한 뒤 메시지를 만들어 대상 연계의 게시 버전에 `IntegrationJob`으로 넣는다. 실제 전송·재시도·실패 확인은 기존 연계 실행 큐와 연계 운영 현황(ADR-033)이 맡는다. 발행 모듈은 네트워크를 직접 쓰지 않는다.
4. **메시지 모양**: `{"structure", "object", "id", "number", "action", "occurred_at", "data": {목록 항목}}`. 이벤트 `payload`에 `entity_type`(모델 이름)을 함께 남겨 어떤 객체인지 찾는다.
5. **권한·노출**: 값은 대상 연계의 실행 계정 권한으로 읽는다(`objects.readable_values`). 실행 계정이 볼 수 없는 기록은 보내지 않고 "건너뜀"으로 남기며, 숨김 항목은 빠진다. 미리 보기는 운영자 자신이 볼 수 없는 항목도 뺀다. 설정은 `integration.manage` 권한(메뉴 `integrations`).
6. **중복·과거 이벤트**: 채널+이벤트 쌍에 유일 제약(`PublishMessage`)을 두어 이벤트를 다시 처리해도 같은 메시지를 두 번 넣지 않는다. 연계 작업 키도 `publish:<채널>:<이벤트>`로 고정한다. 채널을 만들기 전에 생긴 이벤트는 보내지 않는다(처음 켠 순간 밀린 이벤트가 쏟아지는 것을 막음).
7. **기록**: 채널별 결정(대기열 등록 / 건너뜀+사유)을 `PublishMessage`에 남기고 상세 화면에 최근 50건을 보인다. 조건에 맞지 않아 거른 변경은 남기지 않는다.
8. **화면·API**: 콘솔 > 플랫폼 운영 > 객체 구조 · 발행 채널(`/console/publish-channels`, `/console/publish-channels/<id>`), `GET|POST /api/v1/object-structures`, `GET|PATCH /api/v1/object-structures/<id>`, `GET|POST /api/v1/publish-channels`, `GET|PATCH /api/v1/publish-channels/<id>`, `GET /api/v1/publish-channels/<id>/preview?record=<UUID>`.

ADR-037 "제외·한계"의 `process_outbox` 별도 명령 항목은 이 결정으로 바뀐다. 명령은 남겨 두지만 워커가 `OUTBOX` 작업으로 처리한다.

## 결과

- 코드 수정 없이 업무 객체 변경을 외부 시스템으로 보낼 수 있다. 전송 실패·재처리는 기존 연계 운영 화면에서 함께 본다.
- 내부 이벤트 큐가 처음으로 워커에서 소비된다. 배포 직후 처리되지 않은 과거 이벤트가 한 번 소비되지만, 채널 생성 이전 이벤트는 발행하지 않으므로 외부로 나가는 것은 없다.

## 제외·한계

- 전송 방식은 웹훅(HTTP)만이다. MQ(Kafka·JMS 등)는 플러그인 종류로 후속 검토한다.
- 사용자 정의 객체(`ENT_*`)는 대상이 아니다(엔티티 기록 변경은 아직 같은 이벤트 형식을 남기지 않음).
- 순서 보장은 연계 실행 큐의 처리 순서에 따른다. 엄격한 객체별 순서 보장은 없다.
- 실제 고객 수신 시스템과의 연동은 미검증이다.
