"""Download dei prezzi e del calendario notizie.

Fonte principale: Yahoo Finance (gratuita, aggiornata ogni minuto, serve un cookie + "crumb"
come fa il sito). Se Yahoo rifiuta (es. troppe richieste), si passa in automatico a Dukascopy
(storico ufficiale di una banca svizzera, gratuito, con qualche minuto di ritardo).
"""
import time
from datetime import datetime, timezone

import pandas as pd
import requests

from . import duka

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
HOSTS = ["https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com"]

# simbolo Yahoo -> simbolo Dukascopy
YAHOO_TO_DUKA = {
    "EURUSD=X": "EURUSD", "GBPUSD=X": "GBPUSD", "EURGBP=X": "EURGBP", "JPY=X": "USDJPY",
    "CHF=X": "USDCHF", "AUDUSD=X": "AUDUSD", "CAD=X": "USDCAD", "EURJPY=X": "EURJPY",
    "EURCHF=X": "EURCHF", "EURCAD=X": "EURCAD", "EURAUD=X": "EURAUD",
}
RANGE_DAYS = {"1d": 1, "5d": 5, "60d": 60, "180d": 180, "365d": 365, "729d": 729, "730d": 730}

_yahoo = {"session": None, "crumb": None, "blocked_until": 0.0}
SOURCE_USED = {}   # simbolo -> "yahoo" | "dukascopy" (per i log)


def _yahoo_session():
    if _yahoo["session"] is None:
        s = requests.Session()
        s.headers.update(UA)
        try:
            s.get("https://fc.yahoo.com", timeout=15)          # imposta il cookie (risponde 404, è normale)
        except Exception:  # noqa: BLE001
            pass
        crumb = None
        try:
            r = s.get(f"{HOSTS[0]}/v1/test/getcrumb", timeout=15)
            if r.ok and r.text and "<" not in r.text:
                crumb = r.text.strip()
        except Exception:  # noqa: BLE001
            pass
        _yahoo["session"], _yahoo["crumb"] = s, crumb
    return _yahoo["session"], _yahoo["crumb"]


def candles(symbol: str, interval: str = "1h", rng: str = "60d") -> pd.DataFrame:
    """Candele OHLC indicizzate per ora di apertura UTC (con Yahoo l'ultima riga è la candela in corso)."""
    if symbol.startswith("duka:"):          # CFD: sempre Dukascopy (stessa fonte della ricerca)
        df = duka.candles(symbol[5:], "1h" if interval == "1h" else "15min", days=RANGE_DAYS.get(rng, 60))
        if len(df) < 10:
            raise RuntimeError(f"Dukascopy senza dati per {symbol}")
        SOURCE_USED[symbol] = "dukascopy"
        return df
    try:
        if time.time() < _yahoo["blocked_until"]:
            raise RuntimeError("Yahoo temporaneamente evitato dopo un rifiuto")
        df = _yahoo_candles(symbol, interval, rng)
        SOURCE_USED[symbol] = "yahoo"
        return df
    except Exception as e:  # noqa: BLE001
        if "429" in str(e):
            _yahoo["blocked_until"] = time.time() + 600   # per 10 minuti non insistere
        dsym = YAHOO_TO_DUKA.get(symbol)
        if not dsym or interval not in ("1h", "15m"):
            raise
        df = duka.candles(dsym, "1h" if interval == "1h" else "15min", days=RANGE_DAYS.get(rng, 60))
        if len(df) < 10:
            raise RuntimeError(f"Yahoo e Dukascopy senza dati per {symbol}: {e}") from e
        SOURCE_USED[symbol] = "dukascopy"
        return df


def _yahoo_candles(symbol: str, interval: str, rng: str) -> pd.DataFrame:
    last_err = None
    for attempt in range(2):
        for host in HOSTS:
            try:
                s, crumb = _yahoo_session()
                params = {"interval": interval, "range": rng, "includePrePost": "false"}
                if crumb:
                    params["crumb"] = crumb
                r = s.get(f"{host}/v8/finance/chart/{symbol}", params=params, timeout=25)
                if r.status_code == 429:
                    raise RuntimeError(f"429 Too Many Requests ({symbol})")
                r.raise_for_status()
                res = r.json()["chart"]["result"][0]
                q = res["indicators"]["quote"][0]
                df = pd.DataFrame(
                    {"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"]},
                    index=pd.to_datetime(res["timestamp"], unit="s", utc=True),
                ).dropna()
                df.index.name = "time"
                df = df[~df.index.duplicated(keep="last")].sort_index()
                if interval == "1h":
                    # Yahoo a volte allinea alle :00, a volte no: normalizziamo all'ora
                    df.index = df.index.floor("h")
                    df = df.groupby(level=0).agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                if len(df) < 10:
                    raise ValueError(f"pochi dati per {symbol}")
                return df
            except Exception as e:  # noqa: BLE001
                last_err = e
                if "429" in str(e):
                    raise
        _yahoo["session"] = None      # riprova con un cookie nuovo
        time.sleep(2 + attempt * 3)
    raise RuntimeError(f"Impossibile scaricare {symbol}: {last_err}")


