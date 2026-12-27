"""Lentera Steady Signals — live paper-trading bot for predicted.gg.

Strategy (built for make.fun predicted-predictions-week-01, MPPM gamma=10):
the score punishes daily variance hard, so this bot does the opposite of a
lottery ticket. It buys the *favourite side* of liquid, long-dated binary
prediction contracts — whichever of YES/NO is priced like a moderate
favourite (0.55-0.89) on Polymarket — in small, diversified, staged clips.

Why favourite-side rather than YES-only: in the open instrument list most
YES contracts are long shots (0.001-0.35); the moderate favourites live on
the NO side. A 0.70 favourite that grinds toward 1.00 as its deadline
approaches gives small, steady mark-to-market gains with low daily
volatility, which is exactly what a gamma=10 MPPM rewards. Cash earns the
par floor (MPPM 0); a paid place needs MPPM > 0, so the bot must be
invested, but only a little: ~20% of equity at full size, ~2.5% per
contract, at most 8 contracts, at most one contract per event.

Rules per tick (idempotent, safe to run on a schedule):
  * read account + positions from predicted.gg (it serves no prices);
  * read candidate prices/liquidity from Polymarket's public gamma API,
    matching predicted.gg instruments to Polymarket questions by name;
  * only contracts ending >= 8 days out, favourite price 0.55-0.89,
    ranked by Polymarket liquidity;
  * stage entries: first tick buys half the per-contract target, later
    ticks top up toward the target (min 3h between orders per contract,
    so no churn);
  * trim half if a held contract runs above 0.93 (bank the grind) or
    breaks below 0.40 (the favourite story is broken);
  * tail-stop: if equity falls >1.5% below its starting level, halve
    every position once and stop adding until equity recovers;
  * every race order is tagged client_order_id = mf1.<commit8>.<n>
    with a persistent counter, asset_class "prediction" only.

Usage:
  CT_API_KEY=... RACE_COMMIT8=<8 hex> python3 bot.py tick    # live tick
  CT_API_KEY=... python3 bot.py dry                          # plan only
  CT_API_KEY=... python3 bot.py status                       # account view

State (counter, start equity, last-order times, selection cache) lives in
BOT_STATE, defaulting to ../private/state.json next to this repo when that
folder exists, else ./lentera_state.json. No third-party packages.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API_URL = (os.environ.get("PREDICTED_API_URL") or os.environ.get("CT_API_URL")
           or "https://api.predicted.gg").rstrip("/")
GAMMA_URL = "https://gamma-api.polymarket.com"
USER_AGENT = "lentera-steady-signals/1.0"

PRICE_MIN = 0.55          # moderate favourite band
PRICE_MAX = 0.89
MIN_DAYS_TO_END = 8       # avoid contracts resolving inside the race week
MAX_CONTRACTS = 8
TARGET_EXPOSURE = 0.20    # fraction of equity at full size
PER_CONTRACT = 0.025      # fraction of equity per contract
FIRST_CLIP = 0.5          # first tick buys half the per-contract target
MIN_ORDER_GAP_H = 3.0     # anti-churn: hours between orders per contract
TRIM_HIGH = 0.93
CUT_LOW = 0.40
TAIL_STOP_DROP = 0.015    # equity -1.5% from start -> halve exposure
SELECTION_CACHE_H = 12.0


# ---------------------------------------------------------------- state
def state_path() -> Path:
    env = os.environ.get("BOT_STATE", "").strip()
    if env:
        return Path(env)
    here = Path(__file__).resolve().parent
    private = here.parent / "private"
    if private.is_dir():
        return private / "state.json"
    return here / "lentera_state.json"


def load_state() -> dict:
    p = state_path()
    if p.is_file():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    return {"n": 0, "start_equity": None, "last_order_at": {},
            "selection": None, "tail_stopped": False, "commit8": None}


def save_state(state: dict) -> None:
    p = state_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- http
def http_json(url: str, api_key: str | None = None, payload: dict | None = None,
              method: str | None = None) -> dict:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    last_exc: Exception | None = None
    # Reads are idempotent and order posts carry a unique client_order_id,
    # so a couple of retries on a truncated response are safe. (The
    # predicted.gg edge occasionally closes chunked responses early.)
    for attempt in range(3):
        req = urllib.request.Request(
            url, data=data,
            method=method or ("POST" if payload is not None else "GET"),
            headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                     "Content-Type": "application/json",
                     "Accept-Encoding": "identity", "Connection": "close",
                     **({"Authorization": f"Bearer {api_key}"} if api_key else {})})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc
        except Exception as exc:  # IncompleteRead, reset, timeout, ...
            last_exc = exc
    # Some egress proxies truncate urllib's chunked reads of large
    # responses (the instruments list) while curl sails through. Fall
    # back to curl when present; the API key goes via stdin config,
    # never argv, and order posts keep their unique client_order_id.
    curl = shutil.which("curl")
    if curl:
        verb = method or ("POST" if payload is not None else "GET")
        config = f'header = "User-Agent: {USER_AGENT}"\n'
        if api_key:
            config += f'header = "Authorization: Bearer {api_key}"\n'
        args = [curl, "-sS", "-X", verb, "-H", "Accept: application/json",
                "-H", "Content-Type: application/json", "-K", "-"]
        if payload is not None:
            args += ["-d", json.dumps(payload)]
        args.append(url)
        proc = subprocess.run(args, input=config, capture_output=True,
                              text=True, timeout=60)
        if proc.returncode == 0 and proc.stdout.strip():
            return json.loads(proc.stdout)
        raise RuntimeError(f"curl fallback failed for {url}: "
                           f"{proc.stderr[:200]} (urllib: {last_exc})")
    raise RuntimeError(f"request failed after retries: {url}: {last_exc}")


def api(api_key: str, path: str, payload: dict | None = None) -> dict:
    return http_json(API_URL + path, api_key=api_key, payload=payload)


# ---------------------------------------------------------------- market data
def norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def parse_end_date(event_id: str) -> dt.date | None:
    m = re.search(r"(\d{4}-\d{2}-\d{2})$", event_id or "")
    if not m:
        return None
    try:
        return dt.date.fromisoformat(m.group(1))
    except ValueError:
        return None


def gamma_lookup(question: str) -> dict | None:
    """Exact-question match on Polymarket's public search; None if absent."""
    q = urllib.parse.quote(question)
    try:
        data = http_json(f"{GAMMA_URL}/public-search?q={q}&limit_per_type=5")
    except Exception:
        return None
    for event in data.get("events", []):
        for market in event.get("markets", []):
            if norm_name(market.get("question", "")) != norm_name(question):
                continue
            outcomes = market.get("outcomes")
            prices = market.get("outcomePrices")
            if isinstance(outcomes, str):
                outcomes = json.loads(outcomes)
            if isinstance(prices, str):
                prices = json.loads(prices)
            if not outcomes or not prices or len(outcomes) != len(prices):
                return None
            by_side = {}
            for outcome, price in zip(outcomes, prices):
                side = str(outcome).strip().lower()
                if side in ("yes", "no"):
                    by_side[side] = float(price)
            if len(by_side) != 2:
                return None
            return {"prices": by_side,
                    "liquidity": float(market.get("liquidityNum") or 0),
                    "volume24hr": float(market.get("volume24hr") or 0),
                    "end": (market.get("endDate") or "")[:10]}
    return None


