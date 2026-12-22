"""Strategia IN PROVA: breakout di Londra con filtro di trend giornaliero.

Regole (orari di Londra, con ora legale):
1. RANGE NOTTURNO: massimo e minimo delle candele orarie dalle 00:00 alle 06:59
   (servono almeno 6 candele su 7).
2. FILTRO AMPIEZZA: se il range è più largo di metà del movimento medio giornaliero
   (ATR giornaliero a 14 giorni) il giorno si salta: la notte si è già mossa troppo.
3. TREND DEL GIORNO: segno di (chiusura di ieri - media delle ultime 20 chiusure giornaliere).
4. SEGNALE: la PRIMA candela oraria tra le 07:00 e le 12:59 che chiude fuori dal range.
   Se esce nel verso del trend si entra all'apertura successiva; se esce contro trend
   quel giorno non si fa nulla. Massimo un'operazione al giorno per coppia.
5. STOP dall'altro lato del range, TARGET a 3 volte il rischio, uscita a tempo alle 20:00 di Londra.

Testata sugli ultimi 2 anni (7 coppie): periodo di sviluppo PF 1.00, verifica PF 1.31.
NON è un vantaggio dimostrato: per questo gira solo sul conto virtuale.
"""
import numpy as np
import pandas as pd

from .config import PAIRS

TZ = "Europe/London"
RANGE_START, RANGE_END, TRADE_END, EXIT_HOUR = 0, 7, 13, 20
WMAX = 0.5
TP_R = 20.0         # nessun obiettivo fisso: tetto di sicurezza lontanissimo, in pratica mai toccato
# Nessun obiettivo fisso: la posizione corre finché lo stop che segue il prezzo o la chiusura serale la fermano.
# Quando il prezzo arriva a +1,5R, lo stop lo segue a 1R di distanza dal punto migliore (guadagno bloccato).
# Sui 2 anni (1.579 operazioni): prova +73.8R, verifica +103.3R, calo max 19.3R
# contro 3 obiettivi 1,5/2,5/4R + stop che segue: +69.6R / +91.1R / 17.8R.
TARGETS = []
TRAIL = (1.5, 1.0)
# Strumenti su cui la strategia apre davvero sul conto. Su 8 anni (2018-2026, Dukascopy) solo gli indici
# sono stati in guadagno con costanza (US500+US30 circa +150R; valute circa -200R, metalli -53R).
# 6/12/2026: Drew ha deciso "solo Dow Jones e S&P se il guadagno non è troppo lento". Sugli 8 anni gli indici da soli
# rendono quanto tutto insieme (0,39R contro 0,36R a settimana) con un calo massimo 6 volte più piccolo (37R contro 217R).
# Valute e metalli restano "di studio": il bot li segue sulla carta e continua a imparare.
# 6/12/2026 sera: aggiunto il DAX (GER40), stesse regole senza ritocchi: positivo in sviluppo (2018-22 +23R),
# verifica (2023-24 +20R) e conferma (2025-26 +15R); con i 3 indici 5,6 operazioni a settimana e calo massimo
# più basso (39R contro 42R). Margine modesto (t 1,6): va seguito.
LIVE_PAIRS = {"US500", "US30", "GER40"}
# Il peso "giornata piccola ieri" (x1,3 / x0,7) è spento: ricontrollato sugli 8 anni con i giorni corretti
# (prima la domenica sera contava come giornata) non regge fuori dal periodo su cui l'avevo scelto.
SMALL_DAY, RISK_SMALL, RISK_BIG = 1.0, 1.0, 1.0
# range della notte stretto rispetto al movimento medio: la rottura ha più strada davanti -> rischio x1,2; largo -> x0,8
# (ricontrollato sugli 8 anni: effetto piccolo ma utile soprattutto sugli indici, 2018-22 da +5,2 a +6,7R ogni 100 operazioni)
NARROW, WIDE, RISK_NARROW, RISK_WIDE = 0.25, 0.40, 1.2, 0.8
MIN_DAY_HOURS = 12
EXHAUST_WIDTH, EXHAUST_TREND = 0.35, 1.5
NAME = "Breakout di Londra (in prova)"


