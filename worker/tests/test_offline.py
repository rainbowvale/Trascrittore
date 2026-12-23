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
    assert (res["failed"], res["retry"]) == (0, 2)               # rifiutata e in errore: si rimandano
    assert abs(res["cost"] - 0.5 * (4000 * 4.0 + 1000 * 20.0) / 1e6) < 1e-12
    row = conn.execute("SELECT * FROM messages WHERE id = 32").fetchone()
    assert row["review_status"] == "done" and row["review_fixes"] == 1 and row["review_model"] == "claude-opus-5-5"
    assert row["review_text"] == "Ok, allora ci vediamo ad Assisi davanti al bar centrale."
    assert json.loads(row["review_marks"])[1] == {"t": "ad Assisi", "o": "a Sisi", "r": "luogo dell'incontro"}
    row = conn.execute("SELECT * FROM messages WHERE id = 33").fetchone()
    assert row["review_text"] is None and row["review_doubts"] == 1
    assert json.loads(row["review_marks"])[1] == {"t": "fragolino zaffo", "d": "non si capisce"}
    status = [tuple(r) for r in conn.execute(
        "SELECT id, review_status, review_attempts FROM messages WHERE id IN (34, 35, 36) ORDER BY id")]
    assert status == [(34, None, 1), (35, None, 0), (36, None, None)]       # l'errore del servizio non conta
    assert R.in_flight(conn) is None and R.collect(conn, cfg, client=fake) is None
    assert R.pending_days(conn, cfg) == ["2025-05-02", "2025-05-03"]
    c = R.counts(conn)
    assert (c["done"], c["changed"], c["fixes"], c["doubts"], c["failed"], c["batches"]) == (2, 1, 1, 1, 0, 1)
    conn.execute("UPDATE messages SET review_status = 'failed' WHERE id = 34")      # fuori dal resto della prova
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
    assert (res["done"], res["changed"], res["rejected"], res["failed"], res["retry"]) == (1, 1, 1, 0, 1)
    row = conn.execute("SELECT * FROM messages WHERE id = 32").fetchone()
    assert (row["review_text"], row["review_mode"], json.loads(row["review_marks"])) == \
        ("Nuovo testo.", R.MODE, ["Nuovo testo."])
    row = conn.execute("SELECT * FROM messages WHERE id = 35").fetchone()
    assert (row["review_status"], row["review_error"]) == (None, R.REJECTED)       # troppo diverso: si ritenta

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

        def __iter__(self):
            return iter(())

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


# ── Guasti: niente si ferma e niente si perde senza avvisare ─────────────────

def _voice_db(name, notes, status="done"):
    """Archivio inventato con dei vocali: [(id, giorno, trascrizione), …]."""
    conn = D.connect(Path(_tmp) / f"{name}.sqlite")
    D.meta_set(conn, "chat_id", str(CHAT))
    D.meta_set(conn, "last_sync_at", D.now_iso())
    for mid, day, text in notes:
        when = datetime.fromisoformat(f"{day}T09:00:00+00:00").replace(minute=mid % 60)
        rec = T.message_record(msg(mid, date=when, uid=222, media=doc("audio/ogg", [
            types.DocumentAttributeAudio(duration=30, voice=True)])), CHAT, TZ, {"voice"})
        rec["sender_name"] = "Bruno"
        D.upsert_message(conn, rec)
        conn.execute("UPDATE messages SET media_status = 'downloaded', media_path = ?, transcript_status = ?, "
                     "transcript = ? WHERE id = ?", (f"media/{mid}.ogg", status, text if status == "done" else None, mid))
    conn.commit()
    return conn


class _Claude:
    """Client finto: «reply(numeri, testo)» torna (stop_reason, risposta) oppure solleva un errore.
    «pieces()» sono i pezzi della risposta che arrivano prima della fine."""

    def __init__(self, reply, pieces=lambda: ()):
        from types import SimpleNamespace as NS

        self.asked = []
        outer = self

        class Stream:
            def __init__(self, **params):
                self.prompt = params["messages"][0]["content"]

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def __iter__(self):
                yield from pieces()

            def get_final_message(self):
                import re
                nums = [int(n) for n in re.findall(r"^\[(\d+)\].*DA RIVEDERE:$", self.prompt, re.M)]
                outer.asked.append(nums)
                stop, data = reply(nums, self.prompt)
                return NS(stop_reason=stop, content=[NS(type="text", text=json.dumps(data))],
                          usage=NS(input_tokens=1000, output_tokens=100))
        self.messages = NS(stream=lambda **p: Stream(**p))


def _echo(nums, prompt):
    return "end_turn", {"vocali": [{"n": n, "testo": "Ciao Anna, ci vediamo domani."} for n in nums], "dubbi": []}


def _main(conn, claude=None):
    """Il modulo del giro, con le notifiche raccolte in una lista e il client di Claude finto."""
    from trascrittore import __main__ as M
    from trascrittore import review as R

    sent = []
    M.notify = lambda cfg, message: sent.append(message)
    if claude is not None:
        R.make_client = lambda cfg: claude
    cfg = C.load()
    cfg["review"].update(enabled=True, api_key="x", since="2025-01-01")
    return M, R, cfg, sent


