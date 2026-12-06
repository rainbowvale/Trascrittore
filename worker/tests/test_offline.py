"""Prove senza rete: classificazione dei messaggi Telegram, archivio locale, pubblicazione.

    .venv/bin/python -m pytest worker/tests     oppure     .venv/bin/python worker/tests/test_offline.py

I messaggi sono costruiti con i tipi veri di Telethon, ma i dati sono inventati.
"""
from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
_tmp = tempfile.mkdtemp(prefix="trascrittore-test-")
os.environ["TRASCRITTORE_DATA"] = _tmp
os.environ["TRASCRITTORE_CONFIG"] = str(Path(_tmp) / "config.local.json")

from telethon.tl import types  # noqa: E402

from trascrittore import config as C  # noqa: E402
from trascrittore import db as D  # noqa: E402
from trascrittore import publish as P  # noqa: E402
from trascrittore import telegram_sync as T  # noqa: E402
from trascrittore.transcribe import clean_segments  # noqa: E402

TZ = ZoneInfo("Europe/Rome")
CHAT = -1001234567890


def doc(mime, attrs, size=1000):
    return types.MessageMediaDocument(document=types.Document(
        id=1, access_hash=1, file_reference=b"", date=datetime(2025, 4, 1, tzinfo=timezone.utc),
        mime_type=mime, size=size, dc_id=2, attributes=attrs))


def msg(mid, **kw):
    kw.setdefault("message", "")
    return types.Message(id=mid, peer_id=types.PeerChannel(1234567890),
                         date=kw.pop("date", datetime(2025, 4, 5, 21, 30, tzinfo=timezone.utc)),
                         from_id=types.PeerUser(kw.pop("uid", 111)), **kw)


def test_classify_and_record():
    voice = msg(1, media=doc("audio/ogg", [types.DocumentAttributeAudio(duration=83, voice=True)]))
    vnote = msg(2, media=doc("video/mp4", [types.DocumentAttributeVideo(duration=20, w=240, h=240,
                                                                         round_message=True)]))
    song = msg(3, media=doc("audio/mpeg", [types.DocumentAttributeAudio(duration=200, title="Brano",
                                                                         performer="Artista"),
                                            types.DocumentAttributeFilename("brano.mp3")]))
    text = msg(4, message="Ciao a tutti! https://example.org")
    web = msg(5, message="guarda qui https://example.org",
              media=types.MessageMediaWebPage(webpage=types.WebPageEmpty(id=1)))
    pin = types.MessageService(id=6, peer_id=types.PeerChannel(1234567890),
                               date=datetime(2025, 4, 5, 22, 0, tzinfo=timezone.utc),
                               from_id=types.PeerUser(111), action=types.MessageActionPinMessage())
    assert T.classify(voice) == "voice"
    assert T.classify(vnote) == "video_note"
    assert T.classify(song) == "audio"
    assert T.classify(text) == "text"
    assert T.classify(web) == "text", "un link con anteprima non è una foto"
    assert T.classify(pin) == "service"

    kinds = {"voice", "video_note"}
    r = T.message_record(voice, CHAT, TZ, kinds)
    # 21:30 UTC del 5 aprile = 23:30 ora legale italiana, stesso giorno
    assert (r["day"], r["time"]) == ("2025-04-05", "23:30:00")
    assert r["kind"] == "voice" and r["media_duration"] == 83
    assert r["media_status"] == r["transcript_status"] == "pending"
    late = msg(7, message="dopo mezzanotte", date=datetime(2025, 4, 5, 22, 30, tzinfo=timezone.utc))
    assert T.message_record(late, CHAT, TZ, kinds)["day"] == "2025-04-06"
    r_song = T.message_record(song, CHAT, TZ, kinds)
    assert r_song["media_status"] is None and json.loads(r_song["extra"])["title"] == "Artista — Brano"
    assert T.message_record(pin, CHAT, TZ, kinds)["text"] == "ha fissato un messaggio"


def test_hallucinations_removed():
    segs = [{"start": 0, "end": 2, "text": " Ciao ragazzi, allora stasera?"},
            {"start": 2, "end": 4, "text": " Sottotitoli creati dalla comunità Amara.org"},
            {"start": 4, "end": 5, "text": " Sottotitoli e revisione a cura di QTSS"},
            {"start": 5, "end": 6, "text": " Grazie per la visione!"}]
    assert [s["text"] for s in clean_segments(segs)] == ["Ciao ragazzi, allora stasera?"]
    loop = [{"start": i, "end": i + 1, "text": "sì sì"} for i in range(6)]
    assert len(clean_segments(loop)) == 2


def test_store_and_publish():
    cfg = C.load()
    cfg["telegram"]["chat_title"] = "Prova"
    conn = D.connect(C.DB_PATH)
    kinds = {"voice", "video_note"}
    recs = [
        T.message_record(msg(10, message="Buongiorno!", uid=111), CHAT, TZ, kinds),
        T.message_record(msg(11, uid=222, media=doc("audio/ogg", [types.DocumentAttributeAudio(
            duration=42, voice=True)])), CHAT, TZ, kinds),
        T.message_record(msg(12, message="Perfetto, ci vediamo alle 20:30", uid=333, reply_to=types.MessageReplyHeader(
            reply_to_msg_id=11)), CHAT, TZ, kinds),
    ]
    # un giorno con soli messaggi di testo (nessun vocale): caso che rompeva la tabella dei giorni
    recs.append(T.message_record(msg(13, message="Solo testo", uid=111,
                                     date=datetime(2025, 4, 7, 9, 0, tzinfo=timezone.utc)), CHAT, TZ, kinds))
    for r in recs:
        r["sender_name"] = {111: "Anna", 222: "Bruno", 333: "Carla"}[r["sender_id"]]
        D.upsert_message(conn, r)
    conn.execute("UPDATE messages SET media_status='downloaded', transcript_status='done', "
                 "transcript='Allora stasera pizza da Mario?' WHERE id=11")
    D.meta_set(conn, "chat_id", str(CHAT))
    D.meta_set(conn, "chat_title", "Prova")
    conn.commit()
    totals = P.build(conn, cfg)
    assert totals["n"] == 4 and totals["n_voice"] == 1 and totals["t_done"] == 1 and totals["t_pending"] == 0
    ex = sqlite3.connect(C.PUBLISH_PATH)
    hits = ex.execute("SELECT rowid FROM fts WHERE fts MATCH ?", ('"pizza"',)).fetchall()
    assert hits == [(11,)], hits
    assert ex.execute("SELECT reply_to FROM messages WHERE id=12").fetchone() == (11,)
    assert ex.execute("SELECT day, n, n_voice, n_pending FROM days ORDER BY day").fetchall() == \
        [("2025-04-05", 3, 1, 0), ("2025-04-07", 1, 0, 0)]
    names = [r[0] for r in ex.execute("SELECT name FROM senders ORDER BY key")]
    assert names == ["Anna", "Bruno", "Carla"]


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
