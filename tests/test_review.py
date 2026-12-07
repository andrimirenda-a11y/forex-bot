"""Errori trovati nella revisione di dicembre 2026: ognuno ha il suo test, così non tornano."""
import sys
import tempfile
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bot.main as M  # noqa: E402
from bot import broker  # noqa: E402

RATES = {"USD": 1.08, "GBP": .85, "JPY": 165, "CHF": .95, "CAD": 1.5, "AUD": 1.65}
SIZING = {"lots": 1.0, "risk_eur": 100, "pip_value_eur": 9.26, "margin_eur": 100}
T0 = pd.Timestamp("2026-12-07 09:00", tz="UTC")


def make_bot(monkeypatch):
    tmp = Path(tempfile.mkdtemp())
    for name in ["SETTINGS_FILE", "STATE_FILE", "HISTORY_FILE", "SIGNALS_FILE", "EQUITY_FILE", "LOG_FILE",
                 "CALIBRATION_FILE", "BACKTEST_FILE"]:
        monkeypatch.setattr(M, name, tmp / (name.lower().replace("_file", "") + ".json"))
    sent = []
    monkeypatch.setattr(M.telegram, "send", lambda chat, text: sent.append(text) or True)
    b = M.Bot()
    b.news_events = lambda: []
    b.rates = dict(RATES)
    b.now = T0.to_pydatetime()
    return b, sent


def test_lock_and_close_in_same_check_keeps_history(monkeypatch):
    """Guadagno bloccato su una posizione e stop su un'altra nello stesso controllo:
    prima il bot andava in errore e l'operazione chiusa spariva dallo storico."""
    b, sent = make_bot(monkeypatch)
    idx = pd.date_range(T0 - pd.Timedelta(minutes=60), periods=4, freq="15min")
    broker.open_position(b.state, "EURUSD", "BUY", 1.1000, 1.0990, 1.12, SIZING, 50, "x",
                         T0 - pd.Timedelta(hours=1), {"breakeven_r": 0, "trail": (1.5, 1.0)})
    broker.open_position(b.state, "GBPUSD", "SELL", 1.3000, 1.3010, 1.28, SIZING, 50, "x",
                         T0 - pd.Timedelta(hours=1), {"breakeven_r": 0, "trail": (1.5, 1.0)})
    b.m15 = {
        "EURUSD": pd.DataFrame({"open": [1.1] * 4, "high": [1.1002, 1.1003, 1.1004, 1.1030],
                                "low": [1.0998] * 4, "close": [1.1001, 1.1001, 1.1001, 1.1025]}, index=idx),
        "GBPUSD": pd.DataFrame({"open": [1.3] * 4, "high": [1.3001, 1.3001, 1.3001, 1.3015],
                                "low": [1.2999] * 4, "close": [1.3, 1.3, 1.3, 1.3012]}, index=idx),
    }
    bal, hl = b.state["balance"], len(b.history)
    b.manage_positions()
    assert len(b.history) == hl + 1 and b.history[-1]["pair"] == "GBPUSD"
    assert abs((b.state["balance"] - bal) - b.history[-1]["pnl_eur"]) < 0.01
    assert any("guadagno bloccato" in s for s in sent)
    assert not any("pareggio" in s for s in sent)          # niente messaggio doppio e sbagliato


def _tick(df, price, now):
    """Come fa il bot: il prezzo in tempo reale diventa una riga dopo l'ultima candela, con l'ora della quotazione."""
    slot = now.floor("15min")
    if slot <= df.index[-1]:
        slot = df.index[-1] + pd.Timedelta(seconds=1)
    return pd.concat([df, pd.DataFrame({"open": [price], "high": [price], "low": [price], "close": [price],
                                        "live": [now.timestamp()]}, index=[slot])])


