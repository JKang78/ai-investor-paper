# ETF allocation research · 미국 ETF 모의투자

Compare four US ETFs against cash using a Python model that includes transaction costs. The default backtest uses synthetic prices and needs no brokerage account. See [model.py](model.py) for the model and [invest.py](invest.py) for the command-line entry point.

> **Workflow safety**  
> Both GitHub Actions jobs require a private repository. They skip execution on a public repository. The [KIS integration](KIS_SETUP.md) supports real orders. Use the offline backtest below to explore the model.

## 프로그램 개요

매 거래일 미국 ETF 4개(SPY, QQQ, IWM, IEF)의 다음 시가 간 수익률을 학습해 예측합니다. 현재 포지션과 매매 비용을 반영해 ETF 하나를 보유하거나 현금을 유지합니다. Alpaca 전용 모의계좌를 연결하고 프로그램을 켜 두면 그 판단에 따라 시장가 주문을 보냅니다. 초기 투자 대상, 비용, 포지션 크기는 소프트웨어 동작을 보여주기 위한 예시 설정입니다.

## 1. 계좌 없이 실행

Python 3.10 이상을 사용하세요. macOS나 리눅스에서 압축을 풀고 README가 있는 폴더에서 실행합니다.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python invest.py backtest
```

Windows PowerShell에서는 처음 두 줄 대신 `py -3 -m venv .venv`와 `.\.venv\Scripts\Activate.ps1`를 사용하세요.

기본 실행은 합성 가격을 사용합니다. 출력한 수익률은 기능을 보여주는 예시입니다. 날짜별 예측과 선택한 종목, 남은 현금, 총자산, SPY 단순 보유 성과가 `backtest.csv`에 저장됩니다. 예측값 0.001은 +0.1%입니다. 비교 전략도 같은 날짜에 같은 초기 자금으로 시작해 95%를 투입하고 같은 진입 비용을 적용합니다. 양쪽 모두 마지막 날 시가로 평가합니다.

## 2. 실제 과거 시세로 검증

Alpaca 대시보드에서 **Paper Trading**을 선택한 뒤 모의계좌용 API 키와 시크릿을 발급받습니다. 두 값을 터미널의 `APCA_API_KEY_ID`, `APCA_API_SECRET_KEY` 환경변수로 설정합니다. 아래 예시는 macOS 기본 셸인 zsh용입니다. 입력한 값은 화면에 표시되지 않습니다.

```zsh
read -rs 'APCA_API_KEY_ID?Paper API Key ID: '; echo
read -rs 'APCA_API_SECRET_KEY?Paper Secret Key: '; echo
export APCA_API_KEY_ID APCA_API_SECRET_KEY
python invest.py backtest --alpaca
```

이 명령은 전날까지 최근 1,000일 범위의 IEX 거래일 시가·종가를 조회합니다. 이미 보유한 시세도 `python invest.py backtest --csv prices.csv --output results.csv`로 사용할 수 있습니다. CSV 헤더는 `date,symbol,open,close`, 날짜는 `YYYY-MM-DD`입니다. 미국 거래일마다 네 종목의 가격이 모두 있어야 하며, 최소 150거래일이 필요합니다. 액면분할을 같은 기준으로 보정한 시가와 종가를 사용하세요. 일별 데이터 전체가 빠진 경우 로컬 CSV만으로는 휴장일과 구분할 수 없으므로 원본 거래 달력과 대조하세요.

## 3. 모의계좌 자동 주문

같은 터미널에서 실행합니다.

```bash
python invest.py paper
```

미국 동부 정규장 개장 후 15분(09:30~09:45)에 직전 거래일까지의 확정 일봉으로 판단합니다. 컴퓨터와 프로세스가 켜져 있어야 합니다. 개장 시간을 놓치면 다음 거래일까지 기다립니다. 중지는 Ctrl+C입니다. 이미 접수된 DAY 주문은 브로커에 남아 체결될 수 있으니 대시보드에서 체결 상태를 확인하세요.

이 프로그램만 운용하는 빈 모의계좌로 시작하세요. 주문 경로는 Alpaca 모의투자 전용으로 고정되어 있습니다. ETF에서 다른 ETF로 옮길 때는 기존 수량 전부의 매도 체결과 잔고 반영을 확인한 뒤 가용 현금의 95% 이내로 새 포지션을 매수합니다. 같은 ETF를 선택하면 보유 수량을 유지합니다. 현금 보유, 신규 진입, 청산 모두 모델의 선택입니다. 매수에는 소수점 거래가 가능한 종목이 필요합니다.

계좌·날짜별 목표와 예측을 `paper-state.sqlite3`에 저장합니다. 같은 상태 파일로 재시작하세요. 재실행 시 브로커의 주문 ID를 대조합니다. 미체결 주문이 있으면 기다리고, 당일 주문이 취소되거나 거절되면 다음 결정까지 자동 재주문을 멈춥니다. 당일 시간 안에 매도 체결을 확인하지 못하면 그날 신규 매수는 건너뜁니다. 주문 거절 사유와 실제 체결가는 Alpaca 대시보드에서 볼 수 있습니다.

## 모델은 어떻게 결정하나요?

- 종가 시점에 관측 가능한 1·5·20일 가격 변화, 최근 변동성, 시가 갭, 장중 가격 변화를 계산합니다.
- 최근 최대 252개 신호일의 네 종목 사례로 릿지 회귀를 다시 학습합니다. 최소 학습 구간은 126개 신호일입니다. 학습 목표는 신호 다음 날 시가부터 그다음 날 시가까지의 수익률입니다. 두 시가가 모두 관측된 사례만 학습에 들어갑니다.
- 예측수익률에서 편도 0.05%의 거래비용을 차감해 선택지를 비교합니다. 기존 ETF를 유지하면 비용이 없고 다른 ETF로 바꾸면 매도와 매수 비용을 각각 반영합니다. 현금의 예상 이자는 0입니다.
- 백테스트에서는 매 거래일 모델을 다시 학습한 후 다음 시가에 모의 체결합니다. 시가 기준 최대 낙폭과 SPY 단순 보유 대비 결과를 함께 출력합니다.

이 모델은 추정한 다음 거래일 순수익률이 가장 큰 선택지를 고릅니다. 예측 오차로 손실이 날 수 있고, 장기 누적수익을 최대로 만드는지 확인된 모델은 아닙니다. 실제 모의계좌에서는 개장 직후 시장가로 주문해 백테스트의 시가와 체결가가 다를 수 있습니다. 백테스트는 배당, 현금 이자, 세금, 장중 낙폭을 생략합니다. 특히 채권 ETF의 분배금을 생략하면 총수익 기준 비교와 차이가 납니다.

[Alpaca 모의계좌 안내](https://docs.alpaca.markets/us/docs/paper-trading) · [일봉 API](https://docs.alpaca.markets/us/reference/stockbars) · [주문 API](https://docs.alpaca.markets/us/reference/postorder)

## GitHub Actions

On the private repository's default branch, **AI investor paper checks** runs every five minutes on weekdays from 09:30 through 16:00 in America/New_York. GitHub can delay or drop scheduled runs. Alpaca's market clock and the 09:30–09:45 execution window determine whether a run may place an order. A late check still reports performance. The model uses completed daily bars and produces one target per trading session. Each run is short and the computer can be off.

Open **Settings → Secrets and variables → Actions → New repository secret**. Add the two keys from the dedicated Alpaca paper account as `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY`. A manual **Actions → AI investor paper checks → Run workflow** runs the tests even before the keys are available. After both secrets are set, the workflow uses real paper-account data and can submit simulated orders during the order window. Stop the local trading service before enabling the schedule for the same account. The runner commits each daily plan to the private `paper-state` branch before sending an order. Keep that branch for recovery.

Run summaries show a 10% monthly target alongside observed equity changes through the previous completed session. The first month needs an earlier month-end baseline. Use a dedicated paper account without deposits, withdrawals or resets, as changes in funding affect equity returns. The simulated strategy makes no commitment to reaching the target. GitHub-hosted runner minutes count toward the account's Actions usage. To pause, disable the workflow on its Actions page.