def test_review_interrupted():
    """Il Mac si spegne a metà di una revisione: al giro dopo riparte da sola (prima restava bloccata)."""
    import subprocess

    conn = _voice_db("interrotta", [(1, "2025-05-01", "ciao Anna ci vediamo domani")])
    M, R, cfg, sent = _main(conn, _Claude(_echo))
    kill = ("import os, sys; sys.path.insert(0, sys.argv[2])\n"
            "from types import SimpleNamespace as NS\n"
            "from pathlib import Path\n"
            "from trascrittore import config as C, db as D, review as R\n"
            "conn = D.connect(Path(sys.argv[1]))\n"
            "R.review_now(conn, C.load(), ['2025-05-01'], client=NS(messages=NS(stream=lambda **p: os._exit(9))))\n")
    path, code = str(Path(_tmp) / "interrotta.sqlite"), str(Path(__file__).resolve().parents[1])
    assert subprocess.run([sys.executable, "-c", kill, path, code], capture_output=True).returncode == 9
    assert conn.execute("SELECT review_status FROM messages").fetchone()[0] == "queued"      # rimasta a metà
    assert R.direct_open(conn) is not None and R.in_flight(conn) is None
    assert M.do_review(conn, cfg) is True
    assert conn.execute("SELECT review_status, review_text FROM messages").fetchone()[:] == \
        ("done", "Ciao Anna, ci vediamo domani.")
    assert R.direct_open(conn) is None and D.meta_get(conn, "review_error") is None and sent == []
    assert "interrotta" in conn.execute("SELECT outcome FROM review_batches ORDER BY created_at").fetchone()[0]

    conn.execute("UPDATE messages SET " + D.REVIEW_RESET)          # interrotta sempre: non riparte all'infinito
    conn.commit()
    for n in range(R.MAX_TRIES):
        subprocess.run([sys.executable, "-c", kill, path, code], capture_output=True)
        if n < R.MAX_TRIES - 1:
            R.recover_interrupted(conn)
    assert M.do_review(conn, cfg) is True and R.pending_days(conn, cfg) == []
    assert conn.execute("SELECT review_status FROM messages").fetchone()[0] == "failed"
    assert sent == ["1 vocale non rivisto da Claude dopo 3 tentativi: resta il testo di Whisper."]

    # anche con la revisione automatica spenta i vocali rimasti a metà si liberano
    conn.execute("UPDATE messages SET " + D.REVIEW_RESET)
    conn.commit()
    subprocess.run([sys.executable, "-c", kill, path, code], capture_output=True)
    cfg["review"]["enabled"] = False
    assert M.do_review(conn, cfg) is True
    assert conn.execute("SELECT review_status FROM messages").fetchone()[0] is None


def test_review_retries():
    """Giornata rifiutata, troncata o fuori formato e vocali saltati: si ritenta, poi si avvisa."""
    notes = [(n, "2025-05-01", "ciao Anna ci vediamo domani") for n in range(1, 5)]
    for stop in ("refusal", "max_tokens", "schema_enforcement_failed"):
        conn = _voice_db("ritenta-" + stop, notes)
        claude = _Claude(lambda nums, prompt, stop=stop: (stop, {}))
        M, R, cfg, sent = _main(conn, claude)
        for expected in ([[1, 2, 3, 4]], [[1, 2], [3, 4]], [[1], [2], [3], [4]]):    # sempre meno vocali insieme
            claude.asked.clear()
            assert M.do_review(conn, cfg) is True and sorted(claude.asked) == expected
        assert {r[0] for r in conn.execute("SELECT review_status FROM messages")} == {"failed"}
        assert sent == ["4 vocali non rivisti da Claude dopo 3 tentativi: resta il testo di Whisper."]
        claude.asked.clear()
        assert M.do_review(conn, cfg) is True and claude.asked == []                 # e non si paga più
        out = Path(_tmp) / f"pubblicato-{stop}.sqlite"
        P.build(conn, cfg, out)
        meta = dict(sqlite3.connect(out).execute("SELECT k, v FROM meta"))
        assert json.loads(meta["review"])["failed"] == 4                             # lo mostra la web-app

    # Claude salta un vocale: non risulta rivisto e si rimanda solo quello
    conn = _voice_db("saltato", notes[:2])
    claude = _Claude(lambda nums, prompt: _echo([n for n in nums if n != 2 or len(nums) == 1], prompt))
    M, R, cfg, sent = _main(conn, claude)
    M.do_review(conn, cfg)
    rows = [tuple(r) for r in conn.execute("SELECT id, review_status, review_error FROM messages ORDER BY id")]
    assert rows == [(1, "done", None), (2, None, R.SKIPPED)]
    M.do_review(conn, cfg)
    assert claude.asked == [[1, 2], [2]] and R.counts(conn)["done"] == 2 and sent == []

    # una risposta che fa inciampare il programma non ferma le altre giornate
    conn = _voice_db("strana", [(1, "2025-05-01", "ciao Anna ci vediamo domani"),
                                (2, "2025-05-02", "ciao Anna ci vediamo domani")])
    M, R, cfg, sent = _main(conn, _Claude(_echo))
    real, day_one = R.apply_rewrite, [True]

    def stumble(*a):
        if day_one.pop() if day_one else False:
            raise RuntimeError("imprevisto")
        return real(*a)
    R.apply_rewrite = stumble
    try:
        assert M.do_review(conn, cfg) is True
    finally:
        R.apply_rewrite = real
    assert R.counts(conn)["done"] == 1 and len(R.pending_days(conn, cfg)) == 1
    assert M.do_review(conn, cfg) is True and R.counts(conn)["done"] == 2

    # errore mai visto in una richiesta: al massimo tre tentativi, poi basta (se no si paga a ogni giro)
    conn = _voice_db("mai-visto", notes[:1])

    def odd(nums, prompt):
        raise RuntimeError("errore mai visto")
    M, R, cfg, sent = _main(conn, _Claude(odd))
    for _ in range(4):
        assert M.do_review(conn, cfg) is True
    assert R.counts(conn)["failed"] == 1 and len(sent) == 1

    # accesso scaduto: si avvisa subito e nessun vocale consuma tentativi
    conn = _voice_db("accesso-scaduto", notes[:2])

    def expired(nums, prompt):
        raise R._sdk().CredentialsError("accesso scaduto")
    M, R, cfg, sent = _main(conn, _Claude(expired))
    for _ in range(4):
        assert M.do_review(conn, cfg) is False
    assert len(sent) == 1 and "ant auth login" in sent[0] and "ant auth login" in D.meta_get(conn, "review_error")
    assert {tuple(r) for r in conn.execute("SELECT review_status, review_attempts FROM messages")} == {(None, 0)}

    # rete assente: non conta come tentativo; se dura più di un giorno si avvisa
    conn = _voice_db("senza-rete", notes[:1])

    def offline(nums, prompt):
        raise R._sdk().APIConnectionError(request=None)
    M, R, cfg, sent = _main(conn, _Claude(offline))
    for _ in range(5):
        assert M.do_review(conn, cfg) is True
    assert tuple(conn.execute("SELECT review_status, review_attempts FROM messages").fetchone()) == (None, 0) and sent == []
    D.meta_set(conn, "review_waiting_since", "2025-05-01T00:00:00+00:00")
    assert M.do_review(conn, cfg) is False and "Da più di un giorno" in sent[0]
    M, R, cfg, sent = _main(conn, _Claude(_echo))
    assert M.do_review(conn, cfg) is True and D.meta_get(conn, "review_waiting_since") is None


