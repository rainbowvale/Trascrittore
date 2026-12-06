"""Revisione delle trascrizioni con Claude (API di Anthropic).

Whisper a volte capisce male nomi, luoghi e parole. Claude rilegge ogni giornata della chat
(messaggi scritti e vocali, con le informazioni sul gruppo) e indica soltanto le parole da
correggere e i pezzi che non si capiscono: non riscrive le frasi. La trascrizione di Whisper
resta com'è; il testo corretto si salva a parte insieme all'elenco delle modifiche, così la
web-app evidenzia le correzioni e può mostrare l'originale.

Le richieste vanno all'API delle elaborazioni in blocco (Message Batches): costa la metà e i
risultati arrivano di solito in pochi minuti (al massimo in 24 ore). Il giro successivo li
raccoglie. Si rivedono solo i giorni già finiti; all'API va solo testo, mai l'audio.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db as D

log = logging.getLogger("trascrittore.review")

ID_PREFIX = "giorno-"           # custom_id di ogni richiesta: giorno-AAAA-MM-GG
MAX_TOKENS = 32000              # comprende il ragionamento di Claude; nel lotto non ci sono timeout
PREV_LINES = 12                 # ultimi messaggi prima della giornata, come contesto
PREV_CHARS = 500                # di quelle righe se ne manda al massimo tanto ciascuna

# Dollari per milione di token, listino Anthropic (novembre 2026): input, output, lettura dalla
# cache. Le elaborazioni in blocco costano la metà. Serve solo a stimare e a tenere il conto.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.00, 40.00, 0.20),
}
BATCH_DISCOUNT = 0.5
DEFAULT_TOKENS_PER_CHAR = 1 / 2.8     # finché non c'è un lotto già fatto da cui misurarlo
DEFAULT_OUTPUT_PER_NOTE = 300         # token di risposta (ragionamento compreso) per vocale

SYSTEM = """\
Rivedi le trascrizioni automatiche dei messaggi vocali di una chat di gruppo su Telegram, in \
italiano. Le ha fatte Whisper, un riconoscimento vocale che ogni tanto capisce male le parole. Il \
tuo compito è trovare quegli errori e dire come vanno scritte le parole giuste: chi legge vuole il \
testo di quello che è stato detto davvero, non un testo più bello.
{context}
Ricevi una giornata della chat in ordine di tempo, con i messaggi numerati tra parentesi quadre: \
messaggi scritti, trascrizioni dei vocali e, in cima, le ultime righe dei giorni prima. Rivedi solo \
i vocali segnati «DA RIVEDERE»; tutto il resto serve come contesto.

Correggi solo quando dal contesto è chiaro che cosa è stato detto: la frase, il resto del vocale, \
gli altri messaggi, le persone del gruppo, fatti, luoghi e nomi noti. Errori tipici di Whisper:
- nomi di persone, luoghi, locali, marche, giochi, film o squadre storpiati;
- parole che non esistono, o che nella frase non hanno senso, al posto di parole dal suono simile;
- parole spezzate in due o fuse insieme, articoli e preposizioni attaccati alla parola sbagliata.

Lascia com'è:
- il modo di parlare: italiano parlato e informale, dialetti e cadenze regionali, troncamenti, \
soprannomi, parolacce, parole straniere, errori di grammatica di chi parla, ripetizioni, frasi \
lasciate a metà;
- la punteggiatura e le maiuscole, a meno che non facciano parte di una parola da correggere;
- le parole rare, gergali o scherzose ma possibili.
Nel dubbio non correggere.

Se un pezzo non ha senso e non riesci a capire che cosa è stato detto, non inventare: mettilo tra \
i dubbi con una nota breve («non si capisce», oppure «forse “…”» se hai un'ipotesi ragionevole).

Come scrivere la risposta:
- correzioni: «n» è il numero del vocale; «originale» è il pezzo da sostituire, copiato esattamente \
dal testo del vocale (stesse lettere, maiuscole, apostrofi e punteggiatura), fatto di parole intere \
e il più corto possibile; «corretto» è come va scritto; «motivo» spiega il perché a chi legge, in \
poche parole (al massimo 12). La correzione vale per tutte le volte che quel pezzo compare nello \
stesso vocale: se deve valere per una volta sola, includi le parole vicine che la distinguono.
- dubbi: «n», «testo» (copiato esattamente come sopra) e «nota».
Molti vocali non hanno errori: per quelli non scrivere niente. Se non trovi niente, rispondi con due \
liste vuote.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "correzioni": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "originale": {"type": "string"},
                           "corretto": {"type": "string"}, "motivo": {"type": "string"}},
            "required": ["n", "originale", "corretto", "motivo"],
            "additionalProperties": False}},
        "dubbi": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "testo": {"type": "string"}, "nota": {"type": "string"}},
            "required": ["n", "testo", "nota"],
            "additionalProperties": False}},
    },
    "required": ["correzioni", "dubbi"],
    "additionalProperties": False,
}

