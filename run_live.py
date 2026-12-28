"""Live paper runner: cash-ballasted defined-risk iron condors.

MPPM(gamma=10) punishes variance hard and paid places need MPPM > 0, so
this bot sells far-OTM premium only inside defined-risk iron condors at
minimum contract size (~99.9% cash ballast against $100k paper equity):
long wings are bought first, then the short strikes are sold. Expiries
settle inside the race window (Deribit 2027-01-01; US listed weekly
expiring on/before 2027-01-04) so premium is kept without a flatten
spread. Modes:
  crypto   BTC + ETH condors on Deribit (24/7), two tranches/expiries
  us       one US listed condor (NYSE regular session only); at least
           one US listed fill puts the window on the NYSE 252-day grid
  flatten  close every open option position (buy back shorts first)
  status   print equity/positions only
Paper only; no deposit, no out-of-class orders besides the bind order.
"""
import json, os, sys, subprocess

BASE = "https://api.predicted.gg"
CRED = os.environ["PREDICTED_CRED_FILE"]
STATE = os.environ["PREDICTED_STATE_FILE"]
KEY = json.load(open(CRED))["api_key"]

def call(method, path, body=None):
    cfg = 'header = "Authorization: Bearer ' + KEY + '"\nheader = "User-Agent: Mozilla/5.0"\n'
    args = ["curl", "-s", "--http1.1", "--retry", "3", "-w", "\n%{http_code}",
            "-X", method, "-K", "-"]
    if body is not None:
        args += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(body)]
    args.append(BASE + path)
    out = subprocess.run(args, input=cfg, capture_output=True, text=True, timeout=90)
    txt = out.stdout.rstrip("\n"); body_txt, _, code = txt.rpartition("\n")
    try:
        return int(code), json.loads(body_txt or "{}")
    except Exception:
        return int(code or 0), {"raw": body_txt[:500]}

def load_state():
    if os.path.exists(STATE):
        return json.load(open(STATE))
    return {"seq": 0, "done": [], "commit8": os.environ.get("RACE_COMMIT8", "")}

