# ERD 다시 만들기

「통합 ITSM ERD」(3HS-STU_ED504-A1)를 만드는 스크립트다. 그림의 테이블, 컬럼, FK는 빈 PostgreSQL에 마이그레이션을 적용한 뒤 DB 카탈로그에서 읽는다. 업무 데이터는 읽지 않는다.

| 파일 | 하는 일 |
|---|---|
| `extract.py` | DB 카탈로그를 JSON으로 쓴다 |
| `model.py` | JSON에 `data_glossary.py`의 영역과 한글 이름을 붙인다. 이름이 없는 테이블이나 컬럼이 있으면 멈춘다 |
| `overview.py`, `png.js` | 전체 관계도 1장. 상자 위치는 손으로 정했으므로 영역 사이에 새 FK가 생기면 선을 더한다 |
| `groups.py` | 상세 ERD의 묶음, 그림마다의 설명, 논리 참조 목록. 손으로 관리한다 |
| `detail.py` | 상세 ERD. 모든 테이블이 한 번씩 들어가지 않으면 멈춘다 |
| `install_packages.py` | 시험용 DB에 표준 패키지를 설치하고 구성 적용을 실행한다(설치마다 달라지는 구조 확인) |
| `build_doc.py` | 회사 표준 양식의 Word 문서 |

## 준비

- PostgreSQL, Graphviz(`dot`), Node와 Playwright, LibreOffice, 함초롬바탕 글꼴
- Python: `requirements.txt`와 `python-docx`, `pillow`, `lxml`
- 회사 양식 `t.docx`와 `conv.py`, `meta.py`, `nums.py`, `run.py`는 공개 저장소에 두지 않는다. 프로젝트 공유 폴더 `document-template/`에서 `/tmp/w/`로 복사한다.

## 순서

```bash
mkdir -p /tmp/erd/out && cd docs/deliverables/erd
# 1. 빈 DB studio에 마이그레이션(DATABASE_URL 지정 후 python manage.py migrate)
python extract.py "host=127.0.0.1 port=5432 user=<사용자> dbname=studio" /tmp/erd/schema.json
# 2. 한글 이름
DEBUG=1 python ../export_metadata.py /tmp/erd/meta.json --commit <커밋 SHA 40자리> --as-of <YYYY-MM-DD>
# 3. 그림
python overview.py && node png.js 3 /tmp/erd/out/00_전체관계도.svg
python detail.py
# 4. 설치별 구조: 다른 DB에 migrate, setup_demo 뒤
python install_packages.py
python extract.py "host=127.0.0.1 port=5432 user=<사용자> dbname=demo" /tmp/erd/demo.json
# 5. 문서
ERD_DEMO=/tmp/erd/demo.json python build_doc.py <버전> <YYYY-MM-DD> <커밋> "<폴더>/통합 ITSM ERD_v<버전>.docx" "<변경 내용>"
```

## 새 판을 만들 때 고칠 것

1. `build_doc.py`의 `PAST`에 앞 판의 변경 이력을 더한다. 마이그레이션 번호, 트리거 수(`ERD_TRIG`), "대조 결과"의 표는 손으로 쓴 글이므로 다시 확인한다.
2. 트리거 수는 `select count(*) from pg_trigger where not tgisinternal`로 센다.
3. 테이블이 늘면 `groups.py`의 `G`에 넣고, 새 논리 참조는 소스와 CHECK 제약에서 확인한 뒤 `A`, `B`, `C`에 더한다.
4. 문서를 드라이브에 올리고 [document-numbers.md](../../document-numbers.md)의 링크를 바꾼다.