TEN_DAYS = [(n, f"2025-05-{n:02d}", "ciao Anna ci vediamo domani") for n in range(1, 11)]


def _rows(conn):
    return {tuple(r) for r in conn.execute("SELECT review_status, review_attempts FROM messages")}


def test_review_stop():
    """Ctrl-C ferma davvero la revisione: quello che non è partito non si manda, il conto resta giusto."""
    import signal
    import threading
    import time

    days = [d for _, d, _ in TEN_DAYS]
    before = signal.getsignal(signal.SIGINT)
    press = lambda: os.kill(os.getpid(), signal.SIGINT)  # noqa: E731

    # quattro giornate mandate, poi Ctrl-C: si aspettano quelle e le altre sei non partono
    conn = _voice_db("fermata", TEN_DAYS)
    four, go = threading.Barrier(5), threading.Event()

    def slow(nums, prompt):
        four.wait(10)
        go.wait(10)
        return _echo(nums, prompt)
    claude = _Claude(slow)
    M, R, cfg, sent = _main(conn, claude)
    waiting = []
    threading.Thread(target=lambda: (four.wait(10), press())).start()
    res = R.review_now(conn, cfg, days, client=claude, on_stop=lambda n: (waiting.append(n), go.set()))
    assert waiting == [4] and len(claude.asked) == 4 and signal.getsignal(signal.SIGINT) is before
    assert (res["stopped"], res["done"], res["retry"], res["left"], res["days"]) == ("tasto", 4, 6, 0, 4)
    row = conn.execute("SELECT days, notes, input_tokens, output_tokens, cost_usd, ended_at IS NOT NULL "
                       "FROM review_batches").fetchone()
    assert tuple(row)[:4] == (4, 4, 4000, 400) and abs(row[4] - (4000 * 4.0 + 400 * 20.0) / 1e6) < 1e-12 and row[5]
    assert _rows(conn) == {("done", 1), (None, 0)} and len(R.pending_days(conn, cfg)) == 6
    est = R.estimate(conn, cfg, R.pending_days(conn, cfg))        # stima giusta anche dopo l'interruzione
    assert est["measured"] and (est["notes"], est["output_tokens"]) == (6, 600)
    assert 6000 <= est["input_tokens"] < 6600                     # contando tutti i giorni sarebbero 2.500

    # Ctrl-C due volte: si lasciano anche quelle già mandate
    conn = _voice_db("lasciata", TEN_DAYS)

    def endless():
        while True:
            time.sleep(0.02)
            yield "un pezzo"
    claude = _Claude(_echo, endless)
    M, R, cfg, sent = _main(conn, claude)
    threading.Timer(0.3, press).start()
    res = R.review_now(conn, cfg, days, client=claude, on_stop=lambda n: press())
    assert (res["stopped"], res["done"], res["left"], res["retry"]) == ("tasto", 0, 4, 10) and claude.asked == []
    assert _rows(conn) == {(None, 0)} and "lasciate a metà" in \
        conn.execute("SELECT outcome FROM review_batches").fetchone()[0]

    # «review --cancel» da un altro Terminale; il giro automatico poi va avanti con il resto
    conn = _voice_db("annullata", TEN_DAYS)
    claude = _Claude(_echo)
    M, R, cfg, sent = _main(conn, claude)
    R.WORKERS = 1
    try:
        other = D.connect(Path(_tmp) / "annullata.sqlite")
        res = R.review_now(conn, cfg, days, client=_Claude(lambda *a: (time.sleep(0.1), _echo(*a))[1]),
                           on_day=lambda d, tot: tot["done"] == 2 and R.request_stop(other))
        assert res["stopped"] == "comando" and 2 <= res["done"] <= 4 and D.meta_get(conn, R.STOP_KEY) is None
        assert R.request_stop(other) is False                     # niente in corso
        real = R.review_now
        R.review_now = lambda *a, **kw: {**res, "stopped": "comando"}
        assert M.do_review(conn, cfg) is True
        R.review_now = lambda *a, **kw: {**res, "stopped": "tasto"}
        try:
            M.do_review(conn, cfg)
        except KeyboardInterrupt:
            pass
        else:
            raise AssertionError("Ctrl-C durante il giro non lo ferma")
        finally:
            R.review_now = real
        assert D.meta_get(conn, "publish_pending") == "1"          # quello già rivisto si pubblica
    finally:
        R.WORKERS = 4


