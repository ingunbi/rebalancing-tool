# Rebalancing Tool

한국투자증권 계좌의 자산을 확인하고, 목표 비중에 맞추려면 종목별로 몇 주를 매수하거나 매도해야 하는지 계산하는 오픈소스 웹·CLI 도구입니다. 한국투자증권 API 키 없이도 가상 계좌로 체험할 수 있습니다.

[프로젝트 홈페이지](https://ingunbi.github.io/rebalancing-tool/) · [브라우저 데모 바로 열기](https://ingunbi.github.io/rebalancing-tool/demo.html) · [작동 영상](https://ingunbi.github.io/rebalancing-tool/#walkthrough) · [사용자 매뉴얼](docs/USER_GUIDE.md) · [개발자 가이드](docs/DEVELOPMENT.md)

![데모 계좌의 원화 환산 총자산, 통화별 자산, 계좌별 조회 상태](docs/screenshots/dashboard.png)

## 지원 기능

- 미국주식·국내주식·연금저축·IRP·ISA 자산의 평가액과 일별 추이를 한 화면에서 확인합니다.
- 목표 비중, 사용할 현금과 총매수 한도를 설정해 현재·목표·예상 비중과 종목별 수량을 비교합니다.
- 웹에서 미국주식 목표 종목을 추가·삭제하고 종목별 비중을 저장할 수 있습니다.
- 로그인한 웹 화면에서 계좌를 추가하거나, 연결 전 계좌를 삭제하거나, 연결된 계좌를 해제할 수 있습니다. [웹에서 계좌 관리](docs/USER_GUIDE.md#웹에서-계좌-관리)
- 미국주식·국내주식·연금저축·ISA에서 주문 확인과 체결 조회를 지원합니다. IRP는 조회와 리밸런싱 비교를 지원합니다.
- 공개 데모는 브라우저 안의 가상 계좌로 동작합니다. 데모에서 모의 주문을 해보고 가상 잔고와 설정을 초기화할 수 있습니다.

## 빠른 시작

Python 3.10 이상이 필요합니다. macOS와 Linux에서는 아래 명령을 실행합니다. Windows 명령은 [사용자 매뉴얼](docs/USER_GUIDE.md)에 있습니다.

```sh
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/rebalance --targets targets.example.yaml ui --demo
```

내 계좌로 사용하려면 [한국투자증권 API 발급 및 연결 절차](docs/USER_GUIDE.md#한국투자증권-api-연결)를 따르세요. 발급받은 키는 자신의 컴퓨터에 있는 `.env`에 입력합니다.

## 개발과 라이선스

개발 및 API 확장에는 [개발자 가이드](docs/DEVELOPMENT.md)를 참고하세요. 코딩 에이전트가 설치·테스트·연결 작업을 시작할 때는 [AGENTS.md](AGENTS.md)를 먼저 읽도록 하면 됩니다.

```sh
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

[MIT 라이선스](LICENSE)로 배포합니다. 한국투자증권 API 사용에는 각 사용자의 계좌, 자격 증명, 해당 서비스 이용 조건이 적용됩니다.
