# Rebalancing Tool

목표 비중과 보유 자산을 비교하고 리밸런싱에 필요한 수량을 계산하는 로컬 도구입니다. 브라우저와 CLI에서 실행할 수 있습니다. 한국투자증권 Open API 연결과 키 없이 쓰는 데모를 제공합니다.

## 데모 실행

Python 3.10 이상이 필요합니다. 아래는 macOS와 Linux에서 실행하는 방법입니다.

```sh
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
| 미국주식 | 잔고·리밸런싱 비교, 지정가 주문, 지원되는 미체결 주문 정정·취소 |
| 국내주식·ISA·연금저축 | 잔고·리밸런싱 비교, 지정가 주문, 지원되는 미체결 주문 정정·취소 |
| IRP | 잔고·체결 내역 조회, 예상 매수·매도 수량 비교 |

매매는 주문 확인을 통과한 뒤 접수됩니다. 국내 거래의 대상 자산은 최근 체결을 반영한 주식 평가액과 D+2 정산예수금에 기반합니다. 실제 주문은 증권사가 조회한 주문가능금액과 해당 계좌의 거래 조건을 따릅니다.

## 확장과 개발

- [계산 로직](src/kis_rebalancer/rebalance.py)은 잔고와 목표 비중으로 계획을 계산합니다.
- [브로커 인터페이스](src/kis_rebalancer/broker.py)에는 잔고·시세·주문에 필요한 메서드가 정의돼 있습니다. [데모 브로커](src/kis_rebalancer/demo.py)와 [한투 어댑터](src/kis_rebalancer/kis.py)가 이를 사용합니다. 국내 주문과 계좌 제약은 한투 경로에 구현돼 있습니다.
- 실계좌 인증 정보, 로컬 설정, 토큰, 주문 기록, 일별 자산 기록은 실행 환경에 저장됩니다. 공개 저장소의 이슈에 이러한 파일을 첨부하지 마세요.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
```

프런트엔드 회귀 테스트에는 Node.js가 필요합니다.

## 라이선스

[MIT 라이선스](LICENSE)로 배포합니다.