def test_trail_on_live_price_ignores_older_candle():
    """Lo stop sale grazie al prezzo in tempo reale: la candela di prima (minimi vecchi) non deve chiuderla."""
    st = {"open_positions": [], "balance": 10000.0}
    t0 = pd.Timestamp("2026-12-07 08:00", tz="UTC")
    broker.open_position(st, "EURUSD", "BUY", 1.1000, 1.0990, 1.12, SIZING, 50, "x", t0, {"breakeven_r": 0, "trail": (1.5, 1.0)})
    df = pd.DataFrame({"open": [1.1000, 1.1001], "high": [1.1003, 1.1002], "low": [1.0998, 1.1000], "close": [1.1001, 1.1001]},
                      index=pd.DatetimeIndex([t0, t0 + pd.Timedelta(minutes=15)]))
    broker.manage(st, {"EURUSD": df}, RATES, t0 + pd.Timedelta(minutes=16))
    for price, now in ((1.1008, t0 + pd.Timedelta(minutes=20)), (1.1018, t0 + pd.Timedelta(minutes=22)),
                       (1.1017, t0 + pd.Timedelta(minutes=22, seconds=5))):
        df = _tick(df, price, now)
        closed = broker.manage(st, {"EURUSD": df}, RATES, now)
        assert not closed, closed
    pos = st["open_positions"][0]
    assert pos["sl"] > pos["entry"]
    # ora il prezzo torna davvero sotto lo stop nuovo: deve chiudere in guadagno
    df = _tick(df, 1.1005, t0 + pd.Timedelta(minutes=23))
    closed = broker.manage(st, {"EURUSD": df}, RATES, t0 + pd.Timedelta(minutes=23))
    assert closed and closed[0]["result"] == "PROTETTO" and closed[0]["pnl_eur"] > 0


def test_stop_jumped_over_exits_at_real_price():
    """Se il prezzo salta oltre lo stop (notizia, buco tra due controlli) si esce al prezzo vero, non allo stop."""
    st = {"open_positions": [], "balance": 10000.0}
    t0 = pd.Timestamp("2026-12-07 08:00", tz="UTC")
    broker.open_position(st, "EURUSD", "BUY", 1.1000, 1.0990, 1.12, SIZING, 50, "x", t0, {"breakeven_r": 0})
    df = pd.DataFrame({"open": [1.1000, 1.0980], "high": [1.1003, 1.0985], "low": [1.0995, 1.0975], "close": [1.1001, 1.0980]},
                      index=pd.DatetimeIndex([t0, t0 + pd.Timedelta(minutes=15)]))
    closed = broker.manage(st, {"EURUSD": df}, RATES, t0 + pd.Timedelta(minutes=31))
    assert closed[0]["result"] == "SL" and abs(closed[0]["exit"] - 1.0980) < 0.0002
    assert closed[0]["r_multiple"] < -1.5


def test_news_shield_ignores_dip_before_the_move(monkeypatch):
    """Lo scudo notizie porta lo stop a pareggio: un calo sotto l'ingresso avvenuto PRIMA non deve chiudere."""
    b, _ = make_bot(monkeypatch)
    t_open = T0 - pd.Timedelta(minutes=40)
    pos = broker.open_position(b.state, "EURUSD", "BUY", 1.1000, 1.0990, 1.12, SIZING, 50, "x", t_open, {"breakeven_r": 0})
    pos["exit_at"] = "2026-12-07T20:00:00Z"
    idx = pd.date_range(T0 - pd.Timedelta(minutes=15), periods=2, freq="15min")
    # candela in corso: è scesa a 1.0996 (sotto l'ingresso) e poi risalita a 1.1006
    b.m15 = {"EURUSD": pd.DataFrame({"open": [1.1001, 1.0999], "high": [1.1003, 1.1007],
                                     "low": [1.0999, 1.0996], "close": [1.0999, 1.1006]}, index=idx)}
    b.state["last_prices"]["EURUSD"] = {"price": 1.1006, "time": M.iso(T0)}
    ev = [{"time": T0 + pd.Timedelta(minutes=10), "currency": "USD", "title": "Non-Farm Payrolls"}]
    b.news_events = lambda: ev
    b._events, b._events_t = ev, 1e18
    b.news_shield()
    assert pos["be_moved"] and pos["sl"] == broker.be_price(pos)
    closed = broker.manage(b.state, b.m15, RATES, T0)
    assert not closed and b.state["open_positions"]


