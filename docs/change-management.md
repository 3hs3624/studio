# 문제·변경·릴리스 관리 명세 (로드맵 B단계)

기준일: 2026-12-13. 결정 근거는 [ADR-006](adr/006-change-control.md). 부분 구현이며 IBM Maximo 동등성 검증 완료가 아닙니다.

## 화면

| 경로 | 내용 | 권한 |
|---|---|---|
| `/work/problems` | 문제 목록·등록 | `service.work` 또는 `change.manage` |
| `/work/problems/<id>` | 분석 시작·알려진 오류 등록·해결·재분석·종료·취소, 배정, 장애 연결, 확장 속성 | 같음(종료·취소는 변경 관리자) |
| `/work/changes` | 변경 목록(상태·유형·위험도 필터), 14일 변경 일정·동결 기간, 변경 등록, 동결 기간 등록(변경 관리자) | 같음 |
| `/work/changes/<id>` | 계획·일정 수정, CI 추가·제외, 제출·승인 요청·일정 확정·일정 변경·착수·완료·종료·취소, 승인 결정, 충돌·동결 경고 | 같음 |
| `/work/releases`, `/work/releases/<id>` | 릴리스 등록, 변경 포함·제외, 빌드·배포·종료·취소 | 등록·처리는 변경 관리자 |

## 상태

- 문제: 접수(NEW) → 원인 분석(ANALYSIS) → 알려진 오류(KNOWN_ERROR) → 해결(RESOLVED) → 종료(CLOSED). 해결에서 재분석 가능, 종료 전 취소 가능.
- 변경: 초안(DRAFT) → 평가(ASSESSMENT) → 승인 대기(APPROVAL) → 일정 확정(SCHEDULED) → 작업 중(IMPLEMENTING) → 사후 검토(REVIEW) → 종료(CLOSED). 반려(REJECTED), 취소(CANCELLED). 표준 변경은 평가에서 바로 일정 확정.
- 릴리스: 계획(PLANNING) → 빌드(BUILD) → 배포(DEPLOYMENT) → 종료(CLOSED), 취소.

규칙 세부(위험도, 승인자 수, 동결·충돌, 착수 시각, 사후 검토, 해결·배포 게이트)는 ADR-006 결정 4~9를 따릅니다.

## API

| 메서드·경로 | 명령 |
|---|---|
| `GET/POST /api/v1/problems` | 목록(status) / `prb_create` |
| `POST /api/v1/problems/<id>/assign·incidents·actions` | `prb_assign`·`prb_link`·`prb_action` |
| `GET/POST /api/v1/changes` | 목록(status, type, risk) / `chg_create` |
| `POST /api/v1/changes/<id>/update·cis·assign·actions·decision` | `chg_update`·`chg_ci`·`chg_assign`·`chg_action`·`chg_decide` |
| `GET/POST /api/v1/change-freezes[/<id>]` | 동결 기간 조회 / `chg_freeze` |
| `GET/POST /api/v1/releases`, `POST /api/v1/releases/<id>/changes·actions` | `rel_create`·`rel_change`·`rel_action` |

모든 POST는 세션·CSRF·`Idempotency-Key`가 필요하고, 변경 명령은 `expected_version`을 받습니다. 일시는 ISO-8601이며 오프셋이 없으면 Asia/Seoul로 해석합니다.

## 검증

- `desk/test_change_control.py` 14개: 문제 수명주기와 변경 게이트, 알려진 오류 DB 제약, 직원 차단, 일반 변경 전체 흐름(CAB 2인), 계획 필수·반려, 위험도·승인자 수, 동결 기간(긴급 예외·해제), CI 일정 충돌·관리자 사유, 착수 시각, 일정 변경 재승인, 취소·멱등 재전송, 릴리스 게이트, 노코드 상태 변경, 화면 렌더링.
- 브라우저 E2E `test_11`: 담당자 등록·제출 → 관리자 승인 요청 → 승인 → 일정 확정.
