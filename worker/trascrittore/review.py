"""Revisione delle trascrizioni con Claude (API di Anthropic).

Whisper spesso non mette la punteggiatura e a volte capisce male nomi, luoghi e parole.
Claude rilegge ogni giornata della chat (messaggi scritti e vocali, con le informazioni sul
gruppo) e restituisce il testo di ogni vocale in un italiano scorrevole: diviso in frasi, con
la punteggiatura e senza gli errori del riconoscimento, ma con le parole di chi parla, più i
pezzi che non si capiscono. La trascrizione di Whisper resta com'è; il testo rivisto si salva a
parte, con le parole cambiate segnate, così la web-app le evidenzia e può mostrare l'originale.

Le richieste partono subito, una per giorno e alcune insieme, e le risposte si applicano man
mano che arrivano: di solito un minuto o due per giornata, a prezzo pieno. Fino alla v0.6 si
usava l'API delle elaborazioni in blocco (Message Batches), che costa la metà ma può metterci
ore: un lotto rimasto in sospeso si raccoglie ancora. Si rivedono solo i giorni già finiti;
all'API va solo testo, mai l'audio.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import signal
import threading
import time
import difflib
from collections import defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db as D

log = logging.getLogger("trascrittore.review")

ID_PREFIX = "giorno-"           # custom_id di ogni richiesta: giorno-AAAA-MM-GG
MAX_TOKENS = 64000              # testo rivisto e ragionamento; nel lotto non ci sono timeout
PREV_LINES = 12                 # ultimi messaggi prima della giornata, come contesto
PREV_CHARS = 500                # di quelle righe se ne manda al massimo tanto ciascuna

# Dollari per milione di token, listino Anthropic (dicembre 2026): input, output, lettura dalla
# cache. Le elaborazioni in blocco costano la metà. Serve solo a stimare e a tenere il conto.
# I modelli nuovi che non sono qui si stimano con il prezzo del più recente della stessa famiglia.
PRICES = {
    "claude-opus-5-6": (4.00, 20.00, 0.20),
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-6": (2.00, 10.00, 0.10),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "claude-fable-5-2": (8.00, 40.00, 0.20),
    "claude-mythos-5-2": (8.00, 40.00, 0.20),
    # versioni precedenti (lettura dalla cache: un decimo dell'input)
    "claude-fable-5-1": (10.00, 50.00, 1.00),
    "claude-fable-5": (10.00, 50.00, 1.00),
    "claude-opus-5": (5.00, 25.00, 0.50),
    "claude-opus-4-8": (5.00, 25.00, 0.50),
    "claude-opus-4-7": (5.00, 25.00, 0.50),
    "claude-opus-4-6": (5.00, 25.00, 0.50),
    "claude-sonnet-5": (2.00, 10.00, 0.20),
    "claude-sonnet-4-6": (3.00, 15.00, 0.30),
}
FAMILIES = ("fable", "mythos", "opus", "sonnet", "haiku")
MODEL_RE = re.compile(r"claude-[a-z0-9][a-z0-9.\-]{1,62}")
BATCH_DISCOUNT = 0.5                  # solo per i lotti di prima della v0.6.1
WORKERS = 4                           # giornate mandate a Claude insieme
DEFAULT_TOKENS_PER_CHAR = 1 / 2.8     # finché non c'è un lotto già fatto da cui misurarlo
DEFAULT_OUTPUT_PER_NOTE = 300         # token di ragionamento e di contorno per vocale, oltre al testo
OUTPUT_TEXT_FACTOR = 1.1              # il testo rivisto è lungo più o meno come la trascrizione
TEXT_MODE_SINCE = "2026-12-06T17:00:00+00:00"   # lotti mandati con le regole del testo scorrevole
MODE = "profonda"            # regole attuali (v0.6.2); NULL = solo parole, «testo» = scorrevole (v0.6.0)
REJECTED = "Revisione scartata: il testo di Claude era troppo diverso dal vocale"
SKIPPED = "Claude ha saltato questo vocale"
DIRECT_PREFIX = "diretta-"   # id delle revisioni mandate subito: è nostro, l'API non lo conosce
MAX_TRIES = 3                # quante volte si manda un vocale prima di lasciarlo con il testo di Whisper
STOP_KEY = "review_stop"     # in meta: la revisione da fermare, chiesto con «review --cancel»

SYSTEM = """\
Rivedi le trascrizioni automatiche dei messaggi vocali di una chat di gruppo su Telegram, in \
italiano. Le ha fatte Whisper, un riconoscimento vocale che spesso non mette la punteggiatura e \
capisce male alcune parole. In più il parlato, scritto parola per parola, è pieno di ripensamenti, \
incisi messi a metà frase, frasi ricominciate e intercalari: anche senza errori si legge male. Il \
tuo compito è restituire, per ogni vocale, un testo che si legga bene dall'inizio alla fine, lineare \
e chiaro, come se chi parla l'avesse scritto lui con un po' di calma: con le sue parole, il suo tono \
e tutto quello che ha detto. È una revisione profonda, non un riassunto.
{context}
Ricevi una giornata della chat in ordine di tempo, con i messaggi numerati tra parentesi quadre: \
messaggi scritti, trascrizioni dei vocali e, in cima, le ultime righe dei giorni prima. Rivedi solo \
i vocali segnati «DA RIVEDERE»; tutto il resto serve come contesto.

