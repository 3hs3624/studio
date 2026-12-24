# ADR-066 PC용 한 줄 Docker 설치와 환경 간 이관 보완

- 상태: 채택 (2026-12-24)
- 관련: [ADR-015 구성 패키지](015-configuration-packages.md), [ADR-016 워크플로·화면 이관](016-workflow-and-screens-in-packages.md), [실행 안내](../windows-docker.md)

## 배경

Docker 구성은 두 가지가 있었다. `deploy/compose.yaml`은 설정 생성 스크립트가 `os.getuid`를 써서 Windows에서 실행되지 않는다. `deploy/local_split`은 PC에 Python을 설치하고 로컬 인증서를 신뢰 저장소에 등록해야 한다. Git for Windows가 줄바꿈을 CRLF로 바꾸면 컨테이너 안에서 실행하는 셸 스크립트도 깨진다. 개발계 구성을 운영계로 옮기는 절차도 두 환경을 띄워 확인한 적이 없었다.

## 결정

1. **루트 `docker-compose.yml`.** `docker compose up -d --build --wait` 하나로 PostgreSQL 16과 앱(웹·워커)을 띄운다. `setup` 컨테이너가 비밀키와 DB 비밀번호를 처음 한 번 만들어 `private` 볼륨에 둔다. PC에는 비밀값 파일을 남기지 않는다. 계정은 `start.py accounts`로 본다.
2. **PC 안에서만 HTTP.** `STUDIO_LOCAL_HTTP=1`은 HTTPS 강제와 Secure 쿠키를 끈다. `ALLOWED_HOSTS`가 모두 루프백일 때만 시작하고 포트는 127.0.0.1에만 연다. 기본값은 이전처럼 HTTPS 전용이다.
3. **환경 분리는 프로젝트 이름으로.** `-p studio-dev`, `-p studio-prod`와 포트로 DB·비밀값이 분리된 환경을 만든다.
4. **LF 고정.** `.gitattributes`로 컨테이너가 읽는 파일의 줄바꿈을 LF로 고정한다.
5. **패키지 크기.** 패키지 가져오기·검토만 권한 확인 뒤 8MB까지 읽는다. 다른 요청의 64KB 제한은 그대로 둔다.
6. **기본 그룹 코드 고정.** 새 설치의 기본 그룹 코드는 `IT_SERVICE_DESK`다. 무작위 코드여서 `@group:` 참조가 다른 환경에서 항상 실패했다. 기존 설치의 코드는 바꾸지 않는다.

## 결과

- 기존 두 구성은 그대로 두며 용도가 다르다(서버 HTTPS, AP·DB 분리 검증).
- 서비스 카탈로그, SLA, 의사결정표·규칙, 역할·그룹은 패키지에 없다. 이관 대상 확대는 후속 결정이다.
- CI `Local AP DB Docker`의 `pc-stack` job이 새 설치, 로그인, 재생성 후 데이터 보존을 확인한다. Windows Docker Desktop 실기 확인은 미검증이다.