LABELS = {"voice": "vocale", "video_note": "videomessaggio", "audio": "audio", "photo": "foto",
          "video": "video", "gif": "GIF", "document": "file", "sticker": "sticker", "poll": "sondaggio",
          "location": "posizione", "contact": "contatto", "dice": "dado", "other": "contenuto"}
GIORNI = ("lunedì", "martedì", "mercoledì", "giovedì", "venerdì", "sabato", "domenica")
MESI = ("", "gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto",
        "settembre", "ottobre", "novembre", "dicembre")

NOT_CONNECTED = ("Claude non è collegato a questo Mac: accedi con «ant auth login» oppure salva una "
                 "chiave con «./trascrittore review --key» (vedi il README, «Revisione con Claude»).")

COLUMNS = ("id, ts, day, time, sender_id, sender_name, kind, text, transcript, transcript_status, "
           "review_status, review_text")


class ReviewError(RuntimeError):
    pass


# ── Accesso all'API ─────────────────────────────────────────────────────────

def _sdk():
    try:
        import anthropic
    except ImportError as exc:
        raise ReviewError("Manca la libreria di Anthropic: rilancia scripts/setup.sh") from exc
    return anthropic


def make_client(cfg: dict):
    """Client dell'API: la chiave in config.local.json se c'è, se no l'accesso di «ant auth login»."""
    sdk = _sdk()
    key = (cfg["review"].get("api_key") or "").strip()
    return sdk.Anthropic(api_key=key) if key else sdk.Anthropic()


def _api_error(exc: Exception) -> ReviewError:
    sdk = _sdk()
    text = str(exc)
    if isinstance(exc, TypeError):            # nessuna credenziale trovata
        return ReviewError(NOT_CONNECTED if "authentication" in text.lower() else f"Revisione non riuscita: {exc}")
    if isinstance(exc, sdk.AuthenticationError):
        return ReviewError("Accesso a Claude scaduto o non valido: rifai «ant auth login» oppure salva una "
                           "chiave nuova con «./trascrittore review --key».")
    if isinstance(exc, sdk.APIStatusError) and "credit balance" in text.lower():
        return ReviewError("Credito esaurito nella console di Anthropic: si ricarica da platform.claude.com, "
                           "alla voce Billing.")
    if isinstance(exc, sdk.PermissionDeniedError):
        return ReviewError(f"Claude ha rifiutato l'accesso: {exc.message}")
    if isinstance(exc, sdk.RateLimitError):
        return ReviewError("Claude ha troppe richieste in questo momento: si riprova al prossimo giro.")
    if isinstance(exc, sdk.APIConnectionError):
        return ReviewError("Claude non è raggiungibile (rete assente?): si riprova al prossimo giro.")
    if isinstance(exc, sdk.APIStatusError):
        return ReviewError(f"Errore dell'API di Claude ({exc.status_code}): {exc.message}")
    return ReviewError(f"Revisione non riuscita: {exc}")


def check_access(cfg: dict, client=None) -> str:
    """Verifica gratuita: l'accesso funziona e il modello esiste. Restituisce il nome del modello."""
    sdk = _sdk()
    client = client or make_client(cfg)
    try:
        info = client.models.retrieve(cfg["review"]["model"])
    except sdk.NotFoundError as exc:
        raise ReviewError(f"Il modello «{cfg['review']['model']}» non esiste o non è disponibile "
                          "per questo account.") from exc
    except (TypeError, sdk.APIError) as exc:
        raise _api_error(exc) from exc
    return getattr(info, "display_name", None) or cfg["review"]["model"]


# ── Costi ───────────────────────────────────────────────────────────────────

def cost_usd(model: str, usage: dict, batch: bool = True) -> float | None:
    price = PRICES.get(model)
    if not price:
        return None
    p_in, p_out, p_read = price
    c = (usage.get("in", 0) * p_in + usage.get("cache_w", 0) * p_in * 1.25
         + usage.get("cache_r", 0) * p_read + usage.get("out", 0) * p_out) / 1e6
    return c * (BATCH_DISCOUNT if batch else 1.0)


def _add_usage(acc: dict, u) -> None:
    acc["in"] += int(getattr(u, "input_tokens", 0) or 0)
    acc["out"] += int(getattr(u, "output_tokens", 0) or 0)
    acc["cache_w"] += int(getattr(u, "cache_creation_input_tokens", 0) or 0)
    acc["cache_r"] += int(getattr(u, "cache_read_input_tokens", 0) or 0)


