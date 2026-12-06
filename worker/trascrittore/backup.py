"""Backup giornaliero dell'archivio sul server.

Quando l'archivio è cambiato (di solito una volta al giorno, dopo l'aggiornamento da
Telegram e le trascrizioni) se ne fa una copia coerente con l'API di backup di SQLite,
che funziona anche mentre il Trascrittore lavora. La copia viene verificata, compressa e
caricata via SSH in una cartella del server fuori dal sito (`backup.remote_dir`, relativa
alla home dell'account). Arriva come «.part» e prende il nome definitivo solo se il
checksum calcolato sul server coincide con quello locale.

Sul server restano le ultime `keep_days` copie e, per ognuno degli ultimi `keep_months`
mesi, la copia più recente del mese.

Nel backup c'è solo l'archivio: messaggi, trascrizioni e mittenti. Non ci sono mai la
sessione di Telegram, le credenziali di config.local.json né i file audio: i vocali
restano su Telegram e si riscaricano, la sessione si ricrea con «./trascrittore login».
"""
from __future__ import annotations

import gzip
import hashlib
import logging
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import config as C
from . import db as D
from .publish import _ssh_base

log = logging.getLogger("trascrittore.backup")

NAME_RE = re.compile(r"^archivio-(\d{4}-\d{2}-\d{2})\.sqlite\.gz$")
PART_RE = re.compile(r"^archivio-(\d{4}-\d{2}-\d{2})\.sqlite\.gz\.part$")
SAFE_DIR_RE = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)*$")
WORK_DIR = C.DATA_DIR / "backup"


class BackupError(RuntimeError):
    pass


# ── Che cosa e quando ───────────────────────────────────────────────────────

def configured(cfg: dict) -> bool:
    p = cfg["publish"]
    return bool(cfg["backup"].get("enabled") and p.get("ssh_host") and p.get("ssh_user"))


def state(conn: sqlite3.Connection) -> str:
    """Impronta dell'archivio: cambia a ogni aggiornamento da Telegram, trascrizione e revisione."""
    r = conn.execute(
        "SELECT COUNT(*), MAX(id), SUM(transcript_status = 'done'), "
        "SUM(transcript_status IN ('empty', 'failed')), SUM(review_status = 'done') FROM messages").fetchone()
    return f"{D.meta_get(conn, 'last_sync_at')}|{r[0]}|{r[1]}|{r[2] or 0}|{r[3] or 0}|{r[4] or 0}"


def due(conn: sqlite3.Connection) -> bool:
    """Serve un backup se l'archivio è cambiato rispetto all'ultimo caricato sul server."""
    return bool(D.meta_get(conn, "last_sync_at")) and D.meta_get(conn, "last_backup_state") != state(conn)


def remote_dir(cfg: dict) -> str:
    d = (cfg["backup"].get("remote_dir") or "").strip()
    d = d[2:] if d.startswith("~/") else d
    d = d.strip("/")
    parts = d.split("/")
    if not SAFE_DIR_RE.match(d) or any(x in (".", "..") for x in parts):
        raise BackupError(f"backup.remote_dir non valido: «{d}» (una cartella relativa alla home del server)")
    if "public_html" in parts:
        raise BackupError("backup.remote_dir non può stare dentro public_html: il backup finirebbe sul sito")
    return d


def plan_prune(names: list[str], keep_days: int, keep_months: int, today: str) -> list[str]:
    """Nomi da cancellare dalla cartella dei backup.

    Restano le `keep_days` copie più recenti e la più recente di ognuno degli ultimi
    `keep_months` mesi; i «.part» rimasti da caricamenti interrotti si tolgono, tranne
    quelli di oggi (potrebbe esserci un altro caricamento in corso).
    """
    days = sorted({m.group(1) for n in names if (m := NAME_RE.match(n))}, reverse=True)
    keep = set(days[:max(int(keep_days), 1)])
    newest_of_month: dict[str, str] = {}
    for d in days:
        newest_of_month.setdefault(d[:7], d)
    for month in sorted(newest_of_month, reverse=True)[:max(int(keep_months), 0)]:
        keep.add(newest_of_month[month])
    remove = [n for n in names if (m := NAME_RE.match(n)) and m.group(1) not in keep]
    remove += [n for n in names if (m := PART_RE.match(n)) and m.group(1) != today]
    return sorted(remove)


