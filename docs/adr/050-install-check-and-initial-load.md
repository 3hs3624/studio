# ADR-050 설치 점검과 초기 구축 데이터 적재 (L4)

- 상태: 채택 (2026-12-20)
- 관련: [ADR-035 운영 점검](035-operations-readiness.md), [ADR-041 Excel 출력](041-report-designer-extensions.md), [ADR-049](049-security-testing-and-privacy-access-log.md), [설치·초기 구축 절차](../installation-and-initial-load.md)

## 배경

새 고객사 설치에서 반복되는 일은 두 가지다. 운영 전환 전에 설정·DB·관리자·워커·백업이 갖춰졌는지 확인하는 일, 그리고 부서·사용자·작업그룹·자산·CI 같은 기초 데이터를 한꺼번에 넣는 일이다. 지금까지는 `check --deploy`, `backup_rehearsal`, 화면별 CSV(업무 객체 확장 속성), CMDB 대사, 인사 연동이 따로 있었고, 처음 구축할 때 한 번에 쓰는 도구는 없었다.

## 결정

1. **설치 점검 `check_install`** (`desk/install_check.py`): 읽기만 하는 점검 16종 안팎을 OK·WARN·FAIL로 낸다.
   - FAIL: DEBUG 켜짐, 개발용·짧은 SECRET_KEY, ALLOWED_HOSTS 비었거나 `*`, DB 연결 실패·PostgreSQL 아님, 미적용 마이그레이션, 활성 시스템 관리자 없는 조직, Django 점검 오류.
   - WARN: 환경 이름 미지정, http CSRF 신뢰 주소, 메일 백엔드가 SMTP 아님, METRICS_TOKEN 없음, PostgreSQL 16 아님, 정책상 MFA 필수인데 미등록 관리자, 워커 신호 없음·2분 초과, pg_dump/pg_restore 없음·버전 불일치, 정적 파일 없음, Django 배포 경고.
   - 비밀값은 출력하지 않는다(SECRET_KEY는 길이만). FAIL이 있으면 종료 코드 1.
2. **초기 구축 적재 `initial_load`** (`desk/initial_load.py`): 한 통합 문서(또는 시트 이름의 CSV)를 읽어 10개 시트를 의존 순서로 적재한다. 부서 → 사용자 → 작업그룹 → 그룹 구성원 → 역할 배정 → 공급업체 → 계약 → 자산 → CI → CI 관계.
   - 행마다 화면과 같은 업무 명령(`services.execute`: `manage_org_department`, `manage_user_create`, `manage_group_save`, `manage_org_group-targets`, `manage_org_role-targets`, `buy_supplier`, `buy_contract`, `asset_create`, `cmdb_ci_create`, `cmdb_relation`)을 부른다. 검증·권한·감사 이력·번호·후속 처리(워크플로·객체 이벤트)가 화면과 같다. 명령줄에서 지정한 관리자 계정이 수행자다.
   - 기존 키(코드·로그인 ID·자산 번호·CI 번호)는 건너뛰고 바꾸지 않는다. 구성원·역할은 기존 배정에 더하기만 한다. 같은 파일을 고쳐서 다시 적재할 수 있다.
   - 기본은 검증 실행: 한 트랜잭션 안에서 모두 실행하고 되돌린다. 앞 행에 의존하는 행까지 실제와 같은 결과를 보여 준다. `--apply`로 반영한다.
   - 사용자는 비밀번호 없이 만든다(초대·SSO로 로그인). 비밀번호를 파일로 받지 않는다.
   - 명령줄 수행자는 서버 콘솔에 접근한 운영자이므로 민감 작업 재인증 시각을 실행 시점으로 둔다. 웹 화면에는 이 기능을 열지 않는다.
3. **의존성 없는 xlsx 읽기**: `desk/xlsx.py`에 읽기 함수를 더한다(공유·인라인 문자열, 숫자, 불리언). 수식은 계산하지 않고 저장된 값만 쓴다. DOCTYPE·ENTITY 거부, 압축 해제 크기 50MB·셀 50만 개 한도. 날짜는 텍스트 YYYY-MM-DD로 받는다.

## 결과

- 로컬 PostgreSQL 부하 DB에 `check_install`: 0058 미적용 1건, 관리자 없는 부하 시험 조직 2곳을 FAIL로, 메일·지표·워커를 WARN으로 정확히 잡았다.
- 적재 테스트: 10개 시트 전체 검증 실행(반영 없음), 반영, 재실행 시 전부 건너뜀, 행 오류(필수 값·플래그·없는 참조·모르는 시트·모르는 열), 수행자 권한 부족을 확인했다.

## 한계

- 갱신·삭제는 하지 않는다. 기존 데이터 수정은 화면, 업무 객체 CSV 가져오기, 인사 연동, CMDB 대사를 쓴다.
- 한 번에 2만 행까지다. 더 크면 파일을 나눈다. 행마다 업무 명령을 부르므로 대량(수만 건) 자산은 수 분이 걸린다 [추정].
- 확장 속성(x_)·CI 유형별 속성·위치 계층은 이번 양식에 없다. 고객 데이터가 정해지면(N 단계) 열을 더한다.