# ── Che cosa rivedere e come chiederlo ──────────────────────────────────────

def configured(cfg: dict) -> bool:
    """Il giro automatico manda in revisione i giorni nuovi."""
    return bool(cfg["review"].get("enabled"))


def _chat_id(conn) -> int:
    v = D.meta_get(conn, "chat_id")
    if v is None:
        raise ReviewError("Archivio vuoto: nessun aggiornamento da Telegram completato.")
    return int(v)


def _today(cfg: dict) -> str:
    return datetime.now(ZoneInfo(cfg["timezone"])).date().isoformat()


def pending_days(conn, cfg: dict, first: str | None = None, last: str | None = None) -> list[str]:
    """Giorni già finiti con vocali trascritti e non ancora rivisti."""
    q = ("SELECT DISTINCT day FROM messages WHERE chat_id = ? AND transcript_status = 'done' "
         "AND review_status IS NULL AND day < ?")
    args: list = [_chat_id(conn), _today(cfg)]
    if first:
        q += " AND day >= ?"
        args.append(first)
    if last:
        q += " AND day <= ?"
        args.append(last)
    return [r[0] for r in conn.execute(q + " ORDER BY day", args)]


def day_label(day: str) -> str:
    d = date.fromisoformat(day)
    return f"{GIORNI[d.weekday()]} {d.day} {MESI[d.month]} {d.year}"


def system_prompt(cfg: dict) -> str:
    ctx = (cfg["review"].get("context") or cfg["transcription"].get("initial_prompt") or "").strip()
    return SYSTEM.format(context=f"\nInformazioni sul gruppo: {ctx}\n" if ctx else "")


def _names(conn, cfg: dict) -> dict:
    """Nomi come nella web-app: alias di config.local.json, poi il nome più recente su Telegram."""
    aliases = {str(k): str(v) for k, v in (cfg.get("aliases") or {}).items() if v}
    latest = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM senders")}
    return {"aliases": aliases, "latest": latest}


def _name(names: dict, r) -> str:
    return names["aliases"].get(str(r["sender_id"])) or names["latest"].get(r["sender_id"]) \
        or r["sender_name"] or "?"


def _line(r, who: str, num: int | None, target: bool, limit: int | None = None) -> str | None:
    kind = r["kind"]
    if kind == "service":
        return None
    when = r["time"][:5] if num is not None else f"{r['day'][8:10]}/{r['day'][5:7]} {r['time'][:5]}"
    head = (f"[{num}] " if num is not None else "- ") + f"{when} {who}"
    text = (r["text"] or "").strip()
    if kind == "text":
        body, label = text, ""
    else:
        label = LABELS.get(kind, "contenuto")
        parts = []
        if r["transcript_status"] == "done":
            parts.append((r["review_text"] or r["transcript"] or "").strip())
        elif kind in ("voice", "video_note"):
            label += " non trascritto"
        parts.append(text)
        body = " ".join(p for p in parts if p)
    if limit and len(body) > limit:
        body = body[:limit].rstrip() + "…"
    if target:
        return f"{head} — {label} DA RIVEDERE:\n{body}"
    if not label:
        return f"{head}: {body}" if body else None
    return f"{head} — {label}" + (f": {body}" if body else "")


def day_prompt(conn, chat_id: int, day: str, targets: set, names: dict) -> tuple[str, dict]:
    """Testo della giornata per Claude e numeri dei vocali da rivedere ({"3": id messaggio})."""
    prev = conn.execute(f"SELECT {COLUMNS} FROM messages WHERE chat_id = ? AND day < ? AND kind <> 'service' "
                        "ORDER BY ts DESC, id DESC LIMIT ?", (chat_id, day, PREV_LINES)).fetchall()[::-1]
    rows = conn.execute(f"SELECT {COLUMNS} FROM messages WHERE chat_id = ? AND day = ? ORDER BY ts, id",
                        (chat_id, day)).fetchall()
    lines = [f"Giornata: {day_label(day)}."]
    prev_lines = [x for x in (_line(r, _name(names, r), None, False, PREV_CHARS) for r in prev) if x]
    if prev_lines:
        lines += ["", "Ultimi messaggi prima di questa giornata (solo contesto):", *prev_lines]
    lines += ["", "Messaggi della giornata:"]
    nmap: dict = {}
    num = 0
    for r in rows:
        target = r["id"] in targets
        line = _line(r, _name(names, r), num + 1, target)
        if line is None:
            continue
        num += 1
        if target:
            nmap[str(num)] = r["id"]
        lines.append(line)
    return "\n".join(lines), nmap


