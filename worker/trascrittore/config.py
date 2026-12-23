"""Configurazione locale.

Tutto ciò che è personale o segreto (credenziali Telegram, chat, host SSH del server,
prompt con i nomi, eventuale chiave di Anthropic) sta in `config.local.json` nella radice del progetto: il file è
escluso da git perché il repository è pubblico. Qui ci sono solo i valori predefiniti.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = Path(os.environ.get("TRASCRITTORE_DATA", ROOT / "data"))
CONFIG_PATH = Path(os.environ.get("TRASCRITTORE_CONFIG", ROOT / "config.local.json"))

SESSION_PATH = DATA_DIR / "telegram"          # Telethon aggiunge ".session"
DB_PATH = DATA_DIR / "archivio.sqlite"        # archivio completo (locale)
MEDIA_DIR = DATA_DIR / "media"                # vocali scaricati
LOG_DIR = DATA_DIR / "logs"
PUBLISH_PATH = DATA_DIR / "publish" / "archivio.sqlite"   # copia per il server

DEFAULTS: dict[str, Any] = {
    "telegram": {
        "api_id": None,
        "api_hash": "",
        "chat_title": "",         # nome della chat (in config.local.json; «login» lo chiede)
        "chat_id": None,          # scritto da «login» dopo aver trovato la chat
    },
    "start_date": "2025-04-01",   # primo giorno archiviato (ora locale)
    "timezone": "Europe/Rome",
    "daily_time": "06:00",        # dopo quest'ora parte l'aggiornamento del giorno
    "rescan_days": 3,             # rilegge gli ultimi giorni per i messaggi modificati
    "quiet_days": 4,              # avvisa se per tanti giorni non arriva nessun messaggio (0 = mai)
    "transcription": {
        "model": "mlx-community/whisper-large-v3-turbo",
        "language": "it",
        "initial_prompt": "",
        "kinds": ["voice", "video_note"],
        "max_attempts": 3,
    },
    "aliases": {},                # id mittente Telegram -> nome da mostrare
    "publish": {
        "enabled": False,
        "ssh_host": "",
        "ssh_port": 22,
        "ssh_user": "",
        "ssh_key": "",
        "remote_app_dir": "domains/cittadinodelmondo.com/public_html/trascrittore_app",
        "home_app_dir": "domains/cittadinodelmondo.com/public_html/home_app",
        "every_minutes": 20,      # durante una trascrizione lunga, ripubblica ogni N minuti
    },
    "backup": {                   # copia dell'archivio sul server (stesso accesso SSH di publish)
        "enabled": True,
        "remote_dir": "backups/trascrittore",   # relativa alla home del server, fuori dal sito
        "keep_days": 14,          # ultime copie tenute
        "keep_months": 12,        # più una copia al mese per gli ultimi N mesi
    },
    "review": {                   # revisione delle trascrizioni con Claude (API di Anthropic, a pagamento)
        "enabled": False,         # true = ogni giorno manda in revisione i vocali nuovi
        "model": "claude-opus-5-5",
        "effort": "medium",       # low | medium | high: quanto ragiona Claude (e quanto costa)
        "since": "",              # AAAA-MM-GG: il giro automatico rivede solo da questo giorno in poi
        "context": "",            # chi sono le persone del gruppo, soprannomi, luoghi ricorrenti
                                  # (vuoto = si usa transcription.initial_prompt)
        "api_key": "",            # facoltativa: senza, vale l'accesso fatto con «ant auth login»
    },
    "notify": True,              # notifiche macOS quando qualcosa va storto
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (over or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_user() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


def load() -> dict:
    return _merge(DEFAULTS, _read_user())


def save_user_values(updates: dict) -> None:
    """Aggiorna nel file locale solo le chiavi date (scrittura atomica, permessi 600)."""
    merged = _merge(_read_user(), updates)
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    old = os.umask(0o077)
    try:
        tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)
    finally:
        os.umask(old)
    os.chmod(CONFIG_PATH, 0o600)


def ensure_dirs() -> None:
    for d in (DATA_DIR, MEDIA_DIR, LOG_DIR, PUBLISH_PATH.parent):
        d.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA_DIR, 0o700)