Per ogni vocale da rivedere:
- frasi e punteggiatura: dividi il testo in frasi compiute, con punti, virgole, due punti, punti \
interrogativi ed esclamativi, virgolette e parentesi dove servono; maiuscola a inizio frase e nei \
nomi propri; nei vocali lunghi vai a capo quando chi parla cambia argomento;
- parole capite male: correggi tutte quelle che dal contesto (la frase, il resto del vocale, gli \
altri messaggi, le persone del gruppo, fatti, luoghi e nomi noti) risultano sbagliate: nomi \
storpiati, parole che non esistono o fuori senso al posto di parole dal suono simile, parole \
spezzate o fuse, ha/ho, e/è, anno/hanno, c'è/ce e simili;
- ripensamenti: quando chi parla si corregge, tieni solo la versione giusta («martedì, anzi no, \
mercoledì» → «mercoledì»; «saranno state dieci persone, no, quindici» → «saranno state quindici \
persone»);
- incisi e frasi spezzate: se un inciso interrompe la frase o una frase viene lasciata a metà e \
ricominciata, ricomponi in modo che fili, spostando l'inciso o riformulandolo con il senso che ha \
(«sono passato da Bruno che, l'ho detto mi sembra, ha cambiato casa, a portargli il regalo» → «sono \
passato a portare il regalo a Bruno, che (mi sembra di avervelo detto) ha cambiato casa»);
- grammatica: sistema accordi, tempi e modi dei verbi, pronomi, preposizioni e costruzioni che \
scritte stonano («vado a comprarmi le scarpe a mia figlia» → «vado a comprare le scarpe a mia \
figlia»; «siamo andati al dal medico» → «siamo andati dal medico»);
- ripetizioni, false partenze ed esitazioni: togli parole ripetute, inizi di frase abbandonati, \
ehm, mmm, e gli intercalari che appesantiscono senza dire niente («cioè», «niente», «diciamo», \
«no?», «tipo»); tienine qualcuno quando dà il tono di chi parla.

Non cambiare:
- il contenuto: ogni fatto, nome, numero, dettaglio, opinione, battuta e sfumatura detta deve \
restare; niente riassunti, niente aggiunte, niente spiegazioni o commenti tuoi, nessun cambio di \
senso; l'ordine del racconto resta quello di chi parla; numeri, prezzi, date e cifre restano come \
li ha detti, anche se ti sembra che si sia confuso (correggi solo quelli capiti male dal \
riconoscimento; se pensi che si sia sbagliato chi parla, lascia quello che ha detto e segnalalo tra i \
dubbi);
- la voce: prima persona, registro informale, espressioni dialettali e regionali volute, \
soprannomi, parolacce, parole straniere, modi di dire; non rendere il testo letterario o formale.
Le parole rare, gergali o scherzose ma possibili restano. Se non sei sicuro di che cosa sia stato \
detto, non inventare.

Se un pezzo non ha senso e non riesci a capire che cosa è stato detto, lascialo com'è e mettilo tra \
i dubbi con una nota breve («non si capisce», oppure «forse “…”» se hai un'ipotesi ragionevole).

Come scrivere la risposta:
- vocali: uno per ogni vocale DA RIVEDERE, anche se non cambia niente; «n» è il numero del vocale e \
«testo» è il testo rivisto completo, dall'inizio alla fine;
- dubbi: «n», «testo» (il pezzo incerto copiato esattamente dal tuo testo rivisto: poche parole \
intere, ma abbastanza da non comparire anche altrove nello stesso vocale) e «nota».
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "vocali": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "testo": {"type": "string"}},
            "required": ["n", "testo"],
            "additionalProperties": False}},
        "dubbi": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "testo": {"type": "string"}, "nota": {"type": "string"}},
            "required": ["n", "testo", "nota"],
            "additionalProperties": False}},
    },
    "required": ["vocali", "dubbi"],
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
    if isinstance(exc, sdk.AnthropicError) and not isinstance(exc, sdk.APIError):    # accesso di «ant» scaduto
        return ReviewError(f"Accesso a Claude scaduto o non leggibile: rifai «ant auth login». ({text[:200]})")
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
    except (TypeError, sdk.AnthropicError) as exc:
        raise _api_error(exc) from exc
    return getattr(info, "display_name", None) or cfg["review"]["model"]


def _usable(m) -> bool:
    """La revisione manda sempre l'effort e chiede una risposta JSON con schema: un modello che
    dichiara di non supportarli (per esempio Haiku 4.5) risponderebbe con un errore."""
    caps = getattr(m, "capabilities", None)
    return all(getattr(getattr(caps, k, None), "supported", True) is not False
               for k in ("effort", "structured_outputs"))


def list_models(cfg: dict, client=None) -> list[dict]:
    """I modelli Claude che questo account può usare, dal più nuovo (gratis: Models API).
    Così nelle Impostazioni compaiono anche quelli usciti dopo questa versione."""
    sdk = _sdk()
    client = client or make_client(cfg)
    out = []
    try:
        for m in client.models.list(limit=100, lifecycle=["active"]):   # niente ritirati
            mid = getattr(m, "id", "") or ""
            if not MODEL_RE.fullmatch(mid) or not _usable(m):
                continue
            created = getattr(m, "created_at", None)
            out.append({"id": mid, "name": getattr(m, "display_name", None) or mid,
                        "created_at": created.isoformat() if hasattr(created, "isoformat") else str(created or "")})
    except (TypeError, sdk.AnthropicError) as exc:
        raise _api_error(exc) from exc
    out.sort(key=lambda m: m["created_at"], reverse=True)
    return out


# ── Costi ───────────────────────────────────────────────────────────────────

def family(model: str) -> str | None:
    return next((f for f in FAMILIES if f"-{f}" in model), None)


def price_for(model: str) -> tuple[float, float, float] | None:
    """Il prezzo del modello; per uno nuovo non in listino quello del più recente della famiglia."""
    if model in PRICES:
        return PRICES[model]
    fam = family(model)
    same = sorted((m for m in PRICES if family(m) == fam),
                  key=lambda m: tuple(int(x) for x in re.findall(r"\d+", m)), reverse=True) if fam else []
    return PRICES[same[0]] if same else None


def cost_usd(model: str, usage: dict, batch: bool = False) -> float | None:
    price = price_for(model)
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
    """Il giro automatico manda in revisione i giorni nuovi. Se le impostazioni vengono dalla web-app
    serve la chiave salvata lì, come dice la pagina: senza, non si passa all'accesso di «ant auth
    login», che pagherebbe un altro account."""
    rv = cfg["review"]
    return bool(rv.get("enabled")) and not (rv.get("from_web") and not rv.get("api_key"))


def _chat_id(conn) -> int:
    v = D.meta_get(conn, "chat_id")
    if v is None:
        raise ReviewError("Archivio vuoto: nessun aggiornamento da Telegram completato.")
    return int(v)


def _today(cfg: dict) -> str:
    return datetime.now(ZoneInfo(cfg["timezone"])).date().isoformat()


# Vocali da rivedere; con «redo» anche quelli rivisti da Claude Code con le regole di prima
# (solo le parole sbagliate, senza punteggiatura), da rifare con quelle del testo scorrevole.
TODO = "review_status IS NULL"
TODO_REDO = ("(review_status IS NULL OR (review_status = 'done' AND COALESCE(review_mode, '') != 'profonda' "
             "AND review_model = 'claude-code'))")


