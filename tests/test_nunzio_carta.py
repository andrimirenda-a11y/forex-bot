"""Valute col metodo di Nunzio: sul conto della Fusione (ON_ACCOUNT) o, spento l'interruttore, solo sulla carta."""
import pandas as pd

from bot import main, nunzio


def bot(monkeypatch, news=None, account=False):
    monkeypatch.setattr(nunzio, "ON_ACCOUNT", account)
    b = main.Bot()
    b.msgs, b.signals = [], []
    b.log = lambda m, *a, **k: b.msgs.append(m)
    b.tell = lambda *a, **k: None
    b.history, b.study = [], {"open_positions": [], "closed": [], "balance": 0.0}
    b.state["open_positions"], b.state["balance"], b.state["last_prices"] = [], 300.0, {}
    b.rates = {"EUR": 1.0, "USD": 1.07, "CHF": 0.94, "JPY": 165.0}
    b.settings.update(pausa=False, rischio_pct=2, leva=30)
    b.now = pd.Timestamp("2026-12-29T10:00:05Z").to_pydatetime()
    monkeypatch.setattr(b, "news_block", lambda *a: news)
    return b


def go(b, pair="EURUSD", px=1.0700, sig=1):
    pip = main.PAIRS[pair]["pip"]
    row = pd.Series({"signal": sig, "entry": px, "sl": px - sig * 25 * pip, "tp": px + sig * 500 * pip, "score": 50},
                    name=pd.Timestamp("2026-12-29T09:00Z"))
    b.act_on_signal(pair, "nunzio", nunzio, {**nunzio.PARAMS, "pair": pair}, row, [], True)


def test_solo_sulla_carta_e_una_alla_volta(monkeypatch):
    b = bot(monkeypatch)
    go(b); go(b, "USDCHF", 0.86)
    assert b.state["open_positions"] == [] and b.state["balance"] == 300.0
    assert [p["pair"] for p in b.study["open_positions"]] == ["EURUSD"]
    p = b.study["open_positions"][0]
    assert p["strategy"] == "nunzio" and p["step_every"] == 15 and p["steps"] == [[15.0, 5.0], [30.0, 15.0]] and not p.get("exit_at")
    assert abs(p["risk_eur"] - 300 * b.settings["rischio_pct"] / 100 * nunzio.RISK_MULT) < 0.02


def test_notizie_e_perdita_del_giorno_valgono_ancora(monkeypatch):
    b = bot(monkeypatch, news="notizia importante")
    go(b)
    assert not b.study["open_positions"]
    b = bot(monkeypatch)
    b.study["closed"] = [{"strategy": "nunzio", "closed_at": "2026-12-29T08:00:00Z", "pnl_eur": -7.0}]
    go(b)
    assert not b.study["open_positions"] and b.nunzio_loss_today() > 2


def test_sul_conto(monkeypatch):
    assert nunzio.ON_ACCOUNT                       # scelta di Drew del 28/12/2026: la Fusione ha indici e valute
    b = bot(monkeypatch, account=True)
    b.study["open_positions"] = [{"pair": "GBPUSD", "strategy": "nunzio"}]       # rimasta sulla carta: non blocca il conto
    go(b); go(b, "USDCHF", 0.86)
    assert [p["pair"] for p in b.state["open_positions"]] == ["EURUSD"] and len(b.study["open_positions"]) == 1
    assert b.state["open_positions"][0]["strategy"] == "nunzio" and b.state["open_positions"][0]["step_every"] == 15
