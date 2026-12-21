# Rebalance Kit

**목표 비중으로 관리하는 오픈소스 투자 자동화 도구**

한국투자증권 API로 여러 계좌의 잔고를 조회하고, 계좌별로 정한 목표 비중에 맞춰 필요한 매수·매도 수량과 거래 후 예상 비중을 계산합니다. 공개 데모에서는 API 키 없이 가상 계좌로 비중 설정부터 모의 주문까지 체험할 수 있습니다.

**최신 릴리스 [v0.2.0](https://github.com/ingunbi/rebalancing-tool/releases/tag/v0.2.0)** · 2026-12-22 · [변경 이력](CHANGELOG.md)

[프로젝트 홈페이지](https://ingunbi.github.io/rebalancing-tool/) · [브라우저 데모](https://ingunbi.github.io/rebalancing-tool/demo.html) · [계좌 관리 체험](https://ingunbi.github.io/rebalancing-tool/demo.html?setup=1#home) · [사용자 매뉴얼](docs/USER_GUIDE.md) · [개발자 가이드](docs/DEVELOPMENT.md)

## 사용법 영상

가상 계좌의 자산을 확인하고, 목표 비중을 수정해 주문 계획을 비교하고 저장하는 과정입니다. 계좌를 추가한 뒤 **연결 전 계좌 삭제**와 **계좌 연결 해제**를 사용하는 방법도 담았습니다.

[![사용법 영상 재생. 가상 계좌의 총자산, 통화별 자산과 자산 추이 화면](docs/screenshots/dashboard.png)](https://ingunbi.github.io/rebalancing-tool/#walkthrough)

[한국어 자막과 함께 보기](https://ingunbi.github.io/rebalancing-tool/#walkthrough) · [MP4 파일 열기](https://ingunbi.github.io/rebalancing-tool/rebalancing-walkthrough.mp4)

## 무엇을 할 수 있나요?

- **자산 조회**는 통화별 평가액, 계좌별 잔고, 일별 자산 추이를 홈에 모아 보여줍니다.
- **리밸런싱 비교**는 현재 비중, 목표 비중, 거래 후 예상 비중과 주문 수량을 함께 보여줍니다. 사용할 현금, 총매수 한도, 매도 없이 매수할지 여부도 설정할 수 있습니다.
- **계좌 관리**는 로그인한 웹 화면에서 같은 유형의 계좌를 여러 개 등록하고, 연결 전 계좌를 삭제하거나 연결된 계좌를 해제할 수 있게 합니다. 연결 해제 시 해당 계좌는 홈과 왼쪽 메뉴에서 빠지고 저장한 종목·비중은 보관됩니다. [계좌 관리 매뉴얼](docs/USER_GUIDE.md#웹에서-계좌-관리)

| 계좌 | 웹 지원 범위 |
| --- | --- |
| 미국주식 | 잔고 조회, 리밸런싱 비교, 지정가 주문 및 체결 조회 |
| 국내주식 | 잔고 조회, 리밸런싱 비교, 주문 및 체결 조회 |
| 연금저축 | 잔고 조회, 리밸런싱 비교, 주문 및 체결 조회 |
| ISA | 잔고 조회와 리밸런싱 비교, 상품코드 `01` 계좌의 주문 지원 |
| 퇴직연금 IRP | 잔고 조회와 리밸런싱 비교 |

## 브라우저에서 먼저 체험하기

공개 데모는 설치와 API 키가 필요 없습니다. 가상 잔고와 시세로 비교하며, 주문을 체험할 수 있는 화면에서도 거래는 브라우저 안에서 모의 처리됩니다.

1. 홈에서 총자산과 계좌별 현황을 확인합니다.
2. **미국주식 → 비중·현금 설정**에서 예시 목표를 SPYM 45%, IEF 30%, IAU 15%로 바꿉니다. 나머지 10%는 현금 목표입니다.
3. **이 설정으로 다시 비교**로 예상 비중과 주문 수량을 확인하고, **저장하고 다시 비교**로 목표를 저장합니다.
4. **계좌 관리 체험**에서 가상 계좌를 추가하고, 연결 전 삭제 또는 연결 후 해제를 확인합니다.

[리밸런싱 데모 열기](https://ingunbi.github.io/rebalancing-tool/demo.html#us) · [계좌 관리 체험 열기](https://ingunbi.github.io/rebalancing-tool/demo.html?setup=1#home)

## 내 컴퓨터에서 실행하기

Git과 Python 3.10 이상이 필요합니다. 아래는 macOS·Linux에서 가상 계좌로 실행하는 명령입니다. [Windows PowerShell 설치 안내](docs/USER_GUIDE.md#내-컴퓨터에-설치)

```sh
git clone https://github.com/ingunbi/rebalancing-tool.git
cd rebalancing-tool
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/rebalance --targets targets.example.yaml ui --demo
```

터미널에서 계획만 보려면 `.venv/bin/rebalance --targets targets.example.yaml plan --demo`를 실행합니다.

### 기존 설치 업데이트

`main` 브랜치에서 설치한 경우 실행 중인 앱을 종료하고 저장소 루트에서 다음 명령을 실행합니다. 기존 가상 환경과 로컬 계좌 설정을 이어서 사용합니다.

```sh
git pull --ff-only
.venv/bin/python -m pip install -e .
.venv/bin/rebalance --version
```

Windows PowerShell에서는 설치 명령을 `.\.venv\Scripts\python.exe -m pip install -e .`, 버전 확인을 `.\.venv\Scripts\rebalance.exe --version`으로 실행합니다. `Rebalance Kit 0.2.0`이 표시되면 평소 사용하는 앱 실행 명령으로 다시 시작합니다.

### 한국투자증권 계좌 연결

실제 연결을 시작하려면 [웹 로그인 설정](docs/DEVELOPMENT.md#내-컴퓨터에서-비밀번호-로그인)대로 비밀번호를 만들고 실행합니다. 처음 연결하는 사용자의 홈에는 등록된 계좌가 없습니다. 로그인한 홈에서 **+ 계좌 추가**를 눌러 원하는 유형과 이름을 정하고, 본인이 발급받은 한국투자증권 Open API 키를 연결합니다. 같은 유형의 계좌도 여러 개 등록할 수 있습니다. 키와 계좌 정보는 로컬 `.env`나 직접 운영하는 서버의 계좌별 폴더에 보관하세요. 공개 이슈나 PR에는 가상 계좌의 예시만 공유합니다. [API 발급 및 연결 절차](docs/USER_GUIDE.md#한국투자증권-api-연결)

## 개발과 기여

증권사 API 연동, 계좌별 목표 비중 관리, 주문 계획 계산을 실제 화면과 소스 코드로 확인할 수 있습니다. 다른 증권사 연동이나 나만의 리밸런싱 규칙을 구현할 때 개발자 가이드에서 관련 코드와 브라우저 테스트를 찾아볼 수 있습니다. 코딩 에이전트는 `AGENTS.md`의 설치와 테스트 절차부터 확인할 수 있습니다. [개발자 가이드](docs/DEVELOPMENT.md) · [AGENTS.md](AGENTS.md)

사용 중 발견한 문제나 개선 사항은 이슈로 알려주세요. 변경을 제안할 때는 가상 계좌에서 재현하는 방법과 확인한 테스트를 PR에 함께 적어주세요. [이슈](https://github.com/ingunbi/rebalancing-tool/issues)

```sh
.venv/bin/python -m pip install -e '.[dev]'
.venv/bin/python -m pytest -q
```

## 라이선스

Rebalance Kit는 MIT 라이선스로 공개합니다. 라이선스 조건에 따라 소스를 사용하고, 수정하고, 재배포할 수 있습니다. 한국투자증권 Open API 이용에는 해당 서비스의 이용 조건이 적용됩니다. [MIT 라이선스 전문](LICENSE)
