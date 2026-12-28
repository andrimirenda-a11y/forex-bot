"""Un "giro" del bot. Lanciato da GitHub Actions sempre acceso (controlla il mercato ogni minuto).

1. legge impostazioni e comandi Telegram
2. scarica i prezzi, aggiorna le posizioni aperte (stop / target / pareggio)
3. controlla i freni di sicurezza (perdita giornaliera/settimanale)
4. cerca nuovi segnali sulle candele orarie appena chiuse e apre le posizioni virtuali
5. si autovaluta e manda il report settimanale
6. resta in ascolto dei comandi Telegram per qualche minuto, poi salva tutto
"""
import json
import math
from pathlib import Path
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pandas as pd

from . import adapt, broker, data, evaluate, friends, learn, livelli, london, nunzio, profile, strategy, telegram, ristudio
from .config import (
    BACKTEST_FILE, CALIBRATION_FILE, DAILY_LOSS_LIMIT_PCT, DEFAULT_PARAMS, DEFAULT_SETTINGS,
    EQUITY_FILE, EUR_CROSSES, HISTORY_FILE, LESSONS_FILE, LOG_FILE, STUDY_FILE, MAX_OPEN_POSITIONS, MAX_PER_CURRENCY,
    NEWS_BLOCK_MINUTES, PAIRS, WARN_AFTER_MIN, SETTINGS_FILE, SIGNAL_VALID_MINUTES, SIGNALS_FILE, STATE_FILE,
    WEEKLY_LOSS_LIMIT_PCT, CFD_PAIRS, label,
)
from . import risk as risk_mod
from .risk import leverage_for, size_position
from .storage import iso, load, now_utc, parse, save

APP_URL = os.environ.get("APP_URL", "")
# canale Telegram "Forex Bot Drew – segnali" (creato il 6/12/2026): lì vanno solo aperture, chiusure e report,
# per chi segue senza poter dare comandi. Il bot vi è amministratore con il solo permesso di pubblicare.
CHANNEL_ID = "" if profile.FUSION else os.environ.get("TELEGRAM_CHANNEL", "-1005876792122").strip()


# ----------------------------------------------------------------- formattazione
def eur(x: float) -> str:
    s = f"{abs(x):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("-" if x < 0 else "") + s + " €"


def signed_eur(x: float) -> str:
    return ("+" if x >= 0 else "") + eur(x)


def px(pair: str, v: float) -> str:
    info = PAIRS[pair]
    if info.get("kind") == "cfd":
        return f"{v:.{max(0, round(-math.log10(info['pip']))) + 1}f}"
    return f"{v:.3f}" if info["pip"] == 0.01 else f"{v:.5f}"


def unit(pair: str) -> str:
    return "punti" if PAIRS[pair].get("kind") == "cfd" else "pip"


def rome(ts) -> str:
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    return t.tz_convert("Europe/Rome").strftime("%d/%m %H:%M")


