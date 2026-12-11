# 사용자 매뉴얼

## 브라우저에서 먼저 체험

[공개 데모](https://ingunbi.github.io/rebalancing-tool/demo.html)를 열면 설치나 API 키 없이 가상 계좌를 사용할 수 있습니다. 첫 접속은 브라우저 실행 환경을 내려받는 데 시간이 걸릴 수 있습니다.

1. **홈**에서 총자산과 통화별 자산, 자산 추이, 계좌별 조회 상태를 확인합니다.
2. 계좌를 선택하고 **비중·현금 설정**에서 종목별 목표 비중과 사용할 현금을 수정합니다.
3. **이 설정으로 다시 비교**를 눌러 목표에 얼마나 가까워지는지 보고, 주문 계획의 수량을 확인합니다.
4. 주문 기능이 있는 데모 계좌에서는 가상 주문과 모의 체결을 체험할 수 있습니다. 화면 상단의 **데모 초기화**에서 잔고·거래만 초기화하거나 설정까지 초기화할 수 있습니다.

[데모 초기화 예시](screenshots/demo-reset.png)에서 초기화 범위를 확인할 수 있습니다. 공개 데모의 주문은 가상이며, 새로고침하면 가상 잔고와 거래 기록이 초기화됩니다. 브라우저 저장소가 허용된 경우 저장한 목표와 메뉴 순서는 같은 브라우저에서 다시 열어도 유지됩니다.

## 원하는 비중으로 비교

[29초 작동 영상](https://ingunbi.github.io/rebalancing-tool/#walkthrough)에서 비중을 바꾸고 주문 계획을 확인하는 과정을 볼 수 있습니다.

미국주식 데모의 기본 목표는 **SPYM 50%, IEF 25%, IAU 15%, 현금 10%**입니다. 아래 순서로 바꿔 보세요.

1. **미국주식 → 비중·현금 설정**을 엽니다.
2. SPYM에 `45`, IEF에 `30`, IAU에 `15`를 입력합니다. 종목 비중 합계가 90%이면 남은 10%가 현금 목표입니다.
3. **이 설정으로 다시 비교**를 눌러 종목별 현재·목표·거래 후 예상 비중과 주문 수량을 확인합니다. 다음에도 같은 설정을 쓰려면 **저장하고 다시 비교**를 누릅니다.

종목 비중은 0~100% 범위에서 45.25%처럼 소수점이 있는 값도 입력할 수 있습니다. 합계가 100%를 넘으면 비중을 낮춘 뒤 다시 비교합니다. **현금 사용 방식**에서 정한 비율이나 금액은 이번 계산에 넣을 현금의 범위이고, **현금 목표**는 거래 후 계획에 남겨 둘 비중입니다.

## 미국주식 목표 종목 추가·삭제

1. **미국주식 → 비중·현금 설정 → 추가 설정**에서 **+ 종목 추가**를 누르고 티커를 입력합니다. 공개 데모에서는 `QQQ`, `VOO`, `GLD`를 예시로 추가할 수 있습니다.
2. 추가한 종목의 비중은 위쪽 카드에서 입력하고, 제외할 종목은 **추가 설정**의 목록에서 삭제합니다. 기존 종목을 포함해 최소 1개, 최대 30개를 설정할 수 있습니다.
3. **이 설정으로 다시 비교**를 눌러 시세와 주문 계획을 확인한 뒤 **저장하고 다시 비교**를 누릅니다. 저장한 목록과 비중은 다시 열었을 때 불러옵니다.

삭제는 목표 목록에 적용됩니다. 보유한 종목의 처리 방식은 `targets.yaml`의 `settings.unmanaged` 설정을 따릅니다. 기본값 `ignore`에서는 계산 대상에서 제외되고, `sell`에서는 매도 계획에 포함될 수 있습니다. 웹에서 저장한 종목과 비중은 웹 설정에 적용됩니다. CLI의 목표 목록은 `targets.yaml`에서 수정합니다.

국내주식·연금저축·IRP·ISA는 각 계좌 화면의 **추가 설정 → 종목 추가**에서 6자리 종목코드를 입력할 수 있습니다.

## 내 컴퓨터에 설치

Python 3.10 이상과 Git을 준비합니다. 아래 명령을 저장소가 없는 폴더에서 시작합니다.

**macOS·Linux**

```sh
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
python3 --version
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/rebalance --targets targets.example.yaml ui --demo
```

**Windows PowerShell**

```powershell
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
py -3 --version
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\rebalance.exe --targets targets.example.yaml ui --demo
```

이후의 `.venv/bin/rebalance` 명령은 PowerShell에서 `.\.venv\Scripts\rebalance.exe`로 바꿔 실행합니다. 새 터미널에서도 저장소 폴더에서 같은 명령을 쓸 수 있습니다.

터미널에 **데모 계좌**가 표시되고, 브라우저 홈에서 가상 총자산이 조회되면 실행에 성공한 것입니다. 브라우저가 자동으로 열리지 않거나 원격 터미널에서 실행했다면, 로컬로 접속할 수 있는 환경에서 터미널에 표시된 주소를 엽니다. 같은 포트를 사용하는 경우 `ui --demo --port 8767`처럼 포트를 지정할 수 있습니다. 터미널의 Ctrl+C로 서버를 종료합니다.

에이전트나 브라우저가 없는 터미널에서는 `.venv/bin/rebalance --targets targets.example.yaml plan --demo`로 먼저 계획 계산을 확인할 수 있습니다. 웹 데모를 시작할 때는 `ui --demo --no-browser` 옵션을 쓰고, 앱이 출력한 주소를 확인합니다.

## 한국투자증권 API 연결

### 1. 사용할 환경의 키 발급

한국투자증권 계좌와 이용 ID를 연결하고, 한국투자증권 홈페이지나 앱에서 Open API 서비스를 신청한 뒤 App Key와 App Secret을 발급받습니다. 모의투자용 키와 실전투자용 키는 각각 발급받습니다. 아래 단계에서는 이 저장소의 `.env`에 키를 입력합니다. [KIS Developers 이용안내](https://apiportal.koreainvestment.com/about-howto) · [한국투자증권 공식 신청 절차](https://github.com/koreainvestment/open-trading-api#34-kis-open-api-신청-및-설정)

### 2. 내 컴퓨터에 설정

데모 서버를 종료하고 저장소 폴더에서 실행합니다. 각 파일은 없을 때 한 번만 복사합니다.

```sh
test -f .env || cp .env.example .env
chmod 600 .env
test -f targets.yaml || cp targets.example.yaml targets.yaml
```

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
if (!(Test-Path targets.yaml)) { Copy-Item targets.example.yaml targets.yaml }
```

텍스트 편집기로 **로컬 `.env`**를 열어 본인이 발급받은 값을 넣습니다.

```dotenv
KIS_ENV=mock
KIS_APP_KEY=
KIS_APP_SECRET=
KIS_ACCOUNT=
```

- 계좌번호는 증권사 화면에 표시된 **앞 8자리-상품코드 2자리** 형식으로 입력합니다.
- 첫 연결에서는 모의투자용 키와 모의 계좌번호를 사용하고 `KIS_ENV=mock`으로 둡니다. 사용자가 해당 환경의 키를 직접 입력하면 다음 단계로 넘어갈 수 있습니다.
- 해외와 국내에서 일반계좌 키를 공유하려면 아래 국내 전용 키·시크릿·계좌번호를 비워 둡니다. 전용 계좌를 사용할 때는 세 항목과 `KIS_DOMESTIC_ENV`를 채웁니다.
- 연금저축·IRP·ISA는 각 계좌의 **실전 환경**에 연결됩니다. `KIS_ENV=mock`으로 실행해도 이 계좌들이 따로 설정되어 있으면 실전 환경을 사용하므로, 첫 모의투자 확인에서는 해당 계좌 항목을 모두 비워 둡니다.

| 화면 | 설정 접두사 | 연결 및 사용 |
| --- | --- | --- |
| 미국주식 | `KIS_` | 모의·실전, 조회·비교·지정가 주문 |
| 국내주식 | `KIS_DOMESTIC_` | 일반계좌 상품코드 `01`, 조회·비교·주문 |
| 연금저축 | `KIS_PENSION_` | 상품코드 `22`, 조회·비교·주문 |
| 퇴직연금 IRP | `KIS_IRP_` | 상품코드 `29`, 조회·비교 |
| ISA | `KIS_ISA_` | 증권사 앱에 표시된 상품코드로 조회·비교, 상품코드 `01`에서 주문 |

`.env`, 토큰, 실제 계좌번호, 거래 내역은 로컬에 보관하세요. 에이전트 대화, 공개 이슈, 캡처 화면, 커밋에 넣지 않습니다.

### 3. 미국주식 목표 비중과 첫 조회

`targets.yaml`의 예시 종목·비중을 자신의 목표로 바꿉니다. YAML 비중은 0~1 사이의 값으로 입력하고 웹에서는 백분율로 입력합니다. `weight: 0.45`는 웹에서 45%에 해당합니다. 아래 예시의 합계 0.90은 현금 목표 10%를 남깁니다. 국내주식·연금저축·IRP·ISA의 목표는 각 화면에서 설정하고 저장합니다.

```yaml
name: 내 포트폴리오
targets:
  - {symbol: SPYM, weight: 0.45, exchange: AMEX}
  - {symbol: IEF, weight: 0.30, exchange: NASD}
  - {symbol: IAU, weight: 0.15, exchange: AMEX}
settings:
  cash_source: usd
  unmanaged: ignore
```

모의 키를 저장한 뒤 다음 명령을 **한 줄씩** 실행합니다. `plan`에 오류가 나오면 해결한 뒤 웹을 엽니다.

```sh
.venv/bin/rebalance --env-file .env --targets targets.yaml plan --no-sell
.venv/bin/rebalance --env-file .env --targets targets.yaml ui
```

`plan`에서 계좌와 주문 계획이 표시되면 잔고·시세 연결을 확인한 것입니다. `plan`은 조회와 계산만 합니다. 웹에 접속하면 모의 환경으로 표시되는지 확인합니다. 키나 환경을 바꾼 경우 서버를 다시 시작합니다. 실전 환경에서는 주문 확인 후 주문이 증권사로 전송됩니다. 증권사에 표시된 계좌, 주문가능금액, 거래 시간, 가격과 수량을 확인한 다음 실행하세요.

## 매일 사용하는 흐름

- **비중과 현금**에서 사용할 현금과 총매수 한도를 정한 뒤 비교합니다. 가상 입금으로 비교한 원화 계획은 실제 주문에 쓰이지 않습니다.
- **주문 계획**에서 예상 거래 비용과 주문가를 확인합니다. 매도가 먼저 필요한 경우, 매도 전량 체결 뒤의 주문가능금액으로 매수를 이어가는 흐름을 지원합니다.
- **미체결 주문**에서 잔량과 상태를 확인합니다. 지원되는 계좌와 주문에 한해 정정하거나 취소할 수 있습니다.
- **거래 이력**에서 접수와 체결을 구분합니다. 접수 여부가 불명확하면 증권사 앱에서 먼저 확인하세요.
- **자산 추이**는 서버가 일정 시간 켜져 있어야 쌓입니다. 평가액 변화에는 입출금이 포함되고 평가수익률에는 확정된 매매손익·배당·세금이 포함되지 않습니다.

## 문제 해결

| 상황 | 확인할 항목 |
| --- | --- |
| `rebalance`를 찾을 수 없음 | 저장소 폴더에서 `.venv/bin/rebalance`, Windows에서는 `.\.venv\Scripts\rebalance.exe`로 실행합니다. 파일이 없으면 가상 환경의 Python으로 설치 명령을 다시 실행합니다. |
| 키 없이 화면을 확인하고 싶음 | `.venv/bin/rebalance --targets targets.example.yaml ui --demo`를 실행합니다. |
| API 설정 오류 또는 인증 실패 | `.env` 파일 이름과 위치, 키·계좌·환경의 일치 여부와 서비스 신청 상태를 확인합니다. 미국주식의 `KIS_*` 값이 터미널에 이미 설정돼 있으면 해당 값이 `.env`보다 우선합니다. 깨끗한 터미널에서 다시 실행합니다. |
| 계좌가 연결 전으로 표시됨 | 해당 계좌 전용 키·시크릿·계좌번호 세 항목을 함께 확인합니다. |
| 종목 또는 비중 오류 | 미국 종목은 티커와 거래소, 원화 종목은 6자리 종목코드를 확인합니다. |
| 시장가 정정 또는 주문이 막힘 | 화면 안내와 계좌별 지원 범위, 증권사 주문가능수량 및 거래 시간을 확인합니다. |
| 비교와 주문 수량이 다름 | 비교는 추정치입니다. 실제 가격·예수금·수수료·주문가능수량은 주문 준비 시 다시 확인됩니다. |

다른 기기에서도 접속하려는 직접 운영자는 [HTTPS와 비밀번호 설정](DEVELOPMENT.md#직접-운영)을 참고하세요.