# ── SSH ─────────────────────────────────────────────────────────────────────

def _target(cfg: dict) -> tuple[dict, str, str]:
    p = cfg["publish"]
    return p, f"{p['ssh_user']}@{p['ssh_host']}", str(p.get("ssh_port") or 22)


def _error(what: str, exc: Exception) -> BackupError:
    if isinstance(exc, subprocess.TimeoutExpired):
        return BackupError(f"{what}: tempo scaduto")
    detail = (getattr(exc, "stderr", None) or getattr(exc, "stdout", None) or "").strip().splitlines()
    detail = [line for line in detail if "post-quantum" not in line.lower()]
    return BackupError(f"{what}: " + (detail[-1] if detail else str(exc)))


def _ssh(cfg: dict, cmd: str, what: str, timeout: int = 120) -> str:
    p, target, port = _target(cfg)
    try:
        r = subprocess.run(["ssh", "-p", port, *_ssh_base(p), target, cmd],
                           check=True, timeout=timeout, capture_output=True, text=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise _error(what, exc) from exc
    return r.stdout


def _scp(cfg: dict, src: str, dst: str, what: str, timeout: int = 900) -> None:
    p, _, port = _target(cfg)
    try:
        subprocess.run(["scp", "-q", "-P", port, *_ssh_base(p), src, dst],
                       check=True, timeout=timeout, capture_output=True, text=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        raise _error(what, exc) from exc


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ── Backup ──────────────────────────────────────────────────────────────────

def _work_dir() -> Path:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(WORK_DIR, 0o700)
    return WORK_DIR


def remove_db_files(path: Path) -> None:
    for suffix in ("", "-journal", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def snapshot(conn: sqlite3.Connection, day: str) -> tuple[Path, int]:
    """Copia coerente dell'archivio, verificata e compressa. Restituisce (file .gz, n. messaggi)."""
    work = _work_dir()
    copy = work / "archivio.copia.sqlite"
    gz = work / f"archivio-{day}.sqlite.gz"
    tmp = gz.with_name(gz.name + ".tmp")
    remove_db_files(copy)
    try:
        dst = sqlite3.connect(copy)
        try:
            conn.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")     # un solo file, senza -wal
            check = dst.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise BackupError(f"La copia dell'archivio non è integra: {check}")
            n = dst.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        finally:
            dst.close()
        os.chmod(copy, 0o600)
        with open(copy, "rb") as src, open(tmp, "wb") as raw:
            os.chmod(tmp, 0o600)
            with gzip.GzipFile(filename="archivio.sqlite", mode="wb", fileobj=raw, compresslevel=6) as out:
                shutil.copyfileobj(src, out, 1 << 20)
        os.replace(tmp, gz)
    finally:
        remove_db_files(copy)
        tmp.unlink(missing_ok=True)
    return gz, n


def upload(cfg: dict, gz: Path, today: str) -> list[str]:
    """Carica la copia e fa pulizia di quelle vecchie. Restituisce i nomi cancellati."""
    what = "Backup sul server non riuscito"
    rdir, q = remote_dir(cfg), shlex.quote
    _, target, _ = _target(cfg)
    names = _ssh(cfg, f"mkdir -p {q(rdir)} && chmod 700 {q(rdir)} && cd {q(rdir)} && ls -1A", what).split()
    part = gz.name + ".part"
    _scp(cfg, str(gz), f"{target}:{rdir}/{part}", what)
    b = cfg["backup"]
    remove = plan_prune(sorted(set(names) | {gz.name}), b.get("keep_days") or 14, b.get("keep_months") or 0, today)
    remove = [n for n in remove if n != gz.name]
    cleanup = (" && rm -f -- " + " ".join(q(n) for n in remove)) if remove else ""
    script = (f"cd {q(rdir)} && chmod 600 {q(part)} && "
              f"if [ \"$(sha256sum {q(part)} | cut -d ' ' -f 1)\" = {_sha256(gz)} ]; "
              f"then mv -f {q(part)} {q(gz.name)}{cleanup}; "
              f"else rm -f {q(part)}; echo 'il file arrivato sul server non corrisponde a quello inviato' >&2; "
              f"exit 3; fi")
    _ssh(cfg, script, what)
    return remove


def run(conn: sqlite3.Connection, cfg: dict) -> dict:
    """Backup completo: copia, caricamento, pulizia. Aggiorna i meta dell'archivio."""
    if D.meta_get(conn, "chat_id") is None:
        raise BackupError("Archivio vuoto: nessun aggiornamento da Telegram completato.")
    conn.commit()
    t0 = time.monotonic()
    today = datetime.now(ZoneInfo(cfg["timezone"])).date().isoformat()
    st, taken_at = state(conn), D.now_iso()
    gz, n = snapshot(conn, today)
    try:
        size = gz.stat().st_size
        removed = upload(cfg, gz, today)
    finally:
        gz.unlink(missing_ok=True)
    D.meta_set(conn, "last_backup_at", taken_at)
    D.meta_set(conn, "last_backup_state", st)
    D.meta_set(conn, "backup_error", None)
    D.meta_set(conn, "backup_error_at", None)
    conn.commit()
    rdir = remote_dir(cfg)
    log.info("Backup sul server: %s/%s (%.1f MB, %d messaggi%s) in %.0fs", rdir, gz.name, size / 1e6, n,
             f", tolte {len(removed)} copie vecchie" if removed else "", time.monotonic() - t0)
    return {"file": f"{rdir}/{gz.name}", "bytes": size, "messages": n, "removed": removed}


# ── Ripristino ──────────────────────────────────────────────────────────────

def list_remote(cfg: dict) -> list[str]:
    """Date dei backup presenti sul server, dalla più recente."""
    rdir = remote_dir(cfg)
    out = _ssh(cfg, f"if [ -d {shlex.quote(rdir)} ]; then cd {shlex.quote(rdir)} && ls -1A; fi",
               "Lettura dei backup sul server non riuscita")
    return sorted((m.group(1) for n in out.split() if (m := NAME_RE.match(n))), reverse=True)


def fetch(cfg: dict, day: str) -> Path:
    """Scarica il backup del giorno indicato e ne controlla il checksum."""
    what = "Download del backup non riuscito"
    C.ensure_dirs()
    work = _work_dir()
    name = f"archivio-{day}.sqlite.gz"
    rpath = f"{remote_dir(cfg)}/{name}"
    _, target, _ = _target(cfg)
    out = _ssh(cfg, f"sha256sum {shlex.quote(rpath)}", what).split()
    local = work / name
    local.unlink(missing_ok=True)
    _scp(cfg, f"{target}:{rpath}", str(local), what)
    os.chmod(local, 0o600)
    if not out or _sha256(local) != out[0]:
        local.unlink(missing_ok=True)
        raise BackupError(f"{what}: il file scaricato non corrisponde a quello sul server")
    return local


def inspect(path: Path) -> dict:
    """Controlla che il file sia un archivio integro e ne riassume il contenuto."""
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    try:
        check = c.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise BackupError(f"Il backup non è integro: {check}")
        info = D.counts(c)
        meta = {r[0]: r[1] for r in c.execute("SELECT k, v FROM meta")}
    except sqlite3.Error as exc:
        raise BackupError(f"Il backup non è un archivio leggibile: {exc}") from exc
    finally:
        c.close()
    info.update(chat_title=meta.get("chat_title"), chat_id=meta.get("chat_id"),
                last_sync_at=meta.get("last_sync_at"))
    return info


def unpack(gz: Path, out: Path) -> dict:
    """Decomprime una copia in `out` (solo se integra). Restituisce il riepilogo del contenuto."""
    tmp = out.with_name(out.name + ".tmp")
    remove_db_files(tmp)
    try:
        with gzip.open(gz, "rb") as src, open(tmp, "wb") as dst:
            os.chmod(tmp, 0o600)
            shutil.copyfileobj(src, dst, 1 << 20)
        info = inspect(tmp)
    except (OSError, EOFError) as exc:
        remove_db_files(tmp)
        raise BackupError(f"Il backup non si riesce a decomprimere: {exc}") from exc
    except BaseException:
        remove_db_files(tmp)
        raise
    os.replace(tmp, out)
    return info
