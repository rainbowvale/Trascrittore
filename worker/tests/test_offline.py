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


def test_backup_retention():
    import calendar
    from datetime import date, timedelta

    from trascrittore import backup as B

    days = [(date(2026, 12, 6) - timedelta(days=i)).isoformat() for i in range(400)]
    names = [f"archivio-{d}.sqlite.gz" for d in days]
    names += ["archivio-2026-12-01.sqlite.gz.part", "archivio-2026-12-06.sqlite.gz.part", "altro.txt"]
    remove = B.plan_prune(names, 14, 12, "2026-12-06")
    kept = set(names) - set(remove)
    kept_days = sorted(n[9:19] for n in kept if n.endswith(".sqlite.gz"))
    assert kept_days[-14:] == sorted(days[:14])                      # le ultime 14 copie
    monthly = [f"2026-{m:02d}-{calendar.monthrange(2026, m)[1]:02d}" for m in range(1, 11)]
    assert kept_days[:-14] == monthly, kept_days[:-14]               # + l'ultima di ogni mese
    assert "archivio-2026-12-01.sqlite.gz.part" in remove            # caricamento interrotto
    assert {"archivio-2026-12-06.sqlite.gz.part", "altro.txt"} <= kept
    assert B.plan_prune(["archivio-2026-12-06.sqlite.gz"], 0, 0, "2026-12-06") == []


def test_backup_remote_dir():
    from trascrittore import backup as B

    cfg = C.load()
    assert B.remote_dir(cfg) == "backups/trascrittore"
    cfg["backup"]["remote_dir"] = "~/backups/altro/"
    assert B.remote_dir(cfg) == "backups/altro"
    for bad in ("", "../fuori", "x/../../y", "domains/sito/public_html/backup", "con spazio", "a;rm -rf b"):
        cfg["backup"]["remote_dir"] = bad
        try:
            B.remote_dir(cfg)
        except B.BackupError:
            continue
        raise AssertionError(f"accettato: {bad!r}")


def test_backup_snapshot_and_unpack():
    import gzip

    from trascrittore import backup as B

    conn = D.connect(Path(_tmp) / "backup-prova.sqlite")
    kinds = {"voice", "video_note"}
    for mid, text in ((20, "Prima"), (21, "Seconda")):
        rec = T.message_record(msg(mid, message=text, uid=111), CHAT, TZ, kinds)
        rec["sender_name"] = "Anna"
        D.upsert_message(conn, rec)
    D.meta_set(conn, "chat_id", str(CHAT))
    D.meta_set(conn, "chat_title", "Prova")
    conn.commit()
    assert not B.due(conn)                       # mai aggiornato da Telegram: niente da salvare
    D.meta_set(conn, "last_sync_at", D.now_iso())
    conn.commit()
    assert B.due(conn)

    gz, n = B.snapshot(conn, "2025-04-08")
    assert n == 2 and gz.name == "archivio-2025-04-08.sqlite.gz"
    assert gz.stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in B.WORK_DIR.iterdir()) == [gz.name]     # niente copie intermedie
    out = Path(_tmp) / "ripristinato.sqlite"
    info = B.unpack(gz, out)
    assert info["n"] == 2 and info["chat_title"] == "Prova" and info["chat_id"] == str(CHAT)
    assert sqlite3.connect(out).execute("PRAGMA journal_mode").fetchone()[0] == "delete"

    D.meta_set(conn, "last_backup_state", B.state(conn))
    conn.commit()
    assert not B.due(conn)
    rec = T.message_record(msg(22, message="Terza", uid=111), CHAT, TZ, kinds)
    rec["sender_name"] = "Anna"
    D.upsert_message(conn, rec)
    conn.commit()
    assert B.due(conn)                           # archivio cambiato: serve un nuovo backup

    for name, data in (("rotto.sqlite.gz", b"non compresso"), ("non-db.sqlite.gz", gzip.compress(b"ciao"))):
        bad = Path(_tmp) / name
        bad.write_bytes(data)
        try:
            B.unpack(bad, Path(_tmp) / "x.sqlite")
        except B.BackupError:
            pass
        else:
            raise AssertionError(f"accettato: {name}")
        assert not (Path(_tmp) / "x.sqlite").exists() and not (Path(_tmp) / "x.sqlite.tmp").exists()


