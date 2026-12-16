# ADR-034 연동 샌드박스와 커넥터 점검

- 상태: 채택 (2026-12-16)
- 관련: [ADR-002 알림](002-outbound-notifications.md), [ADR-003 SSO](003-sso-oidc-first.md), [ADR-024 접수 어댑터](024-intake-adapter-plugins.md), [ADR-026 그룹웨어](026-groupware-approval-bridge.md), [ADR-033 연계 운영 콘솔](033-integration-operations-console.md), [인수 절차](../e2e-and-integration-acceptance.md)

## 배경

연계 기능은 모두 모의 응답으로만 테스트돼 있었다. 실제 도구의 프로토콜(SMTP 대화, OIDC 인가 코드 흐름, Alertmanager 웹훅 형식, TLS 인증서 검증)과 맞는지 확인할 방법이 없었고, 고객 계정이 나오기 전에는 검증할 수 없었다. `check_integrations`는 IdP와 알림 채널만 점검했다.

## 결정

1. **샌드박스 구성** `deploy/sandbox/`: Mailpit(SMTP), Dex(OIDC), Prometheus Alertmanager, Caddy(로컬 CA로 HTTPS 제공)를 Docker Compose로 띄운다. 버전은 이미지 태그로 고정한다(mailpit v1.27, dex v2.43.1, alertmanager v0.28.1, caddy 2-alpine).
   - studio 전송 계층은 HTTPS와 허용 호스트, 사설 대역 허용 목록을 요구한다. 샌드박스도 이 규칙을 끄지 않는다. 게이트웨이 주소를 `/32` 사설 대역으로 허용하고, Caddy 로컬 CA를 `SSL_CERT_FILE`로 신뢰한다.
   - REST API·그룹웨어·일반 웹훅 수신자는 Caddy가 고정 응답으로 대신한다. 이 부분은 studio 쪽 HTTPS 호출 경로 검증이며, 실제 그룹웨어 제품 검증이 아니다.
   - Dex 자격 증명, 비밀번호 해시, 클라이언트 비밀값은 샌드박스 전용 값이다. 운영에 쓰지 않는다.
2. **인수 테스트** `desk/test_sandbox_acceptance.py`: `SANDBOX=1`일 때만 실행한다. live server(`acceptance:8090`)를 띄우고, 운영과 같은 코드 경로로 5개 시나리오를 확인한다: SMTP 수신, HTTPS 웹훅과 REST 호출, 그룹웨어 문서 전송, OIDC discovery·JWKS와 실제 로그인, Alertmanager 경보의 장애 등록.
   - Alertmanager는 `url_file`·`credentials_file`로 접수 주소와 토큰을 읽는다. 테스트가 채널을 만든 뒤 공유 볼륨에 쓴다.
3. **CI**: `.github/workflows/integration-sandbox.yml`이 매주, 수동 실행, 연계 코드를 바꾼 PR에서 같은 Compose 명령을 실행한다. 기본 CI(`ci.yml`)에는 넣지 않아 일반 PR 시간이 늘지 않는다.
4. **`check_integrations` 확장**: 아무것도 보내지 않고 커넥터를 점검한다. API 연계는 게시 버전과 호출 주소(허용 호스트, DNS 해석 결과가 허용 주소인지)를 보고, 웹훅 수신형은 비밀값이 발급된 활성 클라이언트를 본다. 그룹웨어·파이프라인은 주소를 보고, 접수 채널·CI 수집기는 토큰 발급 여부를 본다.

## 결과

- 고객 계정이 나오면 같은 절차로 주소와 비밀값만 바꿔 인수 시험을 할 수 있다.
- 샌드박스 통과는 프로토콜 검증이다. 고객 시스템 검증은 여전히 미검증으로 표기한다.
- 남은 한계: Jenkins·GitHub Actions, Kubernetes·AWS 수집, SMS 게이트웨이·CTI, 실제 그룹웨어 제품은 샌드박스에 없다. Jenkins와 kind(Kubernetes)는 이미지가 크고 기동이 느려 이번 범위에서 뺐고, 필요해지면 별도 프로필로 추가한다.
