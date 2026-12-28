"""Nusantara Calm Options - predicted.gg paper bot (options week race).

Cash-ballasted defined-risk iron condors: far-OTM short strikes with long
wings bought first, minimum contract size, expiries that settle inside the
race window (Deribit BTC/ETH 1 Jan 2027, US listed weekly), because
MPPM(gamma=10) punishes variance hard and paid places need MPPM > 0.
Live runner (run_live.py, local only, API key from a mode-600 file outside
the repo) tags every race order mf1.<commit8>.<n>. The far-below-touch
BTC-USD bind order in PREDICTED.json never fills, so out_of_class_fills
stays 0. The grader sandbox runs offline with no secrets, so this
entrypoint only copies the bind-by-receipt file to /output/PREDICTED.json.
"""
import json, os, shutil

CONFIG = {"mode": "iron_condor", "venues": ["DERIBIT", "ALPACA_OPRA"],
          "short_otm_pct_crypto": 0.085, "short_otm_pct_us": 0.035,
          "btc_qty": 0.01, "eth_qty": 0.1, "us_contracts": 1}

def main():
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), "PREDICTED.json")
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")
    print(json.dumps({"config": CONFIG, "copied": "/output/PREDICTED.json"}))

if __name__ == "__main__":
    main()
