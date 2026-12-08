"""KIS US ETF executor. Running without --submit performs a read-only preview."""
import argparse
import hashlib
import json
import os
import tempfile
import time
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from model import CASH, SYMBOLS, market_from_rows, select
from paper import NY, active_window
from scheduled import git, summarize

CAPITAL = Decimal("1000.00")
CENT = Decimal(".01")
BRANCH = "kis-live-state"
MARKETS = {"SPY": ("AMS", "AMEX"), "IWM": ("AMS", "AMEX"),
           "QQQ": ("NAS", "NASD"), "IEF": ("NAS", "NASD")}
TRADING = "/uapi/overseas-stock/v1/trading/"


def num(v):
    value = Decimal(str(v))
    if not value.is_finite() or value < 0:
        raise ValueError("Invalid broker quantity, price or amount.")
    return value


def entry_quantity(cash, power, max_qty, price):
    # Currency-only buying power. Keep 5% for fees, charges and spend rounding.
    allowed = max(Decimal(0), min(CAPITAL, cash, power)) * Decimal(".95")
    return int(min(allowed // price, max_qty))


def exchange_days(today):
    import exchange_calendars
    cal = exchange_calendars.get_calendar("XNYS")
    return [t.date() for t in cal.sessions_in_range(str(today - timedelta(days=500)), str(today))]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OrderRejected(RuntimeError):
    pass


class KIS:
    def __init__(self):
        self.opener = build_opener(NoRedirect)
        self.key = os.environ["KIS_APP_KEY"]
        self.secret = os.environ["KIS_APP_SECRET"]
        account = os.environ["KIS_ACCOUNT"].replace("-", "").strip()
        if not (account.isascii() and account.isdigit() and len(account) == 10):
            raise ValueError("KIS_ACCOUNT must contain the eight account and two product digits.")
        self.account = {"CANO": account[:8], "ACNT_PRDT_CD": account[8:]}
        self.tag = hashlib.sha256(("kis-live:" + account).encode()).hexdigest()[:24]
        self.token = self.http("/oauth2/tokenP", body={"grant_type": "client_credentials",
                               "appkey": self.key, "appsecret": self.secret})[0]["access_token"]

    def http(self, path, tr="", *, query=None, body=None, continuation=""):
        url = "https://openapi.koreainvestment.com:9443" + path
        if query:
            url += "?" + urlencode(query)
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if tr:
            headers.update({"authorization": "Bearer " + self.token, "appkey": self.key,
                            "appsecret": self.secret, "tr_id": tr, "custtype": "P",
                            "tr_cont": continuation})
        req = Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
        # KIS limits consecutive requests. Never replay an order POST on a timeout.
        time.sleep(0.65)
        try:
            with self.opener.open(req, timeout=15) as response:
                doc = json.load(response)
                cont = response.headers.get("tr_cont", "")
        except (HTTPError, URLError, TimeoutError, OSError):
            raise RuntimeError(f"KIS request failed at {path}. Check the broker before retrying any order.") from None
        if tr and doc.get("rt_cd") != "0":
            error = OrderRejected if path == TRADING + "order" and doc.get("rt_cd") == "1" else RuntimeError
            raise error(f"KIS rejected {path} ({doc.get('msg_cd', 'unknown code')}).")
        return doc, cont

    def rows(self, endpoint, tr, params, field):
        query = {**self.account, **params, "CTX_AREA_FK200": "", "CTX_AREA_NK200": ""}
        result, seen, more = [], set(), ""
        while True:
            doc, cont = self.http(TRADING + endpoint, tr, query=query, continuation=more)
            items = doc[field]
            if not isinstance(items, list):
                raise ValueError("Incomplete KIS response.")
            result.extend(items)
            if cont not in ("F", "M"):
                return result
            cursor = (doc["ctx_area_fk200"], doc["ctx_area_nk200"])
            if cursor in seen:
                raise ValueError("Repeated KIS continuation cursor.")
            seen.add(cursor)
            query.update(CTX_AREA_FK200=cursor[0], CTX_AREA_NK200=cursor[1])
            more = "N"

    def positions(self):
        rows = self.rows("inquire-balance", "TTTS3012R", {"OVRS_EXCG_CD": "NASD",
                         "TR_CRCY_CD": "USD"}, "output1")
        positions = {}
        for row in rows:
            symbol, qty = row["ovrs_pdno"], num(row["ovrs_cblc_qty"])
            if qty:
                if symbol in positions or symbol not in SYMBOLS:
                    raise ValueError("The live strategy requires a dedicated US ETF account.")
                positions[symbol] = qty
        return positions

    def open_orders(self):
        return self.rows("inquire-nccs", "TTTS3018R", {"OVRS_EXCG_CD": "NASD", "SORT_SQN": "DS"}, "output")

    def history(self, sessions):
        wanted = set(sessions[-278:])
        rows = []
        for symbol, (feed, _) in MARKETS.items():
            end = max(wanted)
            values = {}
            while end >= min(wanted):
                doc, _ = self.http("/uapi/overseas-price/v1/quotations/dailyprice", "HHDFS76240000",
                                   query={"AUTH": "", "EXCD": feed, "SYMB": symbol, "GUBN": "0",
                                          "BYMD": end.strftime("%Y%m%d"), "MODP": "1"})
                batch = {datetime.strptime(r["xymd"], "%Y%m%d").date(): r
                         for r in doc["output2"] if r.get("xymd")}
                if not batch or min(batch) > end:
                    raise ValueError(f"Incomplete historical prices for {symbol}.")
                values.update(batch)
                end = min(batch) - timedelta(days=1)
            if not wanted.issubset(values):
                raise ValueError(f"US trading sessions missing for {symbol}.")
            rows.extend((str(d), symbol, values[d]["open"], values[d]["clos"]) for d in wanted)
        return market_from_rows(rows)

    def buying_power(self, symbol, price):
        doc, _ = self.http(TRADING + "inquire-psamount", "TTTS3007R",
                           query={**self.account, "OVRS_EXCG_CD": MARKETS[symbol][1],
                                  "OVRS_ORD_UNPR": str(price), "ITEM_CD": symbol})
        out = doc["output"]
        if out["tr_crcy_cd"] != "USD":
            raise ValueError("Expected USD buying power.")
        return num(out["ovrs_ord_psbl_amt"]), num(out["max_ord_psbl_qty"])

    def receipt(self, pending, today):
        start = date.fromisoformat(pending["date"]) - timedelta(days=1)
        end = min(today + timedelta(days=1), start + timedelta(days=7))
        rows = self.rows("inquire-ccnl", "TTTS3035R",
                         {"PDNO": pending["symbol"], "ORD_STRT_DT": start.strftime("%Y%m%d"),
                          "ORD_END_DT": end.strftime("%Y%m%d"), "SLL_BUY_DVSN": "00",
                          "CCLD_NCCS_DVSN": "00", "OVRS_EXCG_CD": "NASD", "SORT_SQN": "DS",
                          "ORD_DT": "", "ORD_GNO_BRNO": "", "ODNO": ""}, "output")
        matches = [r for r in rows if r["odno"] == pending["odno"]
                   and r["pdno"] == pending["symbol"] and r["sll_buy_dvsn_cd"] ==
                   ("02" if pending["side"] == "buy" else "01")
                   and num(r["ft_ord_qty"]) == pending["qty"]
                   and num(r["ft_ord_unpr3"]) == num(pending["price"])]
        if len(matches) != 1:
            raise RuntimeError("Could not uniquely reconcile the broker receipt. No new order.")
        return matches[0]

    def submit(self, intent):
        side = intent["side"]
        body = {**self.account, "OVRS_EXCG_CD": MARKETS[intent["symbol"]][1], "PDNO": intent["symbol"],
                "ORD_QTY": str(intent["qty"]), "OVRS_ORD_UNPR": intent["price"], "ORD_DVSN": "00",
                "SLL_TYPE": "00" if side == "sell" else "", "CTAC_TLNO": "",
                "MGCO_APTM_ODNO": "", "ORD_SVR_DVSN_CD": "0"}
        doc, _ = self.http(TRADING + "order", "TTTT1002U" if side == "buy" else "TTTT1006U", body=body)
        number = doc["output"].get("ODNO") or doc["output"].get("odno")
        if not number:
            raise RuntimeError("No confirmed KIS order number.")
        return number


class Journal:
    """The remote branch is the checkpoint, so a fresh Actions runner can recover."""
    def __init__(self, folder, account_tag):
        rc = git("ls-remote", "--exit-code", "--heads", "origin", BRANCH, check=False)
        if rc == 0:
            git("fetch", "--depth=1", "origin", f"refs/heads/{BRANCH}")
            git("worktree", "add", "--detach", str(folder), "FETCH_HEAD")
        elif rc == 2:
            git("worktree", "add", "--detach", str(folder), "HEAD")
            git("switch", "--orphan", BRANCH, cwd=folder)
        else:
            raise RuntimeError("Cannot verify the live journal.")
        self.path = folder / (account_tag + ".json")
        self.data = json.loads(self.path.read_text()) if self.path.is_file() else {
            "cash": str(CAPITAL), "shares": {}, "plan": {}, "pending": None, "attempted": []}

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=2) + "\n")
        cwd = self.path.parent
        git("add", self.path.name, cwd=cwd)
        git("-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
            "commit", "-m", "Checkpoint KIS strategy state", cwd=cwd)
        git("push", "origin", f"HEAD:refs/heads/{BRANCH}", cwd=cwd)


