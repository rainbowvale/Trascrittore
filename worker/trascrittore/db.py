"""Archivio locale (SQLite): tutti i messaggi, i vocali scaricati e le trascrizioni."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = "1"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);

CREATE TABLE IF NOT EXISTS senders (
  id         INTEGER PRIMARY KEY,
  name       TEXT NOT NULL,
  username   TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  chat_id             INTEGER NOT NULL,
  id                  INTEGER NOT NULL,          -- id del messaggio in Telegram
  date_utc            TEXT    NOT NULL,
  ts                  INTEGER NOT NULL,          -- unix time
  day                 TEXT    NOT NULL,          -- YYYY-MM-DD, ora locale
  time                TEXT    NOT NULL,          -- HH:MM:SS, ora locale
  sender_id           INTEGER,
  sender_name         TEXT,
  kind                TEXT    NOT NULL,          -- text, voice, video_note, photo, ...
  text                TEXT,                      -- testo o didascalia
  media_duration      REAL,
  media_size          INTEGER,
  media_mime          TEXT,
  media_path          TEXT,                      -- relativo a data/
  media_status        TEXT,                      -- pending | downloaded | failed
  media_attempts      INTEGER NOT NULL DEFAULT 0,
  media_error         TEXT,
  transcript          TEXT,
  transcript_status   TEXT,                      -- pending | done | empty | failed
  transcript_model    TEXT,
  transcript_lang     TEXT,
  transcript_segments TEXT,                      -- JSON [{start, end, text}]
  transcript_attempts INTEGER NOT NULL DEFAULT 0,
  transcript_error    TEXT,
  transcribed_at      TEXT,
  reply_to            INTEGER,
  fwd_from            TEXT,
  edit_date_utc       TEXT,
  grouped_id          INTEGER,
  extra               TEXT,                      -- JSON: sondaggio, nome file, posizione, ...
  fetched_at          TEXT NOT NULL,
  updated_at          TEXT,
  PRIMARY KEY (chat_id, id)
);
CREATE INDEX IF NOT EXISTS idx_msg_day   ON messages(chat_id, day);
CREATE INDEX IF NOT EXISTS idx_msg_media ON messages(media_status);
CREATE INDEX IF NOT EXISTS idx_msg_tr    ON messages(transcript_status);
"""

UPSERT = """
INSERT INTO messages (chat_id, id, date_utc, ts, day, time, sender_id, sender_name, kind, text,
  media_duration, media_size, media_mime, media_status, transcript_status, reply_to, fwd_from,
  edit_date_utc, grouped_id, extra, fetched_at)
VALUES (:chat_id, :id, :date_utc, :ts, :day, :time, :sender_id, :sender_name, :kind, :text,
  :media_duration, :media_size, :media_mime, :media_status, :transcript_status, :reply_to, :fwd_from,
  :edit_date_utc, :grouped_id, :extra, :fetched_at)
ON CONFLICT(chat_id, id) DO UPDATE SET
  sender_name    = excluded.sender_name,
  text           = excluded.text,
  reply_to       = excluded.reply_to,
  fwd_from       = excluded.fwd_from,
  edit_date_utc  = excluded.edit_date_utc,
  grouped_id     = excluded.grouped_id,
  extra          = excluded.extra,
  media_duration = COALESCE(excluded.media_duration, messages.media_duration),
  media_size     = COALESCE(excluded.media_size, messages.media_size),
  media_mime     = COALESCE(excluded.media_mime, messages.media_mime),
  updated_at     = excluded.fetched_at
"""

TRANSCRIBABLE = ("voice", "video_note", "audio", "video")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES ('schema_version', ?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


def meta_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else default


def meta_set(conn: sqlite3.Connection, key: str, value: str | None) -> None:
    conn.execute(
        "INSERT INTO meta(k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        (key, value),
    )


def message_row(conn: sqlite3.Connection, chat_id: int, msg_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM messages WHERE chat_id = ? AND id = ?", (chat_id, msg_id)
    ).fetchone()


def upsert_message(conn: sqlite3.Connection, rec: dict) -> None:
    conn.execute(UPSERT, rec)


def upsert_sender(conn: sqlite3.Connection, sender_id: int, name: str, username: str | None) -> None:
    conn.execute(
        """INSERT INTO senders(id, name, username, updated_at) VALUES (?, ?, ?, ?)
           ON CONFLICT(id) DO UPDATE SET name = excluded.name, username = excluded.username,
             updated_at = excluded.updated_at""",
        (sender_id, name, username, now_iso()),
    )


def counts(conn: sqlite3.Connection) -> dict:
    """Totali per il riepilogo (comando status e meta pubblicati)."""
    q = conn.execute(
        """SELECT COUNT(*)                                                         AS n,
                  SUM(CASE WHEN kind IN ('voice', 'video_note') THEN 1 ELSE 0 END) AS n_voice,
                  COALESCE(SUM(CASE WHEN kind IN ('voice', 'video_note')
                                    THEN media_duration END), 0)                   AS voice_secs,
                  SUM(CASE WHEN transcript_status = 'done' THEN 1 ELSE 0 END)      AS t_done,
                  SUM(CASE WHEN transcript_status = 'empty' THEN 1 ELSE 0 END)     AS t_empty,
                  SUM(CASE WHEN transcript_status = 'pending' THEN 1 ELSE 0 END)   AS t_pending,
                  SUM(CASE WHEN transcript_status = 'failed' THEN 1 ELSE 0 END)    AS t_failed,
                  SUM(CASE WHEN media_status = 'pending' THEN 1 ELSE 0 END)        AS m_pending,
                  MIN(day) AS first_day, MAX(day) AS last_day
           FROM messages"""
    ).fetchone()
    return {k: (q[k] if q[k] is not None else 0) for k in q.keys()}
