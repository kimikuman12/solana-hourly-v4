#!/usr/bin/env python3
"""SOLANA HOURLY v4 — defensive regime/momentum bot for agent-fun/bars-replay/v1.

Narrated build steps (hello -> batch -> orders -> bar, repeated):
  1. Read the hello line: capital, symbols, caps, warmup_bars.
  2. On every batch, append each bar close to that symbol's history.
  3. Score every symbol on multi-horizon momentum minus volatility.
  4. Read the market regime from breadth/median trend; scale total
     exposure down hard in a falling market (that is how a long-only
     book beats buy-and-hold), up to ~full in a rising one.
  5. Hold only the top-4 scored symbols, each capped under the 25%
     weight cap, vol-adjusted; rebalance with hysteresis every 4 bars.
  6. Hourly risk exits: trailing stop / momentum-flip sell-all with
     cooldown. Reply with one orders line echoing the batch seq.
Deterministic, stdlib only, no clock/network/random. Orders decided on
bar k fill at bar k+1 open (harness latency), so every signal uses only
closes already seen. Long-only, no leverage.
"""
import json
import math
import sys

MAX_WEIGHT = 0.24          # buffer under the 2500 bps cap
MAX_POSITIONS = 4
SLIPPAGE_BPS = 175
MIN_NOTIONAL = 20_000_000  # $20 in micro-USDC, above the $1 floor
DEFENSIVE = {"SOL": 0.004, "JITOSOL": 0.006, "WETH": 0.004}