def test_old_live_prices_not_rechecked_after_trail():
    """Tra un ricaricamento e l'altro si accumulano i prezzi in tempo reale: quelli vecchi (già controllati)
    non devono far scattare lo stop appena alzato. E dopo un ricaricamento il prezzo nuovo va controllato."""
    st = {"open_positions": [], "balance": 10000.0}
    t0 = pd.Timestamp("2026-12-07 08:00", tz="UTC")
    broker.open_position(st, "EURUSD", "BUY", 1.1000, 1.0990, 1.12, SIZING, 50, "x", t0, {"breakeven_r": 0, "trail": (1.5, 1.0)})
    real = pd.DataFrame({"open": [1.1000] * 2, "high": [1.1003] * 2, "low": [1.0998] * 2, "close": [1.1001] * 2},
                        index=pd.DatetimeIndex([t0, t0 + pd.Timedelta(minutes=15)]))
    df = real
    for price, m in ((1.1012, 20), (1.1030, 21), (1.1029, 22)):
        now = t0 + pd.Timedelta(minutes=m)
        df = _tick(df, price, now)
        assert not broker.manage(st, {"EURUSD": df}, RATES, now)
    # ricaricamento: candele vere di nuovo, più UNA quotazione nuova che è sotto lo stop -> deve chiudere
    now = t0 + pd.Timedelta(minutes=23)
    closed = broker.manage(st, {"EURUSD": _tick(real, 1.1015, now)}, RATES, now)
    # esce al prezzo vero (1.1015, meno il costo di uscita): prudente, come uno stop che "salta"
    assert closed and closed[0]["result"] == "PROTETTO" and 1.1014 < closed[0]["exit"] < 1.10195


def test_same_direction_indices_share_risk(monkeypatch):
    """Due indici già comprati oggi: il terzo acquisto rischia 1/radice(3), una vendita no."""
    b, _ = make_bot(monkeypatch)
    for pair in ("US500", "US30"):
        broker.open_position(b.state, pair, "BUY", 6000.0, 5980.0, 6400.0, {**SIZING, "lots": 0.1}, 50, "x",
                             T0 - pd.Timedelta(hours=1), {"breakeven_r": 0})
    b.history.append({"pair": "GER40", "side": "BUY", "opened_at": "2026-12-06T08:00:00Z"})   # ieri: non conta
    assert b.same_way_today("BUY") == 2
    assert b.same_way_today("SELL") == 0


def test_sizing_rounds_closer_to_target():
    """Rischio voluto 5,6 €: se 0,06 lotti rischiano 5,7 € (+2%) li prendo invece di 0,05 (4,75 €)."""
    from bot.risk import size_position
    s = size_position("GER40", 25000.0, 24905.0, 280.0, 280.0, {"rischio_pct": 2, "leva": 30}, {})
    assert abs(s["lots"] - 0.06) < 1e-9 and s["risk_eur"] <= 280 * 0.02 * 1.10
    s = size_position("GER40", 25000.0, 24865.0, 280.0, 280.0, {"rischio_pct": 2, "leva": 30}, {})
    assert abs(s["lots"] - 0.04) < 1e-9            # 0,05 sforerebbe del 20%: resta 0,04


def test_expectation_check():
    from bot.evaluate import expectation_check
    mk = lambda r, i: {"pair": "US30", "r_multiple": r, "opened_at": f"2026-12-{(i % 28) + 1:02d}T08:00:00Z"}
    assert expectation_check([mk(-1.0, i) for i in range(4)], {"US30"}) is None
    assert "poche" in expectation_check([mk(-1.0, i) for i in range(10)], {"US30"})
    assert "sotto le attese" in expectation_check([mk(-1.0, i) for i in range(25)], {"US30"})
    assert "nella norma" in expectation_check([mk(0.1 if i % 2 else -0.05, i) for i in range(25)], {"US30"})
    old = [{"pair": "US30", "r_multiple": -1.0, "opened_at": "2026-11-20T08:00:00Z"}] * 30   # regole vecchie: non contano
    assert expectation_check(old, {"US30"}) is None


def test_adapt_ignores_old_rules():
    from bot.adapt import live_results
    h = [{"pair": "US30", "r_multiple": -1.0, "opened_at": "2026-11-24T08:00:00Z", "closed_at": "2026-11-24T12:00:00Z"},
         {"pair": "US30", "r_multiple": 2.0, "opened_at": "2026-12-02T08:00:00Z", "closed_at": "2026-12-02T12:00:00Z"}]
    assert live_results(h, []) == {"US30": [2.0]}


def test_guest_can_only_look(monkeypatch):
    """Un amico può usare /stato, /posizioni, /statistiche; i comandi che cambiano qualcosa restano di Drew."""
    b, sent = make_bot(monkeypatch)
    out = []
    monkeypatch.setattr(M.telegram, "send", lambda chat, text, buttons=None: out.append((chat, text)) or True)
    b.state["tg_chat_id"] = 111
    cap = b.settings.get("capitale_iniziale")
    for cmd in ("/start", "/stato", "/posizioni", "/statistiche", "/capitale 99999", "/stop"):
        b.guest_command(222, cmd)
    assert all(chat == 222 for chat, _ in out) and len(out) == 6
    assert "conto finto tuo" in out[0][1]
    assert "99.999" in out[4][1] and "solo Drew" in out[5][1]          # /capitale cambia solo il SUO conto
    assert b.settings.get("capitale_iniziale") == cap and not b.settings.get("pausa")
    assert b.state["friends"]["222"]["start"] == 99999


