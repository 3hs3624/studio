# ADR-039 외부 시스템·공통 수신 게이트

- 상태: 채택 (2026-12-20)
- 관련: [ADR-023 접수 채널](023-intake-channels-ci-attributes-statistics.md), [ADR-026 그룹웨어 결재](026-groupware-approval-bridge.md), [ADR-027 배포 파이프라인](027-deployment-pipelines.md), [ADR-028 CI 수집기](028-discovery-collectors.md), [ADR-033 연계 운영 콘솔](033-integration-operations-console.md), [ADR-038 객체 구조·발행 채널](038-object-structures-publish-channels.md)

## 배경

외부에서 Studio를 호출하는 경로는 다섯 가지다. 게시 API 호출 계정(`/api/integration-clients/<id>/call`, Bearer 또는 HMAC), 메일·이벤트 접수 채널(`/api/intake/<id>/<kind>`, Bearer), CI 수집기(`/api/discovery/<id>`, Bearer), 배포 파이프라인 회신(`/api/pipeline/<id>/event`, Studio HMAC 또는 GitHub 서명), 그룹웨어 결재 회신(`/api/groupware/<id>/decision`, HMAC). 각각 따로 만들어져 인증 코드가 중복되고, 한 외부 시스템(예: 모니터링 서버)이 여러 경로를 쓸 때 한 번에 막거나 발신 주소를 제한하거나 호출 결과를 함께 볼 방법이 없었다. Maximo의 외부 시스템(External System)은 수신·발신 채널을 외부 시스템 단위로 묶고 사용 여부를 함께 관리한다.

## 결정

1. **외부 시스템** `ExternalSystem`(migration 0054): 조직·코드·이름·설명·사용 여부·허용 네트워크(CIDR 목록, 최대 50개, 비우면 제한 없음).
2. **수신 경로 연결** `ExternalSystemEndpoint`: (종류, 경로 id) 하나는 외부 시스템 하나에만 연결한다. 종류는 `API_CLIENT`, `INTAKE`, `DISCOVERY`, `PIPELINE`, `GROUPWARE`. 기존 경로 테이블은 바꾸지 않는다(ALTER 없이 연결 테이블로 붙임).
3. **공통 수신 게이트** `inbound.guarded(kind, arg)`: 다섯 기계 수신 뷰를 감싼다. 연결된 경로이면 경로 자체 인증보다 먼저 확인한다.
   - 외부 시스템이 중지되면 403 `SYSTEM_SUSPENDED`.
   - 발신 주소(`security_policy.client_ip`, 신뢰 프록시 설정 반영)가 허용 네트워크 밖이면 403 `SOURCE_NOT_ALLOWED`.
   - 호출 후 HTTP 상태와 오류 코드, 발신 주소를 `InboundCall`에 남긴다. 본문·토큰·서명은 남기지 않는다.
   - 연결되지 않은 경로는 이전과 똑같이 동작하고 기록도 남기지 않는다.
4. **인증 공통화**: Bearer 토큰 추출과 SHA-256 해시 상수 시간 비교를 `inbound.bearer`, `inbound.token_matches`로 모아 API 호출 계정·접수 채널·CI 수집기가 함께 쓴다. 자격 증명(토큰·서명 키)은 각 경로에 그대로 두며 발급·교체 절차도 바뀌지 않는다. HMAC 서명 형식은 상대 도구(Jenkins, GitHub, 그룹웨어, API 클라이언트)마다 달라 각 경로에 남긴다.
5. **보존**: 예약 작업 `INBOUND_PURGE`(1시간)가 30일 지난 호출 기록을 지운다.
6. **권한·감사**: `integration.manage`(메뉴 `integrations`). 생성·변경(사유 필수)·연결·해제는 감사 기록(`EXTERNAL_SYSTEM_CREATED|UPDATED|BOUND|UNBOUND`)에 남는다. CI 수집기는 원래 `cmdb.manage` 관리지만, 외부 시스템 연결은 호출을 더 제한할 뿐 권한을 넓히지 않으므로 연계 관리자가 연결할 수 있다.
7. **화면·API**: 콘솔 > 플랫폼 운영 > 외부 시스템(`/console/external-systems`, 상세 `/console/external-systems/<id>`: 연결 경로별 24시간 성공·실패·차단 건수, 마지막 호출, 최근 50건). `GET|POST /api/v1/external-systems`(목록은 조직의 전체 수신 경로와 연결 상태 포함), `GET|PATCH /api/v1/external-systems/<id>`, `POST /api/v1/external-systems/<id>/endpoints`(연결), `POST /api/v1/external-systems/<id>/endpoints/remove`(해제).

## 수신 서비스와의 관계

데이터를 받아 업무 객체에 반영하는 수신 서비스는 기존 게시 API(`object_key` 대상: 키 매칭·항목 매핑·선택적 생성, CMDB 출처, 인사 연동, 엔티티 적재)가 이미 맡는다. 이번 결정은 그 경로들 앞에 외부 시스템 단위 통제를 얹는 것이며, 새 수신 데이터 형식을 만들지 않는다. 발신(ADR-038 발행 채널)은 연계 정의 단위로 이미 중지할 수 있으므로 외부 시스템 연결 대상에 넣지 않았다.

## 결과

- 외부 시스템 하나를 중지하면 그 시스템의 모든 수신 경로가 즉시 막힌다(자격 증명을 돌리지 않아도 됨).
- 발신 주소 제한을 경로 종류와 상관없이 같은 방식으로 건다.
- 경로별 최근 호출 결과(인증 실패·차단 포함)를 한 화면에서 본다.

## 제외·한계

- 발신 채널(발행 채널·알림 채널)은 외부 시스템 연결 대상이 아니다.
- 경로별 분당 호출 한도는 기존처럼 각 경로에 있다. 외부 시스템 단위 합산 한도는 없다.
- 상호 TLS(mTLS) 인증은 없다. 필요하면 앞단 프록시에서 처리하고 허용 네트워크로 프록시 주소를 제한한다.
- 실제 고객 시스템과의 연동은 미검증이다.
