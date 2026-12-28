"""27/12/2026: il 25/12 pochi prezzi strani a mercato chiuso hanno fatto chiudere USD/CHF senza toccare lo stop vero."""
import pandas as pd

from bot import broker, main


def ts(s):
    return pd.Timestamp(s, tz="UTC")


def test_orari_festa():
    for t, x in (("2026-12-24 21:59", False), ("2026-12-24 22:00", True), ("2026-12-25 12:00", True),
                 ("2026-12-25 22:00", False), ("2026-12-31 21:00", False), ("2026-12-31 23:00", True),
                 ("2027-01-01 21:59", True), ("2027-01-04 08:00", False)):
        assert broker.holiday(ts(t)) is x, t


def run(bars, now):
    p = {"id": "x", "pair": "USDCHF", "side": "SELL", "entry": 0.86182, "sl": 0.86376, "sl_initial": 0.86376, "tp": 0.811895,
         "lots": 0.01, "opened_at": "2026-12-24T15:00:04Z", "last_check": "2026-12-24T20:00:00Z", "score": 50, "be_moved": False,
         "steps": [[15.0, 5.0], [30.0, 15.0]], "step_every": 15.0, "strategy": "nunzio", "last_price": 0.862}
    df = pd.DataFrame([b[1:] for b in bars], columns=["open", "high", "low", "close"], index=[ts(b[0]) for b in bars])
    st = {"open_positions": [p], "balance": 300.0}
    return broker.manage(st, {"USDCHF": df}, {"EUR": 1.0, "USD": 0.94, "CHF": 1.08}, ts(now)), st


def test_prezzi_di_festa_non_chiudono():
    spike = [("2026-12-25 07:15", .8620, .8620, .8602, .8603), ("2026-12-25 07:30", .8628, .8628, .8620, .8621)]
    closed, st = run(spike, "2026-12-25 08:05")
    assert not closed and st["open_positions"][0]["sl"] == 0.86376
    # stessi prezzi in un giorno normale: lo scatto e la chiusura restano come prima
    normal = [("2026-12-24 21:15",) + spike[0][1:], ("2026-12-24 21:30",) + spike[1][1:]]
    closed, _ = run(normal, "2026-12-24 21:50")
    assert len(closed) == 1 and closed[0]["exit"] == 0.862875


def test_alla_riapertura_lo_stop_vale():
    closed, _ = run([("2026-12-25 12:00", .8650, .8650, .8640, .8640), ("2026-12-27 22:00", .8645, .8646, .8640, .8641)],
                    "2026-12-27 22:16")
    assert closed and closed[0]["result"] == "SL" and closed[0]["exit"] > 0.8645      # salto: si esce al prezzo vero


def test_niente_aperture_a_festa(monkeypatch):
    b = main.Bot()
    b.now = ts("2027-01-01 09:00").to_pydatetime()
    b.open_study("US500", "BUY", 100.0, 99.0, 110.0, {"score": 50}, {}, "x")
    assert not [p for p in b.study["open_positions"] if p["pair"] == "US500"]
    assert not b.market_open() and "festa" in b.status_line().lower() or b.state["open_positions"]


def test_annullo_operazioni_di_festa():
    b = main.Bot()
    b.state["balance"], b.study["balance"] = 300.0, 40.0
    b.history[:] = [{"id": "a", "pair": "USDCHF", "opened_at": "2026-12-24T15:00:04Z", "closed_at": "2026-12-25T08:00:00Z",
                     "pnl_eur": -1.11, "r_multiple": -0.53},
                    {"id": "b", "pair": "GER40", "opened_at": "2026-12-23T08:00:00Z", "closed_at": "2026-12-23T16:51:10Z",
                     "pnl_eur": 4.48, "r_multiple": 0.63}]
    b.study["closed"][:] = [{"id": "c", "pair": "AUDUSD", "opened_at": "2026-12-25T08:12:08Z", "closed_at": "2026-12-25T21:45:00Z",
                             "pnl_eur": -10.65, "r_multiple": -1.0}]
    b.state["annullate_festa"] = []
    b.void_holiday_trades()
    assert [t["id"] for t in b.history] == ["b"] and b.study["closed"] == []
    assert b.state["balance"] == 301.11 and b.study["balance"] == 50.65
    assert [t["id"] for t in b.state["annullate_festa"]] == ["a", "c"]
    b.void_holiday_trades()                      # la seconda volta non cambia niente
    assert b.state["balance"] == 301.11 and len(b.state["annullate_festa"]) == 2