def test_review_accounting_survives_a_crash():
    """Se il programma muore a metà, quello che Claude ha già risposto resta nel conto."""
    import subprocess

    conn = _voice_db("conto", TEN_DAYS[:3])
    kill = ("import json, os, sys; sys.path.insert(0, sys.argv[2])\n"
            "from types import SimpleNamespace as NS\n"
            "from pathlib import Path\n"
            "from trascrittore import config as C, db as D, review as R\n"
            "R.WORKERS = 1; n = []\n"
            "class S:\n"
            "    def __enter__(self): return self\n"
            "    def __exit__(self, *a): return False\n"
            "    def __iter__(self): return iter(())\n"
            "    def get_final_message(self):\n"
            "        n.append(1)\n"
            "        if len(n) > 1:\n"
            "            import time; time.sleep(1); os._exit(9)\n"
            "        t = json.dumps({'vocali': [{'n': 1, 'testo': 'Ciao Anna, ci vediamo domani.'}], 'dubbi': []})\n"
            "        return NS(stop_reason='end_turn', content=[NS(type='text', text=t)],\n"
            "                  usage=NS(input_tokens=1000, output_tokens=100))\n"
            "conn = D.connect(Path(sys.argv[1]))\n"
            "R.review_now(conn, C.load(), ['2025-05-01', '2025-05-02', '2025-05-03'],\n"
            "             client=NS(messages=NS(stream=lambda **p: S())))\n")
    path, code = str(Path(_tmp) / "conto.sqlite"), str(Path(__file__).resolve().parents[1])
    assert subprocess.run([sys.executable, "-c", kill, path, code], capture_output=True).returncode == 9
    from trascrittore import review as R
    assert R.recover_interrupted(conn) == 2
    row = conn.execute("SELECT days, notes, input_tokens, output_tokens, cost_usd > 0, outcome FROM review_batches").fetchone()
    assert tuple(row)[:5] == (1, 1, 1000, 100, 1) and "interrotta" in row[5]
    assert R._ratios(conn, "claude-opus-5-5")[1:] == (100.0, True)


def test_review_confirm():
    """Prima di spendere si chiede: senza risposta, o senza nessuno a cui chiedere, non parte niente."""
    import builtins
    from types import SimpleNamespace as NS

    conn = _voice_db("conferma", TEN_DAYS[:2])
    claude = _Claude(_echo)
    M, R, cfg, sent = _main(conn, claude)
    saved = C.DB_PATH, sys.stdin, builtins.input, M.setup_logging
    C.DB_PATH, M.setup_logging = Path(_tmp) / "conferma.sqlite", lambda *a: None
    try:
        sys.stdin = NS(isatty=lambda: False)
        assert M.main(["review", "--all"]) == 2 and claude.asked == []
        sys.stdin = NS(isatty=lambda: True)
        for answer in ("", "n", "boh"):
            builtins.input = lambda q, a=answer: a
            assert M.main(["review", "--all"]) == 0 and claude.asked == []
        builtins.input = lambda q: "s"
        assert M.main(["review", "--from", "2025-05-01", "--to", "2025-05-01"]) == 0 and claude.asked == [[1]]
        sys.stdin = NS(isatty=lambda: False)
        assert M.main(["review", "--all", "--yes"]) == 0 and claude.asked == [[1], [1]]
    finally:
        C.DB_PATH, sys.stdin, builtins.input, M.setup_logging = saved


