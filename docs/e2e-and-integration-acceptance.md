# 브라우저 E2E와 실연동 인수 시험 (로드맵 A단계)

기준일: 2026-12-13. 자동 테스트(단위·API)만으로 확인하지 못하던 두 가지, 즉 실제 브라우저에서의 화면 동작과 실제 IdP·메신저·SMTP 연결을 확인하는 절차입니다. 특정 AI 도구에 의존하지 않으며 아래 명령만으로 재현합니다.

## 1. 브라우저 E2E

`desk/test_e2e_browser.py`는 Django live server에 Playwright(Chromium)로 접속해 `setup_demo`와 같은 합성 데이터로 화면을 직접 조작합니다. `E2E=1`과 `requirements-e2e.txt`가 없으면 건너뛰므로 일반 `manage.py test`에는 브라우저가 필요 없습니다.

```bash
pip install -r requirements.txt -r requirements-e2e.txt
python -m playwright install --with-deps chromium     # 최초 1회
E2E=1 DEBUG=1 python manage.py test desk.test_e2e_browser --verbosity 2
```

이미 같은 버전 Chromium이 설치된 환경은 `PLAYWRIGHT_BROWSERS_PATH`로 위치를 지정할 수 있습니다. CI는 `browser-e2e` 작업에서 같은 명령을 실행합니다.

브라우저는 요청을 동시에 보내므로 시험 DB는 메모리가 아니라 파일(`e2e-test.sqlite3`)에 만듭니다. 메모리 DB는 서버 스레드가 연결 하나를 함께 써서 저장이 이따금 실패했습니다. 중단된 실행이 파일을 남겼으면 `--noinput`을 붙여 새로 만듭니다.

| 번호 | 시나리오 | 확인 내용 |
|---|---|---|
| 01 | 로그인 | 틀린 비밀번호 거부, 데모 계정 로그인 |
| 02 | 장애 수명주기 | 직원 등록 → 관리자가 담당자를 골라 접수 → 담당자 처리완료 → 직원 재처리 요청 |
| 03 | 댓글 공개 범위 | 내부 댓글은 요청자 화면에 보이지 않음 |
| 04 | 중복 제출 | 접수 버튼을 두 번 눌러도 장애 1건 |
| 05 | 서비스 요청 | 카탈로그 신청 → 승인자 화면 노출 → 승인 |
| 05b | 카탈로그 게시 | 콘솔에서 신청 항목을 넣어 새 서비스를 게시, 승인자를 비우면 무엇이 빠졌는지 안내, 같은 코드로 이어서 게시하면 v2 |
| 05c | 요청의 자산 지급·반납 | 처리 그룹에 없는 자산 관리자가 요청 화면의 [자산 지급]과 [자산 반납]에서 자산을 골라 저장, 자산 상태와 요청의 기록 확인 |
| 06 | 자산 등록 | 자산 관리자 등록 후 상세 이동 |
| 07 | 콘솔 차단 | 직원·담당자는 운영 콘솔 403 |
| 08 | 노코드 확장 속성 | 콘솔에서 속성 추가 → 장애 상세에 표시 |
| 09 | 노코드 목록 | 콘솔에서 목록 정의 → 목록 화면 조회 |
| 10 | 역할별 메뉴 순회 | 데모 7개 역할이 각자 메뉴를 최대 40쪽 순회하며 5xx·JS 오류 없음 |
| 11 | 변경 요청 | 담당자 등록·접수 → 관리자 계획완료(승인자·작업 기간) → 승인 → 처리 |
| 12 | CMDB 영향 분석·기준선 | 구성 관리자가 데모 CI 영향 범위(의존·피의존) 확인 → 관계 추가 → 기준선 저장·현재 구성과 차이 0 확인 |
| 13 | 재고 실사·계약 만료 | 재고 관리자가 실사 시작 → 수량 입력(차이 1건) → 반영 → 이동 이력에 실사 조정 입고 확인, 구매 관리자가 계약 "만료 임박"과 비용 현황 확인 |
| 14 | 라이선스 대사·보고서 | 자산 관리자(라이선스 관리자)가 데모 제품 "부족" 판정 확인 → 자산 상태 보고서 저장 → 실행 → CSV 링크 확인 |
| 20 | 단계별 액션·작업 지시 | 관리자가 표준 워크플로우 설정 시작 → 변경 작업 지시를 필수로 저장, 담당자가 변경에서 Y 선택 → 작업 지시 추가 → N 전환 거부 확인 |
| 25 | 표준 예외 | 범위 밖의 정책 값이 거부되면 신청으로 이동, 근거 문서, 상신과 회수, 세 단계 승인, 값 적용과 적용 완료, 연장 신청과 반려, 종료, 대장 내려받기 |
| 26 | 표준에서 벗어난 코드 | 표준 코드의 이름을 바꾸면 거부하고 신청으로 이동, 긴급 변경과 연결된 예외의 먼저 적용, 표준과 다른 곳 탭 |
| 27 | 모든 저장 단추 | 역할 6개의 모든 메뉴에서 양식을 채워 저장 단추를 누름. 값은 거부될 수 있으나, 서버가 모르는 항목·서버 오류·아무 반응 없는 단추는 실패 |
| 29 | 예외로만 끄는 정책 값 | 결재 기한, 보류 한도, 긴급 변경의 기준에 0이나 사용 안 함을 저장하면 거부하고 표준 예외 신청으로 이동 |
| 30 | 진행 흐름도의 일시와 기한 | 반려된 변경의 흐름도에서 완료 일시, 진행 중과 반려됨, 기한, 예정을 확인. 정책에서 끄면 버튼이 없어짐 |
| 31 | 지식의 이름 | 결재선 조건과 지식 화면의 종류, 공개 범위 이름이 같음 |

