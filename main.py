"""Deterministic Pump.fun 6-hour paper-trading bot (agent-fun/replay/v2).

Strategy, in one paragraph: only coins whose CreateEvent arrives during the
replay are considered. The primary signal is a very young coin (under ~90
slots old) that already holds 1-2.5 SOL of real quote reserve -- so the
1%-of-reserve order cap still clears the 0.01 SOL round-trip guardrail --
with strongly buy-sided flow, a price still near its peak, and at most a
+20% lift off its creation price: dev-window replay showed coins bought
after a larger lift or at a larger reserve systematically gave the lift
back, so entry stays early and small, exits bank a +80% take-profit (or a
trailing stop armed at +45%) and cut the rest on a stop-loss or a
700-slot time stop. Because the tighter primary signal alone can fall
short of the 20-coin guardrail, a filler tier starts early: once the
replay is 8,000 slots old and completed-plus-open round trips are short
of 22, it buys older, broadly-held survivor coins at minimum stake and
leaves quickly, with a still broader late tier after 40,000 slots so the
count completes with margin rather than at the wire. At most five
positions are open at once and each coin is traded at most once. No
network, no randomness, no clock: identical input batches always produce
identical orders.
"""

import json
import sys
from collections import deque

LAMPORTS = 1_000_000_000

# --- entry filters -----------------------------------------------------------
MIN_REAL_RESERVE = 1_000_000_000      # 1 SOL of real quote reserve
MAX_REAL_RESERVE = 2_500_000_000      # past this the easy part is over
MIN_AGE_SLOTS = 0
MAX_AGE_SLOTS = 90                    # ~36 seconds at 0.4 s/slot
MIN_TRADES = 2
MIN_BUYERS = 2
FLOW_WINDOW_SLOTS = 350               # recent-flow lookback
MIN_BUY_SHARE = 0.75                  # buy SOL / all SOL in the window
MIN_NET_FLOW = 50_000_000             # 0.05 SOL net inflow in the window
MIN_LIFT = 0.95                       # price vs creation price
MAX_LIFT = 1.20
MAX_SINGLE_BUY_SHARE = 0.85           # one wallet must not be the whole bid
DIP_MIN = 0.88                        # price / all-time peak must sit in
DIP_MAX = 1.01                        # [DIP_MIN, DIP_MAX]: still near peak

# --- sizing / exits ----------------------------------------------------------
TARGET_STAKE = 40_000_000             # up to 0.04 SOL, capped by reserve
MIN_STAKE = 11_000_000                # stay above the 0.01 SOL guardrail
TAKE_PROFIT = 1.8                     # bank the move; round trips fade
STOP_LOSS = 0.58                      # cut a coin that is clearly dying
TRAIL_ARM = 1.45                      # trailing stop arms at +45%
TRAIL_GIVEBACK = 0.68                 # ...and fires 32% below the peak
MAX_HOLD_SLOTS = 700                  # ~5 minutes, then leave regardless
BUY_SLIPPAGE_BPS = 1_500
SELL_SLIPPAGE_BPS = 2_500