def test_web_settings():
    """La pagina e il Mac: la chiave sul server non si legge, e riaccendere non costa sorprese."""
    import shutil
    import subprocess

    from trascrittore import web_settings as W

    php = shutil.which("php")
    if not php:
        print("    (saltata: qui non c'è php)")
        return
    home = Path(_tmp) / "server"
    var = home / "app" / "var"
    var.mkdir(parents=True)
    shutil.copytree(Path(__file__).resolve().parents[2] / "webapp" / "lib", home / "app" / "lib")
    conn = _voice_db("impostazioni", TEN_DAYS)
    M, R, cfg, sent = _main(conn, _Claude(_echo))

    def fresh():
        out = C.load()
        out["publish"].update(enabled=True, ssh_host="x", ssh_user="y", remote_app_dir="app")
        return out

    def page(data=None):                      # quello che fa api/settings.php
        r = subprocess.run([php, "-r", 'require "app/lib/settings.php"; tr_settings_seal(); $in = json_decode($argv[1], true);'
                            'echo json_encode([$in ? tr_settings_update($in) : null, tr_settings_public()]);',
                            json.dumps(data or {})], cwd=home, check=True, capture_output=True, text=True)
        return json.loads(r.stdout)

    def on_server():
        return "".join(f.read_text() for f in var.iterdir())
    saved = W._ssh, R.check_access, R.list_models
    # al posto di ssh gli stessi comandi, in una cartella di prova
    W._ssh = lambda p, target, cmd, stdin=None: subprocess.run(
        ["bash", "-c", cmd], cwd=home, input=stdin, check=True, capture_output=True, text=True).stdout
    R.check_access = lambda cfg: "Claude Prova"
    R.list_models = lambda cfg: [{"id": "claude-opus-7", "name": "Claude Opus 7", "created_at": ""}]
    key = "sk-ant-" + "prova" * 18
    try:
        err, _ = page({"api_key": key})
        assert "non ha ancora mandato" in err and key not in on_server()      # senza cifrarla non si salva
        assert W.fetch(fresh()) == {} and "PUBLIC KEY" in (var / "mac_key.pem").read_text()
        assert oct(W.PRIVATE_KEY.stat().st_mode)[-3:] == "600"
        err, pub = page({"api_key": key, "model": "claude-opus-5-6"})
        assert err is None and pub["has_key"] and pub["key_end"] == key[-4:] and pub["check"] is None
        assert key not in on_server() and key[-20:] not in on_server()
        c = fresh()
        assert W.apply(c, W.fetch(c)) and c["review"]["api_key"] == key
        checked = M.sync_web_settings(conn, c)
        assert checked["ok"] and page()[1]["check"]["model_name"] == "Claude Prova"
        assert [m["id"] for m in page()[1]["models"]] == ["claude-opus-7"]

        # chiave salvata in chiaro da una versione di prima: si cifra al primo giro
        (var / "settings.json").write_text(json.dumps({"review": {"api_key": key, "model": "claude-opus-5-5"}}))
        c = fresh()
        assert W.apply(c, W.fetch(c)) and c["review"]["api_key"] == key and key not in on_server()
        assert W.apply(c, W.fetch(c)) and c["review"]["api_key"] == key
        assert page()[1]["check"]["ok"] and page()[1]["model"] == "claude-opus-5-5"

        # l'elenco dei modelli non si legge: resta quello di prima e si riprova al giro dopo
        def offline(cfg):
            raise R.ReviewError("rete assente")
        real, R.list_models = R.list_models, offline
        for _ in range(2):
            assert M.sync_web_settings(conn, c) is not None
            assert [m["id"] for m in page()[1]["models"]] == ["claude-opus-7"]
        R.list_models = real
        assert M.sync_web_settings(conn, c) is not None and M.sync_web_settings(conn, c) is None   # una al giorno

        # si accende: da oggi. Spenta e riaccesa: i giorni di pausa solo se lo si chiede
        today = datetime.now(TZ).date()
        assert page({"enabled": True})[1]["since"] == today.isoformat()
        old = json.loads((var / "settings.json").read_text())
        old["review"].update(enabled=False, since="2025-05-04")
        (var / "settings.json").write_text(json.dumps(old))
        c = fresh()
        M.sync_web_settings(conn, c)
        assert R.left_behind(conn, W.remembered(conn, c))["notes"] == 7            # dal 4 al 10 maggio
        out = Path(_tmp) / "pubblicato-impostazioni.sqlite"
        P.build(conn, c, out)
        behind = json.loads(dict(sqlite3.connect(out).execute("SELECT k, v FROM meta"))["review"])["left_behind"]
        assert (behind["days"], behind["notes"]) == (7, 7) and behind["cost"]["claude-opus-7"] > 0
        pub = page({"enabled": True})[1]
        assert (pub["since"], pub["paused_from"]) == (today.isoformat(), "2025-05-04")
        c = fresh()
        assert W.apply(c, W.fetch(c)) and R.pending_days(conn, c, first=c["review"]["since"]) == []
        assert R.left_behind(conn, c)["notes"] == 7
        pub = page({"enabled": False})[1]
        pub = page({"enabled": True})[1]                                           # due volte: non si perde l'inizio
        assert pub["paused_from"] == "2025-05-04"
        assert page({"catch_up": True})[1]["since"] == "2025-05-04" and page()[1]["paused_from"] == ""
        c = fresh()
        assert W.apply(c, W.fetch(c)) and len(R.pending_days(conn, c, first=c["review"]["since"])) == 7
        assert R.left_behind(conn, c) is None
        old = json.loads((var / "settings.json").read_text())
        old["review"].update(enabled=False)
        (var / "settings.json").write_text(json.dumps(old))
        page({"enabled": True})
        pub = page({"catch_up": False})[1]                                         # «lasciali così»
        assert (pub["since"], pub["paused_from"], pub["enabled"]) == (today.isoformat(), "", True)
        c = fresh()
        c["review"]["since"] = "2025-05-09"                                        # pagina senza data: vale quella locale
        W.apply(c, {"review": {"model": "claude-opus-5-5"}})
        assert c["review"]["since"] == "2025-05-09"

        # chiave tolta: Claude non rivede niente, nemmeno con un altro accesso presente sul Mac
        pub = page({"remove_key": True})[1]
        assert not pub["has_key"] and pub["key_end"] == "" and "api_key_enc" not in on_server()
        c = fresh()
        W.apply(c, W.fetch(c))
        c["review"]["since"] = "2025-05-01"
        claude = _Claude(_echo)
        M, R, _, sent = _main(conn, claude)
        assert c["review"]["enabled"] and M.do_review(conn, c) is True and claude.asked == []

        # Mac cambiato: la chiave di prima non si legge e la pagina lo dice
        page({"api_key": key})
        W.PRIVATE_KEY.unlink()
        c = fresh()
        assert M.sync_web_settings(conn, c)["error"] == W.UNREADABLE and c["review"]["api_key"] == ""
        assert page()[1]["check"]["ok"] is False and "incollala di nuovo" in page()[1]["check"]["error"]
        assert page({"api_key": key})[0] is None
        c = fresh()
        assert W.apply(c, W.fetch(c)) and c["review"]["api_key"] == key
    finally:
        W._ssh, R.check_access, R.list_models = saved


