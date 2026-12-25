# ITSM 업무 처리 공통 명세 (배정·이관·대결)

기준일: 2026-12-25. 결정 근거는 [ADR-018](adr/018-itsm-work-handling.md)과 [ADR-069](adr/069-work-groups.md). 부분 구현이며 IBM Maximo 동등성 검증 완료가 아닙니다.

## 대상

장애(INCIDENT), 서비스요청(SERVICE_REQUEST), 문제(PROBLEM), 변경(CHANGE). 워크플로가 연결된 서비스요청은 워크플로 업무·결재 화면에서 처리하므로 제외합니다.

## 그룹 할당 · 담당자 변경

| 동작 | 입력 | 사유 | 권한 |
|---|---|---|---|
| 그룹 할당 | 작업그룹, 담당자 비움 | 분류 후 다른 그룹으로 보낼 때·담당자에게서 가져갈 때 필수 | 관리자, 소유 그룹 구성원, 담당자·대결자 |
| 담당자 이관 | 작업그룹 + 그 그룹 구성원 | 기존 담당자가 있으면 필수 | 같음 |
| 접수 | 배정 방식에 따라 처리그룹·담당자. 담당자를 비우면 그룹 작업함 | 불필요 | 소유 그룹 구성원(장애·서비스요청은 AGENT), 그룹 매니저, 관리자 |

배정 가능 단계: 장애 종료 전, 서비스요청 승인~처리 중, 문제 종료·취소 전, 변경 종료·반려·취소 전. 장애가 접수(NEW) 상태에서 그룹이나 사람에게 배정되면 배정(ASSIGNED)으로 바뀌지만 단계는 접수에 머뭅니다. 담당자가 [접수]를 눌러야 처리 단계가 됩니다([ADR-064](adr/064-process-stages.md)).

배정 방식은 표준 워크플로우의 접수 단계에서 프로세스마다 정합니다. `BOTH`(그룹과 담당자, 기본), `GROUP`(그룹만), `PERSON`(담당자만)입니다. 접수하는 사람은 다른 구성원이나 다른 그룹도 지정할 수 있습니다. 담당자가 없는 그룹에는 담당자를 비우고 보낼 수 없습니다(`EMPTY_GROUP`). 접수 전 미분류 장애는 서비스 관리자와 그 그룹의 접수 담당(`service.receive`)만 봅니다.

그룹을 비활성화하면 새 배정에서 빠지고 진행 건은 구성원이 끝까지 처리합니다. 삭제하면 진행 건을 같은 역할의 다른 그룹이 넘겨받고, 끝난 건을 재처리할 때도 넘겨받은 그룹이 맡습니다.

담당이 바뀌면 새 담당자의 알림함에 `WORK_ASSIGNED` 알림이 생깁니다. 담당자를 비우고 그룹으로 보내면 그 그룹의 활성 구성원 모두에게 갑니다. 네 프로세스에 똑같이 적용되며, 알림에는 번호, 제목, 바꾼 사람, 새 그룹과 담당자, 사유, 상세 화면 링크가 들어갑니다. 바꾼 본인에게는 보내지 않고, 담당자가 그대로이면(그룹만 바뀐 경우 포함) 보내지 않습니다. 접수하면서 다른 사람이나 그룹을 정할 때도 같습니다. 그룹 삭제에 따른 일괄 인계는 알림 대상이 아닙니다. 메일·메신저 발송은 알림 채널 설정을 따르며 공유 채널에는 번호와 링크만 나갑니다([ADR-069](adr/069-work-groups.md)).

## 대결(위임)

`/processes` 하단 "업무 위임 · 대결"(또는 `POST /api/v1/delegations`)에서 기간과 대리인을 등록합니다. 기간 동안 대리인은 위임자 담당 건을 목록 "담당 범위: 대결"에서 보고 담당자와 같은 처리를 할 수 있습니다. 처리 이력에는 `[대결: 원 담당자 X]`, 배정·이관 기록에는 대결 대상이 남습니다.

## 단계별 액션 ([ADR-063](adr/063-stage-actions.md), 2026-12-22)