# Guardrail filler: the guardrail wants 20 distinct round trips and the
# tighter primary signal alone can fall short, so filler starts early and
# aims past the bar (22) to leave margin for a failed fill or a position
# still open at the end. After LATE_AFTER_SLOTS the filler filters broaden
# further so the count completes rather than finishing unqualified.
RELAX_AFTER_SLOTS = 8_000
LATE_AFTER_SLOTS = 40_000
NEEDED_ROUND_TRIPS = 22


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    """Everything remembered about one mint seen during the replay."""

    __slots__ = (
        "mint", "created_slot", "creator", "create_price", "price",
        "real_quote", "complete", "trades", "buyers", "creator_sold",
        "buy_sol_total", "biggest_buy", "recent", "traded",
        "entry_slot", "entry_price", "peak_price", "sell_sent", "filler",
    )

    def __init__(self, mint, created_slot, creator):
        self.mint = mint
        self.created_slot = created_slot
        self.creator = creator
        self.create_price = 0.0
        self.price = 0.0
        self.real_quote = 0
        self.complete = False
        self.trades = 0
        self.buyers = set()
        self.creator_sold = False
        self.buy_sol_total = 0
        self.biggest_buy = 0
        self.recent = deque()       # (slot, signed sol lamports)
        self.traded = False         # already bought once: never again
        self.entry_slot = None
        self.entry_price = 0.0
        self.peak_price = 0.0
        self.sell_sent = False
        self.filler = False

    def set_reserves(self, virtual_quote, virtual_token, real_quote):
        if virtual_token > 0 and virtual_quote > 0:
            self.price = virtual_quote / virtual_token
            if self.create_price == 0.0:
                self.create_price = self.price
        self.real_quote = real_quote

    def recent_flow(self, now_slot):
        """(buy share, net lamports) over the trailing flow window."""
        while self.recent and self.recent[0][0] < now_slot - FLOW_WINDOW_SLOTS:
            self.recent.popleft()
        buys = 0
        sells = 0
        for _, signed in self.recent:
            if signed >= 0:
                buys += signed
            else:
                sells -= signed
        total = buys + sells
        share = buys / total if total > 0 else 0.0
        return share, buys - sells