def closed_only(df: pd.DataFrame, bar: pd.Timedelta, now: datetime | None = None) -> pd.DataFrame:
    """Tiene solo le candele già chiuse."""
    now = now or datetime.now(timezone.utc)
    return df[df.index + bar <= pd.Timestamp(now)]


def last_price(symbol: str) -> tuple[float, pd.Timestamp]:
    df = candles(symbol, "5m", "1d")
    return float(df["close"].iloc[-1]), df.index[-1]


FOMC_2026_27 = ["2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16", "2026-10-28",
                "2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-16", "2027-07-28", "2027-09-22",
                "2027-10-27", "2027-12-08"]


# riunioni BCE (decisione alle 14:15 di Francoforte), dal calendario ufficiale pubblicato il 30/6/2026
ECB_2026_27 = ["2026-12-17", "2027-02-04", "2027-03-18", "2027-04-29", "2027-06-10", "2027-07-22", "2027-09-09",
               "2027-10-28", "2027-12-16"]


def fixed_us_events(now=None) -> list[dict]:
    """Riserva se il calendario online non risponde: le notizie più forti (USA e BCE) hanno date prevedibili.
    Dati sul lavoro (NFP) il primo venerdì del mese alle 8:30 di New York; decisione FED (FOMC) alle 14:00."""
    now = pd.Timestamp.now(tz="UTC") if now is None else pd.Timestamp(now)
    out = []
    for k in (-1, 0, 1):
        m = (now + pd.DateOffset(months=k)).replace(day=1)
        d = pd.Timestamp(m.year, m.month, 1)
        while d.dayofweek != 4:
            d += pd.Timedelta(days=1)
        t = pd.Timestamp(d.year, d.month, d.day, 8, 30, tz="America/New_York").tz_convert("UTC")
        out.append({"time": t, "currency": "USD", "title": "Non-Farm Payrolls (dati sul lavoro USA)"})
    for ds in FOMC_2026_27:
        t = pd.Timestamp(ds + " 14:00", tz="America/New_York").tz_convert("UTC")
        if abs((t - now).days) <= 40:
            out.append({"time": t, "currency": "USD", "title": "Decisione sui tassi FED (FOMC)"})
    for ds in ECB_2026_27:          # serve al DAX e alle coppie con l'euro
        t = pd.Timestamp(ds + " 14:15", tz="Europe/Berlin").tz_convert("UTC")
        if abs((t - now).days) <= 40:
            out.append({"time": t, "currency": "EUR", "title": "Decisione sui tassi BCE"})
    return out


def news_calendar() -> list[dict]:
    """Calendario economico della settimana (ForexFactory, feed pubblico gratuito) + riserva con le date fisse USA.
    Restituisce eventi ad alto impatto: [{time: Timestamp UTC, currency, title}]"""
    fixed = fixed_us_events()
    online = _news_online()
    if not online:
        print("calendario notizie online non disponibile: uso le date fisse USA", flush=True)
    seen = {(e["currency"], e["time"].floor("h")) for e in online}
    return online + [e for e in fixed if (e["currency"], e["time"].floor("h")) not in seen]


def _news_online() -> list[dict]:
    urls = [
        "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "https://cdn-nfs.faireconomy.media/ff_calendar_thisweek.json",
    ]
    for u in urls:
        try:
            r = requests.get(u, headers={**UA, "Accept": "application/json"}, timeout=20)
            r.raise_for_status()
            out = []
            for ev in r.json():
                if str(ev.get("impact", "")).lower() != "high":
                    continue
                try:
                    t = pd.Timestamp(ev["date"]).tz_convert("UTC")
                except Exception:  # noqa: BLE001
                    continue
                out.append({"time": t, "currency": ev.get("country", "").upper(), "title": ev.get("title", "")})
            return out
        except Exception:  # noqa: BLE001
            continue
    return []


