"""Crea un archivio DI PROVA (messaggi inventati) per vedere la web-app in locale.

    .venv/bin/python scripts/demo_data.py      →  webapp/var/archivio.sqlite

Usa lo stesso codice della pubblicazione vera (trascrittore.publish.build).
Non tocca l'archivio reale in data/.
"""
from __future__ import annotations

import os
import random
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "worker"))
tmp = tempfile.mkdtemp(prefix="trascrittore-demo-")
os.environ["TRASCRITTORE_DATA"] = tmp
os.environ["TRASCRITTORE_CONFIG"] = str(Path(tmp) / "config.local.json")

from trascrittore import config as C  # noqa: E402
from trascrittore import db as D  # noqa: E402
from trascrittore import publish as P  # noqa: E402

random.seed(7)
TZ = ZoneInfo("Europe/Rome")
PEOPLE = [(101, "Anna"), (102, "Bruno"), (103, "Carla")]
TEXTS = [
    "Buongiorno a tutti!", "Ahahah 😂", "Stasera ci sentiamo?", "Ho visto ora, scusate",
    "Guardate qui https://example.org/articolo", "Ok perfetto", "Che giornata ragazzi…",
    "Domani piove di nuovo", "Chi viene sabato?", "Io ci sono!", "Sono in treno, vi chiamo dopo",
]
VOICES = [
    "Allora ragazzi, vi racconto com'è andata oggi: sono uscito presto, c'era un traffico assurdo "
    "e alla fine sono arrivato in ufficio alle nove e mezza. Però il caffè era buono.",
    "Ciao! Ti volevo dire che sabato sera facciamo la pizza a casa mia, portate solo da bere.",
    "Niente, ho provato a sistemare la bici ma la catena continua a saltare. Domani la porto dal meccanico.",
    "Ragazzi che ridere, mio figlio stamattina mi ha chiesto se da piccolo esistevano già i dinosauri.",
]

conn = D.connect(C.DB_PATH)
chat_id = -100999
mid = 1000
start = datetime(2025, 4, 1, 8, 0, tzinfo=TZ)
for day in range(0, 75):
    if random.random() < 0.15:
        continue
    t = start + timedelta(days=day, minutes=random.randint(0, 120))
    for _ in range(random.randint(3, 25)):
        t += timedelta(minutes=random.randint(1, 50))
        sid, name = random.choice(PEOPLE)
        kind = random.choices(["text", "voice", "photo", "sticker"], [60, 30, 7, 3])[0]
        mid += 1
        rec = {
            "chat_id": chat_id, "id": mid, "date_utc": t.astimezone(ZoneInfo("UTC")).isoformat(),
            "ts": int(t.timestamp()), "day": t.strftime("%Y-%m-%d"), "time": t.strftime("%H:%M:%S"),
            "sender_id": sid, "sender_name": name, "kind": kind,
            "text": random.choice(TEXTS) if kind == "text" else ("Il tramonto di ieri" if kind == "photo" else ""),
            "media_duration": random.randint(5, 240) if kind == "voice" else None,
            "media_size": None, "media_mime": None,
            "media_status": "downloaded" if kind == "voice" else None,
            "transcript_status": "pending" if kind == "voice" else None,
            "reply_to": mid - 1 if random.random() < 0.08 else None,
            "fwd_from": "Canale Notizie" if random.random() < 0.02 else None,
            "edit_date_utc": None, "grouped_id": None,
            "extra": '{"emoji": "👍"}' if kind == "sticker" else None, "fetched_at": D.now_iso(),
        }
        D.upsert_message(conn, rec)
        if kind == "voice" and day < 70:       # gli ultimi giorni restano «in coda»
            conn.execute("UPDATE messages SET transcript_status='done', transcript=? WHERE id=?",
                         (random.choice(VOICES), mid))
for sid, name in PEOPLE:
    D.upsert_sender(conn, sid, name, None)
D.meta_set(conn, "chat_id", str(chat_id))
D.meta_set(conn, "chat_title", "Chat di prova")
D.meta_set(conn, "last_sync_at", D.now_iso())
conn.commit()

out = ROOT / "webapp" / "var" / "archivio.sqlite"
cfg = C.load()
totals = P.build(conn, cfg, out)
print(f"Archivio di prova: {out} — {totals['n']} messaggi, {totals['n_voice']} vocali")
