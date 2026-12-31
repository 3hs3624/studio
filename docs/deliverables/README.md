# 통합 ITSM 산출물

기준일: 2026-12-31 (KST). 기준 소스: 표준 프로세스 반영본, 마지막 마이그레이션 `0107_mobile_and_office_phone`.

현재 제품 기준이다. 2.1판에 그룹 관리와 접수 배정 방식([ADR-069](../adr/069-work-groups.md))을, 2.2판에 담당자 이관 알림을, 2.3판에 표준 프로세스([ADR-070](../adr/070-standard-process.md))를, 2.4판에 변경의 CAB 심의 여부 선택을 반영했다. 2.5판(화면설계서와 코드정의서는 2.4판)에는 표준 기준표 0.2의 정책 설정, 공통 절차, 단계 보완, 보관과 파기, 고객사 구분([ADR-071](../adr/071-operating-policies.md)~[ADR-079](../adr/079-customers-numbers.md))을 반영했다. 2.6판(화면설계서와 코드정의서는 2.5판)에는 모든 자료를 고객사로 나누는 구조([ADR-081](../adr/081-customer-on-every-record.md))와 순번 번호의 기본 적용([ADR-080](../adr/080-record-number-default.md))을 반영했다. 2.7판(화면설계서와 코드정의서는 2.6판)에는 표준과의 남은 차이([ADR-082](../adr/082-closing-gaps-change-release-slm.md), [ADR-083](../adr/083-closing-gaps-screens-permissions.md)), 업무별 결재선([ADR-084](../adr/084-approval-lines-per-process.md)), 설정 변경 승인([ADR-085](../adr/085-settings-changes-approved.md))을 반영했다. 회사 표준 양식의 Word, PowerPoint, Excel 파일이며 [내 드라이브 > Claude > Studio > 02_명세](https://drive.google.com/drive/folders/1spTIsQ-9fSoefm4kOoRsYW-1vnKnMgWL)에 있다. 2.8판은 기능명세서만 고쳤다. 실제 화면과 대조해 이관 경로, 배정 방식, 요청 취소 조건, 작업 실패 처리를 바로잡았고, 화면설계서·테이블정의서·코드정의서는 화면과 소스에 맞아 그대로 두었다. 2.9판도 기능명세서만 고쳤다. PostgreSQL 19 전환([ADR-086](../adr/086-postgresql-19-and-major-upgrade.md))과 AP·DB 분리 설치([ADR-087](../adr/087-lan-access-and-two-servers.md))를 비기능 요건에 반영했다. 화면설계서 2.7판은 운영 콘솔 화면 7개의 그림만 콘솔 메뉴가 보이는 화면으로 바꾸었고, 2.8판은 콘솔 홈의 옛 안내 문구 삭제를 그림에 반영했다. 기능명세서 2.10판에는 역할 배정 화면([ADR-088](../adr/088-role-assignment-at-scale.md)), 재인증 창([ADR-089](../adr/089-reauth-dialog.md)), 사람과 구성항목의 검색 선택([ADR-090](../adr/090-search-fields.md))을 반영했다. 화면설계서 2.9판은 같은 변경으로 화면 4개를 추가하고 12개를 새로 캡처했다. 기능명세서 2.11판과 화면설계서 2.10판에는 코드 작명 안내([ADR-091](../adr/091-code-naming-guide.md))를 반영했다. 코드 작명 안내 화면을 추가하고 코드를 입력하는 화면 20개를 새로 캡처했다. 기능명세서 2.12판, 화면설계서 2.11판, 테이블정의서 2.8판, 코드정의서 2.7판에는 운영 시작 전 확인([ADR-092](../adr/092-launch-checks.md))을 반영했다. 기능명세서 2.13판과 화면설계서 2.12판에는 확인할 설정을 두 묶음으로 나누고 확인 창으로 바꾼 것을 반영했다. 기능명세서 2.14판과 화면설계서 2.13판에는 등록·수정·확정을 보던 화면 위의 모달에서 처리하는 규칙([ADR-093](../adr/093-modal-editing.md))을 반영했다. 화면 전체를 다시 캡처했고 공통 화면 2개(COM-14, COM-15)를 더했다. 기능명세서 2.15판, 화면설계서 2.14판, 테이블정의서 2.9판, 코드정의서 2.8판에는 표준 기준표 0.5의 반영([ADR-094](../adr/094-settings-locks-codes-identity.md), [ADR-095](../adr/095-screen-rules.md))을 담았다. 통합 검색(COMMON-09)과 화면 5개(COM-16~18, SVC-07-2, CON-05-5)를 더했고 화면을 다시 캡처했다. 기능명세서 2.16판, 화면설계서 2.15판, 테이블정의서 2.10판에는 표준 기준표 0.6의 화면 배치([ADR-096](../adr/096-block-layout.md))와 통합 홈에서 뜨는 운영 시작 전 확인 창을 담았고 화면을 모두 다시 캡처했다. 업무마다 표준의 첫 단계와 단계별 현황 카드([ADR-098](../adr/098-stages-of-the-standard.md)), 맞춘 화면 이름([ADR-097](../adr/097-registration-names.md))도 담았다. 코드정의서 2.9판은 화면 이름에 맞춰 코드 14개의 이름을 바꿨다. 저장 값은 같다. 기능명세서 2.17판, 화면설계서 2.16판, 코드정의서 2.10판에는 다른 업무로 잇는 버튼 이름([ADR-099](../adr/099-names-of-the-follow-up-buttons.md))을 담았다. 기능명세서 2.18판, 화면설계서 2.17판, 테이블정의서 2.11판, 코드정의서 2.11판에는 표준 예외의 신청, 승인, 기한과 표준에서 벗어난 곳의 자동 확인([ADR-101](../adr/101-standard-exceptions.md))을 담았다. 기능 OPS-10과 화면 3개(CFG-33, CFG-33-1, CFG-34)를 더했다. 기능명세서 2.19판에는 화면 점검에서 고친 동작을, 2.20판에는 통합테스트 계정 전환([ADR-100](../adr/100-test-account-switch.md))을 담았다. 기능명세서 2.21판, 화면설계서 2.18판, 테이블정의서와 코드정의서 2.12판에는 운영 환경 선택([ADR-102](../adr/102-environment-choice.md))을, 기능명세서 2.22판과 화면설계서 2.19판에는 워크플로우 흐름도([ADR-103](../adr/103-workflow-diagram.md))를, 기능명세서 2.23판과 코드정의서 2.13판에는 `temp-`를 뺀 로그인 ID([ADR-104](../adr/104-names-of-the-first-accounts.md))를 담았다. 기능명세서 2.24판, 화면설계서 2.20판, 코드정의서 2.14판에는 표준 예외로만 끌 수 있는 정책 값, 진행 흐름도의 일시와 기한, 표준의 이름([ADR-106](../adr/106-exceptions-and-names-of-the-standard.md))을 담았다. 기능명세서 2.26판과 테이블정의서 2.13판에는 `admin`을 모든 역할과 작업 그룹에 자동 배정하는 것([ADR-107](../adr/107-admin-in-every-role-and-group.md))을 담았다. 기능명세서 2.32판과 화면설계서 2.22판에는 제목 아래 한 줄로 모은 버튼([ADR-108](../adr/108-one-row-of-buttons.md)), 이관 버튼의 이름과 권한([ADR-110](../adr/110-names-and-rules-of-transfers.md)), 모든 건의 댓글과 처리 이력([ADR-111](../adr/111-comments-and-history-on-every-record.md)), 통합 홈의 블록과 건수([ADR-112](../adr/112-hide-home-blocks-and-one-count.md)), 숨긴 버튼([ADR-113](../adr/113-notice-before-hiding-a-button.md)), 접은 왼쪽 메뉴([ADR-114](../adr/114-icons-on-the-folded-side-menu.md))를 담았고 화면 159개를 모두 다시 캡처했다. 테이블정의서 2.14판에는 댓글 테이블을 담았다. 기능명세서 2.33판, 테이블정의서 2.15판, 코드정의서 2.18판에는 단계마다 받는 것을 표준의 업무별 표에 맞춘 것([ADR-115](../adr/115-what-each-stage-takes.md))을 담았다. 화면설계서 2.23판은 같은 내용으로 화면을 모두 다시 캡처하고 문제 등록, 자산 입고 확인, 구성항목 등록 화면을 더했다. 기능명세서 2.35판에는 현황의 건수 현황([ADR-117](../adr/117-count-boards.md)), 날수 조건과 직접 만든 항목([ADR-118](../adr/118-day-conditions-and-own-counts.md)), 월간 보고서의 꺾은선을 담았다. 화면설계서 2.24판은 같은 내용으로 화면을 모두 다시 캡처하고 업무별 현황(건수 현황을 접은 상태와 편 상태), 건수 현황 설정, 목록 조건 만들기, 접은 왼쪽 메뉴를 더했다. 기능명세서 2.37판에는 왼쪽 메뉴의 숨기기와 보이기([ADR-119](../adr/119-hide-and-show-menus.md))를 담았다. 기능명세서 2.38판, 테이블정의서 2.16판, 코드정의서 2.19판에는 내 정보에서 정하는 대결과 프로세스별 대결자([ADR-120](../adr/120-stand-in-from-the-profile.md))를 담았다. 기능명세서 2.39판과 코드정의서 2.20판에는 CAB 대리자의 우선순위, 관리자의 대결 대신 등록, 볼 권한 안내([ADR-121](../adr/121-cab-deputy-first-and-delegation-for-others.md))를 담았다. 화면설계서 2.25판은 대결 설정과 프로세스별 지정, 사용자 관리의 대결 탭과 대결 등록 창, 부재 위임 정책, 부재 위원의 CAB 대리자 화면을 더하고 화면을 모두 다시 캡처했다. 화면설계서 2.26판은 휴대전화와 사무실 전화 분리([ADR-122](../adr/122-mobile-and-office-phone.md))에 맞춰 전화번호 수정, 사용자 등록과 정보 수정 창, 시스템 속성 수정 창을 더했다. 기능명세서 2.40판, 테이블정의서 2.17판, 코드정의서 2.21판에도 같은 내용을 담았다. 화면설계서 2.27판은 내 정보를 묶음별 두 열로 놓은 화면과 전화번호 수정 창을 다시 캡처했다. 화면설계서 2.28판과 기능명세서 2.41판은 그 창의 이름을 사용자 정보로 바꿨다.

| 문서 | 파일 | 내용 | 저장소의 원본 |
|---|---|---|---|
| 기능명세서 2.41 | [docx](https://drive.google.com/file/d/1I8qT7Xlq1NBezGRi6Xv3M_oeW7cH_X0r/view) | 기능 105개, 공통 규칙, 비기능 요건, 지원 범위 밖 항목, 1.0판 대비 변경 | [functional-spec.md](functional-spec.md) |
| 화면설계서 2.28 | [pptx](https://drive.google.com/file/d/1_Fu5YFkk_PGJY7RbgkXyC7jw4nCnGfhw/view) | 화면 185개의 배치, 구성, 처리 규칙과 항목. 465쪽 | [screen-list.md](screen-list.md) |
| 테이블정의서 2.17 | [xlsx](https://drive.google.com/file/d/1DsvecSI9TUshNVrMEOkml0GKlqT5_adT/view) | 테이블 254개, 필드 2,797개, 제약·인덱스 472개, JSON 구성 계약 | `export_metadata.py`, `data_glossary.py` |
| ERD 1.0 | [docx](https://drive.google.com/file/d/15cMm1E4Ulwiptb0nakrwY4rVybTCb4Ky/view) | 전체 관계도 1장, 영역별 상세 ERD 47장, 논리 참조, 설치마다 달라지는 구조, 테이블정의서와의 대조 | [erd](erd/README.md) |
| 코드정의서 2.21 | [xlsx](https://drive.google.com/file/d/1O4r8xXs9Cqij9yfIr5Sx19Vn6c5EHFPg/view) | 코드 그룹 173개, 코드 1,022개 | `export_metadata.py`, `data_glossary.py` |

## 확인 근거와 한계

- 테이블과 코드는 Django 모델과 소스에서 읽었다. 운영 DB를 직접 실사한 자료가 아니다. 자료형은 PostgreSQL 기준이다.
- 화면은 로컬 설치본에 예시 데이터를 넣고 역할별로 로그인해 캡처했다. 항목은 그때의 화면에서 읽었으므로 역할이나 처리 단계에 따라 나타나는 항목이 더 있을 수 있다.
- 고객사 시스템 연결과 실운영 환경은 확인하지 않았다.
- 문서번호는 [document-numbers.md](../document-numbers.md)를 따른다. 검토자와 승인자는 비어 있다.

## 다시 만들기

업무 자료나 비밀번호는 읽지 않는다. 커밋과 기준일은 확인한 값을 적는다.

```bash
DEBUG=1 python docs/deliverables/export_metadata.py /tmp/studio-metadata.json \
  --commit <커밋 SHA 40자리> --as-of <YYYY-MM-DD>
```

1. 모델이나 코드가 늘면 `data_glossary.py`에 한글 이름을 추가하고 위 명령을 실행한다. 이름이 빠지면 명령이 알려 준다.
2. 기능이 바뀌면 `functional-spec.md`를 고친다.
3. 화면이 바뀌면 `screen-list.md`를 고치고 `setup_demo`, `setup_sample_data`로 만든 로컬 DB에서 다시 캡처한다.
4. 표준 양식 파일에 내용을 채워 드라이브의 파일을 새 버전으로 바꾼다. 양식 파일은 공개 저장소에 올리지 않는다.

## 이전 판

1.0판(2026-11-16)은 [내 드라이브 > ChatGPT > Studio](https://drive.google.com/drive/folders/1EcLumP9y5m_ETDOO4duzDzKz_VJSaEfU)에 그대로 있다. [ui-details](ui-details/README.md)와 `export_ui_details.py`는 1.0판 화면 65개를 소스에서 정적으로 읽은 기록(main `55affa25`)이며 현재 화면과 다르다.
