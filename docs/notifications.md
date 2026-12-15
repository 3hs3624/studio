# 이메일·메신저 알림

결정 배경은 [ADR-002](adr/002-outbound-notifications.md)를 참조합니다.

## 흐름

1. 서비스 요청·승인·SLA 처리 중 알림함(`/notifications`) 알림이 생깁니다. 수신자와 조회 권한은 기존 규칙 그대로입니다.
2. 같은 트랜잭션에서 조직의 사용 중인 채널마다 발송 대기(`NotificationDelivery`)가 생깁니다. 채널에 알림 종류 필터가 있으면 해당 종류만 대기합니다.
3. `python manage.py run_platform_worker`(상시) 또는 `python manage.py process_notifications`(1회)가 발송합니다.

## 채널 유형

| 유형 | 대상 | 내용 | 필요한 설정 |
|---|---|---|---|
| 이메일 | 수신자 개인(프로필 이메일) | 알림 종류·번호·제목·링크 | 서버 SMTP 환경변수 |
| 카카오워크 | 수신자 개인(프로필 이메일로 조회) | 알림 종류·번호·제목·링크 | Bot App Key, 허용 호스트 `api.kakaowork.com` |
| Slack | 공유 채널, 이벤트당 1회 | 알림 종류·번호·링크(제목 제외) | Incoming Webhook URL, 허용 호스트 `hooks.slack.com` |
| Microsoft Teams | 공유 채널, 이벤트당 1회 | Adaptive Card(종류·번호·열기 버튼) | Teams Workflows 웹훅 URL, 해당 호스트 허용 |
| 일반 웹훅 | 공유 수신 시스템, 이벤트당 1회 | JSON(kind, label, ticket_number, url, sent_at) | HTTPS URL, 서명 비밀값 |

일반 웹훅은 `X-Studio-Timestamp`와 `X-Studio-Signature: sha256=HMAC_SHA256(비밀값, timestamp + "." + 원문 본문)`을 보냅니다. 수신 측은 서명과 시각(예: 5분 이내)을 검사해야 합니다.

Teams는 2024년 공지된 Office 365 커넥터 퇴역에 따라 Workflows(Power Automate) 웹훅 + Adaptive Card 형식을 씁니다.

## 상태와 재시도

개인 채널은 발송 직전에 알림함과 같은 조회 권한 검사를 다시 합니다. 대기 중 그룹에서 빠지는 등 권한을 잃은 수신자에게는 제목이 나가지 않습니다.

| 상태 | 의미 |
|---|---|
| PENDING | 대기 또는 재시도 대기(`next_attempt_at`) |
| SENT | 발송 완료 |
| SKIPPED | 이메일 없음, 채널 중지, 수신자 비활성, 발송 시점에 수신자가 더 이상 티켓을 볼 수 없음(`NOT_VISIBLE`) |
| FAILED | 재시도하지 않는 오류이거나 5회 실패 |

재시도는 연결 실패, HTTP 408/425/429/5xx, SMTP 오류에서만 2·4·8·16분 간격으로 합니다. `last_error`에는 오류 코드만 남깁니다.

## 설정 (운영 콘솔 > 플랫폼 운영 > 알림 채널)

- 권한: `integration.manage` + 최근 재인증. 변경은 사유와 함께 감사 이벤트로 남습니다.
- 웹훅 URL·App Key는 암호화 저장되며 화면에 다시 표시하지 않습니다. 수정 시 빈 칸은 기존 값을 유지합니다.
- 외부 호스트는 먼저 **API · 데이터 연계 > 허용 호스트**에 등록해야 저장됩니다.
- "테스트 발송"은 개인 채널이면 본인에게, 공유 채널이면 해당 방으로 즉시 보냅니다.

## 환경변수

| 이름 | 설명 |
|---|---|
| `STUDIO_BASE_URL` | 알림 링크와 SSO Redirect URI의 공개 주소. 예: `https://itsm.example.com` |
| `EMAIL_HOST`, `EMAIL_PORT`(587), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS`(1), `EMAIL_USE_SSL`(0) | SMTP. `EMAIL_HOST`가 없으면 DEBUG에서는 콘솔 출력, 운영에서는 발송하지 않음 |
| `DEFAULT_FROM_EMAIL` | 발신 주소 |

## 한계

사용자별 수신 끄기·채널 선택, 다이제스트, 메신저 내 승인 버튼, 조직별 SMTP는 아직 없습니다. 실제 SMTP·Slack·Teams·카카오워크 계정과의 연동 시험은 고객 환경에서 별도로 해야 합니다(자동 테스트는 전송부를 모의 처리).

## 템플릿 알림 (2026-12-13, 노코드 3단계)

계약 만료 알림은 `kind='CONTRACT_EXPIRY'`입니다(로드맵 E단계). 워커가 만료 30일·7일 전과 당일에 구매 관리자에게 계약·종료일·기준일마다 1회 만들고, 공유 채널에는 계약 코드와 링크만 보냅니다(`dedupe_key = S:CONTRACT_EXPIRY:<dispatch_key>`). 채널의 이벤트 종류 필터에서 고를 수 있습니다.

예약 보고서 알림은 `kind='REPORT_READY'`입니다(로드맵 F단계). 예약 실행마다 해당 데이터셋 권한이 있는 수신자에게 1회 만들고, 본문은 보고서 이름·행 수(또는 실패 사유)만 담습니다. 공유 채널에는 제목과 링크만 보냅니다([ADR-010](adr/010-sam-reports-hr-sync.md)).

실시간 SLM 경보는 `kind='SLM_ALERT'`입니다. 플랫폼 워커가 적용 중 SLA 계약의 자동 지표를 기간 중 계산해 최소 충족·미달로 떨어지면 서비스 관리자에게 KPI 라인·기간·수준마다 1회 만듭니다. 공유 채널에는 제목(`SLA KPI 미달 · <계약 코드>`)과 링크만 보냅니다([ADR-032](adr/032-realtime-slm.md)).

커뮤니케이션 템플릿이 만든 알림은 `kind='TEMPLATE'`입니다. 티켓이 없는 객체(자산·구매 등)도 대상이므로 `ticket`은 비어 있을 수 있고, 제목·본문·링크·대상 객체를 알림 행에 보관합니다. 개인 채널은 제목·본문·링크를, 공유 채널은 템플릿 이름과 링크만 1회 발송당 1건 받습니다(`dedupe_key = S:TEMPLATE:<dispatch_key>`). 상세는 [노코드 명세](no-code-platform.md#3-자동화-escalations--actions--communication-templates--위임--태스크-기한).