모든 시나리오는 브라우저 콘솔 오류, 처리되지 않은 스크립트 예외, 5xx 응답을 실패로 봅니다(권한 거부 403은 의도된 결과라 제외).

SQLite 테스트 DB는 감사·댓글 테이블의 append-only 트리거 때문에 일반 flush가 막힙니다. E2E 클래스는 일회용 테스트 DB에서만 그 트리거를 잠시 내렸다가 같은 SQL로 다시 만듭니다. 운영·개발 DB에는 적용되지 않습니다.

## 2. 실연동 점검 명령

```bash
python manage.py check_integrations [--organization <id>] [--include-inactive] [--json]
python manage.py check_integrations --send-test --actor <연계 관리자 사용자명>
```

- 기본 실행은 읽기 전용입니다. 활성 OIDC IdP마다 discovery 문서와 JWKS를 조직 허용 호스트 경로로 가져오고, 알림 채널마다 연결 정보 저장 여부를 확인합니다. 이메일 채널은 `EMAIL_HOST`가 없어 SMTP 백엔드가 아니면(콘솔·더미) 실패로 표시합니다.
- `--send-test`는 채널마다 시험 메시지 1건을 콘솔의 "테스트 발송"과 같은 감사 대상 명령(`ntf_test`)으로 보냅니다. `integration.manage` 권한이 없는 사용자는 거부됩니다.
- 비밀값은 출력하지 않습니다. 실패가 하나라도 있으면 종료 코드 1입니다.
- SAML 등 미구현 프로토콜은 `SKIPPED`로 표시합니다.
- 2026-12-16(G2)부터 연계 커넥터도 보내지 않고 점검합니다. API · 데이터 연계(게시 버전, 호출 주소의 허용 호스트·DNS가 허용 주소로 해석되는지, 웹훅 수신형은 비밀값이 발급된 활성 클라이언트), 그룹웨어·배포 파이프라인(주소의 허용 호스트·DNS), 메일·이벤트 접수 채널과 CI 수집기(토큰 발급 여부)입니다.

