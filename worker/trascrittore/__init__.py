"""Trascrittore — archivio e trascrizione giornaliera di una chat Telegram.

Il programma gira sul Mac: legge la chat da Telegram, scarica i vocali, li trascrive in
locale con Whisper e pubblica una copia di sola lettura sulla web-app del server.
"""
from pathlib import Path

_VERSION_FILE = Path(__file__).resolve().parents[2] / "webapp" / "VERSION"
__version__ = _VERSION_FILE.read_text().strip() if _VERSION_FILE.exists() else "0.0.0"
