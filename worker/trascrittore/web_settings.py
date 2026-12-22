"""Impostazioni scelte nella pagina «Impostazioni» della web-app.

La pagina salva sul server, in var/settings.json (permessi 600, fuori dal web), la chiave API di
Anthropic, il modello, l'effort e la revisione automatica. Il Mac le legge via SSH a ogni giro e
le usa al posto di quelle di config.local.json. La chiave resta solo in memoria per il giro.
Dopo averla provata (gratis: si legge la scheda del modello) il Mac scrive l'esito in
var/review_check.json, che la pagina mostra accanto alla chiave.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import shlex
import subprocess

from .publish import _ssh_base

log = logging.getLogger("trascrittore.settings")

MODEL_RE = re.compile(r"claude-[a-z0-9][a-z0-9.\-]{1,62}")   # qualunque modello: lo verifica la prova
EFFORTS = ("low", "medium", "high")
KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,250}")


def _remote(cfg: dict) -> tuple[dict, str, str] | None:
    p = cfg["publish"]
    if not (p.get("enabled") and p.get("ssh_host") and p.get("ssh_user") and p.get("remote_app_dir")):
        return None
    return p, f"{p['ssh_user']}@{p['ssh_host']}", p["remote_app_dir"].rstrip("/") + "/var"


def _ssh(p: dict, target: str, cmd: str, stdin: str | None = None) -> str:
    r = subprocess.run(["ssh", "-p", str(p.get("ssh_port") or 22), *_ssh_base(p), target, cmd],
                       input=stdin, check=True, timeout=60, capture_output=True, text=True)
    return r.stdout


def fetch(cfg: dict) -> dict | None:
    """Le impostazioni della web-app ({} se nessuno le ha ancora salvate); None se non si leggono."""
    remote = _remote(cfg)
    if remote is None:
        return None
    p, target, var = remote
    try:
        text = _ssh(p, target, f"cat {shlex.quote(var + '/settings.json')} 2>/dev/null || true").strip()
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        log.warning("Impostazioni della web-app non lette (si usano quelle locali): %s", exc)
        return None
    if not text:
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        log.warning("Impostazioni della web-app illeggibili: si usano quelle locali")
        return None
    return data if isinstance(data, dict) else None


def apply(cfg: dict, data: dict | None) -> bool:
    """Mette nella configurazione del giro i valori validi scelti nella web-app.
    Torna True se la web-app gestisce la revisione (allora la sua chiave sostituisce quella locale)."""
    rv = (data or {}).get("review")
    if not isinstance(rv, dict):
        return False
    out = cfg["review"]
    key = rv.get("api_key")
    out["api_key"] = key if isinstance(key, str) and KEY_RE.fullmatch(key) else ""
    if isinstance(rv.get("model"), str) and MODEL_RE.fullmatch(rv["model"]):
        out["model"] = rv["model"]
    if rv.get("effort") in EFFORTS:
        out["effort"] = rv["effort"]
    if isinstance(rv.get("enabled"), bool):
        out["enabled"] = rv["enabled"]
    since = rv.get("since")
    if isinstance(since, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", since):
        out["since"] = since
    return True


def key_fp(key: str) -> str:
    """Impronta della chiave (la stessa che calcola la web-app): dice a quale chiave si riferisce
    una verifica senza ripeterla."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16] if key else ""


def push_check(cfg: dict, result: dict) -> bool:
    """Scrive sul server l'esito della prova della chiave (la pagina Impostazioni lo mostra)."""
    remote = _remote(cfg)
    if remote is None:
        return False
    p, target, var = remote
    dst = shlex.quote(var + "/review_check.json")
    tmp = shlex.quote(var + "/review_check.json.tmp")
    try:
        _ssh(p, target, f"umask 077 && cat > {tmp} && mv -f {tmp} {dst}",
             stdin=json.dumps(result, ensure_ascii=False))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        log.warning("Esito della verifica non scritto sul server: %s", exc)
        return False
    return True
