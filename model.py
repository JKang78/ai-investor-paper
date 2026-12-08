"""일별 가격만 사용하는 ETF 선택 모델과 시점 순서 검증."""
import csv
from datetime import date, timedelta
from pathlib import Path

import numpy as np

SYMBOLS = ("SPY", "QQQ", "IWM", "IEF")
CASH = "CASH"
LOOKBACK = 20
MIN_TRAIN = 126
TRAIN_WINDOW = 252
FIRST_DECISION = LOOKBACK + MIN_TRAIN + 1
COST = 0.0005   # 편도 거래비용 가정 (5bp)
ALLOCATION = 0.95   # 신규 진입 시 가용 현금 사용 비율


class Market:
    def __init__(self, dates, opens, closes):
        self.dates = list(dates)
        self.opens = np.asarray(opens, dtype=float)
        self.closes = np.asarray(closes, dtype=float)
        for prices in (self.opens, self.closes):
            if prices.shape != (len(dates), len(SYMBOLS)):
                raise ValueError("각 거래일에 네 ETF의 시가·종가가 모두 필요합니다.")
            if not np.isfinite(prices).all() or (prices <= 0).any():
                raise ValueError("모든 가격은 0보다 큰 유한한 숫자여야 합니다.")
        if not self.dates or self.dates != sorted(set(self.dates)):
            raise ValueError("거래일이 비었거나 중복 또는 역순입니다.")
        # 한 행은 그날 종가가 확정된 뒤에만 사용할 수 있는 특징이다.
        log_close = np.log(self.closes)
        log_open = np.log(self.opens)
        features = []
        for t in range(LOOKBACK, len(dates)):
            window = log_close[t - LOOKBACK:t + 1]
            changes = np.diff(window, axis=0)
            features.append(np.stack([
                changes[-1], window[-1] - window[-6], window[-1] - window[0],
                changes.std(axis=0), log_open[t] - log_close[t - 1],
                log_close[t] - log_open[t],
            ], axis=1))
        self.features = np.array(features)

    def predict(self, t):
        if t < FIRST_DECISION or t >= len(self.dates):
            raise ValueError(f"최소 {FIRST_DECISION + 1}거래일 데이터가 필요합니다.")
        # j 종가 특징 → j+1 시가 매수, j+2 시가 평가. j+2 ≤ t인 사례만 학습.
        start = max(LOOKBACK, t - TRAIN_WINDOW - 1)
        stop = t - 1
        train = self.features[start - LOOKBACK:stop - LOOKBACK]
        x = train.reshape(-1, train.shape[-1])
        y = (self.opens[start + 2:stop + 2] / self.opens[start + 1:stop + 1] - 1).ravel()
        avg, scale = x.mean(axis=0), np.maximum(x.std(axis=0), 1e-8)
        z = (x - avg) / scale
        # 고정한 정규화 강도. 미래 검증 구간에서 최적화하지 않는다.
        penalty = 0.20 * len(y) * np.eye(z.shape[1])
        weights = np.linalg.solve(z.T @ z + penalty, z.T @ (y - y.mean()))
        latest = (self.features[t - LOOKBACK] - avg) / scale
        return dict(zip(SYMBOLS, map(float, y.mean() + latest @ weights)))


def select(predictions, holding):
    # 오늘 유지하면 비용 0, ETF 교체는 매도·매수 두 번의 비용.
    scores = {}
    for asset in (CASH, *SYMBOLS):
        sell = holding != CASH and holding != asset
        buy = asset != CASH and holding != asset
        scores[asset] = predictions.get(asset, 0.0) - COST * (int(sell) + int(buy))
    # 동률이면 불필요한 매매를 피한다.
    target = max(scores, key=lambda asset: (scores[asset], asset == holding))
    return target, scores


def market_from_rows(rows):
    by_date = {}
    for day, symbol, opening, closing in rows:
        if symbol not in SYMBOLS:
            continue
        data = by_date.setdefault(date.fromisoformat(day), {})
        if symbol in data:
            raise ValueError(f"중복 가격: {day} {symbol}")
        data[symbol] = (float(opening), float(closing))
    dates = sorted(by_date)
    for day in dates:
        missing = set(SYMBOLS) - by_date[day].keys()
        if missing:
            raise ValueError(f"{day} 가격 누락: {', '.join(sorted(missing))}")
    return Market(dates, [[by_date[d][s][0] for s in SYMBOLS] for d in dates],
                  [[by_date[d][s][1] for s in SYMBOLS] for d in dates])


def load_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        fields = ("date", "symbol", "open", "close")
        if not set(fields).issubset(reader.fieldnames or ()):
            raise ValueError("CSV 헤더는 date,symbol,open,close 형식이어야 합니다.")
        return market_from_rows(tuple(row[k] for k in fields) for row in reader)


def demo_market():
    """프로그램 동작 확인 전용 합성 가격. 실제 휴장일이나 ETF 시세를 재현하지 않는다."""
    rng = np.random.default_rng(418)
    dates = []
    day = date(2023, 1, 2)
    while len(dates) < 520:
        if day.weekday() < 5:
            dates.append(day)
        day += timedelta(days=1)
    shape = (len(dates), len(SYMBOLS))
    gaps = rng.normal(0, 0.003, shape)
    daily = rng.normal(0.00015, 0.009, shape)
    close = 100 * np.exp(np.cumsum(gaps + daily, axis=0))
    return Market(dates, close / np.exp(daily), close)


def backtest(market, report_path):
    if len(market.dates) < FIRST_DECISION + 3:
        raise ValueError(f"백테스트에 최소 {FIRST_DECISION + 3}거래일이 필요합니다.")
    initial = 10000.0
    cash = peak = equity = initial
    shares = drawdown = 0.0
    holding = CASH
    legs = 0
    spy_entry = market.opens[FIRST_DECISION + 1, 0]
    spy_shares = initial * ALLOCATION / (spy_entry * (1 + COST))
    with Path(report_path).open("w", encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["signal_date", "trade_open_date", "valuation_open_date", "previous",
                         "target", "equity", "spy_baseline", "cash_balance",
                         *("forecast_" + s for s in SYMBOLS)])
        for t in range(FIRST_DECISION, len(market.dates) - 2):
            previous = holding
            predictions = market.predict(t)
            target, _ = select(predictions, holding)
            entry, mark = market.opens[t + 1:t + 3]
            if target != holding:
                if holding != CASH:
                    cash += shares * entry[SYMBOLS.index(holding)] * (1 - COST)
                    shares = 0.0
                    legs += 1
                if target != CASH:
                    budget = cash * ALLOCATION
                    shares = budget / (entry[SYMBOLS.index(target)] * (1 + COST))
                    cash -= budget
                    legs += 1
                holding = target
            equity = cash + (0 if holding == CASH else shares * mark[SYMBOLS.index(holding)])
            peak = max(peak, equity)
            drawdown = max(drawdown, 1 - equity / peak)
            baseline = initial * (1 - ALLOCATION) + spy_shares * mark[0]
            writer.writerow([*market.dates[t:t + 3], previous, target, round(equity, 4),
                             round(baseline, 4), round(cash, 4),
                             *(round(predictions[s], 8) for s in SYMBOLS)])
    return {"기간": f"{market.dates[FIRST_DECISION + 1]} ~ {market.dates[-1]}",
            "모델 수익률": f"{equity / initial - 1:+.2%}", "SPY 보유 수익률": f"{baseline / initial - 1:+.2%}",
            "모델 최대 낙폭(시가 기준)": f"{drawdown:.2%}", "주문 건수": legs}