def request_params(cfg: dict, system: str, prompt: str, model: str | None = None) -> dict:
    rc = cfg["review"]
    return {
        "model": model or rc["model"],
        "max_tokens": MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": prompt}],
        "output_config": {"effort": rc.get("effort") or "medium",
                          "format": {"type": "json_schema", "schema": SCHEMA}},
    }


def build_requests(conn, cfg: dict, days: list[str], model: str | None = None) -> list[dict]:
    """Una richiesta per giorno, con i vocali di quel giorno ancora da rivedere."""
    chat_id = _chat_id(conn)
    names = _names(conn, cfg)
    system = system_prompt(cfg)
    out = []
    for day in days:
        ids = {r[0] for r in conn.execute(
            "SELECT id FROM messages WHERE chat_id = ? AND day = ? AND transcript_status = 'done' "
            "AND review_status IS NULL", (chat_id, day))}
        if not ids:
            continue
        prompt, nmap = day_prompt(conn, chat_id, day, ids, names)
        if nmap:
            out.append({"custom_id": ID_PREFIX + day, "params": request_params(cfg, system, prompt, model),
                        "targets": nmap, "chars": len(system) + len(prompt)})
    return out


def estimate(conn, cfg: dict, days: list[str], model: str | None = None) -> dict:
    """Quanto costerebbe rivedere questi giorni. Dopo il primo lotto usa i consumi veri."""
    reqs = build_requests(conn, cfg, days, model)
    model = model or cfg["review"]["model"]
    chars = sum(r["chars"] for r in reqs)
    notes = sum(len(r["targets"]) for r in reqs)
    tpc, opn, measured = _ratios(conn, model)
    t_in, t_out = int(chars * tpc), int(notes * opn)
    return {"days": len(reqs), "notes": notes, "input_tokens": t_in, "output_tokens": t_out, "model": model,
            "cost": cost_usd(model, {"in": t_in, "out": t_out}), "measured": measured}


def _ratios(conn, model: str) -> tuple[float, float, bool]:
    """Token per carattere in entrata e token di risposta per vocale: misurati sui lotti già fatti
    con quel modello, altrimenti valori di massima."""
    h = conn.execute("SELECT SUM(chars), SUM(input_tokens), SUM(notes), SUM(output_tokens) FROM review_batches "
                     "WHERE ended_at IS NOT NULL AND model = ? AND input_tokens > 0", (model,)).fetchone()
    if h and h[0] and h[1] and h[2]:
        return h[1] / h[0], h[3] / h[2], True
    return DEFAULT_TOKENS_PER_CHAR, DEFAULT_OUTPUT_PER_NOTE, False


def month_costs(conn, cfg: dict) -> dict:
    """Quanto costerebbe al mese la revisione automatica con ciascun modello: stima sui vocali
    degli ultimi 30 giorni chiusi, rivisti o no (per la pagina Impostazioni)."""
    try:
        chat_id = _chat_id(conn)
    except ReviewError:
        return {}
    today = _today(cfg)
    first = (date.fromisoformat(today) - timedelta(days=30)).isoformat()
    names = _names(conn, cfg)
    system = system_prompt(cfg)
    chars = notes = 0
    days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM messages WHERE chat_id = ? AND day >= ? AND day < ? "
                                       "AND transcript_status = 'done'", (chat_id, first, today))]
    for day in days:
        ids = {r[0] for r in conn.execute("SELECT id FROM messages WHERE chat_id = ? AND day = ? "
                                          "AND transcript_status = 'done'", (chat_id, day))}
        prompt, nmap = day_prompt(conn, chat_id, day, ids, names)
        chars += len(system) + len(prompt)
        notes += len(nmap)
    out = {}
    for model in PRICES:
        tpc, opn, _ = _ratios(conn, model)
        out[model] = round(cost_usd(model, {"in": int(chars * tpc), "out": int(notes * opn)}) or 0, 2)
    return out


# ── Invio e raccolta ────────────────────────────────────────────────────────

def in_flight(conn):
    return conn.execute("SELECT * FROM review_batches WHERE ended_at IS NULL ORDER BY created_at LIMIT 1").fetchone()


