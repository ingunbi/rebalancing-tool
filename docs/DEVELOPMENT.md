# 개발자 가이드

## 에이전트와 시작하기

저장소를 에이전트에서 열고 다음과 같이 지시할 수 있습니다.

> AGENTS.md와 docs/USER_GUIDE.md를 읽고, 새 가상 환경에 설치해 줘. 한국투자증권 키 없이 데모 계획을 계산하고 웹 데모가 실행되는지 확인해 줘. 그다음 모의투자용 키를 발급받는 위치와 로컬 .env에 입력할 변수 이름을 안내해 줘. 키와 계좌번호는 내가 직접 파일에 입력할게.

호출마다 새 셸을 쓰는 에이전트에서는 가상 환경 활성화가 유지되지 않을 수 있습니다. 저장소 루트에서 다음처럼 가상 환경의 실행 파일을 직접 사용합니다.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/rebalance --targets targets.example.yaml plan --demo
.venv/bin/rebalance --targets targets.example.yaml ui --demo --no-browser
```

터미널에 표시된 로컬 URL을 열어 홈의 가상 총자산과 미국주식 계획이 보이는지 확인합니다. 에이전트가 원격 호스트에서 실행되고 로컬 URL을 열 수 없다면 CLI 데모 결과를 확인하고 사용자에게 [공개 브라우저 데모](https://ingunbi.github.io/rebalancing-tool/demo.html)를 안내합니다. Windows 명령은 [설치 안내](USER_GUIDE.md#내-컴퓨터에-설치)를 참고하세요.

데모가 통과하면 사용자가 KIS Developers에서 모의투자용 키를 발급받아 `.env`에 직접 저장합니다. 그전에는 [API 연결 안내](USER_GUIDE.md#한국투자증권-api-연결)까지 진행할 수 있습니다. 실발급 키를 사용해 처음 확인하는 명령은 모의 환경에서 잔고·시세 조회와 계획 계산을 하는 `plan --no-sell`입니다.

## 소스 지도

| 경로 | 역할 |
| --- | --- |
| `src/kis_rebalancer/rebalance.py`, `irp_plan.py` | 목표 비중으로 수량과 예상 거래 계산 |
| `broker.py`, `demo.py` | 브로커 인터페이스와 가상 계좌 |
| `kis_client.py`, `kis.py` | KIS 인증과 미국주식 연동 |
| `domestic.py`, `domestic_quotes.py`, `kr_orders.py` | 원화 계좌 잔고, 시세, 주문과 후속 상태 |
| `web.py`, `web_auth.py` | 로컬 HTTP 서버, 라우트, 세션과 CSRF 검증 |
| `account_dispatch.py`, `account_profiles.py` | 계좌별 요청 분리, 연결 전 계좌 삭제, 연결 해제 기록 |
| `src/kis_rebalancer/static/` | HTML, CSS, JavaScript 화면 |
| `demo-site/` | Pyodide와 Web Worker로 실행하는 공개 데모와 GitHub Pages 빌더 |
| `tests/` | API 응답·계산·화면 상태 회귀 테스트 |

거래소나 브로커를 추가할 경우 가격·체결·주문가능수량 등 증권사별 차이를 어댑터에 두고, 기존 계획 계산에 넘기는 금액은 `Decimal`을 사용합니다. 모의 객체로 조회·부분 체결·타임아웃·중복 요청 상황을 먼저 검증하세요.

## 테스트와 페이지 빌드

Python 3.10 이상, 프런트엔드 회귀 테스트와 선택적 프록시 테스트에는 Node.js가 필요합니다.

```sh
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
node --test deploy/domain-proxy/worker.test.mjs
```

소개 페이지와 공개 데모를 미리 보려면 인터넷에 연결된 상태에서 빌드합니다.

```sh
python demo-site/build.py --site dist/pages
python -m http.server --bind 127.0.0.1 --directory dist/pages 8000
```

빌더는 다운로드한 고정 버전 런타임의 체크섬을 확인합니다. Pages는 `gh-pages` 브랜치 루트의 정적 산출물을 게시합니다. 포크에서 게시하려면 소개 페이지의 저장소 링크를 포크 주소로 맞추고 이 브랜치를 Pages의 게시 소스로 설정하세요. [GitHub Pages 게시 소스 안내](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)

공개 데모의 Worker는 네트워크 브로커 요청을 막고 가상 계좌만 사용합니다. 계좌 연결이 필요한 서버는 각 사용자의 컴퓨터에서 별도로 실행됩니다.

### 실제 브라우저 테스트

[Demo browser tests 워크플로](../.github/workflows/demo-browser.yml)는 `main`으로 푸시하거나 PR을 열면 공개 데모를 빌드하고 실제 로컬 앱을 설치해 Chromium에서 검사합니다. 등록 계좌가 없는 최초 실행과 같은 유형의 여러 계좌 추가·복원, 목표 종목·비중 편집, 금액 표시, 비교 옵션 저장, 연결 전 계좌 삭제 및 연결 해제를 확인합니다. 미체결 주문 바로가기의 재조회와 본문 이동 후 목록 유지도 확인합니다.

로컬에서 동일한 테스트를 실행하려면 저장소 루트에서 다음 명령을 실행합니다.

```sh
python3 demo-site/build.py --site dist/pages
npm ci --prefix demo-site/e2e
npm --prefix demo-site/e2e exec -- playwright install --only-shell chromium
npm --prefix demo-site/e2e test
```

테스트가 루프백에 데모와 별도의 임시 계좌 설정으로 로컬 서버를 띄웁니다. 로컬 앱은 앞서 설치한 환경의 Python 실행 파일을 사용합니다. 필요하면 `REBALANCE_TEST_PYTHON` 환경 변수로 실행 파일을 지정합니다. Linux에서 Chromium 시스템 패키지가 필요한 경우 설치 명령에 `--with-deps`를 추가합니다. 실행에 실패하면 스크린샷과 추적 파일을 `demo-site/e2e/test-results/`에서 확인할 수 있으며 GitHub Actions에서도 실패한 실행에 첨부됩니다.

## 직접 운영

### 내 컴퓨터에서 비밀번호 로그인

저장소 루트에서 웹 비밀번호를 만든 뒤 로그인 보호를 켜고 서버를 실행합니다. `.web-auth.json`은 `targets.yaml`과 같은 디렉터리에 둡니다. 직접 등록한 계좌나 기존 `.env` 연결이 없는 신규 사용자는 로그인 후 홈의 **+ 계좌 추가**에서 시작합니다. 이미 웹 비밀번호를 설정했다면 서버 시작 명령만 실행합니다.

**macOS·Linux**

```sh
test -f targets.yaml || cp targets.example.yaml targets.yaml
.venv/bin/python -c 'from getpass import getpass; from kis_rebalancer.web_auth import save_password; save_password(".web-auth.json", getpass("웹 비밀번호: "))'
.venv/bin/rebalance --env-file .env --targets targets.yaml ui --port 8765 --require-password
```

**Windows PowerShell**

```powershell
if (!(Test-Path targets.yaml)) { Copy-Item targets.example.yaml targets.yaml }
.\.venv\Scripts\python.exe -c "from getpass import getpass; from kis_rebalancer.web_auth import save_password; save_password('.web-auth.json', getpass('웹 비밀번호: '))"
.\.venv\Scripts\rebalance.exe --env-file .env --targets targets.yaml ui --port 8765 --require-password
```

### 다른 기기에서 접속

사용자 소유의 HTTPS 프록시에서 `127.0.0.1:8765`로 연결합니다. 아래 예시의 `balance.example.com`을 설정한 공개 주소로 바꾼 뒤 실행합니다.

```sh
.venv/bin/rebalance --env-file .env --targets targets.yaml ui --port 8765 --no-browser --require-password --public-origin https://balance.example.com
```

호스트와 Origin 검사를 유지하세요. TLS 프록시 앞에 별개의 커스텀 도메인이 필요하면 [Cloudflare Worker 예제](../deploy/domain-proxy/README.md)를 참고하세요. 로그, 비밀번호 해시, 계좌 설정과 브로커 토큰은 서버 로컬 파일로 보관합니다. 서버 재시작 시 웹 로그인 세션은 만료됩니다.