def test_db_migration():
    path = Path(_tmp) / "vecchio.sqlite"
    c = sqlite3.connect(path)
    c.executescript(D.SCHEMA)          # tabelle della prima versione, senza le colonne della revisione
    c.execute("INSERT INTO meta VALUES ('schema_version', '1')")
    c.commit()
    c.close()
    for _ in range(2):                 # la seconda volta non cambia niente
        conn = D.connect(path)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
        assert {name for name, _ in D.REVIEW_COLUMNS} <= cols
        assert D.meta_get(conn, "schema_version") == D.SCHEMA_VERSION
        conn.close()


def test_review_apply_edits():
    from trascrittore import review as R

    text = ("Allora, andiamo a Sisi domani. Sì, a Sisi. Poi passiamo dall'atto del colle, il lago di garda "
            "è bello. Boh, il fragolino zaffo.")
    e = R.apply_edits(text, [
        {"originale": "a Sisi", "corretto": "ad Assisi", "motivo": "città"},        # vale due volte
        {"originale": "dall'atto", "corretto": "dall'alto", "motivo": "senso"},
        {"originale": "garda", "corretto": "Garda", "motivo": "nome del lago"},
        {"originale": "di garda", "corretto": "di Garda", "motivo": "sovrapposta"},  # già corretta
        {"originale": "non c'è", "corretto": "x", "motivo": "non compare"},
        {"originale": "Sisi", "corretto": "Sisi", "motivo": "uguale"},
        {"originale": "ago", "corretto": "x", "motivo": "solo dentro «lago»"},
    ], [
        {"testo": "il fragolino zaffo", "nota": "non si capisce"},
        {"testo": "a Sisi", "nota": "già corretto"},
    ])
    assert e.text == ("Allora, andiamo ad Assisi domani. Sì, ad Assisi. Poi passiamo dall'alto del colle, il lago "
                      "di Garda è bello. Boh, il fragolino zaffo.")
    assert (e.fixes, e.doubts, e.skipped) == (4, 1, 5)
    assert "".join(m if isinstance(m, str) else m["t"] for m in e.marks) == e.text
    assert {"t": "ad Assisi", "o": "a Sisi", "r": "città"} in e.marks
    assert {"t": "fragolino zaffo", "d": "non si capisce"} not in e.marks       # il dubbio comprende «il»
    assert {"t": "il fragolino zaffo", "d": "non si capisce"} in e.marks
    loose = R.apply_edits("vado al bar centrale", [{"originale": "bar   CENTRALE", "corretto": "Bar Centrale",
                                                   "motivo": "nome del locale"}], [])
    assert loose.text == "vado al Bar Centrale" and loose.fixes == 1
    nothing = R.apply_edits("ciao a tutti", [], [])
    assert nothing.text == "ciao a tutti" and nothing.marks is None