def select_candidates(api_key: str, state: dict, now: dt.datetime) -> list[dict]:
    """Favourite-side contracts in band, liquid first, one per event.

    Cached in state for SELECTION_CACHE_H hours so scheduled ticks do not
    hammer the public price API; prices are refreshed for held names and
    for the final order check on every tick regardless.
    """
    cached = state.get("selection")
    if cached and cached.get("at"):
        age_h = (now - dt.datetime.fromisoformat(cached["at"])).total_seconds() / 3600
        if age_h < SELECTION_CACHE_H and cached.get("items"):
            return cached["items"]

    listing = api(api_key, "/v1/instruments?asset_class=prediction"
                           "&resolution_status=open&limit=500")
    items = listing.get("items", [])
    today = now.date()
    by_event: dict[str, list[dict]] = {}
    for inst in items:
        if not inst.get("tradable") or inst.get("close_only"):
            continue
        by_event.setdefault(inst.get("event_id", inst["symbol"]), []).append(inst)

    candidates: list[dict] = []
    for event_id, group in by_event.items():
        end = parse_end_date(event_id)
        yes = next((i for i in group if i.get("outcome_side") == "yes"), None)
        if yes is None:
            continue
        quote = gamma_lookup(yes["name"])
        if quote is None:
            continue
        if end is None and quote["end"]:
            try:
                end = dt.date.fromisoformat(quote["end"])
            except ValueError:
                end = None
        if end is None or (end - today).days < MIN_DAYS_TO_END:
            continue
        for inst in group:
            side = inst.get("outcome_side")
            price = quote["prices"].get(side)
            if price is None or not (PRICE_MIN <= price <= PRICE_MAX):
                continue
            candidates.append({
                "symbol": inst["symbol"], "name": inst["name"], "side": side,
                "event_id": event_id, "end": end.isoformat(), "price": price,
                "liquidity": quote["liquidity"],
                "volume24hr": quote["volume24hr"],
                "min_qty": float(inst.get("min_qty") or 5),
                "price_increment": float(inst.get("price_increment") or 0.001),
                "qty_increment": float(inst.get("qty_increment") or 0.01),
            })
    candidates.sort(key=lambda c: c["liquidity"], reverse=True)
    picked, seen_events = [], set()
    for cand in candidates:
        if cand["event_id"] in seen_events:
            continue
        seen_events.add(cand["event_id"])
        picked.append(cand)
        if len(picked) >= MAX_CONTRACTS:
            break
    state["selection"] = {"at": now.isoformat(), "items": picked}
    return picked


