"""23/12/2026: valute (metodo di Nunzio) senza take profit fisso, scatti nuovi ogni 15 pip."""
import pandas as pd

from bot import broker, main, nunzio


def pos(**k):
    return {"id": "x", "pair": "AUDUSD", "side": "BUY", "entry": 0.65, "sl": 0.6488, "sl_initial": 0.6488, "tp": 0.655,
            "steps": [[15.0, 5.0], [30.0, 15.0]], "be_moved": False, "strategy": "nunzio", **k}


def step(p, pips):
    d = 1 if p["side"] == "BUY" else -1
    x = p["entry"] + d * (pips + 0.01) * 0.0001
    broker._steps(p, {"high": x, "low": x}, d == 1, pd.Timestamp("2026-12-23T10:00Z"))
    return round((p["sl"] - p["entry"]) * d / 0.0001, 1)


def test_scatti_senza_fine():
    for side, sl in (("BUY", 0.6488), ("SELL", 0.6512)):
        p = pos(side=side, sl=sl, sl_initial=sl, step_every=15.0)
        assert [step(p, g) for g in (10, 16, 31, 40, 46, 61, 50, 137)] == [-12, 5, 15, 15, 30, 45, 45, 120]
        assert p["steps"][-1] == [150.0, 135.0]


def test_senza_step_every_come_prima():
    p = pos()
    assert step(p, 100) == 15 and len(p["steps"]) == 2


def test_operazione_aperta_passa_alla_regola_nuova():
    b = main.Bot()
    b.log = lambda *a, **k: None
    said = []
    b.tell = lambda m, **k: said.append(m)
    p = pos(sl=0.6505)
    b.state["open_positions"] = [p, {"pair": "US500", "strategy": "prova", "trail": [1.5, 1]}]
    b.uncap_nunzio(); b.uncap_nunzio()
    assert p["step_every"] == 15 and p["tp"] == 0.7 and p["sl"] == 0.6505 and len(said) == 1
    assert "step_every" not in b.state["open_positions"][1]
    assert nunzio.STEPS == [(15.0, 5.0), (30.0, 15.0)]