def test_review_rewrite():
    """Testo scorrevole (da v0.6): si segnano solo le parole cambiate rispetto a Whisper."""
    from trascrittore import review as R

    def joined(e):
        return "".join(m if isinstance(m, str) else m["t"] for m in e.marks)

    e = R.apply_rewrite("ciao a tutti oggi siamo andati al lago era bellissimo",
                        "Ciao a tutti, oggi siamo andati al lago. Era bellissimo!", [])
    assert e.text == "Ciao a tutti, oggi siamo andati al lago. Era bellissimo!"
    assert e.marks == [e.text] and (e.fixes, e.doubts) == (0, 0)          # solo punteggiatura e maiuscole
    same = R.apply_rewrite("Va bene, a dopo.", "Va bene, a dopo.", [])
    assert same.marks is None and same.text == "Va bene, a dopo."
    e = R.apply_rewrite("allora ehm ha prenotato il tavolo se quel locale c'è una cosa bella è la vista",
                        "Allora, ho prenotato il tavolo. Se in quel locale c'è una cosa bella, è la vista.", [])
    assert joined(e) == e.text and e.fixes == 2
    assert {"t": "ho", "o": "ha"} in e.marks                               # «ehm» tolto senza segnarlo
    assert {"t": "Se in", "o": "se"} in e.marks                            # parola aggiunta: con quella prima
    e = R.apply_rewrite("il il treno mi par parlava di di Carla", "Il treno mi parlava di Carla.", [])
    assert e.marks == ["Il treno mi parlava di Carla."]                    # ripetizioni e balbettii
    e = R.apply_rewrite("sono passata la da Bruno", "Sono passata da Bruno.", [])
    assert {"t": "passata", "o": "passata la"} in e.marks                  # parola tolta: con quella prima
    e = R.apply_rewrite("Anna ha preso il fragolino zaffo per tutti", "Anna ha preso il fragolino zaffo per tutti.",
                        [{"n": 1, "testo": "fragolino zaffo", "nota": "non si capisce"},
                         {"n": 1, "testo": "non compare", "nota": "x"}])
    assert {"t": "fragolino zaffo", "d": "non si capisce"} in e.marks and (e.doubts, e.skipped) == (1, 1)
    e = R.apply_rewrite("con un colpo sfrasco tutti", "Con un colpo sfracello tutti.",
                        [{"n": 1, "testo": "sfracello", "nota": "forse"}])
    assert e.marks[1] == {"t": "sfracello", "d": "forse (Whisper aveva scritto «sfrasco»)"} and e.fixes == 0
    e = R.apply_rewrite("primo argomento poi passiamo al secondo", "Primo argomento.\n\n\nPoi passiamo al secondo.", [])
    assert e.text == "Primo argomento.\n\nPoi passiamo al secondo."
    # riscritto, riassunto o allungato: non ci si fida
    assert R.apply_rewrite("oggi pomeriggio sono passato dal negozio a prendere il pane e poi sono tornato a casa",
                           "Nel pomeriggio ho fatto una commissione e sono rientrato.", []) is None
    assert R.apply_rewrite("va bene ci vediamo dopo",
                           "Va bene, ci vediamo dopo. Portate le carte, il dolce e le bibite per stasera.", []) is None
    long = ("allora vi racconto che ieri sono andata al mercato con Bruno abbiamo comprato le arance e poi "
            "siamo passati dal fornaio dove c'era una fila lunghissima e alla fine siamo tornati a casa tardi")
    assert R.apply_rewrite(long, "Ieri io e Bruno siamo andati al mercato e dal fornaio.", []) is None   # riassunto
    e = R.apply_rewrite("martedì anzi no mercoledì siamo andati al dal medico con Carla",
                        "Mercoledì siamo andati dal medico con Carla.", [])
    assert e is not None and e.text == "Mercoledì siamo andati dal medico con Carla."
    assert {"t": "Mercoledì", "o": "martedì anzi no mercoledì"} in e.marks              # ripensamento tolto
    assert R.apply_rewrite("ci vediamo domani", "", []) is None
    assert R.apply_rewrite("ehm", "", []).marks is None
    # Whisper che gira a vuoto: le ripetizioni tolte non contano come testo perso e non si segnano
    loop = "ciao Anna ci vediamo stasera " + "sottotitoli a cura di Bruno " * 30
    e = R.apply_rewrite(loop, "Ciao Anna, ci vediamo stasera. Sottotitoli a cura di Bruno.", [])
    assert e is not None and e.fixes == 0 and e.marks == [e.text]
    e = R.apply_rewrite("grazie " * 80, "Grazie.", [])
    assert e is not None and e.marks == [e.text]
    assert R.apply_rewrite("sì sì sì sì sì va bene allora ci vediamo domani a pranzo da Carla e poi andiamo "
                           "tutti insieme al cinema a vedere quel film nuovo",
                           "Sì, va bene.", []) is None                   # le ripetizioni non salvano un riassunto


