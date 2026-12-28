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


def test_vicino_al_livello_decide_la_candela_vera():
    df = main.pd.DataFrame({"close": [26410.0, 26433.0, 26421.0], "range_hi": 26420.6, "range_lo": 26317.8},
                           index=pd.to_datetime(["2026-12-28T08:00Z", "2026-12-28T09:00Z", "2026-12-28T15:00Z"]))
    assert main.too_close("GER40", df.iloc[0]) and not main.too_close("GER40", df.iloc[1])
    assert not main.too_close("GER40", df.iloc[2]) and not main.too_close("EURUSD", df.iloc[0])


def test_giro_completo_aspetta_e_poi_decide(monkeypatch):
    """Prezzo live appena sopra il livello: non apre; quando arriva la candela vera (sotto) non apre; (sopra) apre."""
    df = h1()
    sig = london.build(df)
    t = [x for x in sig.index[sig["signal"] == 1] if not sig.at[x, "exhausted"]][-3]
    lvl = float(sig.at[t, "range_hi"])
    for real, opened in ((lvl - 3, 0), (lvl + 4, 1)):
        b = bot()
        clock = {"t": t + pd.Timedelta(hours=1, seconds=4)}
        monkeypatch.setattr(main, "now_utc", lambda: clock["t"].to_pydatetime())
        full = df[df.index <= t].copy()
        full.loc[t, "close"] = real
        full.loc[t, "high"] = max(real, full.at[t, "open"]) + 1
        seen = {"n": 1}
        monkeypatch.setattr(main.data, "candles", lambda *a, **k: full.iloc[:-1] if seen["n"] else full)
        monkeypatch.setattr(main, "scan_order", lambda: ["GER40"])
        monkeypatch.setattr(b, "pair_enabled", lambda p: (True, ""))
        monkeypatch.setattr(b, "strategy_for", lambda p: "prova")
        monkeypatch.setattr(b, "news_events", lambda: [])
        monkeypatch.setattr(b, "think", lambda *a: None)
        b.h1_ready, b.state["last_bar"] = {}, {}
        b.state["live_diff"] = {"GER40": [40, 41, 39, 40, 42]}
        calls = []
        monkeypatch.setattr(b, "act_on_signal", lambda pair, mode, *a: calls.append(mode))

        def quote(pair, max_age=15):
            b.state["last_prices"][pair] = {"price": lvl + 2, "time": iso(clock["t"]), "live": True}
        monkeypatch.setattr(b, "refresh_quote", quote)
        b._live_bars = []
        b._scan(True); b._scan(True)
        assert calls == [] and any("aspetto il dato ufficiale" in m for m in b.msgs)
        assert sum("aspetto il dato" in m for m in b.msgs) == 1
        seen["n"], clock["t"] = 0, t + pd.Timedelta(hours=1, minutes=8)
        b._scan(True)
        assert calls.count("prova") == opened and b.state["last_bar"]["GER40"] == iso(t)
