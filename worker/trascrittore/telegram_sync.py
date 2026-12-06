"""Lettura della chat da Telegram e download dei vocali.

Si usa l'API «utente» di Telegram (MTProto, tramite Telethon), come fa l'app Telegram
Desktop: è l'unico modo per leggere lo storico di una chat. Un bot vedrebbe solo i
messaggi arrivati dopo il suo ingresso nel gruppo.
"""
from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from telethon import TelegramClient, utils
from telethon.tl import types

from . import __version__
from . import config as C
from . import db as D

log = logging.getLogger("trascrittore.telegram")


class NotAuthorized(RuntimeError):
    """Sessione Telegram assente o scaduta: serve «trascrittore login»."""


class ChatNotFound(RuntimeError):
    """La chat configurata non è tra le conversazioni dell'account."""


@dataclass
class SyncStats:
    new: int = 0
    updated: int = 0
    downloaded: int = 0
    download_failed: int = 0
    chat_title: str = ""

    def __str__(self) -> str:
        return (f"{self.new} messaggi nuovi, {self.updated} aggiornati, "
                f"{self.downloaded} vocali scaricati"
                + (f", {self.download_failed} download non riusciti" if self.download_failed else ""))


# ── Client e chat ────────────────────────────────────────────────────────────

def make_client(cfg: dict) -> TelegramClient:
    tg = cfg["telegram"]
    if not tg.get("api_id") or not tg.get("api_hash"):
        raise NotAuthorized("Mancano api_id e api_hash di Telegram: esegui «./trascrittore login».")
    C.ensure_dirs()
    return TelegramClient(
        str(C.SESSION_PATH), int(tg["api_id"]), str(tg["api_hash"]),
        flood_sleep_threshold=3600,     # se Telegram chiede di rallentare, aspetta (fino a 1 ora)
        connection_retries=10, retry_delay=5, request_retries=8, auto_reconnect=True,
        device_model="Trascrittore", system_version="macOS", app_version=__version__,
        lang_code="it", system_lang_code="it-IT",
    )


def protect_session_file() -> None:
    for suffix in (".session", ".session-journal"):
        p = C.SESSION_PATH.with_name(C.SESSION_PATH.name + suffix)
        if p.exists():
            os.chmod(p, 0o600)