## 2-1. 연동 샌드박스 (G2)

고객 계정이 나오기 전에 실제 도구로 프로토콜을 검증하는 일회용 환경입니다([ADR-034](adr/034-integration-sandbox.md)). `deploy/sandbox/compose.yaml`이 다음을 띄우고, `acceptance` 컨테이너가 `desk.test_sandbox_acceptance`를 실행합니다.

| 도구 | 역할 | 검증 내용 |
|---|---|---|
| Mailpit | SMTP 서버 + 수신함 API | 이메일 채널 테스트 발송이 SMTP로 도착 |
| Dex | OpenID Connect 공급자 | discovery·JWKS 점검, 정적 사용자로 실제 로그인(인가 코드·PKCE·토큰 교환·서명 검증·이메일 연결) |
| Prometheus Alertmanager | 모니터링 경보 발송 | Alertmanager가 보낸 웹훅이 접수 채널(어댑터 `intake.alertmanager`)에서 장애로 등록 |
| Caddy (로컬 CA) | HTTPS 게이트웨이 | 허용 호스트·사설 대역 규칙을 지난 HTTPS 호출: 일반 웹훅 알림, REST API 연계 호출, 그룹웨어 결재 문서 전송 |

```bash
docker compose -f deploy/sandbox/compose.yaml --profile acceptance up --abort-on-container-exit --exit-code-from acceptance
docker compose -f deploy/sandbox/compose.yaml --profile acceptance down -v
```

- CI는 `.github/workflows/integration-sandbox.yml`에서 매주, 수동 실행, 연계 코드를 바꾼 PR에서 같은 명령을 실행합니다.
- `SANDBOX=1`이 없으면 이 테스트는 건너뜁니다. 일반 `manage.py test`에는 Docker가 필요 없습니다.
- 샌드박스 통과는 **프로토콜 검증**입니다. 고객 시스템의 설정·방화벽·인증서는 3절의 고객 환경 인수로 따로 확인합니다. Jenkins·GitHub Actions, Kubernetes 수집, SMS·CTI, 실제 그룹웨어 제품은 샌드박스에 없으며 모의 응답 테스트만 있습니다.

## 3. 고객 환경 인수 절차

로드맵 결정(2026-12-13 승인)에 따라 첫 시험 대상은 Entra ID(OIDC) 1종, 메신저 1종, 사내 SMTP 1종입니다.

1. 시험 테넌트·웹훅·SMTP 계정은 고객이 발급하고, 값은 콘솔(SSO·알림 채널)이나 환경 변수로만 넣습니다. 저장소에는 넣지 않습니다. 필요한 변수 이름은 `.env.example`에 있습니다.
2. 콘솔 → 연계 → 허용 호스트에 IdP·메신저 호스트를 등록합니다.
3. `check_integrations`로 읽기 전용 점검 → `--send-test`로 발송 점검을 합니다.
4. SSO는 시험 계정으로 `/login/`의 SSO 버튼 로그인 → 계정 연결·자동 생성 규칙을 확인합니다.
5. 결과(일시, 대상, 명령 출력 요약)를 `docs/first-slice/implementation-status.md` 검증 기록에 남깁니다. 실시하지 못한 항목은 "미검증"으로 둡니다.

## 4. 현재 상태

- 브라우저 E2E 11개: 로컬 Chromium(Playwright 1.63)에서 통과. CI `browser-e2e` 결과는 PR에 기록합니다.
- `check_integrations`: 모의 IdP·Slack 응답과 커넥터 점검으로 자동 테스트 5개 통과.
- 연동 샌드박스(2026-12-16): Mailpit·Dex·Alertmanager·Caddy HTTPS로 5개 시나리오 통과(로컬 Docker). CI `integration-sandbox` 결과는 PR에 기록합니다.
- 실제 고객 Entra ID·메신저·SMTP 시험: 시험 계정 발급 전이라 **미검증**.
