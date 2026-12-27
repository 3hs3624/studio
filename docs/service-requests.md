# 서비스 카탈로그·요청·승인 구현 명세

기준일: 2026-11-04. ITSM-01/04/05 및 PLT-03/04의 일부 구현입니다. 범용 워크플로 엔진·IBM 전체 기능 동등성을 의미하지 않습니다.

## 사용자 업무

1. 서비스 관리자가 /work/catalog에서 서비스 코드·설명·처리 그룹·승인 기준·신청 양식을 게시합니다.
2. 직원은 /catalog에서 본인에게 공개된 최신 서비스를 선택해 신청합니다.
3. 승인 단계는 워크플로우에서 사용 안 함·선택·필수로 정하고, 선택이면 서비스 항목의 승인 설정을 따릅니다([ADR-064](adr/064-process-stages.md)). 승인 필요 서비스는 지정 승인자 1명에게 배정되고 /approvals와 알림함에 표시됩니다. 승인 생략 서비스는 바로 처리 대기로 접수됩니다.
4. 승인 후 처리 그룹에서 [접수]로 담당자를 정하고 [처리완료]에 처리 내용을 기록합니다.
5. 요청자가 만족도를 남기고 [만족도조사완료]를 누르면 종료됩니다. 해결되지 않았으면 [재처리 요청]을 합니다. 7일(워크플로우 설정) 동안 응답이 없으면 자동 종료되고, 종료 2일 전에 요청자에게 알립니다. 서비스 관리자는 사유를 남기고 [응답 없이 종료]할 수 있습니다.

신청자는 요청승인·접수 단계와 반려된 동안 사유를 입력하고 취소할 수 있습니다. 처리 중에는 담당자나 서비스 관리자가 취소합니다. 취소 건은 최신 양식으로 새 요청을 만들며 이전 요청 ID를 연결합니다.

승인 반려와 접수 반려는 요청을 끝내지 않고 등록 단계로 돌려보냅니다([ADR-070](adr/070-standard-process.md)). 신청자가 내용을 고쳐 [다시 등록]하면 같은 번호로 승인부터 다시 시작하고 반려 횟수가 표시됩니다. 이관으로 들어온 요청은 접수 반려할 수 없습니다. 처리 중에는 사유와 재개 예정일을 정해 [보류]할 수 있습니다.

담당자와 서비스 관리자는 전화·메일로 받은 요청을 다른 사람의 이름으로 대리 등록할 수 있습니다. 승인·확인·만족도의 기준은 요청자이고, 등록자는 따로 남습니다.

한 요청을 여러 작업으로 나누려면 표준 워크플로우의 처리 단계에서 "작업 지시"를 켭니다([ADR-070](adr/070-standard-process.md) 결정 29~32). 열린 작업지시가 있으면 처리완료를 막고, 요청자에게는 보이지 않습니다. 서비스 항목을 연결한 작업 묶음은 접수할 때 자동으로 추가됩니다. 상세는 [변경 관리의 작업지시](change-management.md)에 있습니다.

서비스 항목을 게시할 때 "자산 처리"를 지급이나 반납으로 정하면 접수할 때 자산 관리자에게 알리고, 요청에 연결된 자산 처리가 끝나야 처리완료할 수 있습니다.

계정 발급을 외부 시스템에서 자동 실행하지는 않습니다. 자산 지급·반납은 [자산 수명주기](assets.md)에서 요청과 연결해 기록할 수 있으며 물리적 인수인계는 담당자가 수행합니다.

## 카탈로그와 신청 양식