담당자 이관은 버튼을 바로 표시합니다. 프로세스 이관·전파·작업지시는 "여부(Y/N)" 라디오에서 Y를 고르면 버튼이 나오고, 버튼을 누르면 확인/취소 대화상자가 열립니다. 노출 단계, 라디오 사용, 기본값, 필수 여부, 실행 역할은 워크플로우 관리의 "표준 워크플로우 · 단계별 액션"에서 정하며, 화면에 없는 단계에서는 API도 거부합니다. 제품 기본값은 다음과 같습니다.

| 액션 | 장애 | 서비스요청 | 문제 | 변경 | 역할 |
|---|---|---|---|---|---|
| 담당자 이관 | 처리·대기 | 처리 | 원인 분석·해결 | 변경계획·처리·사후검토 | 담당자·그룹 매니저 |
| 장애 이관 | - | 접수(승인됨)·처리 중 | - | - | 담당자·그룹 매니저 |
| 변경 이관 | 처리·대기 | 처리 중 | 원인 분석·해결 | - | 담당자·그룹 매니저 |
| 문제 이관 | 처리·대기 | - | - | - | 담당자·그룹 매니저 |
| 장애 전파 | 접수·처리 | - | - | - | 담당자·그룹 매니저·그룹 구성원 |
| 작업 지시 | - | - | - | 변경계획~처리 | 담당자·그룹 매니저·그룹 구성원 |
| 지식 검색 | 접수·처리·대기 | 접수(승인됨)·처리 중 | 접수~해결 | - | 담당자·그룹 매니저 |
| 지식 등록 | 종료 | 완료·종료 | 종료 | - | 담당자 |

지식 검색에서 고른 문서는 "연결된 지식"에 조회용으로 표시되고, 지식 등록은 초안 문서를 만들어 연결합니다.

## 프로세스 이관

아래 "원 건 단계"는 기본값이며 워크플로우에서 바꿀 수 있습니다.

| 경로 | 원 건 단계 | 입력 | 이관 건 | 원 건 |
|---|---|---|---|---|
| 서비스요청 → 장애 | 접수(승인됨)·처리 중 | 영향도·긴급도, 처리 작업그룹(비우면 접수 그룹), 사유 | 요청자 기준 장애, 우선순위 자동, CI·자산 복사 | 장애 해결 후 처리 완료 가능, 해결 내용 자동 기록 |
| 서비스요청 → 변경 | 처리 중 | 변경 유형(일반·긴급·단순), 처리 작업그룹, 사유 | 변경 초안, 입력값·CI 복사 | 변경 종료 후 처리 완료 가능, 결과·작업 시각 자동 기록 |
| 장애 → 변경 | 처리 중·대기 | 변경 유형, 작업그룹, 사유 | 변경 초안, CI 복사 | 이관과 별개로 해결·종료 |
| 장애 → 문제 | 처리 중·대기·해결 | 작업그룹, 사유 | 문제(장애 우선순위), 장애 연결 | 같음 |
| 문제 → 변경 | 분석·알려진 오류 | 변경 유형, 작업그룹, 사유 | 원인 문제가 지정된 변경, 연결 장애의 CI 복사 | 기존 해결 게이트(성공 종료 변경 필요) 적용 |

양쪽 상세 화면의 "이관 기록"에서 상대 건 번호와 진행 상태를 보고 이동합니다.

## 지식관리 · 장애 전파 (ADR-020)

[ADR-020](adr/020-knowledge-and-incident-broadcast.md) 참고. 화면 `/knowledge`, API `GET/POST /api/v1/knowledge`(q·kind·status), `GET /api/v1/knowledge/<id>`, `POST /api/v1/knowledge/<id>/update·actions`(PUBLISH·REVISE·RETIRE), `GET/POST /api/v1/incidents/<id>/broadcasts`(message·group_ids·person_ids). 장애 `transitions`(RESOLVE)와 문제 `actions`(KNOWN_ERROR·RESOLVE)는 `register_knowledge: true`를 받습니다.

### 검토 · 개정 · 공개 그룹 · 유효 기간 · 평가 (2026-12-25, [ADR-070](adr/070-standard-process.md) 결정 39~42)

표준 워크플로우 `ITSM_KNOWLEDGE`의 단계 설정으로 켭니다. 규칙은 `desk/knowledge_rules.py`, 시험은 `desk/test_resource_knowledge_standard.py`입니다.