def norm_title(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    for ch in "’‘`´ʼ":
        s = s.replace(ch, "'")
    return re.sub(r"\s+", " ", s).strip().casefold()


async def list_dialogs(client: TelegramClient, limit: int | None = None) -> list:
    out = []
    async for d in client.iter_dialogs(limit=limit):
        out.append(d)
    return out


async def find_chat(client: TelegramClient, cfg: dict, *, choose=None):
    """Restituisce (entity, peer_id, titolo). `choose(candidati)` per la scelta interattiva."""
    tg = cfg["telegram"]
    want_id = int(tg["chat_id"]) if tg.get("chat_id") else None
    if want_id is not None:
        try:
            entity = await client.get_entity(want_id)
            return entity, utils.get_peer_id(entity), utils.get_display_name(entity)
        except (ValueError, TypeError):
            pass  # non ancora in cache in questa sessione: si cerca tra le conversazioni

    want = norm_title(tg.get("chat_title") or "")
    exact, partial = [], []
    async for d in client.iter_dialogs():
        if want_id is not None and d.id == want_id:
            return d.entity, d.id, d.name
        name = norm_title(d.name)
        if want and name == want:
            exact.append(d)
        elif want and want in name:
            partial.append(d)
    candidates = exact or partial
    if len(candidates) == 1:
        d = candidates[0]
        return d.entity, d.id, d.name
    if len(candidates) > 1 and choose is not None:
        d = choose(candidates)
        if d is not None:
            return d.entity, d.id, d.name
    if candidates:
        names = ", ".join(f"«{d.name}» (id {d.id})" for d in candidates)
        raise ChatNotFound(f"Più chat corrispondono a «{tg.get('chat_title')}»: {names}. "
                           "Indica quella giusta con «./trascrittore login».")
    raise ChatNotFound(f"Nessuna chat chiamata «{tg.get('chat_title')}» tra le conversazioni "
                       "dell'account. Controlla il nome con «./trascrittore chats».")


# ── Conversione dei messaggi ────────────────────────────────────────────────

def classify(msg) -> str:
    if getattr(msg, "action", None) is not None:
        return "service"
    # Un link con anteprima resta un messaggio di testo: Telethon esporrebbe la foto
    # dell'anteprima come msg.photo e lo scambieremmo per una foto inviata.
    if msg.media is None or isinstance(msg.media, types.MessageMediaWebPage):
        return "text"
    if msg.voice:
        return "voice"
    if msg.video_note:
        return "video_note"
    if msg.audio:
        return "audio"
    if msg.sticker:
        return "sticker"
    if msg.gif:
        return "gif"
    if msg.photo:
        return "photo"
    if msg.video:
        return "video"
    if msg.poll:
        return "poll"
    if msg.geo or msg.venue:
        return "location"
    if msg.contact:
        return "contact"
    if msg.dice:
        return "dice"
    if msg.document:
        return "document"
    return "other"


def fmt_duration(seconds) -> str:
    s = int(round(seconds or 0))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _plain(value) -> str:
    """Testi che nei layer recenti sono TextWithEntities e in quelli vecchi stringhe."""
    return getattr(value, "text", value) or ""


def sender_display(msg) -> str:
    sender = getattr(msg, "sender", None)
    if sender is not None:
        return utils.get_display_name(sender) or str(msg.sender_id)
    if getattr(msg, "post_author", None):
        return msg.post_author
    chat = getattr(msg, "chat", None)
    if chat is not None:
        return utils.get_display_name(chat)
    return str(msg.sender_id) if msg.sender_id else "?"


def forward_name(msg) -> str | None:
    fwd = getattr(msg, "forward", None)
    if fwd is None:
        return None
    if getattr(fwd, "from_name", None):
        return fwd.from_name
    for ent in (getattr(fwd, "sender", None), getattr(fwd, "chat", None)):
        if ent is not None:
            return utils.get_display_name(ent)
    return "sconosciuto"


def service_text(msg) -> str:
    a = msg.action
    who = [utils.get_display_name(e) for e in (getattr(msg, "action_entities", None) or []) if e is not None]
    names = ", ".join(who)
    if isinstance(a, types.MessageActionChatCreate):
        return f"ha creato il gruppo «{a.title}»"
    if isinstance(a, types.MessageActionChatEditTitle):
        return f"ha cambiato il nome del gruppo in «{a.title}»"
    if isinstance(a, types.MessageActionChatEditPhoto):
        return "ha cambiato la foto del gruppo"
    if isinstance(a, types.MessageActionChatDeletePhoto):
        return "ha tolto la foto del gruppo"
    if isinstance(a, types.MessageActionChatAddUser):
        if list(a.users) == [msg.sender_id]:
            return "è entrato nel gruppo"
        return f"ha aggiunto {names or 'qualcuno'}"
    if isinstance(a, types.MessageActionChatDeleteUser):
        return "è uscito dal gruppo" if a.user_id == msg.sender_id else f"ha rimosso {names or 'qualcuno'}"
    if isinstance(a, (types.MessageActionChatJoinedByLink, types.MessageActionChatJoinedByRequest)):
        return "è entrato nel gruppo con un link d'invito"
    if isinstance(a, types.MessageActionPinMessage):
        return "ha fissato un messaggio"
    if isinstance(a, types.MessageActionGroupCall):
        if a.duration:
            return f"chiamata di gruppo ({fmt_duration(a.duration)})"
        return "ha avviato una chiamata di gruppo"
    if isinstance(a, types.MessageActionGroupCallScheduled):
        return "ha programmato una chiamata di gruppo"
    if isinstance(a, types.MessageActionInviteToGroupCall):
        return f"ha invitato {names or 'qualcuno'} alla chiamata"
    if isinstance(a, types.MessageActionPhoneCall):
        tipo = "videochiamata" if getattr(a, "video", False) else "chiamata"
        if a.duration:
            return f"{tipo} ({fmt_duration(a.duration)})"
        if isinstance(a.reason, types.PhoneCallDiscardReasonMissed):
            return f"{tipo} persa"
        return f"{tipo} senza risposta"
    if isinstance(a, (types.MessageActionChatMigrateTo, types.MessageActionChannelMigrateFrom)):
        return "il gruppo è diventato un supergruppo"
    if isinstance(a, types.MessageActionHistoryClear):
        return "ha cancellato la cronologia"
    if isinstance(a, types.MessageActionSetChatTheme):
        return "ha cambiato il tema della chat"
    if isinstance(a, types.MessageActionSetMessagesTTL):
        return "ha cambiato l'impostazione dei messaggi a tempo"
    if isinstance(a, types.MessageActionScreenshotTaken):
        return "ha fatto uno screenshot"
    return "azione: " + type(a).__name__.replace("MessageAction", "")


def media_extra(msg, kind: str) -> dict:
    f = msg.file
    if kind == "sticker":
        return {"emoji": getattr(f, "emoji", None) or ""} if f else {}
    if kind in ("document", "audio", "video") and f is not None:
        extra = {"name": f.name or ""}
        if kind == "audio":
            extra["title"] = " — ".join(x for x in (getattr(f, "performer", None), getattr(f, "title", None)) if x)
        return {k: v for k, v in extra.items() if v}
    if kind == "poll":
        poll = msg.poll.poll
        return {"question": _plain(poll.question), "options": [_plain(a.text) for a in poll.answers]}
    if kind == "location":
        if msg.venue:
            g = msg.venue.geo
            return {"title": msg.venue.title, "address": msg.venue.address,
                    "lat": getattr(g, "lat", None), "lon": getattr(g, "long", None)}
        return {"lat": getattr(msg.geo, "lat", None), "lon": getattr(msg.geo, "long", None)}
    if kind == "contact":
        c = msg.contact      # niente numero di telefono: non serve e finirebbe sul web
        return {"name": " ".join(x for x in (c.first_name, c.last_name) if x)}
    if kind == "dice":
        return {"emoji": msg.dice.emoticon, "value": msg.dice.value}
    if kind == "other":
        return {"type": type(msg.media).__name__.replace("MessageMedia", "")}
    return {}


def media_extension(kind: str, msg) -> str:
    if kind == "voice":
        return ".ogg"
    if kind == "video_note":
        return ".mp4"
    ext = (msg.file.ext if msg.file else "") or ""
    return ext if ext.startswith(".") else ".bin"


def message_record(msg, chat_id: int, tz: ZoneInfo, kinds: set[str]) -> dict:
    kind = classify(msg)
    local = msg.date.astimezone(tz)
    if kind == "service":
        text = service_text(msg)
        extra = {}
    else:
        text = msg.message or ""
        extra = media_extra(msg, kind)
    f = msg.file if kind not in ("text", "service") else None
    wanted = kind in kinds
    return {
        "chat_id": chat_id,
        "id": msg.id,
        "date_utc": msg.date.astimezone(timezone.utc).isoformat(timespec="seconds"),
        "ts": int(msg.date.timestamp()),
        "day": local.strftime("%Y-%m-%d"),
        "time": local.strftime("%H:%M:%S"),
        "sender_id": msg.sender_id,
        "sender_name": sender_display(msg),
        "kind": kind,
        "text": text,
        "media_duration": getattr(f, "duration", None) if f else None,
        "media_size": getattr(f, "size", None) if f else None,
        "media_mime": getattr(f, "mime_type", None) if f else None,
        "media_status": "pending" if wanted else None,
        "transcript_status": "pending" if wanted else None,
        "reply_to": msg.reply_to_msg_id,
        "fwd_from": forward_name(msg),
        "edit_date_utc": msg.edit_date.astimezone(timezone.utc).isoformat(timespec="seconds")
        if msg.edit_date else None,
        "grouped_id": msg.grouped_id,
        "extra": json.dumps(extra, ensure_ascii=False) if extra else None,
        "fetched_at": D.now_iso(),
    }


def start_datetime(cfg: dict) -> datetime:
    tz = ZoneInfo(cfg["timezone"])
    d = date.fromisoformat(cfg["start_date"])
    return datetime.combine(d, time(0, 0), tzinfo=tz).astimezone(timezone.utc)


# ── Sincronizzazione ────────────────────────────────────────────────────────

class Syncer:
    def __init__(self, client: TelegramClient, conn, cfg: dict, chat_id: int):
        self.client = client
        self.conn = conn
        self.cfg = cfg
        self.chat_id = chat_id
        self.tz = ZoneInfo(cfg["timezone"])
        self.kinds = set(cfg["transcription"].get("kinds") or [])
        self.max_attempts = int(cfg["transcription"].get("max_attempts") or 3)
        self.stats = SyncStats()
        self._seen_senders: set[int] = set()

    def _remember_sender(self, msg) -> None:
        sender = getattr(msg, "sender", None)
        if not msg.sender_id or msg.sender_id in self._seen_senders or sender is None:
            return
        self._seen_senders.add(msg.sender_id)
        D.upsert_sender(self.conn, msg.sender_id, utils.get_display_name(sender) or str(msg.sender_id),
                        getattr(sender, "username", None))

    async def store(self, msg, *, rescan: bool = False) -> None:
        if isinstance(msg, types.MessageEmpty):
            return
        rec = message_record(msg, self.chat_id, self.tz, self.kinds)
        old = D.message_row(self.conn, self.chat_id, msg.id)
        D.upsert_message(self.conn, rec)
        self._remember_sender(msg)
        if old is None:
            self.stats.new += 1
        elif rescan and (old["text"] or "") != (rec["text"] or ""):
            self.stats.updated += 1
            log.info("Messaggio %s del %s modificato: testo aggiornato", msg.id, rec["day"])
        row = D.message_row(self.conn, self.chat_id, msg.id)
        if rec["kind"] in self.kinds and row["media_status"] == "pending":
            await self.download(msg, row)

    async def download(self, msg, row) -> None:
        kind = row["kind"]
        local = msg.date.astimezone(self.tz)
        rel = Path("media") / local.strftime("%Y") / local.strftime("%m") / f"{msg.id}{media_extension(kind, msg)}"
        dest = C.DATA_DIR / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        part = dest.with_name(dest.name + ".part")
        try:
            path = await self.client.download_media(msg, file=str(part))
            if not path or not part.exists() or part.stat().st_size == 0:
                raise RuntimeError("il download non ha prodotto un file")
            os.replace(part, dest)
            self.conn.execute(
                "UPDATE messages SET media_path = ?, media_status = 'downloaded', media_error = NULL "
                "WHERE chat_id = ? AND id = ?", (str(rel), self.chat_id, msg.id))
            self.stats.downloaded += 1
        except Exception as exc:  # noqa: BLE001 — un vocale non deve fermare tutto
            part.unlink(missing_ok=True)
            attempts = (row["media_attempts"] or 0) + 1
            final = attempts >= self.max_attempts
            self.conn.execute(
                "UPDATE messages SET media_attempts = ?, media_error = ?, media_status = ?, "
                "transcript_status = CASE WHEN ? THEN 'failed' ELSE transcript_status END, "
                "transcript_error = CASE WHEN ? THEN 'vocale non scaricabile' ELSE transcript_error END "
                "WHERE chat_id = ? AND id = ?",
                (attempts, str(exc)[:500], "failed" if final else "pending", final, final,
                 self.chat_id, msg.id))
            self.stats.download_failed += 1
            log.warning("Download del messaggio %s non riuscito (tentativo %d): %s", msg.id, attempts, exc)
        self.conn.commit()

    async def fetch_new(self, entity, *, since: datetime | None = None) -> None:
        last_id = self.conn.execute(
            "SELECT MAX(id) FROM messages WHERE chat_id = ?", (self.chat_id,)).fetchone()[0]
        if since is not None:
            it = self.client.iter_messages(entity, reverse=True, offset_date=since)
            log.info("Lettura dei messaggi dal %s", since.astimezone(self.tz).strftime("%d/%m/%Y"))
        elif last_id:
            it = self.client.iter_messages(entity, reverse=True, min_id=last_id)
            log.info("Lettura dei messaggi successivi al n. %s", last_id)
        else:
            start = start_datetime(self.cfg)
            it = self.client.iter_messages(entity, reverse=True, offset_date=start)
            log.info("Primo avvio: lettura di tutta la chat dal %s", start.astimezone(self.tz).strftime("%d/%m/%Y"))
        n = 0
        async for msg in it:
            await self.store(msg)
            n += 1
            if n % 250 == 0:
                self.conn.commit()
                log.info("… %d messaggi letti (arrivato al %s)", n, msg.date.astimezone(self.tz).strftime("%d/%m/%Y"))
        self.conn.commit()

    async def rescan_recent(self, entity) -> None:
        days = int(self.cfg.get("rescan_days") or 0)
        if days <= 0:
            return
        since = max(datetime.now(timezone.utc) - timedelta(days=days), start_datetime(self.cfg))
        async for msg in self.client.iter_messages(entity, reverse=True, offset_date=since):
            await self.store(msg, rescan=True)
        self.conn.commit()

    async def retry_downloads(self, entity) -> None:
        rows = self.conn.execute(
            "SELECT id FROM messages WHERE chat_id = ? AND media_status = 'pending' ORDER BY id",
            (self.chat_id,)).fetchall()
        ids = [r["id"] for r in rows]
        for i in range(0, len(ids), 100):
            batch = ids[i:i + 100]
            msgs = await self.client.get_messages(entity, ids=batch)
            for msg_id, msg in zip(batch, msgs):
                row = D.message_row(self.conn, self.chat_id, msg_id)
                if msg is None or isinstance(msg, types.MessageEmpty):
                    self.conn.execute(
                        "UPDATE messages SET media_status = 'failed', media_error = 'messaggio non più disponibile', "
                        "transcript_status = 'failed', transcript_error = 'vocale cancellato su Telegram' "
                        "WHERE chat_id = ? AND id = ?", (self.chat_id, msg_id))
                    self.conn.commit()
                    continue
                await self.download(msg, row)


async def sync(conn, cfg: dict, *, since: datetime | None = None) -> SyncStats:
    client = make_client(cfg)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise NotAuthorized("La sessione Telegram non è valida (scaduta o chiusa da un altro "
                                "dispositivo): esegui di nuovo «./trascrittore login».")
        entity, chat_id, title = await find_chat(client, cfg)
        syncer = Syncer(client, conn, cfg, chat_id)
        syncer.stats.chat_title = title
        D.meta_set(conn, "chat_id", str(chat_id))
        D.meta_set(conn, "chat_title", title)
        conn.commit()
        await syncer.fetch_new(entity, since=since)
        await syncer.rescan_recent(entity)
        await syncer.retry_downloads(entity)
        D.meta_set(conn, "last_sync_at", D.now_iso())
        conn.commit()
        return syncer.stats
    finally:
        protect_session_file()
        await client.disconnect()
