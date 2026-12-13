# SSO (OpenID Connect)

결정 배경은 [ADR-003](adr/003-sso-oidc-first.md)을 참조합니다.

## 지원 범위

- 프로토콜: OIDC Authorization Code + PKCE(S256), `state`·`nonce` 검증, JWKS 서명 검증(RS/PS/ES 계열). SAML 2.0은 후속 어댑터입니다.
- 시험 대상 IdP 예: Microsoft Entra ID, AD FS 2016+, Okta, Keycloak, Google Workspace, 네이버웍스(OIDC 제공 시).
- 조직별로 여러 IdP를 등록할 수 있습니다. 로그인 화면에 사용 중인 IdP 버튼이 표시됩니다.

## 인증 방식 (`AUTH_MODE`)

| 값 | 동작 |
|---|---|
| `local`(기본) | 비밀번호 로그인만. SSO 경로 비활성 |
| `hybrid` | SSO 버튼 + 비밀번호 로그인 |
| `sso` | SSO만. `SSO_BREAK_GLASS_USERS`(쉼표 구분 로그인 ID)만 비밀번호 로그인 가능, 미설정 시 서버가 시작하지 않음 |

## IdP 등록 절차

1. **API · 데이터 연계 > 허용 호스트**에 IdP 호스트를 등록합니다(예: `login.microsoftonline.com`).
2. **운영 콘솔 > 시스템 관리 > SSO 연동**에서 새 연동을 만듭니다(권한 `security.manage` + 최근 재인증).
   - Issuer: discovery 문서의 `issuer`와 정확히 같아야 합니다. Entra ID 예: `https://login.microsoftonline.com/<tenant-id>/v2.0`
   - Client ID / Client secret, Scope(`openid` 필수)
   - 사용자명·이메일·이름 클레임(기본 `preferred_username`, `email`, `name`)
   - 허용 이메일 도메인, 기존 계정 이메일 연결, 자동 생성, IdP MFA 신뢰 여부
3. 저장 후 화면의 **Redirect URI**(`STUDIO_BASE_URL/sso/<식별자>/callback`)를 IdP 앱 등록에 추가합니다.
4. 시험 계정으로 로그인한 뒤 `사용`을 켜고 `AUTH_MODE=hybrid`로 배포합니다. 안정화 후 `sso`로 전환합니다.

## 계정 결정 규칙

1. 같은 IdP의 같은 `sub`가 연결되어 있으면 그 계정.
2. "기존 계정 이메일 연결"이 켜져 있고, 이메일이 허용 도메인이며 조직 안에서 1명과만 일치하면 연결.
3. "자동 생성"이 켜져 있고 이메일이 허용 도메인이면 역할 없는 계정을 비밀번호 없이 생성.
4. 그 외는 "연결된 계정이 없습니다"로 거부.

허용 도메인을 지정하면 모든 SSO 로그인에 적용됩니다. `email_verified=false` 이메일은 사용하지 않습니다.

## 보안 정책과의 관계

- 계정·조직 비활성, 사용 종료일·장기 미사용, 관리자 허용 IP, 잠금은 로컬 로그인과 같이 거부합니다.
- 세션 수 제한·세션 회수·보안 이벤트(`SSO_LOGIN`, `SSO_LINKED`, `SSO_PROVISIONED`, `SSO_DENIED`, `SSO_FAILED` 등)는 로컬과 같습니다.
- 로컬 MFA를 등록한 사용자는 IdP MFA를 신뢰하지 않으면 로컬 MFA를 추가로 입력합니다.
- 관리자 MFA 필수 정책의 관리자는 로컬 MFA가 없고 IdP MFA(`amr`에 `mfa`·`otp` 등)도 없으면 거부합니다.
- SSO 세션은 로컬 비밀번호 변경 주기 강제를 받지 않습니다.

## 한계

SAML, IdP 그룹→역할 매핑, IdP 로그아웃 연동, SCIM 계정 회수는 없습니다. 실제 고객 IdP와의 연동 시험은 아직 하지 않았습니다(자동 테스트는 IdP 응답을 모의 처리하고 실제 RSA 서명 검증을 수행).
