# 문서번호 대장

표준 양식 파일(Word, PowerPoint, Excel)의 문서번호를 정하는 기준과 현재 번호다. 회사의 표준 산출물 번호(테일러링 및 산출물 관리 도구 MTH-FRM-101 v0.93, 66종)를 따른다. 2026-12-25에 잠시 쓴 `STU-유형-일련번호` 방식은 취소했다.

## 부여 기준

- 형식: `3HS-STU_<산출물번호>`. `3HS-STU`는 Studio의 사업 코드다.
- 한 산출물번호에 문서가 여럿이면 뒤에 `-A1`, `-A2`를 붙인다.
- 번호는 판이 바뀌어도 그대로 둔다. 버전은 표지와 변경 이력에 적는다. 그래서 개발 문서 0.10판과 0.20판은 번호가 같다.
- 표준 목록에 맞는 번호가 없는 문서는 내용이 가장 가까운 번호에 `-A`를 붙이고 비고에 "가까운 번호"라고 적는다.
- 승인자는 비워 둔다.

## 번호 목록 (파일 32개)

| 문서번호 | 문서 | 표준 산출물 | 비고 |
|---|---|---|---|
| 3HS-STU_MP101 | [Studio 수행계획서 v0.3 (1인 + AI 에이전트).docx](https://drive.google.com/file/d/1xwe00PXWSZwBt6cTHLpd_2QhbfOxl67a/view) | 사업수행계획서 |  |
| 3HS-STU_MP101-A1 | [Studio 개발 계획서 v0.3.docx](https://drive.google.com/file/d/1A_M6vBwgsqapthDW36nOTtCDK8Dw6lGC/view) | 사업수행계획서 | 가까운 번호 |
| 3HS-STU_MC204 | [Studio 리스크 관리대장.docx](https://drive.google.com/file/d/1TuDxPusoKLIpVSCu9NCi2xS6Qf3VMLEA/view) | 이슈·위험관리대장 |  |
| 3HS-STU_MC209 | [G1 운영 전환 체크리스트 v0.1.docx](https://drive.google.com/file/d/1OjmRhTI_-g1rfcZGYF8eywurwuhRcpcG/view) | 게이트 점검 결과서 |  |
| 3HS-STU_EA403-A1 | [Studio 기능 범위 정의서 v0.3.docx](https://drive.google.com/file/d/1rEOUmT0p_cNvtzx-UrF7lXBap2DtpPPv/view) | 요구사항정의서 |  |
| 3HS-STU_EA403-A2 | [통합 ITSM 기능명세서.docx](https://drive.google.com/file/d/1I8qT7Xlq1NBezGRi6Xv3M_oeW7cH_X0r/view) | 요구사항정의서 | 가까운 번호 |
| 3HS-STU_EA403-A3 | [표준프로세스_gap분석서_v9.5.xlsx](https://drive.google.com/file/d/1oc1zOoXk49Ha8pggXm__BFIRpe-169kq/view) | 요구사항정의서 | 가까운 번호 |
| 3HS-STU_EA407 | [통합 ITSM 코드정의서.xlsx](https://drive.google.com/file/d/1O4r8xXs9Cqij9yfIr5Sx19Vn6c5EHFPg/view) | 데이터표준정의서 |  |
| 3HS-STU_ED501 | [Studio 시스템 아키텍처 정의서_v1.1.docx](https://drive.google.com/file/d/1g-byhZDZKFpJsxUevNeb1GH-xmxB-BhM/view) | 시스템 아키텍처 정의서 | 저장소의 기술 문서는 [architecture.md](architecture.md) |
| 3HS-STU_ED501-A1 | [Studio ADR 모음 (ADR-001~122)_v2.8.docx](https://drive.google.com/file/d/1RRiNM9z6kLr55UW2_vCAxAw9cZb1yNjF/view) | 시스템 아키텍처 정의서 | 가까운 번호 |
| 3HS-STU_ED501-A2 | [Studio 개발 문서 v0.10.docx](https://drive.google.com/file/d/1lVaGtktGn_dJyzcXYFXWERqElHTfO6Y1/view) | 시스템 아키텍처 정의서 | 가까운 번호 |
| 3HS-STU_ED501-A2 | [Studio 개발 문서 v0.20.docx](https://drive.google.com/file/d/1u8LkkTuFQuLOPcnUzEC_Lfvo5FgllMUC/view) | 시스템 아키텍처 정의서 | 가까운 번호 |
| 3HS-STU_ED501-A3 | [Studio Docker AP·DB 서버 구성 계획 v1.0.docx](https://drive.google.com/file/d/1ZBW0Ilp56jDdU2_2EOPWCwCuQ6w_gxKW/view) | 시스템 아키텍처 정의서 | 가까운 번호 |
| 3HS-STU_ED502 | [통합 ITSM 화면설계서_v2.28.pptx](https://drive.google.com/file/d/1_Fu5YFkk_PGJY7RbgkXyC7jw4nCnGfhw/view) | 화면설계서 |  |
| 3HS-STU_ED503 | [PLT-02 명세.docx](https://drive.google.com/file/d/1x46ATIJCYqoN2rReQVd-YKGAh54JxUr1/view) | 권한정의서 |  |
| 3HS-STU_ED504 | [통합 ITSM 테이블정의서.xlsx](https://drive.google.com/file/d/1DsvecSI9TUshNVrMEOkml0GKlqT5_adT/view) | 테이블 정의서 |  |
| 3HS-STU_ED504-A1 | [통합 ITSM ERD_v1.0.docx](https://drive.google.com/file/d/15cMm1E4Ulwiptb0nakrwY4rVybTCb4Ky/view) | 테이블 정의서 | 가까운 번호. 만드는 방법 [erd](deliverables/erd/README.md) |
| 3HS-STU_ED505 | [PLT-07 명세.docx](https://drive.google.com/file/d/18wGC1YhUO8TGVNBOUIhQsUub3tidDXbY/view) | 인터페이스 정의서 |  |
| 3HS-STU_ED509 | [PLT-01 명세.docx](https://drive.google.com/file/d/12Nf3CsQ3KoRbJuMcprE_YJZN7sYrRNRZ/view) | 보안 설계서 |  |
| 3HS-STU_ED513-A1 | [PLT-03 명세.docx](https://drive.google.com/file/d/1MEiQDa-dwjyvRfEJYUDW0iE8Jlt5k1-n/view) | 처리규칙 정의서 |  |
| 3HS-STU_ED513-A2 | [PLT-04 명세.docx](https://drive.google.com/file/d/1ixWTdly_OK3vO7OUsWPPeuhXKlm5Gc0k/view) | 처리규칙 정의서 |  |
| 3HS-STU_ED513-A3 | [ITSM-01 명세.docx](https://drive.google.com/file/d/1rN5kwMBLIzsyBmeAUOP1xQ4OmmoIQa0S/view) | 처리규칙 정의서 |  |
| 3HS-STU_ED513-A4 | [ITSM-02 명세.docx](https://drive.google.com/file/d/1x8j9Fw8mKjbJxtjDa0cpMn6jt3IlTR_5/view) | 처리규칙 정의서 |  |
| 3HS-STU_ED513-A5 | [ITSM-06 명세.docx](https://drive.google.com/file/d/1DU9pnj0d41UEEOC2WYY4JrBTb0kI2QwS/view) | 처리규칙 정의서 |  |
| 3HS-STU_EI609 | [작업 기록 2026-11-17~18.docx](https://drive.google.com/file/d/1KzLyfvhH4Df7Xj3UZjpBeFJkNSrdr7x2/view) | 작업 인계 기록 |  |
| 3HS-STU_ET701 | [통합시험 시나리오.xlsx](https://drive.google.com/file/d/1Q1IaaHPjYAh-yzhHkm9TaAwe0e8x23bL/view) | 통합시험 시나리오 |  |
| 3HS-STU_ET702 | [ITSM-01 통합본 점검 결과.docx](https://drive.google.com/file/d/1U0YnsRlN9K5bTWHUnqE1xoia6mU7lqep/view) | 통합시험 결과서 |  |
| 3HS-STU_ES801-A1 | [Studio 사용자 매뉴얼.docx](https://drive.google.com/file/d/1AaGvneLD1VAMRFHbXEScSs2Y5q9Mtyi1/view) | 사용자·운영자 매뉴얼 |  |
| 3HS-STU_ES801-A2 | [Studio 운영자 매뉴얼.docx](https://drive.google.com/file/d/1TBCuDUk2vv7gCnFQ2PbexThVyeD8yJ6P/view) | 사용자·운영자 매뉴얼 |  |
| 3HS-STU_ES801-A3 | [Studio 프레임워크 개발 매뉴얼.docx](https://drive.google.com/file/d/1r7rL8GcpY01GR-J44bAsVdhn5PRthsl-/view) | 사용자·운영자 매뉴얼 |  |
| 3HS-STU_ES801-A4 | [Studio 설치 매뉴얼.docx](https://drive.google.com/file/d/18IjMhvQKKpvNNFEB7EgGV1rnSPRu1jj6/view) | 사용자·운영자 매뉴얼 |  |
| 3HS-STU_ES802 | [Studio ITSM 프로세스 사용자·운영 매뉴얼.docx](https://drive.google.com/file/d/1hbELEWTC6xTmNr-0em0J_am1NvgkOgwt/view) | 프로세스 매뉴얼 |  |
