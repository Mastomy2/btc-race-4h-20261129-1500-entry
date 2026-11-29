"""cbBTC 1-minute scalp bot for make.fun btc-race-4h-20261129-1500.

Speaks agent-fun/bars-replay/v1 (NDJSON stdin/stdout) through the vendored
kit shim. Long only, one symbol (CBBTC), $1,000 paper capital, no leverage.

Structure (tuned on the frozen dev window with a local replay of the kit
harness; dev +$1.02, 118 trades, max drawdown 0.78% in simulation):
  * The single harness position is sliced into virtual $110 units (9 max).
    $110 keeps every partial sell above the $100 minimum notional even
    after a stop-loss, so no exit is ever rejected for below_min_notional.
  * A units: range buys. Buy near the running low of the window (within
    20 bps, low untouched for 5 bars, close ticking up) or 40 bps below the
    cheapest open unit, after a 90-bar warm-up so the range is real, never
    while the 30-bar return is under -50 bps. Exit at +60 bps, stop -150
    bps, trailing stop 25 bps once +30 bps is banked, or after 150 bars
    below entry. At most 8 A units, so a slot stays free for scalps.
  * B units: EMA-8 dip scalps. Buy 12 bps under EMA-8 while the close is
    above EMA-120 and not falling, ticking up. Exit at +50 bps, stop
    -30 bps, or after 20 bars.
  * P units (pacer): the race guardrail needs at least 20 trades per
    240-bar window. When the trailing-240-bar trade count is short and the
    bars left are at most 4x the shortfall (from bar 120 of a chunk), buy
    on a tick-up and exit at +/-15 bps or after 2 bars. A forced trade
    costs about $0.15, far cheaper than missing the guardrail.
  * One order per reply at most; a sell is only sent when its value at the
    latest close is at least the $100 minimum notional, or it empties the
    whole position.

All decisions use only the bars the harness has sent (closes); no wall
clock, no randomness, no files, no network. EMAs seed at the first close,
so two runs on the same bars give byte-identical replies.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars  # noqa: E402

SYMBOL = "CBBTC"

# --- tunable parameters (tuned on the dev window, see docstring) ---
UNIT_USD = 110.0            # notional per virtual unit (min notional is $100)
MAX_UNITS = 9               # virtual units at most
MAX_A_UNITS = 8             # A units at most (reserve a slot for B/P)
BUY_MGN_BPS = 20            # near-low tolerance
CONFIRM_BARS = 5            # bars since the running low was set (2 while pacing)
STEP_BPS = 40               # step-down from the cheapest open unit
TP_A_BPS = 60
SL_A_BPS = 150
ARM_BPS = 30                # trailing stop arms once the peak is +30 bps
TRAIL_BPS = 25
MAXHOLD_A = 150
DIP_B_BPS = 12              # dip under EMA-8 for a B buy
TP_B_BPS = 50
SL_B_BPS = 30
MAXHOLD_B = 20
FALL_BPS = 50               # 30-bar return under -50 bps means falling
FALL_BARS = 30
EMA_FAST = 8
EMA_SLOW = 120
ADELAY_BARS = 90            # no A buys in the first 90 bars of a window
COOL_BARS = 3               # bars between buys (1 while pacing)
PACER_FROM = 120            # pacer may fire from this chunk position
PACER_URGENCY = 4           # fire when bars_left <= shortfall * 4
TP_P_BPS = 15
SL_P_BPS = 15
MAXHOLD_P = 2
GUARDRAIL_TRADES = 20
CHUNK_BARS = 240
MAX_SLIPPAGE_BPS = 300


class Ema:
    """EMA seeded at the first close, alpha 2/(span+1)."""

    def __init__(self, span):
        self.alpha = 2.0 / (span + 1)
        self.value = None

    def push(self, close):
        if self.value is None:
            self.value = close
        else:
            self.value += self.alpha * (close - self.value)


class Unit:
    """One virtual $110 slice of the single CBBTC position."""

    __slots__ = ("qty", "entry", "peak", "born", "kind")

    def __init__(self, qty, entry, born, kind):
        self.qty = qty            # raw qty units (qty_scale)
        self.entry = entry        # fill price, USDC
        self.peak = entry         # highest close since entry, USDC
        self.born = born          # seq of the fill bar
        self.kind = kind          # 'A', 'B' or 'P'


class Bot:
    def __init__(self):
        self.closes = []          # closes, USDC, oldest first
        self.fast = Ema(EMA_FAST)
        self.slow = Ema(EMA_SLOW)
        self.lo = None            # running low of closes in this window
        self.hi = None
        self.since_lo = 0
        self.since_hi = 0
        self.units = []           # open virtual units
        self.pending_buy = {}     # client_id -> kind ('A'/'B'/'P')
        self.pending_sell = {}    # client_id -> Unit
        self.trades = []          # seqs of fills, oldest first
        self.last_buy = -10 ** 9  # seq of the last buy fill
        self.min_notional = None  # quote units, from hello

    def falling(self):
        """True when the 30-bar return is under -50 bps."""
        if len(self.closes) < FALL_BARS + 1:
            return False
        return (self.closes[-1] / self.closes[-FALL_BARS - 1] - 1.0) * 10000.0 < -FALL_BPS

    def push_bar(self, bar):
        close = float(int(bar["c"])) / 1e5  # USDC, price_scale 5
        self.fast.push(close)
        self.slow.push(close)
        if self.lo is None or close < self.lo:
            self.lo = close
            self.since_lo = 0
        else:
            self.since_lo += 1
        if self.hi is None or close > self.hi:
            self.hi = close
            self.since_hi = 0
        else:
            self.since_hi += 1
        self.closes.append(close)
        return close

    def apply_fills(self, state, batch):
        """Fold this batch's fills into the virtual units and trade log."""
        for fill in batch.get("fills", []):
            cid = fill.get("client_id", "")
            if not isinstance(cid, str) or cid.startswith("_"):
                continue  # harness closes (_flatten_) are not our orders
            if fill.get("status") != "filled":
                self.pending_buy.pop(cid, None)
                self.pending_sell.pop(cid, None)
                continue
            if fill.get("side") == "buy":
                kind = self.pending_buy.pop(cid, None)
                if kind is None:
                    continue
                qty = int(fill["qty"])
                price = float(int(fill["price"])) / 1e5
                self.units.append(Unit(qty, price, state.seq, kind))
                self.trades.append(state.seq)
                self.last_buy = state.seq
            elif fill.get("side") == "sell":
                unit = self.pending_sell.pop(cid, None)
                if unit is not None and unit in self.units:
                    self.units.remove(unit)
                self.trades.append(state.seq)

    def exits(self, state, close):
        """First unit whose exit rule fires on this close, or None."""
        for unit in self.units:
            unit.peak = max(unit.peak, close)
            if unit.kind == "A":
                tp, sl, mh = TP_A_BPS, SL_A_BPS, MAXHOLD_A
            elif unit.kind == "B":
                tp, sl, mh = TP_B_BPS, SL_B_BPS, MAXHOLD_B
            else:
                tp, sl, mh = TP_P_BPS, SL_P_BPS, MAXHOLD_P
            if close >= unit.entry * (1.0 + tp / 10000.0):
                return unit
            if close <= unit.entry * (1.0 - sl / 10000.0):
                return unit
            if (unit.kind == "A" and unit.peak >= unit.entry * (1.0 + ARM_BPS / 10000.0)
                    and close <= unit.peak * (1.0 - TRAIL_BPS / 10000.0)):
                return unit
            if state.seq - unit.born >= mh and close < unit.entry:
                return unit
        return None

    def sellable(self, state, unit):
        """A sell is safe when its value clears the minimum notional, or
        it empties the whole position (the engine exempts that case)."""
        if len(self.units) <= 1:
            return True
        if self.min_notional is None:
            return True
        return state.value(SYMBOL, unit.qty) >= self.min_notional


