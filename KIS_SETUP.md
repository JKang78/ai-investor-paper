# 한국투자증권 실전 연결

The model is a locally trained ridge regression using daily prices. KIS provides market data, account information and order execution. No language-model API key is needed.

## Account and first check

1. In the 한국투자 app, open a brokerage account with 해외주식 trading enabled. Complete KIS identity, eligibility and overseas securities agreements yourself. KIS has a separate guardian account-opening process for minors. Confirm API eligibility for your account type with KIS.
2. Apply for the personal KIS Developers **실전투자** Open API for that account. Use a dedicated cash-funded account for this strategy. Start with up to USD 1,000 in available US dollars. Depositing money is a separate decision.
3. In this private repo, open **Settings → Secrets and variables → Actions**. Under **Secrets** add `KIS_APP_KEY`, `KIS_APP_SECRET`, and `KIS_ACCOUNT` (8 account digits + 2 product digits). Enter these only in GitHub's secret fields.
4. Open **Actions → KIS live ETF trader → Run workflow**. A manual run executes tests and, with credentials, reads holdings and prices and produces a signal. It sends zero orders. Before enabling the schedule, check that this read-only run passes on your own account and that KIS permits orders from the runner you intend to use.
5. To activate real orders yourself, set the Actions **variable** `KIS_LIVE_ENABLED` to `true`. Set it to `false` to stop future scheduled runs. If a run is already in progress, cancel it in Actions. Check open orders in KIS separately. Outstanding limit orders can still fill.

## How the $1,000 is used

The strategy starts with a USD 1,000 ledger. On a new entry it limits the purchase to 95% of the smallest of remaining strategy cash, the original USD 1,000 cap and currency-only USD buying power. The order is rounded down to whole shares and bounded by KIS's allowed quantity. If the ETF is too expensive for one share, the bot skips the order. After a loss the ledger shrinks. It reserves 0.5% of fill value on both sides as an estimate for charges. Actual fees vary. Market value can rise above USD 1,000 after purchase.

The schedule checks every five minutes on weekday US market hours. Orders are eligible during 09:30–09:45 New York time on a US trading session. The bot sets buy and sell limits at the previous session's adjusted closing price. A gap can leave a DAY order unfilled. Confirm fills and realized returns in KIS. The model and the 10% monthly research goal have no verified live performance.

The private `kis-live-state` branch stores the session target, recorded strategy cash and shares, plus each pending order intent and broker order number. An intent is committed before submission. After a lost acknowledgement the bot pauses, including on later days. Reconcile the symbol, side, date, limit and quantity in KIS. If KIS accepted it, enter the verified `odno` in the pending record on that branch. If KIS definitively confirms it was never accepted, clear only `pending` and retain the day's `attempted` marker. A full fill or a prior-session partial fill must match KIS holdings before another order. Keep the state branch and avoid manual trading in this account.

[KIS account opening](https://securities.koreainvestment.com/main/mall/opencma/CmaInfo.jsp?cmd=TF02bc000000) · [KIS Developers](https://apiportal.koreainvestment.com/) · [Official US order example](https://github.com/koreainvestment/open-trading-api/blob/main/examples_llm/overseas_stock/order/order.py)