- CatalogItem의 코드는 조직 내 고유하며 게시 이력은 CatalogVersion으로 보존합니다. 게시 요청의 expected_version은 신규 0, 기존 코드는 현재 최고 버전입니다. 동시 게시·오래된 게시 화면은 충돌로 반환합니다.
- 각 버전에는 처리 그룹, 승인 필요 여부, 지정 승인자, 조직 전체/특정 그룹 공개, 신규 신청 허용 여부, 입력 항목을 보존합니다. 신청 중단은 같은 코드의 새 버전을 available=false로 게시합니다.
- 공개 범위의 그룹 소속은 AGENT 역할과 무관합니다. 조직 내 일반 직원도 지정 그룹에 소속되면 해당 서비스를 신청할 수 있습니다.
- 최신 버전만 신규 신청에 사용하며 과거 버전 제출은 409로 거부합니다. 공개 범위가 없거나 신청 중단 상태이면 404입니다. 이전에 접수한 본인 요청은 이후 공개 범위가 바뀌어도 조회할 수 있습니다.
- 필드는 최대 20개이며 key(소문자 영문으로 시작하는 영문·숫자·밑줄, 최대 40자), label(100자), type, required와 선택지로 구성합니다. 종류는 text(2000자), textarea(4000자), integer(±10억), choice(최대 30개 선택지·각 100자), date(YYYY-MM-DD), boolean입니다.
- 서버에서 필수·자료형·선택지·알 수 없는 항목을 검증합니다. 정수에 boolean·실수는 허용하지 않으며 필수 boolean에는 false도 유효한 답입니다. 사용자 스크립트·임의 HTML·조건부 필드·파일 업로드는 없습니다.
- 접수된 ServiceRequest의 입력값·양식·승인 기준은 DB에서 수정/삭제를 차단합니다. 입력값만 반려된 동안 고칠 수 있으며 고치기 전 값은 반려 기록에 남습니다. 새 카탈로그 버전이 기존 요청을 변경하지 않습니다.

## 상태·권한

| 상태 | 다음 동작 | 권한·조건 |
|---|---|---|
| PENDING_APPROVAL | APPROVE→APPROVED 또는 REJECT→RETURNED | 접수 시 지정 승인자만, 반려 사유 필수 |
| PENDING_APPROVAL/APPROVED/RETURNED | CANCEL→CANCELLED | 신청자, 취소 사유 필수 |
| APPROVED | RETURN→RETURNED (접수 반려) | 접수할 수 있는 사람, 사유 필수. 이관으로 들어온 건은 거부 |
| RETURNED | RESUBMIT→PENDING_APPROVAL 또는 APPROVED | 신청자. `values`로 신청 값을 고칠 수 있음. 승인 항목이면 승인부터 다시 |
| APPROVED | START→IN_PROGRESS (담당자 확정) | 그룹의 활성 AGENT, 그룹 매니저, 서비스 관리자. `group_id`·`assignee_id`로 처리그룹과 담당자를 정함([배정 방식](itsm-process-handling.md)) |
| IN_PROGRESS | WAIT→PENDING, PENDING에서 RESUME→IN_PROGRESS | 담당자·서비스 관리자, `hold_reason`·`resume_on` 필수 |
| IN_PROGRESS/PENDING | CANCEL→CANCELLED | 담당자·서비스 관리자, 사유 필수 |
| IN_PROGRESS | FULFILL→FULFILLED | 배정된 본인 담당자 또는 서비스 관리자, 처리 내용 필수 |
| FULFILLED | CLOSE→CLOSED | 신청자, `satisfaction`(1~5) 필수, `comment` 선택 |
| FULFILLED | REOPEN→IN_PROGRESS | 신청자, 사유 필수 |
| FULFILLED | EXPIRE→CLOSED | 서비스 관리자, 사유 필수. 기간이 지나면 예약 작업이 자동 종료 |
| CANCELLED(이전 버전의 REJECTED 포함) | 새 요청으로 재신청 | 같은 서비스·본인 원본만, 원본 상태 유지 |

처리 담당자는 승인 완료 이후에만 요청을 조회·처리합니다. 서비스 관리자는 조직 내 감독 조회가 가능하지만 지정 승인자가 아니면 승인·반려할 수 없습니다. 조직 관리자 역할은 업무 조회·승인 권한을 자동으로 주지 않습니다. 지정 승인자는 본인에게 배정된 요청과 과거 결정을 조회할 수 있으나 별도 처리 권한 없이 내부 댓글을 볼 수 없습니다.