def build(h1: pd.DataFrame, params: dict | None = None) -> pd.DataFrame:
    """h1: candele orarie indicizzate per ora di APERTURA (UTC). Restituisce h1 con le colonne
    signal, entry, sl, tp, score, exit_at, range_hi, range_lo, dtrend (nessuno sguardo al futuro)."""
    df = h1.copy()
    # giornaliero UTC: solo giorni già chiusi
    d = df.resample("1D").agg({"high": "max", "low": "min", "close": "last", "open": "count"}).dropna()
    # i "giorni" con poche ore (la domenica sera, le festività) non sono giornate vere: li tolgo,
    # così il lunedì guarda il venerdì e il movimento medio non viene abbassato per sbaglio
    d = d[d.pop("open") >= MIN_DAY_HOURS]
    dpc = d["close"].shift()
    dtr = pd.concat([d["high"] - d["low"], (d["high"] - dpc).abs(), (d["low"] - dpc).abs()], axis=1).max(axis=1)
    atr14 = dtr.rolling(14).mean()
    sma20 = d["close"].rolling(20).mean()
    key = df.index.floor("1D")
    before = key - pd.Timedelta(1, "ns")

    def prev(x: pd.Series) -> np.ndarray:
        """Valore dell'ultima giornata vera già chiusa PRIMA del giorno della candela (oggi non conta mai)."""
        return x.reindex(before, method="ffill").values

    # dopo una giornata "piccola" (ieri si è mosso meno del solito) -> rischio RISK_SMALL, altrimenti RISK_BIG
    # (oggi entrambi 1,0: ricontrollato sugli 8 anni non reggeva).
    prev_small = prev(((d["high"] - d["low"]) < SMALL_DAY * atr14).astype(float))
    df["risk_mult"] = np.where(prev_small == 1.0, RISK_SMALL, RISK_BIG)
    df["datr"] = prev(atr14)
    df["dtrend"] = prev(np.sign(d["close"] - sma20))
    df["dstrength"] = prev((d["close"] - sma20).abs() / atr14)   # forza del trend in "giorni di movimento medio"

    loc = df.index.tz_convert(TZ)
    day = loc.normalize().tz_localize(None)
    hour = loc.hour
    frame = pd.DataFrame({"day": day, "hour": hour}, index=df.index)
    in_rng = (hour >= RANGE_START) & (hour < RANGE_END)
    g = df[in_rng].groupby(frame["day"][in_rng]).agg(rh=("high", "max"), rl=("low", "min"), cnt=("close", "count"))
    g = g[g["cnt"] >= (RANGE_END - RANGE_START) - 1]
    df["range_hi"] = frame["day"].map(g["rh"]).values
    df["range_lo"] = frame["day"].map(g["rl"]).values

    win = (hour >= RANGE_END) & (hour < TRADE_END) & np.isfinite(df["range_hi"].values)
    brk = np.where(df["close"] > df["range_hi"], 1, np.where(df["close"] < df["range_lo"], -1, 0))
    brk = np.where(win, brk, 0)
    # prima rottura del giorno
    s = pd.Series(brk, index=df.index)
    cum = (s != 0).astype(int).groupby(frame["day"]).cumsum()
    first = (s != 0) & (cum == 1)
    width = df["range_hi"] - df["range_lo"]
    ok_w = (df["datr"] > 0) & (width <= WMAX * df["datr"])
    wr = width / df["datr"]
    df["risk_mult"] = df["risk_mult"] * np.where(wr < NARROW, RISK_NARROW, np.where(wr > WIDE, RISK_WIDE, 1.0))
    sig = np.where(first & ok_w & (s == df["dtrend"]), s, 0)
    df["signal"] = sig.astype(int)
    # rotture CONTRO il trend (17/12/2026, richiesta di Drew): su 8 anni perdevano, quindi niente conto; il bot le
    # segue solo sulla carta (strategy "controtrend") per controllarle dal vivo. Stesso stop, stessa uscita.
    ct = np.where(first & ok_w & (df["dtrend"] != 0) & (s == -df["dtrend"]), s, 0)
    df["ct_signal"] = ct.astype(int)
    # "notte agitata e trend forte": rottura dopo una notte larga quando il trend dei giorni prima è già molto forte =
    # spinta esaurita. Su 8 anni (US500, US30, DAX) −0,25R di media, t −4,0, negativa 8 anni su 9 (giro 1, 7/12/2026):
    # il bot la segue solo sulla carta.
    df["exhausted"] = (wr >= EXHAUST_WIDTH) & (df["dstrength"] >= EXHAUST_TREND)
    df["entry"] = df["close"]
    df["sl"] = np.where(sig == 1, df["range_lo"], np.where(sig == -1, df["range_hi"], np.nan))
    df["ct_sl"] = np.where(ct == 1, df["range_lo"], np.where(ct == -1, df["range_hi"], np.nan))
    ct_risk = (df["entry"] - df["ct_sl"]).abs()
    df["ct_tp"] = np.where(ct == 1, df["entry"] + TP_R * ct_risk, np.where(ct == -1, df["entry"] - TP_R * ct_risk, np.nan))
    risk = (df["entry"] - df["sl"]).abs()
    df["tp"] = np.where(sig == 1, df["entry"] + TP_R * risk, np.where(sig == -1, df["entry"] - TP_R * risk, np.nan))
    df["score"] = np.where(sig != 0, 50, 0)
    # uscita a tempo: le 20:00 di Londra dello stesso giorno
    exit_local = pd.DatetimeIndex(day).tz_localize(TZ, ambiguous="NaT", nonexistent="shift_forward") + pd.Timedelta(hours=EXIT_HOUR)
    df["exit_at"] = exit_local.tz_convert("UTC")
    df["adx_h4"] = np.nan
    df["rsi"] = np.nan
    return df


def describe(row: pd.Series, side: int) -> str:
    verso = "sopra il massimo" if side == 1 else "sotto il minimo"
    trend = "in salita" if side == 1 else "in discesa"
    return (f"All'apertura di Londra il prezzo è uscito {verso} della notte e il trend dei giorni scorsi è {trend}. "
            f"Stop dall'altro lato del range notturno; quando va in guadagno lo stop la segue, e in serata si chiude da sola.")
