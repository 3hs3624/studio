# 통합 ITSM 운영·사용 매뉴얼

2026-11-18 통합본 기준. 만족도 프로세스에 개발 분기·독립 검토 게시·서비스 기준값을 합친 최종 구성은 로컬 검증 완료, 운영 DB 초기 적재는 main 병합·배포 후 신규 초기 비밀번호를 Render 비밀 환경변수로 전달해 실행합니다.

- [프레임워크 개발 매뉴얼](framework-manual.md)(2026-12-24): 메타데이터 엔진, 폼 디자이너, 워크플로우, 담당자·프로세스 이관, 규칙, 연계, 구성 이관, 설치와 확장 방법.
- [운영자 매뉴얼](operator-manual.md): 접속, 구현 순서, 역할별 구성, 메뉴별 기능 및 활용 예, 개별 UI 항목 색인.
- [사용자 매뉴얼](user-manual.md): 등록부터 만족도·자동 종료까지, 역할별 처리, 모든 업무 메뉴 및 활용 예.
- [ITSM 프로세스 사용자·운영 매뉴얼](itsm-process-manual.md): 서비스요청·장애·문제·변경을 업무 순서(등록 → 접수 → 처리 → 종료)대로 설명하고 단계마다 담당자·버튼·다음 단계를 표로 정리. 적용 정책, 운영자 준비·관리 순서, 단계별 이관·변경유형·작업지시 대조표 포함(버전 2.0, 2026-12-25). 현재 단계형 프로세스(ADR-064) 기준이며, 아래 2026-11-18 통합본보다 우선합니다. [Word 문서](https://drive.google.com/file/d/1qvQJUFiPrUeD7A4ZzT5ESC8FwQd6pnJt/view)
- [구성·초기 적재 명세](../service-request-satisfaction.md).

## Google Drive의 Word 문서

- [프레임워크 개발 매뉴얼](https://drive.google.com/file/d/1wP9tXUj0kXp0wbilauYjQRUtYCNjpyPL/view) (`framework-manual.md`에서 변환, 2026-12-24)
- [운영자 매뉴얼 — 최종 통합본](https://drive.google.com/file/d/1aovhpGFswpLAN_IyjkhY44su_P_0CRBp/view)
- [사용자 매뉴얼 — 최종 통합본](https://drive.google.com/file/d/1aPNDrOig8774mAVsJwQ_BTZiYJORYPdH/view)

이 저장소의 operator-manual.md·user-manual.md에서 변환한 문서이며, 끝부분에 최종 구성의 화면 예시가 들어 있습니다. 이전에 만든 Google 문서(만족도 7단계판, 개발·운영판)는 이 통합본으로 대체됩니다. 비밀번호는 이 저장소에 포함하지 않습니다.

위 문서는 표준 Word 양식(A형)으로 만든 `.docx` 파일입니다. 표지, 문서 변경 이력, 목차, 머리글(사업명·문서명), 바닥글(쪽 번호·회사명)을 갖추고 장 번호는 로마 숫자, 글꼴은 함초롬바탕입니다. 2026-12-25에 내용 변경 없이 양식을 적용했으며, 이전 Google 문서는 제목에 `[이전본]`이 붙어 있습니다. 새 산출물도 표준 양식으로 만든 실제 파일(문서 `.docx`, 표 `.xlsx`, 발표 자료 `.pptx`)로 만들고 Google 형식으로 변환하지 않습니다.

## 검증

통합본(2026-11-18): 개발 분기·독립 검토 게시·단계별 예시·서비스 기준값을 합친 구성을 기존 운영 구조와 같은 로컬 PostgreSQL 16 DB에 업그레이드 적용해 확인했습니다(재실행 시 변경 없음). 서비스요청 초기 구성 테스트 9개를 통과했습니다.

이전 기록: 관련 회귀 68개 통과(환경 제외2), 전체 로컬325개 통과(환경 제외16). GitHub SQLite/PostgreSQL/Docker CI 통과. 6개 역할의 브라우저 로그인, 최초 비밀번호 변경, 승인→배정→조치→확인→만족도→자동 종료, 비할당자 입력 차단을 검증했습니다. 만족도1~5 범위 및 재조치 분기는 서버 테스트로 검증했습니다. 모바일390px 등록 화면 가로 넘침 없음.

코드 운영 배포: main 17940c142263beaf43d8cf2bdf0e564de30e8df6, Render dep-dbu8b8etlv9c73blllcg live 확인. 운영 DB 적재 마커와 신규 두 계정은 아직 없음을 확인했습니다. 초기 적재 전에는 기존 v1 템플릿이 계속 표시됩니다.