class Bot:
    def __init__(self, hello):
        self.caps = hello.get("caps", {})
        fees = hello.get("fees", {})
        self.tx_fee = _int(fees.get("base_fee_lamports")) + _int(
            fees.get("priority_fee_lamports"))
        self.cash = _int(hello.get("capital", {}).get("lamports"))
        self.coins = {}             # mint -> Coin (only created-in-window)
        self.positions = {}         # mint -> (token_amount, cost_lamports)
        self.pending_buys = {}      # client_id -> mint
        self.pending_sells = {}     # client_id -> mint
        self.round_trips = 0
        self.first_slot = None
        self.next_id = 1

    # -- bookkeeping ----------------------------------------------------------
    def _client_id(self):
        cid = "d15-%d" % self.next_id
        self.next_id += 1
        return cid

    def _apply_account(self, account):
        if not isinstance(account, dict):
            return
        self.cash = _int(account.get("cash_lamports"), self.cash)
        held = {}
        for pos in account.get("positions", []) or []:
            tokens = _int(pos.get("token_amount"))
            if tokens > 0:
                held[pos.get("mint")] = (tokens, _int(pos.get("cost_lamports")))
        # A position that vanished after we sent its sell is a round trip.
        for mint in list(self.positions):
            if mint not in held:
                coin = self.coins.get(mint)
                if coin is not None and coin.sell_sent:
                    self.round_trips += 1
        self.positions = held

    def _apply_event(self, event):
        kind = event.get("event")
        mint = event.get("mint")
        if not mint:
            return
        slot = _int(event.get("slot"))
        if kind == "CreateEvent":
            if mint not in self.coins:
                coin = Coin(mint, slot, event.get("creator") or event.get("user"))
                coin.set_reserves(
                    _int(event.get("virtual_quote_reserves")),
                    _int(event.get("virtual_token_reserves")),
                    _int(event.get("real_quote_reserves")),
                )
                self.coins[mint] = coin
            return
        coin = self.coins.get(mint)
        if coin is None:
            return  # created before the window: no creation price, skip it
        if kind == "CompleteEvent":
            coin.complete = True
            return
        if kind != "TradeEvent":
            return
        coin.set_reserves(
            _int(event.get("virtual_quote_reserves")),
            _int(event.get("virtual_token_reserves")),
            _int(event.get("real_quote_reserves")),
        )
        sol = _int(event.get("sol_amount")) or _int(event.get("quote_amount"))
        user = event.get("user")
        coin.trades += 1
        if event.get("is_buy"):
            coin.buyers.add(user)
            coin.buy_sol_total += sol
            if sol > coin.biggest_buy:
                coin.biggest_buy = sol
            coin.recent.append((slot, sol))
        else:
            if user is not None and user == coin.creator:
                coin.creator_sold = True
            coin.recent.append((slot, -sol))
        if coin.price > coin.peak_price:
            coin.peak_price = coin.price

    def _apply_marks(self, marks):
        for mark in marks or []:
            coin = self.coins.get(mark.get("mint"))
            if coin is None:
                continue
            coin.set_reserves(
                _int(mark.get("virtual_quote_reserves")),
                _int(mark.get("virtual_token_reserves")),
                _int(mark.get("real_quote_reserves")),
            )
            if coin.price > coin.peak_price:
                coin.peak_price = coin.price

    # -- decisions ------------------------------------------------------------
    def _committed(self):
        mints = set(self.positions)
        mints.update(self.pending_buys.values())
        return mints

    def _exit_orders(self, slot, budget):
        orders = []
        for mint in sorted(self.positions):
            if len(orders) >= budget:
                break
            coin = self.coins.get(mint)
            if coin is None or coin.sell_sent or mint in self.pending_sells.values():
                continue
            tokens, cost = self.positions[mint]
            if coin.entry_price <= 0 and tokens > 0 and cost > 0:
                # cost is lamports for `tokens` raw units; price is quote per
                # raw unit, so this is directly comparable to coin.price.
                coin.entry_price = cost / tokens
                coin.peak_price = max(coin.peak_price, coin.price)
            if coin.entry_price <= 0 or coin.price <= 0:
                continue
            ratio = coin.price / coin.entry_price
            held_slots = slot - coin.entry_slot if coin.entry_slot is not None else 0
            share, net = coin.recent_flow(slot)
            if coin.filler:
                # Filler exists to complete the count, not to gamble:
                # bank a small gain, cut a small loss, leave quickly.
                reason = (
                    ratio >= 1.10
                    or ratio <= 0.92
                    or held_slots >= 300
                    or coin.complete
                )
            else:
                reason = (
                    ratio >= TAKE_PROFIT
                    or ratio <= STOP_LOSS
                    or (coin.peak_price >= coin.entry_price * TRAIL_ARM
                        and coin.price <= coin.peak_price * TRAIL_GIVEBACK)
                    or held_slots >= MAX_HOLD_SLOTS
                    or coin.complete
                    or (held_slots >= 250 and share <= 0.35 and net < 0
                        and ratio >= 0.97)
                )
            if reason:
                coin.sell_sent = True
                cid = self._client_id()
                self.pending_sells[cid] = mint
                orders.append({
                    "side": "sell",
                    "client_id": cid,
                    "mint": mint,
                    "token_amount": str(tokens),
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                })
        return orders

    def _primary_score(self, coin, slot):
        """Score for the young-coin signal, or None when it does not fire."""
        age = slot - coin.created_slot
        if age < MIN_AGE_SLOTS or age > MAX_AGE_SLOTS:
            return None
        if not (MIN_REAL_RESERVE <= coin.real_quote <= MAX_REAL_RESERVE):
            return None
        if coin.trades < MIN_TRADES or len(coin.buyers) < MIN_BUYERS:
            return None
        if coin.create_price <= 0 or coin.price <= 0:
            return None
        lift = coin.price / coin.create_price
        if lift < MIN_LIFT or lift > MAX_LIFT:
            return None
        if coin.peak_price > 0:
            dip = coin.price / coin.peak_price
            if dip < DIP_MIN or dip > DIP_MAX:
                return None
        if coin.buy_sol_total > 0 and (
                coin.biggest_buy / coin.buy_sol_total > MAX_SINGLE_BUY_SHARE):
            return None
        share, net = coin.recent_flow(slot)
        if share < MIN_BUY_SHARE or net < MIN_NET_FLOW:
            return None
        # Fresh net inflow first, breadth of buyers second, and a mild
        # preference for coins that have not already run far.
        return net / LAMPORTS + 0.05 * len(coin.buyers) - 0.15 * lift

    def _filler_score(self, coin, slot, late=False):
        """Score for the guardrail filler tier, or None. Older coins that
        are still alive and broadly held; oldest survivors first. The late
        tier (replay past LATE_AFTER_SLOTS) broadens every filter so the
        round-trip count completes with margin."""
        age = slot - coin.created_slot
        min_age = 150 if late else 250
        if age < min_age or age > 48_000:
            return None
        # Reserve floor keeps the 1%-of-reserve cap above MIN_STAKE.
        if not (1_150_000_000 <= coin.real_quote <= 60_000_000_000):
            return None
        if coin.trades < (3 if late else 6):
            return None
        if len(coin.buyers) < (2 if late else 3):
            return None
        if coin.price <= 0:
            return None
        share, net = coin.recent_flow(slot)
        if share < (0.30 if late else 0.40):
            return None
        if net < (-200_000_000 if late else -150_000_000):
            return None
        return age / 10_000 + 0.05 * len(coin.buyers)

    def _entry_candidates(self, slot, relaxed, late=False):
        """[(coin, is_filler)], primary signal first, filler behind it."""
        scored = []
        for coin in self.coins.values():
            if coin.traded or coin.complete or coin.creator_sold:
                continue
            score = self._primary_score(coin, slot)
            if score is not None:
                scored.append((0, -score, coin.mint, coin, False))
            elif relaxed:
                score = self._filler_score(coin, slot, late)
                if score is not None:
                    scored.append((1, -score, coin.mint, coin, True))
        scored.sort(key=lambda item: (item[0], item[1], item[2]))
        return [(coin, filler) for _, _, _, coin, filler in scored]

    def _entry_orders(self, slot, budget, already):
        orders = []
        max_open = _int(self.caps.get("max_open_positions"), 5) or 5
        cap_bps = _int(self.caps.get("max_order_bps_of_real_reserve"), 100)
        committed = self._committed()
        free_cash = self.cash
        for mint in self.pending_buys.values():
            free_cash -= TARGET_STAKE + self.tx_fee
        elapsed = slot - self.first_slot if self.first_slot is not None else 0
        relaxed = (
            elapsed > RELAX_AFTER_SLOTS
            and self.round_trips + len(committed) < NEEDED_ROUND_TRIPS
        )
        late = elapsed > LATE_AFTER_SLOTS
        for coin, is_filler in self._entry_candidates(slot, relaxed, late):
            if already + len(orders) >= budget:
                break
            if len(committed) >= max_open:
                break
            if coin.mint in committed:
                continue
            cap = coin.real_quote * cap_bps // 10_000
            stake = min(TARGET_STAKE, cap)
            if is_filler:
                stake = min(stake, MIN_STAKE)
            if stake < MIN_STAKE:
                continue
            if free_cash < stake + self.tx_fee:
                break
            cid = self._client_id()
            self.pending_buys[cid] = coin.mint
            committed.add(coin.mint)
            coin.traded = True
            coin.filler = is_filler
            coin.entry_slot = slot
            coin.peak_price = coin.price
            free_cash -= stake + self.tx_fee
            orders.append({
                "side": "buy",
                "client_id": cid,
                "mint": coin.mint,
                "quote_lamports": str(stake),
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            })
        return orders

    def on_batch(self, batch):
        slot = _int(batch.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        for fill in batch.get("fills", []) or []:
            cid = fill.get("client_id")
            self.pending_buys.pop(cid, None)
            self.pending_sells.pop(cid, None)
        self._apply_account(batch.get("account"))
        self._apply_marks(batch.get("marks"))
        for event in batch.get("events", []) or []:
            self._apply_event(event)
        budget = _int(self.caps.get("max_orders_per_batch"), 16) or 16
        orders = self._exit_orders(slot, budget)
        orders.extend(self._entry_orders(slot, budget, len(orders)))
        return orders[:budget]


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
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.on_batch(msg)
            out.write(json.dumps(
                {"type": "reply", "seq": msg.get("seq"), "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