def settle(broker, store, today):
    data = store.data
    pending = data["pending"]
    if not pending:
        return True
    if not pending.get("odno"):
        raise RuntimeError("Uncertain submission. Match the order in KIS before editing the journal.")
    receipt = broker.receipt(pending, today)
    if any(r["odno"] == pending["odno"] for r in broker.open_orders()):
        return False
    filled = num(receipt["ft_ccld_qty"])
    if filled > pending["qty"]:
        raise ValueError("Fill exceeds the submitted quantity.")
    # Intraday partial/zero without an open-order row can be a transient snapshot.
    if filled != pending["qty"] and str(today) <= pending["date"]:
        return False
    amount = num(receipt["ft_ccld_amt3"] or "0")
    if (filled > 0) != (amount > 0):
        raise ValueError("Fill amount and quantity disagree.")
    shares = {s: num(q) for s, q in data["shares"].items()}
    sign = 1 if pending["side"] == "buy" else -1
    symbol = pending["symbol"]
    shares[symbol] = shares.get(symbol, Decimal(0)) + sign * filled
    if shares[symbol] < 0:
        raise ValueError("Unexpected short position.")
    shares = {s: q for s, q in shares.items() if q}
    if broker.positions() != shares:
        return False
    # Reserve 0.5% on each fill toward brokerage charges; the cash-power query
    # separately limits every entry to USD the broker currently allows.
    data["cash"] = str(Decimal(data["cash"]) - sign * amount - amount * Decimal(".005"))
    data["shares"] = {s: str(q) for s, q in shares.items()}
    data["pending"] = None
    store.save()
    return True


