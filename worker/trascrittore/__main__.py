"""Riga di comando del Trascrittore.

    ./trascrittore login        primo accesso a Telegram e scelta della chat (interattivo)
    ./trascrittore chats        elenca le conversazioni dell'account
    ./trascrittore sync         scarica messaggi nuovi e vocali
    ./trascrittore transcribe   trascrive i vocali in attesa
    ./trascrittore publish      aggiorna la web-app sul server
    ./trascrittore backup       copia subito l'archivio sul server
    ./trascrittore restore      riporta l'archivio dal backup sul server (es. su un Mac nuovo)
    ./trascrittore review       revisione delle trascrizioni con Claude (stima, invio, risultati)
    ./trascrittore run          ciclo completo (sync → trascrizione → revisione → backup → pubblicazione)
    ./trascrittore status       riepilogo dell'archivio
    ./trascrittore retry        rimette in coda i vocali (e le revisioni) non riusciti

Il servizio di macOS (launchd) lancia ogni ora «run --if-due»: l'aggiornamento parte una
volta al giorno, dopo l'ora indicata in daily_time, appena il Mac è acceso e sveglio.
A ogni giro raccoglie le revisioni di Claude arrivate e, se review.enabled è attivo, manda
in revisione i giorni nuovi. Alla fine, se l'archivio è cambiato, ne carica una copia sul server.
"""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import getpass
import json
import logging
import logging.handlers
import os
import re
import sqlite3
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from . import config as C
from . import db as D

log = logging.getLogger("trascrittore")


# ── Infrastruttura ──────────────────────────────────────────────────────────