def submit(conn, cfg: dict, days: list[str], *, client=None, model: str | None = None) -> dict | None:
    """Manda i giorni a Claude in un unico lotto. None se non c'è niente da rivedere."""
    if in_flight(conn) is not None:
        raise ReviewError("C'è già una revisione in corso: i risultati si raccolgono al prossimo giro "
                          "(o subito con «./trascrittore review --wait»).")
    reqs = build_requests(conn, cfg, days, model)
    if not reqs:
        return None
    sdk = _sdk()
    client = client or make_client(cfg)
    model = reqs[0]["params"]["model"]
    try:
        batch = client.messages.batches.create(
            requests=[{"custom_id": r["custom_id"], "params": r["params"]} for r in reqs])
    except (TypeError, sdk.APIError) as exc:
        raise _api_error(exc) from exc
    chat_id = _chat_id(conn)
    notes = sum(len(r["targets"]) for r in reqs)
    chars = sum(r["chars"] for r in reqs)
    conn.execute("INSERT INTO review_batches (id, model, created_at, days, notes, chars, targets) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (batch.id, model, D.now_iso(), len(reqs), notes, chars,
                  json.dumps({r["custom_id"]: r["targets"] for r in reqs})))
    conn.executemany("UPDATE messages SET review_status = 'queued', review_error = NULL "
                     "WHERE chat_id = ? AND id = ?",
                     [(chat_id, mid) for r in reqs for mid in r["targets"].values()])
    conn.commit()
    log.info("Revisione: mandati a %s %d giorni (%d vocali), lotto %s", model, len(reqs), notes, batch.id)
    return {"id": batch.id, "days": len(reqs), "notes": notes, "model": model}


def cancel(conn, cfg: dict, *, client=None) -> str | None:
    """Ferma il lotto in corso: quello già fatto si applica al prossimo giro, il resto torna da rivedere."""
    row = in_flight(conn)
    if row is None:
        return None
    sdk = _sdk()
    client = client or make_client(cfg)
    try:
        client.messages.batches.cancel(row["id"])
    except (TypeError, sdk.APIError) as exc:
        raise _api_error(exc) from exc
    return row["id"]


def collect(conn, cfg: dict, *, client=None, wait: bool = False, on_wait=None, poll: float = 30.0) -> dict | None:
    """Se il lotto in corso è finito ne applica i risultati. None se non c'è nessun lotto in corso."""
    row = in_flight(conn)
    if row is None:
        return None
    sdk = _sdk()
    client = client or make_client(cfg)
    try:
        b = client.messages.batches.retrieve(row["id"])
        while wait and b.processing_status != "ended":
            if on_wait:
                on_wait(b)
            time.sleep(poll)
            b = client.messages.batches.retrieve(row["id"])
        if b.processing_status != "ended":
            c = b.request_counts
            return {"ended": False, "id": row["id"], "days": row["days"], "created_at": row["created_at"],
                    "done": (c.succeeded or 0) + (c.errored or 0) + (c.canceled or 0) + (c.expired or 0)}
        results = list(client.messages.batches.results(row["id"]))
    except sdk.NotFoundError:
        results = []          # lotto sparito (scaduto o di un altro account): tutto torna da rivedere
    except (TypeError, sdk.APIError) as exc:
        raise _api_error(exc) from exc
    return apply_results(conn, row["id"], results)


def _set_failed(conn, chat_id: int, ids: list, why: str) -> int:
    return sum(conn.execute("UPDATE messages SET review_status = 'failed', review_error = ? "
                            "WHERE chat_id = ? AND id = ? AND review_status = 'queued'",
                            (why, chat_id, mid)).rowcount for mid in ids)


def _requeue(conn, chat_id: int, ids: list) -> int:
    return sum(conn.execute("UPDATE messages SET review_status = NULL WHERE chat_id = ? AND id = ? "
                            "AND review_status = 'queued'", (chat_id, mid)).rowcount for mid in ids)


def _parse(message) -> dict | None:
    text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return {"correzioni": [x for x in data.get("correzioni") or [] if isinstance(x, dict)],
            "dubbi": [x for x in data.get("dubbi") or [] if isinstance(x, dict)]}