자기 승인 대상 신청은 접수부터 거부하며 결정 API에서도 재검증합니다. 승인자가 비활성이면 신규 접수를 거부합니다. 이미 대기 중인 승인자의 교체·대결·다단계 승인·인사 시스템의 직속 상사 자동 선택은 아직 없습니다. 이 경우 신청자가 취소하고 관리자가 새 버전을 게시한 뒤 재신청하는 절차가 필요합니다.

요청 처리 그룹은 접수된 카탈로그 버전에 고정합니다. 그룹 내 활성 AGENT에게 재배정할 수 있으며 그룹 간 이관은 아직 없습니다. 마지막 관리자·열린 배정 보호는 기존과 같고 종료·반려·취소는 열린 배정에서 제외합니다.

## 데이터·정합성

Ticket 공통 원장을 INCIDENT와 SERVICE_REQUEST로 구분하고 DB에서 유형별 허용 상태를 검증합니다. 장애 API는 INCIDENT만, 서비스 요청 API는 SERVICE_REQUEST만 조회·변경합니다. 두 유형의 상세 모델을 혼용하지 않습니다. 서비스 요청에는 아직 장애용 SLA 정책을 적용하지 않습니다.

CatalogItem·CatalogVersion·CatalogAudience·ServiceRequest·ApprovalDecision은 append-only입니다. RequestApproval은 대기·승인·반려·취소 상태를 가지며 ApprovalDecision은 승인할 때마다 한 줄씩 쌓입니다(다시 등록하면 새 결정). 모든 조직 참조는 DB 트리거로 검증합니다.

조직→사용자→티켓 순서의 기존 잠금과 row_version·멱등키를 재사용합니다. 결정·취소·처리·이력·감사·알림·outbox를 한 트랜잭션에 기록합니다. 같은 키 재시도는 중복 신청·결정을 만들지 않습니다. 서로 다른 키의 동시 승인/반려·승인/취소는 같은 버전에서 1건만 성공합니다. 재생 응답도 현재 조회·처리 권한을 검증합니다.

스키마 변경 시 SQLite 테이블 재생성으로 기존 트리거가 사라지지 않도록 마이그레이션 전후에 보호 트리거를 제거·재설치합니다. 기존 데이터가 있는 운영 DB의 역방향 변경은 복원 계획 없이 수행하지 마십시오. 특히 새 서비스 요청을 만든 후에는 이전 INCIDENT 전용 제약으로 단순 롤백할 수 없습니다.

## 알림

기존 알림함에 승인 요청, 승인 결과, 처리 대기, 처리 완료, 요청 취소를 추가했습니다. 승인 요청은 지정 승인자, 결정은 신청자, 처리 대기는 현재 처리 권한이 있는 그룹 담당자·서비스 관리자, 처리 완료는 신청자에게 전달합니다. 승인 대기 중 취소는 기존 승인자에게 전달합니다.

SLA 알림은 기존 alert 참조를 유지하고 서비스 요청 알림은 immutable AuditEvent를 참조합니다. (수신자, 이벤트)별로 중복 생성하지 않으며 현재 티켓 접근 범위를 다시 검사합니다. 알림 제목에는 신청 상세값을 포함하지 않습니다. 읽음 API·SLA 알림 경로는 유지합니다. 이메일·메신저 발송은 없습니다.

## API

기존 세션·CSRF·Idempotency-Key·오류 규약과 limit/cursor 페이지 규약을 따릅니다.

