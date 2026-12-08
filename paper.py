"""Alpaca 모의계좌 전용. 모든 주문은 고정된 paper-api 주소로 보낸다."""
import json
import os
import sqlite3
import time
from datetime import date, datetime, time as clock_time, timedelta
from decimal import Decimal, ROUND_DOWN
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from model import ALLOCATION, CASH, SYMBOLS, market_from_rows, select

PAPER = "https://paper-api.alpaca.markets"
DATA = "https://data.alpaca.markets"
NY = ZoneInfo("America/New_York")
DEAD = {"canceled", "expired", "rejected", "suspended", "replaced", "done_for_day"}


class Broker:
    def __init__(self):
        key = os.getenv("APCA_API_KEY_ID")
        secret = os.getenv("APCA_API_SECRET_KEY")
        if not key or not secret:
            raise ValueError("Alpaca 모의계좌 키를 APCA_API_KEY_ID와 APCA_API_SECRET_KEY에 설정하세요.")
        self.headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}

    def request(self, path, *, params=None, payload=None, data=False, allow_missing=False):
        url = (DATA if data else PAPER) + path
        if params:
            url += "?" + urlencode(params)
        req = Request(url, headers={**self.headers, "Content-Type": "application/json"},
                      data=None if payload is None else json.dumps(payload).encode())
        try:
            with urlopen(req, timeout=15) as reply:
                return json.load(reply)
        except HTTPError as err:
            if err.code == 404 and allow_missing:
                return None
            try:
                message = json.loads(err.read(4096)).get("message", "")
            except (ValueError, AttributeError):
                message = ""
            raise RuntimeError(f"Alpaca HTTP {err.code} ({path}) {message}") from None
        except (URLError, TimeoutError, OSError) as err:
            raise RuntimeError(f"Alpaca 연결 실패 ({path}): {err}") from None

    def history(self, today, days=620):
        start = today - timedelta(days=days)
        end = today - timedelta(days=1)
        sessions = self.request("/v2/calendar", params={"start": start, "end": end})
        expected = sorted(date.fromisoformat(row["date"]) for row in sessions)
        last_second = datetime.combine(end, clock_time(23, 59, 59), NY)
        params = {"symbols": ",".join(SYMBOLS), "timeframe": "1Day",
                  "start": start.isoformat(), "end": last_second.isoformat(),
                  "limit": 10000, "adjustment": "split", "feed": "iex"}
        rows = []
        seen_tokens = set()
        while True:
            page = self.request("/v2/stocks/bars", params=params, data=True)
            for symbol, bars in (page["bars"] or {}).items():
                for bar in bars:
                    day = datetime.fromisoformat(bar["t"].replace("Z", "+00:00")).astimezone(NY).date()
                    if start <= day < today:
                        rows.append((day.isoformat(), symbol, bar["o"], bar["c"]))
            token = page.get("next_page_token")
            if not token:
                break
            if token in seen_tokens:
                raise ValueError("시세 페이지 토큰이 반복됐습니다.")
            seen_tokens.add(token)
            params["page_token"] = token
        market = market_from_rows(rows)
        if market.dates != expected:
            raise ValueError("시세 날짜와 미국 거래소 달력이 다릅니다. 데이터 누락을 확인하세요.")
        return market

    def clock(self):
        row = self.request("/v2/clock")
        now = datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")).astimezone(NY)
        return now, bool(row["is_open"])


def active_window(now, is_open):
    return is_open and clock_time(9, 30) <= now.time() < clock_time(9, 45)


def get_position(broker):
    positions = broker.request("/v2/positions")
    if not positions:
        return CASH, "0"
    if len(positions) != 1:
        raise ValueError("전용 모의계좌에 복수 포지션이 있습니다. 주문을 보류합니다.")
    pos = positions[0]
    if pos["symbol"] not in SYMBOLS or pos["side"] != "long" or Decimal(pos["qty"]) <= 0:
        raise ValueError("전용 모의계좌의 보유 종목 또는 방향을 확인하세요.")
    return pos["symbol"], pos["qty"]


def order_id(day, side, symbol):
    return f"aietf-v1-{day}-{side}-{symbol}"


def order_status(broker, order_key):
    order = broker.request("/v2/orders:by_client_order_id", params={"client_order_id": order_key},
                           allow_missing=True)
    return order["status"] if order else None


def send_order(broker, day, side, symbol, **size):
    now, is_open = broker.clock()
    if now.date().isoformat() != day or not active_window(now, is_open):
        return False, "주문 시간 종료"
    req = {"symbol": symbol, "side": side, "type": "market", "time_in_force": "day",
           "client_order_id": order_id(day, side, symbol), **size}
    reply = broker.request("/v2/orders", payload=req)
    return False, f"{side} {symbol} {size} ({reply['status']})"


