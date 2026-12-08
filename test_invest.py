"""시점 누수, 거래비용 및 모의주문 재시작 회복에 대한 회귀 테스트."""
import csv
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import numpy as np

from model import CASH, COST, FIRST_DECISION, Market, SYMBOLS, backtest, demo_market, select
from paper import NY, database, order_id, tick


class ModelTests(unittest.TestCase):
    def test_future_rows_do_not_change_forecast(self):
        market = demo_market()
        t = FIRST_DECISION + 10
        opening, closing = market.opens.copy(), market.closes.copy()
        opening[t + 1:] *= 15
        closing[t + 1:] /= 3
        changed = Market(market.dates, opening, closing)
        self.assertEqual(market.predict(t), changed.predict(t))

    def test_switch_costs(self):
        self.assertEqual(select(dict.fromkeys(SYMBOLS, 0), CASH)[0], CASH)
        self.assertEqual(select(dict.fromkeys(SYMBOLS, -2 * COST), "SPY")[0], CASH)
        self.assertEqual(select({"SPY": 0, "QQQ": COST, "IWM": 0, "IEF": 0}, "SPY")[0], "SPY")

    def test_cash_and_flat_price_benchmark(self):
        market = demo_market()
        prices = np.ones_like(market.opens) * 100
        flat = Market(market.dates, prices, prices)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "report.csv"
            stats = backtest(flat, path)
            with path.open(encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual(stats["주문 건수"], 0)
        self.assertEqual(stats["모델 최대 낙폭(시가 기준)"], "0.00%")
        self.assertTrue(all(r["target"] == CASH and float(r["equity"]) == 10000 for r in rows))
        self.assertAlmostEqual(float(rows[-1]["spy_baseline"]), 500 + 9500 / (1 + COST), places=4)


class FakeBroker:
    def __init__(self):
        self.now = datetime(2025, 1, 6, 9, 33, tzinfo=NY)
        self.position = "QQQ"
        self.orders = {}
        self.accept_then_disconnect = False
        self.posted = []

    def clock(self):
        return self.now, True

    def history(self, day):
        return demo_market()

    def request(self, path, *, params=None, payload=None, allow_missing=False):
        if path == "/v2/account":
            return {"id": "unit-account", "status": "ACTIVE", "cash": "8000", "buying_power": "20000"}
        if path == "/v2/positions":
            return [] if self.position == CASH else [{"symbol": self.position, "side": "long", "qty": "12.25"}]
        if path == "/v2/orders:by_client_order_id":
            return self.orders.get(params["client_order_id"])
        if path == "/v2/orders" and payload is None:
            return [v for v in self.orders.values() if v["status"] in ("new", "partially_filled")]
        if path == "/v2/orders" and payload is not None:
            key = payload["client_order_id"]
            if key in self.orders:
                raise AssertionError("duplicate client order ID")
            self.posted.append(payload)
            self.orders[key] = {"status": "new"}
            if self.accept_then_disconnect:
                self.accept_then_disconnect = False
                raise RuntimeError("연결 끊김")
            return self.orders[key]
        raise AssertionError(path)


class OrderTests(unittest.TestCase):
    def setUp(self):
        self.broker = FakeBroker()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "state.sqlite3"
        self.forecast = patch.object(Market, "predict", return_value={"SPY": .02, "QQQ": 0, "IEF": 0, "IWM": 0})
        self.forecast.start()
        self.addCleanup(self.forecast.stop)

    def step(self):
        # 매번 새 DB 연결을 열어 프로세스 재시작을 재현한다.
        db = database(self.path)
        try:
            return tick(self.broker, db)
        finally:
            db.close()

    def test_disconnect_partial_fill_then_rotation_once(self):
        b = self.broker
        b.accept_then_disconnect = True
        with self.assertRaises(RuntimeError):
            self.step()
        sell = order_id("2025-01-06", "sell", "QQQ")
        buy = order_id("2025-01-06", "buy", "SPY")
        self.assertEqual(b.posted[0]["qty"], "12.25")
        b.orders[sell]["status"] = "partially_filled"
        self.step()
        b.orders[sell]["status"] = "filled"
        self.step()  # 브로커 잔고 미반영
        self.assertEqual(len(b.posted), 1)
        b.position = CASH
        self.step()
        self.assertEqual(b.posted[1]["notional"], "7600.00")
        self.step()
        b.orders[buy]["status"] = "filled"
        b.position = "SPY"
        self.step()
        self.step()
        self.assertEqual(len(b.posted), 2)

    def test_rejection_and_market_window(self):
        b = self.broker
        b.now = b.now.replace(hour=12)
        self.step()
        self.assertFalse(b.posted)
        b.now = b.now.replace(hour=9)
        self.step()
        b.orders[b.posted[0]["client_order_id"]]["status"] = "rejected"
        self.step()
        self.step()
        self.assertEqual(len(b.posted), 1)



class MonthlyReportTests(unittest.TestCase):
    def test_prior_month_baseline_missing_month_and_partial_session(self):
        from scheduled import monthly_report
        from datetime import date
        def at(y, m, d):
            return datetime(y, m, d, 16, tzinfo=NY).timestamp()
        history = {"timestamp": [at(2025, 1, 31), at(2025, 2, 28), at(2025, 4, 30),
                                 at(2025, 5, 1), at(2025, 5, 2)],
                   "equity": [100, 111, 200, 192, 999]}
        report = monthly_report(history, date(2025, 5, 2))
        self.assertIn("+11.00%", report)
        self.assertIn("-4.00%", report)
        self.assertIn("-14.00 pp", report)
        self.assertNotIn("| 2025-04 |", report)
        self.assertIn("Waiting", monthly_report({"timestamp": [], "equity": []}, date.today()))


if __name__ == "__main__":
    unittest.main()
