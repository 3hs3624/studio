# 변경·작업지시·릴리스의 표준 규칙

결정 근거는 [ADR-075](adr/075-change-steps.md)입니다. 규칙은 `desk/change_steps.py`에 있습니다. 상태와 화면은 [변경 관리 명세](change-management.md)를 봅니다.

## 정책 (콘솔 > 정책 설정, 모두 승인 뒤 적용)

| 키 | 항목 | 값이 없을 때 | 표준 패키지 1.10.0 |
|---|---|---|---|
| `change.allowed` | 단순 변경 허용 목록의 승인 | 바로 적용 | 다른 변경 관리자의 승인 |
| `change.freeze` | 동결 기간과 겹칠 때 | 차단 | 차단 |
| `change.cab` | CAB 심의와 순서 | 승인선 설정을 따름, 동시에 | 예·아니오 선택, 변경 관리자 승인 뒤 |
| `change.cab_members` | CAB 위원 변경의 승인 | 바로 적용 | 다른 변경 관리자의 승인 |
| `change.emergency` | 긴급 변경의 기준과 비율 경고 | 확인하지 않음 | P1·P2 장애, 보안 취약점, 법규 기한, 10% |
| `change.backout` | 되돌리기 결정 시각 | 사용 안 함 | 1·2등급 필수 |

긴급 변경의 기준 확인을 끄거나 비율 경고를 0으로 두려면 [표준 예외](standard-exceptions.md)를 승인받습니다.

## 워크플로우 단계 설정

| 프로세스 · 단계 | 키 | 값이 없을 때 | 표준 |
|---|---|---|---|
| 변경 · 변경 승인 | `cab_order` | `TOGETHER` | `AFTER` |
| 변경 · 변경 승인 | `cab_reason` (1·2등급을 심의 없이 진행하는 사유) | `OPTIONAL` | `REQUIRED` |
| 변경 · 처리 | `replan` | `OFF` | `ON` |
| 변경 · 처리, 릴리스 · 빌드, 서비스 요청 · 처리 | `work_result` | `TEXT` | `OUTCOME` |
| 변경 · 처리 | `ci_partial` | `ALL` | `PICK` |
| 릴리스 · 배포 승인 | `release_gate` | `APPROVED` | `PROCESS` |
| 릴리스 · 배포 | `change_results` | `OFF` | `ON` |

`release_gate`가 `PROCESS`이면 포함된 변경이 모두 처리 단계여야 시험을 통과하고, 긴급 릴리스도 동결 기간에 막힙니다.

## 버튼

| 버튼 | 동작 | 언제 | 누가 | 입력 |
|---|---|---|---|---|
| 계획 변경 | `REPLAN` | 변경 승인, 작업을 시작하지 않은 처리 | 담당자, 변경 관리자 | 사유 |
| 되돌리기 결정 | `DECIDE` | 결정 시각이 지난 처리 | 담당자 | `backout_choice`(`CONTINUE`, `BACKOUT`), 사유 |
| 계속 확인 | `CONFIRM_CONTINUE` | 계속을 고른 처리 | 결정한 사람이 아닌 변경 관리자 | 의견 |
| 실패 처리 결정 | 작업지시 `FOLLOW_UP` | 실패로 끝난 작업지시 | 원 건의 담당자 | `follow_up`(`CONTINUE`, `REWORK`, `STOP`), 사유 |

- 변경의 승인(`POST /api/v1/changes/{id}/decision`)에서 변경 관리자가 `cab_ids`로 이번에 심의할 위원을 고를 수 있습니다. 비우면 명단 전원입니다. 위원은 2명 이상이어야 합니다.
- 부분 성공으로 처리완료하면 `apply_ci_ids`로 값을 반영할 구성항목을 고릅니다. 나머지 예정 값은 버립니다.
- 배포완료에서 `failed_change_ids`, `partial_change_ids`로 실패하거나 부분 성공한 변경을 고릅니다.

## 구성정보 반영 실패

변경이 성공이나 부분 성공으로 종료될 때 예정 값을 한 건씩 반영합니다. 쓰지 못한 값(가동 중인 서비스가 의존하는 구성항목의 폐기, 병합된 구성항목, 저장 오류)은 **반영 실패**로 남고 변경은 그대로 종료됩니다. 구성 관리자와 변경 담당자에게 알림이 가고, 구성 관리자의 할 일에 나옵니다.