def apply_results(conn, batch_id: str, results) -> dict:
    """Applica i risultati di un lotto finito (una volta sola, anche se due processi ci provano)."""
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute("SELECT * FROM review_batches WHERE id = ?", (batch_id,)).fetchone()
        if row is None or row["ended_at"]:
            conn.rollback()
            return {"ended": True, "already": True}
        chat_id = _chat_id(conn)
        targets = json.loads(row["targets"])
        tot = {"done": 0, "changed": 0, "fixes": 0, "doubts": 0, "skipped": 0, "stale": 0, "redone": 0,
               "failed": 0, "retry": 0}
        usage = {"in": 0, "out": 0, "cache_w": 0, "cache_r": 0}
        seen = set()
        for res in results:
            nmap = targets.get(res.custom_id)
            if nmap is None:
                continue
            seen.add(res.custom_id)
            ids = list(nmap.values())
            kind = res.result.type
            if kind == "succeeded":
                msg = res.result.message
                _add_usage(usage, msg.usage)
                if msg.stop_reason == "refusal":
                    tot["failed"] += _set_failed(conn, chat_id, ids, "Claude non ha voluto rivedere questo giorno")
                elif msg.stop_reason == "max_tokens":
                    tot["failed"] += _set_failed(conn, chat_id, ids, "La risposta di Claude è stata troncata")
                elif (data := _parse(msg)) is None:
                    tot["failed"] += _set_failed(conn, chat_id, ids, "Risposta di Claude illeggibile")
                else:
                    for k, v in apply_day(conn, chat_id, nmap, data, row["model"]).items():
                        tot[k] += v
            elif kind == "errored":
                inner = getattr(getattr(res.result, "error", None), "error", None)
                if "invalid_request" in str(getattr(inner, "type", "") or ""):
                    why = "Richiesta rifiutata dall'API: " + str(getattr(inner, "message", "") or "")[:200]
                    tot["failed"] += _set_failed(conn, chat_id, ids, why)
                else:            # errore temporaneo del servizio: si riprova al prossimo invio
                    tot["retry"] += _requeue(conn, chat_id, ids)
            else:                # canceled, expired
                tot["retry"] += _requeue(conn, chat_id, ids)
        for cid, nmap in targets.items():
            if cid not in seen:
                tot["retry"] += _requeue(conn, chat_id, list(nmap.values()))
        cost = cost_usd(row["model"], usage)
        outcome = (f"{tot['done']} rivisti ({tot['changed']} con correzioni: {tot['fixes']} correzioni, "
                   f"{tot['doubts']} dubbi)" + (f", {tot['failed']} non riusciti" if tot["failed"] else "")
                   + (f", {tot['retry']} da rimandare" if tot["retry"] else ""))
        conn.execute("UPDATE review_batches SET ended_at = ?, input_tokens = ?, output_tokens = ?, cost_usd = ?, "
                     "outcome = ? WHERE id = ?",
                     (D.now_iso(), usage["in"] + usage["cache_w"] + usage["cache_r"], usage["out"], cost or 0.0,
                      outcome, batch_id))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    log.info("Revisione: lotto %s finito — %s, costo %s", batch_id, outcome,
             f"{cost:.2f} $" if cost is not None else "non stimato")
    return {"ended": True, "id": batch_id, "model": row["model"], "cost": cost, "usage": usage, **tot}


def apply_day(conn, chat_id: int, nmap: dict, data: dict, model: str, *,
              expect: str | None = "queued", sha: dict | None = None, redo: str | None = None) -> dict:
    """Applica la risposta di un giorno ai vocali di «nmap» che sono ancora nello stato «expect»
    ('queued' per l'API, None per Claude Code) e, se c'è «sha», ancora con la stessa trascrizione.
    Con «redo» la riapplica anche ai vocali già rivisti da quel modello: la risposta è cambiata
    (le correzioni partono sempre dalla trascrizione di Whisper, che resta com'era)."""
    fixes, doubts = defaultdict(list), defaultdict(list)
    for c in data.get("correzioni") or []:
        fixes[str(c.get("n"))].append(c)
    for d in data.get("dubbi") or []:
        doubts[str(d.get("n"))].append(d)
    st = {"done": 0, "changed": 0, "fixes": 0, "doubts": 0, "skipped": 0, "stale": 0, "redone": 0}
    now = D.now_iso()
    for num, mid in nmap.items():
        r = conn.execute("SELECT transcript, review_status, review_model FROM messages WHERE chat_id = ? AND id = ?",
                         (chat_id, mid)).fetchone()
        again = r is not None and redo is not None and r["review_status"] == "done" and r["review_model"] == redo
        if r is None or (r["review_status"] != expect and not again):   # ritrascritto o già rivisto nel frattempo
            st["stale"] += 1
            continue
        if sha is not None and sha.get(str(mid)) != _sha(r["transcript"]):
            st["stale"] += 1
            continue
        e = apply_edits(r["transcript"] or "", fixes.get(num, []), doubts.get(num, []))
        conn.execute("UPDATE messages SET review_status = 'done', review_text = ?, review_marks = ?, "
                     "review_fixes = ?, review_doubts = ?, review_model = ?, review_error = NULL, reviewed_at = ? "
                     "WHERE chat_id = ? AND id = ?",
                     (e.text if e.fixes else None, json.dumps(e.marks, ensure_ascii=False) if e.marks else None,
                      e.fixes, e.doubts, model, now, chat_id, mid))
        if again:
            st["redone"] += 1
            continue
        st["done"] += 1
        st["changed"] += 1 if e.fixes else 0
        st["fixes"] += e.fixes
        st["doubts"] += e.doubts
        st["skipped"] += e.skipped
    return st