def pending_days(conn, cfg: dict, first: str | None = None, last: str | None = None, redo: bool = False) -> list[str]:
    """Giorni già finiti con vocali trascritti e non ancora rivisti."""
    q = ("SELECT DISTINCT day FROM messages WHERE chat_id = ? AND transcript_status = 'done' "
         f"AND {TODO_REDO if redo else TODO} AND day < ?")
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
        if r["transcript_status"] == "done":     # da rivedere: il testo di Whisper; contesto: quello rivisto
            parts.append(((r["transcript"] if target else r["review_text"] or r["transcript"]) or "").strip())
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
    """Una richiesta per giorno, con i vocali di quel giorno ancora da rivedere.

    Se un tentativo è già andato male (risposta troncata, rifiutata o fuori formato) i vocali si
    dividono in due richieste, al terzo in quattro: il contesto resta tutta la giornata, ma la
    risposta è più corta e un vocale difficile non trascina con sé gli altri."""
    chat_id = _chat_id(conn)
    names = _names(conn, cfg)
    system = system_prompt(cfg)
    out = []
    for day in days:
        rows = conn.execute(
            "SELECT id, length(transcript), COALESCE(review_attempts, 0) FROM messages WHERE chat_id = ? AND day = ? "
            "AND transcript_status = 'done' AND review_status IS NULL ORDER BY ts, id", (chat_id, day)).fetchall()
        if not rows:
            continue
        size = max(1, -(-len(rows) // 2 ** min(max(r[2] for r in rows), MAX_TRIES - 1)))
        for i in range(0, len(rows), size):
            part = rows[i:i + size]
            prompt, nmap = day_prompt(conn, chat_id, day, {r[0] for r in part}, names)
            if nmap:
                out.append({"custom_id": ID_PREFIX + day + (f"-{i // size + 1}" if len(rows) > size else ""),
                            "day": day, "params": request_params(cfg, system, prompt, model),
                            "targets": nmap, "chars": len(system) + len(prompt),
                            "out_chars": sum(r[1] or 0 for r in part)})
    return out


def _n_days(reqs: list[dict]) -> int:
    return len({r["day"] for r in reqs})


def estimate(conn, cfg: dict, days: list[str], model: str | None = None) -> dict:
    """Quanto costerebbe rivedere questi giorni. Dopo il primo lotto usa i consumi veri."""
    reqs = build_requests(conn, cfg, days, model)
    model = model or cfg["review"]["model"]
    chars = sum(r["chars"] for r in reqs)
    notes = sum(len(r["targets"]) for r in reqs)
    tpc, opn, measured = _ratios(conn, model)
    t_in, t_out = int(chars * tpc), _output_tokens(notes, sum(r["out_chars"] for r in reqs), tpc, opn, measured)
    return {"days": _n_days(reqs), "notes": notes, "input_tokens": t_in, "output_tokens": t_out, "model": model,
            "cost": cost_usd(model, {"in": t_in, "out": t_out}), "measured": measured}


def _output_tokens(notes: int, out_chars: int, tpc: float, opn: float, measured: bool) -> int:
    """Token di risposta: misurati per vocale sui lotti già fatti, altrimenti il testo rivisto
    (lungo come la trascrizione) più ragionamento e contorno."""
    if measured:
        return int(notes * opn)
    return int(out_chars * tpc * OUTPUT_TEXT_FACTOR) + notes * DEFAULT_OUTPUT_PER_NOTE


def _ratios(conn, model: str) -> tuple[float, float, bool]:
    """Token per carattere in entrata e token di risposta per vocale: misurati sulle revisioni già
    fatte con quel modello, altrimenti valori di massima. In ogni riga caratteri e vocali sono solo
    quelli a cui Claude ha risposto, come i token: una revisione interrotta non falsa la misura."""
    h = conn.execute("SELECT SUM(chars), SUM(input_tokens), SUM(notes), SUM(output_tokens) FROM review_batches "
                     "WHERE ended_at IS NOT NULL AND model = ? AND input_tokens > 0 AND created_at >= ?",
                     (model, TEXT_MODE_SINCE)).fetchone()
    if h and h[0] and h[1] and h[2]:
        return h[1] / h[0], h[3] / h[2], True
    return DEFAULT_TOKENS_PER_CHAR, DEFAULT_OUTPUT_PER_NOTE, False


def _model_costs(conn, chars: int, notes: int, out_chars: int) -> dict:
    """Quanto costerebbe con ciascuno dei modelli tra cui si sceglie nella pagina Impostazioni."""
    try:
        offered = [m["id"] for m in json.loads(D.meta_get(conn, "review_models") or "[]")]
    except (json.JSONDecodeError, TypeError, KeyError):
        offered = []
    out = {}
    for model in offered or list(PRICES):
        if not price_for(model):
            continue
        tpc, opn, measured = _ratios(conn, model)
        t_out = _output_tokens(notes, out_chars, tpc, opn, measured)
        out[model] = round(cost_usd(model, {"in": int(chars * tpc), "out": t_out}) or 0, 2)
    return out


def left_behind(conn, cfg: dict) -> dict | None:
    """I vocali dei giorni in cui la revisione automatica era spenta (o lo è ancora). Riaccendendola
    non si mandano da soli, perché si pagano: la pagina dice quanti sono e quanto costano, e chiede."""
    rv = cfg["review"]
    first = rv.get("paused_from") or ("" if rv.get("enabled") else rv.get("since"))
    if not first:
        return None
    last = None
    if rv.get("enabled") and rv.get("since"):      # da «since» in poi ci pensa il giro automatico
        last = (date.fromisoformat(rv["since"]) - timedelta(days=1)).isoformat()
    try:
        reqs = build_requests(conn, cfg, pending_days(conn, cfg, first, last))
    except ReviewError:
        return None
    if not reqs:
        return None
    notes = sum(len(r["targets"]) for r in reqs)
    return {"days": _n_days(reqs), "notes": notes,
            "cost": _model_costs(conn, sum(r["chars"] for r in reqs), notes, sum(r["out_chars"] for r in reqs))}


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
    chars = notes = out_chars = 0
    days = [r[0] for r in conn.execute("SELECT DISTINCT day FROM messages WHERE chat_id = ? AND day >= ? AND day < ? "
                                       "AND transcript_status = 'done'", (chat_id, first, today))]
    for day in days:
        rows = conn.execute("SELECT id, length(transcript) FROM messages WHERE chat_id = ? AND day = ? "
                            "AND transcript_status = 'done'", (chat_id, day)).fetchall()
        prompt, nmap = day_prompt(conn, chat_id, day, {r[0] for r in rows}, names)
        chars += len(system) + len(prompt)
        notes += len(nmap)
        out_chars += sum(r[1] or 0 for r in rows)
    return _model_costs(conn, chars, notes, out_chars)


# ── Invio e raccolta ────────────────────────────────────────────────────────

def in_flight(conn):
    """Il lotto in blocco ancora in corso presso l'API (fino alla v0.6). Le revisioni dirette no:
    vivono solo dentro il processo che le ha mandate (vedi direct_open)."""
    return conn.execute("SELECT * FROM review_batches WHERE ended_at IS NULL AND id NOT LIKE ? "
                        "ORDER BY created_at LIMIT 1", (DIRECT_PREFIX + "%",)).fetchone()


def direct_open(conn):
    """La revisione diretta non ancora chiusa: sta girando adesso, oppure si è interrotta a metà."""
    return conn.execute("SELECT * FROM review_batches WHERE ended_at IS NULL AND id LIKE ? "
                        "ORDER BY created_at LIMIT 1", (DIRECT_PREFIX + "%",)).fetchone()


def recover_interrupted(conn) -> int:
    """Chiude le revisioni dirette rimaste a metà (Mac spento, programma chiuso) e rimette da
    rivedere i loro vocali. Va chiamata con il lucchetto del giro: se ce l'abbiamo noi, nessun altro
    processo sta aspettando quelle risposte. Torna quanti vocali sono tornati da rivedere."""
    back = 0
    while (row := direct_open(conn)) is not None:
        ids = [mid for nmap in json.loads(row["targets"]).values() for mid in nmap.values()]
        n = _requeue(conn, _chat_id(conn), ids, refund=False)
        conn.execute("UPDATE review_batches SET ended_at = ?, outcome = ? WHERE id = ?",
                     (D.now_iso(), f"interrotta a metà, {n} vocali da rimandare", row["id"]))
        conn.commit()
        log.warning("Revisione del %s interrotta a metà: %d vocali tornano da rivedere", row["created_at"][:16], n)
        back += n
    return back


def _queue(conn, chat_id: int, reqs: list[dict]) -> None:
    """Segna i vocali come mandati. Il tentativo si conta adesso: se qualcosa va storto in un modo
    imprevisto, lo stesso giorno non può ripartire (e costare) all'infinito."""
    conn.executemany("UPDATE messages SET review_status = 'queued', review_error = NULL, "
                     "review_attempts = COALESCE(review_attempts, 0) + 1 WHERE chat_id = ? AND id = ?",
                     [(chat_id, mid) for r in reqs for mid in r["targets"].values()])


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
    except (TypeError, sdk.AnthropicError) as exc:
        raise _api_error(exc) from exc
    chat_id = _chat_id(conn)
    notes = sum(len(r["targets"]) for r in reqs)
    chars = sum(r["chars"] for r in reqs)
    conn.execute("INSERT INTO review_batches (id, model, created_at, days, notes, chars, targets) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (batch.id, model, D.now_iso(), _n_days(reqs), notes, chars,
                  json.dumps({r["custom_id"]: r["targets"] for r in reqs})))
    _queue(conn, chat_id, reqs)
    conn.commit()
    log.info("Revisione: mandati a %s %d giorni (%d vocali), lotto %s", model, _n_days(reqs), notes, batch.id)
    return {"id": batch.id, "days": _n_days(reqs), "notes": notes, "model": model}


def request_stop(conn) -> bool:
    """Chiede alla revisione che gira in un altro processo di non mandare altre giornate."""
    row = direct_open(conn)
    if row is None:
        return False
    D.meta_set(conn, STOP_KEY, row["id"])
    conn.commit()
    return True


def cancel(conn, cfg: dict, *, client=None) -> str | None:
    """Ferma il lotto in corso: quello già fatto si applica al prossimo giro, il resto torna da rivedere."""
    row = in_flight(conn)
    if row is None:
        return None
    sdk = _sdk()
    client = client or make_client(cfg)
    try:
        client.messages.batches.cancel(row["id"])
    except (TypeError, sdk.AnthropicError) as exc:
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
    except (TypeError, sdk.AnthropicError) as exc:
        raise _api_error(exc) from exc
    return apply_results(conn, row["id"], results)


def _totals() -> dict:
    return {"done": 0, "changed": 0, "fixes": 0, "doubts": 0, "skipped": 0, "stale": 0, "redone": 0,
            "rejected": 0, "omitted": 0, "failed": 0, "retry": 0}


def _outcome(tot: dict) -> str:
    return (f"{tot['done']} rivisti ({tot['changed']} con il testo sistemato: {tot['fixes']} correzioni, "
            f"{tot['doubts']} dubbi)" + (f", {tot['failed']} non riusciti" if tot["failed"] else "")
            + (f", {tot['retry']} da rimandare" if tot["retry"] else ""))


def _apply_message(conn, chat_id: int, nmap: dict, msg, model: str, tot: dict) -> None:
    """Applica la risposta di Claude per un giorno (dal lotto o da una richiesta diretta). Quello
    che non si può usare si rimanda al prossimo giro, fino a MAX_TRIES tentativi."""
    data, why = None, {"refusal": "Claude non ha voluto rivedere questo giorno",
                       "max_tokens": "La risposta di Claude è stata troncata",
                       "schema_enforcement_failed": "Risposta di Claude fuori formato"}.get(msg.stop_reason)
    if why is None and (data := _parse(msg)) is None:
        why = "Risposta di Claude illeggibile"
    if why is not None:
        res = _retry_or_fail(conn, chat_id, nmap.values(), why)
    else:
        res = apply_day(conn, chat_id, nmap, data, model)
    for k, v in res.items():
        tot[k] += v


class _Left(Exception):
    """Risposta lasciata a metà: chi l'ha chiesta non vuole più aspettarla."""


class _Stop:
    """Ctrl-C mentre Claude rivede. La prima volta non parte più nessuna giornata e si aspettano
    quelle già mandate, che si pagano comunque; la seconda si lasciano anche quelle."""

    def __init__(self) -> None:
        self.hits = 0
        self.now = threading.Event()
        self.old = None

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            self.old = signal.signal(signal.SIGINT, self._hit)
        return self

    def _hit(self, *_) -> None:
        self.hits += 1
        if self.hits > 1:
            self.now.set()

    def __exit__(self, *exc) -> bool:
        if self.old is not None:
            signal.signal(signal.SIGINT, self.old)
        return False


def review_now(conn, cfg: dict, days: list[str], *, client=None, model: str | None = None,
               on_day=None, on_stop=None) -> dict | None:
    """Manda subito i giorni a Claude, WORKERS alla volta, e applica ogni risposta appena arriva.
    None se non c'è niente da rivedere. «on_day(giorno, totali)» dopo ogni giornata.

    Si può fermare con Ctrl-C («stopped» = «tasto») o con «review --cancel» da un altro Terminale
    («comando»): quello che non è partito torna da rivedere e non si paga. «on_stop(quante)» dice
    quante giornate già mandate si stanno aspettando."""
    if in_flight(conn) is not None:
        raise ReviewError("C'è ancora un lotto della revisione in blocco in corso: si raccoglie prima quello.")
    recover_interrupted(conn)
    reqs = build_requests(conn, cfg, days, model)
    if not reqs:
        return None
    sdk = _sdk()
    client = client or make_client(cfg)
    model = reqs[0]["params"]["model"]
    chat_id = _chat_id(conn)
    rid = DIRECT_PREFIX + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    notes = sum(len(r["targets"]) for r in reqs)
    conn.execute("INSERT INTO review_batches (id, model, created_at, days, notes, chars, targets) "
                 "VALUES (?, ?, ?, 0, 0, 0, ?)",
                 (rid, model, D.now_iso(), json.dumps({r["custom_id"]: r["targets"] for r in reqs})))
    _queue(conn, chat_id, reqs)
    conn.commit()
    log.info("Revisione: %d giorni (%d vocali) per %s", _n_days(reqs), notes, model)

    tot = _totals()
    usage = {"in": 0, "out": 0, "cache_w": 0, "cache_r": 0}
    answered: list[dict] = []     # richieste con una risposta: sono quelle che si pagano
    fatal = None                  # chiave, credito, accesso: inutile continuare
    stopped = None                # fermata da chi la usa: «tasto» o «comando»
    left = 0                      # giornate già mandate e lasciate a metà

    def record(ended: bool = False) -> float | None:
        """Il conto di quello che Claude ha già risposto, a ogni giornata: resta giusto anche se il
        programma si chiude di colpo, e le stime si basano solo su queste richieste."""
        cost = cost_usd(model, usage)
        text = _outcome(tot) + (f"; fermata, {left} giornate lasciate a metà (il loro costo non è nel conto)" if left
                                else "; fermata" if stopped else "")
        conn.execute("UPDATE review_batches SET days = ?, notes = ?, chars = ?, input_tokens = ?, output_tokens = ?, "
                     "cost_usd = ?, outcome = ?, ended_at = ? WHERE id = ?",
                     (_n_days(answered), sum(len(r["targets"]) for r in answered), sum(r["chars"] for r in answered),
                      usage["in"] + usage["cache_w"] + usage["cache_r"], usage["out"], cost or 0.0, text,
                      D.now_iso() if ended else None, rid))
        conn.commit()
        return cost

    with _Stop() as stop:
        def call(r):
            with client.messages.stream(**r["params"]) as stream:
                for _ in stream:                 # a ogni pezzo della risposta si può ancora smettere
                    if stop.now.is_set():
                        raise _Left
                return stream.get_final_message()

        ex = ThreadPoolExecutor(max_workers=WORKERS)
        futs = {ex.submit(call, r): r for r in reqs}
        todo = set(futs)

        def halt() -> None:                      # quelle già partite finiscono, le altre non partono
            for f in list(todo):
                if f.cancel():
                    todo.discard(f)

        try:
            while todo:
                ready, rest = wait(todo, timeout=0.5, return_when=FIRST_COMPLETED)
                todo.intersection_update(rest)
                for f in ready:
                    r = futs[f]
                    ids = list(r["targets"].values())
                    try:
                        msg = f.result()
                    except _Left:
                        left += 1                # torna da rivedere qui sotto, senza contare il tentativo
                        continue
                    except (TypeError, sdk.AnthropicError) as exc:
                        tot["retry"] += _requeue(conn, chat_id, ids)       # si riprova al prossimo giro
                        if not isinstance(exc, (sdk.RateLimitError, sdk.APIConnectionError, sdk.InternalServerError)):
                            fatal = fatal or exc
                            halt()
                        conn.commit()
                        continue
                    except Exception:  # noqa: BLE001 — errore mai visto: conta come tentativo, le altre giornate vanno avanti
                        log.exception("Richiesta a Claude per il %s non riuscita", r["day"])
                        for k, v in _retry_or_fail(conn, chat_id, ids, "Richiesta a Claude non riuscita").items():
                            tot[k] += v
                        conn.commit()
                        continue
                    before = dict(tot)
                    answered.append(r)
                    _add_usage(usage, msg.usage)
                    try:
                        _apply_message(conn, chat_id, r["targets"], msg, model, tot)
                    except Exception:  # noqa: BLE001 — una risposta strana non ferma le altre giornate
                        log.exception("Risposta di Claude per il %s non applicata", r["day"])
                        conn.rollback()
                        tot.update(before)
                        for k, v in _retry_or_fail(conn, chat_id, ids, "Risposta di Claude non applicabile").items():
                            tot[k] += v
                    record()
                    if on_day:
                        on_day(r["day"], tot)
                if stopped is None and (stop.hits or D.meta_get(conn, STOP_KEY) == rid):
                    stopped = "tasto" if stop.hits else "comando"
                    halt()
                    log.info("Revisione: fermata, %d giornate già mandate", len(todo))
                    if on_stop:
                        on_stop(len(todo))
        finally:
            stop.now.set()                       # un errore del programma: niente resta acceso a spendere
            ex.shutdown(wait=True, cancel_futures=True)
            for r in reqs:                       # giornate mai partite o lasciate a metà
                tot["retry"] += _requeue(conn, chat_id, list(r["targets"].values()))
            D.meta_set(conn, STOP_KEY, None)
            cost = record(ended=True)
    log.info("Revisione: finita — %s, costo %s", _outcome(tot), f"{cost:.2f} $" if cost is not None else "non stimato")
    if fatal is not None and not tot["done"]:
        raise _api_error(fatal) from fatal
    return {"ended": True, "id": rid, "model": model, "cost": cost, "usage": usage, "days": _n_days(answered),
            "stopped": stopped, "left": left, **tot}


def _retry_or_fail(conn, chat_id: int, ids, why: str) -> dict:
    """Vocali che Claude non ha rivisto (giornata rifiutata o troncata, vocale saltato, testo troppo
    diverso): tornano da rivedere e si rimandano al prossimo giro. Al terzo tentativo restano con il
    testo di Whisper e risultano non riusciti."""
    out = {"failed": 0, "retry": 0}
    for mid in ids:
        r = conn.execute("SELECT review_status, review_attempts FROM messages WHERE chat_id = ? AND id = ?",
                         (chat_id, mid)).fetchone()
        if r is None or r["review_status"] != "queued":
            continue
        final = (r["review_attempts"] or 0) >= MAX_TRIES
        conn.execute("UPDATE messages SET review_status = ?, review_error = ? WHERE chat_id = ? AND id = ?",
                     ("failed" if final else None, why, chat_id, mid))
        out["failed" if final else "retry"] += 1
    return out


def _requeue(conn, chat_id: int, ids: list, refund: bool = True) -> int:
    """Vocali mandati ma senza risposta: tornano da rivedere. Con «refund» il tentativo non conta
    (rete assente, credito finito, richiesta mai partita)."""
    back = "MAX(COALESCE(review_attempts, 0) - 1, 0)" if refund else "review_attempts"
    n = 0
    for mid in ids:
        n += conn.execute(f"UPDATE messages SET review_status = NULL, review_attempts = {back} "
                          "WHERE chat_id = ? AND id = ? AND review_status = 'queued'", (chat_id, mid)).rowcount
    if not refund:            # interrotti troppe volte di fila: basta, se no si ripagano a ogni giro
        for mid in ids:
            conn.execute("UPDATE messages SET review_status = 'failed', "
                         "review_error = 'La revisione si è interrotta più volte' WHERE chat_id = ? AND id = ? "
                         "AND review_status IS NULL AND review_attempts >= ?", (chat_id, mid, MAX_TRIES))
    return n


def _parse(message) -> dict | None:
    text = "".join(getattr(b, "text", "") for b in message.content if getattr(b, "type", "") == "text")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    out = {"dubbi": [x for x in data.get("dubbi") or [] if isinstance(x, dict)]}
    if isinstance(data.get("vocali"), list):          # testo scorrevole (da v0.6)
        out["vocali"] = [x for x in data["vocali"] if isinstance(x, dict)]
    else:                                             # solo le parole da correggere (fino a v0.5)
        out["correzioni"] = [x for x in data.get("correzioni") or [] if isinstance(x, dict)]
    return out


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
        tot = _totals()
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
                _add_usage(usage, res.result.message.usage)
                _apply_message(conn, chat_id, nmap, res.result.message, row["model"], tot)
            elif kind == "errored":
                inner = getattr(getattr(res.result, "error", None), "error", None)
                if "invalid_request" in str(getattr(inner, "type", "") or ""):
                    why = "Richiesta rifiutata dall'API: " + str(getattr(inner, "message", "") or "")[:200]
                    for k, v in _retry_or_fail(conn, chat_id, ids, why).items():
                        tot[k] += v
                else:            # errore temporaneo del servizio: si riprova al prossimo invio
                    tot["retry"] += _requeue(conn, chat_id, ids)
            else:                # canceled, expired
                tot["retry"] += _requeue(conn, chat_id, ids)
        for cid, nmap in targets.items():
            if cid not in seen:
                tot["retry"] += _requeue(conn, chat_id, list(nmap.values()))
        cost = cost_usd(row["model"], usage, batch=True)
        outcome = _outcome(tot)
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
    (si parte sempre dalla trascrizione di Whisper, che resta com'era).

    La risposta ha il testo rivisto di ogni vocale («vocali», da v0.6) oppure, nelle risposte
    di prima, solo le parole da correggere («correzioni»)."""
    rewrite = "vocali" in data
    texts: dict = {}
    for v in data.get("vocali") or []:
        if isinstance(v.get("testo"), str):
            texts[str(v.get("n"))] = v["testo"]
    fixes, doubts = defaultdict(list), defaultdict(list)
    for c in data.get("correzioni") or []:
        fixes[str(c.get("n"))].append(c)
    for d in data.get("dubbi") or []:
        doubts[str(d.get("n"))].append(d)
    st = {"done": 0, "changed": 0, "fixes": 0, "doubts": 0, "skipped": 0, "stale": 0, "redone": 0,
          "rejected": 0, "omitted": 0, "failed": 0, "retry": 0}
    api = expect == "queued"                     # dall'API: quello che manca si rimanda da solo
    now = D.now_iso()
    for num, mid in nmap.items():
        r = conn.execute("SELECT transcript, review_status, review_model, review_mode FROM messages "
                         "WHERE chat_id = ? AND id = ?", (chat_id, mid)).fetchone()
        again = r is not None and redo is not None and r["review_status"] == "done" and r["review_model"] == redo
        if r is None or (r["review_status"] != expect and not again):   # ritrascritto o già rivisto nel frattempo
            st["stale"] += 1
            continue
        if sha is not None and sha.get(str(mid)) != _sha(r["transcript"]):
            st["stale"] += 1
            continue
        orig = r["transcript"] or ""
        if rewrite:
            if num not in texts:                     # Claude l'ha saltato: non è rivisto, resta da rivedere
                st["omitted"] += 1
                if api:
                    for k, v in _retry_or_fail(conn, chat_id, [mid], SKIPPED).items():
                        st[k] += v
                continue
            e = apply_rewrite(orig, texts[num], doubts.get(num, []))
            if e is None:                            # troppo diverso dal vocale: non ci si fida
                st["rejected"] += 1
                if api:
                    for k, v in _retry_or_fail(conn, chat_id, [mid], REJECTED).items():
                        st[k] += v
                elif not again:
                    conn.execute("UPDATE messages SET review_status = 'failed', review_error = ?, review_model = ?, "
                                 "reviewed_at = ? WHERE chat_id = ? AND id = ?",
                                 (REJECTED, model, now, chat_id, mid))
                continue
        else:
            e = apply_edits(orig, fixes.get(num, []), doubts.get(num, []))
        new_text = e.text if e.text not in (orig, orig.strip()) else None
        conn.execute("UPDATE messages SET review_status = 'done', review_text = ?, review_marks = ?, "
                     "review_fixes = ?, review_doubts = ?, review_model = ?, review_error = NULL, reviewed_at = ?, "
                     "review_mode = ? WHERE chat_id = ? AND id = ?",
                     (new_text, json.dumps(e.marks, ensure_ascii=False) if e.marks else None,
                      e.fixes, e.doubts, model, now, MODE if rewrite else None, chat_id, mid))
        if again and not (rewrite and r["review_mode"] != MODE):   # con le regole di prima conta come nuova
            st["redone"] += 1
            continue
        st["done"] += 1
        st["changed"] += 1 if new_text else 0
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
   {"vocali": [{"n": 3, "testo": "…il testo rivisto completo del vocale…"}],
    "dubbi": [{"n": 3, "testo": "…", "nota": "…"}]}
   con un elemento in «vocali» per ogni vocale segnato «DA RIVEDERE» (e «dubbi» vuoto se non
   ce ne sono).

«n» è il numero tra parentesi quadre di un vocale segnato «DA RIVEDERE»: gli altri messaggi
servono solo come contesto. Nei dubbi «testo» va copiato carattere per carattere dal tuo testo
rivisto. Il file deve essere JSON valido: dentro le stringhe gli a capo si scrivono \\n e le
virgolette doppie \\" (le virgolette «» si scrivono come sono). Non modificare nessun altro file.

## Istruzioni

{system}
"""


def _sha(text: str | None) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:16]


def export_days(conn, cfg: dict, days: list[str], out_dir, redo: bool = False) -> dict:
    """Scrive in «out_dir» i giorni da rivedere con Claude Code, le istruzioni e la mappa dei vocali.
    Con «redo» ci sono anche i vocali rivisti da Claude Code con le regole di prima."""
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
                            f"AND transcript_status = 'done' AND {TODO_REDO if redo else TODO}",
                            (chat_id, day)).fetchall()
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
    if not isinstance(data, dict) or not isinstance(data.get("dubbi"), list):
        return None

    def ok(x, keys) -> bool:
        return isinstance(x, dict) and isinstance(x.get("n"), int) and not isinstance(x.get("n"), bool) \
            and all(isinstance(x.get(k), str) for k in keys)

    if not all(ok(d, ("testo", "nota")) for d in data["dubbi"]):
        return None
    if isinstance(data.get("vocali"), list):                    # testo scorrevole (da v0.6)
        if not all(ok(v, ("testo",)) for v in data["vocali"]):
            return None
        return {"vocali": data["vocali"], "dubbi": data["dubbi"]}
    if isinstance(data.get("correzioni"), list) \
            and all(ok(c, ("originale", "corretto", "motivo")) for c in data["correzioni"]):
        return {"correzioni": data["correzioni"], "dubbi": data["dubbi"]}   # solo parole (fino a v0.5)
    return None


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
          "unknown": 0, "updated": 0, "redone": 0, "same": 0, "rejected": 0, "omitted": 0,
          "missing": [], "invalid": []}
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
            st["unknown"] += sum(1 for x in data.get("vocali", []) + data.get("correzioni", []) + data["dubbi"]
                                 if str(x["n"]) not in nums)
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
            for k in ("done", "changed", "fixes", "doubts", "skipped", "stale", "redone", "rejected", "omitted"):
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


