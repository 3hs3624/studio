# 문제·변경·릴리스 관리 명세 (로드맵 B단계)

기준일: 2026-12-13. 결정 근거는 [ADR-006](adr/006-change-control.md). 부분 구현이며 IBM Maximo 동등성 검증 완료가 아닙니다.

## 화면

| 경로 | 내용 | 권한 |
|---|---|---|
| `/work/problems` | 문제 목록·등록 | `service.work` 또는 `change.manage` |
| `/work/problems/<id>` | 접수·원인분석완료·조치완료·다시 분석(종료 후 3일)·취소, 배정, 장애 연결, 확장 속성 | 같음(취소는 변경 관리자) |
| `/work/changes` | 변경 목록(상태·유형·위험도 필터), 14일 변경 일정·동결 기간, 변경 등록, 동결 기간 등록(변경 관리자) | 같음 |
| `/work/changes/calendar` | 변경 달력(월·주): 작업 예정, 동결 기간, 같은 구성항목의 일정 충돌 | 같음 |
| `/work/changes/<id>` | 계획·일정 수정, CI 추가·제외, 접수·계획완료·승인·반려·계획 변경·처리완료·검토완료·취소, 충돌·동결 경고 | 같음 |
| `/work/change-tasks/open`, `/work/change-tasks`, `/work/change-tasks/<id>` | 작업 현황(끝나지 않은 작업지시)·작업 목록(상태·담당 범위 필터)·상세, 내가 맡기·작업 시작·작업 완료(결과 필수)·취소 | `service.work`(작업그룹 구성원·작업자·대결자) |
| `/work/releases`, `/work/releases/<id>` | 릴리스 등록·계획 수정·책임자 변경, 변경 포함·제외, 단계 완료·승인 반려·취소, 작업지시, 실패 뒤 장애 등록 | 등록·처리는 변경 관리자 |

## 상태

- 변경의 취소는 작업지시를 하나라도 시작하기 전까지만 할 수 있습니다. 예정 시각 전에 시작해 변경의 단계가 아직 넘어가지 않았어도 같습니다. 시작한 뒤에는 작업을 마치고 [처리완료]에서 결과를 실패로 등록합니다([ADR-109](adr/109-findings-of-the-retest.md)).
- 문제: 접수(NEW) → 원인 분석(ANALYSIS) → 해결(KNOWN_ERROR) → 종료(CLOSED). [조치완료]를 누르면 바로 종료됩니다. 종료 후 3일(워크플로우 설정) 안에 다시 분석 가능, 종료 전 취소 가능([ADR-064](adr/064-process-stages.md)).
- 변경: 접수(DRAFT) → 변경계획(ASSESSMENT) → 변경 승인(APPROVAL, 선택) → 처리(SCHEDULED, 첫 작업지시를 시작하면 IMPLEMENTING) → 사후검토(REVIEW) → 종료(CLOSED). 취소(CANCELLED). 승인 반려는 변경계획으로, 접수 반려는 등록(RETURNED)으로 돌아갑니다([ADR-070](adr/070-standard-process.md)). REJECTED는 이전 버전에서 반려로 끝난 건입니다. 승인 단계가 없는 변경은 [계획완료] 뒤 바로 처리 단계입니다([ADR-064](adr/064-process-stages.md)).
- 릴리스: 계획(PLANNING) → 빌드(BUILD) → 시험(TESTING, 선택) → 배포 승인(DEPLOY_APPROVAL, 선택) → 배포(DEPLOYMENT) → 배포 검토(DEPLOY_REVIEW, 선택) → 종료(CLOSED), 취소. 선택 단계의 기본값은 사용 안 함입니다.

규칙 세부(위험도, 승인자 수, 동결·충돌, 작업 시작 시각, 사후 검토, 해결·배포 게이트)는 ADR-006 결정 4~9를 따르되, 시작 시각은 착수 대신 [처리완료]에서 검사합니다.

## 유형별 프로세스 · 작업지시 · 구성정보 변경 (2026-12-15, [ADR-019](adr/019-change-types-work-orders-ci-updates.md))