def test_invented_thanks():
    """«Grazie» da solo in fondo: resta se è stato detto, si toglie se Whisper l'ha inventato."""
    from trascrittore import transcribe as W

    import numpy as np

    whole = np.zeros(30 * W.SAMPLE_RATE, dtype=np.float32)
    heard = []

    class Fake(W.Transcriber):
        last, tail, start = "Grazie.", "ci vediamo domani.", 29.0

        def load(self, path):
            return whole

        def _whisper(self, audio, prompt=True):
            if len(audio) < len(whole):
                heard.append(round(len(audio) / W.SAMPLE_RATE, 1))
                return {"text": self.tail}
            return {"language": "it", "segments": [
                {"start": 0, "end": self.start, "text": " Ciao Anna, ci vediamo domani."},
                {"start": self.start, "end": self.start + 1, "text": " " + self.last}]}

    def result(**kw):
        heard.clear()
        tr = Fake({})
        for k, v in kw.items():
            setattr(tr, k, v)
        return tr.transcribe(Path("x"))
    r = result()
    assert r["text"] == "Ciao Anna, ci vediamo domani." and len(r["segments"]) == 1 and heard == [7.0, 12.0]
    assert result(last="Grazie a tutti!")["text"] == "Ciao Anna, ci vediamo domani."
    assert result(tail="ci vediamo domani, grazie.")["text"].endswith("Grazie.") and heard == [7.0]
    assert result(last="Grazie, Carla.")["text"].endswith("Grazie, Carla.") and heard == []   # non è lui
    assert result(last="Ciao!")["text"].endswith("Ciao!") and heard == []
    result(start=4.0)
    assert all(h < 30 for h in heard)                    # vocale corto: si riascolta comunque da un altro punto


def test_whisper_gets_stuck():
    """Whisper si inceppa e perde un pezzo: si riprova senza i nomi e resta la versione più completa."""
    import numpy as np

    from trascrittore import transcribe as W

    rng = np.random.default_rng(1)
    voice = rng.normal(0, 0.1, 20 * W.SAMPLE_RATE).astype(np.float32)
    good = "Allora domani passo da Bruno, poi vado a prendere Carla alla stazione e ci vediamo tutti da Anna " \
           "per cena, portate voi il dolce che io penso al vino e al pane."

    def run(first, second, audio=voice):
        asked = []

        class Fake(W.Transcriber):
            def load(self, path):
                return audio

            def _whisper(self, audio, prompt=True):
                asked.append(prompt)
                return {"language": "it", "segments": [
                    {"start": a, "end": b, "text": t} for a, b, t in (first if prompt else second)]}
        return Fake({}).transcribe(Path("x"))["text"], asked
    whole = [(0, 20, good)]
    assert W.spoken_words("ah " * 200) == 1 and W.spoken_words("no" + "o" * 300) == 0 and W.spoken_words(good) >= 28
    assert run(whole, whole) == (good, [True])                               # tutto bene: una volta sola
    assert run([(0, 20, "Ah " * 150)], whole) == (good, [True, False])       # giro di ripetizioni
    assert run([(0, 20, "N" + "o" * 300)], whole) == (good, [True, False])
    assert run([(0, 20, ".")], whole) == (good, [True, False])               # solo punteggiatura
    assert run([(0, 4, "Allora domani passo da Bruno."), (15, 20, "per cena portate voi il dolce, ciao.")], whole)[0] == good
    kept, asked = run([(0, 20, "Mamma mia mamma mia mamma mia")], [(0, 20, "Mamma mamma")])
    assert kept.startswith("Mamma mia") and asked == [True, False]           # la riprova non è meglio
    # una parola in più non basta per cambiare un testo buono con uno senza nomi né punteggiatura
    talk = [(0, 6, good), (12, 20, good.replace("Bruno", "Carla"))]
    kept, asked = run(talk, [(0, 12, good.lower() + " ecco"), (12, 20, good.lower())])
    assert "Bruno" in kept and "ecco" not in kept and asked == [True, False]
    # lettere di un altro alfabeto: si tiene la seconda prova, se non ne ha anche lei
    odd = [(0, 20, good + " \u306b\u3041 poi ciao")]
    assert run(odd, whole) == (good, [True, False]) and run(odd, odd)[0].endswith("poi ciao")
    silence = np.zeros(20 * W.SAMPLE_RATE, dtype=np.float32)
    assert run([(0, 20, "!")], whole, silence) == ("", [True])               # silenzio: niente da recuperare
    assert run([(0, 20, "!")], [(0, 20, "Grazie a tutti.")]) == ("", [True, False])


class _Telegram:
    """Client di Telegram finto: chat inventate, messaggi per id e file che si possono guastare."""

    def __init__(self, chats, current):
        self.chats, self.current, self.broken, self.downloads = chats, current, set(), []

    async def connect(self): pass
    async def disconnect(self): pass
    async def is_user_authorized(self): return True

    async def __call__(self, request):                     # GetFullChannelRequest
        from types import SimpleNamespace as NS
        return NS(full_chat=NS(migrated_from_chat_id=getattr(self, "came_from", None)))

    async def get_entity(self, what):
        return next(e for e in self.chats if e.id == getattr(what, "channel_id", None)) \
            if isinstance(what, types.InputChannel) else self.current

    def iter_messages(self, entity, reverse, min_id=0, offset_date=None):
        async def g():
            for m in sorted(self.chats[entity], key=lambda m: m.id):
                if m.id > min_id and (offset_date is None or m.date >= offset_date):
                    yield m
        return g()

    async def get_messages(self, entity, ids):
        by_id = {m.id: m for m in self.chats[entity]}
        return [by_id.get(i) for i in ids]

    async def download_media(self, m, file):
        self.downloads.append(m.id)
        if "tutti" in self.broken or m.id in self.broken:
            raise TimeoutError("i file di Telegram non rispondono")
        Path(file).write_bytes(b"audio")
        return file