def test_review_flow():
    from types import SimpleNamespace as NS

    from trascrittore import review as R

    cfg = C.load()
    cfg["review"]["context"] = "Amici di lunga data: Anna, Bruno e Carla."
    conn = D.connect(Path(_tmp) / "revisione-prova.sqlite")
    names = {111: "Anna", 222: "Bruno", 333: "Carla"}

    def add(mid, when, uid, transcript=None, **kw):
        if transcript is not None:
            kw["media"] = doc("audio/ogg", [types.DocumentAttributeAudio(duration=30, voice=True)])
        rec = T.message_record(msg(mid, date=when, uid=uid, **kw), CHAT, TZ, {"voice", "video_note"})
        rec["sender_name"] = names[uid]
        D.upsert_message(conn, rec)
        if transcript is not None:
            conn.execute("UPDATE messages SET media_status = 'downloaded', transcript_status = 'done', "
                         "transcript = ? WHERE chat_id = ? AND id = ?", (transcript, CHAT, mid))

    utc = timezone.utc
    add(30, datetime(2025, 4, 30, 18, 0, tzinfo=utc), 333, message="Domani gita al lago!")
    add(31, datetime(2025, 5, 1, 8, 0, tzinfo=utc), 111, message="Buongiorno, si parte alle 10")
    add(32, datetime(2025, 5, 1, 8, 5, tzinfo=utc), 222, "Ok, allora ci vediamo a Sisi davanti al bar centrale.")
    add(33, datetime(2025, 5, 1, 8, 7, tzinfo=utc), 111, "Perfetto, porto io il fragolino zaffo.")
    add(34, datetime(2025, 5, 2, 9, 0, tzinfo=utc), 333, "Che bella giornata ieri.")
    add(35, datetime(2025, 5, 3, 9, 0, tzinfo=utc), 222, "Stasera pizza?")
    add(36, datetime.now(utc), 111, "Vocale di oggi: la giornata non è finita.")
    D.meta_set(conn, "chat_id", str(CHAT))
    D.meta_set(conn, "chat_title", "Prova")
    conn.commit()

    assert R.pending_days(conn, cfg) == ["2025-05-01", "2025-05-02", "2025-05-03"]    # oggi no
    assert R.pending_days(conn, cfg, "2025-05-02", "2025-05-02") == ["2025-05-02"]
    req = R.build_requests(conn, cfg, ["2025-05-01"])[0]
    assert req["custom_id"] == "giorno-2025-05-01" and req["targets"] == {"2": 32, "3": 33}
    prompt = req["params"]["messages"][0]["content"]
    assert prompt.startswith("Giornata: giovedì 1 maggio 2025.")
    assert "- 30/04 20:00 Carla: Domani gita al lago!" in prompt          # contesto del giorno prima
    assert "[1] 10:00 Anna: Buongiorno, si parte alle 10" in prompt
    assert "[2] 10:05 Bruno — vocale DA RIVEDERE:\nOk, allora ci vediamo a Sisi" in prompt
    assert "Anna, Bruno e Carla" in req["params"]["system"]
    assert req["params"]["output_config"] == {"effort": "medium",
                                              "format": {"type": "json_schema", "schema": R.SCHEMA}}
    est = R.estimate(conn, cfg, R.pending_days(conn, cfg))
    assert (est["days"], est["notes"], est["measured"]) == (3, 4, False) and est["cost"] > 0

    class Batches:
        status, found = "in_progress", []

        def create(self, requests):
            self.sent = requests
            return NS(id="msgbatch_prova")

        def retrieve(self, batch_id):
            return NS(processing_status=self.status,
                      request_counts=NS(processing=1, succeeded=2, errored=0, canceled=0, expired=0))

        def results(self, batch_id):
            return iter(self.found)

    fake = NS(messages=NS(batches=Batches()))
    sent = R.submit(conn, cfg, R.pending_days(conn, cfg), client=fake)
    assert sent == {"id": "msgbatch_prova", "days": 3, "notes": 4, "model": "claude-opus-5-5"}
    assert len(fake.messages.batches.sent) == 3
    assert conn.execute("SELECT COUNT(*) FROM messages WHERE review_status = 'queued'").fetchone()[0] == 4
    try:
        R.submit(conn, cfg, ["2025-05-01"], client=fake)
    except R.ReviewError:
        pass
    else:
        raise AssertionError("secondo invio accettato con un lotto ancora in corso")
    assert R.collect(conn, cfg, client=fake)["ended"] is False

    def answer(payload, stop="end_turn"):
        return NS(type="succeeded", message=NS(
            stop_reason=stop, usage=NS(input_tokens=2000, output_tokens=500, cache_creation_input_tokens=0,
                                       cache_read_input_tokens=0),
            content=[NS(type="thinking", thinking=""), NS(type="text", text=json.dumps(payload))]))

    fake.messages.batches.status = "ended"
    fake.messages.batches.found = [
        NS(custom_id="giorno-2025-05-01", result=answer({
            "correzioni": [{"n": 2, "originale": "a Sisi", "corretto": "ad Assisi", "motivo": "luogo dell'incontro"},
                           {"n": 3, "originale": "non c'è", "corretto": "x", "motivo": "non compare"}],
            "dubbi": [{"n": 3, "testo": "fragolino zaffo", "nota": "non si capisce"}]})),
        NS(custom_id="giorno-2025-05-02", result=answer({}, stop="refusal")),
        NS(custom_id="giorno-2025-05-03", result=NS(type="errored", error=NS(
            type="error", error=NS(type="overloaded_error", message="Overloaded")))),
    ]
    res = R.collect(conn, cfg, client=fake)
    assert (res["done"], res["changed"], res["fixes"], res["doubts"], res["skipped"]) == (2, 1, 1, 1, 1)
    assert (res["failed"], res["retry"]) == (1, 1)
    assert abs(res["cost"] - 0.5 * (4000 * 4.0 + 1000 * 20.0) / 1e6) < 1e-12
    row = conn.execute("SELECT * FROM messages WHERE id = 32").fetchone()
    assert row["review_status"] == "done" and row["review_fixes"] == 1 and row["review_model"] == "claude-opus-5-5"
    assert row["review_text"] == "Ok, allora ci vediamo ad Assisi davanti al bar centrale."
    assert json.loads(row["review_marks"])[1] == {"t": "ad Assisi", "o": "a Sisi", "r": "luogo dell'incontro"}
    row = conn.execute("SELECT * FROM messages WHERE id = 33").fetchone()
    assert row["review_text"] is None and row["review_doubts"] == 1
    assert json.loads(row["review_marks"])[1] == {"t": "fragolino zaffo", "d": "non si capisce"}
    status = dict(conn.execute("SELECT id, review_status FROM messages WHERE id IN (34, 35, 36)").fetchall())
    assert status == {34: "failed", 35: None, 36: None}
    assert R.in_flight(conn) is None and R.collect(conn, cfg, client=fake) is None
    assert R.pending_days(conn, cfg) == ["2025-05-03"]
    c = R.counts(conn)
    assert (c["done"], c["changed"], c["fixes"], c["doubts"], c["failed"], c["batches"]) == (2, 1, 1, 1, 1, 1)
    assert R.estimate(conn, cfg, ["2025-05-03"])["measured"]

    out = Path(_tmp) / "pubblicato-revisione.sqlite"
    P.build(conn, cfg, out)
    ex = sqlite3.connect(out)
    assert ex.execute("SELECT review, marks IS NOT NULL FROM messages WHERE id = 32").fetchone() == \
        ("Ok, allora ci vediamo ad Assisi davanti al bar centrale.", 1)
    assert ex.execute("SELECT review, marks IS NOT NULL FROM messages WHERE id = 33").fetchone() == (None, 1)
    find = lambda w: [r[0] for r in ex.execute("SELECT rowid FROM fts WHERE fts MATCH ?", (f'"{w}"',))]  # noqa: E731
    assert find("Assisi") == [32] and find("Sisi") == [32]       # parola corretta e parola di Whisper
    assert json.loads(dict(ex.execute("SELECT k, v FROM meta"))["review"])["fixes"] == 1

    conn.execute("UPDATE messages SET transcript = 'nuovo testo', " + D.REVIEW_RESET + " WHERE id = 32")
    assert tuple(conn.execute("SELECT review_status, review_text, review_marks FROM messages WHERE id = 32")
                 .fetchone()) == (None, None, None)

    # risposta con il testo rivisto (da v0.6): uno sistemato, uno troppo diverso e quindi scartato
    conn.commit()
    assert R.pending_days(conn, cfg) == ["2025-05-01", "2025-05-03"]
    fake.messages.batches.create = lambda requests: NS(id="msgbatch_prova2")
    R.submit(conn, cfg, R.pending_days(conn, cfg), client=fake)
    fake.messages.batches.found = [
        NS(custom_id="giorno-2025-05-01", result=answer({"vocali": [{"n": 2, "testo": "Nuovo testo."}], "dubbi": []})),
        NS(custom_id="giorno-2025-05-03", result=answer({"vocali": [
            {"n": 1, "testo": "Stasera pizza? Portate le bibite, il dolce e anche le carte da gioco."}], "dubbi": []})),
    ]
    res = R.collect(conn, cfg, client=fake)
    assert (res["done"], res["changed"], res["rejected"], res["failed"]) == (1, 1, 1, 1)
    row = conn.execute("SELECT * FROM messages WHERE id = 32").fetchone()
    assert (row["review_text"], row["review_mode"], json.loads(row["review_marks"])) == \
        ("Nuovo testo.", R.MODE, ["Nuovo testo."])
    row = conn.execute("SELECT * FROM messages WHERE id = 35").fetchone()
    assert (row["review_status"], row["review_error"]) == ("failed", R.REJECTED)

    # richieste dirette (da v0.6.1): ogni giornata parte subito e si applica appena torna
    conn.execute("UPDATE messages SET transcript = 'ok ci vediamo a Sisi', " + D.REVIEW_RESET + " WHERE id = 32")
    conn.execute("UPDATE messages SET " + D.REVIEW_RESET + " WHERE id = 35")
    conn.commit()

    class Stream:
        def __init__(self, params):
            self.params = params

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get_final_message(self):
            day = self.params["messages"][0]["content"]
            if "3 maggio" in day:
                raise R._sdk().APIConnectionError(request=None)
            return answer({"vocali": [{"n": 2, "testo": "Ok, ci vediamo ad Assisi."}], "dubbi": []}).message

    direct = NS(messages=NS(stream=lambda **params: Stream(params)))
    seen = []
    res = R.review_now(conn, cfg, R.pending_days(conn, cfg), client=direct, on_day=lambda d, t: seen.append(d))
    assert seen == ["2025-05-01"] and (res["done"], res["fixes"], res["retry"]) == (1, 1, 1)
    assert abs(res["cost"] - (2000 * 4.0 + 500 * 20.0) / 1e6) < 1e-12          # prezzo pieno
    row = conn.execute("SELECT review_status, review_text, review_mode FROM messages WHERE id = 32").fetchone()
    assert tuple(row) == ("done", "Ok, ci vediamo ad Assisi.", R.MODE)
    assert conn.execute("SELECT review_status FROM messages WHERE id = 35").fetchone()[0] is None   # da rifare
    assert R.in_flight(conn) is None and R.pending_days(conn, cfg) == ["2025-05-03"]

    class Denied(Stream):
        def get_final_message(self):
            raise R._sdk().AuthenticationError("chiave non valida", response=NS(
                request=None, status_code=401, headers={}), body=None)

    try:
        R.review_now(conn, cfg, ["2025-05-03"], client=NS(messages=NS(stream=lambda **p: Denied(p))))
    except R.ReviewError as exc:
        assert "Accesso a Claude" in str(exc)
    else:
        raise AssertionError("chiave non valida senza errore")
    assert conn.execute("SELECT review_status FROM messages WHERE id = 35").fetchone()[0] is None