def refresh_price(cand: dict) -> float | None:
    quote = gamma_lookup(cand["name"])
    if quote is None:
        return None
    return quote["prices"].get(cand["side"])


# ---------------------------------------------------------------- positions
def position_rows(positions: dict) -> list[dict]:
    rows = []
    for item in positions.get("items", []):
        qty = float(item.get("qty") or item.get("quantity") or 0)
        if qty == 0:
            continue
        value = item.get("market_value") or item.get("value")
        rows.append({"symbol": item.get("symbol"), "qty": qty,
                     "value": float(value) if value is not None else None,
                     "raw": item})
    return rows


def round_down(value: float, increment: float) -> float:
    if increment <= 0:
        return value
    return math.floor(value / increment + 1e-9) * increment


def fmt(value: float, decimals: int = 4) -> str:
    return f"{value:.{decimals}f}".rstrip("0").rstrip(".") or "0"


# ---------------------------------------------------------------- orders
def place_order(api_key: str, state: dict, commit8: str, cand: dict,
                side: str, qty: float, limit_price: float, now: dt.datetime,
                dry: bool) -> dict:
    state["n"] = int(state.get("n", 0)) + 1
    client_id = f"mf1.{commit8}.{state['n']}"
    payload = {"client_order_id": client_id, "symbol": cand["symbol"],
               "asset_class": "prediction", "side": side, "type": "limit",
               "qty": fmt(qty, 2), "limit_price": fmt(limit_price, 3),
               "time_in_force": "gtc"}
    if dry:
        print(f"DRY {side} {payload['qty']} {cand['symbol']} @ {payload['limit_price']} "
              f"({client_id})")
        state["n"] -= 1  # dry runs must not burn counter numbers
        return {"dry": True, "payload": payload}
    # Persist the counter before sending so a crash can never reuse an n.
    save_state(state)
    accepted = api(api_key, "/v1/orders", payload=payload)
    order = accepted.get("order", {})
    state.setdefault("last_order_at", {})[cand["symbol"]] = now.isoformat()
    print(f"{side} {payload['qty']} {cand['symbol']} @ {payload['limit_price']} "
          f"({client_id}) -> status={order.get('status')} "
          f"filled={order.get('filled_qty')}")
    return accepted


def gap_ok(state: dict, symbol: str, now: dt.datetime) -> bool:
    last = state.get("last_order_at", {}).get(symbol)
    if not last:
        return True
    age_h = (now - dt.datetime.fromisoformat(last)).total_seconds() / 3600
    return age_h >= MIN_ORDER_GAP_H