class _Chat(types.Chat):
    __hash__ = object.__hash__


class _Channel(types.Channel):
    __hash__ = object.__hash__


def _group(**kw):
    return _Chat(id=5, title="Prova", photo=types.ChatPhotoEmpty(), participants_count=3,
                 date=datetime(2025, 4, 1, tzinfo=timezone.utc), version=1, **kw)


def _note(mid, when, peer, **kw):
    return types.Message(id=mid, peer_id=peer, date=when, from_id=types.PeerUser(222), message="",
                         media=doc("audio/ogg", [types.DocumentAttributeAudio(duration=9, voice=True)]), **kw)


def _text(mid, when, peer, text, **kw):
    return types.Message(id=mid, peer_id=peer, date=when, from_id=types.PeerUser(111), message=text, **kw)


def _sync(conn, client, **kw):
    import asyncio

    cfg = C.load()
    cfg["telegram"].update(chat_id=-5, chat_title="Prova")
    T.make_client = lambda _: client
    return asyncio.run(T.sync(conn, cfg, **kw))


def test_downloads_survive_outages():
    """I file di Telegram non rispondono per un po': i vocali restano in attesa e si riprovano."""
    from datetime import timedelta

    now, peer, group = datetime.now(timezone.utc) - timedelta(hours=3), types.PeerChat(5), _group()
    tg = _Telegram({group: [_note(n, now + timedelta(minutes=n), peer) for n in range(1, 6)]}, group)
    conn = D.connect(Path(_tmp) / "scaricamenti.sqlite")
    q = lambda s: [tuple(r) for r in conn.execute(s)]  # noqa: E731

    tg.broken = {"tutti"}
    st = _sync(conn, tg)
    assert tg.downloads == [1, 2, 3] and st.download_failed == 3              # dopo tre errori di fila smette
    assert {r[0] for r in q("SELECT media_status FROM messages")} == {"pending"}
    assert max(r[0] for r in q("SELECT media_attempts FROM messages")) == 1   # un giro, un tentativo solo
    M, R, cfg, sent = _main(conn)
    assert M.missing_downloads(conn) == 5 and not M.sync_due(conn, cfg)
    before = D.meta_get(conn, "last_sync_at")
    tg.broken = {2}
    st = _sync(conn, tg, downloads_only=True)                                 # il giro dopo, un'ora più tardi
    assert st.downloaded == 4 and D.meta_get(conn, "last_sync_at") == before
    tg.downloads.clear()
    tg.broken = {2}
    _sync(conn, tg)
    assert tg.downloads == [2, 2] and q("SELECT media_attempts FROM messages WHERE id = 2") == [(3,)]
    conn.execute("UPDATE messages SET media_attempts = ? WHERE id = 2", (T.DOWNLOAD_TRIES - 1,))
    _sync(conn, tg, downloads_only=True)                                      # dopo giorni ci si arrende
    assert q("SELECT media_status, transcript_status FROM messages WHERE id = 2") == [("failed", "failed")]


def test_group_becomes_supergroup():
    """Il gruppo diventa un supergruppo: stesso archivio, nessun messaggio perso o sovrapposto."""
    from datetime import timedelta

    now, old, new = datetime.now(timezone.utc) - timedelta(days=1), types.PeerChat(5), types.PeerChannel(99)
    at = lambda m: now + timedelta(minutes=m)  # noqa: E731
    group = _group()
    tg = _Telegram({group: [_text(101, at(0), old, "Ciao a tutti"), _note(102, at(1), old)]}, group)
    conn = D.connect(Path(_tmp) / "supergruppo.sqlite")
    _sync(conn, tg)

    moved = _group(deactivated=True, migrated_to=types.InputChannel(channel_id=99, access_hash=1))
    channel = _Channel(id=99, title="Prova", photo=types.ChatPhotoEmpty(), date=at(3), access_hash=1, megagroup=True)
    tg = _Telegram({moved: [*tg.chats[group], types.MessageService(
        id=103, peer_id=old, date=at(3), from_id=types.PeerUser(111), action=types.MessageActionChatMigrateTo(99))],
        channel: [types.MessageService(id=1, peer_id=new, date=at(3), from_id=types.PeerUser(111),
                                       action=types.MessageActionChannelMigrateFrom(title="Prova", chat_id=5)),
                  _text(2, at(4), new, "Eccoci nel supergruppo"), _note(102, at(5), new),
                  _text(104, at(6), new, "Rispondo al nuovo", reply_to=types.MessageReplyHeader(reply_to_msg_id=2)),
                  _text(105, at(7), new, "Rispondo al vecchio", reply_to=types.MessageReplyHeader(
                      reply_to_msg_id=101, reply_to_peer_id=old))]}, moved)
    big = T.MIGRATED_OFFSET
    for _ in range(2):                                                        # la seconda volta non aggiunge niente
        _sync(conn, tg)
        rows = {r["id"]: r for r in conn.execute("SELECT * FROM messages ORDER BY id")}
        assert list(rows) == [101, 102, 103, big + 1, big + 2, big + 102, big + 104, big + 105]
    assert {r["chat_id"] for r in rows.values()} == {-5} and D.meta_get(conn, "chat_id") == "-5"
    assert (rows[big + 104]["reply_to"], rows[big + 105]["reply_to"]) == (big + 2, 101)
    assert rows[102]["media_path"] != rows[big + 102]["media_path"]
    assert {rows[i]["media_status"] for i in (102, big + 102)} == {"downloaded"}
    cfg = C.load()
    out = Path(_tmp) / "pubblicato-supergruppo.sqlite"
    assert P.build(conn, cfg, out)["n"] == 8                                  # nella web-app è una chat sola

    tg.current = channel                                                      # «login» rifatto sul supergruppo
    tg.chats[channel].append(_text(106, at(9), new, "Ancora qui"))
    _sync(conn, tg)
    assert conn.execute("SELECT MAX(id) FROM messages").fetchone()[0] == big + 106
    D.meta_set(conn, "chat_peer_id", None)                                    # archivio ripristinato da un backup vecchio
    tg.came_from = 5
    _sync(conn, tg)
    assert D.meta_get(conn, "chat_peer_id") == "-1000000000099"
    D.meta_set(conn, "chat_peer_id", None)
    for wrong, came_from in ((channel, 7), (_group(left=True), None)):        # altra chat, oppure account uscito
        tg.current, tg.came_from = wrong, came_from
        tg.chats.setdefault(wrong, [])
        try:
            _sync(conn, tg)
        except T.ChatNotFound:
            pass
        else:
            raise AssertionError("chat sbagliata accettata")


