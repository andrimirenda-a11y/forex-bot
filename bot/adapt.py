"""Il bot si adatta da solo: ogni strumento ha una "fiducia" calcolata sulle sue ultime 120 operazioni
(vere + di studio; all'inizio quelle simulate sugli 8 anni, poi via via sostituite da quelle reali).
Chi va bene riceve più rischio (al massimo x1,5), chi va male meno (fino a 1/4).
Provato sugli 8 anni (scelte fatte solo con operazioni passate, senza sbirciare il futuro), ricontrollato
a dicembre 2026 con i giorni corretti: fisso -112R / calo 392R  ->  adattivo +166R / calo 217R.
Attenzione: 2018-2022 resta in perdita anche così (-120R); il guadagno viene soprattutto da 2025-26."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np

from .config import PAIRS

N_LAST, PRIOR_N, STRENGTH, W_MIN, W_MAX = 120, 30, 5.0, 0.25, 1.5
SEED_FILE = Path(__file__).resolve().parent / "adapt_seed.json"


def _seed() -> dict:
    """Media in R delle ultime 120 operazioni simulate per strumento (vale come 120 operazioni "di partenza")."""
    try:
        return json.loads(SEED_FILE.read_text()).get("media", {})
    except Exception:
        return {}


def stats(seed_mean, live: list[float]) -> tuple[float | None, int]:
    """Media delle ultime N_LAST operazioni: quelle vere/di studio prendono via via il posto di quelle simulate."""
    live = live[-N_LAST:]
    n_seed = N_LAST - len(live) if seed_mean is not None else 0
    n = n_seed + len(live)
    if n == 0:
        return None, 0
    return ((seed_mean or 0.0) * n_seed + sum(live)) / n, n


def raw_weight(mean, n) -> float:
    if mean is None or n < 10:
        return 1.0
    shrunk = mean * n / (n + PRIOR_N)                  # media "prudente": con pochi dati conta meno
    return float(np.clip(1 + STRENGTH * shrunk, W_MIN, W_MAX))


# dal 1/12/2026 le regole sono quelle di oggi (niente obiettivi fissi, stop che segue il prezzo): le operazioni
# di prima avevano un'uscita diversa e mischiarle falsava la fiducia (fino a 2R di differenza per operazione)
RULES_SINCE = "2026-12-01T00:00:00Z"


def live_results(history: list, study_closed: list) -> dict[str, list[float]]:
    out: dict[str, list[float]] = {}
    # la fiducia è quella del London (il punto di partenza è simulato col London): le rotture di livelli (V4,
    # strategy "livelli"), le contro trend e il metodo di Nunzio non la toccano
    live = [t for t in list(history or []) + list(study_closed or [])
            if t.get("r_multiple") is not None and t.get("strategy") not in ("livelli", "controtrend", "nunzio")
            and str(t.get("opened_at") or "") >= RULES_SINCE]
    live.sort(key=lambda t: str(t.get("closed_at") or t.get("opened_at") or ""))
    for t in live:
        out.setdefault(t["pair"], []).append(float(t["r_multiple"]))
    return out


def weights(history: list, study_closed: list) -> dict[str, dict]:
    seed, live = _seed(), live_results(history, study_closed)
    st = {p: stats(seed.get(p), live.get(p, [])) for p in PAIRS}
    # peso "assoluto" (non diviso per la media): è la versione provata sugli 8 anni.
    # Dividere per la media (come facevo prima) rendeva solo +136R invece di +166R.
    out = {}
    for p in PAIRS:
        rel = raw_weight(*st[p])
        m, n = st[p]
        out[p] = {"mult": round(rel, 2), "media_r": round(m, 3) if m is not None else None, "n": n,
                  "dal_vivo": len(live.get(p, [])[-N_LAST:]),
                  "livello": "alta" if rel >= 1.15 else "bassa" if rel <= 0.6 else "normale"}
    return out