def execute_plan(broker, day, previous, target):
    # 한 번 호출할 때 주문 한 건까지만 전송. 매도 체결 및 포지션 반영 후에만 신규 매수.
    if broker.request("/v2/orders", params={"status": "open", "limit": 1}):
        return False, "미체결 주문 대기"
    holding, qty = get_position(broker)
    if previous == target:
        return True, f"보유 유지: {holding}" if holding == target else "계좌 변동 감지. 당일 중지"
    if previous != CASH:
        status = order_status(broker, order_id(day, "sell", previous))
        if status in DEAD:
            return True, f"매도 종료 ({status}). 당일 추가 주문 중지"
        if status is None:
            if holding != previous:
                return True, "기존 포지션 변동 감지. 당일 중지"
            return send_order(broker, day, "sell", previous, qty=qty)
        if status != "filled" or holding == previous:
            return False, "매도 체결 또는 잔고 반영 대기"
    if target == CASH:
        return True, "현금 보유" if holding == CASH else "계좌 변동 감지. 당일 중지"
    status = order_status(broker, order_id(day, "buy", target))
    if status in DEAD:
        return True, f"매수 종료 ({status}). 당일 추가 주문 중지"
    if status == "filled" and holding == target:
        return True, f"{target} 매수 체결 확인"
    if status is not None:
        return False, "매수 체결 또는 잔고 반영 대기"
    if holding != CASH:
        return True, "예상하지 않은 포지션이 있어 당일 중지"
    acct = broker.request("/v2/account")
    funds = min(Decimal(acct["cash"]), Decimal(acct["buying_power"]))
    amount = (funds * Decimal(str(ALLOCATION))).quantize(Decimal("0.01"), rounding=ROUND_DOWN)
    if amount < 1:
        return True, "주문 가능 금액 부족"
    return send_order(broker, day, "buy", target, notional=str(amount))


def database(path):
    db = sqlite3.connect(path, timeout=30)
    db.execute("""CREATE TABLE IF NOT EXISTS plans (
                  account TEXT, day TEXT, previous TEXT, target TEXT, forecasts TEXT,
                  done INTEGER DEFAULT 0, status TEXT DEFAULT '', PRIMARY KEY(account, day))""")
    return db


def tick(broker, db):
    now, is_open = broker.clock()
    if not active_window(now, is_open):
        return "주문 시간 외", 120
    day = now.date().isoformat()
    acct = broker.request("/v2/account")
    if (acct.get("trading_blocked") or acct.get("account_blocked") or
            acct.get("trade_suspended_by_user") or acct.get("status") != "ACTIVE"):
        return "모의계좌 주문 불가 상태", 60
    account = acct["id"]
    # 독립 실행 두 개가 겹쳐도 최초 목표를 한 번만 저장하고, 주문 전에 커밋한다.
    with db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT previous,target,done,status FROM plans WHERE account=? AND day=?",
                         (account, day)).fetchone()
        if row is None:
            if broker.request("/v2/orders", params={"status": "open", "limit": 1}):
                return "기존 미체결 주문 대기", 20
            previous, _ = get_position(broker)
            market = broker.history(now.date())
            predictions = market.predict(len(market.dates) - 1)
            target, _ = select(predictions, previous)
            db.execute("INSERT INTO plans(account,day,previous,target,forecasts) VALUES (?,?,?,?,?)",
                       (account, day, previous, target, json.dumps(predictions)))
            print(f"{day} {previous} → {target} | 예측: " +
                  ", ".join(f"{s} {p:+.3%}" for s, p in predictions.items()), flush=True)
        else:
            previous, target, done, message = row
            if done:
                return message, 120
    with db:
        db.execute("BEGIN IMMEDIATE")
        done, message = db.execute("SELECT done,status FROM plans WHERE account=? AND day=?",
                                   (account, day)).fetchone()
        if not done:
            done, message = execute_plan(broker, day, previous, target)
            db.execute("UPDATE plans SET done=?,status=? WHERE account=? AND day=?",
                       (done, message, account, day))
    return message, 120 if done else 15


def run_service(broker, db_path):
    db = database(db_path)
    last = None
    print("미국 동부 09:30~09:45에 자동 모의주문. 종료: Ctrl+C", flush=True)
    try:
        while True:
            try:
                message, delay = tick(broker, db)
            except (RuntimeError, ValueError, sqlite3.Error, KeyError) as err:
                message, delay = str(err), 30
            if message != last:
                print(datetime.now(NY).isoformat(timespec="seconds"), message, flush=True)
                last = message
            time.sleep(delay)
    finally:
        db.close()