def test_quiet_chat():
    import time as _time

    conn = _voice_db("silenzio", [(1, "2025-05-01", "ciao")])
    M, R, cfg, sent = _main(conn)
    conn.execute("UPDATE messages SET ts = ?", (int(_time.time()) - 5 * 86400,))
    M.check_quiet(conn, cfg)
    M.check_quiet(conn, cfg)
    assert D.meta_get(conn, "quiet_days") == "5" and len(sent) == 1 and "Da 5 giorni" in sent[0]
    conn.execute("UPDATE messages SET ts = ?", (int(_time.time()) - 2 * 86400,))
    M.check_quiet(conn, cfg)
    assert D.meta_get(conn, "quiet_days") is None


def test_whisper_outage():
    """ffmpeg o il modello non vanno: la coda resta intera. Un file rotto invece si scarta da solo."""
    from trascrittore import transcribe as W

    conn = _voice_db("whisper", [(n, "2025-05-01", None) for n in (1, 2, 3)], status="pending")
    (C.DATA_DIR / "media").mkdir(exist_ok=True)
    for n in (1, 2, 3):
        (C.DATA_DIR / "media" / f"{n}.ogg").write_bytes(b"x")
    M, R, cfg, sent = _main(conn)
    state = {"broken": True, "bad": set()}

    class Fake(W.Transcriber):
        def transcribe(self, path):
            if state["broken"] or path.stem in state["bad"]:
                raise RuntimeError("ffmpeg non trovato" if state["broken"] else "file illeggibile")
            return {"text": "ciao Anna", "language": "it", "segments": []}
    real, W.Transcriber = W.Transcriber, Fake
    try:
        for _ in range(5):                                       # cinque ore con Whisper fermo
            assert M.do_transcribe(conn, cfg, False) is False
        assert W.pending_count(conn) == 3 and "ffmpeg" in D.meta_get(conn, "transcribe_error")
        assert conn.execute("SELECT MAX(transcript_attempts) FROM messages").fetchone()[0] == 0
        assert len(sent) == 1 and sent[0].startswith("I vocali nuovi non si trascrivono")
        state.update(broken=False, bad={"2"})
        for _ in range(3):
            assert M.do_transcribe(conn, cfg, False) is True
        assert dict(conn.execute("SELECT id, transcript_status FROM messages").fetchall()) == \
            {1: "done", 2: "failed", 3: "done"}
        assert sent[1:] == ["1 vocale non si riesce a trascrivere: nella web-app risulta non riuscito."]
        # il programma muore tre volte sullo stesso file: al quarto giro lo si salta
        conn.execute("UPDATE messages SET transcript_status = 'pending', transcript_attempts = 3 WHERE id = 1")
        conn.commit()
        assert W.run_pending(conn, cfg).failed == 1 and W.pending_count(conn) == 0
    finally:
        W.Transcriber = real


def test_round_goes_on():
    """Un errore in una parte del giro non ferma le altre, e ogni problema ha il suo avviso."""
    from argparse import Namespace

    from trascrittore import backup as B
    from trascrittore import web_settings as W

    conn = _voice_db("giro", [(1, "2025-05-01", "ciao Anna ci vediamo domani")])

    M, R, cfg, sent = _main(conn)

    def odd(cfg):
        raise RuntimeError("errore mai visto")
    R.make_client = odd
    cfg["publish"].update(ssh_host="server", ssh_user="utente")
    saved = (C.DB_PATH, W.fetch, B.run, P.publish)
    C.DB_PATH = Path(_tmp) / "giro.sqlite"
    W.fetch = lambda cfg: None

    def no_backup(*a):
        raise B.BackupError("Backup sul server non riuscito: prova")

    def no_publish(*a):
        raise P.PublishError("Caricamento sul server non riuscito: prova")
    B.run, P.publish = no_backup, no_publish
    try:
        for _ in range(3):                                       # tre giri: un avviso per problema, non uno in tutto
            assert M._run(Namespace(if_due=True, publish=False), cfg) == 1
        assert len(sent) == 3 and [w in m for w, m in zip(("errore mai visto", "Backup", "Caricamento"), sent)] == [True] * 3
        done = []
        B.run, P.publish = (lambda *a: done.append("backup")), (lambda *a: done.append("pubblicazione"))
        R.make_client = lambda cfg: _Claude(_echo)
        assert M._run(Namespace(if_due=True, publish=False), cfg) == 0
        assert done == ["backup", "pubblicazione"] and R.counts(conn)["done"] == 1
        assert not any(D.meta_get(conn, "notice:" + k) for k in M.ERRORS)       # se torna, si avvisa subito
    finally:
        C.DB_PATH, W.fetch, B.run, P.publish = saved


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