# ── Revisione con Claude Code (senza API) ───────────────────────────────────
# Per l'arretrato si può usare Claude Code al posto dell'API: i giorni da rivedere si scrivono
# in file di testo (gli stessi che andrebbero all'API), Claude Code scrive una risposta per
# giorno nello stesso formato, e qui si applicano come quelle dell'API.

CC_MODEL = "claude-code"
CC_GUIDE = """\
# Revisione delle trascrizioni con Claude Code

In «giorni/» c'è un file per ogni giornata della chat da rivedere. Per ogni giornata assegnata:

1. leggi «giorni/AAAA-MM-GG.txt» per intero;
2. segui le istruzioni qui sotto, le stesse che riceve Claude tramite l'API;
3. scrivi la risposta in «risposte/AAAA-MM-GG.json» (stessa data del file letto): un solo
   oggetto JSON, senza altro testo, nella forma
   {"correzioni": [{"n": 3, "originale": "…", "corretto": "…", "motivo": "…"}],
    "dubbi": [{"n": 5, "testo": "…", "nota": "…"}]}
   e se non trovi niente: {"correzioni": [], "dubbi": []}

«n» è il numero tra parentesi quadre di un vocale segnato «DA RIVEDERE»: gli altri messaggi
servono solo come contesto. «originale» e «testo» vanno copiati carattere per carattere dal
vocale, altrimenti la correzione non si può applicare. Non modificare nessun altro file.

## Istruzioni

{system}
"""


def _sha(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def export_days(conn, cfg: dict, days: list[str], out_dir) -> dict:
    """Scrive in «out_dir» i giorni da rivedere con Claude Code, le istruzioni e la mappa dei vocali."""
    out_dir = Path(out_dir)
    for sub in ("giorni", "risposte"):
        (out_dir / sub).mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)                       # dentro ci sono i testi della chat
    man_path = out_dir / "manifest.json"
    manifest = json.loads(man_path.read_text()) if man_path.exists() else {"days": {}}
    chat_id = _chat_id(conn)
    names = _names(conn, cfg)
    st = {"days": 0, "notes": 0, "chars": 0}
    for day in days:
        rows = conn.execute("SELECT id, transcript FROM messages WHERE chat_id = ? AND day = ? "
                            "AND transcript_status = 'done' AND review_status IS NULL", (chat_id, day)).fetchall()
        if not rows:
            continue
        prompt, nmap = day_prompt(conn, chat_id, day, {r["id"] for r in rows}, names)
        if not nmap:
            continue
        tx = {r["id"]: _sha(r["transcript"]) for r in rows}
        (out_dir / "giorni" / f"{day}.txt").write_text(prompt + "\n", encoding="utf-8")
        manifest["days"][day] = {"nmap": nmap, "sha": {str(m): tx[m] for m in nmap.values()},
                                 "notes": len(nmap), "chars": len(prompt)}
        st["days"] += 1
        st["notes"] += len(nmap)
        st["chars"] += len(prompt)
    manifest["updated_at"] = D.now_iso()
    (out_dir / "ISTRUZIONI.md").write_text(CC_GUIDE.replace("{system}", system_prompt(cfg).strip()) + "\n",
                                           encoding="utf-8")
    man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    return st


