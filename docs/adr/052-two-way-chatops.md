# ADR-052 Teams·Slack 양방향 ChatOps (M2, COL-01)

- 상태: 채택 (2026-12-20)
- 관련: [ADR-002 알림 발송](002-notification-delivery.md), [ADR-039 외부 시스템·수신 게이트](039-external-systems-inbound-gate.md), [운영 절차](../chatops.md)

## 배경

알림 채널(ADR-002)로 Slack·Teams에 알림은 보내지만, 메신저에서 바로 처리할 길은 없었다. 기능 매트릭스 COL-01의 인수 기준은 "연결 사용자 권한·중복 이벤트·해제 처리"다.

## 결정

1. **수신 경로** `POST /api/chatops/<connector id>`. 조직마다 Slack·Teams 연동(`ChatOpsConnector`)을 하나씩 두고 서명 비밀값은 봉인해 저장하며 다시 보여 주지 않는다.
   - Slack 슬래시 명령: `X-Slack-Signature`(`v0=` HMAC-SHA256, `v0:<timestamp>:<body>`)를 확인하고 5분이 넘은 요청은 거부한다.
   - Teams 발신 웹훅: `Authorization: HMAC <base64>`(base64 보안 토큰으로 본문 HMAC-SHA256)를 확인하고, 활동 시각이 5분을 넘으면 거부한다.
   - 외부 시스템(ADR-039)에 묶어 일괄 중지·허용 네트워크·호출 기록을 쓸 수 있다(수신 경로 종류 `CHATOPS`).
2. **계정 연결**: 사용자가 내 계정 보안에서 현재 비밀번호로 1회용 연결 코드(8자, 10분, 해시만 저장)를 만들고 메신저에 `link <코드>`를 입력한다. 메신저 계정 하나는 연동별로 한 사람에게만 연결된다(활성 연결 유일 제약). 새 코드를 만들면 이전 미사용 코드는 무효가 된다.
3. **연결 사용자 권한으로 실행**: 명령은 연결된 사람으로 화면과 같은 업무 명령(`services.execute`)을 탄다. 메신저 명령은 최근 인증으로 치지 않으므로 민감 작업은 거부된다. 명령은 help, link, unlink, mine, show, take(담당 접수), comment(내부 댓글)로 한정한다. 대상은 장애·서비스 요청이다.
4. **중복 이벤트**: 이벤트 ID(Slack `trigger_id`, Teams 활동 `id`)마다 `ChatEvent` 한 건만 둔다. 다시 온 이벤트에는 저장한 응답을 돌려주고(`duplicate`), 업무 명령 멱등 키도 이벤트 ID에서 만든다.
5. **해제**: 메신저 `unlink`, 내 계정 보안의 해제, 연계 관리자의 `POST /api/v1/chatops/links/<id>/revoke`. 비활성 사용자의 연결은 다음 사용 때 `PERSON_INACTIVE`로 해제한다. 해제 사유와 시각을 남긴다.
6. **개인정보**: Slack 응답은 호출자에게만 보이므로(ephemeral) 제목을 포함한다. Teams 응답은 채널에 게시되므로 번호·상태·링크만 보낸다(필드 제한된 제목은 어느 쪽도 보내지 않는다). 명령 기록과 연결 코드는 30일 뒤 수신 기록 정리 작업이 지운다.

## 결과

- 마이그레이션 0060: 새 표 4개(`ChatOpsConnector`, `ChatLinkCode`, `ChatAccountLink`, `ChatEvent`)와 수신 경로 종류 검사에 `CHATOPS` 추가(값만 늘어나는 확장, SQLite 재생성으로 지워지는 조직 경계 트리거 재설치).
- 화면: 콘솔 > API·데이터 연계에 "메신저 양방향 연동" 패널, 내 계정 보안에 "메신저 연결" 패널.

## 한계

- 실제 Slack 워크스페이스·Teams 테넌트에서는 검증하지 않았다(서명 형식은 각 사 공개 명세 기준, 테스트는 같은 알고리즘으로 서명한 요청).
- 버튼(대화형 메시지)·승인 처리는 넣지 않았다. 승인은 그룹웨어 연계(ADR-026)나 화면에서 한다.
- Teams 발신 웹훅은 채널 단위다. 개인 대화(봇 프레임워크)는 고객 테넌트 결정 뒤에 검토한다.