def test_review_claude_code():
    """Arretrato rivisto con Claude Code: esportazione, risposte scritte a mano, importazione."""
    from trascrittore import review as R

    cfg = C.load()
    cfg["review"]["context"] = "Amici: Anna, Bruno e Carla."
    conn = D.connect(Path(_tmp) / "claude-code.sqlite")
    utc = timezone.utc
    for mid, when, uid, name, tr in (
            (41, datetime(2025, 6, 1, 9, 0, tzinfo=utc), 111, "Anna", None),
            (42, datetime(2025, 6, 1, 9, 5, tzinfo=utc), 222, "Bruno", "Ci vediamo a Sisi alle sette."),
            (43, datetime(2025, 6, 2, 9, 0, tzinfo=utc), 333, "Carla", "Che giornata, il treno era in ritardo."),
            (44, datetime(2025, 6, 3, 9, 0, tzinfo=utc), 111, "Anna", "Questo verrà ritrascritto.")):
        kw = {"message": "Stasera usciamo?"} if tr is None else \
            {"media": doc("audio/ogg", [types.DocumentAttributeAudio(duration=20, voice=True)])}
        rec = T.message_record(msg(mid, date=when, uid=uid, **kw), CHAT, TZ, {"voice", "video_note"})
        rec["sender_name"] = name
        D.upsert_message(conn, rec)
        if tr:
            conn.execute("UPDATE messages SET media_status = 'downloaded', transcript_status = 'done', "
                         "transcript = ? WHERE chat_id = ? AND id = ?", (tr, CHAT, mid))
    D.meta_set(conn, "chat_id", str(CHAT))
    conn.commit()

    out = Path(_tmp) / "cc"
    st = R.export_days(conn, cfg, R.pending_days(conn, cfg), out)
    assert (st["days"], st["notes"]) == (3, 3)
    assert (out / "giorni" / "2025-06-01.txt").read_text().startswith("Giornata: domenica 1 giugno 2025.")
    guide = (out / "ISTRUZIONI.md").read_text()
    assert "Anna, Bruno e Carla" in guide and "{system}" not in guide and "DA RIVEDERE" in guide
    man = json.loads((out / "manifest.json").read_text())
    assert man["days"]["2025-06-01"]["nmap"] == {"2": 42}

    ans = out / "risposte"
    (ans / "2025-06-01.json").write_text(json.dumps({"correzioni": [
        {"n": 2, "originale": "Sisi", "corretto": "Assisi", "motivo": "Nome di città storpiato"},
        {"n": 1, "originale": "usciamo", "corretto": "x", "motivo": "non è un vocale"}], "dubbi": []}))
    (ans / "2025-06-02.json").write_text('{"correzioni": [{"n": "1"}], "dubbi": []}')        # non valida
    (ans / "2025-06-03.json").write_text('{"correzioni": [], "dubbi": []}')
    conn.execute("UPDATE messages SET transcript = 'Testo nuovo.' WHERE id = 44")             # ritrascritto
    conn.commit()

    r = R.import_answers(conn, out)
    assert (r["done"], r["fixes"], r["unknown"], r["stale"]) == (1, 1, 1, 1)
    assert r["invalid"] == ["2025-06-02"] and r["missing"] == []
    row = conn.execute("SELECT review_status, review_text, review_model FROM messages WHERE id = 42").fetchone()
    assert tuple(row) == ("done", "Ci vediamo a Assisi alle sette.", "claude-code")
    assert conn.execute("SELECT review_status FROM messages WHERE id = 43").fetchone()[0] is None
    again = R.import_answers(conn, out)                              # ripetere non cambia niente
    assert (again["done"], again["same"], again["invalid"]) == (0, 2, ["2025-06-02"])
    (ans / "2025-06-01.json").write_text(json.dumps({"correzioni": [         # risposta ritoccata dopo
        {"n": 2, "originale": "alle sette", "corretto": "alle otto", "motivo": "prova"}], "dubbi": []}))
    r = R.import_answers(conn, out)
    assert (r["done"], r["updated"], r["redone"]) == (0, 1, 1)
    row = conn.execute("SELECT review_text, review_fixes FROM messages WHERE id = 42").fetchone()
    assert tuple(row) == ("Ci vediamo a Sisi alle otto.", 1)         # rifatta dal testo di Whisper
    assert R.parse_answer('{"correzioni": [], "dubbi": [{"n": true, "testo": "a", "nota": "b"}]}') is None
    assert R.parse_answer('{"vocali": [{"n": 1}], "dubbi": []}') is None
    assert R.parse_answer('{"vocali": [{"n": 1, "testo": "Ciao."}], "dubbi": []}') == \
        {"vocali": [{"n": 1, "testo": "Ciao."}], "dubbi": []}

    # le revisioni con le regole di prima si rifanno con quelle del testo scorrevole
    assert R.pending_days(conn, cfg) == ["2025-06-02", "2025-06-03"]
    assert R.pending_days(conn, cfg, redo=True) == ["2025-06-01", "2025-06-02", "2025-06-03"]
    assert R.counts(conn)["old"] == 1
    out2 = Path(_tmp) / "cc-redo"
    st = R.export_days(conn, cfg, R.pending_days(conn, cfg, redo=True), out2, redo=True)
    assert (st["days"], st["notes"]) == (3, 3)
    day1 = (out2 / "giorni" / "2025-06-01.txt").read_text()
    assert "Ci vediamo a Sisi alle sette." in day1 and "alle otto" not in day1     # si parte da Whisper
    assert '"vocali"' in (out2 / "ISTRUZIONI.md").read_text()
    (out2 / "risposte" / "2025-06-01.json").write_text(json.dumps({"vocali": [
        {"n": 2, "testo": "Ci vediamo ad Assisi alle sette."}], "dubbi": []}))
    (out2 / "risposte" / "2025-06-02.json").write_text(json.dumps({"vocali": [
        {"n": 1, "testo": "Un'altra storia, completamente diversa da quella che era stata raccontata."}], "dubbi": []}))
    r = R.import_answers(conn, out2)
    assert (r["done"], r["redone"], r["fixes"], r["rejected"]) == (1, 0, 1, 1)
    row = conn.execute("SELECT * FROM messages WHERE id = 42").fetchone()
    assert (row["review_text"], row["review_mode"], row["review_model"]) == \
        ("Ci vediamo ad Assisi alle sette.", R.MODE, "claude-code")
    assert {"t": "ad Assisi", "o": "a Sisi"} in json.loads(row["review_marks"])
    row = conn.execute("SELECT review_status, review_error FROM messages WHERE id = 43").fetchone()
    assert tuple(row) == ("failed", R.REJECTED)
    assert R.counts(conn)["old"] == 0 and R.pending_days(conn, cfg, redo=True) == ["2025-06-03"]
    (out2 / "risposte" / "2025-06-01.json").write_text(json.dumps({"vocali": [     # ritoccata, ma troppo diversa
        {"n": 2, "testo": "Domani niente, resto a casa a dormire tutto il giorno."}], "dubbi": []}))
    r = R.import_answers(conn, out2)
    assert (r["rejected"], r["redone"]) == (1, 0)
    assert conn.execute("SELECT review_text FROM messages WHERE id = 42").fetchone()[0] == \
        "Ci vediamo ad Assisi alle sette."                                       # resta quella di prima


