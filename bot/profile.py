"""Quale bot sta girando.

* "base" (predefinito): il bot di sempre, con il canale, i comandi Telegram e il branch `data`.
* "fusion": il secondo bot «🧬 Fusione» (le nostre regole + quello che regge del progetto di Nunzio).
  Ha un conto finto tutto suo sul branch `data-fusion`, scrive solo a Drew (niente canale) e non legge i
  comandi Telegram: il token è lo stesso e due bot che leggono i messaggi si ruberebbero i comandi a vicenda.

Si sceglie con la variabile d'ambiente BOT_PROFILE (la imposta il workflow).
"""
import os

NAME = (os.environ.get("BOT_PROFILE") or "base").strip().lower() or "base"
FUSION = NAME == "fusion"
TAG = "🧬 <b>FUSIONE</b> · " if FUSION else ""