def _f(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _ret(closes, n):
    if len(closes) <= n or closes[-1 - n] <= 0:
        return None
    return closes[-1] / closes[-1 - n] - 1.0


def _vol(closes, n=24):
    rets = [math.log(closes[i] / closes[i - 1])
            for i in range(max(1, len(closes) - n), len(closes))
            if closes[i] > 0 and closes[i - 1] > 0]
    if len(rets) < 3:
        return 0.01
    m = sum(rets) / len(rets)
    return max(0.002, math.sqrt(sum((r - m) ** 2 for r in rets) / len(rets)))


def _ema(closes, span):
    if not closes:
        return 0.0
    k = 2.0 / (span + 1.0)
    e = closes[0]
    for c in closes[1:]:
        e += k * (c - e)
    return e


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello.get("symbols", [])]
        self.meta = {s["symbol"]: s for s in hello.get("symbols", [])}
        self.warmup = int(hello.get("warmup_bars", 0) or 0)
        self.quote_scale = int(hello.get("capital", {}).get("quote_scale", 6))
        self.history = {s: [] for s in self.symbols}
        self.peak = {}
        self.cooldown_until = {}
        self.orders_sent = 0
        self.last_rebalance = -99
        self.seq = -1

    def _price(self, bar):
        scale = int(self.meta.get(bar.get("symbol"), {}).get("price_scale", 0))
        return _f(bar.get("c")) / (10 ** scale)

    def _value(self, symbol, qty, closes):
        if not closes:
            return 0.0
        meta = self.meta.get(symbol, {})
        qty_scale = int(meta.get("qty_scale", 0))
        return qty / (10 ** qty_scale) * closes[-1] * (10 ** self.quote_scale)

    def score(self, symbol):
        closes = self.history[symbol]
        if len(closes) < 2:
            return None
        parts, weights = [], []
        for n, w in ((3, 0.30), (6, 0.35), (12, 0.25), (24, 0.10)):
            r = _ret(closes, n)
            if r is not None:
                parts.append(r * w)
                weights.append(w)
        if not parts:
            r = closes[-1] / closes[0] - 1.0 if closes[0] > 0 else 0.0
            parts, weights = [r], [1.0]
        mom = sum(parts) / sum(weights)
        trend = 0.0
        if len(closes) >= 8:
            fast, slow = _ema(closes, 6), _ema(closes, min(18, len(closes)))
            trend = (fast / slow - 1.0) if slow > 0 else 0.0
        vol = _vol(closes)
        return mom + 0.5 * trend - 0.35 * vol + DEFENSIVE.get(symbol, 0.0)

    def desired_weights(self, trade_seq):
        scores = {}
        for s in self.symbols:
            sc = self.score(s)
            if sc is not None and trade_seq >= self.cooldown_until.get(s, -1):
                scores[s] = sc
        if not scores:
            # No history yet (first tradable bar): diversified defensive
            # starter book, 4 names x 15% = 60% exposure.
            starters = [s for s in ("SOL", "JITOSOL", "WETH", "RAY")
                        if s in self.symbols] or self.symbols[:4]
            return {s: 0.15 for s in starters}
        rets12 = sorted(r for s in self.symbols
                        if (r := _ret(self.history[s], 12)) is not None)
        rets6 = sorted(r for s in self.symbols
                       if (r := _ret(self.history[s], 6)) is not None)
        med = rets12[len(rets12) // 2] if rets12 else (
            rets6[len(rets6) // 2] if rets6 else 0.0)
        breadth_src = rets12 or rets6
        breadth = (sum(1 for r in breadth_src if r > 0) / len(breadth_src)
                   if breadth_src else 0.5)
        # Regime exposure: full only when the median name is rising.
        if med >= 0.01:
            exposure = 0.97
        elif med >= 0.0:
            exposure = 0.75 + 22.0 * med
        elif med >= -0.02:
            exposure = 0.45 + 15.0 * med
        elif med >= -0.05:
            exposure = max(0.10, 0.15 + 2.5 * (med + 0.02))
        else:
            exposure = 0.05
        exposure *= 0.55 + 0.45 * breadth
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        picks = [(s, sc) for s, sc in ranked if sc > 0][:MAX_POSITIONS]
        if not picks:
            picks = ranked[:2]
            exposure = min(exposure, 0.20)
        raw = {}
        for s, sc in picks:
            raw[s] = max(sc, 0.001) / _vol(self.history[s])
        total = sum(raw.values()) or 1.0
        weights = {s: exposure * v / total for s, v in raw.items()}
        # Cap each name, redistribute the excess once.
        excess = sum(max(0.0, w - MAX_WEIGHT) for w in weights.values())
        weights = {s: min(w, MAX_WEIGHT) for s, w in weights.items()}
        room = {s: MAX_WEIGHT - w for s, w in weights.items() if w < MAX_WEIGHT}
        if excess > 0 and room:
            add = excess / len(room)
            for s in room:
                weights[s] = min(MAX_WEIGHT, weights[s] + add)
        return weights

    def on_batch(self, batch):
        self.seq = int(batch.get("seq", self.seq + 1))
        for bar in batch.get("bars", []):
            sym = bar.get("symbol")
            if sym in self.history:
                p = self._price(bar)
                if p > 0:
                    self.history[sym].append(p)
        if self.seq < self.warmup:
            return []
        trade_seq = self.seq - self.warmup
        account = batch.get("account", {})
        cash = _f(account.get("cash_quote_units"))
        equity = _f(account.get("equity_quote_units")) or cash
        if equity <= 0:
            return []
        positions = {p["symbol"]: p for p in account.get("positions", [])
                     if int(_f(p.get("qty"))) > 0}
        held_value = {s: self._value(s, _f(p.get("qty")), self.history.get(s, []))
                      for s, p in positions.items()}

        orders = []

        def sell(symbol, qty):
            qty = int(qty)
            if qty > 0:
                orders.append({"side": "sell", "symbol": symbol,
                               "qty": str(qty),
                               "max_slippage_bps": SLIPPAGE_BPS})

        def buy(symbol, notional):
            notional = int(notional)
            if notional >= MIN_NOTIONAL:
                orders.append({"side": "buy", "symbol": symbol,
                               "notional_quote_units": str(notional),
                               "max_slippage_bps": SLIPPAGE_BPS})

        # Step 6: hourly risk exits first.
        stopped = set()
        for sym, pos in sorted(positions.items()):
            closes = self.history.get(sym, [])
            if not closes:
                continue
            self.peak[sym] = max(self.peak.get(sym, closes[-1]), closes[-1])
            drawdown = closes[-1] / self.peak[sym] - 1.0 if self.peak[sym] > 0 else 0.0
            r6 = _ret(closes, 6)
            sc = self.score(sym)
            if drawdown <= -0.05 or (r6 is not None and r6 <= -0.035
                                     and sc is not None and sc < 0):
                sell(sym, _f(pos.get("qty")))
                stopped.add(sym)
                self.cooldown_until[sym] = trade_seq + 6
                self.peak.pop(sym, None)
        if stopped:
            self._tag(orders)
            return orders

        # Rebalance every 4 bars (and on the first tradable bar).
        if trade_seq - self.last_rebalance < 4 and trade_seq != 0:
            # Minimum-trades insurance late in a 72-bar window.
            if trade_seq >= 54 and self.orders_sent < 10:
                for sym in sorted(positions):
                    qty = _f(positions[sym].get("qty"))
                    sell(sym, qty * 0.10)
                    break
                self._tag(orders)
            return orders

        self.last_rebalance = trade_seq
        desired = self.desired_weights(trade_seq)
        # Sells: names no longer desired, or overweight by >5% of equity.
        for sym, pos in sorted(positions.items()):
            qty = _f(pos.get("qty"))
            cur_w = held_value.get(sym, 0.0) / equity
            want_w = desired.get(sym, 0.0)
            if want_w <= 0.0:
                sell(sym, qty)
                self.peak.pop(sym, None)
            elif cur_w - want_w > 0.08:
                sell(sym, qty * (cur_w - want_w) / cur_w)
        # Buys: underweight desired names, limited to cash on hand
        # (same-reply sell proceeds do not fund buys) and the cap.
        spendable = cash * 0.995
        for sym in sorted(desired, key=lambda s: -desired[s]):
            cur = held_value.get(sym, 0.0)
            target = min(desired[sym] * equity, MAX_WEIGHT * equity)
            gap = target - cur
            if gap > 0.06 * equity and spendable >= MIN_NOTIONAL:
                amount = min(gap, spendable)
                buy(sym, amount)
                spendable -= amount
        self._tag(orders)
        return orders[:16]

    def _tag(self, orders):
        for i, o in enumerate(orders):
            o["client_id"] = f"v4-{self.seq}-{i}"
            # Canonical key order: side, client_id, symbol, amount, bps.
            orders[i] = {k: o[k] for k in
                         ("side", "client_id", "symbol",
                          "notional_quote_units" if o["side"] == "buy" else "qty",
                          "max_slippage_bps")}
        self.orders_sent += len(orders)


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            try:
                orders = bot.on_batch(msg)
            except Exception:
                orders = []
            out.write(json.dumps(
                {"type": "reply", "seq": msg.get("seq", 0), "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