| 메서드·경로 | 내용 |
|---|---|
| `GET /api/v1/cmdb/failed-updates` | 정리하지 않은 값. `cmdb.manage` 필요 |
| `POST /api/v1/cmdb/failed-updates` | `update_id`, `decision`(`RETRY` 다시 반영, `DISCARD` 반영하지 않음), `reason`(`DISCARD`는 필수) |

화면에서는 변경이나 구성항목의 [반영 실패 정리]를 씁니다. 다시 반영해도 원인이 남아 있으면 같은 이유로 거절합니다.

## 릴리스의 시험 담당과 취소

- 시험 단계를 쓰면 [시험 담당 지정]으로 한 사람을 정합니다(`POST /api/v1/releases/{id}/update`의 `tester_id`). 시험 담당은 시험 요청을 받고 `TESTED`만 할 수 있습니다. 비우면 책임자가 시험합니다.
- 시험 담당이 퇴직이나 인계로 빠지면 이어받는 사람에게 넘기고, 없으면 책임자에게 돌아갑니다.
- 릴리스를 취소하면 끝나지 않은 변경의 연결이 풀려 다른 릴리스에 넣을 수 있습니다. 포함했던 번호는 상태 이력에 남습니다.

## CAB 위원 API

| 메서드·경로 | 내용 |
|---|---|
| `GET /api/v1/cab-members` | 명단. `change.manage` 필요 |
| `POST /api/v1/cab-members` | `person_id`, `service`(비우면 모든 서비스), `deputy_id`, `active`, `reason`, `expected_version` 0 |
| `POST /api/v1/cab-members/{id}` | 대리자·사용 여부 변경. 승인은 `decision`(`APPROVE`, `REJECT`) |

## 알림과 예약 작업

`CHANGE_TIMES`(1분)가 변경, 작업지시, 릴리스의 시작 시각, 지연, 되돌리기 결정 시각을 알립니다. 시각마다 한 번이며 일정이 바뀌면 다시 알립니다.

| 알림 | 받는 사람 |
|---|---|
| CAB 심의 요청 | 심의할 위원, 부재 중이면 대리자 |
| 작업 시작 시각, 작업 지연 | 담당자. 변경의 지연은 변경 관리자도 |
| 되돌리기 결정 | 담당자, 변경 관리자 |
| 작업 완료, 작업 실패 | 원 건의 담당자 |
| 변경 동결 기간과 겹침 | 겹치는 변경의 담당자 |
| 긴급 변경 비율 경고 | 변경 관리자, 달마다 한 번 |
| 시험 요청 | 시험 담당, 없으면 릴리스 책임자 |
| 시험 불합격 | 릴리스 책임자 |
| 배포 승인 반려 | 릴리스 책임자, 시험으로 돌아가면 시험 담당도 |
| 배포 검토 요청 | 릴리스 책임자, 릴리스 관리자 |
| 릴리스 취소 | 연결이 풀린 변경의 담당자 |
| 구성정보 반영 실패 | 구성 관리자, 변경 담당자 |
| 배포 결과 | 포함된 변경의 담당자 |

## 거절 코드

`CAB_REASON_REQUIRED`, `CAB_TOO_SMALL`, `INVALID_APPROVERS`, `EMERGENCY_CRITERIA`, `EMERGENCY_EVIDENCE`, `DECIDE_BY_REQUIRED`, `BACKOUT_DECISION_REQUIRED`, `CONTINUE_NOT_CONFIRMED`, `OUTCOME_REQUIRED`, `WORK_FAILED`, `CI_CHOICE_REQUIRED`, `RELEASE_NOT_DEPLOYED`, `DEPLOY_FAILED`, `CHANGE_RESULTS_REQUIRED`, `CHANGES_NOT_READY`, `SELF_APPROVAL`

검증은 `desk/test_change_steps.py`, `desk/test_next_gaps_1.py`입니다.

## 결재선

승인 단계에 여러 단계의 결재선을 연결할 수 있습니다. 맞는 결재선이 있으면 이 문서의 승인자 대신 결재선의 사람이 결정합니다. [업무별 결재선](approval-lines.md)을 봅니다.