def test_review_models():
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS

    from trascrittore import review as R
    from trascrittore import web_settings as W

    # un modello uscito dopo questa versione: prezzo del più recente della stessa famiglia
    assert R.price_for("claude-opus-5-6") == R.PRICES["claude-opus-5-6"]
    assert R.price_for("claude-opus-7-1") == R.PRICES["claude-opus-5-6"]
    assert R.price_for("claude-sonnet-9") == R.PRICES["claude-sonnet-5-6"]
    assert R.price_for("claude-opus-4-8")[0] > R.price_for("claude-opus-5-6")[0]
    assert R.price_for("claude-nuovo-1") is None and R.cost_usd("claude-nuovo-1", {"in": 1}) is None

    def m(i, name, day, effort=True):
        return NS(id=i, display_name=name, created_at=datetime(2026, 12, day, tzinfo=timezone.utc),
                  capabilities=NS(effort=NS(supported=effort), structured_outputs=NS(supported=True)))

    class Models:
        def list(self, **kw):
            assert kw.get("lifecycle") == ["active"]
            return iter([m("claude-opus-5-5", "Claude Opus 5.5", 1), m("claude-opus-7", "Claude Opus 7", 20),
                         m("claude-haiku-4-5", "Claude Haiku 4.5", 3, effort=False),   # darebbe errore
                         m("qualcos-altro", "x", 5)])

    got = R.list_models({}, client=NS(models=Models()))
    assert [x["id"] for x in got] == ["claude-opus-7", "claude-opus-5-5"]   # dal più nuovo, solo Claude
    assert got[0]["name"] == "Claude Opus 7" and got[0]["created_at"].startswith("2026-12-20")

    cfg = {"review": {"model": "claude-opus-5-5"}}
    W.apply(cfg, {"review": {"model": "claude-opus-7"}})
    assert cfg["review"]["model"] == "claude-opus-7"                       # anche un modello nuovo
    W.apply(cfg, {"review": {"model": "rm -rf /"}})
    assert cfg["review"]["model"] == "claude-opus-7"                       # niente valori strani


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok ", name)
