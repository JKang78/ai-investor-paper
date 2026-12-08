import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kis_live import NY, OrderRejected, entry_quantity, settle, submit_once


class LiveOrderTests(unittest.TestCase):
    def setUp(self):
        self.broker = Mock()
        self.store = SimpleNamespace(data={"pending": None, "attempted": [], "cash": "1000", "shares": {}}, save=Mock())
        self.intent = {"date": "2026-06-01", "side": "buy", "symbol": "SPY", "qty": 1, "price": "600"}
        self.clock = patch("kis_live.datetime", wraps=datetime)
        clock = self.clock.start()
        clock.now.return_value = datetime(2026, 6, 1, 9, 32, tzinfo=NY)
        self.addCleanup(self.clock.stop)

    def test_budget_counts_losses_and_cash_and_whole_shares(self):
        for cash, power, max_qty, price, expected in [
            (10000, 10000, 500, 100, 9), (500, 10000, 500, 100, 4),
            (1000, 150, 500, 100, 1), (1000, 1000, 0, 100, 0), (1000, 1000, 2, 1500, 0)
        ]:
            self.assertEqual(entry_quantity(*map(Decimal, (cash, power, max_qty, price))), expected)

    def test_unknown_acceptance_and_journal_failure(self):
        self.store.save.side_effect = RuntimeError("remote journal unavailable")
        with self.assertRaises(RuntimeError):
            submit_once(self.broker, self.store, self.intent)
        self.broker.submit.assert_not_called()

    def test_timeout_never_replays_order(self):
        self.broker.submit.side_effect = TimeoutError()
        with self.assertRaises(TimeoutError):
            submit_once(self.broker, self.store, self.intent)
        submit_once(self.broker, self.store, self.intent)
        with self.assertRaisesRegex(RuntimeError, "Uncertain"):
            settle(self.broker, self.store, date(2026, 6, 2))
        self.broker.submit.assert_called_once()

    def test_confirmed_rejection_and_fill(self):
        self.broker.submit.side_effect = OrderRejected("declined")
        with self.assertRaises(OrderRejected):
            submit_once(self.broker, self.store, self.intent)
        submit_once(self.broker, self.store, self.intent)
        self.broker.submit.assert_called_once()
        self.store.data["pending"] = {**self.intent, "odno": "001"}
        self.broker.receipt.return_value = {"ft_ccld_qty": "1", "ft_ccld_amt3": "599"}
        self.broker.open_orders.return_value = []
        self.broker.positions.return_value = {}
        self.assertFalse(settle(self.broker, self.store, date(2026, 6, 1)))
        self.broker.positions.return_value = {"SPY": Decimal(1)}
        self.assertTrue(settle(self.broker, self.store, date(2026, 6, 1)))
        self.assertEqual(self.store.data["shares"], {"SPY": "1"})
        self.assertEqual(Decimal(self.store.data["cash"]), Decimal("398.005"))

    def test_partial_fill_waits_until_closed(self):
        self.store.data["pending"] = {**self.intent, "qty": 2, "odno": "002"}
        self.broker.receipt.return_value = {"ft_ccld_qty": "1", "ft_ccld_amt3": "400"}
        self.broker.open_orders.return_value = [{"odno": "002"}]
        self.assertFalse(settle(self.broker, self.store, date(2026, 6, 1)))
        self.broker.open_orders.return_value = []
        self.assertFalse(settle(self.broker, self.store, date(2026, 6, 1)))
        self.broker.positions.return_value = {"SPY": Decimal(1)}
        self.assertTrue(settle(self.broker, self.store, date(2026, 6, 2)))


if __name__ == "__main__":
    unittest.main()
