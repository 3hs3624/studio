# 보안·개인정보 처리 요건과 구현 대응 (L3)

- 관련: [ADR-049](adr/049-security-testing-and-privacy-access-log.md), [신원·보안](identity-security.md), [계정 보안](account-security.md), [운영 준비 절차](operations-readiness.md)
- 이 문서는 법령 원문이 아니라, 국내 개인정보의 안전성 확보조치 기준과 일반적인 시큐어코딩 점검 항목을 제품 기능에 대응시킨 자체 정리입니다. 고객사 보안 정책·법무 검토로 최종 확인합니다.

## 1. 개인정보 처리 대응

| 요건 | 제품 대응 | 근거 |
|---|---|---|
| 접근 권한 관리(최소 권한, 변경 기록) | 역할·권한·메뉴 접근, 권한 변경 감사 이력, 세션 재검증 | identity-security.md |
| 접근 통제(인증, 잠금, 관리자 MFA·허용 IP) | 보안 정책 6종(비밀번호·로그인·세션·계정·관리자 접근·감사) | identity-security.md |
| 개인정보 표시 제한 | 연락처·사번 기본 마스킹(해제 불가), 원문 조회는 권한+최근 재인증 | identity-security.md |
| 접속기록: 처리자·일시·접속지·정보주체·수행업무 | `PrivacyAccessEvent`(처리자·정보주체·업무·시각·추적 ID·접속지 IP) | ADR-049 |
| 접속기록 보관 | 정책 `access_log_retention_days` 기본 730일 이상, 자동 삭제 없음, 추가 전용 트리거 | ADR-049 |
| 접속기록 월 1회 이상 점검 | `/console/privacy-access` 점검 요약·점검 완료 기록·이력 | ADR-049 |
| 접속기록 내려받기 통제 | 보안 관리 권한, 1만 건 한도, 내려받기 자체 기록, 수식 주입 방지 | ADR-049 |
| 파기 | 계정 중지 후 개인정보 파기(프로필 삭제, 업무 참조·감사 보존) | identity-security.md |
| 전송 구간 암호화 | 운영 HTTPS 강제·HSTS·보안 쿠키(`check --deploy` CI 점검) | operations-readiness.md |

고객 확인 필요: 처리 정보주체 규모(5만 명 이상 등)에 따른 보관 기간 상향, 접속기록 별도 보관소(SIEM·WORM) 전송, 업무 화면 전수 조회 기록 필요 여부.

## 2. 접속기록 운영 절차 (월 1회)

1. 보안 관리 권한자가 `콘솔 > 보안 관리 > 개인정보 접속기록`을 엽니다.
2. 지난달 기간으로 조회하고 "원문 조회 점검 대상"을 확인합니다. 기준(1인 1일 건수)은 보안 정책 "감사·개인정보"에서 바꿉니다.
3. 기준 초과자, 업무 시간 외 접속, 퇴사·휴직자 접속을 확인하고 필요하면 소명을 받습니다.
4. "점검 의견"을 적고 "이 기간 점검 완료 기록"을 누릅니다. 점검 이력에 남습니다.
5. 보관이 필요하면 CSV를 내려받아 지정 보관소에 둡니다(내려받기도 기록됩니다).

## 3. 동적 점검 (릴리스마다, 시험 환경)

```bash
# 계정 파일(저장소에 넣지 않음): 관리 계정, 같은 조직 일반 계정, 다른 조직 계정
cat > /tmp/probe-accounts.json <<'JSON'
{"privileged": {"username": "...", "password": "..."}, "low": {"username": "...", "password": "..."}, "foreign": {"username": "...", "password": "..."}}
JSON
python manage.py security_probe --base-url https://staging.example --accounts /tmp/probe-accounts.json \
  --report docs/perf/$(date +%Y-%m-%d)-security-probe.md
```

점검 항목: 보안 헤더·쿠키, 비로그인 접근, 역할 우회, 조직 경계, CSRF, 반사형 XSS, 외부 리다이렉트, 오류 정보 노출. 발견이 있으면 종료 코드 1입니다. 크롤링은 GET만 보내지만 조회 기록이 남으므로 운영 환경에는 쓰지 않습니다.

## 4. 정적 분석 검토 기록 (bandit, 중간 이상)

CI `security` job: `bandit -q -r desk config deploy -x desk/migrations,'desk/test_*' -ll -ii`. 아래는 검토 후 `# nosec`로 표시한 항목입니다. 새 발견은 고치거나, 이 표에 근거를 추가한 뒤 표시합니다.

| 위치 | 항목 | 판단 근거 |
|---|---|---|
| `desk/physical.py` UPDATE·INSERT·색인 SQL | B608 SQL 문자열 | 표·열 이름은 메타데이터 카탈로그 값이며 `qn()`으로 따옴표 처리, 값은 바인딩 매개변수 |
| `desk/condition_query.py`, `desk/applications.py`, `desk/report_designer.py` RawSQL | B611·B608 | 같은 이유. 사용자 입력 문자열은 매개변수로만 전달 |
| `desk/management/commands/backup_rehearsal.py` | B608 | 표 이름은 DB 카탈로그 조회 결과이며 따옴표 처리 |
| `desk/integrations/mapping.py` XML 파싱 | B314 | DOCTYPE·ENTITY를 파싱 전에 거부, 깊이 제한, expat 엔티티 확장 제한 |
| `deploy/run_services.py`, `deploy/check_*.py` 고정 경로 | B108 | 일회용 컨테이너 안의 고정 경로 또는 운영자가 정한 drain 파일 |
| `deploy/configure.py` 0.0.0.0 | B104 | 운영자가 `--hostname`으로 정한 공개 배포에서만 사용 |
| `deploy/local_split/start.py` urlopen | B310 | 고정된 로컬 http 상태 확인 주소 |