| 설정 | 단계 | 기본값 | 표준 패키지 |
|---|---|---|---|
| 증상(`kb_symptom`) | 작성 | 선택 | 작성을 마칠 때 필수 |
| 검토(`kb_review`) | 검토 | 사용 안 함. 관리자가 바로 게시 | 전체 공개는 필수, 나머지는 작성자가 선택 |
| 공개 뒤 수정(`kb_revision`) | 공개 | 게시를 내리고 초안으로 | 이전 판을 보여 주고 개정본을 따로 작성 |
| 유효 기간(`valid_months`) | 공개 | 0(확인하지 않음), 최대 36개월 | 12개월 |
| 평가와 조회 수(`kb_rating`) | 공개 | 사용 안 함 | 사용 |

- 동작은 SUBMIT(검토 요청), APPROVE(공개 승인), REJECT(승인 반려, 사유 필수), PUBLISH(게시), REVISE(개정), CONFIRM(유효 확인), RETIRE(폐기, 사유 필수)입니다. 검토자는 작성자와 마지막 수정자가 아닌 서비스·변경 관리자이고, 검토할 지식은 결재함에 나타납니다.
- 공개 범위는 내부용, 지정한 작업그룹만(`GROUP`, `group_ids` 1~10개), 전체 공개입니다.
- 개정본은 `<번호>-R<판>`이고 승인하면 원래 번호가 새 판이 됩니다. 이전 판은 목록과 검색에서 빠지고 지식 상세의 "판 이력"에서 엽니다.
- 유효 기간은 예약 작업 `KNOWLEDGE_EXPIRY`가 확인합니다. `POST /api/v1/knowledge/<id>/ratings {helpful: "Y"|"N"}`로 평가합니다.

## 결정 테이블 (ADR-036)

우선순위, 자동 할당, 프로세스 이관 허용은 결정 테이블로도 정할 수 있습니다. 같은 객체·용도에 사용 중인 테이블이 있으면 위의 고정 규칙보다 먼저 적용됩니다. 할당은 FIXED, ROUND_ROBIN, LEAST_LOADED 방식을 지원합니다. API: `GET/POST /api/v1/decision-tables`, `GET/PATCH /api/v1/decision-tables/<id>`, `POST /api/v1/decision-tables/import`, `GET /api/v1/decision-tables/<id>/simulate?record=<번호|UUID>`. 상세는 [ADR-036](adr/036-decision-tables.md).

## API

| 메서드·경로 | 명령 |
|---|---|
| `POST /api/v1/itsm/<incidents|requests|problems|changes>/<id>/assign` | `itsm_assign` `{group_id, assignee_id?, reason?, expected_version}` |
| `POST /api/v1/itsm/<incidents|requests|problems>/<id>/transfer` | `itsm_transfer` `{to, title?, group_id?, change_type?, impact?, urgency?, reason, expected_version}` |
| `POST /api/v1/itsm/<incidents|requests|problems|changes>/<id>/decisions` | `itsm_decide` 단계별 액션 여부(Y/N) 기록 |
| `POST /api/v1/itsm/<incidents|requests|problems>/<id>/knowledge·knowledge-links` | `kb_register`·`kb_link` |

세션·CSRF·`Idempotency-Key`·`expected_version` 규칙은 다른 명령과 같습니다. 오류 코드: `DECISION_IS_NO`, `ACTION_REQUIRED`, `FORBIDDEN`, `INVALID_ASSIGNEE`, `INVALID_GROUP`, `EMPTY_GROUP`, `ASSIGN_MODE`, `NO_CHANGE`, `INVALID_TRANSFER`, `INVALID_STATE`, `WORKFLOW_MANAGED`, `TRANSFER_OPEN`(서비스요청 처리 완료 시).

## 검증

`desk/test_reassignment_notice.py` 6개: 네 프로세스의 이관 알림과 사유·링크, 그룹 작업함 이관 시 구성원 알림, 본인 제외, 담당이 그대로일 때 미발송, 거부된 이관의 미발송, 문제 접수 시 알림, 알림함 표시.

`desk/test_itsm_flow.py` 11개: 그룹 큐·접수·이관 사유·이력, 서비스요청·문제·변경 배정, 담당 범위 필터, 대결 조회·처리·기록·종료, 대결자의 재배정 기록, 서비스요청→변경(처리 완료 차단·결과 기록), 서비스요청→장애, 장애→변경·문제와 문제→변경, 이관 규칙(단계·경로·사유·권한·버전), 화면 명령·양방향 이관 기록·요청자 표시 범위, API 경로.