# ------------------------------------------------------------------ prezzo in tempo reale
# Dukascopy pubblica i file con i tick solo a ora finita: per sapere il prezzo di ADESSO usiamo il
# feed pubblico di Swissquote (gratuito, senza chiave). Se non risponde, si resta sui dati Dukascopy.
LIVE_URL = "https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{base}/{quote}"
LIVE_SYMBOLS = {"EURUSD": ("EUR", "USD"), "GBPUSD": ("GBP", "USD"), "EURGBP": ("EUR", "GBP"),
                "USDJPY": ("USD", "JPY"), "USDCHF": ("USD", "CHF"), "AUDUSD": ("AUD", "USD"),
                "USDCAD": ("USD", "CAD"), "XAUUSD": ("XAU", "USD"), "XAGUSD": ("XAG", "USD")}
_live_fail_until: dict[str, float] = {}


# indici: non sono su Swissquote. Dow Jones dallo scanner pubblico di TradingView (OANDA:US30USD),
# S&P 500 da Hyperliquid (contratto xyz:SP500, ~stesso livello dell'indice).
ALT_LIVE = {"US30": ("tv", "OANDA:US30USD"), "US500": ("hl", "xyz:SP500"), "GER40": ("tv", "OANDA:DE30EUR")}


_live_fails: dict = {}


def _live_failed(pair: str, err=None) -> None:
    """Dopo un errore si riprova quasi subito: prima bastava una richiesta andata male e lo strumento restava 5 minuti
    senza prezzo, quindi senza controllo dello stop. Si aspetta di più solo se gli errori continuano (o se la fonte
    chiede di rallentare)."""
    n = _live_fails[pair] = _live_fails.get(pair, 0) + 1
    code = getattr(getattr(err, "response", None), "status_code", None)
    wait = 30 if code == 429 else 0
    _live_fail_until[pair] = time.time() + max(wait, 0 if n <= 1 else 5 if n == 2 else 15 if n <= 5 else 60)


def _alt_quote(pair: str) -> tuple[float, pd.Timestamp] | None:
    kind, sym = ALT_LIVE[pair]
    if kind == "tv":
        r = requests.post("https://scanner.tradingview.com/global/scan", timeout=6,
                          json={"symbols": {"tickers": [sym]}, "columns": ["close"]},
                          headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        rows = [d for d in r.json().get("data", []) if d.get("s") == sym]
        val = float(rows[0]["d"][0]) if rows else 0.0
    else:
        r = requests.post("https://api.hyperliquid.xyz/info", timeout=6,
                          json={"type": "allMids", "dex": "xyz"})
        r.raise_for_status()
        val = float(r.json().get(sym) or 0)
    if not val > 0:
        raise ValueError("nessun prezzo")
    return val, pd.Timestamp.now(tz="UTC")


def live_quote(pair: str) -> tuple[float, pd.Timestamp] | None:
    """(prezzo medio bid/ask, ora UTC) oppure None se non disponibile."""
    if pair in ALT_LIVE:
        if time.time() < _live_fail_until.get(pair, 0):
            return None
        try:
            out = _alt_quote(pair)
            _live_fails.pop(pair, None)
            return out
        except Exception as e:  # noqa: BLE001
            print("prezzo live non disponibile per", pair, e)
            _live_failed(pair, e)
            return None
    sym = LIVE_SYMBOLS.get(pair)
    if not sym or time.time() < _live_fail_until.get(pair, 0):
        return None
    try:
        r = requests.get(LIVE_URL.format(base=sym[0], quote=sym[1]), timeout=6,
                         headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        best = None
        for plat in r.json():
            ts = plat.get("ts")
            for pr in plat.get("spreadProfilePrices", []):
                bid, ask = pr.get("bid"), pr.get("ask")
                if bid and ask and (best is None or (ask - bid) < best[2]):
                    best = ((bid + ask) / 2, ts, ask - bid)
        if not best:
            raise ValueError("nessun prezzo")
        t = pd.Timestamp(best[1], unit="ms", tz="UTC") if best[1] else pd.Timestamp.now(tz="UTC")
        if pd.Timestamp.now(tz="UTC") - t > pd.Timedelta(minutes=10):
            return None            # mercato chiuso o feed fermo
        _live_fails.pop(pair, None)
        return float(best[0]), t
    except Exception as e:  # noqa: BLE001
        print("prezzo live non disponibile per", pair, e)
        _live_failed(pair, e)
        return None