# ── Testo rivisto (da v0.6): confronto con la trascrizione di Whisper ───────
# Claude restituisce il testo intero; qui lo si confronta con quello di Whisper parola per
# parola, senza badare a maiuscole e punteggiatura, e si segnano le parole cambiate, con quello
# che aveva scritto Whisper. I suoni di esitazione e le ripetizioni tolti non si segnano.

_WORD = re.compile(r"\S+\s*")
_FILLER = re.compile(r"e+h+m*|e{2,}|e+m+|u+h+m*|u+m+|h*m{2,}|hm+|mh+")


@dataclass
class _Unit:
    a: int        # inizio nel testo
    b: int        # fine, spazi dopo compresi
    key: str      # la parola per il confronto: minuscola, senza punteggiatura


def _key(word: str) -> str:
    return re.sub(r"[^\w']", "", word.lower().replace("’", "'")).strip("'")


def _units(text: str) -> list[_Unit]:
    """Le parole del testo; la punteggiatura staccata («—», «…») va con la parola prima."""
    out: list[_Unit] = []
    lead = None
    for m in _WORD.finditer(text):
        k = _key(m.group())
        if not k:
            if out:
                out[-1].b = m.end()
            elif lead is None:
                lead = m.start()
            continue
        out.append(_Unit(m.start() if lead is None else lead, m.end(), k))
        lead = None
    return out