def save_state(s):
    fd = os.open(STATE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.write(fd, json.dumps(s, indent=2).encode()); os.close(fd); os.chmod(STATE, 0o600)

def order(state, **kw):
    state["seq"] += 1
    kw["client_order_id"] = f"mf1.{state['commit8']}.{state['seq']}"
    kw.setdefault("time_in_force", "day")
    code, resp = call("POST", "/v1/orders", kw)
    o = resp.get("order", {}) if isinstance(resp, dict) else {}
    print(code, kw["client_order_id"], kw["side"], kw["symbol"], kw.get("qty"),
          "filled", o.get("filled_qty"), "avg", o.get("avg_fill_price") or o.get("filled_avg_price"),
          "status", o.get("status"), json.dumps(resp)[:200], flush=True)
    state.setdefault("orders", []).append(
        {"seq": state["seq"], "side": kw["side"], "symbol": kw["symbol"],
         "qty": kw.get("qty"), "code": code, "filled_qty": o.get("filled_qty"),
         "avg_fill_price": o.get("avg_fill_price") or o.get("filled_avg_price"),
         "status": o.get("status")})
    save_state(state)
    return code, resp

def account_positions():
    code, acct = call("GET", "/v1/account")
    code, pos = call("GET", "/v1/positions")
    positions = {p["symbol"]: p for p in pos.get("items", []) if float(p.get("qty", 0)) != 0}
    print("equity", acct.get("equity"), "cash", acct.get("cash"),
          "positions", {k: v.get("qty") for k, v in positions.items()})
    return acct, positions

def spot(cls, slug):
    code, r = call("GET", f"/v1/assets/{cls}/{slug}/prices")
    pts = r.get("points", [])
    return float(pts[-1]["price"]) if pts else None

def chain(underlying):
    items, cursor = [], None
    for _ in range(40):
        path = f"/v1/instruments?underlying={underlying}&asset_class=option&limit=100"
        if cursor:
            path += "&cursor=" + cursor
        code, r = call("GET", path)
        items += r.get("items", [])
        cursor = r.get("next_cursor")
        if not cursor:
            break
    return [i for i in items if i.get("tradable") and not i.get("close_only")]

CRYPTO = [  # (underlying, asset slug, qty, [(expiry, short OTM fraction)])
    ("BTC-USD", "btc", "0.01", [("2027-01-01", 0.085)]),
    ("ETH-USD", "eth", "0.1", [("2027-01-01", 0.085), ("2027-01-01", 0.125)]),
]
US_UNDERLYINGS = [("IWM", "iwm"), ("SPY", "spy")]  # XLF lists no options here
SHORT_OTM_CRYPTO = 0.085   # ~1.5 sigma over 4 days at recent vol
SHORT_OTM_US = 0.035       # ~3 sigma over a week for index ETFs

def pick(items, expiry, opt_type, target):
    """Short strike nearest target on the safe side: puts at/below target,
    calls at/above target."""
    cands = [i for i in items if i["expiration"] == expiry
             and i["option_type"] == opt_type]
    if not cands:
        return None
    cands.sort(key=lambda i: float(i["strike"]))
    if opt_type == "put":
        pool = [i for i in cands if float(i["strike"]) <= target] or cands[:1]
        return pool[-1]
    pool = [i for i in cands if float(i["strike"]) >= target] or cands[-1:]
    return pool[0]

def wing(items, expiry, opt_type, short_strike, width):
    cands = [i for i in items if i["expiration"] == expiry
             and i["option_type"] == opt_type]
    cands.sort(key=lambda i: float(i["strike"]))
    if opt_type == "put":
        pool = [i for i in cands if float(i["strike"]) < short_strike]
        if not pool:
            return None
        target = short_strike - width
        return min(pool, key=lambda i: abs(float(i["strike"]) - target))
    pool = [i for i in cands if float(i["strike"]) > short_strike]
    if not pool:
        return None
    target = short_strike + width
    return min(pool, key=lambda i: abs(float(i["strike"]) - target))

def condor(state, items, expiry, spot_price, qty, otm_pct, width_pct):
    legs = []
    for opt_type, sign in (("put", -1), ("call", 1)):
        target = spot_price * (1 + sign * otm_pct)
        short = pick(items, expiry, opt_type, target)
        if not short:
            print("no short", opt_type, expiry); return 0
        w = wing(items, expiry, opt_type, float(short["strike"]),
                 spot_price * width_pct)
        if not w:
            print("no wing", opt_type, expiry); return 0
        legs.append((w, "buy")); legs.append((short, "sell"))
        print(opt_type, "short", short["symbol"], "wing", w["symbol"])
    filled = 0
    # Buy both long wings first so shorts are never naked.
    for inst, side in sorted(legs, key=lambda t: 0 if t[1] == "buy" else 1):
        code, resp = order(state, symbol=inst["symbol"], side=side,
                           type="market", qty=qty, asset_class="option")
        o = resp.get("order", {}) if isinstance(resp, dict) else {}
        if code in (200, 201, 202) and float(o.get("filled_qty") or 0) > 0:
            filled += 1
    return filled

def main():
    state = load_state()
    if os.environ.get("RACE_COMMIT8"):
        state["commit8"] = os.environ["RACE_COMMIT8"]
    assert len(state["commit8"]) == 8, "RACE_COMMIT8 missing"
    mode = sys.argv[1] if len(sys.argv) > 1 else "status"
    acct, positions = account_positions()
    if mode == "status":
        return
    if mode == "flatten":
        for sym, p in sorted(positions.items(),
                             key=lambda kv: 0 if float(kv[1]["qty"]) < 0 else 1):
            side = "buy" if float(p["qty"]) < 0 else "sell"
            order(state, symbol=sym, side=side, type="market",
                  qty=str(abs(float(p["qty"]))), asset_class="option")
        account_positions(); return
    if mode == "crypto":
        for underlying, slug, qty, expiries in CRYPTO:
            price = spot("crypto", slug)
            items = chain(underlying)
            print(underlying, "spot", price, "chain", len(items))
            for expiry, otm in expiries:
                tag = f"condor-{underlying}-{expiry}-{otm}"
                if tag in state["done"]:
                    print("skip done", tag); continue
                n = condor(state, items, expiry, price, qty, otm, 0.02)
                print(tag, "filled legs", n)
                if n == 4:
                    state["done"].append(tag); save_state(state)
        account_positions(); return
    if mode == "us":
        if "condor-us" in state["done"]:
            print("us condor already done"); return
        for underlying, slug in US_UNDERLYINGS:
            price = spot("stock", slug)
            items = chain(underlying)
            expiries = sorted({i["expiration"] for i in items
                               if "2026-12-29" <= i["expiration"] <= "2027-01-04"})
            print(underlying, "spot", price, "chain", len(items),
                  "expiries", expiries)
            if not expiries or not price:
                continue
            # Prefer the 31 Dec expiry: it settles inside the window
            # before the deadline, no assignment/flatten tail.
            expiry = "2026-12-31" if "2026-12-31" in expiries else expiries[-1]
            n = condor(state, items, expiry, price, "1",
                       SHORT_OTM_US, 0.01)
            print("us condor", underlying, expiry, "filled legs", n)
            if n == 4:
                state["done"].append("condor-us"); save_state(state)
                break
        account_positions(); return
    print("unknown mode", mode)

if __name__ == "__main__":
    main()