| 메서드·경로 | 입력·응답 |
|---|---|
| GET /api/v1/catalog/items | q,limit,cursor → 본인에게 공개된 최신 서비스 목록 |
| GET /api/v1/catalog/items/{item_id} | 최신 신청 양식 |
| GET/POST /api/v1/catalog/versions | 서비스 관리자만. POST: code,name,description,fulfillment_group_id,approval_required,approver_id(null 가능),public_to_org,audience_group_ids[],available,fields[],expected_version → 201 게시 버전 |
| GET/POST /api/v1/requests | GET scope=mine/queue,status,limit,cursor. POST catalog_version_id,values{},resubmission_of(선택) → 201 요청, Location |
| GET /api/v1/requests/{id} | 본인·지정 승인자·허용 처리 범위의 상세 |
| POST /api/v1/requests/{id}/decision | decision=APPROVE/REJECT,reason(반려 필수),expected_version |
| POST /api/v1/requests/{id}/assign | assignee_id,expected_version |
| POST /api/v1/requests/{id}/actions | action=START/FULFILL/CLOSE/REOPEN/EXPIRE/CANCEL,reason(처리완료·재처리·응답 없이 종료·취소 필수),assignee_id(START),satisfaction·comment(CLOSE),expected_version |
| GET/POST /api/v1/requests/{id}/comments | GET 공개 범위 필터, POST body,visibility,expected_version |
| GET /api/v1/approvals | 본인 승인 대기 목록 |

상세 응답은 fields/values와 카탈로그 버전, 승인 상태·사유, 이전 요청 ID, 허용 동작을 포함합니다. 서버 상태를 클라이언트에서 직접 지정할 수 없습니다. 서비스 요청 댓글도 공개/내부를 분리합니다.

## 실행·검증

새 setup_demo에는 manager 승인자를 사용하는 노트북 신청이 포함됩니다. 기존 DB는 마이그레이션 후 서비스 관리자로 카탈로그를 직접 게시하십시오. local SQLite 파일을 격리하려면 DEBUG=1에서 SQLITE_PATH를 지정할 수 있습니다.

자동 테스트는 공개 범위·자기 승인·지정 승인자·버전 보존·반려·재신청·취소·역할 분리·자료형 검증·내부 댓글·알림·원자적 롤백·DB 보호를 포함합니다. PostgreSQL 전용 테스트는 승인/반려 및 승인/취소의 실제 동시 처리를 검증합니다.

Chromium에서는 항목 빌더로 카탈로그 게시→직원 신청→반려→입력값을 보존한 새 요청→승인→접수→처리완료→요청자 만족도 조사·종료, 내부 댓글 격리·알림 링크·모바일 화면을 확인했습니다.

후속 범위: 다단계·조건부·대리 승인, 직속 상사 자동 배정, 신청 후 수정·재승인, SLA의 서비스 요청 적용, 파일, 자동 프로비저닝, 구매와의 연동입니다. 자산 지급·반납의 부분 연결은 자산 추가 명세를 따릅니다.

요청 항목의 분류·우선순위·목표 시간, 게시 승인, 본인 요청 처리 금지, 장애에서의 전환은 [서비스 요청·장애의 표준 규칙](request-incident-rules.md)을 따릅니다.

## 자체 흐름으로 진행하는 요청

업무 단계를 움직이지 않는 워크플로우(`staged`가 없는 워크플로우)를 연결한 서비스는 워크플로우가 스스로 진행합니다. 처리는 업무·결재 진행 화면에서 하고, 요청 화면은 다음을 함께 보입니다([ADR-083](adr/083-closing-gaps-screens-permissions.md) 결정 8).

| 워크플로우의 현재 업무 | 요청 상태 |
|---|---|
| 결재 | 승인 대기. 결재자는 요청 화면에서도 [승인]·[반려]를 할 수 있습니다 |
| 담당자 항목이 비어 있음 | 접수 |
| 담당자의 업무 | 처리 |
| 다른 사람의 업무가 끝난 뒤 신청자의 업무 | 요청자 확인 |
| 완료 | 종료. 만족도를 묻지 않은 흐름이면 요청자에게 [만족도 평가]가 나옵니다 |

새로 만드는 서비스는 업무 단계를 움직이는 워크플로우를 쓰거나 워크플로우를 비워 두십시오. 그러면 접수, 처리완료, 만족도조사완료 버튼과 기한 알림을 모두 쓸 수 있습니다.
