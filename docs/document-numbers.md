# 문서번호 대장

표준 양식 파일(Word, PowerPoint, Excel)의 문서번호를 정하는 기준과 현재 부여한 번호다. 2026-12-25에 정했다. 회사 문서 기준의 `영역-유형-일련번호 3자리` 형식을 그대로 쓴다.

## 부여 기준

- 형식: `STU-<유형>-<일련번호 3자리>`. `STU`는 Studio 제품 문서를 뜻하는 영역 코드다. 회사 유형 코드 `STD`(기준서)와 겹치지 않게 정했다.
- 번호는 문서마다 하나이고 판이 바뀌어도 그대로 둔다. 버전은 번호에 넣지 않고 표지와 변경 이력에 적는다. 그래서 개발 문서 0.10판과 0.20판은 번호가 같다.
- 폐기한 문서의 번호는 다시 쓰지 않는다. 새 문서는 유형별로 다음 번호를 쓰고 이 표에 추가한다.
- 승인자는 비워 둔다.

| 유형 | 대상 | 비고 |
|---|---|---|
| PLN | 계획서 | 회사 유형 코드 |
| DSN | 범위 정의, 명세, 설계 | Studio에서 추가한 코드. 회사 기준에 해당 유형이 없다 |
| GDL | 매뉴얼, 가이드 | 회사 유형 코드 |
| FRM | 관리대장, 체크리스트 | 회사 유형 코드 |
| RPT | 작업 기록, 점검 결과 | 회사 유형 코드 |

DSN의 001~099는 제품 전체 문서, 101~199는 `PLT-nn` 명세, 201~299는 `ITSM-nn` 명세다. 명세는 끝 두 자리를 명세 번호와 맞춘다(`PLT-07`은 `STU-DSN-107`).

## 번호 목록 (파일 26개, 번호 25개)

| 문서번호 | 문서 |
|---|---|
| STU-PLN-001 | [Studio 수행계획서 v0.3 (1인 + AI 에이전트).docx](https://drive.google.com/file/d/1wVp4TASHdOoTkHxblWpx8mhB9L_3OkQC/view) |
| STU-PLN-002 | [Studio 개발 계획서 v0.3.docx](https://drive.google.com/file/d/1NFB5GIda9B2EL_g2_I994XpYq8Ct4lHu/view) |
| STU-DSN-001 | [Studio 기능 범위 정의서 v0.3.docx](https://drive.google.com/file/d/137fHoGTk1vl0mUE8gZBIXVIShEGknHI_/view) |
| STU-DSN-002 | [통합 ITSM 기능명세서.docx](https://drive.google.com/file/d/1SuBNuKo-JIPaZ0LZgUtEaX4CLM8I99Tw/view) |
| STU-DSN-003 | [통합 ITSM 화면설계서.pptx](https://drive.google.com/file/d/1T6THna7fh_jAeyzD-Rynd-rrtSmltmtd/view) |
| STU-DSN-004 | [통합 ITSM 테이블정의서.xlsx](https://drive.google.com/file/d/1enBSVyGb2-nOrecUCaKwndvq947-FWyT/view) |
| STU-DSN-005 | [통합 ITSM 코드정의서.xlsx](https://drive.google.com/file/d/1w24nFbq3L6ZBRS5xvQ3vmzhTKtlXdy9a/view) |
| STU-DSN-006 | [Studio ADR 모음 (ADR-001~005).docx](https://drive.google.com/file/d/19wiUpRyBsoFXauDYK7YdqrjR5-OE9HCp/view) |
| STU-DSN-007 | [Studio 개발 문서 v0.10.docx](https://drive.google.com/file/d/1yKn81dnb6BMK5E1pxIlC9pWkzxx4GuUN/view) |
| STU-DSN-007 | [Studio 개발 문서 v0.20.docx](https://drive.google.com/file/d/19V7ULLgfQ3DyUTYpaFTL9gd3YOmYXpqH/view) |
| STU-DSN-101 | [PLT-01 명세.docx](https://drive.google.com/file/d/1yhzMO-cpNy_Fint4Vzfd0pHSVU8Mn7xK/view) |
| STU-DSN-102 | [PLT-02 명세.docx](https://drive.google.com/file/d/1ah4HnPFiOlEUF8tb92Fhso1-_0XafoUy/view) |
| STU-DSN-103 | [PLT-03 명세.docx](https://drive.google.com/file/d/1MBOQgB3UXQA2MfCchmmFO9U1hO3g43G9/view) |
| STU-DSN-104 | [PLT-04 명세.docx](https://drive.google.com/file/d/1KXEaMuIBJxso_MyJeZG_-bhtpsSVFNnz/view) |
| STU-DSN-107 | [PLT-07 명세.docx](https://drive.google.com/file/d/1Ds216ZA1MfPqBp429LC_h_WXfp5udNgz/view) |
| STU-DSN-201 | [ITSM-01 명세.docx](https://drive.google.com/file/d/1LtPET4HGp9aL_xdZeqmfrFAozrw70jiI/view) |
| STU-DSN-202 | [ITSM-02 명세.docx](https://drive.google.com/file/d/1A4-icF8JIpWf9ubRALwKthlvhJCVBzx8/view) |
| STU-DSN-206 | [ITSM-06 명세.docx](https://drive.google.com/file/d/1RyftSdFQiWsx8R1Hb1i3EwE_zTDoZFMO/view) |
| STU-GDL-001 | [Studio ITSM 프로세스 사용자·운영 매뉴얼.docx](https://drive.google.com/file/d/1nw8ijdOEcqNYfNGN1VTuA2ywI4KUQVrw/view) |
| STU-GDL-002 | [Studio 프레임워크 개발 매뉴얼.docx](https://drive.google.com/file/d/1LAX9fhlivNOMbIEnC7P7mWRgRlLXljhF/view) |
| STU-GDL-003 | [Studio 사용자 매뉴얼 (최종 통합본 2026-11-18).docx](https://drive.google.com/file/d/1lCkrpM_W0ImLopkzf8YW9CEN_DBpaNZW/view) |
| STU-GDL-004 | [Studio 운영자 매뉴얼 (최종 통합본 2026-11-18).docx](https://drive.google.com/file/d/1WfpeRuJa9u6tRT6dYvWGQcLA0mMXYt6O/view) |
| STU-FRM-001 | [Studio 리스크 관리대장.docx](https://drive.google.com/file/d/1xJ__N7GqX3Cm8KfjRk2WoLIoLMQoYgff/view) |
| STU-FRM-002 | [G1 운영 전환 체크리스트 v0.1.docx](https://drive.google.com/file/d/1YefTUh-GiimRn3LiasLWwnqg8ktYyxkP/view) |
| STU-RPT-001 | [작업 기록 2026-11-17~18.docx](https://drive.google.com/file/d/1PgF4Rjqj4eXOba3a0B7QtVnDYGaLgKQv/view) |
| STU-RPT-002 | [ITSM-01 통합본 점검 결과.docx](https://drive.google.com/file/d/1K6M7iGk5jyVQWuJ6d4vffIoUEd79gNFG/view) |
