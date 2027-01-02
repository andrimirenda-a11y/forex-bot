"""«Ristudio»: a operazione aperta (indici, breakout di Londra) ogni 2 minuti il bot cerca le 300 situazioni passate più
simili e guarda come sarebbero finite con 15 combinazioni di stop e take profit. Se una batte la regola normale di almeno
0,20R in media, sposta stop (solo in avanti) e take profit; altrimenti lascia la regola normale.

Voluto da Dre il 23/12/2026 nella Fusione, su tutti gli indici; dal 31/12/2026, sempre su sua richiesta, anche nel bot base ma
solo sul DAX (S&P 500 e Dow Jones del base restano con la regola normale, per confronto).
Nei test (1.737 operazioni, minuto per minuto) rende MENO della regola normale: 2018-22 +61R contro +79R, 2023-24 +45R
contro +63R; vince però qualche volta in più. Tocca circa 1 operazione su 4. Archivio: research/ristudio_build.py.
"""
import io

import numpy as np
import requests

URL = "https://raw.githubusercontent.com/andrimirenda-a11y/forex-bot/ristudio/ristudio.npz"
# (stop che insegue a tot R dal prezzo, 0 = regola normale; take profit a tot R oltre il prezzo di adesso, 0 = nessuno)
CAND = [(b, t) for b in (0.0, 1.0, 0.5, 0.25, 0.1) for t in (0.0, 0.5, 1.0)]
WEIGHTS = np.array([1.5, 1.5, 1, 1, 1, 1, 1, 1])
NEIGHBOURS = 300
MIN_GAIN = 0.20
EVERY_S = 118


def pairs(fusion: bool) -> tuple:
    """Strumenti su cui il bot ristudia stop e take profit."""
    return ("US500", "US30", "GER40") if fusion else ("GER40",)


def features(now, best, left_h, m15, m60, vol, ma, ratr):
    """now/best = guadagno di adesso e massimo toccato; m15/m60 = spinta; vol = nervosismo; ma = distanza dalla media;
    tutto in R (volte il rischio). ratr = rischio / movimento medio giornaliero."""
    return np.array([now, best - now, left_h, m15, m60, vol, ma, ratr], float)


def normal(x, mu, sd):
    return np.clip((np.asarray(x) - mu) / sd, -3, 3) * WEIGHTS


class Archive:
    def __init__(self, z):
        self.Z, self.D = z["Z"].astype(np.float32), z["D"].astype(np.float32)
        self.mu, self.sd = z["mu"].astype(float), z["sd"].astype(float)
        if self.D.shape[1] != len(CAND) or len(self.Z) != len(self.D) or len(self.Z) < 5000:
            raise ValueError("archivio del ristudio non valido")

    @classmethod
    def load(cls):
        r = requests.get(URL, timeout=30)
        r.raise_for_status()
        return cls(np.load(io.BytesIO(r.content), allow_pickle=False))

    def choose(self, x):
        """(vantaggio medio in R rispetto alla regola normale, stop, take profit) della scelta migliore."""
        d = ((self.Z - normal(x, self.mu, self.sd).astype(np.float32)) ** 2).sum(1)
        m = self.D[np.argpartition(d, NEIGHBOURS)[:NEIGHBOURS]].mean(0)
        k = int(m.argmax())
        return float(m[k]), *CAND[k]


def minute_moves(px, now_min):
    """Dai prezzi al minuto [[minuto, prezzo], ...]: (prezzo 15 min fa, 60 min fa, |movimento| medio al minuto delle ultime
    2 ore). None se la storia non basta."""
    px = [(int(m), float(p)) for m, p in px if now_min - 121 <= m <= now_min]
    if len(px) < 70 or px[0][0] > now_min - 110:
        return None
    ms = np.array([m for m, _ in px]); ps = np.array([p for _, p in px])
    at = lambda k: float(ps[np.searchsorted(ms, now_min - k, side="right") - 1])  # noqa: E731
    return at(15), at(60), float(np.abs(np.diff(ps)).sum() / max(1, ms[-1] - ms[0]))
