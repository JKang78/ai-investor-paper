"""Run one bounded GitHub Actions paper-trading check."""
import hashlib
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from model import select
from paper import Broker, NY, active_window, execute_plan, get_position

TARGET = Decimal("0.10")
BRANCH = "paper-state"


def git(*args, cwd=None, check=True):
    return subprocess.run(["git", *args], cwd=cwd, check=check).returncode


def checkout_state(path):
    result = git("ls-remote", "--exit-code", "--heads", "origin", BRANCH, check=False)
    if result == 0:
        git("fetch", "--depth=1", "origin", f"refs/heads/{BRANCH}")
        git("worktree", "add", "--detach", str(path), "FETCH_HEAD")
    elif result == 2:  # Git distinguishes an absent ref from a network/auth error.
        git("worktree", "add", "--detach", str(path), "HEAD")
        git("switch", "--orphan", BRANCH, cwd=path)
    else:
        raise RuntimeError("Unable to read the private state branch.")


def load_plan(broker, account, day, state):
    account_tag = hashlib.sha256(account.encode()).hexdigest()[:24]
    path = state / account_tag / f"{day}.json"
    if path.exists():
        return json.loads(path.read_text())
    if broker.request("/v2/orders", params={"status": "open", "limit": 1}):
        return None
    holding, _ = get_position(broker)
    market = broker.history(day)
    forecasts = market.predict(len(market.dates) - 1)
    target, _ = select(forecasts, holding)
    plan = {"previous": holding, "target": target, "signal_date": str(market.dates[-1]),
            "forecasts": forecasts}
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(plan, indent=2) + "\n")
    git("add", str(path.relative_to(state)), cwd=state)
    git("-c", "user.name=github-actions[bot]", "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "-m", f"Paper plan for {day}", cwd=state)
    # A failed or contested write aborts before any order reaches Alpaca.
    git("push", "origin", f"HEAD:refs/heads/{BRANCH}", cwd=state)
    return plan


def monthly_report(history, today):
    """Completed-session equity changes for an unfunded/undisturbed dedicated account."""
    months = {}
    for ts, raw in sorted(zip(history["timestamp"], history["equity"])):
        day = datetime.fromtimestamp(ts, NY).date()
        if day >= today or raw is None:
            continue
        value = Decimal(str(raw))
        if value.is_finite() and value > 0:
            months[day.strftime("%Y-%m")] = (day, value)
    lines = ["### Paper account equity return through the last available prior session",
             "10% calendar-month target. Dedicated account, no external cash flows or resets.",
             "", "| Month | Through | Return | Gap to 10% |", "|---|---|---:|---:|"]
    reported = 0
    previous = None
    for month, (day, value) in months.items():
        index = day.year * 12 + day.month
        if previous and index == previous[0] + 1:
            result = value / previous[1] - 1
            label = " (MTD)" if month == today.strftime("%Y-%m") else ""
            lines.append(f"| {month}{label} | {day} | {result:+.2%} | {(result - TARGET)*100:+.2f} pp |")
            reported += 1
        previous = (index, value)
    if not reported:
        lines.append("\nWaiting for a previous month-end baseline and a later completed session.")
    return "\n".join(lines)


def summarize(message):
    print(message, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            print(message, file=f)


def run():
    broker = Broker()
    now, is_open = broker.clock()
    today = now.date()
    if active_window(now, is_open):
        acct = broker.request("/v2/account")
        if (acct.get("trading_blocked") or acct.get("account_blocked") or
                acct.get("trade_suspended_by_user") or acct["status"] != "ACTIVE"):
            raise RuntimeError("Paper account is blocked for trading.")
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "state"
            checkout_state(state)
            plan = load_plan(broker, acct["id"], today, state)
            if plan:
                summarize(f"Daily paper target for {today}: **{plan['target']}**")
                # Check for fills within this run and resume from the same saved
                # plan/order IDs if GitHub starts another runner or kills this one.
                for attempt in range(3):
                    done, msg = execute_plan(broker, str(today), plan["previous"], plan["target"])
                    print(msg, flush=True)
                    if done or attempt == 2:
                        break
                    time.sleep(8)
            else:
                summarize("Waiting for an existing paper order to settle.")
    else:
        summarize(f"Checked {now:%Y-%m-%d %H:%M %Z}. Outside the daily order window.")
    history = broker.request("/v2/account/portfolio/history",
                             params={"period": "3M", "timeframe": "1D"})
    summarize(monthly_report(history, today))


if __name__ == "__main__":
    run()
