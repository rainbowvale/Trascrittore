"""Riga di comando del Trascrittore.

    ./trascrittore login        primo accesso a Telegram e scelta della chat (interattivo)
    ./trascrittore chats        elenca le conversazioni dell'account
    ./trascrittore sync         scarica messaggi nuovi e vocali
    ./trascrittore transcribe   trascrive i vocali in attesa
    ./trascrittore publish      aggiorna la web-app sul server
    ./trascrittore backup       copia subito l'archivio sul server
    ./trascrittore restore      riporta l'archivio dal backup sul server (es. su un Mac nuovo)
    ./trascrittore run          ciclo completo (sync → trascrizione → backup → pubblicazione)
    ./trascrittore status       riepilogo dell'archivio
    ./trascrittore retry        rimette in coda i vocali non riusciti

Il servizio di macOS (launchd) lancia ogni ora «run --if-due»: l'aggiornamento parte una
volta al giorno, dopo l'ora indicata in daily_time, appena il Mac è acceso e sveglio.
Alla fine del giro, se l'archivio è cambiato, ne carica una copia sul server.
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


def _notify_throttled(conn, cfg: dict, message: str) -> None:
    """Notifica macOS, al massimo una ogni 12 ore."""
    last_notice = D.meta_get(conn, "last_notice_at")
    if last_notice and datetime.fromisoformat(last_notice) > datetime.now(timezone.utc) - timedelta(hours=12):
        return
    D.meta_set(conn, "last_notice_at", D.now_iso())
    conn.commit()
    notify(cfg, message)


def record_error(conn, cfg: dict, message: str) -> None:
    """Errore nella lettura da Telegram: lo mostra anche la web-app."""
    D.meta_set(conn, "last_error", message)
    D.meta_set(conn, "last_error_at", D.now_iso())
    conn.commit()
    _notify_throttled(conn, cfg, message)


def clear_error(conn) -> None:
    for k in ("last_error", "last_error_at", "last_notice_at"):
        D.meta_set(conn, k, None)
    conn.commit()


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


def do_sync(conn, cfg: dict, since: datetime | None = None):
    from . import telegram_sync as T

    t0 = time.monotonic()
    stats = asyncio.run(T.sync(conn, cfg, since=since))
    log.info("Telegram: %s (in %.0fs)", stats, time.monotonic() - t0)
    return stats


def do_publish(conn, cfg: dict) -> bool:
    from . import publish as P

    try:
        P.publish(conn, cfg)
    except P.PublishError as exc:
        log.error("%s", exc)
        D.meta_set(conn, "publish_error", str(exc))
        conn.commit()
        _notify_throttled(conn, cfg, str(exc))
        return False
    D.meta_set(conn, "publish_error", None)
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
        D.meta_set(conn, "backup_error", message)
        D.meta_set(conn, "backup_error_at", D.now_iso())
        conn.commit()
        _notify_throttled(conn, cfg, message)
        return False
    return True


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
        stats = W.run_pending(conn, cfg, limit=args.limit)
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
            clear_error(conn)
        except (T.NotAuthorized, T.ChatNotFound) as exc:
            log.error("%s", exc)
            record_error(conn, cfg, str(exc))
        except Exception as exc:  # noqa: BLE001 — rete assente, Telegram irraggiungibile…
            log.exception("Aggiornamento da Telegram non riuscito")
            record_error(conn, cfg, f"Aggiornamento da Telegram non riuscito: {exc}")
        mark_dirty(conn)      # anche un errore va pubblicato: la web-app lo mostra

    can_publish = bool(D.meta_get(conn, "chat_id"))
    if W.pending_count(conn):
        every = float(cfg["publish"].get("every_minutes") or 20) * 60
        transcriber = W.Transcriber(cfg["transcription"])
        while True:   # trascrive a blocchi e intanto aggiorna la web-app
            stats = W.run_pending(conn, cfg, budget_secs=every, transcriber=transcriber)
            log.info("Whisper: %s", stats)
            if stats.total:
                mark_dirty(conn)
            if not stats.more:
                break
            if can_publish:
                do_publish(conn, cfg)

    from . import backup as B
    if can_publish and B.configured(cfg) and B.due(conn):
        do_backup(conn, cfg)
        mark_dirty(conn)      # la web-app mostra quando è stato fatto l'ultimo backup

    if can_publish and (args.publish or D.meta_get(conn, "publish_pending")):
        do_publish(conn, cfg)
    return 1 if any(D.meta_get(conn, k) for k in ("last_error", "publish_error", "backup_error")) else 0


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
    for k in ("publish_error", "backup_error", "backup_error_at", "last_notice_at"):
        D.meta_set(conn, k, None)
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
        conn.commit()
    print(f"Rimessi in coda: {n1} download e {n2} trascrizioni.")
    return 0


def _day_arg(value: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError("serve una data nel formato AAAA-MM-GG") from None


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
