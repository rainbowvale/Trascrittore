"""Pubblicazione sulla web-app.

Dall'archivio locale si ricava una copia «da lettura» (niente percorsi locali né dati
tecnici, con l'indice di ricerca full-text) e la si carica sul server via SSH,
sostituendo la precedente in modo atomico.
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import sqlite3
import subprocess
from pathlib import Path

from . import __version__
from . import config as C
from . import db as D

log = logging.getLogger("trascrittore.publish")

EXPORT_SCHEMA = """
CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE senders (key INTEGER PRIMARY KEY, name TEXT NOT NULL, n INTEGER NOT NULL);
CREATE TABLE messages (
  id         INTEGER PRIMARY KEY,
  ts         INTEGER NOT NULL,
  day        TEXT    NOT NULL,
  time       TEXT    NOT NULL,
  sender_key INTEGER,
  sender     TEXT,
  kind       TEXT    NOT NULL,
  text       TEXT,
  transcript TEXT,
  tstatus    TEXT,
  duration   REAL,
  reply_to   INTEGER,
  fwd        TEXT,
  edited     INTEGER NOT NULL DEFAULT 0,
  grouped_id INTEGER,
  extra      TEXT,
  review     TEXT,                -- trascrizione corretta da Claude (NULL se non cambia niente)
  marks      TEXT,                -- JSON: il testo a pezzi, con correzioni e dubbi
  rv         INTEGER NOT NULL DEFAULT 0   -- 1 se Claude ha riletto la trascrizione, anche senza correzioni
);
CREATE INDEX m_day ON messages(day, ts, id);
CREATE TABLE days (
  day        TEXT PRIMARY KEY,
  n          INTEGER NOT NULL,
  n_voice    INTEGER NOT NULL,
  voice_secs REAL    NOT NULL,
  n_pending  INTEGER NOT NULL
);
-- body: testo e trascrizione (corretta, se rivista); orig: la trascrizione di Whisper, se la
-- revisione l'ha cambiata (così si trovano anche le parole come le aveva scritte Whisper)
CREATE VIRTUAL TABLE fts USING fts5(body, orig, tokenize = 'unicode61 remove_diacritics 2');
"""


class PublishError(RuntimeError):
    pass


def build(conn: sqlite3.Connection, cfg: dict, out: Path = C.PUBLISH_PATH) -> dict:
    """Crea il file da pubblicare. Restituisce i totali."""
    chat_id = D.meta_get(conn, "chat_id")
    if chat_id is None:
        raise PublishError("Archivio vuoto: nessuna sincronizzazione completata.")
    chat_id = int(chat_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building")
    tmp.unlink(missing_ok=True)

    aliases = {str(k): str(v) for k, v in (cfg.get("aliases") or {}).items() if v}
    latest_names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM senders")}

    ex = sqlite3.connect(tmp)
    try:
        ex.executescript(EXPORT_SCHEMA)
        # mittenti: chiave = ordine di prima apparizione (decide il colore nella web-app)
        keymap: dict = {}
        rows = conn.execute(
            "SELECT sender_id, MAX(sender_name) AS any_name, COUNT(*) AS n, MIN(ts) AS first "
            "FROM messages WHERE chat_id = ? AND kind <> 'service' GROUP BY sender_id ORDER BY first",
            (chat_id,))
        for idx, r in enumerate(rows):
            sid = r["sender_id"]
            name = aliases.get(str(sid)) or latest_names.get(sid) or r["any_name"] or "?"
            keymap[sid] = (idx, name)
            ex.execute("INSERT INTO senders(key, name, n) VALUES (?, ?, ?)", (idx, name, r["n"]))

        batch = []
        insert = "INSERT INTO messages VALUES (" + ",".join("?" * 19) + ")"
        for r in conn.execute(
                "SELECT id, ts, day, time, sender_id, sender_name, kind, text, transcript, transcript_status, "
                "media_duration, reply_to, fwd_from, edit_date_utc, grouped_id, extra, "
                "review_status, review_text, review_marks "
                "FROM messages WHERE chat_id = ? ORDER BY ts, id", (chat_id,)):
            key, name = keymap.get(r["sender_id"], (None, None))
            if name is None:
                name = aliases.get(str(r["sender_id"])) or latest_names.get(r["sender_id"]) or r["sender_name"]
            reviewed = r["review_status"] == "done" and r["transcript_status"] == "done"
            batch.append((r["id"], r["ts"], r["day"], r["time"], key, name, r["kind"], r["text"] or None,
                          r["transcript"], r["transcript_status"], r["media_duration"], r["reply_to"],
                          r["fwd_from"], 1 if r["edit_date_utc"] else 0, r["grouped_id"], r["extra"],
                          r["review_text"] if reviewed else None, r["review_marks"] if reviewed else None,
                          1 if reviewed else 0))
            if len(batch) >= 2000:
                ex.executemany(insert, batch)
                batch.clear()
        if batch:
            ex.executemany(insert, batch)

        ex.execute(
            """INSERT INTO days (day, n, n_voice, voice_secs, n_pending)
               SELECT day, COUNT(*),
                      SUM(CASE WHEN kind IN ('voice', 'video_note') THEN 1 ELSE 0 END),
                      COALESCE(SUM(CASE WHEN kind IN ('voice', 'video_note') THEN duration END), 0),
                      SUM(CASE WHEN tstatus = 'pending' THEN 1 ELSE 0 END)
               FROM messages GROUP BY day""")
        ex.execute(
            """INSERT INTO fts(rowid, body, orig)
               SELECT id, trim(coalesce(text, '') || ' ' || coalesce(review, transcript, '')),
                      CASE WHEN review IS NOT NULL THEN transcript ELSE '' END
               FROM messages
               WHERE kind <> 'service' AND (coalesce(text, '') <> '' OR coalesce(transcript, '') <> '')""")

        totals = D.counts(conn)
        from . import review as R
        from . import web_settings as W
        rc = R.counts(conn)
        meta = {
            "chat_title": D.meta_get(conn, "chat_title") or cfg["telegram"].get("chat_title") or "",
            "start_date": cfg.get("start_date"),
            "timezone": cfg.get("timezone"),
            "daily_time": cfg.get("daily_time"),
            "last_sync_at": D.meta_get(conn, "last_sync_at"),
            "last_error": D.meta_get(conn, "last_error"),
            "last_error_at": D.meta_get(conn, "last_error_at"),
            "last_backup_at": D.meta_get(conn, "last_backup_at"),
            "backup_error": D.meta_get(conn, "backup_error"),
            "transcribe_error": D.meta_get(conn, "transcribe_error"),
            "quiet_days": D.meta_get(conn, "quiet_days"),
            "published_at": D.now_iso(),
            "worker_version": __version__,
            "model": cfg["transcription"].get("model"),
            "totals": json.dumps(totals, ensure_ascii=False),
            "review": json.dumps({**{k: rc[k] for k in ("transcribed", "done", "changed", "fixes", "doubts", "queued",
                                                         "failed")},
                                  "cost_usd": round(rc["cost_usd"] or 0, 4),
                                  "month_cost": R.month_costs(conn, cfg),
                                  "left_behind": R.left_behind(conn, W.remembered(conn, cfg))}),
            "review_error": D.meta_get(conn, "review_error"),
        }
        ex.executemany("INSERT INTO meta(k, v) VALUES (?, ?)", list(meta.items()))
        ex.commit()
        ex.execute("PRAGMA journal_mode = DELETE")
        ex.execute("VACUUM")
    finally:
        ex.close()
    os.replace(tmp, out)
    return totals


def _ssh_base(p: dict) -> list[str]:
    key = os.path.expanduser(p.get("ssh_key") or "")
    opts = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "LogLevel=ERROR"]
    if key:
        opts = ["-i", key, "-o", "IdentitiesOnly=yes"] + opts
    return opts


def upload(cfg: dict, path: Path = C.PUBLISH_PATH) -> None:
    p = cfg["publish"]
    missing = [k for k in ("ssh_host", "ssh_user", "remote_app_dir") if not p.get(k)]
    if missing:
        raise PublishError("Configurazione di pubblicazione incompleta: manca " + ", ".join(missing))
    target = f"{p['ssh_user']}@{p['ssh_host']}"
    remote_var = p["remote_app_dir"].rstrip("/") + "/var"
    opts = _ssh_base(p)
    try:
        subprocess.run(["scp", "-q", "-C", "-P", str(p.get("ssh_port") or 22), *opts, str(path),
                        f"{target}:{remote_var}/archivio.sqlite.new"],
                       check=True, timeout=900, capture_output=True, text=True)
        cmd = (f"cd {shlex.quote(remote_var)} && chmod 600 archivio.sqlite.new && "
               f"mv -f archivio.sqlite.new archivio.sqlite")
        subprocess.run(["ssh", "-p", str(p.get("ssh_port") or 22), *opts, target, cmd],
                       check=True, timeout=120, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip().splitlines()
        detail = [line for line in detail if "post-quantum" not in line.lower()]
        raise PublishError("Caricamento sul server non riuscito: " + (detail[-1] if detail else str(exc))) from exc
    except subprocess.TimeoutExpired as exc:
        raise PublishError("Caricamento sul server: tempo scaduto") from exc


def publish(conn: sqlite3.Connection, cfg: dict) -> dict:
    totals = build(conn, cfg)
    size_mb = C.PUBLISH_PATH.stat().st_size / 1e6
    if not cfg["publish"].get("enabled"):
        log.info("Pubblicazione disattivata (publish.enabled = false): file pronto in %s (%.1f MB)",
                 C.PUBLISH_PATH, size_mb)
        return totals
    upload(cfg)
    D.meta_set(conn, "last_publish_at", D.now_iso())
    conn.commit()
    log.info("Web-app aggiornata (%.1f MB: %d messaggi, %d vocali, %d in coda)",
             size_mb, totals["n"], totals["n_voice"], totals["t_pending"])
    return totals