def _core(text: str, a: int, b: int) -> tuple[int, int]:
    """Il pezzo tra la prima e l'ultima lettera: spazi e punteggiatura intorno restano fuori."""
    x, y = a, b
    while x < y and not text[x].isalnum():
        x += 1
    while y > x and not (text[y - 1].isalnum() or (text[y - 1] in "'’" and y - 2 >= x and text[y - 2].isalnum())):
        y -= 1
    if x < y:
        return x, y
    return a, a + len(text[a:b].rstrip())


def _clean(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+\n", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _silent(keys: list[str], i1: int, i2: int) -> bool:
    """Parole tolte da non segnare: esitazioni (ehm, mmm) e ripetizioni («il il», «par… parlavo»)."""
    n = i2 - i1
    gone = keys[i1:i2]
    if keys[i2:i2 + n] == gone or keys[max(0, i1 - n):i1] == gone:
        return True

    def one(p: int) -> bool:
        k = keys[p]
        prev = keys[p - 1] if p > 0 else ""
        nxt = keys[p + 1] if p + 1 < len(keys) else ""
        return bool(_FILLER.fullmatch(k)) or k in (prev, nxt) or (len(k) >= 2 and nxt.startswith(k))
    return all(one(p) for p in range(i1, i2))


def _loops(keys: list[str]) -> set[int]:
    """Le parole ripetute in giro da Whisper («grazie grazie grazie…», una frase detta dieci volte di
    fila): le posizioni delle copie dopo la prima. Tolte non contano come testo perso, né si segnano."""
    out: set[int] = set()
    i, n = 0, len(keys)
    while i < n:
        best_m, best_r = 0, 0
        for m in range(1, 13):
            if i + 3 * m > n:
                break
            r = 1
            while keys[i + r * m:i + (r + 1) * m] == keys[i:i + m]:
                r += 1
            if r >= (4 if m == 1 else 3) and m * (r - 1) > best_m * (best_r - 1):
                best_m, best_r = m, r
        if best_m:
            out.update(range(i + best_m, i + best_m * best_r))
            i += best_m * best_r
        else:
            i += 1
    return out


def apply_rewrite(original: str, revised: str, doubts: list[dict]) -> Edited | None:
    """Il testo rivisto da Claude con le parole cambiate rispetto a Whisper segnate.

    None se è troppo diverso dal vocale per fidarsi (riscritto, riassunto, allungato): troppe
    parole di Whisper cambiate o tolte, oppure troppe aggiunte."""
    text = _clean(revised)
    ou, ru = _units(original), _units(text)
    ok, rk = [u.key for u in ou], [u.key for u in ru]
    if not ru:
        return Edited(original, None, 0, 0, len(doubts)) if all(_FILLER.fullmatch(k) for k in ok) else None
    loops = _loops(ok)                   # le ripetizioni in giro di Whisper
    spans: list[list[int]] = []          # [r1, r2, o1, o2]: parole r1..r2 del testo nuovo al posto di o1..o2
    lost = added = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, ok, rk, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        t1, t2 = i1, i2                    # senza le esitazioni ai bordi, che non si segnano
        while t1 < t2 and _FILLER.fullmatch(ok[t1]):
            t1 += 1
        while t2 > t1 and _FILLER.fullmatch(ok[t2 - 1]):
            t2 -= 1
        if j1 == j2 and (t1 == t2 or _silent(ok, i1, i2) or all(p in loops for p in range(t1, t2))):
            continue
        lost += sum(1 for p in range(t1, t2) if p not in loops)
        added += j2 - j1
        if j1 < j2 and t1 < t2:            # parole cambiate
            spans.append([j1, j2, t1, t2])
        elif j1 > 0:                       # parole aggiunte o tolte: si segnano con quella prima…
            spans.append([j1 - 1, j2, i1 - 1, t2 if j1 == j2 else i1])
        else:                              # …oppure, all'inizio, con quella dopo
            spans.append([0, min(j2 + 1, len(ru)), t1 if j1 == j2 else i2, min(i2 + 1, len(ou))])
    n = len(ou) - len(loops)
    if lost > max(6, 0.6 * n) or added > max(6, 0.5 * n) or (n >= 20 and len(ru) < 0.55 * n):
        return None                        # riscritto, allungato o riassunto
    merged: list[list[int]] = []
    for s in sorted(spans):
        if merged and s[0] <= merged[-1][1]:            # si toccano: un pezzo solo
            m = merged[-1]
            m[1], m[2], m[3] = max(m[1], s[1]), min(m[2], s[2]), max(m[3], s[3])
        else:
            merged.append(list(s))
    fixes = []
    for r1, r2, o1, o2 in merged:
        a, b = _core(text, ru[r1].a, ru[r2 - 1].b)
        oa, ob = _core(original, ou[o1].a, ou[o2 - 1].b) if o2 > o1 else (0, 0)
        fixes.append((a, b, {"t": text[a:b], "o": original[oa:ob]}))

    out: list[tuple] = []
    skipped = 0

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e, _ in out)

    for d in doubts:                       # i dubbi prima: dove Claude non è sicuro conta quello
        places = [p for p in _occurrences(text, str(d.get("testo") or "")) if free(*p)]
        if not places:
            skipped += 1
            continue
        for a, b in places:
            note = str(d.get("nota") or "").strip()
            was = [f[2]["o"] for f in fixes if f[0] < b and f[1] > a and f[2]["o"]]
            if was:                        # parole cambiate nel pezzo incerto: si dice che cosa c'era
                note = (note + " " if note else "") + "(Whisper aveva scritto «" + " … ".join(was) + "»)"
            out.append((a, b, {"t": text[a:b], "d": note}))
    out += [f for f in fixes if free(f[0], f[1])]
    if not out:
        return Edited(text, [text] if text != original.strip() else None, 0, 0, skipped)
    out.sort(key=lambda s: s[0])
    marks: list = []
    pos = 0
    for a, b, piece in out:
        if a > pos:
            marks.append(text[pos:a])
        marks.append(piece)
        pos = b
    if pos < len(text):
        marks.append(text[pos:])
    nf = sum(1 for *_, p in out if "o" in p)
    return Edited(text, marks, nf, len(out) - nf, skipped)


# ── Riepilogo ───────────────────────────────────────────────────────────────

def counts(conn) -> dict:
    r = conn.execute(
        """SELECT COALESCE(SUM(transcript_status = 'done'), 0)                          AS transcribed,
                  COALESCE(SUM(review_status = 'done'), 0)                              AS done,
                  COALESCE(SUM(review_status = 'queued'), 0)                            AS queued,
                  COALESCE(SUM(review_status = 'failed'), 0)                            AS failed,
                  COALESCE(SUM(review_status = 'done' AND review_text IS NOT NULL), 0)  AS changed,
                  COALESCE(SUM(review_fixes), 0)                                        AS fixes,
                  COALESCE(SUM(review_doubts), 0)                                       AS doubts,
                  COALESCE(SUM(review_status = 'done' AND COALESCE(review_mode, '') != 'profonda'), 0) AS old
           FROM messages""").fetchone()
    out = {k: r[k] for k in r.keys()}
    b = conn.execute("SELECT COUNT(*), COALESCE(SUM(cost_usd), 0) FROM review_batches").fetchone()
    out["batches"], out["cost_usd"] = b[0], b[1]
    return out