def test_channel_menu_buttons(monkeypatch):
    """Menu nel canale: ogni pulsante risponde con un testo corto (Telegram ne mostra al massimo 200 caratteri)."""
    b, _ = make_bot(monkeypatch)
    broker.open_position(b.state, "GER40", "BUY", 25000.0, 24920.0, 26600.0, {**SIZING, "lots": 0.05}, 50, "x",
                         T0 - pd.Timedelta(hours=1), {"breakeven_r": 0})
    datas = [btn["callback_data"] for row in b.channel_menu() for btn in row if "callback_data" in btn]
    assert len(datas) == 4
    for d in datas:
        txt = b.button_text(d)
        assert 0 < len(txt) <= 200, (d, txt)
    assert "DAX" in b.button_text("m:pos")


def test_code_changed(monkeypatch):
    """Il bot riparte da solo quando su GitHub c'è codice nuovo (non deve aspettare 50 minuti)."""
    import subprocess
    sha_a, sha_b = "a" * 40, "b" * 40
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    assert not M.code_changed()                       # fuori da GitHub Actions: mai
    monkeypatch.setenv("GITHUB_SHA", sha_a)
    fake = lambda out: (lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out, stderr=""))
    monkeypatch.setattr(subprocess, "run", fake(f"{sha_a}\trefs/heads/main\n"))
    assert not M.code_changed()
    monkeypatch.setattr(subprocess, "run", fake(f"{sha_b}\trefs/heads/main\n"))
    assert M.code_changed()
    monkeypatch.setattr(subprocess, "run", fake(""))  # rete giù: non riparte
    assert not M.code_changed()


def test_friend_has_own_account(monkeypatch):
    """Ogni amico ha il suo conto: parte da 300 € quando entra e segue in % solo le operazioni chiuse dopo."""
    b, _ = make_bot(monkeypatch)
    b.state.update({"start_balance": 300.0, "balance": 306.0})
    b.history = [{"pair": "US30", "pnl_eur": 6.0, "closed_at": "2026-12-07T10:00:00Z", "opened_at": "2026-12-07T08:00:00Z"}]
    b.now = pd.Timestamp("2026-12-07 12:00", tz="UTC").to_pydatetime()
    txt = b.button_text("m:stato", 555, "Luca")
    assert "Creato il tuo conto" in txt and "300,00" in txt                    # l'operazione di prima non conta
    b.history.append({"pair": "GER40", "pnl_eur": 3.06, "closed_at": "2026-12-08T10:00:00Z", "opened_at": "2026-12-08T08:00:00Z"})
    b.state["balance"] = 309.06                                              # +1% per il bot
    acc, new = b.friend(555)
    assert not new and abs(acc["equity"] - 303.0) < 0.01 and acc["trades"] == 1 and acc["wins"] == 1
    assert "281" not in b.button_text("m:stato", 555) and "303,00" in b.button_text("m:stato", 555)
    assert "Conto finto" in b.button_text("m:stato")                          # Drew vede il conto del bot


def test_live_indices_have_fixed_confidence(monkeypatch):
    """Giro 5: sugli indici la fiducia adattiva non aiutava → rischio uguale (×1) per US500, US30, DAX."""
    b, _ = make_bot(monkeypatch)
    fid = b.fiducia()
    for p in ("US500", "US30", "GER40"):
        assert fid[p]["mult"] == 1.0 and fid[p]["livello"] == "fissa"


def test_exhausted_flag():
    """Giro 1: notte larga (≥0,35 del movimento medio) + trend fortissimo (≥1,5) = segnale 'esaurito'."""
    from bot import london
    df = pd.read_csv(Path(__file__).resolve().parent.parent / "research" / "h1L_US30.csv.gz", index_col=0)
    df.index = pd.to_datetime(df.index, utc=True)
    b = london.build(df[["open", "high", "low", "close"]].tail(6000))
    s = b[b.signal != 0]
    wr = (s.range_hi - s.range_lo) / s.datr
    assert (s.exhausted == ((wr >= 0.35) & (s.dstrength >= 1.5))).all() and 0 < s.exhausted.sum() < len(s)