# ---------------------------------------------------------------- tick
def run_tick(dry: bool = False) -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        print("CT_API_KEY is not set", file=sys.stderr)
        return 2
    state = load_state()
    commit8 = (os.environ.get("RACE_COMMIT8", "").strip()
               or state.get("commit8") or "")
    if not dry and not re.fullmatch(r"[0-9a-f]{8}", commit8):
        print("RACE_COMMIT8 (8 hex chars) is required for a live tick",
              file=sys.stderr)
        return 2
    if commit8:
        state["commit8"] = commit8
    now = dt.datetime.now(dt.timezone.utc)

    account = api(api_key, "/v1/account")
    equity = float(account.get("equity") or 0)
    cash = float(account.get("cash") or 0)
    if state.get("start_equity") is None:
        state["start_equity"] = equity
    start_equity = float(state["start_equity"])
    positions = position_rows(api(api_key, "/v1/positions"))
    held = {p["symbol"]: p for p in positions}
    exposure = sum(p["value"] or 0 for p in positions)
    print(f"equity={equity:.2f} cash={cash:.2f} positions={len(positions)} "
          f"exposure~{exposure:.2f} start={start_equity:.2f} n={state.get('n', 0)}")
    for p in positions:
        print(f"  held {p['symbol']} qty={p['qty']} value={p['value']}")

    candidates = select_candidates(api_key, state, now)
    print(f"candidates={len(candidates)}")
    for cand in candidates:
        print(f"  {cand['symbol']} {cand['side']} price={cand['price']:.3f} "
              f"end={cand['end']} liq={cand['liquidity']:.0f}")

    # Tail-stop: halve everything once, then sit out until recovery.
    if equity < start_equity * (1 - TAIL_STOP_DROP) and positions:
        if not state.get("tail_stopped"):
            print("TAIL-STOP: equity down >1.5% from start, halving positions")
            for cand in candidates:
                pos = held.get(cand["symbol"])
                if not pos or pos["qty"] <= 0:
                    continue
                price = refresh_price(cand) or cand["price"]
                sell_qty = round_down(pos["qty"] / 2, cand["qty_increment"])
                if sell_qty >= cand["min_qty"]:
                    limit = max(cand["price_increment"],
                                round_down(price - 0.02, cand["price_increment"]))
                    place_order(api_key, state, commit8, cand, "sell",
                                sell_qty, limit, now, dry)
            state["tail_stopped"] = True
            save_state(state)
            return 0
        print("tail-stop active; no new buys")
        save_state(state)
        return 0
    if equity >= start_equity:
        state["tail_stopped"] = False

    per_contract_usd = equity * PER_CONTRACT
    max_exposure_usd = equity * TARGET_EXPOSURE
    for cand in candidates:
        pos = held.get(cand["symbol"])
        # Refresh the live price before deciding on this contract.
        live = refresh_price(cand)
        if live is not None:
            cand = {**cand, "price": live}
        price = cand["price"]
        held_value = (pos["value"] if pos and pos["value"] is not None
                      else (pos["qty"] * price if pos else 0.0))

        # Trim / cut rules for held contracts.
        if pos and pos["qty"] > 0 and (price >= TRIM_HIGH or price <= CUT_LOW):
            if gap_ok(state, cand["symbol"], now):
                sell_qty = round_down(pos["qty"] / 2, cand["qty_increment"])
                if sell_qty >= cand["min_qty"]:
                    limit = max(cand["price_increment"],
                                round_down(price - 0.02, cand["price_increment"]))
                    print(f"{'trim' if price >= TRIM_HIGH else 'cut'} "
                          f"{cand['symbol']} at {price:.3f}")
                    place_order(api_key, state, commit8, cand, "sell",
                                sell_qty, limit, now, dry)
            continue

        if not (PRICE_MIN <= price <= PRICE_MAX):
            continue
        if held_value >= per_contract_usd * 0.98:
            continue  # already at target size
        if exposure >= max_exposure_usd:
            print("exposure cap reached; no more buys this tick")
            break
        if not gap_ok(state, cand["symbol"], now):
            print(f"skip {cand['symbol']}: anti-churn gap")
            continue
        # Staged entry: first clip is half the target, later ticks top up.
        goal = per_contract_usd if pos else per_contract_usd * FIRST_CLIP
        spend = min(goal - held_value, max_exposure_usd - exposure, cash * 0.95)
        if spend < 50:
            continue
        limit = min(0.99, round_down(price + 0.02, cand["price_increment"])
                    + cand["price_increment"])
        qty = round_down(spend / limit, cand["qty_increment"])
        if qty < cand["min_qty"]:
            continue
        place_order(api_key, state, commit8, cand, "buy", qty, limit, now, dry)
        exposure += qty * limit
        cash -= qty * limit

    save_state(state)
    return 0


def run_status() -> int:
    api_key = os.environ.get("CT_API_KEY", "").strip()
    if not api_key:
        print("CT_API_KEY is not set", file=sys.stderr)
        return 2
    account = api(api_key, "/v1/account")
    print(json.dumps({k: account.get(k) for k in
                      ("agent_id", "equity", "cash", "buying_power",
                       "realized_pnl", "unrealized_pnl", "fees_total")},
                     indent=2))
    positions = api(api_key, "/v1/positions")
    print(json.dumps(positions, indent=2)[:4000])
    state = load_state()
    print(f"state: n={state.get('n')} start_equity={state.get('start_equity')} "
          f"commit8={state.get('commit8')} tail_stopped={state.get('tail_stopped')}")
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    if mode == "tick":
        raise SystemExit(run_tick(dry=False))
    if mode == "dry":
        raise SystemExit(run_tick(dry=True))
    if mode == "status":
        raise SystemExit(run_status())
    print(__doc__)
    raise SystemExit(2)