def parse_answer(text: str) -> dict | None:
    """La risposta di un giorno scritta da Claude Code; None se non è nel formato giusto."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("correzioni"), list) \
            or not isinstance(data.get("dubbi"), list):
        return None

    def ok(x, keys) -> bool:
        return isinstance(x, dict) and isinstance(x.get("n"), int) and not isinstance(x.get("n"), bool) \
            and all(isinstance(x.get(k), str) for k in keys)

    if not all(ok(c, ("originale", "corretto", "motivo")) for c in data["correzioni"]) \
            or not all(ok(d, ("testo", "nota")) for d in data["dubbi"]):
        return None
    return {"correzioni": data["correzioni"], "dubbi": data["dubbi"]}


def import_answers(conn, out_dir) -> dict:
    """Applica le risposte di Claude Code presenti in «out_dir/risposte» (si può ripetere).

    In «importati.json» resta l'impronta di ogni risposta applicata: una risposta uguale si
    salta, una cambiata dopo l'importazione (Claude Code può ritoccare un giorno già scritto)
    si riapplica ai vocali che aveva rivisto."""
    out_dir = Path(out_dir)
    manifest = json.loads((out_dir / "manifest.json").read_text())
    seen_path = out_dir / "importati.json"
    seen = json.loads(seen_path.read_text()) if seen_path.exists() else {}
    chat_id = _chat_id(conn)
    st = {"days": 0, "done": 0, "changed": 0, "fixes": 0, "doubts": 0, "skipped": 0, "stale": 0,
          "unknown": 0, "updated": 0, "redone": 0, "same": 0, "missing": [], "invalid": []}
    try:
        for day, info in sorted(manifest["days"].items()):
            f = out_dir / "risposte" / f"{day}.json"
            if not f.exists():
                st["missing"].append(day)
                continue
            raw = f.read_text(encoding="utf-8")
            if seen.get(day) == _sha(raw):
                st["same"] += 1
                continue
            data = parse_answer(raw)
            if data is None:
                st["invalid"].append(day)
                continue
            nums = set(info["nmap"])
            st["unknown"] += sum(1 for x in data["correzioni"] + data["dubbi"] if str(x["n"]) not in nums)
            conn.execute("BEGIN IMMEDIATE")
            try:
                r = apply_day(conn, chat_id, info["nmap"], data, CC_MODEL, expect=None, sha=info["sha"],
                              redo=CC_MODEL)
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            seen[day] = _sha(raw)
            st["days"] += 1 if r["done"] else 0
            st["updated"] += 1 if r["redone"] else 0
            for k in ("done", "changed", "fixes", "doubts", "skipped", "stale", "redone"):
                st[k] += r[k]
    finally:
        tmp = seen_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(seen, indent=1, sort_keys=True))
        tmp.replace(seen_path)
    return st


# ── Applicazione delle correzioni al testo ──────────────────────────────────

@dataclass
class Edited:
    text: str            # testo corretto
    marks: list | None   # il testo a pezzi: "testo" | {"t", "o", "r"} correzione | {"t", "d"} dubbio
    fixes: int
    doubts: int
    skipped: int         # indicazioni di Claude che non corrispondono al testo (ignorate)


def _occurrences(text: str, needle: str) -> list[tuple[int, int]]:
    """Dove compare «needle» come parole intere: prima esatto, poi ignorando maiuscole e spazi."""
    needle = needle.strip()
    if not needle:
        return []
    pre = r"(?<!\w)" if needle[0].isalnum() else ""
    post = r"(?!\w)" if needle[-1].isalnum() else ""
    loose = r"\s+".join(re.escape(w) for w in needle.split())
    for pattern, flags in ((re.escape(needle), 0), (loose, re.IGNORECASE)):
        found = [(m.start(), m.end()) for m in re.finditer(pre + pattern + post, text, flags)]
        if found:
            return found
    return []


def apply_edits(text: str, fixes: list[dict], doubts: list[dict]) -> Edited:
    spans: list[tuple] = []          # (inizio, fine, pezzo)
    skipped = 0

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e, _ in spans)

    for f in fixes:
        new = str(f.get("corretto") or "").strip()
        old = str(f.get("originale") or "").strip()
        places = [p for p in _occurrences(text, old) if free(*p)] if new and old and new != old else []
        if not places:
            skipped += 1
            continue
        for a, b in places:
            spans.append((a, b, {"t": new, "o": text[a:b], "r": str(f.get("motivo") or "").strip()}))
    for d in doubts:
        places = [p for p in _occurrences(text, str(d.get("testo") or "")) if free(*p)]
        if not places:
            skipped += 1
            continue
        for a, b in places:
            spans.append((a, b, {"t": text[a:b], "d": str(d.get("nota") or "").strip()}))
    if not spans:
        return Edited(text, None, 0, 0, skipped)
    spans.sort(key=lambda s: s[0])
    marks: list = []
    pos = 0
    for a, b, piece in spans:
        if a > pos:
            marks.append(text[pos:a])
        marks.append(piece)
        pos = b
    if pos < len(text):
        marks.append(text[pos:])
    joined = "".join(m if isinstance(m, str) else m["t"] for m in marks)
    nf = sum(1 for _, _, p in spans if "o" in p)
    return Edited(joined, marks, nf, len(spans) - nf, skipped)


# ── Riepilogo ───────────────────────────────────────────────────────────────

def counts(conn) -> dict:
    r = conn.execute(
        """SELECT COALESCE(SUM(transcript_status = 'done'), 0)                          AS transcribed,
                  COALESCE(SUM(review_status = 'done'), 0)                              AS done,
                  COALESCE(SUM(review_status = 'queued'), 0)                            AS queued,
                  COALESCE(SUM(review_status = 'failed'), 0)                            AS failed,
                  COALESCE(SUM(review_status = 'done' AND review_text IS NOT NULL), 0)  AS changed,
                  COALESCE(SUM(review_fixes), 0)                                        AS fixes,
                  COALESCE(SUM(review_doubts), 0)                                       AS doubts
           FROM messages""").fetchone()
    out = {k: r[k] for k in r.keys()}
    b = conn.execute("SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM review_batches").fetchone()
    out["batches"], out["cost_usd"] = b[0], b[1]
    return out