def submit_once(broker, store, intent):
    # This durable no-replay marker precedes the POST. Never infer non-acceptance from a timeout.
    data = store.data
    key = intent["date"] + "/" + intent["side"]
    if key in data["attempted"] or data["pending"]:
        return
    data["attempted"].append(key)
    data["pending"] = intent.copy()
    store.save()
    fresh = datetime.now(NY)
    if fresh.date().isoformat() != intent["date"] or not active_window(fresh, True):
        data["pending"] = None
        store.save()
        return
    try:
        number = broker.submit(intent)
    except OrderRejected:
        data["pending"] = None
        store.save()
        raise
    data["pending"]["odno"] = number
    store.save()


def run(submit):
    if submit and os.getenv("KIS_LIVE_ENABLED") != "true":
        raise ValueError("KIS_LIVE_ENABLED must be explicitly set for real orders.")
    now = datetime.now(NY)
    today = now.date()
    sessions = exchange_days(today)
    broker = KIS()
    if not submit:
        positions = broker.positions()
        market = broker.history([s for s in sessions if s < today])
        if len(positions) > 1:
            raise ValueError("Multiple positions in dedicated account.")
        target, _ = select(market.predict(len(market.dates) - 1), next(iter(positions), CASH))
        if target != CASH:
            idx = SYMBOLS.index(target)
            broker.buying_power(target, num(market.closes[-1, idx]).quantize(CENT))
        summarize(f"KIS read-only check passed. Signal through {market.dates[-1]}: {target}. Starting capital $1,000.")
        return
    if today not in sessions:
        return
    with tempfile.TemporaryDirectory() as tmp:
        store = Journal(Path(tmp) / "state", broker.tag)
        data = store.data
        if not settle(broker, store, today):
            summarize("Waiting for a verified KIS fill and matching holdings.")
            return
        if not active_window(now, True) or broker.open_orders():
            return
        positions = broker.positions()
        if positions != {s: num(q) for s, q in data["shares"].items()} or len(positions) > 1:
            raise ValueError("Account holdings differ from bot-owned shares. No live order.")
        held = next(iter(positions), CASH)
        plan = data["plan"]
        if plan.get("date") != str(today):
            market = broker.history([s for s in sessions if s < today])
            target, _ = select(market.predict(len(market.dates) - 1), held)
            plan = {"date": str(today), "target": target, "prices": {
                s: str(num(v).quantize(CENT)) for s, v in zip(SYMBOLS, market.closes[-1])}}
            data.update(plan=plan, attempted=[])
            store.save()
        target = plan["target"]
        summarize(f"KIS daily target: {target}.")
        if target == held:
            return
        side, symbol = ("buy", target) if held == CASH else ("sell", held)
        price = num(plan["prices"][symbol])
        if price <= 0:
            raise ValueError("Invalid US limit price.")
        if side == "buy":
            power, max_qty = broker.buying_power(symbol, price)
            qty = entry_quantity(Decimal(data["cash"]), power, max_qty, price)
        else:
            qty = int(positions[symbol])
            if qty != positions[symbol]:
                raise ValueError("Unexpected fractional holding.")
        if qty:
            submit_once(broker, store, {"date": str(today), "side": side, "symbol": symbol,
                                        "qty": qty, "price": str(price)})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submit", action="store_true", help="Enable real orders when explicitly armed.")
    run(parser.parse_args().submit)
