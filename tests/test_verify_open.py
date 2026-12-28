"""28/12/2026: la Fusione ha comprato il DAX per una rottura che nei dati veri non c'era.
Ora ogni apertura sugli indici nata col prezzo live viene ricontrollata con la candela vera."""
from pathlib import Path

import pandas as pd
import pytest

from bot import broker, livelli, london, main
from bot.storage import iso

RES = Path(__file__).resolve().parent.parent / "research"


def h1():
    df = pd.read_csv(RES / "h1_GER40.csv.gz", index_col=0)
    df.index = pd.to_datetime(df.index, utc=True)
    return df[["open", "high", "low", "close"]].sort_index()


def bot():
    b = main.Bot()
    b.msgs = []
    b.log = lambda m, *a, **k: b.msgs.append(m)
    b.tell = lambda *a, **k: None
    b.state["open_positions"], b.study["open_positions"] = [], []
    return b


@pytest.mark.parametrize("mode,mod", [("prova", london), ("livelli", livelli)])
def test_rottura_vera_resta_falsa_si_chiude(mode, mod):
    df = h1()
    sig = mod.build(df)
    t = sig.index[sig["signal"] != 0][-3]
    side = "BUY" if sig.at[t, "signal"] == 1 else "SELL"
    p = {"pair": "GER40", "side": side, "strategy": mode, "verify": {"bar": iso(t), "mode": mode}}
    b = bot()
    b.state["open_positions"] = [p]
    b.verify_open("GER40", df[df.index < t])                       # candela vera non ancora arrivata: niente
    assert "verify" in p
    b.verify_open("GER40", df[df.index <= t + pd.Timedelta(hours=3)])     # c'era davvero, anche se arriva più tardi
    assert "verify" not in p and not p.get("false_break")
    fake = df[df.index <= t].copy()
    prev = fake["close"].iloc[-2]
    fake.iloc[-1] = [prev, prev, prev, prev]                       # nei dati veri il prezzo è rimasto fermo
    p["verify"] = {"bar": iso(t), "mode": mode}
    b.verify_open("GER40", fake)
    assert p["false_break"] and "verify" not in p


def test_chiusura_subito_al_prezzo_di_adesso():
    now = pd.Timestamp("2026-12-28T09:14:10Z")
    p = {"id": "x", "pair": "GER40", "side": "BUY", "entry": 26433.8, "sl": 26300.0, "sl_initial": 26300.0, "tp": 29000.0,
         "lots": 0.04, "opened_at": "2026-12-28T09:00:11Z", "last_check": "2026-12-28T09:00:00Z", "score": 50, "be_moved": False,
         "strategy": "prova", "last_price": 26433.0, "exit_at": "2026-12-28T20:00:00Z", "false_break": True}
    st = {"open_positions": [p], "balance": 300.0}
    df = pd.DataFrame({"open": [26430.0, 26440.0], "high": [26450.0, 26440.0], "low": [26420.0, 26440.0],
                       "close": [26441.0, 26440.0], "live": [float("nan"), now.timestamp()]},
                      index=[pd.Timestamp("2026-12-28T09:00Z"), pd.Timestamp("2026-12-28T09:00:01Z")])
    assert not broker.manage(st, {"GER40": df.iloc[:1]}, {"EUR": 1.0}, now)     # serve un prezzo in tempo reale
    closed = broker.manage(st, {"GER40": df}, {"EUR": 1.0}, now)
    assert len(closed) == 1 and closed[0]["false_break"] and closed[0]["result"] == "TEMPO"
    assert abs(closed[0]["exit"] - 26440.0) < 2 and closed[0]["closed_at"].startswith("2026-12-28T09:14")