- 유형: 일반(NORMAL)·긴급(EMERGENCY)·단순(STANDARD). 유형마다 승인·계획 필수·작업지시·신속 처리·사후 검토 필수·대상 CI 필수를 켜고 끕니다. 변경 관리자는 변경 목록의 "변경 유형별 프로세스"에서 설정합니다.
- 작업지시: 변경 상세의 "작업 지시 여부"에서 Y를 고르고 [작업 지시 추가]를 눌러 작업그룹과 작업자(복수)를 고릅니다. 작업자마다 1건, 작업자가 없으면 그룹 큐 1건입니다. 모든 작업지시가 완료·취소되어야 [처리완료]를 할 수 있습니다. Y로 두고 작업지시를 발행하지 않으면 완료할 수 없습니다. 노출 단계와 변경 유형별 사용 안 함·선택·필수는 표준 워크플로우 `ITSM_CHANGE`에서 정합니다([ADR-063](adr/063-stage-actions.md)).
- 구성정보 변경: 변경 상세 [구성정보 변경 등록]에서 CI·속성·변경 값을 저장합니다. "구성정보 변경(예정)"에 현재 값과 변경 값이 나란히 보이고, 변경이 성공·부분 성공으로 종료되면 CI에 반영됩니다. 실패·반려·취소면 반영하지 않습니다.

## 표준 프로세스 설정 (2026-12-25, [ADR-070](adr/070-standard-process.md))

접수에서 유형 확정, 단순 변경 허용 목록, 위험도별 승인선(CAB), CAB 심의 여부, 긴급 변경의 사후 결재와 기한, 담당자가 아닌 사람의 사후검토, 동결 기간 예외는 모두 워크플로우의 단계 설정이고 기본값은 이전 동작입니다. 표준 값은 패키지 `ITSM_PROCESS_STD`가 설정합니다. 설치한 뒤 작업그룹 `CAB`에 구성원을 2명 이상 등록해야 위험도 중·상 변경의 승인을 요청할 수 있습니다. 규칙은 `desk/change_rules.py`에 있습니다.

**입력하는 단계**([ADR-115](adr/115-what-each-stage-takes.md)): 표준 패키지에서는 담당 그룹을 접수에서(`group_at`), 작업·복구·시험 계획과 예정 일시, 영향도와 발생 가능성을 변경계획에서만(`plan_at`) 받습니다. 등록할 때 보내면 422 `INVALID_FIELD`이고, 등급을 정하지 않고 [계획완료]를 누르면 422 `GRADE_REQUIRED`입니다. 구성항목의 바꿀 값도 변경계획에서만 넣습니다. 제품 기본값은 등록할 때부터 받습니다.

**CAB 심의 여부**(결정 52): 변경 승인 단계의 `cab_review`가 `ASK`이면 [계획완료]에서 예·아니오를 고릅니다. 기본값은 변경 등급(위험도 상 1등급, 중 2등급, 하 3등급)에 따라 1·2등급은 예, 3등급은 아니오이고 모두 바꿀 수 있습니다. `OFF`이면 CAB 없이 승인하고, 제품 기본값 `AUTO`는 승인선 설정을 따릅니다. API 입력은 `cab_review`(`Y`, `N`)이고, 빠지면 `CAB_REVIEW_REQUIRED`(422), 설정이 꺼져 있는데 보내면 `INVALID_FIELD`(422), CAB 구성원이 모자라면 `CAB_TOO_SMALL`(409)입니다. 값은 `ChangeRequest.cab_review`에 남고 묻지 않은 변경은 비어 있습니다.

| 승인선 | 예 | 아니오 |
|---|---|---|
| 위험도별 자동 구성 | 변경 관리자 1명과 CAB(하·중 과반, 상 전원) | 변경 관리자 1명 |
| 승인자를 지정 | 지정한 승인자 전원과 CAB(하·중 과반, 상 전원) | 지정한 승인자 전원 |


## 릴리스 단계 · 작업지시 확장 (2026-12-25, [ADR-070](adr/070-standard-process.md) 결정 25~32)

- 릴리스 규칙은 `desk/release_rules.py`에 있습니다. 시험 불합격은 빌드로, 배포 승인 반려는 시험으로 돌아갑니다. 배포 승인은 책임자가 아닌 변경 관리자가 하고, 포함 변경이 모두 승인되고 동결 기간과 겹치지 않아야 합니다(긴급 릴리스는 동결·예정 시각 예외).
- 배포완료에는 결과가 필요하고, 부분 성공·실패는 설명도 필요합니다. 실제 시작·종료를 비우면 완료된 작업지시의 시각을 씁니다. 배포 예정 시작 전에는 배포 작업을 시작하거나 완료할 수 없고, 예정 시각이 지나거나 작업을 시작하면 취소할 수 없습니다.
- 작업지시는 변경·릴리스·서비스요청 중 한 건에 속합니다. 릴리스와 서비스요청은 표준 워크플로우에서 "작업 지시"를 켜야 씁니다. 한 건에 100건, 선행 작업은 20건, 순서는 1~999입니다.
- [그룹에 되돌리기]는 사유를 적고 담당자를 비웁니다. 시작한 작업지시는 바로 취소할 수 없습니다.
- 작업 묶음은 `desk/work_bundles.py`입니다. 변경·릴리스는 변경 관리자가, 서비스요청은 서비스 관리자가 저장합니다.