# ----------------------------------------------------------------- stato
def thin_equity(curve: list, now, max_points: int = 5000) -> list:
    """Curva del conto senza perdere la storia (serve al grafico e al "calo massimo" dell'app):
    ultime 24 ore = 1 punto al minuto (il bot ne scrive uno ogni pochi secondi), fino a 30 giorni = 1 all'ora,
    prima = 1 al giorno. In ogni intervallo resta l'ULTIMO punto. Circa 1.440 + 720 + 1 punto al giorno."""
    now = pd.Timestamp(now).to_pydatetime()
    buckets: dict = {}
    for p in curve:
        try:
            t = parse(p["t"])
            age = (now - t).total_seconds()
        except Exception:  # noqa: BLE001
            continue
        sec = 60 if age <= 86400 else (3600 if age <= 30 * 86400 else 86400)
        buckets[(sec, int(t.timestamp()) // sec)] = (t, p)   # l'ultimo punto dell'intervallo sostituisce i precedenti
    out = [p for _, p in sorted(buckets.values(), key=lambda x: x[0])]
    return out[-max_points:]


def default_state(settings):
    cap = float(settings["capitale_iniziale"])
    return {
        "balance": cap, "equity": cap, "margin_used": 0.0, "start_balance": cap,
        "created": iso(now_utc()), "last_run": None, "open_positions": [], "last_prices": {},
        "paused_pairs": {}, "trading_halted_until": None, "halt_reason": None,
        "last_bar": {}, "tg_offset": 0, "tg_chat_id": None, "last_weekly_report": None,
        "last_error_notice": None, "last_calibration_seen": None,
    }



def locked_eur(pos):
    """Euro sicuri se lo stop (spostato in guadagno) venisse toccato adesso; None se lo stop non è in guadagno."""
    d = 1 if pos["side"] == "BUY" else -1
    gap = (pos["sl"] - broker.be_price(pos)) * d      # oltre il pareggio vero (ingresso + costo di uscita)
    if gap <= 1e-9:
        return None
    pip = PAIRS[pos["pair"]]["pip"]
    return round(pos.get("realized_eur", 0.0) + gap / pip * pos["pip_value_eur"], 2)


def entry_probs(pos):
    """Probabilità storiche all'apertura (docs/probs.json, creato da research/probs.py)."""
    try:
        tab = json.loads((Path(__file__).resolve().parent.parent / "docs" / "probs.json").read_text())
        left = (pd.Timestamp(pos["exit_at"]) - pd.Timestamp(pos["opened_at"])).total_seconds() / 3600
        hb = sum(left >= h for h in tab["hrs"])
        return tab["table"].get(f"{pos['pair']}:0|{hb}") or tab["table"].get(f"0|{hb}")
    except Exception:
        return None

def robust_offset(diffs) -> float:
    """Scarto tipico tra prezzo live e storico nelle ultime 7 ore, senza farsi ingannare da poche ore strane (vigilie,
    mercati quasi chiusi). 28/12/2026: due ore sballate del 24/12 lo azzeravano e la Fusione vedeva il DAX 40 punti
    troppo alto: ha comprato una rottura che non c'era. 0 se non è chiaro."""
    d = [float(x) for x in diffs[-7:]]
    if len(d) < 3:
        return 0.0
    med = float(pd.Series(d).median())
    if len(d) < 5:
        return med if med and all(x * med > 0 for x in d) and max(d) - min(d) <= abs(med) else 0.0
    good = [x for x in d if abs(x - med) <= 0.6 * abs(med)]
    return float(pd.Series(good).median()) if med and len(good) >= len(d) / 2 else 0.0


def offset_known(pair, diffs, price) -> bool:
    """La correzione tra prezzo live e storico di un indice è sicura? Se no non si decide col prezzo live."""
    if pair not in data.ALT_LIVE or robust_offset(diffs):
        return True
    d = diffs[-7:]                                   # nessuno scarto da correggere: va bene se è sempre minuscolo
    return len(d) >= 5 and max(abs(float(x)) for x in d) <= 0.0005 * price


# errore tipico del prezzo live corretto, in punti: a meno di 2 volte tanto dal livello non si sa se la rottura c'è
LIVE_ERR = {"GER40": 6.0, "US30": 6.0, "US500": 1.2}


def too_close(pair, row) -> bool:
    """Chiusura vista dal vivo a pochi punti dal massimo o minimo della notte: decide la candela vera (5-10 minuti).
    Prova del 28/12/2026 (2018-22 / 2023-24): R +50/+59 contro +39/+52 aprendo subito, aperture false da 217 a 4."""
    hour = pd.Timestamp(row.name).tz_convert(london.TZ).hour
    if pair not in LIVE_ERR or not london.RANGE_END <= hour < london.TRADE_END:
        return False
    return any(pd.notna(row.get(k)) and abs(float(row["close"]) - float(row[k])) < 2 * LIVE_ERR[pair]
               for k in ("range_hi", "range_lo"))


class Bot:
    def __init__(self):
        self.now = now_utc()
        self.settings = {**DEFAULT_SETTINGS, **load(SETTINGS_FILE, {})}
        self.settings_dirty = not SETTINGS_FILE.exists()
        self.state = {**default_state(self.settings), **load(STATE_FILE, {})}
        self.history = load(HISTORY_FILE, [])
        self.study = {"open_positions": [], "closed": [], "balance": 0.0, **load(STUDY_FILE, {})}
        self.lessons = load(LESSONS_FILE, {"filters": []})
        self.signals = load(SIGNALS_FILE, [])
        self.equity_curve = load(EQUITY_FILE, [])
        self.log_items = load(LOG_FILE, [])
        self.calibration = load(CALIBRATION_FILE, {})
        self.backtest = load(BACKTEST_FILE, {})
        env_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if env_chat and not self.state.get("tg_chat_id"):
            self.state["tg_chat_id"] = int(env_chat)
        self.rates = {}
        self.m15 = {}
        self.h1_ready = {}     # storico orario già pronto per il prossimo scoccare dell'ora (vedi prepare)
        self._prep_try = {}
        self._raw_seen = {}
        self.archive, self._arch_next = None, 0.0     # ristudio delle operazioni aperte (solo Fusione)
        self._wait_real = {}   # ora di ogni indice da decidere solo con la candela vera (vedi too_close)
        self._live_built = {}  # ultima ora di ogni strumento costruita col prezzo live
        self.hour_px = {}      # massimo/minimo/ultimo prezzo live visto in ogni ora, per strumento
        self.void_holiday_trades()

    def void_holiday_trades(self):
        """28/12/2026: operazioni aperte o chiuse a Natale/Capodanno con i prezzi di festa (prima della correzione del 27/12)
        non sono mai potute succedere davvero: le tolgo dallo storico e dall'esame, rimetto a posto il saldo e le tengo
        da parte in state['annullate_festa'] per trasparenza."""
        def bad(tr):
            return any(tr.get(k) and broker.holiday(pd.Timestamp(parse(tr[k]))) for k in ("opened_at", "closed_at"))
        kept = self.state.setdefault("annullate_festa", [])
        for box, rows, studio in ((self.state, self.history, False), (self.study, self.study["closed"], True)):
            out = [tr for tr in rows if bad(tr)]
            for tr in out:
                rows.remove(tr)
                box["balance"] = round(float(box.get("balance") or 0.0) - float(tr.get("pnl_eur") or 0.0), 2)
                kept.append({**tr, "studio": studio})
                self.log(f"{'Studio ' if studio else ''}{tr['pair']}: operazione annullata (prezzi di festa, mercato chiuso), "
                         f"{float(tr.get('r_multiple') or 0):+.2f}R tolti dal risultato")

    # ------------------------------------------------------------- utilità
    def log(self, msg, level="info"):
        print(f"[{level}] {msg}")
        self.log_items.append({"t": iso(now_utc()), "level": level, "msg": msg})
        self.log_items = self.log_items[-1000:]

    def tell(self, text, public=False):
        telegram.send(self.state.get("tg_chat_id"), profile.TAG + text)
        if public and CHANNEL_ID and not profile.FUSION and self.settings.get("canale_attivo", True):
            try:
                telegram.send(int(CHANNEL_ID), text, buttons=[("📱 Apri l'app (grafici e operazioni in diretta)", APP_URL)])
            except Exception as e:  # noqa: BLE001
                print("canale Telegram non raggiungibile:", e)

    def params_for(self, pair):
        cal = (self.calibration.get("pairs") or {}).get(pair) or {}
        return {**DEFAULT_PARAMS, **(cal.get("params") or {})}

    def strategy_for(self, pair):
        """Strategia principale se ha superato l'esame su questa coppia, altrimenti quella in prova."""
        cal = (self.calibration.get("pairs") or {}).get(pair) or {}
        if cal.get("enabled"):
            return "main"
        if self.settings.get("strategia_prova", True):
            return "prova"
        return None

    def pair_enabled(self, pair):
        cal = (self.calibration.get("pairs") or {}).get(pair)
        if self.strategy_for(pair) is None:
            if cal is None:
                return False, "non ancora calibrata"
            return False, cal.get("note") or "disattivata dalla calibrazione"
        if pair not in self.settings.get("coppie_attive", []):
            return False, "disattivata nelle impostazioni"
        if pair in self.state.get("paused_pairs", {}):
            return False, "in pausa: " + self.state["paused_pairs"][pair]["reason"]
        return True, None

    # ------------------------------------------------------------- impostazioni / reset
    def apply_settings(self):
        s = self.settings
        if not s.get("strumenti_cfd_v1"):     # una volta sola: attiva oro, argento e indici
            s["coppie_attive"] = list(dict.fromkeys(list(s.get("coppie_attive", [])) + CFD_PAIRS))
            s["strumenti_cfd_v1"] = True
            s["dax_v1"] = True                # il DAX è già tra i CFD: niente secondo messaggio
            self.settings_dirty = True
            self.tell("🆕 <b>Nuovi strumenti nel conto finto</b>: " + ", ".join(label(p) for p in CFD_PAIRS) + ".\n"
                      "Nei test sugli ultimi 2 anni la strategia in prova è andata bene anche lì, "
                      "sia nel primo periodo che in quello di verifica. Sempre e solo soldi finti.")
        if not s.get("dax_v1"):              # una volta sola: aggiunge il DAX
            s["coppie_attive"] = list(dict.fromkeys(list(s.get("coppie_attive", [])) + ["GER40"]))
            s["dax_v1"] = True
            self.settings_dirty = True
            self.tell("🆕 <b>Nuovo strumento: DAX (Germania)</b>, con la stessa tattica di Dow Jones e S&P 500.\n"
                      "Provato su 8 anni: in guadagno sia negli anni per sviluppare, sia in quelli di verifica e conferma. "
                      "Sempre e solo soldi finti.")
        if not s.get("menu_v3") and telegram.enabled() and not profile.FUSION:   # una volta sola: menu per gli amici + menu completo per Drew
            s["menu_v3"] = True
            self.settings_dirty = True
            telegram.set_commands(self.state.get("tg_chat_id"))
        if not s.get("canale_menu_v1") and telegram.enabled() and CHANNEL_ID:
            s["canale_menu_v1"] = True
            self.settings_dirty = True
            if True:                           # menu fisso in cima al canale (i canali non hanno il menu dei comandi)
                mid = telegram.send(int(CHANNEL_ID), "📋 <b>Menu</b>: tocca un pulsante per vedere la situazione del bot "
                                    "in questo momento.", keyboard=self.channel_menu())
                if isinstance(mid, int) and not isinstance(mid, bool):
                    telegram.pin(int(CHANNEL_ID), mid)
        if not s.get("canale_v1") and CHANNEL_ID:   # una volta sola: presentazione nel canale
            s["canale_v1"] = True
            self.settings_dirty = True
            telegram.send(int(CHANNEL_ID),
                          "👋 <b>Benvenuto nel canale del Forex Bot di Drew</b>\n"
                          "Qui arrivano da sole le operazioni del bot: quando apre, quando blocca un guadagno, quando chiude, "
                          "e ogni domenica il riepilogo della settimana.\n"
                          "Strumenti: S&amp;P 500, Dow Jones e DAX. Conto con <b>soldi finti</b>: è una prova, "
                          "non un consiglio di investimento.")
        if profile.FUSION and not s.get("fusione_v1"):   # una volta sola: presentazione del secondo bot
            s["fusione_v1"] = True
            self.settings_dirty = True
            self.tell("👋 <b>Partito il secondo bot</b>, con un conto finto tutto suo da "
                      f"{eur(float(s['capitale_iniziale']))}.\n"
                      "Mescola i due progetti: sugli indici (S&amp;P 500, Dow Jones, DAX) le nostre regole, sulle valute "
                      "(EUR/USD, GBP/USD, AUD/USD, USD/JPY, USD/CHF) il metodo di Nunzio, con l'1% di rischio.\n"
                      "Onestà: nei test sui nostri anni il metodo di Nunzio sulle valute perdeva. Qui lo vediamo dal vivo, "
                      "con soldi finti, senza toccare il bot principale.\n"
                      "I suoi messaggi iniziano sempre con 🧬. Nell'app: pulsante «🧬 Fusione» in alto.")
        if s.get("reset_conto"):
            cap = float(s["capitale_iniziale"])
            chat, offset = self.state.get("tg_chat_id"), self.state.get("tg_offset", 0)
            amici = self.state.get("friends", {})
            self.state = default_state(s)
            self.state["friends"] = amici      # i conti degli amici ripartono da sé, non si cancellano
            self.state["tg_chat_id"], self.state["tg_offset"] = chat, offset
            self.history, self.signals, self.equity_curve = [], [], []
            s["reset_conto"] = False
            self.settings_dirty = True
            self.log(f"Conto virtuale azzerato a {eur(cap)}")
            self.tell(f"🔄 Conto virtuale azzerato. Capitale di partenza: <b>{eur(cap)}</b>")
            return
        cap = float(s["capitale_iniziale"])
        if abs(cap - self.state["start_balance"]) > 0.005:
            diff = cap - self.state["start_balance"]
            self.state["balance"] = round(self.state["balance"] + diff, 2)
            self.state["start_balance"] = cap
            self.log(f"Capitale cambiato: {signed_eur(diff)} sul conto (nuovo capitale iniziale {eur(cap)})")

    # ------------------------------------------------------------- prezzi
    def warn_once(self, key, msg, err=None, hours=3, after_min=WARN_AFTER_MIN):
        """Intoppi passeggeri: li scrivo negli eventi solo se la fonte non risponde da almeno
        `after_min` minuti di fila (i rifiuti di un minuto si risolvono da soli e riempivano il registro),
        e comunque al massimo una volta ogni `hours` ore."""
        print("avviso:", key, err)
        fails = self.state.setdefault("fail_since", {})
        first = parse(fails.get(key))
        if first is None:
            fails[key] = iso(self.now)
            return
        if self.now - first < timedelta(minutes=after_min):
            return
        # se riguarda uno strumento che apre sul conto (o il cambio del dollaro) da più di un'ora, lo dico su Telegram
        # (controllo separato dal registro: prima l'avviso arrivava solo dopo 3 ore e mezza)
        if any(p in key for p in london.LIVE_PAIRS) or "rate-USD" in key:
            tg = self.state.setdefault("warn_tg_times", {})
            last_tg = parse(tg.get(key))
            if self.now - first >= timedelta(minutes=60) and (not last_tg or self.now - last_tg >= timedelta(hours=6)):
                tg[key] = iso(self.now)
                self.tell(f"⚠️ <b>Problema dati</b>: {msg} (da {int((self.now - first).total_seconds() // 60)} minuti). "
                          "Finché non torna, su quello strumento non apro nuove operazioni.")
        seen = self.state.setdefault("warn_times", {})
        last = parse(seen.get(key))
        if last and self.now - last < timedelta(hours=hours):
            return
        seen[key] = iso(self.now)
        self.log(msg, "warn")

    def source_ok(self, key):
        """La fonte ha risposto: azzero il conteggio dei rifiuti."""
        self.state.setdefault("fail_since", {}).pop(key, None)

    def wake_up(self):
        """Appena ripartito: scaricare tutto può richiedere anche 10 minuti. Intanto le operazioni aperte si seguono già
        col solo prezzo live (e i cambi salvati), così gli stop non restano mai scoperti."""
        self.rates.update({k: v for k, v in (self.state.get("rates") or {}).items() if k not in self.rates})
        for pair in {p["pair"] for p in self.state["open_positions"] + self.study["open_positions"]}:
            q = self.quote(pair)
            if q:
                self.m15[pair] = pd.DataFrame({k: [q[0]] for k in ("open", "high", "low", "close")} | {"live": [q[1].timestamp()]},
                                              index=[q[1].floor("15min")])

    def load_prices(self, fast=False):
        """fast: allo scoccare dell'ora, se è già tutto preparato (vedi prepare), prende solo i prezzi live."""
        if not self.m15:
            self.wake_up()
        rate_err = {}
        for cur, sym in ({} if fast else EUR_CROSSES).items():
            self.guard()
            try:
                df = data.candles(sym, "15m", "5d")
                self.rates[cur] = float(df["close"].iloc[-1])
                self.source_ok(f"rate-{cur}")
            except Exception as e:  # noqa: BLE001
                rate_err[cur] = e
        for pair, info in ({} if fast else PAIRS).items():
            self.guard()
            try:
                df = data.candles(info["yahoo"], "15m", "5d")
                self.m15[pair] = df
                self.source_ok(f"m15-{pair}")
                self.state["last_prices"][pair] = {"price": round(float(df["close"].iloc[-1]), 6),
                                                   "time": iso(df.index[-1])}
            except Exception as e:  # noqa: BLE001
                self.warn_once(f"m15-{pair}", f"{label(pair)}: fonte prezzi momentaneamente occupata, riprovo da solo.", e)
        # prezzo di ADESSO (Swissquote): aggiunto come ultima mini-candela, così stop e obiettivi
        # vengono controllati in pochi secondi invece di aspettare i file orari di Dukascopy
        pairs = list(self.m15)
        with ThreadPoolExecutor(max_workers=6) as ex:        # tutti insieme: 12 richieste in fila costavano secondi
            quotes = dict(zip(pairs, ex.map(self.quote, pairs)))
        for pair in pairs:
            q = quotes[pair]
            if not q:
                continue
            price, t = q
            self.note_quote(pair, price, t)
            df = self.m15[pair]
            slot = t.floor("15min")
            if len(df) and slot <= df.index[-1]:
                slot = df.index[-1] + pd.Timedelta(seconds=1)   # dopo l'ultima candela vera
            live = pd.DataFrame({"open": [price], "high": [price], "low": [price], "close": [price], "live": [pd.Timestamp(t).timestamp()]},
                                index=[slot])
            self.m15[pair] = pd.concat([df, live])
            self.state["last_prices"][pair] = {"price": round(price, 6), "time": iso(t), "live": True}
            if pair in ("EURUSD",):
                self.rates["USD"] = price
        # se manca qualche cambio lo ricaviamo dalle coppie
        if "USD" in self.rates:
            usd = self.rates["USD"]
            lp = {p: v["price"] for p, v in self.state["last_prices"].items()}
            for cur, pair, inv in (("JPY", "USDJPY", False), ("CHF", "USDCHF", False),
                                   ("CAD", "USDCAD", False), ("AUD", "AUDUSD", True), ("GBP", "GBPUSD", True)):
                if cur not in self.rates and pair in lp:
                    self.rates[cur] = usd / lp[pair] if inv else usd * lp[pair]
        # cambio ricavato dalle coppie: nessun problema da segnalare
        for cur, e in rate_err.items():
            if cur in self.rates:
                self.source_ok(f"rate-{cur}")
            else:
                self.warn_once(f"rate-{cur}", f"Cambio EUR/{cur}: fonte prezzi momentaneamente occupata, riprovo da solo.", e)
        self.state["rates"] = {k: round(float(v), 6) for k, v in self.rates.items()}      # servono alla ripartenza
        return len(self.m15) > 0 and "USD" in self.rates

    def guard(self):
        """Durante gli scarichi lunghi (inizio ora) gli stop vanno controllati lo stesso ogni pochi secondi."""
        fast = float(os.environ.get("FAST_SECONDS", "0") or 0)
        if not fast or time.time() - getattr(self, "_last_fast", 0) < fast:
            return
        self._last_fast = time.time()
        ops = self.state["open_positions"] + self.study["open_positions"]
        if not ops or any(PAIRS[p["pair"]]["quote"] not in {"EUR", *self.rates} for p in ops):
            return                     # niente da seguire, o cambi non ancora caricati (primo giro)
        try:
            self.quick_check()
        except Exception as e:  # noqa: BLE001
            print("controllo veloce non riuscito:", e)

    def prepare(self):
        """Tra un controllo e l'altro prepara lo storico orario, uno strumento per volta: allo scoccare dell'ora serve
        solo il prezzo live e la decisione arriva in pochi secondi."""
        now = pd.Timestamp(now_utc())
        prev = now.floor("h") - pd.Timedelta(hours=1)          # ultima candela che oggi è già chiusa
        if now - now.floor("h") < pd.Timedelta(minutes=12) or near_hour():
            return
        if now.minute >= 45 and time.time() - getattr(self, "_events_t", 0) > 1000:
            self._events_t = 0                                 # calendario notizie fresco prima dell'ora
            self.news_events()
            return
        for pair in scan_order():
            df = self.h1_ready.get(pair)
            if not self.pair_enabled(pair)[0] or (df is not None and df.index[-1] == prev):
                continue
            if time.time() - self._prep_try.get(pair, 0) < 120:
                continue
            self._prep_try[pair] = time.time()
            try:
                df = data.closed_only(data.candles(PAIRS[pair]["yahoo"], "1h", "180d"), pd.Timedelta(hours=1), now)
                if len(df):
                    self.measure_diff(pair, df)
                    self.verify_open(pair, df)
                    self.h1_ready[pair] = df
            except Exception as e:  # noqa: BLE001
                print("storico non ancora pronto:", pair, e)
            return                                             # uno solo per volta: gli stop vengono prima

    def verify_open(self, pair, h1):
        """Indici: il segnale era nato col prezzo live. Quando arriva la candela vera di quell'ora lo ricontrollo:
        se la rottura non c'era, l'operazione si chiude subito invece di restare aperta per sbaglio."""
        for pos in self.state["open_positions"] + self.study["open_positions"]:
            v = pos.get("verify")
            if not v or pos["pair"] != pair or pd.Timestamp(v["bar"]) not in h1.index:
                continue
            past = h1[h1.index <= pd.Timestamp(v["bar"])]
            mod = livelli if v["mode"] == "livelli" else london
            row = mod.build(past, {"breakeven_r": 0, "rr": london.TP_R, "targets": london.TARGETS,
                                   "be_after_target": True, "trail": london.TRAIL}).iloc[-1]
            pos.pop("verify")
            if int(row["signal"]) == (1 if pos["side"] == "BUY" else -1):
                self.log(f"{pair}: ricontrollato con la candela vera, la rottura c'era")
            else:
                pos["false_break"] = True
                self.log(f"{pair}: la candela vera dice che la rottura non c'era, chiudo l'operazione", "warn")

    def ready_h1(self, pair):
        """Storico preparato + candela appena chiusa fatta col prezzo live; None se non è pronto (allora si scarica)."""
        df = self.h1_ready.get(pair)
        now = pd.Timestamp(self.now)
        if df is None or df.index[-1] != now.floor("h") - pd.Timedelta(hours=2):
            return None
        self.refresh_quote(pair)
        out = self.with_live_bar(pair, df)
        return out if len(out) > len(df) else None

    def all_ready(self) -> bool:
        now = pd.Timestamp(now_utc())
        want = now.floor("h") - pd.Timedelta(hours=2)
        return (now - now.floor("h") < pd.Timedelta(minutes=LIVE_BAR_MINUTES) and "USD" in self.rates
                and set(self.m15) == set(PAIRS)
                and all(p in self.h1_ready and self.h1_ready[p].index[-1] == want
                        for p in PAIRS if self.pair_enabled(p)[0]))

    def note_quote(self, pair, price, t):
        """Ricorda massimo, minimo e ultimo prezzo live di ogni ora (ultime 4): serve alla candela costruita dal vivo."""
        t = pd.Timestamp(t)
        hours = self.hour_px.setdefault(pair, {})
        r = hours.setdefault(t.floor("h"), {"high": price, "low": price})
        r.update(high=max(r["high"], price), low=min(r["low"], price), last=price, t=t)
        for k in sorted(hours)[:-4]:
            del hours[k]

    def quote(self, pair):
        """Prezzo live riportato al livello dei dati storici. Per gli indici le due fonti sono diverse (es. Dow Jones
        circa 50 punti più alto dal vivo): senza correzione rotture e stop sarebbero misurati male."""
        q = data.live_quote(pair)
        if not q:
            return None
        raw, t = float(q[0]), pd.Timestamp(q[1])
        if pair in data.ALT_LIVE:                  # queste fonti non dicono a che ora è il prezzo: se è fermo non è vivo
            old = self._raw_seen.get(pair)
            if old is None or old[0] != raw:
                self._raw_seen[pair] = (raw, t)
            elif t - old[1] > pd.Timedelta(minutes=10):
                return None
        if pair in data.ALT_LIVE and profile.FUSION:     # un prezzo al minuto, ultime 2 ore: serve al ristudio
            M, k = self.state.setdefault("min_px", {}).setdefault(pair, []), int(t.timestamp() // 60)
            if M and M[-1][0] == k:
                M[-1][1] = raw
            else:
                M.append([k, raw])
                del M[:-125]
        L = self.state.setdefault("live_close", {}).setdefault(pair, {})
        L[iso(t.floor("h"))] = [raw, iso(t)]       # ultimo prezzo dell'ora: resta salvato anche se il giro riparte
        for k in sorted(L)[:-3]:
            del L[k]
        return raw - self.live_offset(pair), t

    def live_offset(self, pair) -> float:
        """Scarto da togliere (vedi robust_offset).
        Con un'operazione aperta resta quello dell'ingresso, così lo stop non viene toccato per un cambio di misura."""
        if pair not in data.ALT_LIVE:
            return 0.0
        offs = self.state.setdefault("live_offset", {})
        ops = [p for p in self.state["open_positions"] + self.study["open_positions"] if p["pair"] == pair]
        if ops and offs.get(pair):
            return offs[pair]
        new = robust_offset(self.state.get("live_diff", {}).get(pair, []))
        offs[pair] = round(new, 6) if new else offs.get(pair) or 0.0       # non chiaro: tengo l'ultimo buono, mai zero
        if ops and offs[pair]:                      # aperte quando lo scarto non era noto: le porto sulla stessa misura
            for p in ops:                           # (tutti i livelli insieme: guadagno e distanze non cambiano)
                for k in ("entry", "sl", "sl_initial", "tp", "tp_cap", "best_price", "chase_px", "signal_price"):
                    if isinstance(p.get(k), (int, float)) and p[k]:
                        p[k] = round(p[k] - offs[pair], 6)
                for tg in p.get("targets") or []:
                    if isinstance(tg, dict) and tg.get("price"):
                        tg["price"] = round(tg["price"] - offs[pair], 6)
        return offs[pair]

    def measure_diff(self, pair, h1):
        """Scarto tra il prezzo live a fine ora e la chiusura vera della stessa ora: state["live_diff"][pair]."""
        L = self.state.get("live_close", {}).get(pair, {})
        for k in sorted(L):
            hour, (raw, t) = pd.Timestamp(k), L[k]
            if hour not in h1.index:
                continue
            del L[k]                                # ogni ora conta una volta sola
            if hour + pd.Timedelta(hours=1) - pd.Timestamp(t) <= pd.Timedelta(seconds=70):
                D = self.state.setdefault("live_diff", {}).setdefault(pair, [])
                half = PAIRS[pair]["spread"] * PAIRS[pair]["pip"] / 2     # lo storico è il prezzo di vendita, il live è a metà
                D.append(round(raw - float(h1.at[hour, "close"]) - half, 6))
                del D[:-40]

    # ------------------------------------------------------------- posizioni
    def manage_study(self):
        """Le operazioni di studio seguono le stesse regole di quelle vere, ma non toccano il conto."""
        if not self.study["open_positions"]:
            return
        for tr in broker.manage(self.study, self.m15, self.rates, self.now):
            tr["studio"] = True
            self.study["closed"].append(tr)
            self.log(f"Studio {tr['pair']}: {tr['result']} {tr['r_multiple']:+.2f}R")
            if self.settings.get("notifiche_chiusura", True):
                self.tell(f"📝 <b>Operazione di studio chiusa – {label(tr['pair'])}</b>: {tr['r_multiple']:+.2f}R "
                          f"(con il conto abbastanza grande sarebbe stato {signed_eur(tr['pnl_eur'])}). Non tocca il tuo conto.")
        for pos in self.study["open_positions"]:
            pos.pop("events", None)

    def open_study(self, pair, side, entry, sl, tp, row, params, why, ctx=None, lesson=None, strategy=None):
        """Segnale valido che il conto non permette: lo seguo lo stesso 'sulla carta' per giudicare la strategia."""
        if any(p["pair"] == pair for p in self.study["open_positions"] + self.state["open_positions"]):
            self.log(f"Studio {pair} {side}: non lo seguo, c'è già un'operazione aperta su {label(pair)}")
            return
        info = PAIRS[pair]
        live = self.state["last_prices"].get(pair, {}).get("price")
        if live:
            moved = (live - entry) if side == "BUY" else (entry - live)
            if moved > 0.3 * abs(entry - sl) or (side == "BUY" and live <= sl) or (side == "SELL" and live >= sl):
                # stessa regola delle operazioni vere: ingresso già scappato -> non si entra (prima era silenzioso)
                self.log(f"Studio {pair} {side}: non lo seguo, il prezzo si era già mosso troppo dall'ingresso")
                return
            entry = live
        if broker.holiday(self.now):
            return
        sl_pips = abs(entry - sl) / info["pip"]
        if sl_pips <= 0:
            return
        eq = broker.equity(self.state)
        mult = float(row["risk_mult"]) if "risk_mult" in row and pd.notna(row["risk_mult"]) else 1.0
        mult *= self.fiducia().get(pair, {}).get("mult", 1.0)
        if strategy == "nunzio":
            mult = nunzio.RISK_MULT               # come sul conto: metà rischio, così i numeri si confrontano
        risk_eur = eq * self.settings["rischio_pct"] * mult / 100
        pv1 = risk_mod.pip_value_eur(pair, self.rates, 1.0)
        lots = risk_eur / (sl_pips * pv1)
        sizing = {"lots": round(lots, 4), "risk_eur": round(risk_eur, 2), "pip_value_eur": round(pv1 * lots, 4),
                  "margin_eur": 0.0}
        pos = broker.open_position(self.study, pair, side, entry, sl, tp, sizing, row["score"], why, self.now, params)
        pos["studio"] = True
        pos["ctx"] = ctx
        if strategy:
            pos["strategy"] = strategy
        if lesson:
            pos["lesson"] = f"{lesson['key']}={lesson['value']}"
        if "exit_at" in row and pd.notna(row["exit_at"]):
            pos["exit_at"] = iso(row["exit_at"])
        self.log(f"Studio {pair} {side}: seguito sulla carta ({why})")
        if self.settings.get("notifiche_apertura", True):
            self.tell(f"📝 <b>Operazione di studio – {label(pair)}</b> ({'compra' if side == 'BUY' else 'vendi'})"
                      + ("  📐 <i>Livello giornaliero</i>" if strategy == "livelli" else
                         "  ↩️ <i>Contro trend</i>" if strategy == "controtrend" else
                         "  🧬 <i>Metodo di Nunzio</i>" if strategy == "nunzio" else "") + "\n"
                      + ("Il prezzo è uscito dal range contro il trend: la regola non entra.\n"
                         if strategy == "controtrend" else f"Segnale valido, ma non la apro sul conto: {why}\n")
                      + "La seguo lo stesso sulla carta, così il test della strategia resta completo.")
        return pos

    def restudy(self):
        """Ristudio ogni 2 minuti delle operazioni aperte sugli indici (vedi bot/ristudio.py). Solo Fusione."""
        ops = [p for p in self.state["open_positions"] if p["pair"] in london.LIVE_PAIRS and p.get("strategy", "prova") == "prova"
               and p.get("trail") and not p.get("targets")]
        if not profile.FUSION or not ops:
            return
        if self.archive is None:
            if time.time() < self._arch_next:
                return
            self._arch_next = time.time() + 600
            try:
                self.archive = ristudio.Archive.load()
            except Exception as e:  # noqa: BLE001
                self.log(f"Ristudio: archivio non disponibile, tengo le regole normali ({e})", "warn")
                return
        for p in ops:
            now = pd.Timestamp(self.now)
            if now.timestamp() - p.get("rs_t", 0) < ristudio.EVERY_S or now - pd.Timestamp(p["opened_at"]) < pd.Timedelta(minutes=2):
                continue
            try:
                self.restudy_one(p, now)
            except Exception as e:  # noqa: BLE001
                print("ristudio non riuscito:", p["pair"], e)

    def restudy_one(self, p, now):
        pair, d = p["pair"], 1 if p["side"] == "BUY" else -1
        lp = self.state["last_prices"].get(pair) or {}
        if not lp.get("live") or now - pd.Timestamp(lp["time"]) > pd.Timedelta(seconds=30):
            return
        h1 = self.h1_ready.get(pair)
        if h1 is not None and len(h1) > 400:
            day = h1.resample("1D").agg({"high": "max", "low": "min"}).dropna()
            day = day[day.index < pd.Timestamp(p["opened_at"]).normalize()]
            p["rs_ctx"] = [round(float(h1["close"].iloc[-20:].mean()), 4), round(float((day["high"] - day["low"]).iloc[-14:].mean()), 4)]
        mv = ristudio.minute_moves(self.state.get("min_px", {}).get(pair, []), int(now.timestamp() // 60))
        if not p.get("rs_ctx") or mv is None or not p.get("exit_at"):
            return
        p["rs_t"] = now.timestamp()
        price, r = float(lp["price"]), abs(p["entry"] - p["sl_initial"])
        raw = float(self.state["min_px"][pair][-1][1])           # la spinta si misura tra prezzi della stessa fonte
        g = lambda x: (x - p["entry"]) * d / r  # noqa: E731
        left = (pd.Timestamp(p["exit_at"]) - now).total_seconds() / 3600
        if left <= 0.05:
            return
        best = max(0.0, g(p["best_price"]) if p.get("best_price") else 0.0, g(price))
        gain, back, tp = self.archive.choose(ristudio.features(
            g(price), best, left, (raw - mv[0]) * d / r, (raw - mv[1]) * d / r, mv[2] / r * 60 ** .5,
            (price - p["rs_ctx"][0]) * d / r, r / p["rs_ctx"][1]))
        p.setdefault("tp_cap", p["tp"])
        old = [p.get("chase", 0) or 0, p.get("rs_tp", 0) or 0]
        p["rs_n"] = p.get("rs_n", 0) + 1
        if gain > ristudio.MIN_GAIN and (back or tp):
            p["rs_moved"] = True                 # resta nello storico: serve a capire se il ristudio conviene
            p["chase"], p["chase_px"], p["rs_tp"] = back, price, tp
            new_tp = round(price + d * tp * r, 6) if tp else p["tp_cap"]
            if back:
                broker.move_sl(p, price - d * back * r, now)
        else:
            p["chase"], p["rs_tp"], back, tp, new_tp = 0, 0, 0, 0, p["tp_cap"]
        if new_tp != p["tp"]:
            p["tp"], p["tp_moved"] = new_tp, iso(now)
        what = [f"stop più vicino, a {back * p['risk_eur']:.2f} € dal prezzo" if back else "",
                f"take profit a {px(pair, new_tp)}" if tp else ""]
        text = " e ".join(x for x in what if x) or "conviene lasciarla correre, stop e take profit restano quelli normali"
        p["rs"] = {"t": iso(now), "text": text, "gain": round(gain, 2), "moved": bool(back or tp), "n": p["rs_n"]}
        if [back, tp] != old:
            self.log(f"Ristudio {pair}: {text} (vantaggio stimato {gain:+.2f}R)")
            if (back or tp) and now.timestamp() - p.get("rs_told", 0) > 1800 and self.settings.get("notifiche_chiusura", True):
                p["rs_told"] = now.timestamp()
                self.tell(f"🧠 <b>{label(pair)}: ho ristudiato l'operazione</b>\nHo messo {text}.\n"
                          f"Stop loss adesso: {px(pair, p['sl'])}")

    def uncap_nunzio(self):
        """Valute già aperte con il take profit fisso a 50 pip: passano alla regola nuova (scatti senza tetto)."""
        for p in self.state["open_positions"]:
            if p.get("strategy") != "nunzio" or not p.get("steps") or p.get("step_every"):
                continue
            d = 1 if p["side"] == "BUY" else -1
            p["step_every"] = nunzio.STEP_EVERY
            p["tp"] = round(p["entry"] + d * nunzio.TP_PIPS * PAIRS[p["pair"]]["pip"], 6)
            self.log(f"{p['pair']}: tolto il take profit fisso, lo stop sale ogni {nunzio.STEP_EVERY:g} pip")
            self.tell(f"🪜 <b>{label(p['pair'])}: tolto il tetto al guadagno</b>\n"
                      f"Niente più take profit fisso: ogni {nunzio.STEP_EVERY:g} pip di guadagno lo stop sale e la lascio correre.")

    def manage_positions(self):
        # (lo "scudo notizie", stop a pareggio prima delle notizie, è stato tolto il 7/12/2026: su 8 anni costava
        # 34R perché il picco della notizia chiudeva a zero operazioni che poi vincevano. Il blocco degli ingressi
        # ±60 minuti invece resta: le operazioni che evita perdono.)
        self.manage_study()
        if not self.state["open_positions"]:
            return
        self.uncap_nunzio()
        self.restudy()
        seen = {p["id"]: len(p.get("partials", [])) for p in self.state["open_positions"]}
        was_locked = {p["id"] for p in self.state["open_positions"] if locked_eur(p) is not None}
        closed = broker.manage(self.state, self.m15, self.rates, self.now)
        for p in self.state["open_positions"]:
            lk = locked_eur(p)
            if lk is not None and p["id"] not in was_locked:
                self.log(f"{p['pair']}: guadagno bloccato ({lk:+.2f} €)")
                if self.settings.get("notifiche_chiusura", True):
                    self.tell(f"🔒 <b>{label(p['pair'])}: guadagno bloccato</b>\n"
                              f"Lo stop ora segue il prezzo: anche se torna indietro, almeno <b>{signed_eur(lk)}</b> sono al sicuro.\n"
                              "Se continua ad andare bene, lo lascio correre.", public=True)
        for p in self.state["open_positions"]:
            for part in p.get("partials", [])[seen.get(p["id"], 0):]:
                n_done = p["partials"].index(part) + 1
                msg = (f"🎯 <b>{label(p['pair'])}: obiettivo {n_done} raggiunto</b>\n"
                       f"Incassati <b>{signed_eur(part['eur'])}</b> chiudendo 1/3 dell'operazione."
                       + ("\nLo stop è a pareggio: il resto dell'operazione non può più andare in perdita." if n_done == 1 else ""))
                self.log(f"{p['pair']}: obiettivo {n_done} raggiunto ({part['eur']:+.2f} €)")
                if self.settings.get("notifiche_chiusura", True):
                    self.tell(msg)
        for tr in closed:
            self.history.append(tr)
            emoji = {"TP": "🎯", "SL": "🛑", "BE": "⚖️", "TEMPO": "⏰", "PARZIALE": "✅", "PROTETTO": "🔒"}.get(tr["result"], "✖️")
            titolo = {"TP": "Take profit raggiunto", "SL": "Stop loss", "BE": "Chiuso a pareggio",
                     "TEMPO": "Chiuso a fine giornata",
                     "PARZIALE": "Chiuso a pareggio dopo aver incassato i primi obiettivi",
                     "PROTETTO": "Chiuso col guadagno bloccato (lo stop seguiva il prezzo)"}.get(tr["result"], tr["result"])
            if tr.get("false_break"):
                emoji, titolo = "↩️", "Chiuso subito: ricontrollando, la rottura non c'era"
            self.log(f"Chiuso {tr['pair']} {tr['side']}: {titolo}, {signed_eur(tr['pnl_eur'])}", "trade")
            if self.settings.get("notifiche_chiusura", True):
                self.tell(
                    f"{emoji} <b>{titolo} – {label(tr['pair'])}</b>\n"
                    f"{tr['side']} {tr['lots']:.2f} lotti · ingresso {px(tr['pair'], tr['entry'])} → uscita {px(tr['pair'], tr['exit'])}\n"
                    f"Risultato: <b>{signed_eur(tr['pnl_eur'])}</b> ({tr['pnl_pips']:+.1f} {unit(tr['pair'])}, {tr['r_multiple']:+.2f}R)\n"
                    f"Conto: {eur(self.state['balance'])}", public=True
                )
            d = learn.diary(tr)
            if d:
                tr["diario"] = d
                self.log(d.replace("<b>", "").replace("</b>", ""))
                if self.settings.get("notifiche_chiusura", True):
                    self.tell(d)
        for pos in self.state["open_positions"]:
            for ev in pos.pop("events", []):
                self.log(f"{pos['pair']}: {ev['msg']}")
                # il "guadagno bloccato" ha già il suo messaggio qui sopra: niente doppioni
                if self.settings.get("notifiche_chiusura", True) and not ev["msg"].startswith(("Guadagno bloccato", "Obiettivo")):
                    self.tell(f"🔒 <b>{label(pos['pair'])}</b>: {ev['msg']}")

    # ------------------------------------------------------------- freni di sicurezza
    def check_limits(self):
        if not self.settings.get("blocco_perdite", False):
            # conto finto: niente blocco per le perdite, così il test della strategia è completo
            # (da riattivare con "blocco_perdite": true quando si useranno soldi veri)
            if self.state.get("trading_halted_until"):
                self.state["trading_halted_until"], self.state["halt_reason"] = None, None
                self.log("Blocco per le perdite tolto: sul conto finto il bot continua sempre a operare")
                self.tell("🔓 Ho tolto il blocco per le perdite: visto che è una simulazione, il bot continua a operare "
                          "anche nelle settimane negative. Lo rimetteremo quando si passerà ai soldi veri.")
            return True
        halted = parse(self.state.get("trading_halted_until"))
        if halted and halted > self.now:
            return False
        if halted:
            self.state["trading_halted_until"], self.state["halt_reason"] = None, None
            self.log("Blocco di sicurezza terminato, il bot riprende a operare")
        eq = broker.equity(self.state)
        day_start = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
        week_start = day_start - timedelta(days=day_start.weekday())

        def pnl_since(t):
            return sum(x["pnl_eur"] for x in self.history if parse(x["closed_at"]) >= t) + \
                sum(p.get("unrealized_eur", 0) for p in self.state["open_positions"])

        base = max(eq, 1)
        d, w = pnl_since(day_start), pnl_since(week_start)
        reason, until = None, None
        if d <= -base * DAILY_LOSS_LIMIT_PCT / 100:
            reason, until = f"perdita giornaliera {eur(d)} oltre il limite del {DAILY_LOSS_LIMIT_PCT:.0f}%", day_start + timedelta(days=1)
        elif w <= -base * WEEKLY_LOSS_LIMIT_PCT / 100:
            reason, until = f"perdita settimanale {eur(w)} oltre il limite del {WEEKLY_LOSS_LIMIT_PCT:.0f}%", week_start + timedelta(days=7)
        if reason:
            self.state["trading_halted_until"], self.state["halt_reason"] = iso(until), reason
            self.log("Blocco di sicurezza: " + reason, "warn")
            self.tell(f"🧯 <b>Freno di sicurezza</b>: {reason}.\nNessun nuovo trade fino al {rome(until)}. "
                      "Le posizioni aperte restano protette da stop e target.")
            return False
        return True

    # ------------------------------------------------------------- segnali
    def exposure_ok(self, pair, side):
        sign = 1 if side == "BUY" else -1
        info = PAIRS[pair]
        new = {info["base"]: sign, info["quote"]: -sign}
        for cur, s in new.items():
            same = 0
            for p in self.state["open_positions"]:
                pi = PAIRS[p["pair"]]
                ps = 1 if p["side"] == "BUY" else -1
                if (pi["base"] == cur and ps == s) or (pi["quote"] == cur and -ps == s):
                    same += 1
            if same >= MAX_PER_CURRENCY:
                return False, f"già {same} posizioni esposte su {cur} nello stesso verso"
        return True, None

    def news_block(self, pair, events):
        info = PAIRS[pair]
        for ev in events:
            if ev["currency"] in (info["base"], info["quote"]):
                if abs((ev["time"] - pd.Timestamp(self.now)).total_seconds()) <= NEWS_BLOCK_MINUTES * 60:
                    return f"notizia importante: {ev['title']} ({ev['currency']}, {rome(ev['time'])})"
        return None

    def next_news(self, pair, events):
        info = PAIRS[pair]
        fut = [e for e in events if e["currency"] in (info["base"], info["quote"]) and e["time"] > pd.Timestamp(self.now)]
        return min(fut, key=lambda e: e["time"]) if fut else None

    def record_signal(self, pair, side, row, status, note=None, strategy=None):
        self.signals.append({
            "time": iso(self.now), "pair": pair, "side": side, "entry": round(float(row["entry"]), 6),
            "sl": round(float(row["sl"]), 6), "tp": round(float(row["tp"]), 6), "score": int(row["score"]),
            "status": status, "note": note,
            **({"strategy": strategy} if strategy == "livelli" else {}),
        })
        self.signals = self.signals[-500:]

    def news_events(self):
        """Calendario notizie importanti, riscaricato al massimo ogni 30 minuti."""
        if not hasattr(self, "_events") or time.time() - getattr(self, "_events_t", 0) > 1800:
            try:
                self._events = data.news_calendar()
            except Exception:  # noqa: BLE001
                self._events = getattr(self, "_events", [])
            self._events_t = time.time()
            nxt = sorted([e for e in self._events if e["time"] > pd.Timestamp(self.now)], key=lambda e: e["time"])[:1]
            msg = (f"Calendario notizie: {len(self._events)} notizie importanti" +
                   (f", prossima {nxt[0]['title']} ({nxt[0]['currency']}) alle {rome(nxt[0]['time'])}" if nxt else ""))
            if msg != getattr(self, "_events_msg", None):     # scrivo nel registro solo se è cambiato qualcosa
                self._events_msg = msg
                self.log(msg)
        return self._events

    def news_shield(self):
        """Come farebbe un trader: se sta per uscire una notizia importante (entro 15 minuti) sulle valute
        di un'operazione che è già in guadagno di almeno mezzo rischio, sposta lo stop a pareggio.
        In prova dal vivo: non si può verificare sul passato (manca lo storico delle notizie)."""
        events = self.news_events()
        if not events:
            return
        now = pd.Timestamp(self.now)
        for book, real in ((self.state, True), (self.study, False)):
            for pos in book["open_positions"]:
                if pos.get("be_moved"):
                    continue
                info = PAIRS[pos["pair"]]
                ev = next((e for e in events if e["currency"] in (info["base"], info["quote"])
                           and pd.Timedelta(0) <= e["time"] - now <= pd.Timedelta(minutes=15)), None)
                if not ev:
                    continue
                price = (book["last_prices"].get(pos["pair"], {}) if real else self.state["last_prices"].get(pos["pair"], {})).get("price")
                risk = abs(pos["entry"] - pos["sl_initial"])
                if not price or not risk:
                    continue
                r_now = (price - pos["entry"]) / risk * (1 if pos["side"] == "BUY" else -1)
                if r_now < 0.5:
                    continue
                pos["sl"] = broker.be_price(pos)
                pos["be_moved"] = True
                pos["news_shield"] = True
                pos["sl_moved"] = iso(self.now)   # le candele di prima non possono far scattare lo stop nuovo
                pos.setdefault("events", []).append({"t": iso(self.now), "msg": f"Stop a pareggio prima della notizia {ev['title']}"})
                if real:
                    self.log(f"{pos['pair']}: stop a pareggio prima della notizia {ev['title']} ({ev['currency']})")
                    self.tell(f"📰🛡️ <b>{label(pos['pair'])}</b>: alle {rome(ev['time'])} esce una notizia importante "
                              f"({ev['title']}, {ev['currency']}). L'operazione è in guadagno, quindi ho spostato lo stop a "
                              "pareggio: se la notizia fa saltare il prezzo, non perdiamo niente.")

    def scan(self, can_trade: bool):
        self._live_bars = []
        try:
            self._scan(can_trade)
        finally:
            if self._live_bars:      # una riga sola nel registro, non una per strumento
                sec = int(time.time() % 3600)
                self.log(f"Ora appena chiusa: ho deciso in {sec} secondi col prezzo in tempo reale "
                         f"({', '.join(self._live_bars)})")

    def _scan(self, can_trade: bool):
        events = self.news_events()
        for pair in scan_order():
            info = PAIRS[pair]
            self.guard()
            self.now = now_utc()       # ora vera della decisione, non quella d'inizio giro
            ok, why = self.pair_enabled(pair)
            if not ok:
                continue
            if self.state["last_bar"].get(pair) == iso(pd.Timestamp(self.now).floor("h") - pd.Timedelta(hours=1)):
                continue                   # ultima ora già analizzata: niente scarico inutile
            h1 = self.ready_h1(pair)
            if h1 is None:
                try:
                    h1 = data.candles(info["yahoo"], "1h", "180d")
                except Exception as e:  # noqa: BLE001
                    self.warn_once(f"h1-{pair}", f"{label(pair)}: fonte prezzi momentaneamente occupata, riprovo da solo.", e)
                    continue
                self.source_ok(f"h1-{pair}")
                h1 = data.closed_only(h1, pd.Timedelta(hours=1), self.now)
                self.measure_diff(pair, h1)
                self.verify_open(pair, h1)
                self.refresh_quote(pair)
                h1 = self.with_live_bar(pair, h1)
            if len(h1) < 900:
                self.log(f"{pair}: storico troppo corto ({len(h1)} ore)", "warn")
                continue
            last_bar = h1.index[-1]
            if self.state["last_bar"].get(pair) == iso(last_bar):
                continue  # candela già analizzata
            self.state["last_bar"][pair] = iso(last_bar)
            # la candela deve essere appena chiusa, non vecchia (es. weekend)
            if pd.Timestamp(self.now) - (last_bar + pd.Timedelta(hours=1)) > pd.Timedelta(minutes=SIGNAL_VALID_MINUTES):
                continue
            mode = self.strategy_for(pair)
            mod = london if mode == "prova" else strategy
            params = ({"breakeven_r": 0, "rr": london.TP_R, "targets": london.TARGETS, "be_after_target": True,
                       "trail": london.TRAIL}
                      if mode == "prova" else self.params_for(pair))
            if profile.FUSION and pair in nunzio.PAIRS_NZ:     # Fusione: sulle valute il metodo di Nunzio
                mode, mod, params = "nunzio", nunzio, {**nunzio.PARAMS, "pair": pair}
            built = mod.build(h1, params)
            if mode == "prova" and self._live_built.get(pair) == iso(last_bar) and too_close(pair, built.iloc[-1]):
                self._wait_real[pair] = self._live_built.pop(pair)
                self.state["last_bar"][pair] = iso(last_bar - pd.Timedelta(hours=1))     # da rifare appena arriva
                self._live_bars = [x for x in self._live_bars if x != label(pair)]
                self.log(f"{label(pair)}: prezzo a pochi punti dal livello, aspetto il dato ufficiale prima di decidere")
                continue
            cands = []
            row = built.iloc[-1]
            if row["signal"] != 0:
                cands.append((mode, mod, params, row))
            elif (mode == "prova" and pair in london.LIVE_PAIRS and int(row.get("ct_signal", 0) or 0) != 0
                  and not self.settings.get("pausa")):
                # rottura contro il trend: solo sulla carta, per vedere dal vivo come sarebbe andata
                ct_side = "BUY" if int(row["ct_signal"]) == 1 else "SELL"
                self.open_study(pair, ct_side, float(row["entry"]), float(row["ct_sl"]), float(row["ct_tp"]), row,
                                params, "rottura contro il trend: su 8 anni perdeva, la seguo solo sulla carta per "
                                "controllarla dal vivo", strategy="controtrend")
            # V4 (bot/livelli.py): aggiunta al London sugli indici, valutata a ogni chiusura oraria (finestre 07-10 e
            # 13-15 di Londra, le decide build). Se nella stessa candela segnalano entrambe, prima il London.
            if mode == "prova" and pair in livelli.PAIRS and pair in london.LIVE_PAIRS:
                try:
                    lrow = livelli.build(h1, params).iloc[-1]
                    if lrow["signal"] != 0:
                        cands.append(("livelli", livelli, params, lrow))
                except Exception as e:  # noqa: BLE001  (un errore di V4 non deve fermare il London)
                    traceback.print_exc()
                    self.log(f"{pair}: livelli giornalieri non calcolabili ({e})", "warn")
            for c_mode, c_mod, c_params, c_row in cands:
                self.act_on_signal(pair, c_mode, c_mod, c_params, c_row, events, can_trade)
            try:                                        # dopo le decisioni: così sa se ha aperto davvero
                self.think(pair, mode, built)
            except Exception as e:  # noqa: BLE001  (i "pensieri" per l'app non devono mai fermare il bot)
                self.log(f"{pair}: commento per l'app non calcolabile ({e})", "warn")

    def refresh_quote(self, pair, max_age=15):
        """Prezzo live fresco prima di decidere (tra l'inizio del giro e adesso possono essere passati molti secondi)."""
        lp = self.state["last_prices"].get(pair) or {}
        if lp.get("live") and abs(pd.Timestamp(self.now) - pd.Timestamp(lp["time"])) <= pd.Timedelta(seconds=max_age):
            return
        q = self.quote(pair)
        if q:
            self.note_quote(pair, *q)
            self.state["last_prices"][pair] = {"price": round(q[0], 6), "time": iso(q[1]), "live": True}

    def with_live_bar(self, pair, h1):
        """Se la fonte storica (Dukascopy) non ha ancora la candela oraria appena chiusa (a volte arriva con 5-10 minuti
        di ritardo, soprattutto sul DAX), la costruisco col prezzo in tempo reale di questo momento: così il segnale si
        valuta subito alla chiusura dell'ora e il prezzo non fa in tempo a scappare. Solo nei primi minuti dopo la
        chiusura e solo con un prezzo live freschissimo; quando arriva la candela vera l'ora risulta già analizzata."""
        if h1 is None or not len(h1):
            return h1
        now = pd.Timestamp(self.now)
        expected = now.floor("h") - pd.Timedelta(hours=1)          # apertura dell'ultima candela già chiusa
        if h1.index[-1] != expected - pd.Timedelta(hours=1) or now - now.floor("h") > pd.Timedelta(minutes=LIVE_BAR_MINUTES):
            return h1                                              # candela già arrivata, o buco più lungo: niente
        if self._wait_real.get(pair) == iso(expected):
            return h1                                              # troppo vicino al livello: aspetto la candela vera
        lp = self.state["last_prices"].get(pair) or {}
        if not lp.get("live") or not lp.get("price") or not lp.get("time"):
            return h1
        if abs(now - pd.Timestamp(lp["time"])) > pd.Timedelta(seconds=90):
            return h1                                              # prezzo live vecchio (mercato chiuso): non invento
        if not offset_known(pair, self.state.get("live_diff", {}).get(pair, []), float(lp["price"])):
            return h1                                              # non so di quanto è spostato: aspetto la candela vera
        prev, price = float(h1["close"].iloc[-1]), float(lp["price"])
        seen = self.hour_px.get(pair, {}).get(expected, {})        # massimo e minimo visti dal vivo in quell'ora
        bar = pd.DataFrame({"open": [prev], "high": [max(prev, price, seen.get("high", price))],
                            "low": [min(prev, price, seen.get("low", price))], "close": [price]},
                           index=pd.DatetimeIndex([expected], tz=h1.index.tz))
        self._live_built[pair] = iso(expected)
        cols = [c for c in h1.columns if c not in bar.columns]
        for c in cols:
            bar[c] = h1[c].iloc[-1]
        self._live_bars = getattr(self, "_live_bars", []) + [label(pair)]
        return pd.concat([h1, bar[h1.columns]])

    def think(self, pair, mode, built):
        """Una frase semplice per l'app: cosa sta guardando il bot su questo strumento, cosa aspetta e perché non entra.
        Salvata in state["thoughts"][pair] = {t, text, kind} (kind: wait / ready / done / no / open / study)."""
        th = self.state.setdefault("thoughts", {})
        row = built.iloc[-1]
        bar_end = built.index[-1] + pd.Timedelta(hours=1)
        open_here = any(p["pair"] == pair for p in self.state["open_positions"])
        kind, text = "wait", ""
        th_level = None          # (prezzo, verso) che una chiusura oraria deve superare: l'app mostra quanto manca
        if mode == "prova":
            live = pair in london.LIVE_PAIRS
            loc_end = bar_end.tz_convert(london.TZ)
            today = built[built.index.tz_convert(london.TZ).normalize() == built.index[-1].tz_convert(london.TZ).normalize()]
            hi, lo = row.get("range_hi"), row.get("range_lo")
            datr, tr = float(row.get("datr") or 0), int(row.get("dtrend") or 0)
            trend = "in salita" if tr == 1 else "in discesa" if tr == -1 else "senza direzione"
            it = lambda h: (pd.Timestamp(h).tz_convert("Europe/Rome")).strftime("%H:%M")  # noqa: E731
            if loc_end.hour < london.RANGE_END:
                part = today[today.index.tz_convert(london.TZ).hour < london.RANGE_END]
                text = (f"Sto guardando la notte: finora il prezzo è tra {px(pair, part['low'].min())} e "
                        f"{px(pair, part['high'].max())}. Trend dei giorni scorsi {trend}. Decido dalle 9 italiane."
                        if len(part) else "Aspetto la notte per disegnare il range di oggi.")
            elif not (pd.notna(hi) and pd.notna(lo)):
                kind, text = "no", "La notte ha poche candele (mercato fermo o festivo): oggi non entro."
            elif datr > 0 and (hi - lo) > london.WMAX * datr:
                kind, text = "no", (f"Notte troppo agitata (range {px(pair, lo)}–{px(pair, hi)}, più largo di metà del "
                                    f"movimento di un giorno normale): oggi non entro, su 8 anni questi giorni perdevano.")
            elif tr == 0:
                kind, text = "no", "Trend dei giorni scorsi senza una direzione chiara: oggi non entro."
            else:
                done = today[(today["signal"] != 0) | (today.get("ct_signal", 0) != 0)]
                win_open = loc_end.hour < london.TRADE_END
                if len(done):
                    r = done.iloc[0]
                    if r["signal"] != 0:
                        kind = "done"
                        t_sig = done.index[0] + pd.Timedelta(hours=1)
                        dec = [g for g in self.signals if g.get("pair") == pair and g.get("strategy") != "livelli"
                               and pd.Timestamp(g["time"]) >= t_sig - pd.Timedelta(minutes=5)]
                        if bool(r.get("exhausted", False)):
                            how = "ma il trend era già fortissimo (spinta esaurita): solo sulla carta."
                        elif not live:
                            how = "segnale valido, seguito sulla carta (strumento solo di studio)."
                        elif dec and dec[0].get("status") == "aperto":
                            how = "segnale valido, l'ho aperto."
                        elif dec:
                            how = f"segnale valido, ma non l'ho aperto: {dec[0].get('note') or 'filtro del bot'}."
                        else:
                            how = "segnale valido."
                        text = (f"Alle {it(t_sig)} il prezzo è uscito "
                                f"{'sopra' if r['signal'] == 1 else 'sotto'} il range nel verso del trend: " + how)
                    else:
                        kind = "no"
                        text = (f"Alle {it(done.index[0] + pd.Timedelta(hours=1))} il prezzo è uscito "
                                f"{'sopra' if r['ct_signal'] == 1 else 'sotto'} il range, ma CONTRO il trend ({trend}): "
                                + (("sul conto non entro, la seguo solo sulla carta ↩️." if any(
                                    p["pair"] == pair and p.get("strategy") == "controtrend" for p in
                                    self.study["open_positions"] + self.study.get("closed", [])[-20:]
                                    if str(p.get("opened_at", "")) >= iso(done.index[0])) else
                                    "sul conto non entro (e sulla carta non l'ho seguita: prezzo già scappato o "
                                    "un'altra operazione già aperta qui).") if live else "niente, nemmeno sulla carta."))
                elif win_open:
                    kind = "ready"
                    want, bad = ((f"compro se un'ora chiude sopra {px(pair, hi)}", f"sotto {px(pair, lo)}") if tr == 1 else
                                 (f"vendo se un'ora chiude sotto {px(pair, lo)}", f"sopra {px(pair, hi)}"))
                    th_level = (hi, 1) if tr == 1 else (lo, -1)
                    text = (f"Trend {trend}: {want} (entro le 14 italiane), se non c'è una notizia importante vicina "
                            f"e il prezzo non è già scappato. Se invece chiude {bad} è contro trend: non entro, la seguo "
                            f"solo sulla carta.")
                else:
                    kind = "no"
                    text = "Stamattina il prezzo è rimasto dentro il range della notte: nessuna rottura col metodo di Londra."
            if live and pair in livelli.PAIRS and loc_end.hour >= london.TRADE_END and not open_here:
                # pomeriggio: il metodo di Londra ha già deciso; ora conta la rottura dei livelli giornalieri (V4)
                lv_today = [g for g in self.signals if g.get("pair") == pair and g.get("strategy") == "livelli"
                            and pd.Timestamp(g["time"]).tz_convert(london.TZ).normalize() == loc_end.normalize()]
                w = livelli.watch(built) if loc_end.hour < 16 and not lv_today else None
                if lv_today:
                    g = lv_today[-1]
                    extra = ("📐 Nel pomeriggio ho trovato una rottura di livello giornaliero: " +
                             ("l'ho aperta." if g.get("status") == "aperto" else f"non aperta ({g.get('note') or 'filtro del bot'})."))
                elif loc_end.hour >= 16:
                    extra = "Per oggi ho finito con gli indici: la prossima occasione è domani mattina (decido dalle 9)."
                elif w and datr > 0 and abs(w[1] - float(built["close"].iloc[-1])) > datr:
                    extra = (f"📐 Fino alle 17 guardo i livelli giornalieri, ma il più vicino nel verso del trend "
                             f"({px(pair, w[1])}) è troppo lontano per arrivarci oggi.")
                elif w:
                    lvl_dir, lvl = w[0], w[1]
                    kind = "ready"
                    extra = (f"📐 Fino alle 17 guardo i livelli giornalieri: {'compro' if lvl_dir == 1 else 'vendo'} se un'ora "
                             f"chiude {'sopra' if lvl_dir == 1 else 'sotto'} {px(pair, lvl)} (zona dove nei giorni scorsi il "
                             f"prezzo si è fermato più volte).")
                    th_level = (lvl, lvl_dir)
                else:
                    extra = "📐 Fino alle 17 guardo i livelli giornalieri, ma oggi non c'è una zona vicina da rompere nel verso del trend."
                text = (text + " " + extra).strip()
            if not live and kind != "no":
                kind = "study"
        elif mode == "nunzio":
            h, lw, up = row.get("nz_hi"), row.get("nz_lo"), int(row.get("nz_up") or 0)
            if pd.notna(h) and pd.notna(lw):
                if up == 1:
                    kind, text = "ready", f"Trend a 4 ore in salita: compro se un'ora chiude sopra {px(pair, h)} (massimo delle ultime 20 ore)."
                    th_level = (float(h), 1)
                elif up == -1:
                    kind, text = "ready", f"Trend a 4 ore in discesa: vendo se un'ora chiude sotto {px(pair, lw)} (minimo delle ultime 20 ore)."
                    th_level = (float(lw), -1)
                else:
                    kind, text = "no", "Trend a 4 ore non chiaro: aspetto."
                if self.nunzio_loss_today() >= nunzio.DAILY_LOSS_PCT:
                    kind, text = "no", (f"Oggi le valute hanno già perso il {nunzio.DAILY_LOSS_PCT:g}% del conto: "
                                        f"regola di Nunzio, riprendo domani.")
                elif any(p["pair"] == pair for p in self.study["open_positions"]):
                    kind, text = "study", "La sto seguendo sulla carta, senza soldi sul conto."
                    th_level = None
                elif self.nunzio_open() and not open_here:
                    kind, text = "no", text + " Ma c'è già un'altra valuta aperta: la regola di Nunzio ne vuole una alla volta."
                if not nunzio.ON_ACCOUNT and kind == "ready":
                    kind, text = "study", text + " Solo sulla carta, senza soldi."
        else:
            return
        if open_here:
            kind, text = "open", "Ho un'operazione aperta qui: la seguo fino all'uscita (stop e uscita li vedi in Operazioni)."
        elif broker.holiday(self.now):
            kind, text = "no", "Mercato chiuso per festa: oggi non apro nulla, riprendo quando riapre."
        elif self.state.get("halt_reason") and kind in ("ready", "wait"):
            kind, text = "no", f"Conto fermo per sicurezza ({self.state['halt_reason']}): non apro nulla finché non riparte. " + text
        elif self.settings.get("pausa") and kind in ("ready", "wait"):
            kind, text = "no", "Bot in pausa dalle impostazioni: non apro nulla. " + text
        th[pair] = {"t": iso(bar_end), "text": text, "kind": kind}
        if th_level and kind == "ready" and pd.notna(th_level[0]):
            th[pair].update(lvl=round(float(th_level[0]), 6), dir=int(th_level[1]))

    def act_on_signal(self, pair, mode, mod, params, row, events, can_trade):
        """Filtri, dimensione e apertura (o scarto / operazione di studio) di un segnale della candela appena chiusa."""
        side = "BUY" if row["signal"] == 1 else "SELL"
        # filtri
        note = None
        study_ok = False
        if broker.holiday(self.now):
            note = "mercato chiuso per festa"
        elif not can_trade:
            note = self.state.get("halt_reason") or "bot in pausa"
            study_ok = True      # il conto è fermo per sicurezza, ma la strategia va comunque misurata
        elif self.settings.get("pausa"):
            note = "bot in pausa dalle impostazioni"
        elif mode == "prova" and pair not in london.LIVE_PAIRS:
            note = "su 8 anni di dati la rottura di Londra su questo strumento non rende: la seguo solo sulla carta"
            study_ok = True
        elif mode == "prova" and bool(row.get("exhausted", False)):
            note = ("notte molto agitata con un trend già fortissimo: su 8 anni queste rotture vanno quasi sempre "
                    "male (spinta esaurita), la seguo solo sulla carta")
            study_ok = True
        elif mode == "nunzio" and self.nunzio_open():
            note = "regola di Nunzio: una sola operazione sulle valute alla volta"
        elif mode == "nunzio" and self.nunzio_loss_today() >= nunzio.DAILY_LOSS_PCT:
            note = f"regola di Nunzio: oggi le valute hanno già perso il {nunzio.DAILY_LOSS_PCT:g}% del conto, riprendo domani"
        elif mode == "nunzio" and not nunzio.ON_ACCOUNT:
            note = self.news_block(pair, events)         # stesse regole del conto, ma senza soldi
            study_ok = not note
            note = note or "le valute perdono nelle prove su 7 anni: le seguo solo sulla carta"
        elif any(p["pair"] == pair for p in self.state["open_positions"]):
            note = "posizione già aperta su questa coppia"
        elif len(self.state["open_positions"]) >= MAX_OPEN_POSITIONS:
            note = f"già {MAX_OPEN_POSITIONS} posizioni aperte"
            study_ok = True
        else:
            nb = self.news_block(pair, events)
            if nb:
                note = nb
            else:
                ok_exp, why_exp = self.exposure_ok(pair, side)
                if not ok_exp:
                    note = why_exp
                    study_ok = True
        # il prezzo attuale non deve essere già scappato
        live = self.state["last_prices"].get(pair, {}).get("price")
        entry = float(row["entry"])
        sl, tp = float(row["sl"]), float(row["tp"])
        if note is None and live:
            risk = abs(entry - sl)
            moved = (live - entry) if side == "BUY" else (entry - live)
            if moved > 0.3 * risk:
                note = "il prezzo si è già mosso troppo dall'ingresso"
            elif (side == "BUY" and live <= sl) or (side == "SELL" and live >= sl):
                note = "il prezzo è già oltre lo stop"
            else:
                # ricalcolo su prezzo attuale mantenendo stop e target del segnale
                entry = live
        ctx = learn.context(row, pair, self.now) if mode == "prova" else None
        lesson = learn.blocked_by(ctx, self.lessons) if ctx and note is None else None
        if lesson:
            note = f"lezione imparata: {lesson['desc']}"
            study_ok = True
        if note is None:
            eq = broker.equity(self.state)
            free = eq - broker.margin_used(self.state)
            mult = float(row["risk_mult"]) if mode == "prova" and "risk_mult" in row and pd.notna(row["risk_mult"]) else 1.0
            if mode == "nunzio":
                mult = nunzio.RISK_MULT       # valute: metà del rischio degli indici (vedi bot/nunzio.py)
            if mode in ("prova", "livelli"):
                # fiducia (fissa a 1 sugli indici) e divisione 1/radice(k): London e V4 contano insieme
                mult *= self.fiducia().get(pair, {}).get("mult", 1.0)
                k = self.same_way_today(side) + 1
                if k > 1:    # indici che vanno nella stessa direzione lo stesso giorno: il rischio si somma
                    mult /= k ** 0.5
            sz_set = dict(self.settings, rischio_pct=self.settings["rischio_pct"] * mult)
            sizing = size_position(pair, entry, sl, eq, free, sz_set, self.rates)
            sizing["risk_mult"] = mult
            if sizing.get("skip"):
                note = sizing["skip"]
                study_ok = True
        if note:
            self.record_signal(pair, side, row, "scartato", note, strategy=mode)
            self.log(f"Segnale {pair} {side} scartato: {note}")
            if study_ok:
                self.open_study(pair, side, entry, sl, tp, row, params, note, ctx, lesson,
                                strategy=mode if mode in ("livelli", "nunzio") else None)
            return
        reason = mod.describe(row, 1 if side == "BUY" else -1)
        pos = broker.open_position(self.state, pair, side, entry, sl, tp, sizing, row["score"], reason, self.now, params)
        if mode == "prova":
            pos["strategy"] = "prova"
            pos["exit_at"] = iso(row["exit_at"])
            pos["ctx"] = ctx
        elif mode == "livelli":
            pos["strategy"] = "livelli"           # V4: operazione vera (non di studio), seguita a parte dal London
            pos["exit_at"] = iso(row["exit_at"])
        elif mode == "nunzio":
            pos["strategy"] = "nunzio"
        if mode in ("prova", "livelli") and pair in data.ALT_LIVE and self._live_built.get(pair) == iso(row.name):
            pos["verify"] = {"bar": iso(row.name), "mode": mode}
        self.record_signal(pair, side, row, "aperto", strategy=mode)
        self.log(f"Aperto {pair} {side} {pos['lots']:.2f} lotti a {px(pair, pos['entry'])}", "trade")
        if self.settings.get("notifiche_apertura", True):
            self.tell(self.open_message(pos, sizing, params, self.next_news(pair, events)), public=True)

    def nunzio_open(self) -> bool:
        """C'è già una valuta aperta col metodo di Nunzio (sul conto o sulla carta)?"""
        return any(p.get("strategy") == "nunzio" for p in
                   self.state["open_positions"] + ([] if nunzio.ON_ACCOUNT else self.study["open_positions"]))

    def nunzio_loss_today(self) -> float:
        """Perdite di oggi (giorno di Londra) delle operazioni col metodo di Nunzio, in % del conto."""
        today = pd.Timestamp(self.now).tz_convert(london.TZ).date()
        pnl = sum(t.get("pnl_eur", 0.0) for t in self.history[-50:] + ([] if nunzio.ON_ACCOUNT else self.study.get("closed", [])[-50:])
                  if t.get("strategy") == "nunzio" and t.get("closed_at")
                  and pd.Timestamp(parse(t["closed_at"])).tz_convert(london.TZ).date() == today)
        bal = max(self.state.get("balance", 0.0) - pnl, 1e-9)       # conto a inizio giornata (circa)
        return max(0.0, -pnl) / bal * 100

    def same_way_today(self, side: str) -> int:
        """Quante operazioni sul conto (strumenti in prova) sono state aperte OGGI (giorno di Londra) nella stessa
        direzione. Gli indici si muovono insieme (correlazione 0,4-0,6): con k ingressi uguali lo stesso giorno
        ognuno rischia 1/radice(k). Su 8 anni: calo massimo -22/25%, peggior giorno -25%, guadagno -9/10%."""
        today = pd.Timestamp(self.now).tz_convert(london.TZ).date()
        n = 0
        for p in list(self.state["open_positions"]) + list(self.history[-30:]):
            if p.get("pair") not in london.LIVE_PAIRS or p.get("side") != side or not p.get("opened_at"):
                continue
            if pd.Timestamp(parse(p["opened_at"])).tz_convert(london.TZ).date() == today:
                n += 1
        return n

    def fiducia(self) -> dict:
        """Fiducia per strumento dalle ultime 120 operazioni (vere + di studio): il bot si adatta da solo."""
        key = (len(self.history), len(self.study.get("closed", [])))
        if getattr(self, "_fid_key", None) != key:
            try:
                self._fid = adapt.weights(self.history, self.study.get("closed", []))
                # sugli indici (gli unici sul conto) la fiducia adattiva non aiuta: su 8 anni toglieva il 17-41% del
                # guadagno per unità di calo (giro 5, 7/12/2026). Rischio uguale per tutti: la fiducia resta solo
                # come informazione.
                for p in london.LIVE_PAIRS:
                    if p in self._fid:
                        self._fid[p] = {**self._fid[p], "mult": 1.0, "livello": "fissa"}
            except Exception as e:  # noqa: BLE001
                self.log(f"fiducia non calcolabile: {e}")
                self._fid = {}
            self._fid_key = key
        return self._fid

    def open_message(self, pos, sizing, params, news):
        pair = pos["pair"]
        buy = pos["side"] == "BUY"
        tp_pips = abs(pos["tp"] - pos["entry"]) / PAIRS[pair]["pip"]
        sl_pips = abs(pos["entry"] - pos["sl"]) / PAIRS[pair]["pip"]
        gain = tp_pips * pos["pip_value_eur"]
        eq = broker.equity(self.state)
        lv = pos.get("strategy") == "livelli"
        test = pos.get("strategy") == "prova" or lv
        head = (f"{'🟢 COMPRA' if buy else '🔴 VENDI'} <b>{label(pair)}</b>"
                + ("  📐 <i>Livello giornaliero</i> (in prova)" if lv else
                   "  🧪 <i>strategia in prova</i>" if test else f"  (affidabilità {pos['score']}/100)"))
        lines = [
            head,
            "",
            f"Ingresso: <b>{px(pair, pos['entry'])}</b>",
            f"Stop loss: <b>{px(pair, pos['sl'])}</b>  ({sl_pips:.1f} {unit(pair)})",
            *([f"🎯 Obiettivo {k + 1}: <b>{px(pair, tg['price'])}</b> → incassa 1/3 "
               f"(+{eur(abs(tg['price'] - pos['entry']) / PAIRS[pair]['pip'] * pos['pip_value_eur'] * tg['frac'])})"
               for k, tg in enumerate(pos.get("targets", []))]
              or ([f"Take profit (tetto): <b>{px(pair, pos['tp'])}</b>  ({tp_pips:.1f} {unit(pair)}) — di solito chiude prima",
                   f"🎯 In pratica la lascio correre finché " + ("sale" if buy else "scende") + ", con lo stop che segue il prezzo",
                   f"🔒 Se arriva a <b>{px(pair, pos['entry'] + (1 if buy else -1) * pos['trail'][0] * abs(pos['entry'] - pos['sl_initial']))}</b> "
                   f"(+{eur(pos['risk_eur'] * pos['trail'][0])}) lo stop comincia a seguire il prezzo: "
                   f"da lì almeno +{eur(pos['risk_eur'] * (pos['trail'][0] - pos['trail'][1]))} sono al sicuro"]
                  if pos.get("trail") else
                  ["Take profit: <b>nessun tetto</b>, lo stop sale con il prezzo"] if pos.get("step_every") else
                  [f"Take profit: <b>{px(pair, pos['tp'])}</b>  ({tp_pips:.1f} {unit(pair)})"])),
            *(["   dopo il 1° obiettivo lo stop va a pareggio: da lì in poi non può più perdere"] if pos.get("targets") else []),
            "",
            f"Lotti: <b>{pos['lots']:.2f}</b>  ·  1 {'punto' if unit(pair) == 'punti' else 'pip'} = {eur(pos['pip_value_eur'])}",
            f"Se tocca lo stop: <b>-{eur(pos['risk_eur'])}</b> ({pos['risk_eur'] / eq * 100:.1f}% del conto)",
            *([] if (pos.get("trail") and not pos.get("targets")) or pos.get("step_every") else
              [("Se arriva a tutti gli obiettivi" if pos.get("targets") else "Se arriva al take profit") + f": <b>+{eur(sum(abs(tg['price'] - pos['entry']) / PAIRS[pair]['pip'] * pos['pip_value_eur'] * tg['frac'] for tg in pos.get('targets', [])) or gain)}</b>"]),
            f"Margine bloccato (leva 1:{leverage_for(pair, self.settings['leva']):g}): {eur(pos['margin_eur'])}",
            "",
            f"📈 {pos['reason']}",
        ]
        if pos.get("strategy") == "nunzio":
            lines.append("🧬 <b>Metodo di Nunzio</b> (valute): a +15 pip lo stop va a +5, a +30 pip va a +15, poi sale ogni 15 pip. "
                         "Nessun tetto al guadagno, nessuna chiusura a orario.")
        if test:
            lines.append(f"⏰ Se lo stop non la ferma prima, la chiudo da solo alle {rome(pos['exit_at'])} (ora italiana).")
            fd = self.fiducia().get(pair)
            if fd and fd.get("livello") != "fissa":
                lines.append(f"🧠 Fiducia su {label(pair)}: <b>{fd['livello']}</b> (rischio ×{fd['mult']:.2f}) — "
                             f"si aggiorna da sola con i risultati delle ultime {fd['n']} operazioni")
            pr = entry_probs(pos) if not lv else None      # le probabilità salvate sono del London
            if pr:
                lines.append(f"📊 Probabilità (storico 2 anni): finisce in guadagno {pr['win'] * 100:.0f}% · "
                             f"arriva a bloccare il guadagno {pr['lock'] * 100:.0f}% · "
                             f"vincita grande (oltre 2 volte il rischio) {pr['big'] * 100:.0f}%")
        else:
            lines.append(f"⏱ Valido {SIGNAL_VALID_MINUTES} min: se il prezzo è già oltre "
                         f"{px(pair, pos['entry'] + (1 if buy else -1) * 0.3 * abs(pos['entry'] - pos['sl']))}, non entrare.")
        if sizing.get("note"):
            lines.append("⚠️ " + sizing["note"])
        if news:
            lines.append(f"📰 Prossima notizia importante: {news['title']} ({news['currency']}) alle {rome(news['time'])}")
        lines.append("")
        lines.append("✅ Aperto in automatico sul <b>conto virtuale</b> (soldi finti): non devi fare nulla.")
        return "\n".join(lines)

    # ------------------------------------------------------------- comandi telegram
    def handle_commands(self):
        if not telegram.enabled() or profile.FUSION:   # la Fusione non legge i comandi (vedi bot/profile.py)
            return
        ups = telegram.updates(self.state.get("tg_offset", 0))
        for u in ups:
            self.state["tg_offset"] = u["update_id"] + 1
            if u.get("callback_query"):          # pulsante del menu nel canale
                q = u["callback_query"]
                try:
                    who = q.get("from") or {}
                    uid = who.get("id")
                    if uid is not None and uid == self.state.get("tg_chat_id"):
                        uid = None                     # Drew vede il conto del bot
                    telegram.answer_button(q.get("id"), self.button_text(q.get("data") or "", uid, who.get("first_name")))
                except Exception as e:  # noqa: BLE001
                    print("pulsante canale:", e)
                continue
            msg = u.get("message") or {}
            chat = (msg.get("chat") or {}).get("id")
            text = (msg.get("text") or "").strip()
            if not chat or not text.startswith("/"):
                continue
            owner = self.state.get("tg_chat_id")
            if owner is None and text.split()[0].lower().startswith("/start"):
                self.state["tg_chat_id"] = chat
                telegram.set_commands(chat)
                self.tell(
                    "👋 Ciao Drew! Sono il tuo bot forex, collegato a questa chat.\n\n"
                    "<b>Cosa faccio:</b> controllo il mercato ogni minuto e faccio trading da solo "
                    "con <b>soldi finti</b> (conto virtuale da " + eur(self.state['start_balance']) + ").\n\n"
                    "<b>Cosa ti scrivo:</b>\n"
                    "🟢/🔴 quando apro un'operazione\n🎯/🛑 quando la chiudo, con quanto ho guadagnato o perso\n"
                    "📅 ogni sera alle 22 un riepilogo della giornata\n📊 ogni domenica il resoconto della settimana\n\n"
                    "<b>Adesso:</b> " + self.status_line() + "\n\nTu non devi fare niente. "
                    "Se vuoi sapere com'è la situazione scrivimi /stato.\n\n" + self.help_text()
                )
                self.log("Chat Telegram collegata")
                continue
            if chat != owner:
                self.guest_command(chat, text)
                continue
            try:
                self.command(text)
            except Exception as e:  # noqa: BLE001
                self.tell(f"Non ho capito il comando ({e}). Scrivi /aiuto per l'elenco.")

    def help_text(self):
        return (
            "<b>Comandi</b>\n"
            "/stato – conto e situazione\n/posizioni – posizioni aperte\n/statistiche – risultati\n"
            "/impostazioni – impostazioni attuali\n/capitale 2000 – cambia capitale\n/leva 30 – cambia leva\n"
            "/rischio 1 – rischio per trade in %\n/pausa – niente nuovi trade\n/riprendi – riattiva tutto\n"
            "/stop – chiude tutte le posizioni e mette in pausa\n/aiuto – questo elenco"
            + (f"\n\n📱 App: {APP_URL}" if APP_URL else "")
        )

    def channel_menu(self):
        kb = [[{"text": "📊 Conto", "callback_data": "m:stato"}, {"text": "📈 Aperte ora", "callback_data": "m:pos"}],
              [{"text": "🏆 Risultati", "callback_data": "m:stat"}, {"text": "🕘 Quando apre", "callback_data": "m:info"}]]
        if APP_URL:
            kb.append([{"text": "📱 Apri l'app (grafici in diretta)", "url": APP_URL}])
        return kb

    def friend(self, uid, name=None, capital=None):
        """Conto finto personale di un amico (creato da 300 € la prima volta che preme o scrive)."""
        fr = self.state.setdefault("friends", {})
        new = str(uid) not in fr or capital is not None
        if new:
            friends.join(fr, uid, name, self.now, self.history, self.state.get("start_balance"),
                         capital if capital is not None else friends.DEFAULT_START)
        return friends.account(fr[str(uid)], self.state, self.history), new

    def friend_text(self, data, uid, name=None):
        acc, new = self.friend(uid, name)
        intro = f"🆕 Creato il tuo conto finto da {eur(acc['start'])}: copia le operazioni del bot da adesso.\n" if new else ""
        if data in ("m:stato", "/stato"):
            ch = acc["equity"] - acc["start"]
            return (intro + f"💼 Il tuo conto finto: {eur(acc['equity'])} ({ch / acc['start'] * 100:+.1f}% "
                    f"da quando sei entrato con {eur(acc['start'])})\nOperazioni aperte: {len(self.state['open_positions'])}")
        if data in ("m:pos", "/posizioni"):
            ps = self.state["open_positions"]
            if not ps:
                return intro + "Nessuna operazione aperta adesso. Il bot entra tra le 9 e le 14 (ora italiana)."
            rows = [f"{label(p['pair'])} {'COMPRA' if p['side'] == 'BUY' else 'VENDE'}: "
                    f"{signed_eur((p.get('unrealized_eur') or 0) * acc['scale'])}" for p in ps]
            return intro + "📈 Aperte ora (sul tuo conto):\n" + "\n".join(rows)
        if data in ("m:stat", "/statistiche"):
            res = acc["balance"] - acc["start"]
            return (intro + f"🏆 Da quando sei entrato: {acc['trades']} operazioni chiuse, {acc['wins']} vinte, "
                    f"risultato {signed_eur(res)}. Soldi finti.")
        return intro + self.button_text(data)

    def button_text(self, data, uid=None, name=None):
        """Testo corto (max 200 caratteri) per i pulsanti del menu nel canale. uid = amico (conto suo)."""
        if uid is not None and data != "m:info":
            return self.friend_text(data, uid, name)[:200]
        st = self.state
        if data == "m:stato":
            eq, start = broker.equity(st), st["start_balance"] or 1
            today = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
            d = sum(t["pnl_eur"] for t in self.history if parse(t["closed_at"]) >= today)
            return (f"💼 Conto finto: {eur(eq)} ({(eq - start) / start * 100:+.1f}% dall'inizio)\n"
                    f"Oggi: {signed_eur(d)}\nOperazioni aperte: {len(st['open_positions'])}")
        if data == "m:pos":
            ps = st["open_positions"]
            if not ps:
                return "Nessuna operazione aperta adesso. Il bot entra tra le 9 e le 14 (ora italiana)."
            rows = [f"{label(p['pair'])} {'COMPRA' if p['side'] == 'BUY' else 'VENDE'}: {signed_eur(p.get('unrealized_eur') or 0)}"
                    for p in ps]
            return "📈 Aperte ora:\n" + "\n".join(rows)
        if data == "m:stat":
            s = evaluate.stats(self.history)
            return (f"🏆 Da sempre: {s['trades']} operazioni, {s['win_rate']}% vinte, "
                    f"risultato {signed_eur(s['net_eur'])}. Conto con soldi finti.")
        if data == "m:info":
            return ("🕘 Il bot apre da solo tra le 9 e le 14 (ora italiana) su S&P 500, Dow Jones e DAX, "
                    "e chiude tutto entro le 21. Soldi finti: non è un consiglio di investimento.")
        return "Menu non disponibile."

    def guest_command(self, chat, text):
        """Amici di Drew: possono solo guardare (stato, posizioni, statistiche). Niente impostazioni."""
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        try:
            if cmd in ("/stato", "/posizioni", "/statistiche"):
                out = self.friend_text(cmd, chat)
            elif cmd == "/capitale" and len(parts) > 1:
                v = float(parts[1].replace(",", ".").replace("€", ""))
                if not 50 <= v <= 1_000_000:
                    raise ValueError("capitale")
                acc, _ = self.friend(chat, capital=v)
                out = f"💶 Il tuo conto finto riparte da <b>{eur(v)}</b> da adesso e copia le operazioni del bot."
            elif cmd in ("/start", "/aiuto", "/help"):
                acc, new = self.friend(chat)
                out = ("👋 Ciao! Questo è il bot di trading di Drew: fa operazioni da solo con <b>soldi finti</b> "
                       "su S&amp;P 500, Dow Jones e DAX.\n\n"
                       + (f"🆕 Ti ho creato un <b>conto finto tuo da {eur(acc['start'])}</b>: da adesso copia le operazioni del bot.\n\n"
                          if new else f"Il tuo conto finto: <b>{eur(acc['equity'])}</b>.\n\n")
                       + "<b>Menu</b> (in basso):\n/stato – il tuo conto\n/posizioni – operazioni aperte sul tuo conto\n"
                       "/statistiche – i tuoi risultati\n/capitale 1000 – riparti con un altro capitale finto\n\n"
                       "Non è un consiglio di investimento.")
            else:
                out = "🔒 Questo comando lo può usare solo Drew. Tu puoi usare /stato, /posizioni, /statistiche e /capitale."
        except Exception as e:  # noqa: BLE001
            out = "Non riesco a rispondere adesso, riprova tra poco."
            print("comando ospite:", e)
        telegram.send(chat, out, buttons=[("📱 Apri l'app", APP_URL)] if cmd in ("/start", "/aiuto", "/help") else None)

    def command(self, text):
        parts = text.split()
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].replace(",", ".") if len(parts) > 1 else None
        s = self.settings
        if cmd in ("/aiuto", "/help", "/start"):
            self.tell(self.help_text())
        elif cmd == "/stato":
            self.tell(self.status_text())
        elif cmd == "/posizioni":
            self.tell(self.positions_text())
        elif cmd == "/statistiche":
            self.tell(evaluate.weekly_report(self.state, self.history, self.calibration, self.backtest, self.now, self.study)
                      .replace("Report settimanale", "Statistiche"))
        elif cmd == "/impostazioni":
            self.tell(self.settings_text())
        elif cmd == "/capitale" and arg:
            v = float(arg)
            if not 10 <= v <= 10_000_000:
                raise ValueError("capitale tra 10 e 10.000.000 €")
            s["capitale_iniziale"] = v
            self.settings_dirty = True
            self.apply_settings()
            self.tell(f"💶 Capitale impostato a <b>{eur(v)}</b>. Conto attuale: {eur(self.state['balance'])}")
        elif cmd == "/leva" and arg:
            v = int(float(arg.replace("1:", "")))
            if not 1 <= v <= 1000:
                raise ValueError("leva tra 1 e 1000")
            s["leva"] = v
            self.settings_dirty = True
            self.tell(f"⚙️ Leva impostata a <b>1:{v}</b>. Vale dai prossimi trade.")
        elif cmd == "/rischio" and arg:
            v = float(arg.replace("%", ""))
            if not 0.1 <= v <= 10:
                raise ValueError("rischio tra 0,1% e 10%")
            s["rischio_pct"] = v
            self.settings_dirty = True
            warn = "\n⚠️ Sopra il 2% per trade una serie di stop può far calare il conto molto in fretta." if v > 2 else ""
            self.tell(f"⚙️ Rischio per trade impostato a <b>{v:g}%</b>.{warn}")
        elif cmd == "/pausa":
            s["pausa"] = True
            self.settings_dirty = True
            self.tell("⏸ Bot in pausa: niente nuovi trade. Le posizioni aperte restano gestite. /riprendi per ripartire.")
        elif cmd == "/riprendi":
            s["pausa"] = False
            self.settings_dirty = True
            self.state["paused_pairs"] = {}
            self.state["trading_halted_until"], self.state["halt_reason"] = None, None
            self.tell("▶️ Bot riattivato, coppie in pausa comprese.")
        elif cmd == "/stop":
            prices = {p: v["price"] for p, v in self.state["last_prices"].items()}
            closed = broker.close_all(self.state, prices, self.rates or {"USD": 1.08, "GBP": 0.85, "JPY": 165, "CHF": 0.95, "CAD": 1.5, "AUD": 1.65}, self.now)
            self.history.extend(closed)
            s["pausa"] = True
            self.settings_dirty = True
            tot = sum(t["pnl_eur"] for t in closed)
            self.tell(f"🛑 STOP: chiuse {len(closed)} posizioni ({signed_eur(tot)}). Bot in pausa. /riprendi per ripartire.")
        else:
            self.tell("Comando non riconosciuto.\n\n" + self.help_text())

    def status_text(self):
        st = self.state
        eq = broker.equity(st)
        start = st["start_balance"] or 1
        today = self.now.replace(hour=0, minute=0, second=0, microsecond=0)
        d = sum(t["pnl_eur"] for t in self.history if parse(t["closed_at"]) >= today)
        return (
            f"💼 <b>Conto virtuale: {eur(eq)}</b> ({(eq - start) / start * 100:+.2f}% dall'inizio)\n"
            f"Oggi: {signed_eur(d)} · Operazioni aperte: {len(st['open_positions'])}\n\n"
            f"ℹ️ {self.status_line()}"
        )

    def positions_text(self):
        ps = self.state["open_positions"]
        if not ps:
            return "Nessuna posizione aperta."
        out = []
        for p in ps:
            out.append(
                f"<b>{p['pair']}</b> {p['side']} {p['lots']:.2f} lotti"
                + ("  📐 livello giornaliero" if p.get("strategy") == "livelli" else "") + "\n"
                f"Ingresso {px(p['pair'], p['entry'])} · SL {px(p['pair'], p['sl'])} · TP {px(p['pair'], p['tp'])}\n"
                f"Ora {px(p['pair'], p['last_price'])}: {signed_eur(p['unrealized_eur'])} ({p['unrealized_pips']:+.1f} {unit(p['pair'])})"
                + (f"\n⏰ Chiusura automatica alle {rome(p['exit_at'])}" if p.get("exit_at") else "")
            )
        return "\n\n".join(out)

    def settings_text(self):
        s = self.settings
        return (
            f"⚙️ <b>Impostazioni</b>\nCapitale: {eur(s['capitale_iniziale'])}\nLeva: 1:{s['leva']}\n"
            f"Rischio per trade: {s['rischio_pct']:g}%\nPausa: {'sì' if s['pausa'] else 'no'}\n"
            f"Coppie: {', '.join(s['coppie_attive'])}"
        )

    # ------------------------------------------------------------- ciclo
    def snapshot(self):
        st = self.state
        st["equity"] = broker.equity(st)
        st["margin_used"] = broker.margin_used(st)
        st["last_run"] = iso(now_utc())
        try:
            st["status_line"] = self.status_line()
            st["fiducia"] = self.fiducia()
            st["market_open"] = self.market_open()
        except Exception:  # noqa: BLE001
            pass
        last_t = parse(self.equity_curve[-1]["t"]) if self.equity_curve else None
        if not last_t or (now_utc() - last_t) >= timedelta(minutes=55) or self.state["open_positions"]:
            self.equity_curve.append({"t": iso(now_utc()), "equity": st["equity"], "balance": st["balance"]})
            self.equity_curve = thin_equity(self.equity_curve, now_utc())

    def save_all(self):
        self.snapshot()
        save(STATE_FILE, self.state)
        save(HISTORY_FILE, self.history)
        self.study["closed"] = self.study["closed"][-2000:]
        save(STUDY_FILE, self.study)
        save(LESSONS_FILE, self.lessons)
        save(SIGNALS_FILE, self.signals)
        save(EQUITY_FILE, self.equity_curve)
        save(LOG_FILE, self.log_items)
        if self.settings_dirty:
            save(SETTINGS_FILE, self.settings)

    def maybe_weekly(self):
        if not self.settings.get("report_settimanale", True):
            return
        rome_now = pd.Timestamp(self.now).tz_convert("Europe/Rome")
        last = parse(self.state.get("last_weekly_report"))
        if rome_now.day_of_week == 6 and rome_now.hour >= 18 and (not last or self.now - last > timedelta(days=5)):
            self.tell(evaluate.weekly_report(self.state, self.history, self.calibration, self.backtest, self.now, self.study),
                      public=True)
            self.state["last_weekly_report"] = iso(self.now)
            self.learn_weekly()

    def learn_weekly(self):
        """Lezioni della settimana: rigioca lo storico + operazioni vere e di studio, aggiorna i filtri."""
        try:
            root = Path(__file__).resolve().parent.parent
            hist = []
            # solo gli strumenti che aprono davvero sul conto (gli indici), con gli 8 anni di storia se ci sono:
            # mischiare valute e metalli (che non apriamo) faceva decidere a loro le regole degli indici
            for pair in self.settings.get("coppie_attive", list(PAIRS)):
                if pair not in PAIRS or pair not in london.LIVE_PAIRS:
                    continue
                parts = []
                f = root / "research" / f"h1L_{pair}.csv.gz"
                if not f.exists():
                    f = root / "research" / f"h1_{pair}.csv.gz"
                if f.exists():
                    old = pd.read_csv(f, index_col=0, parse_dates=True)
                    old.index = pd.to_datetime(old.index, utc=True)
                    parts.append(old[["open", "high", "low", "close"]])
                try:
                    parts.append(data.closed_only(data.candles(PAIRS[pair]["yahoo"], "1h", "180d"), pd.Timedelta(hours=1)))
                except Exception as e:  # noqa: BLE001
                    print("lezioni: niente dati recenti per", pair, e)
                if not parts:
                    continue
                h1 = pd.concat(parts).sort_index()
                h1 = h1[~h1.index.duplicated(keep="last")]
                hist += learn.replay(h1, pair)
            done = self.history + self.study["closed"]
            live = [t for t in done if t.get("ctx") and not t.get("lesson") and t.get("pair") in london.LIVE_PAIRS]
            blocked = [t for t in self.study["closed"] if t.get("ctx") and t.get("lesson") and t.get("pair") in london.LIVE_PAIRS]
            new, msgs = learn.weekly_lessons(hist, live, blocked, self.lessons)
            new["updated"] = iso(self.now)
            new["history_trades"] = len(hist)
            self.lessons = new
            if not msgs:
                msgs = [f"📚 <b>Lezioni della settimana</b>: ho riguardato {len(hist)} operazioni dello storico e "
                        f"{len(live)} dal vivo. Nessuna situazione perde in modo abbastanza costante da cambiare le regole"
                        + (f" (restano attive: {', '.join(f['value'] for f in new['filters'])})." if new["filters"] else ".")]
            for m in msgs:
                self.log(m.replace("<b>", "").replace("</b>", ""))
                self.tell(m)
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.log(f"Lezioni settimanali non riuscite: {e}", "warn")

    def calibration_news(self):
        gen = self.calibration.get("generated")
        if gen and gen != self.state.get("last_calibration_seen"):
            self.state["last_calibration_seen"] = gen
            pairs = self.calibration.get("pairs") or {}
            on = [p for p, c in pairs.items() if c.get("enabled")]
            off = [f"{p} ({c.get('note', '')})" for p, c in pairs.items() if not c.get("enabled")]
            tot = (self.backtest or {}).get("total") or {}
            # le coppie in pausa vengono rivalutate a ogni nuova calibrazione
            self.state["paused_pairs"] = {}
            if on:
                msg = ["🧪 <b>Esame settimanale fatto</b>",
                       "Ho riprovato la strategia sugli ultimi 2 anni di mercato.",
                       f"✅ Promosse (ci faccio trading): <b>{', '.join(on)}</b>"]
                if off:
                    msg.append(f"⛔ Bocciate (le lascio stare): {', '.join(p for p, c in pairs.items() if not c.get('enabled'))}")
                if tot:
                    msg.append(f"Nel test su dati mai visti: {tot.get('trades', 0)} trade, "
                               f"{tot.get('win_rate', 0)}% vinti, risultato {tot.get('net_r', 0):+} volte il rischio.")
            else:
                msg = ["🧪 <b>Esame settimanale fatto</b>",
                       "Ho riprovato la strategia sugli ultimi 2 anni di mercato e <b>non è stata promossa su nessuna coppia</b>.",
                       (f"Intanto continuo a provare la strategia «{london.NAME}» <b>solo con soldi finti</b>, "
                        "per vedere se regge sul mercato di adesso." if self.settings.get("strategia_prova", True)
                        else "Per sicurezza non apro operazioni finché una strategia non supera l'esame.")]
            self.tell("\n".join(msg))

    # ------------------------------------------------------------- frasi semplici per app e Telegram
    def market_open(self) -> bool:
        t = pd.Timestamp(self.now)
        wd, h = t.day_of_week, t.hour
        return not broker.holiday(t) and not (wd == 5 or (wd == 4 and h >= 21) or (wd == 6 and h < 22))

    def status_line(self) -> str:
        st = self.state
        active = [p for p in PAIRS if self.pair_enabled(p)[0]]
        ops = st["open_positions"]
        if ops:
            u = sum(p.get("unrealized_eur", 0) for p in ops)
            names = ", ".join(label(p['pair']) for p in ops)
            return f"Ha {len(ops)} operazion{'e' if len(ops) == 1 else 'i'} apert{'a' if len(ops) == 1 else 'e'} ({names}): in questo momento {signed_eur(u)}."
        if self.settings.get("pausa"):
            return "In pausa: non apre nuove operazioni finché non la riattivi."
        if st.get("trading_halted_until"):
            return f"Fermo per sicurezza fino al {rome(st['trading_halted_until'])}: {st.get('halt_reason')}."
        if broker.holiday(self.now):
            return "Mercato chiuso per festa: riprende da solo quando riapre."
        if not self.market_open():
            return "Borse chiuse nel weekend: si riparte domenica alle 23:00."
        if not active:
            return "Acceso, ma non fa trading: nessuna strategia ha ancora superato l'esame sui dati passati."
        names = ', '.join(label(a) for a in active)
        if profile.FUSION:
            fx = ', '.join(label(a) for a in active if a in nunzio.PAIRS_NZ)
            idx = ', '.join(label(a) for a in active if a in london.LIVE_PAIRS)
            return (f"Fusione con soldi finti: sugli indici ({idx}) le nostre regole, ogni mattina tra le 9 e le 14 "
                    f"italiane (più le rotture di livelli giornalieri, anche nel pomeriggio fino alle 17)"
                    + (f"; sulle valute ({fx}) il metodo di Nunzio, a ogni ora con le borse aperte"
                       if nunzio.ON_ACCOUNT else ". Le valute le segue solo sulla carta") + ".")
        if all(self.strategy_for(a) == "prova" for a in active):
            return (f"Sta provando la strategia «{london.NAME}» con soldi finti su {names}. "
                    "Cerca occasioni ogni mattina tra le 9 e le 14 italiane (mercato di Londra); sugli indici anche le "
                    "rotture di livelli giornalieri, la mattina e il pomeriggio fino alle 17.")
        return f"Sta osservando {names}: entra solo quando trova un'occasione valida."

    def maybe_daily(self):
        """Riepilogo serale semplice (lun-ven verso le 22 italiane)."""
        rome_now = pd.Timestamp(self.now).tz_convert("Europe/Rome")
        last = parse(self.state.get("last_daily_report"))
        if rome_now.day_of_week >= 5 or rome_now.hour < 22:
            return
        if last and pd.Timestamp(last).tz_convert("Europe/Rome").date() == rome_now.date():
            return
        self.state["last_daily_report"] = iso(self.now)
        day_start = rome_now.normalize().tz_convert("UTC")
        today = [t for t in self.history if pd.Timestamp(parse(t["closed_at"])) >= day_start]
        opened = [s for s in self.signals if s["status"] == "aperto" and pd.Timestamp(parse(s["time"])) >= day_start]
        eq = broker.equity(self.state)
        start = self.state["start_balance"] or 1
        lines = [f"📅 <b>Riepilogo di oggi</b>"]
        if not today and not opened:
            lines.append("😴 Oggi nessuna occasione buona: non ho aperto operazioni.")
        else:
            pnl = sum(t["pnl_eur"] for t in today)
            lines.append(f"Operazioni aperte oggi: {len(opened)} · chiuse: {len(today)} ({signed_eur(pnl)})")
        lines.append(f"💼 Conto: <b>{eur(eq)}</b> ({(eq - start) / start * 100:+.2f}% dall'inizio)")
        lines.append("ℹ️ " + self.status_line())
        self.tell("\n".join(lines))

    def cycle(self, full: bool = True):
        """Un giro di mercato: prezzi, gestione posizioni, ricerca segnali, report."""
        self.now = now_utc()
        try:
            got = self.load_prices(fast=full and self.all_ready())
            if not got:
                raise RuntimeError("nessun prezzo scaricato")
            self.manage_positions()
            can_trade = self.check_limits()
            if full:
                self.scan(can_trade)
            for m in evaluate.review_pairs(self.state, self.history, self.calibration, self.now):
                self.log(m, "warn")
                self.tell(m)
            self.maybe_weekly()
            self.maybe_daily()
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self.log(f"Errore nel giro: {e}", "warn")
            last = parse(self.state.get("last_error_notice"))
            if not last or self.now - last > timedelta(hours=6):
                self.state["last_error_notice"] = iso(self.now)
                self.tell(f"⚠️ Problema tecnico: {e}. Riprovo da solo al prossimo giro.")

    def quick_check(self):
        """Controllo veloce (ogni pochi secondi): solo prezzo in tempo reale delle operazioni aperte,
        così stop, obiettivi e chiusure scattano subito. Le analisi complete restano nel giro normale."""
        pairs = {p["pair"] for p in self.state["open_positions"] + self.study["open_positions"]}
        if not pairs or not self.m15:
            return False
        moved = False
        for pair in pairs:
            q = self.quote(pair)
            if not q or pair not in self.m15:
                continue
            price, t = q
            self.note_quote(pair, price, t)
            df = self.m15[pair]
            slot = t.floor("15min")
            if len(df) and slot <= df.index[-1]:
                slot = df.index[-1] + pd.Timedelta(seconds=1)
            self.m15[pair] = pd.concat([df, pd.DataFrame({"open": [price], "high": [price], "low": [price],
                                                          "close": [price], "live": [pd.Timestamp(t).timestamp()]}, index=[slot])])
            self.state["last_prices"][pair] = {"price": round(price, 6), "time": iso(t), "live": True}
            moved = True
        if moved:
            self.now = now_utc()
            self.manage_positions()
        return moved

    def scan_due(self) -> bool:
        """La ricerca segnali serve solo quando si è appena chiusa una candela oraria non ancora analizzata."""
        t = pd.Timestamp(now_utc())
        last_closed = t.floor("h") - pd.Timedelta(hours=1)
        if (t - t.floor("h")) > pd.Timedelta(minutes=SIGNAL_VALID_MINUTES):
            return False
        active = [p for p in PAIRS if self.pair_enabled(p)[0]]
        return any(self.state["last_bar"].get(p) != iso(last_closed) for p in active)

    def run(self, listen_minutes: float = 0, cycle_seconds: float = 60, push=None, push_every: float = 90):
        """Primo giro completo, poi resta acceso per `listen_minutes`: risponde subito ai comandi
        Telegram e ricontrolla il mercato ogni `cycle_seconds` secondi."""
        self.handle_commands()
        self.apply_settings()
        self.calibration_news()
        self.cycle(full=True)
        self.save_all()
        start = time.time()
        deadline = start + listen_minutes * 60
        next_cycle = next_cycle_at(cycle_seconds)
        last_push = time.time()
        fast = float(os.environ.get("FAST_SECONDS", "0") or 0)
        next_fast = time.time() + fast if fast else float("inf")
        next_code_check = time.time() + CODE_CHECK_SECONDS
        while time.time() < deadline or (listen_minutes and around_hour()):   # mai cambiare giro a cavallo dell'ora
            wait = int(max(1, min(25, next_cycle - time.time(), max(deadline - time.time(), 5), next_fast - time.time())))
            before = self.state.get("tg_offset")
            res = telegram.call("getUpdates", offset=self.state.get("tg_offset", 0), timeout=wait,
                                allowed_updates=telegram.UPDATE_TYPES) if telegram.enabled() and not profile.FUSION else None
            if res:
                self.state["tg_offset"] = before
                self.handle_commands()
                self.apply_settings()
                self.save_all()
            elif res is None:
                time.sleep(min(wait, 5))
            if time.time() >= next_fast:
                try:
                    if self.quick_check():
                        self.save_all()
                except Exception as e:  # noqa: BLE001
                    print("controllo veloce non riuscito:", e)
                next_fast = time.time() + fast
            if time.time() >= next_cycle:
                self.cycle(full=self.scan_due())
                self.save_all()
                next_cycle = next_cycle_at(cycle_seconds)
            elif fast:
                self.prepare()
            if push and not near_hour() and time.time() - last_push >= push_every:
                if push():      # l'app ha cambiato le impostazioni nel frattempo
                    self.settings = {**DEFAULT_SETTINGS, **load(SETTINGS_FILE, {})}
                    self.apply_settings()
                    self.save_all()
                last_push = time.time()
            if time.time() >= next_code_check and not around_hour():
                next_code_check = time.time() + CODE_CHECK_SECONDS
                if code_changed():
                    # codice nuovo pubblicato: salvo e chiudo il giro, il prossimo (prenotato subito) parte col codice
                    # nuovo. Così una modifica arriva in pochi minuti invece che fino a 50.
                    self.log("Nuova versione del bot pubblicata: riparto per usarla")
                    self.save_all()
                    break


CODE_CHECK_SECONDS = 120
LIVE_BAR_MINUTES = 3        # entro quanti minuti dalla chiusura dell'ora si usa il prezzo live se la candela non c'è


def next_cycle_at(cycle_seconds: float) -> float:
    """Prossimo giro: tra `cycle_seconds`, ma mai dopo 3 secondi dallo scoccare dell'ora, così i segnali della candela
    oraria appena chiusa si valutano subito (prima del 22/12/2026 potevano passare fino a un minuto)."""
    t = time.time()
    next_hour = (int(t) // 3600 + 1) * 3600 + 3
    # un giro iniziato negli ultimi secondi dell'ora farebbe tardare quello importante: si salta
    return next_hour if t + cycle_seconds > next_hour - 35 else t + cycle_seconds


def near_hour() -> bool:
    """Ultimi 30 secondi dell'ora e primi 10: niente lavori lunghi (salvataggi, preparazione)."""
    s = time.time() % 3600
    return s > 3570 or s < 10


def around_hour() -> bool:
    """Da 4 minuti prima dell'ora a 3 dopo: il giro non finisce e non riparte (ripartire costa quasi un minuto)."""
    s = time.time() % 3600
    return s > 3360 or s < 180


def scan_order() -> list:
    """Prima gli strumenti che aprono sul conto con gli orari più stretti (gli indici), poi gli altri."""
    return sorted(PAIRS, key=lambda p: p not in london.LIVE_PAIRS)


def code_changed() -> bool:
    """Su GitHub Actions: il ramo main ha un commit diverso da quello con cui è partito questo giro?"""
    started = os.environ.get("GITHUB_SHA")
    if not started:
        return False
    import subprocess
    try:
        out = subprocess.run(["git", "ls-remote", "origin", "refs/heads/main"], capture_output=True, text=True,
                             timeout=20).stdout.split()
    except Exception:  # noqa: BLE001
        return False
    return bool(out) and len(out[0]) == 40 and out[0] != started


def git_push():
    """Pubblica i dati sul branch `data` (così app e storico restano freschi anche durante un giro lungo)."""
    from . import datasync
    try:
        return datasync.push()
    except Exception as e:  # noqa: BLE001
        print("push fallito:", e)
        return False


def main():
    listen = float(os.environ.get("LISTEN_MINUTES", "0"))
    cycle = float(os.environ.get("CYCLE_SECONDS", "60"))
    push = git_push if os.environ.get("PUSH_DURING_RUN") == "1" else None
    Bot().run(listen, cycle, push)


if __name__ == "__main__":
    main()
