# 설치 점검과 초기 구축 데이터 적재 (L4)

- 관련: [ADR-050](adr/050-install-check-and-initial-load.md), [운영 준비 절차](operations-readiness.md), [무중단 업그레이드](zero-downtime-upgrade.md)

## 1. 설치 순서

1. 이미지 빌드·DB 준비·`.env` 작성(`deploy/configure.py` 또는 운영 표준).
2. `python manage.py migrate` → `python manage.py collectstatic --noinput`.
3. 첫 관리자 계정 생성(임시 접속 구성의 `bootstrap_local_access` 또는 SSO 첫 로그인).
4. 웹·워커 기동(이중화는 `deploy/compose.ha.yaml`).
5. **설치 점검** `python manage.py check_install --report install-check.md` → FAIL 0건이 될 때까지 조치.
6. **초기 구축 적재**(2절).
7. 백업 복원 리허설 `python manage.py backup_rehearsal`, 동적 보안 점검 `security_probe`(시험 환경).
8. 운영 전환.

## 2. 초기 구축 적재

```bash
python manage.py initial_load --template initial-load.xlsx          # 빈 양식(안내 시트 포함)
# 양식을 채운 뒤: 먼저 검증만(반영 안 함)
python manage.py initial_load --file initial-load.xlsx --actor <관리자 로그인 ID> --report load-check.md
# 오류 0건이면 반영
python manage.py initial_load --file initial-load.xlsx --actor <관리자 로그인 ID> --apply --report load-result.md
```

| 시트 | 내용 | 키(있으면 건너뜀) | 수행자에게 필요한 권한 |
|---|---|---|---|
| DEPARTMENTS | 부서(상위 부서 코드) | code | 조직·권한 관리 |
| PEOPLE | 사용자(이름·휴대전화·사무실 전화·사번·부서), 비밀번호 없이 생성. 예전 양식의 `phone` 열도 읽어 번호 형식에 따라 나눔 | username | 사용자 관리 |
| GROUPS | 작업그룹 | code | 조직·권한 관리 |
| GROUP_MEMBERS | 그룹 구성원 추가 | 그룹+사용자 | 조직·권한 관리 |
| ROLE_ASSIGNMENTS | 기본 역할(AGENT 등)·사용자 정의 역할 배정 추가 | 역할+사용자 | 조직·권한 관리 |
| SUPPLIERS | 공급업체 | code | 구매 관리 |
| CONTRACTS | 계약(공급업체 코드, 날짜는 텍스트 YYYY-MM-DD) | code | 구매 관리 |
| ASSETS | 자산 | asset_no | 자산 관리 |
| CIS | 구성항목(연결 자산 번호) | ci_no | 구성 관리 |
| CI_RELATIONS | CI 관계 | 원본+대상+유형 | 구성 관리 |

- 시트 이름과 1행 열 이름은 양식 그대로 둡니다. 열 순서는 바꿔도 됩니다. 시트 하나만 적재할 때는 `ASSETS.csv`처럼 시트 이름의 CSV(UTF-8)도 됩니다.
- 모든 행은 화면과 같은 업무 명령으로 들어가며 감사 이력의 수행자는 `--actor` 계정입니다.
- 기존 데이터는 바꾸지 않고 건너뜁니다. 오류 행을 고쳐 같은 파일을 다시 적재하면 됩니다.
- 결과 표의 "실패"가 0이 아니면 종료 코드 1입니다.

## 3. 설치 점검 항목

| 판정 | 항목 |
|---|---|
| FAIL(운영 전환 불가) | DEBUG, SECRET_KEY, ALLOWED_HOSTS, DB 연결·종류, 미적용 마이그레이션, 조직별 활성 시스템 관리자, Django 점검 오류 |
| WARN(운영 항목 확인) | 환경 이름, CSRF 신뢰 주소, 메일 백엔드, METRICS_TOKEN, PostgreSQL 버전, 관리자 MFA, 워커 신호, pg_dump/pg_restore, 정적 파일, Django 배포 경고 |

점검은 읽기만 하며 비밀값을 출력하지 않습니다.
