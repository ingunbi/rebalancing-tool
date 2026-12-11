# 사용자 매뉴얼

## 브라우저에서 먼저 체험

[공개 데모](https://ingunbi.github.io/rebalancing-tool/demo.html)를 열면 설치나 API 키 없이 가상 계좌를 사용할 수 있습니다. 첫 접속은 브라우저 실행 환경을 내려받는 데 시간이 걸릴 수 있습니다.

1. **홈**에서 총자산과 통화별 자산, 자산 추이, 계좌별 조회 상태를 확인합니다.
2. 계좌를 선택하고 **비중·현금 설정**에서 목표와 사용할 금액을 수정합니다.
3. **이 설정으로 다시 비교**를 눌러 목표에 얼마나 가까워지는지 보고, 주문 계획의 수량을 확인합니다.
4. 주문 기능이 있는 데모 계좌에서는 가상 주문과 모의 체결을 체험할 수 있습니다. 화면 상단의 **데모 초기화**에서 잔고·거래만 초기화하거나 설정까지 초기화할 수 있습니다.

[데모 초기화 예시](screenshots/demo-reset.png)에서 초기화 범위를 확인할 수 있습니다. 공개 데모의 주문은 가상입니다. 가상 잔고와 거래 기록은 브라우저의 실행 환경에 있고, 저장한 목표와 메뉴 순서는 브라우저에 남을 수 있습니다.

## 내 컴퓨터에 설치

Python 3.10 이상과 Git을 준비합니다.

**macOS·Linux**

```sh
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
rebalance --targets targets.example.yaml ui --demo
```

**Windows PowerShell**

```powershell
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\rebalance.exe --targets targets.example.yaml ui --demo
```

PowerShell에서 이후의 `rebalance` 명령은 `.\.venv\Scripts\rebalance.exe`로 바꿔 실행할 수 있습니다.

브라우저가 자동으로 열리지 않으면 터미널에 표시된 접속 주소를 엽니다. 터미널에서 Ctrl+C를 누르면 서버가 종료됩니다. 같은 포트를 이미 사용하는 경우 `ui --port 8767`처럼 포트를 지정할 수 있습니다.

## 한국투자증권 API 연결

### 1. 사용할 환경의 키 발급

한국투자증권에서 계좌와 이용 ID를 준비하고 Open API 서비스에 가입한 뒤 App Key와 App Secret을 발급받습니다. 모의투자용 키와 실전투자용 키는 해당 환경에서 발급받아 사용합니다. 가입 메뉴나 계좌 적용 범위는 한국투자증권의 안내를 확인하세요. [KIS Developers 이용안내](https://apiportal.koreainvestment.com/about-howto) · [한국투자증권 공식 샘플 저장소](https://github.com/koreainvestment/open-trading-api)

### 2. 내 컴퓨터에 설정

명령은 저장소 폴더에서 실행합니다. Windows에서는 `cp` 대신 `Copy-Item`을 사용할 수 있습니다.

```sh
cp .env.example .env
cp targets.example.yaml targets.yaml
```

텍스트 편집기로 **로컬 `.env`**를 열어 본인이 발급받은 값을 넣습니다.

```dotenv
KIS_ENV=mock
KIS_APP_KEY=
KIS_APP_SECRET=
KIS_ACCOUNT=
```

- 계좌번호는 증권사 화면에 표시된 **앞 8자리-상품코드 2자리** 형식으로 입력합니다.
- 해외와 국내에서 일반계좌 키를 공유하려면 아래 국내 전용 키·시크릿·계좌번호를 비워 둡니다. 전용 계좌를 사용할 때는 세 항목과 `KIS_DOMESTIC_ENV`를 채웁니다.
- 연금저축·IRP·ISA를 연결하려면 해당 계좌에 발급받은 App Key, App Secret, 계좌번호를 해당 접두사 항목에 입력합니다. 바로 연결하지 않는 계좌는 세 항목을 모두 비워 둡니다.

| 화면 | 설정 접두사 | 연결 및 사용 |
| --- | --- | --- |
| 미국주식 | `KIS_` | 모의·실전, 조회·비교·지정가 주문 |
| 국내주식 | `KIS_DOMESTIC_` | 일반계좌 상품코드 `01`, 조회·비교·주문 |
| 연금저축 | `KIS_PENSION_` | 상품코드 `22`, 조회·비교·주문 |
| 퇴직연금 IRP | `KIS_IRP_` | 상품코드 `29`, 조회·비교 |
| ISA | `KIS_ISA_` | 증권사 앱에 표시된 상품코드로 조회·비교, 상품코드 `01`에서 주문 |

`.env`, 토큰, 실제 계좌번호, 거래 내역은 로컬에 보관하세요. 에이전트 대화, 공개 이슈, 캡처 화면, 커밋에 넣지 않습니다.

### 3. 미국주식 목표 비중과 첫 조회

`targets.yaml`의 예시 종목·비중을 자신의 목표로 바꿉니다. YAML 비중은 0~1 사이이고 합계가 1보다 작으면 나머지가 현금 목표가 됩니다. 웹 편집 화면에서는 비중을 백분율로 입력합니다. 국내주식·연금저축·IRP·ISA의 목표는 각 화면에서 설정하고 저장합니다.

```yaml
name: 내 포트폴리오
targets:
  - {symbol: SPYM, weight: 0.60, exchange: AMEX}
  - {symbol: IEF, weight: 0.30, exchange: NASD}
settings:
  cash_source: usd
  unmanaged: ignore
```

먼저 `KIS_ENV=mock`에서 아래 명령으로 잔고와 비교를 확인합니다.

```sh
rebalance plan --no-sell
rebalance ui
```

`plan`은 시세와 잔고를 조회해 계획만 계산합니다. 키나 환경을 바꾼 경우 서버를 다시 시작합니다. 실전 환경에서는 주문 확인 후 주문이 증권사로 전송됩니다. 증권사에 표시된 계좌, 주문가능금액, 거래 시간, 가격과 수량을 확인한 다음 실행하세요.

## 매일 사용하는 흐름

- **비중과 현금**에서 사용할 현금과 총매수 한도를 정한 뒤 비교합니다. 가상 입금으로 비교한 원화 계획은 실제 주문에 쓰이지 않습니다.
- **주문 계획**에서 예상 거래 비용과 주문가를 확인합니다. 매도가 먼저 필요한 경우, 매도 전량 체결 뒤의 주문가능금액으로 매수를 이어가는 흐름을 지원합니다.
- **미체결 주문**에서 잔량과 상태를 확인합니다. 지원되는 계좌와 주문에 한해 정정하거나 취소할 수 있습니다.
- **거래 이력**에서 접수와 체결을 구분합니다. 접수 여부가 불명확하면 증권사 앱에서 먼저 확인하세요.
- **자산 추이**는 서버가 일정 시간 켜져 있어야 쌓입니다. 평가액 변화에는 입출금이 포함되고 평가수익률에는 확정된 매매손익·배당·세금이 포함되지 않습니다.

## 문제 해결

| 상황 | 확인할 항목 |
| --- | --- |
| 키 없이 화면을 확인하고 싶음 | `rebalance --targets targets.example.yaml ui --demo`를 실행합니다. |
| API 설정 오류 또는 인증 실패 | `.env` 위치, 키·계좌·환경의 일치 여부와 서비스 신청 상태를 확인합니다. |
| 계좌가 연결 전으로 표시됨 | 해당 계좌 전용 키·시크릿·계좌번호 세 항목을 함께 확인합니다. |
| 종목 또는 비중 오류 | 미국 종목은 티커와 거래소, 원화 종목은 6자리 종목코드를 확인합니다. |
| 시장가 정정 또는 주문이 막힘 | 화면 안내와 계좌별 지원 범위, 증권사 주문가능수량 및 거래 시간을 확인합니다. |
| 비교와 주문 수량이 다름 | 비교는 추정치입니다. 실제 가격·예수금·수수료·주문가능수량은 주문 준비 시 다시 확인됩니다. |

다른 기기에서도 접속하려는 직접 운영자는 [HTTPS와 비밀번호 설정](DEVELOPMENT.md#직접-운영)을 참고하세요.