BOT = Bot()


def on_hello(state):
    BOT.min_notional = int(state.hello["fees"]["min_notional_quote_units"])


def on_batch(state, batch):
    BOT.apply_fills(state, batch)
    close = None
    for bar in batch["bars"]:
        if bar["symbol"] == SYMBOL:
            close = BOT.push_bar(bar)
    if close is None:
        return []  # no bar for our symbol this batch; nothing to decide on
    if state.warming_up:
        return []
    if BOT.lo is None:
        return []
    held = state.positions.get(SYMBOL)
    if held is None and BOT.units:
        BOT.units = []  # defensive: no position, no virtual units

    # Exits first: one order per reply, never chase an entry the same bar.
    unit = BOT.exits(state, close)
    if unit is not None and BOT.sellable(state, unit):
        cid = state.client_id()
        BOT.pending_sell[cid] = unit
        return [{"side": "sell", "symbol": SYMBOL, "qty": unit.qty,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}]

    # Entries.
    window_pos = state.seq - state.warmup_bars
    chunk_pos = window_pos % CHUNK_BARS
    recent = [t for t in BOT.trades if t > state.seq - CHUNK_BARS]
    shortfall = GUARDRAIL_TRADES - len(recent)
    bars_left = CHUNK_BARS - chunk_pos
    pacer = (shortfall > 0 and chunk_pos >= PACER_FROM
             and bars_left <= shortfall * PACER_URGENCY)
    quote_scale = 10 ** state.hello["capital"]["quote_scale"]
    notional = int(UNIT_USD * quote_scale)
    room = state.weight_room(SYMBOL)
    cash = state.cash
    if (cash < notional or len(BOT.units) >= MAX_UNITS
            or state.seq - BOT.last_buy < (1 if pacer else COOL_BARS)):
        return []
    if len(BOT.closes) < 2 or BOT.fast.value is None or BOT.slow.value is None:
        return []
    tick_up = BOT.closes[-1] >= BOT.closes[-2]
    fall = BOT.falling()
    a_count = sum(1 for u in BOT.units if u.kind == "A")
    near_lo = (close <= BOT.lo * (1.0 + BUY_MGN_BPS / 10000.0)
               and BOT.since_lo >= (2 if pacer else CONFIRM_BARS) and tick_up)
    step_ok = (BOT.units and close <= min(u.entry for u in BOT.units) * (1.0 - STEP_BPS / 10000.0)
               and tick_up and not fall)
    dip_b = (not fall and close <= BOT.fast.value * (1.0 - DIP_B_BPS / 10000.0)
             and tick_up and close > BOT.slow.value * 0.999)
    kind = None
    if (near_lo or step_ok) and window_pos >= ADELAY_BARS and a_count < MAX_A_UNITS:
        kind = "A"
    elif dip_b:
        kind = "B"
    elif pacer and tick_up:
        kind = "P"
    if kind is None:
        return []
    spend = notional if notional < cash else cash
    if room < spend:
        spend = room
    if spend < notional:
        return []
    cid = state.client_id()
    BOT.pending_buy[cid] = kind
    return [{"side": "buy", "symbol": SYMBOL, "notional_quote_units": spend,
             "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid}]


makefun_bars.run(on_batch, on_hello=on_hello)