def setup_logging(verbose: bool = False) -> None:
    C.ensure_dirs()
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.handlers.RotatingFileHandler(C.LOG_DIR / "trascrittore.log", maxBytes=5_000_000,
                                              backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%H:%M:%S"))
    root.addHandler(sh)
    for noisy in ("telethon", "httpx", "httpcore", "huggingface_hub", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


class AlreadyRunning(RuntimeError):
    pass


@contextmanager
def run_lock():
    C.ensure_dirs()
    fh = open(C.DATA_DIR / "run.lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        fh.close()
        raise AlreadyRunning("un'altra esecuzione è già in corso")
    try:
        yield
    finally:
        fcntl.flock(fh, fcntl.LOCK_UN)
        fh.close()


def notify(cfg: dict, message: str) -> None:
    if not cfg.get("notify"):
        return
    script = f"display notification {json.dumps(message, ensure_ascii=False)} with title \"Trascrittore\""
    try:
        subprocess.run(["osascript", "-e", script], timeout=10, capture_output=True)
    except Exception:  # noqa: BLE001
        pass


def _notify_throttled(conn, cfg: dict, kind: str, message: str) -> None:
    """Notifica macOS, al massimo una ogni 12 ore per ogni tipo di problema: un errore che dura (per
    esempio il credito finito) non deve nascondere un backup che non riesce."""
    key = "notice:" + kind
    last = D.meta_get(conn, key)
    if last and datetime.fromisoformat(last) > datetime.now(timezone.utc) - timedelta(hours=12):
        return
    D.meta_set(conn, key, D.now_iso())
    conn.commit()
    notify(cfg, message)


# Ogni parte del giro ha il suo errore, che resta finché quella parte non riesce di nuovo: lo
# mostrano «status» e la web-app (tranne quello di pubblicazione, che lì non può arrivare).
ERRORS = {"telegram": "last_error", "trascrizione": "transcribe_error", "revisione": "review_error",
          "backup": "backup_error", "pubblicazione": "publish_error"}


def record_error(conn, cfg: dict, kind: str, message: str, notice: str | None = None) -> None:
    """Segna l'errore e avvisa (con «notice», se serve una frase diversa)."""
    D.meta_set(conn, ERRORS[kind], message)
    D.meta_set(conn, ERRORS[kind] + "_at", D.now_iso())
    conn.commit()
    _notify_throttled(conn, cfg, kind, notice or message)


def clear_error(conn, kind: str) -> bool:
    """Il problema è passato (se torna, si avvisa subito). True se c'era un errore."""
    had = bool(D.meta_get(conn, ERRORS[kind]))
    for k in (ERRORS[kind], ERRORS[kind] + "_at", "notice:" + kind):
        D.meta_set(conn, k, None)
    conn.commit()
    return had


def mark_dirty(conn) -> None:
    """C'è qualcosa di nuovo da pubblicare."""
    D.meta_set(conn, "publish_pending", "1")
    conn.commit()


def sync_due(conn, cfg: dict) -> bool:
    last = D.meta_get(conn, "last_sync_at")
    if not last:
        return True
    tz = ZoneInfo(cfg["timezone"])
    now = datetime.now(tz)
    hh, mm = (int(x) for x in (cfg.get("daily_time") or "06:00").split(":"))
    slot = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if now < slot:
        slot -= timedelta(days=1)
    return datetime.fromisoformat(last).astimezone(tz) < slot


# ── Comandi ─────────────────────────────────────────────────────────────────

def cmd_login(args) -> int:
    from telethon import utils
    from . import telegram_sync as T

    cfg = C.load()
    tg = cfg["telegram"]
    if not tg.get("api_id") or not tg.get("api_hash"):
        print(
            "\nServono le credenziali API di Telegram (si creano una sola volta):\n"
            "  1. apri https://my.telegram.org e accedi con il tuo numero\n"
            "  2. «API development tools» → crea un'app (es. titolo «Trascrittore»,\n"
            "     nome breve «trascrittore», piattaforma Desktop)\n"
            "  3. copia qui sotto «App api_id» e «App api_hash»\n"
            "Restano solo in config.local.json su questo Mac (mai in git).\n")
        api_id = input("api_id: ").strip()
        if not api_id.isdigit():
            print("api_id deve essere un numero.")
            return 2
        api_hash = getpass.getpass("api_hash (non viene mostrato mentre scrivi): ").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", api_hash):
            print("api_hash deve essere una stringa di 32 caratteri esadecimali.")
            return 2
        C.save_user_values({"telegram": {"api_id": int(api_id), "api_hash": api_hash}})
        cfg = C.load()
    if not cfg["telegram"].get("chat_id") and not cfg["telegram"].get("chat_title"):
        title = input("Nome della chat Telegram da archiviare (anche solo una parte): ").strip()
        if not title:
            print("Serve il nome della chat.")
            return 2
        C.save_user_values({"telegram": {"chat_title": title}})
        cfg = C.load()

    def choose(candidates):
        print("\nPiù chat corrispondono al nome cercato:")
        for i, d in enumerate(candidates, 1):
            print(f"  {i}. {d.name}  (id {d.id})")
        sel = input("Numero della chat da archiviare: ").strip()
        return candidates[int(sel) - 1] if sel.isdigit() and 1 <= int(sel) <= len(candidates) else None

    async def go() -> int:
        client = T.make_client(cfg)
        await client.start(
            phone=lambda: input("Numero di telefono dell'account Telegram (es. +39 333 1234567): "),
            code_callback=lambda: input("Codice ricevuto nell'app Telegram: "),
            password=lambda: getpass.getpass("Password della verifica in due passaggi: "),
        )
        try:
            me = await client.get_me()
            print(f"\n✔ Accesso effettuato come {utils.get_display_name(me)}")
            try:
                entity, chat_id, title = await T.find_chat(client, cfg, choose=choose)
            except T.ChatNotFound as exc:
                print(f"\n✖ {exc}")
                return 1
            C.save_user_values({"telegram": {"chat_id": chat_id, "chat_title": title}})
            print(f"✔ Chat da archiviare: «{title}» (id {chat_id})")
            print("\nTutto pronto. Il primo aggiornamento scarica la chat dal "
                  f"{date.fromisoformat(cfg['start_date']).strftime('%d/%m/%Y')} a oggi.")
            return 0
        finally:
            T.protect_session_file()
            await client.disconnect()

    rc = asyncio.run(go())
    if rc == 0:
        offer_autostart()
    return rc


LAUNCHD_PLIST = Path.home() / "Library" / "LaunchAgents" / "it.cittadinodelmondo.trascrittore.plist"


def offer_autostart() -> None:
    """Dopo il primo accesso: propone di attivare subito il servizio giornaliero di macOS."""
    if LAUNCHD_PLIST.exists():
        print("L'aggiornamento automatico è già attivo: riparte da solo entro un'ora "
              "(subito con «./trascrittore run»).")
        return
    ans = input("\nAttivo adesso l'aggiornamento automatico giornaliero? "
                "Il primo giro parte subito e scarica tutto l'archivio. [S/n] ").strip().lower()
    if ans in ("", "s", "si", "sì", "y", "yes"):
        subprocess.run(["/bin/bash", str(C.ROOT / "scripts" / "install_launchd.sh")], check=False)
        print("Avanzamento: «./trascrittore status» oppure il log in data/logs/trascrittore.log")
    else:
        print("Quando vuoi: scripts/install_launchd.sh")


def cmd_chats(args) -> int:
    from . import telegram_sync as T

    cfg = C.load()

    async def go() -> int:
        client = T.make_client(cfg)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise T.NotAuthorized("Prima esegui «./trascrittore login».")
            for d in await T.list_dialogs(client, limit=args.limit):
                tipo = "gruppo" if d.is_group else ("canale" if d.is_channel else "privata")
                print(f"{d.id:>16}  {tipo:<8} {d.name}")
            return 0
        finally:
            await client.disconnect()

    return asyncio.run(go())


def do_sync(conn, cfg: dict, since: datetime | None = None, downloads_only: bool = False):
    from . import telegram_sync as T

    t0 = time.monotonic()
    stats = asyncio.run(T.sync(conn, cfg, since=since, downloads_only=downloads_only))
    log.info("Telegram: %s (in %.0fs)", stats, time.monotonic() - t0)
    return stats


def missing_downloads(conn, rounds: int = 0) -> int:
    """Vocali ancora da scaricare da Telegram, contando quelli non riusciti in almeno «rounds» giri."""
    return conn.execute("SELECT COUNT(*) FROM messages WHERE media_status = 'pending' AND media_attempts >= ?",
                        (rounds,)).fetchone()[0]


def check_quiet(conn, cfg: dict) -> None:
    """Dopo un aggiornamento riuscito: da troppi giorni non arriva nessun messaggio? Può essere un
    silenzio vero, ma anche una chat che non si legge più (gruppo cambiato, account uscito)."""
    limit = int(cfg.get("quiet_days") or 0)
    last = conn.execute("SELECT MAX(ts) FROM messages WHERE kind <> 'service'").fetchone()[0]
    days = int((time.time() - last) // 86400) if last else 0
    if limit and days >= limit:
        D.meta_set(conn, "quiet_days", str(days))
        conn.commit()
        _notify_throttled(conn, cfg, "silenzio", f"Da {days} giorni non arrivano messaggi nuovi. Se nel gruppo "
                                                 "avete scritto, il Trascrittore non li sta ricevendo.")
    else:
        D.meta_set(conn, "quiet_days", None)
        D.meta_set(conn, "notice:silenzio", None)
        conn.commit()


def do_transcribe(conn, cfg: dict, can_publish: bool) -> bool:
    """Trascrive la coda a blocchi e intanto aggiorna la web-app."""
    from . import transcribe as W

    every = float(cfg["publish"].get("every_minutes") or 20) * 60
    transcriber = W.Transcriber(cfg["transcription"])
    failed = 0
    try:
        while True:
            stats = W.run_pending(conn, cfg, budget_secs=every, transcriber=transcriber)
            log.info("Whisper: %s", stats)
            failed += stats.failed
            if stats.total:
                mark_dirty(conn)
            if not stats.more:
                break
            if can_publish:
                do_publish(conn, cfg)
    except Exception as exc:  # noqa: BLE001 — la coda resta com'è: backup e pubblicazione si fanno lo stesso
        if isinstance(exc, W.WhisperBroken):
            log.error("%s", exc)
        else:
            log.exception("Trascrizione interrotta")
        message = str(exc) or type(exc).__name__
        record_error(conn, cfg, "trascrizione", message,
                     notice=f"I vocali nuovi non si trascrivono: riprovo a ogni giro. {message}")
        mark_dirty(conn)
        return False
    if failed:
        _notify_throttled(conn, cfg, "vocali", ("1 vocale non si riesce" if failed == 1 else f"{failed} vocali non si "
                          "riescono") + " a trascrivere: nella web-app risulta non riuscito.")
    return True


def do_publish(conn, cfg: dict) -> bool:
    from . import publish as P

    try:
        P.publish(conn, cfg)
    except (P.PublishError, OSError, sqlite3.Error) as exc:
        message = str(exc) if isinstance(exc, P.PublishError) else f"Pubblicazione non riuscita: {exc}"
        log.error("%s", message)
        record_error(conn, cfg, "pubblicazione", message)
        return False
    clear_error(conn, "pubblicazione")
    D.meta_set(conn, "publish_pending", None)
    conn.commit()
    return True


def do_backup(conn, cfg: dict) -> bool:
    from . import backup as B

    try:
        B.run(conn, cfg)
    except (B.BackupError, OSError, sqlite3.Error) as exc:
        message = str(exc) if isinstance(exc, B.BackupError) else f"Backup sul server non riuscito: {exc}"
        log.error("%s", message)
        record_error(conn, cfg, "backup", message)
        return False
    clear_error(conn, "backup")
    return True


def sync_web_settings(conn, cfg: dict, force: bool = False) -> dict | None:
    """Prende dalla web-app (pagina Impostazioni) chiave, modello, effort e revisione automatica.
    Se la chiave o il modello sono cambiati li prova, gratis, e rimanda l'esito alla pagina.
    Torna l'esito della prova, se l'ha fatta."""
    from . import review as R
    from . import web_settings as W

    if not W.apply(cfg, W.fetch(cfg)):
        return None
    rv = cfg["review"]
    if conn is not None and W.remember(conn, cfg):
        mark_dirty(conn)                                # la pagina mostra stime e vocali rimasti indietro
    known = json.loads((conn is not None and D.meta_get(conn, "review_models")) or "[]")
    if rv.get("unreadable_fp"):
        log.error("%s", W.UNREADABLE)
        result = {"key_fp": rv["unreadable_fp"], "model": rv["model"], "checked_at": D.now_iso(), "ok": False,
                  "model_name": None, "error": W.UNREADABLE, "models": known}
        W.push_check(cfg, result)
        return result
    if not rv.get("api_key"):
        return None
    fp = W.key_fp(rv["api_key"])
    sig = f"{fp}:{rv['model']}:{D.now_iso()[:10]}"      # una volta al giorno: escono modelli nuovi
    if not force and conn is not None and D.meta_get(conn, "review_check_sig") == sig:
        return None
    result = {"key_fp": fp, "model": rv["model"], "checked_at": D.now_iso()}
    try:
        result.update(ok=True, model_name=R.check_access(cfg), error=None)
    except R.ReviewError as exc:
        result.update(ok=False, model_name=None, error=str(exc))
    try:                                                # i modelli tra cui scegliere nelle Impostazioni
        result["models"] = R.list_models(cfg)
        if conn is not None:
            D.meta_set(conn, "review_models", json.dumps(result["models"], ensure_ascii=False))
            conn.commit()
        listed = True
    except R.ReviewError as exc:                        # resta l'elenco di prima; si riprova al prossimo giro
        log.warning("Elenco dei modelli non letto: %s", exc)
        result["models"] = known
        listed = False
    log.info("Chiave della web-app provata: %s", "funziona" if result["ok"] else result["error"])
    if W.push_check(cfg, result) and result["ok"] and listed and conn is not None:
        D.meta_set(conn, "review_check_sig", sig)
        conn.commit()
    return result


def do_review(conn, cfg: dict) -> bool:
    """Revisione con Claude: applica i risultati arrivati e, se è attiva, manda i giorni nuovi."""
    from . import review as R

    failed = R.counts(conn)["failed"]
    try:
        if R.recover_interrupted(conn):          # la volta prima il Mac si è spento a metà
            mark_dirty(conn)
        if R.in_flight(conn) is None and not R.configured(cfg):
            if clear_error(conn, "revisione"):   # spenta: l'errore di prima non vale più
                mark_dirty(conn)
            return True
        client = R.make_client(cfg)
        res = R.collect(conn, cfg, client=client)
        if res and res.get("ended") and not res.get("already"):
            mark_dirty(conn)
        res = None
        if R.configured(cfg) and R.in_flight(conn) is None:
            days = R.pending_days(conn, cfg, first=cfg["review"].get("since") or None)
            if days:
                res = R.review_now(conn, cfg, days, client=client)
                if res and (res["done"] or res["failed"]):
                    mark_dirty(conn)
                if res and res["stopped"] == "tasto":      # Ctrl-C: si ferma tutto il giro
                    raise KeyboardInterrupt
        _check_review(conn, cfg, None if res and res.get("stopped") else res, R.counts(conn)["failed"] - failed)
    except Exception as exc:  # noqa: BLE001 — la revisione è un di più: backup e pubblicazione si fanno lo stesso
        if isinstance(exc, R.ReviewError):
            log.error("%s", exc)
        else:
            log.exception("Revisione interrotta")
        record_error(conn, cfg, "revisione", str(exc) if isinstance(exc, R.ReviewError)
                     else f"Revisione non riuscita: {exc}")
        mark_dirty(conn)      # la web-app lo segnala
        return False
    if clear_error(conn, "revisione"):
        mark_dirty(conn)
    return True


def _check_review(conn, cfg: dict, res: dict | None, failed: int) -> None:
    """Avvisa dei vocali che Claude non è riuscito a rivedere («failed» in questo giro) e di una
    revisione che non parte mai."""
    from . import review as R

    if failed > 0:
        _notify_throttled(conn, cfg, "vocali-non-rivisti",
                          ("1 vocale non rivisto" if failed == 1 else f"{failed} vocali non rivisti")
                          + f" da Claude dopo {R.MAX_TRIES} tentativi: resta il testo di Whisper.")
    waiting = D.meta_get(conn, "review_waiting_since")
    if not (res and res["retry"] and not res["done"] and not res["failed"]):
        if waiting:
            D.meta_set(conn, "review_waiting_since", None)
            conn.commit()
    elif not waiting:
        D.meta_set(conn, "review_waiting_since", D.now_iso())
        conn.commit()
    elif datetime.now(timezone.utc) - datetime.fromisoformat(waiting) > timedelta(hours=24):
        raise R.ReviewError("Da più di un giorno Claude non risponde: la revisione riprova a ogni giro.")


def cmd_sync(args) -> int:
    cfg = C.load()
    since = None
    if args.since:
        tz = ZoneInfo(cfg["timezone"])
        since = datetime.combine(date.fromisoformat(args.since), datetime.min.time(), tzinfo=tz)
    with run_lock():
        conn = D.connect(C.DB_PATH)
        do_sync(conn, cfg, since=since)
    return 0


def cmd_transcribe(args) -> int:
    from . import transcribe as W

    cfg = C.load()
    with run_lock():
        conn = D.connect(C.DB_PATH)
        try:
            stats = W.run_pending(conn, cfg, limit=args.limit)
        except W.WhisperBroken as exc:
            print(f"✖ {exc}\n  I vocali restano in coda.")
            return 1
        log.info("Whisper: %s", stats)
    return 0


def cmd_publish(args) -> int:
    cfg = C.load()
    with run_lock():
        conn = D.connect(C.DB_PATH)
        return 0 if do_publish(conn, cfg) else 1


def cmd_run(args) -> int:
    cfg = C.load()
    try:
        with run_lock():
            return _run(args, cfg)
    except AlreadyRunning:
        log.info("Già in esecuzione: salto questo giro.")
        return 0


def _run(args, cfg: dict) -> int:
    from . import telegram_sync as T
    from . import transcribe as W

    conn = D.connect(C.DB_PATH)
    if not args.if_due or sync_due(conn, cfg):
        try:
            do_sync(conn, cfg)
            clear_error(conn, "telegram")
            check_quiet(conn, cfg)
        except (T.NotAuthorized, T.ChatNotFound) as exc:
            log.error("%s", exc)
            record_error(conn, cfg, "telegram", str(exc))
        except Exception as exc:  # noqa: BLE001 — rete assente, Telegram irraggiungibile…
            log.exception("Aggiornamento da Telegram non riuscito")
            record_error(conn, cfg, "telegram", f"Aggiornamento da Telegram non riuscito: {exc}")
        mark_dirty(conn)      # anche un errore va pubblicato: la web-app lo mostra
    elif missing_downloads(conn):      # vocali rimasti indietro: si riprova a ogni giro, non una volta al giorno
        try:
            if do_sync(conn, cfg, downloads_only=True).downloaded:
                mark_dirty(conn)
        except Exception as exc:  # noqa: BLE001 — ci pensa il giro dopo; gli errori veri li segna quello del mattino
            log.warning("Vocali da riscaricare: %s", exc)
    if late := missing_downloads(conn, rounds=3):
        _notify_throttled(conn, cfg, "download", ("1 vocale non si scarica" if late == 1 else
                                                  f"{late} vocali non si scaricano") + " da Telegram: riprovo a ogni giro.")

    can_publish = bool(D.meta_get(conn, "chat_id"))
    if not W.pending_count(conn) or do_transcribe(conn, cfg, can_publish):
        if clear_error(conn, "trascrizione"):
            mark_dirty(conn)

    if can_publish:
        try:
            sync_web_settings(conn, cfg)
        except Exception:  # noqa: BLE001 — si riprova al prossimo giro
            log.exception("Impostazioni della web-app non lette")
        do_review(conn, cfg)

    from . import backup as B
    if can_publish and B.configured(cfg) and B.due(conn):
        do_backup(conn, cfg)
        mark_dirty(conn)      # la web-app mostra quando è stato fatto l'ultimo backup

    if can_publish and (args.publish or D.meta_get(conn, "publish_pending")):
        do_publish(conn, cfg)
    return 1 if any(D.meta_get(conn, k) for k in ERRORS.values()) else 0


def _running() -> bool:
    """Un altro processo sta facendo il giro (o una revisione) in questo momento."""
    try:
        with run_lock():
            return False
    except AlreadyRunning:
        return True


def cmd_status(args) -> int:
    cfg = C.load()
    if not C.DB_PATH.exists():
        print("Archivio non ancora creato: esegui «./trascrittore login» e poi «./trascrittore run».")
        return 0
    conn = D.connect(C.DB_PATH)
    c = D.counts(conn)
    tz = ZoneInfo(cfg["timezone"])

    def when(key: str) -> str:
        v = D.meta_get(conn, key)
        return datetime.fromisoformat(v).astimezone(tz).strftime("%d/%m/%Y %H:%M") if v else "mai"

    print(f"Trascrittore v{__version__} — chat «{D.meta_get(conn, 'chat_title') or cfg['telegram']['chat_title']}»")
    print(f"  periodo:        {c['first_day'] or '-'} → {c['last_day'] or '-'}")
    print(f"  messaggi:       {c['n']}")
    print(f"  vocali:         {c['n_voice']} ({c['voice_secs'] / 3600:.1f} ore di audio)")
    print(f"  trascritti:     {c['t_done']}  ·  senza parlato: {c['t_empty']}  ·  "
          f"in coda: {c['t_pending']}  ·  non riusciti: {c['t_failed']}")
    if c["m_pending"]:
        print(f"  da scaricare:   {c['m_pending']}")
    print(f"  ultimo sync:    {when('last_sync_at')}")
    print(f"  ultima pubblicazione: {when('last_publish_at')}")
    err = D.meta_get(conn, "last_error")
    if err:
        print(f"  ⚠ ultimo errore ({when('last_error_at')}): {err}")
    quiet = D.meta_get(conn, "quiet_days")
    if quiet:
        print(f"  ⚠ nessun messaggio nuovo da {quiet} giorni: se nel gruppo avete scritto, non stanno arrivando")
    terr = D.meta_get(conn, "transcribe_error")
    if terr:
        print(f"  ⚠ trascrizioni ferme ({when('transcribe_error_at')}): {terr}")
    perr = D.meta_get(conn, "publish_error")
    if perr:
        print(f"  ⚠ pubblicazione sul server non riuscita: {perr}")
    from . import backup as B
    if B.configured(cfg):
        try:
            where = f"sul server in ~/{B.remote_dir(cfg)}"
        except B.BackupError as exc:
            where = str(exc)
        print(f"  ultimo backup:  {when('last_backup_at')}  ({where})")
    berr = D.meta_get(conn, "backup_error")
    if berr:
        print(f"  ⚠ backup non riuscito ({when('backup_error_at')}): {berr}")
    from . import review as R
    rc = R.counts(conn)
    from . import web_settings as W
    web = json.loads(D.meta_get(conn, "web_review") or "null")     # impostazioni lette dalla web-app
    cfg = W.remembered(conn, cfg)
    if rc["batches"] or rc["done"] or R.configured(cfg):
        line = f"  revisione AI:   {rc['done']} di {rc['transcribed']} vocali rivisti"
        if rc["done"]:
            line += f" · {rc['fixes']} correzioni · {rc['doubts']} dubbi"
        print(line + f" · spesa finora {_usd(rc['cost_usd'])}")
        if rc["old"]:
            print(f"                  {rc['old']} rivisti con regole di prima, meno profonde: "
                  "si rifanno con «review --export --redo»")
        row = R.in_flight(conn)
        if row:
            sent = datetime.fromisoformat(row["created_at"]).astimezone(tz).strftime("%d/%m/%Y %H:%M")
            print(f"                  in corso: {row['days']} giorni ({row['notes']} vocali) mandati il {sent}")
        elif R.direct_open(conn) is not None:
            print("                  " + ("in corso adesso" if _running() else
                                          "interrotta a metà: riparte da sola al prossimo giro"))
        if rc["failed"]:
            print(f"                  non riusciti: {rc['failed']} (si rimettono in coda con «./trascrittore retry»)")
        rv = cfg["review"]
        print("                  revisione automatica dei giorni nuovi: "
              + (f"attiva{' dal ' + rv['since'] if rv.get('since') else ''}, {rv['model']}, effort {rv['effort']}"
                 if R.configured(cfg) else "spenta")
              + (" (dalla pagina Impostazioni)" if web else " (review.enabled)")
              + (" — manca la chiave: non parte" if web and rv.get("enabled") and not web.get("has_key") else ""))
    rerr = D.meta_get(conn, "review_error")
    if rerr:
        print(f"  ⚠ revisione non riuscita ({when('review_error_at')}): {rerr}")
    return 0


def _usd(value) -> str:
    return "non stimabile" if value is None else f"{value:.2f} $".replace(".", ",")


def _confirm(question: str) -> bool | None:
    """Chiede conferma nel Terminale. None se non c'è nessuno a cui chiederla (uno script, launchd)."""
    if not sys.stdin.isatty():
        return None
    return input(question).strip().lower() in ("s", "si", "sì", "y", "yes")


def _review_range(args) -> tuple[str | None, str | None]:
    if args.month:
        return f"{args.month}-01", f"{args.month}-31"
    return args.first, args.last


def cmd_review(args) -> int:
    from . import review as R

    cfg = C.load()
    if args.key:
        return _review_key(R)
    conn = D.connect(C.DB_PATH) if C.DB_PATH.exists() else None
    checked = None
    if not (args.export_cc or args.import_cc):
        checked = sync_web_settings(conn, cfg, force=args.check)    # chiave e modello della web-app
    if args.check:
        if checked is None:
            try:
                checked = {"ok": True, "model_name": R.check_access(cfg)}
            except R.ReviewError as exc:
                checked = {"ok": False, "error": str(exc)}
        if not checked["ok"]:
            print(f"✖ {checked['error']}")
            return 1
        print(f"✔ Claude risponde: l'accesso funziona (modello {checked['model_name']}).\n"
              "  Il credito si verifica solo con la prima revisione vera.")
        return 0
    if args.month and (args.first or args.last):
        print("Indica un mese (--month) oppure un periodo (--from/--to), non tutti e due.")
        return 2
    if conn is None:
        print("Archivio non ancora creato: prima «./trascrittore login» e «./trascrittore run».")
        return 1
    try:
        if R.direct_open(conn) is not None:      # sta girando adesso, oppure si è interrotta a metà
            try:
                with run_lock():
                    R.recover_interrupted(conn)
            except AlreadyRunning:
                if args.cancel and R.request_stop(conn):
                    print("Fermo la revisione in corso: non parte nessun'altra giornata. Quelle già mandate a Claude "
                          "(al massimo\n"
                          f"{R.WORKERS}) finiscono, perché si pagano comunque, e si salvano.")
                    if R.configured(cfg):
                        print("La revisione automatica è accesa: al prossimo giro riparte da dove si è fermata. "
                              "Per non farla ripartire\nspegnila nella pagina Impostazioni.")
                    return 0
                print("Adesso c'è una revisione in corso: finisce da sola tra poco. Per fermarla: "
                      "./trascrittore review --cancel")
                return 0
        if args.cancel:
            bid = R.cancel(conn, cfg)
            print("Nessuna revisione in corso." if bid is None else
                  "Revisione fermata: quello che Claude ha già fatto si applica al prossimo giro, "
                  "il resto torna da rivedere.")
            return 0
        cc_dir = Path(args.cc_dir).expanduser() if args.cc_dir else C.DATA_DIR / "claude-code"
        if args.import_cc:
            return _review_import(R, conn, cfg, cc_dir)
        if args.export_cc:
            first, last = _review_range(args)
            if not (first or last or args.all):
                print("Indica i giorni da esportare: --month AAAA-MM, --from/--to oppure --all.")
                return 2
            st = R.export_days(conn, cfg, R.pending_days(conn, cfg, first, last, redo=args.redo), cc_dir,
                               redo=args.redo)
            chars = f"{st['chars']:,}".replace(",", ".")
            print(f"✔ Esportati {st['days']} giorni ({st['notes']} vocali, {chars} caratteri) in {cc_dir}.\n"
                  "  Le istruzioni per Claude Code sono in ISTRUZIONI.md; le risposte vanno in risposte/.\n"
                  "  Poi: ./trascrittore review --import")
            return 0
        if R.in_flight(conn) is not None:
            return _review_collect(R, conn, cfg, args.wait)
        first, last = _review_range(args)
        if not (first or last or args.all):
            return _review_summary(R, conn, cfg, args.model)
        days = R.pending_days(conn, cfg, first, last)
        if not days:
            print("In questo periodo non c'è niente da rivedere (i vocali sono già rivisti, "
                  "oppure il giorno non è ancora finito).")
            return 0
        est = R.estimate(conn, cfg, days, args.model)
        print(f"Da rivedere: {est['days']} giorni, {est['notes']} vocali. Modello {est['model']}, "
              f"costo stimato {_usd(est['cost'])}" + ("" if est["measured"] else " (stima di massima)") + ".")
        if args.estimate:
            return 0
        if not args.yes:
            ok = _confirm("Li mando a Claude? Si pagano con il credito API di Anthropic. [s/N] ")
            if not ok:
                print("Non ho mandato niente." if ok is False else
                      "Non ho mandato niente: qui non posso chiedere conferma. Se va bene così aggiungi --yes.")
                return 0 if ok is False else 2
        print("Mandati a Claude: ogni giornata torna in un minuto o due. Ctrl-C per fermarsi.", flush=True)

        def progress(day, tot) -> None:
            print(f"  ✔ {day}  (finora {tot['done']} vocali rivisti)", flush=True)

        def stopping(n) -> None:
            print("\nMi fermo: non parte nessun'altra giornata." + (
                "" if not n else f" {'Ne aspetto una già mandata' if n == 1 else f'Ne aspetto {n} già mandate'}, che si "
                f"{'paga' if n == 1 else 'pagano'} comunque.\nCtrl-C di nuovo per non aspettare."), flush=True)

        with run_lock():
            res = R.review_now(conn, cfg, days, model=args.model, on_day=progress, on_stop=stopping)
            if not res:
                print("Niente da rivedere.")
                return 0
            t_in, t_out = (f"{res['usage'][k]:,}".replace(",", ".") for k in ("in", "out"))
            print(f"{'■ Revisione fermata' if res['stopped'] else '✔ Revisione finita'}: {res['done']} vocali rivisti, "
                  f"{res['changed']} con il testo sistemato ({res['fixes']} correzioni, {res['doubts']} dubbi). "
                  f"Costo: {_usd(res['cost'])} ({t_in} token in entrata, {t_out} in uscita).")
            if res["left"]:
                print(f"  Giornate lasciate a metà: {res['left']}. Anthropic ne fa pagare una parte, che qui non è contata.")
            if res["failed"]:
                print(f"  {res['failed']} vocali non riusciti dopo {R.MAX_TRIES} tentativi: «./trascrittore retry» li "
                      "rimette in coda.")
            if res["retry"]:
                print(f"  {res['retry']} vocali da rimandare: tornano da rivedere.")
            mark_dirty(conn)
            if res["stopped"] == "tasto":
                print("  La web-app si aggiorna al prossimo giro.")
                return 130
            do_publish(conn, cfg)
        return 0
    except R.ReviewError as exc:
        print(f"✖ {exc}")
        return 1


def _review_import(R, conn, cfg: dict, cc_dir: Path) -> int:
    if not (cc_dir / "manifest.json").exists():
        print(f"In {cc_dir} non c'è niente da importare: prima ./trascrittore review --export …")
        return 1
    with run_lock():
        st = R.import_answers(conn, cc_dir)
        if st["done"]:
            print(f"✔ Applicate le risposte di {st['days']} giorni: {st['done']} vocali rivisti, "
                  f"{st['changed']} con il testo sistemato ({st['fixes']} correzioni, {st['doubts']} dubbi).")
        else:
            print("Nessuna risposta nuova da applicare.")
        if st["rejected"]:
            print(f"  {st['rejected']} vocali scartati: il testo di Claude era troppo diverso da quello di Whisper "
                  "(restano come prima).")
        if st["omitted"]:
            print(f"  {st['omitted']} vocali mancavano nella risposta: restano da rivedere.")
        if st["updated"]:
            print(f"  Risposte ritoccate dopo l'importazione: {st['updated']} giorni, "
                  f"{st['redone']} vocali aggiornati.")
        if st["same"]:
            print(f"  Già importate prima e uguali: {st['same']} giorni.")
        if st["skipped"] or st["unknown"]:
            print(f"  Indicazioni non applicate: {st['skipped']} non corrispondono al testo, "
                  f"{st['unknown']} riguardano messaggi che non erano da rivedere.")
        if st["stale"]:
            print(f"  {st['stale']} vocali saltati: già rivisti in altro modo o ritrascritti dopo l'esportazione.")
        if st["invalid"]:
            print(f"  Risposte non valide ({len(st['invalid'])}): " + ", ".join(st["invalid"][:20]))
        if st["missing"]:
            print(f"  Giorni ancora senza risposta: {len(st['missing'])}.")
        if st["done"] or st["redone"]:
            mark_dirty(conn)
            do_publish(conn, cfg)
    return 1 if st["invalid"] else 0


def _review_summary(R, conn, cfg: dict, model: str | None) -> int:
    rc = R.counts(conn)
    print(f"Revisione con Claude: {rc['done']} di {rc['transcribed']} vocali rivisti"
          + (f" ({rc['fixes']} correzioni, {rc['doubts']} dubbi)" if rc["done"] else "")
          + f", spesa finora {_usd(rc['cost_usd'])}.")
    days = R.pending_days(conn, cfg)
    if not days:
        print("Non c'è niente da rivedere.")
        return 0
    est = R.estimate(conn, cfg, days, model)
    print(f"Da rivedere: {est['days']} giorni, {est['notes']} vocali. Con {est['model']} costerebbe "
          f"{_usd(est['cost'])}" + ("" if est["measured"] else " (stima di massima)") + ".\n"
          "Per mandarli:  ./trascrittore review --month AAAA-MM   (un mese)\n"
          "               ./trascrittore review --all             (tutti)")
    return 0


def _review_collect(R, conn, cfg: dict, wait: bool) -> int:
    def progress(b) -> None:
        c = b.request_counts
        ready = c.succeeded + c.errored + c.canceled + c.expired
        print(f"  … {ready} di {ready + c.processing} giorni pronti", flush=True)

    if wait:
        print("Aspetto i risultati di Claude (Ctrl-C per smettere: li raccoglie comunque il giro automatico)…")
    try:
        res = R.collect(conn, cfg, wait=wait, on_wait=progress if wait else None)
    except KeyboardInterrupt:
        print("\nSmesso di aspettare: la revisione continua e il giro automatico ne raccoglie i risultati.")
        return 0
    if res is None:
        print("Nessuna revisione in corso.")
        return 0
    if not res["ended"]:
        print(f"Revisione in corso: {res['done']} di {res['days']} giorni pronti. I risultati si applicano al "
              "prossimo giro automatico, oppure: ./trascrittore review --wait")
        return 0
    if res.get("already"):
        print("I risultati di questa revisione sono già stati applicati.")
        return 0
    t_in, t_out = (f"{res['usage'][k]:,}".replace(",", ".") for k in ("in", "out"))
    print(f"✔ Revisione finita: {res['done']} vocali rivisti, {res['changed']} con il testo sistemato "
          f"({res['fixes']} correzioni, {res['doubts']} dubbi). Costo: {_usd(res['cost'])} "
          f"({t_in} token in entrata, {t_out} in uscita).")
    if res["failed"]:
        print(f"  {res['failed']} vocali non riusciti: «./trascrittore retry» li rimette in coda.")
    if res["retry"]:
        print(f"  {res['retry']} vocali da rimandare: tornano da rivedere.")
    mark_dirty(conn)
    try:
        with run_lock():
            do_publish(conn, cfg)
    except AlreadyRunning:
        print("La web-app si aggiorna alla fine del giro automatico in corso.")
    return 0


def _review_key(R) -> int:
    print("Chiave API di Anthropic: si crea su https://platform.claude.com/settings/keys\n"
          "Resta solo in config.local.json su questo Mac (permessi 600, mai in git).")
    key = getpass.getpass("Chiave (non viene mostrata mentre scrivi; invio a vuoto per annullare): ").strip()
    if not key:
        print("Nessuna modifica.")
        return 1
    if not key.startswith("sk-ant-"):
        print("Non sembra una chiave di Anthropic: comincia con «sk-ant-». Nessuna modifica.")
        return 2
    C.save_user_values({"review": {"api_key": key}})
    try:
        name = R.check_access(C.load())
    except R.ReviewError as exc:
        print(f"Chiave salvata, ma la verifica non è riuscita: {exc}")
        return 1
    print(f"✔ Chiave salvata e accettata da Claude (modello {name}).")
    return 0


BACKUP_NOT_CONFIGURED = (
    "Backup non configurato: in config.local.json servono le impostazioni SSH del server "
    "(publish.ssh_host, ssh_port, ssh_user, ssh_key) e backup.enabled non deve essere false.\n"
    "Vedi il README, «Backup e cambio di Mac».")


def cmd_backup(args) -> int:
    from . import backup as B

    cfg = C.load()
    if not B.configured(cfg):
        print(BACKUP_NOT_CONFIGURED)
        return 1
    if not C.DB_PATH.exists():
        print("Archivio non ancora creato: non c'è niente da copiare.")
        return 1
    conn = D.connect(C.DB_PATH)      # senza lucchetto: la copia si può fare anche durante un «run»
    return 0 if do_backup(conn, cfg) else 1


def _local_messages(path: Path) -> int:
    """Messaggi nell'archivio di questo Mac: 0 se non c'è o è vuoto, -1 se è illeggibile."""
    if not path.exists():
        return 0
    try:
        c = sqlite3.connect(path, timeout=60)
        try:
            return c.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return -1


def cmd_restore(args) -> int:
    from . import backup as B

    cfg = C.load()
    if not B.configured(cfg):
        print(BACKUP_NOT_CONFIGURED)
        return 1
    if args.check:
        return _restore(B, cfg, args, install=False)
    with run_lock():
        return _restore(B, cfg, args, install=True)


def _restore(B, cfg: dict, args, install: bool) -> int:
    tz = ZoneInfo(cfg["timezone"])
    if install:
        existing = _local_messages(C.DB_PATH)
        if existing and not args.force:
            what = f"{existing} messaggi" if existing > 0 else "illeggibile"
            print(f"Su questo Mac c'è già un archivio ({what}). Per sostituirlo con il backup aggiungi --force:\n"
                  "quello attuale non viene cancellato, resta in data/ con il nome "
                  "archivio.prima-del-ripristino-….sqlite.")
            return 1
    restored = B.WORK_DIR / "archivio.ripristino.sqlite"
    try:
        days = B.list_remote(cfg)
        if not days:
            print(f"Sul server non c'è ancora nessun backup (cartella ~/{B.remote_dir(cfg)}).")
            return 1
        day = args.date or days[0]
        if day not in days:
            print(f"Sul server non c'è un backup del {day}. Ci sono: {', '.join(days)}")
            return 1
        print(f"Backup sul server: {len(days)}, dal {days[-1]} al {days[0]}. Scarico quello del {day}…")
        gz = B.fetch(cfg, day)
        try:
            info = B.unpack(gz, restored)
        finally:
            gz.unlink(missing_ok=True)
    except B.BackupError as exc:
        print(f"✖ {exc}")
        return 1

    synced = (datetime.fromisoformat(info["last_sync_at"]).astimezone(tz).strftime("%d/%m/%Y %H:%M")
              if info["last_sync_at"] else "mai")
    print(f"✔ Backup integro: chat «{info['chat_title'] or '?'}», {info['n']} messaggi "
          f"dal {info['first_day'] or '-'} al {info['last_day'] or '-'}, {info['n_voice']} vocali "
          f"({info['t_done']} trascritti), ultimo aggiornamento da Telegram {synced}.")
    want = cfg["telegram"].get("chat_id")
    if want and info["chat_id"] and str(want) != str(info["chat_id"]):
        print(f"⚠ Il backup è della chat con id {info['chat_id']}, mentre config.local.json indica {want}.")
    if not install:
        B.remove_db_files(restored)
        print("Verifica finita: l'archivio di questo Mac non è stato toccato.")
        return 0

    if C.DB_PATH.exists():
        try:      # riporta nel file principale ciò che è ancora nel -wal, poi lo mette da parte
            c = sqlite3.connect(C.DB_PATH, timeout=60)
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            c.close()
        except sqlite3.Error:
            pass
        old = C.DB_PATH.with_name(f"archivio.prima-del-ripristino-{datetime.now():%Y%m%d-%H%M%S}.sqlite")
        for suffix in ("", "-wal", "-shm"):
            src = Path(str(C.DB_PATH) + suffix)
            if src.exists():
                src.rename(Path(str(old) + suffix))
        print(f"L'archivio che c'era è stato messo da parte: data/{old.name}")
    os.replace(restored, C.DB_PATH)
    os.chmod(C.DB_PATH, 0o600)
    conn = D.connect(C.DB_PATH)
    for k in ("publish_error", "publish_error_at", "backup_error", "backup_error_at"):
        D.meta_set(conn, k, None)
    conn.execute("UPDATE meta SET v = NULL WHERE k LIKE 'notice:%'")
    D.meta_set(conn, "publish_pending", "1")
    conn.commit()
    conn.close()

    print("✔ Archivio ripristinato.\n\nProssimi passi:")
    if not C.SESSION_PATH.with_name(C.SESSION_PATH.name + ".session").exists():
        print("  ./trascrittore login   rifà l'accesso a Telegram (la sessione non è nel backup);\n"
              "                         alla fine propone di attivare l'aggiornamento automatico")
    print("  ./trascrittore run     scarica i messaggi arrivati dopo il backup e trascrive i vocali\n"
          "                         rimasti in coda (gli audio si riscaricano da Telegram)\n"
          "Se il vecchio Mac è ancora acceso, lì togli l'aggiornamento automatico con\n"
          "«scripts/install_launchd.sh --remove»: due Mac sulla stessa chat si fanno concorrenza.")
    return 0


def cmd_retry(args) -> int:
    with run_lock():
        conn = D.connect(C.DB_PATH)
        n1 = conn.execute(
            "UPDATE messages SET media_status = 'pending', media_attempts = 0, transcript_status = 'pending', "
            "transcript_attempts = 0 WHERE media_status = 'failed'").rowcount
        n2 = conn.execute(
            "UPDATE messages SET transcript_status = 'pending', transcript_attempts = 0 "
            "WHERE transcript_status = 'failed' AND media_status = 'downloaded'").rowcount
        n3 = conn.execute(
            "UPDATE messages SET review_status = NULL, review_error = NULL, review_attempts = NULL "
            "WHERE review_status = 'failed'").rowcount
        conn.commit()
    print(f"Rimessi in coda: {n1} download, {n2} trascrizioni e {n3} revisioni.")
    return 0


def _day_arg(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("serve una data nel formato AAAA-MM-GG") from None


def _month_arg(value: str) -> str:
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value):
        raise argparse.ArgumentTypeError("serve un mese nel formato AAAA-MM")
    return value


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="trascrittore", description="Archivio e trascrizione della chat Telegram.")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="accesso a Telegram e scelta della chat").set_defaults(fn=cmd_login)
    p = sub.add_parser("chats", help="elenca le conversazioni")
    p.add_argument("--limit", type=int, default=50)
    p.set_defaults(fn=cmd_chats)
    p = sub.add_parser("sync", help="scarica i messaggi nuovi")
    p.add_argument("--since", help="rilegge dalla data indicata (AAAA-MM-GG)")
    p.set_defaults(fn=cmd_sync)
    p = sub.add_parser("transcribe", help="trascrive i vocali in coda")
    p.add_argument("--limit", type=int)
    p.set_defaults(fn=cmd_transcribe)
    sub.add_parser("publish", help="aggiorna la web-app").set_defaults(fn=cmd_publish)
    sub.add_parser("backup", help="copia subito l'archivio sul server").set_defaults(fn=cmd_backup)
    p = sub.add_parser("restore", help="riporta l'archivio dal backup sul server")
    p.add_argument("--check", action="store_true", help="scarica e verifica soltanto, senza toccare l'archivio")
    p.add_argument("--date", type=_day_arg, help="backup di un giorno preciso (AAAA-MM-GG); di base il più recente")
    p.add_argument("--force", action="store_true",
                   help="sostituisce l'archivio di questo Mac (che viene messo da parte, non cancellato)")
    p.set_defaults(fn=cmd_restore)
    p = sub.add_parser("review", help="revisione delle trascrizioni con Claude",
                       description="Senza opzioni mostra il riepilogo e la stima dei costi; con --month, "
                                   "--from/--to o --all manda i giorni a Claude, dopo aver chiesto conferma. "
                                   "Mentre lavora, Ctrl-C la ferma: quello che non è partito non si paga.")
    p.add_argument("--month", type=_month_arg, help="i giorni di un mese (AAAA-MM)")
    p.add_argument("--from", dest="first", type=_day_arg, help="dal giorno (AAAA-MM-GG)")
    p.add_argument("--to", dest="last", type=_day_arg, help="fino al giorno (AAAA-MM-GG)")
    p.add_argument("--all", action="store_true", help="tutti i giorni ancora da rivedere")
    p.add_argument("--estimate", action="store_true", help="solo la stima dei costi, senza mandare niente")
    p.add_argument("-y", "--yes", action="store_true", help="manda i giorni senza chiedere conferma")
    p.add_argument("--wait", action="store_true", help="aspetta il lotto in blocco rimasto in corso (fino alla v0.6)")
    p.add_argument("--model", help="modello diverso da review.model (es. claude-haiku-5-5)")
    p.add_argument("--cancel", action="store_true", help="ferma la revisione in corso, anche quella del giro automatico")
    p.add_argument("--check", action="store_true", help="verifica gratis l'accesso a Claude")
    p.add_argument("--key", action="store_true", help="salva una chiave API di Anthropic in config.local.json")
    p.add_argument("--export", dest="export_cc", action="store_true",
                   help="scrive i giorni da rivedere in file di testo per Claude Code (senza API)")
    p.add_argument("--import", dest="import_cc", action="store_true",
                   help="applica le risposte scritte da Claude Code e aggiorna la web-app")
    p.add_argument("--dir", dest="cc_dir", help="cartella per --export/--import (predefinita data/claude-code)")
    p.add_argument("--redo", action="store_true",
                   help="con --export: anche i vocali rivisti da Claude Code con le regole di prima, da rifare")
    p.set_defaults(fn=cmd_review)
    p = sub.add_parser("run", help="ciclo completo")
    p.add_argument("--if-due", action="store_true", help="aggiorna da Telegram solo se è il momento")
    p.add_argument("--publish", action="store_true", help="pubblica anche se non c'è nulla di nuovo")
    p.set_defaults(fn=cmd_run)
    sub.add_parser("status", help="riepilogo").set_defaults(fn=cmd_status)
    sub.add_parser("retry", help="rimette in coda i vocali non riusciti").set_defaults(fn=cmd_retry)
    args = ap.parse_args(argv)
    if args.cmd not in ("status",):
        setup_logging(args.verbose)
    try:
        return int(args.fn(args) or 0)
    except AlreadyRunning as exc:
        print(f"Impossibile procedere: {exc}.")
        return 1
    except KeyboardInterrupt:
        print("\nInterrotto.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
