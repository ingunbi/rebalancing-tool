# Rebalancing Tool

목표 비중에 맞추려면 종목별로 몇 주를 사고팔아야 하는지 계산하는 로컬 웹·CLI 도구입니다. 한국투자증권 계좌를 연결하거나, API 키 없이 가상 계좌로 체험할 수 있습니다.

[설치 없이 웹 데모 열기](https://ingunbi.github.io/rebalancing-tool/) · [로컬에서 데모 실행](#데모-실행)

데모에서 미국주식·국내주식·ISA·연금저축은 모의 주문과 체결까지, IRP는 목표 비중 비교까지 체험할 수 있습니다.

웹 데모 상단의 **데모 초기화**에서 가상 잔고와 모의 주문·체결 기록만 초기화하거나, 저장한 목표 비중과 현금 설정까지 기본값으로 되돌릴 수 있습니다.

- 달러와 원화 자산을 합산해 총자산과 일별 추이를 확인합니다.
- 사용할 현금과 총매수 한도를 설정하고, 현재·목표·거래 후 예상 비중을 비교합니다.
- 종목별 주문 수량과 지정가, 예상 거래비용을 확인합니다.
- 매도대금까지 예산에 넣어, 목표 수량에 가장 가까운 정수 주로 사고팝니다. 현금이 모자라면 목표에서 가장 많이 벗어난 종목부터 삽니다.
- 매도를 먼저 내고, 매도가 전량 체결되면 그때의 주문가능금액에 맞춰 매수를 자동으로 이어서 냅니다.
- 주문 진행 화면에서 매도·매수가 접수됐는지, 실제로 체결됐는지(일부 체결 포함) 확인합니다.

## 화면 미리보기

아래 화면은 데모 계좌로 촬영했습니다.

### 자산 대시보드

![원화와 달러를 합산한 총자산, 통화별 자산 카드, 일별 추이 그래프](docs/screenshots/dashboard.png)

### 미국주식 리밸런싱

![종목별 현재·목표·예상 비중 비교와 지정가 주문 계획](docs/screenshots/rebalance.png)

### ISA 모의 주문 결과

![모의 매도 전량 체결 후 매수 세 건이 체결된 ISA 데모 화면](docs/screenshots/isa-mock-execution.png)

### 데모 초기화

![잔고와 모의 거래만 초기화하거나 목표 비중과 현금 설정까지 되돌리는 선택 창](docs/screenshots/demo-reset.png)

## 데모 실행

Python 3.10 이상이 필요합니다. 아래는 macOS와 Linux에서 실행하는 방법입니다.

```sh
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
rebalance --targets targets.example.yaml ui --demo
```

터미널에 표시된 로컬 주소를 열어 가상 계좌, 목표 비중, 주문 계획, 자산 그래프를 확인할 수 있습니다. CLI에서 미국주식 비교만 보려면 다음을 실행합니다.

```sh
rebalance --targets targets.example.yaml plan --demo
```

## 내 계좌 연결

1. [KIS Developers](https://apiportal.koreainvestment.com/)에서 사용할 계좌의 App Key와 App Secret을 발급받습니다.
2. `.env.example`을 `.env`로 복사하고 연결할 계좌의 항목을 입력합니다. 실계좌를 사용하려면 해당 키의 환경을 확인하세요.
3. `targets.example.yaml`을 `targets.yaml`로 복사하고, 미국주식의 종목과 비중을 본인 목표로 입력합니다. 비중의 합은 1 이하이고 차이는 현금으로 남깁니다.
4. `rebalance ui`를 실행합니다. 국내주식·ISA·연금저축·IRP의 비중은 각 화면에서 입력하고 저장합니다.

| 계좌 | 지원 기능 |
| --- | --- |
| 미국주식 | 잔고·리밸런싱 비교, 지정가 주문, 미체결 주문의 상대 1호가 정정과 취소 |
| 국내주식·ISA·연금저축 | 잔고·리밸런싱 비교, 지정가 주문(현재가 또는 상대 1호가), 미체결 주문의 상대 1호가·시장가 정정과 취소 |
| IRP | 잔고·체결 내역 조회, 예상 매수·매도 수량 비교 |

매매는 주문 확인을 통과한 뒤 접수됩니다. 자동 매수가 기다리는 매도도 가격·시장가 정정을 할 수 있고, 자동 매수는 원래 주문과 정정한 주문의 체결을 합쳐서 확인합니다. 국내 거래의 대상 자산은 최근 체결을 반영한 주식 평가액과 D+2 정산예수금에 기반합니다. 실제 주문은 증권사가 조회한 주문가능금액과 해당 계좌의 거래 조건을 따릅니다.

## 확장과 개발

- [계산 로직](src/kis_rebalancer/rebalance.py)은 잔고와 목표 비중으로 계획을 계산합니다.
- [브로커 인터페이스](src/kis_rebalancer/broker.py)에는 잔고·시세·주문에 필요한 메서드가 정의돼 있습니다. [데모 브로커](src/kis_rebalancer/demo.py)와 [한투 어댑터](src/kis_rebalancer/kis.py)가 이를 사용합니다. 국내 주문과 계좌 제약은 한투 경로에 구현돼 있습니다.
- 실계좌 인증 정보, 로컬 설정, 토큰, 주문 기록, 일별 자산 기록은 실행 환경에 저장됩니다. 공개 저장소의 이슈에 이러한 파일을 첨부하지 마세요.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
```

프런트엔드 회귀 테스트에는 Node.js가 필요합니다.

### 웹 데모 빌드

공개 데모는 GitHub Pages에서 제공됩니다. 기존 계산 로직이 브라우저에서 실행되고, 모의 주문과 체결은 현재 탭에만 기록됩니다. 다음 명령으로 정적 사이트를 빌드하고 미리 볼 수 있습니다.

```sh
python3 demo-site/build.py dist/browser-demo
python3 -m http.server --bind 127.0.0.1 --directory dist/browser-demo 8000
```

빌드에는 런타임을 내려받을 인터넷 연결이 필요합니다. 미리보기는 `http://127.0.0.1:8000/`에서 열 수 있습니다.

## 라이선스

[MIT 라이선스](LICENSE)로 배포합니다.
