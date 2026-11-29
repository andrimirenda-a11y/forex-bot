"""Tre obiettivi: incassa a pezzi, sposta lo stop a pareggio, il conto torna."""
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bot import broker  # noqa: E402

RATES = {"USD": 1.0}


def mk(prices, start="2026-11-30 08:00"):
    t = pd.date_range(start, periods=len(prices), freq="15min", tz="UTC")
    return pd.DataFrame([{"open": o, "high": h, "low": l, "close": c} for o, h, l, c in prices], index=t)


def new_state(lots=0.30):
    st = {"open_positions": [], "balance": 1000.0}
    sizing = {"lots": lots, "risk_eur": 30.0, "pip_value_eur": 30.0, "margin_eur": 0}
    params = {"targets": [(1.5, 1 / 3), (2.5, 1 / 3), (4.0, 1 / 3)], "be_after_target": True, "breakeven_r": 0}
    pos = broker.open_position(st, "EURUSD", "BUY", 1.1000, 1.0990, 1.1040, sizing, 50, "test",
                               pd.Timestamp("2026-11-30 08:00", tz="UTC"), params)
    pos["exit_at"] = "2026-11-30T20:00:00Z"
    return st, pos


def test_first_target_then_breakeven():
    st, pos = new_state()
    risk = pos["entry"] - pos["sl"]
    tp1 = pos["targets"][0]["price"]
    df = mk([(1.1001, tp1 + 0.0001, 1.0995, tp1), (tp1, tp1, pos["entry"] - 0.0001, pos["entry"] - 0.0001)])
    closed = broker.manage(st, {"EURUSD": df}, RATES, pd.Timestamp("2026-11-30 09:00", tz="UTC"))
    assert len(closed) == 1
    tr = closed[0]
    assert tr["result"] == "PARZIALE"
    assert tr["pnl_eur"] > 0                      # ha incassato il primo terzo, il resto a pareggio
    assert abs(tr["r_multiple"] - 0.5) < 0.1      # 1/3 x 1,5R
    assert st["balance"] > 1000
    assert len(tr["partials"]) == 1 and abs(tr["lots"] - 0.30) < 1e-9


def test_all_targets():
    st, pos = new_state()
    tps = [t["price"] for t in pos["targets"]]
    df = mk([(1.1001, tps[0] + 0.00001, 1.0999, tps[0]), (tps[0], tps[1] + 0.00001, tps[0], tps[1]),
             (tps[1], tps[2] + 0.00001, tps[1], tps[2])])
    closed = broker.manage(st, {"EURUSD": df}, RATES, pd.Timestamp("2026-11-30 09:00", tz="UTC"))
    tr = closed[0]
    assert tr["result"] == "TP"
    assert abs(tr["r_multiple"] - (1.5 + 2.5 + 4.0) / 3) < 0.15


def test_stop_before_first_target():
    st, pos = new_state()
    df = mk([(1.1000, 1.1005, pos["sl"] - 0.0001, pos["sl"])])
    tr = broker.manage(st, {"EURUSD": df}, RATES, pd.Timestamp("2026-11-30 09:00", tz="UTC"))[0]
    assert tr["result"] == "SL" and tr["r_multiple"] < -0.9


def test_tiny_position_cannot_split():
    st, pos = new_state(lots=0.01)
    tp1 = pos["targets"][0]["price"]
    df = mk([(1.1001, tp1 + 0.0001, 1.0999, tp1), (tp1, tp1, pos["entry"] - 0.0001, pos["entry"])])
    tr = broker.manage(st, {"EURUSD": df}, RATES, pd.Timestamp("2026-11-30 09:00", tz="UTC"))[0]
    assert tr["result"] == "BE"          # 0,01 lotti non si dividono: solo lo stop a pareggio
