"""Invio messaggi e lettura comandi Telegram (API ufficiale dei bot, gratuita)."""
import os

import requests

API = "https://api.telegram.org/bot{token}/{method}"


def _token():
    return os.environ.get("TELEGRAM_TOKEN", "").strip()


def enabled() -> bool:
    return bool(_token())


def call(method: str, **params):
    tok = _token()
    if not tok:
        return None
    try:
        # per il long polling (getUpdates con timeout) l'attesa HTTP deve essere più lunga
        wait = 20 + int(params.get("timeout", 0) or 0)
        r = requests.post(API.format(token=tok, method=method), json=params, timeout=wait)
        data = r.json()
        if not data.get("ok"):
            print(f"[telegram] {method} errore: {data}")
            return None
        return data["result"]
    except Exception as e:  # noqa: BLE001
        print(f"[telegram] {method} eccezione: {e}")
        return None


def send(chat_id, text: str, buttons=None, keyboard=None):
    """buttons: lista di (testo, link) mostrati come pulsanti sotto l'ultimo pezzo del messaggio.
    keyboard: tastiera già pronta (righe di pulsanti). Ritorna l'id dell'ultimo messaggio (o True/False)."""
    if not chat_id:
        print("[telegram] nessuna chat collegata, messaggio non inviato:\n" + text)
        return False
    # Telegram accetta max 4096 caratteri
    chunks = [text[i:i + 3900] for i in range(0, len(text), 3900)] or [""]
    for k, chunk in enumerate(chunks):
        extra = {}
        if keyboard and k == len(chunks) - 1:
            extra["reply_markup"] = {"inline_keyboard": keyboard}
        elif buttons and k == len(chunks) - 1:
            extra["reply_markup"] = {"inline_keyboard": [[{"text": t, "url": u}] for t, u in buttons if u]}
        res = call("sendMessage", chat_id=chat_id, text=chunk, parse_mode="HTML",
                   disable_web_page_preview=True, **extra)
        if res is None:
            # riprova senza formattazione se l'HTML non è valido
            res = call("sendMessage", chat_id=chat_id, text=chunk, **extra)
    return (res or {}).get("message_id") or True


def updates(offset: int):
    return call("getUpdates", offset=offset, timeout=0, allowed_updates=UPDATE_TYPES) or []


UPDATE_TYPES = ["message", "callback_query"]   # callback_query = pulsanti del menu nel canale


def answer_button(query_id, text: str):
    """Risposta a un pulsante: finestrella sul telefono di chi l'ha toccato (max 200 caratteri)."""
    return call("answerCallbackQuery", callback_query_id=query_id, text=text[:200], show_alert=True, cache_time=5)


def pin(chat_id, message_id):
    return call("pinChatMessage", chat_id=chat_id, message_id=message_id, disable_notification=True)


GUEST_COMMANDS = [
    ("stato", "Il tuo conto finto"),
    ("posizioni", "Dettaglio delle posizioni aperte"),
    ("statistiche", "I tuoi risultati"),
    ("capitale", "Riparti con un altro capitale finto, es. /capitale 1000"),
    ("aiuto", "Cosa posso vedere"),
]


def set_commands(owner_chat=None):
    """Menu per tutti (solo per guardare) + menu completo solo nella chat di Drew."""
    call("setMyCommands", commands=[{"command": c, "description": d} for c, d in GUEST_COMMANDS])
    if not owner_chat:
        return
    cmds = [
        ("stato", "Conto, posizioni aperte e stato del bot"),
        ("posizioni", "Dettaglio delle posizioni aperte"),
        ("statistiche", "Risultati: vincite, profitto, drawdown"),
        ("capitale", "Imposta il capitale, es. /capitale 2000"),
        ("leva", "Imposta la leva, es. /leva 30"),
        ("rischio", "Rischio per trade in %, es. /rischio 1"),
        ("pausa", "Nessun nuovo trade finché non riprendi"),
        ("riprendi", "Riattiva il bot e le coppie in pausa"),
        ("stop", "Chiude tutte le posizioni e mette in pausa"),
        ("impostazioni", "Mostra le impostazioni attuali"),
        ("aiuto", "Elenco comandi"),
    ]
    call("setMyCommands", commands=[{"command": c, "description": d} for c, d in cmds],
         scope={"type": "chat", "chat_id": owner_chat})