| API | 용도 |
|---|---|
| `POST /api/v1/releases/<id>/update` | 릴리스 계획·책임자 수정 |
| `POST /api/v1/releases/<id>/work-orders`, `POST /api/v1/requests/<id>/work-orders` | 작업지시 추가 |
| `POST /api/v1/{changes,releases,requests}/<id>/work-templates` | 작업 묶음 추가 |
| `POST /api/v1/work-orders/<id>/arrange` | 순서·선행 작업·일정 변경 |
| `GET/POST /api/v1/work-templates[/<id>]` | 작업 묶음 조회·저장. `items`나 `from_id`(원본 건)로 작업을 정함 |

작업지시 응답의 `change`는 변경의 작업지시에만 값이 있고, 원 건은 `parent`에 있습니다. 배포 파이프라인 파라미터 `studio_change`에는 원 건의 번호(변경·릴리스·요청)가 갑니다. 검증은 `desk/test_release_standard.py`입니다.

## API

| 메서드·경로 | 명령 |
|---|---|
| `GET/POST /api/v1/problems` | 목록(status) / `prb_create` |
| `POST /api/v1/problems/<id>/assign·incidents·actions` | `prb_assign`·`prb_link`·`prb_action` |
| `GET/POST /api/v1/changes` | 목록(status, type, risk) / `chg_create` |
| `POST /api/v1/changes/<id>/update·cis·assign·actions·decision` | `chg_update`·`chg_ci`·`chg_assign`·`chg_action`·`chg_decide` |
| `POST /api/v1/changes/<id>/work-orders·ci-updates` | `wo_create`·`wo_ci`(`remove: true`로 철회) |
| `GET /api/v1/work-orders[/<id>]`, `POST /api/v1/work-orders/<id>/actions` | 목록·상세 / `wo_action`(TAKE·START·DONE·CANCEL) |
| `GET/POST /api/v1/process-variants[/<id>]` | 유형별 프로세스 조회(`object`) / `vrt_save` |
| `GET/POST /api/v1/change-freezes[/<id>]` | 동결 기간 조회 / `chg_freeze` |
| `GET/POST /api/v1/pre-approved-changes[/<id>]` | 단순 변경 허용 목록 조회 / `chg_allowed` |
| `GET/POST /api/v1/releases`, `POST /api/v1/releases/<id>/changes·actions` | `rel_create`·`rel_change`·`rel_action` |

모든 POST는 세션·CSRF·`Idempotency-Key`가 필요하고, 변경 명령은 `expected_version`을 받습니다. 일시는 ISO-8601이며 오프셋이 없으면 Asia/Seoul로 해석합니다.

## 검증

- `desk/test_change_control.py` 14개: 문제 수명주기와 변경 게이트, 알려진 오류 DB 제약, 직원 차단, 일반 변경 전체 흐름(CAB 2인), 계획 필수·반려, 위험도·승인자 수, 동결 기간(긴급 예외·해제), CI 일정 충돌·관리자 사유, 착수 시각, 일정 변경 재승인, 취소·멱등 재전송, 릴리스 게이트, 노코드 상태 변경, 화면 렌더링.
- `desk/test_change_work.py` 7개: 유형별 통제·설정 변경, 작업지시 완료 게이트·그룹 큐·대결, 일정 전 착수 차단·변경 취소 시 작업지시 취소, CI 변경 성공 반영·실패 폐기·철회·현재 값 변동, CI 프로세스 이력·생성 화면, 작업지시 멱등 재요청 권한 재검사.
- `desk/test_change_standard.py`: 접수 유형 확정, 허용 목록, 위험도별 승인선, CAB 심의 예·아니오, 본인 승인·검토 제한, 사후 결재·반려·기한, 실패 뒤 장애, 동결 예외, 달력.
- 브라우저 E2E `test_11`: 담당자 등록·제출 → 접수 → 관리자 계획완료 → 승인 → 처리.
