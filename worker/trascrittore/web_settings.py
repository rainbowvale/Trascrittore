"""Impostazioni scelte nella pagina «Impostazioni» della web-app.

La pagina salva sul server, in var/settings.json (permessi 600, fuori dal web), il modello, l'effort,
la revisione automatica e la chiave API di Anthropic. La chiave è cifrata (RSA-OAEP) con la chiave
pubblica di questo Mac, che gliela manda in var/mac_key.pem; quella privata sta in data/ e non esce
da qui. Chi leggesse i file del server della chiave API non se ne farebbe niente.

Il Mac legge le impostazioni via SSH a ogni giro e le usa al posto di quelle di config.local.json;
la chiave decifrata resta solo in memoria. Dopo averla provata (gratis: si legge la scheda del
modello) scrive l'esito in var/review_check.json, che la pagina mostra accanto alla chiave.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import shlex
import subprocess

from . import config as C
from . import db as D
from .publish import _ssh_base

log = logging.getLogger("trascrittore.settings")

MODEL_RE = re.compile(r"claude-[a-z0-9][a-z0-9.\-]{1,62}")   # qualunque modello: lo verifica la prova
EFFORTS = ("low", "medium", "high")
KEY_RE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,250}")
OPENSSL = "/usr/bin/openssl"                     # quello di macOS: c'è sempre
PRIVATE_KEY = C.DATA_DIR / "impostazioni.pem"
MARK = "--- chiave del Mac ---"
UNREADABLE = ("Questo Mac non riesce a leggere la chiave salvata (succede dopo un cambio di Mac): "
              "incollala di nuovo.")


def _remote(cfg: dict) -> tuple[dict, str, str] | None:
    p = cfg["publish"]
    if not (p.get("enabled") and p.get("ssh_host") and p.get("ssh_user") and p.get("remote_app_dir")):
        return None
    return p, f"{p['ssh_user']}@{p['ssh_host']}", p["remote_app_dir"].rstrip("/") + "/var"


def _ssh(p: dict, target: str, cmd: str, stdin: str | None = None) -> str:
    r = subprocess.run(["ssh", "-p", str(p.get("ssh_port") or 22), *_ssh_base(p), target, cmd],
                       input=stdin, check=True, timeout=60, capture_output=True, text=True)
    return r.stdout


def _write(p: dict, target: str, path: str, text: str) -> None:
    """Scrive un file in var/ (permessi 600), tutto o niente."""
    dst, tmp = shlex.quote(path), shlex.quote(path + ".tmp")
    _ssh(p, target, f"umask 077 && cat > {tmp} && mv -f {tmp} {dst}", stdin=text)


# ── La chiave API, cifrata per questo Mac ───────────────────────────────────

def _openssl(*args: str, data: bytes | None = None) -> bytes:
    return subprocess.run([OPENSSL, *args], input=data, check=True, capture_output=True, timeout=60).stdout


def public_key() -> str:
    """La chiave pubblica di questo Mac. La coppia si crea la prima volta."""
    if not PRIVATE_KEY.exists():
        C.ensure_dirs()
        pem = _openssl("genrsa", "2048")
        tmp = PRIVATE_KEY.with_name(PRIVATE_KEY.name + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(pem)
        os.replace(tmp, PRIVATE_KEY)
    return _openssl("rsa", "-in", str(PRIVATE_KEY), "-pubout").decode("ascii").strip()


def unseal(sealed: str) -> str:
    """La chiave API salvata dalla pagina; "" se non è stata cifrata per questo Mac."""
    try:
        return _openssl("pkeyutl", "-decrypt", "-inkey", str(PRIVATE_KEY), "-pkeyopt", "rsa_padding_mode:oaep",
                        data=base64.b64decode(sealed, validate=True)).decode("ascii")
    except (ValueError, subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError):
        return ""


def _share_key(p: dict, target: str, var: str, have: str, data: dict | None) -> None:
    """Manda alla pagina la chiave pubblica di questo Mac (la prima volta, o se il Mac è cambiato) e fa
    cifrare la chiave API se sul server è ancora in chiaro (salvata prima della v0.7)."""
    review = (data or {}).get("review")
    clear = isinstance(review, dict) and bool(review.get("api_key"))
    mine = public_key()
    if have == mine and not clear:
        return
    if have != mine:
        _write(p, target, var + "/mac_key.pem", mine + "\n")
    lib = var.rsplit("/", 1)[0] + "/lib/settings.php"
    if "cifrata" in _ssh(p, target, "php -r 'require $argv[1]; echo tr_settings_seal() ? \"cifrata\" : \"\";' "
                                    + shlex.quote(lib)):
        log.info("La chiave di Anthropic sul server ora è cifrata: la può leggere solo questo Mac")


# ── Lettura e uso ───────────────────────────────────────────────────────────

def fetch(cfg: dict) -> dict | None:
    """Le impostazioni della web-app ({} se nessuno le ha ancora salvate); None se non si leggono."""
    remote = _remote(cfg)
    if remote is None:
        return None
    p, target, var = remote
    try:
        text = _ssh(p, target, f"cd {shlex.quote(var)} 2>/dev/null || exit 0; cat settings.json 2>/dev/null; "
                               f"printf '\\n%s\\n' {shlex.quote(MARK)}; cat mac_key.pem 2>/dev/null; true")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        log.warning("Impostazioni della web-app non lette (si usano quelle locali): %s", exc)
        return None
    text, mark, have = text.partition(MARK)
    data: dict | None = {}
    if text.strip():
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        if not isinstance(data, dict):
            log.warning("Impostazioni della web-app illeggibili: si usano quelle locali")
            return None
    if mark:
        try:
            _share_key(p, target, var, have.strip(), data)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
            log.warning("Chiave del Mac non mandata alla web-app: si riprova al prossimo giro (%s)", exc)
    return data


def apply(cfg: dict, data: dict | None) -> bool:
    """Mette nella configurazione del giro i valori validi scelti nella web-app.
    Torna True se la web-app gestisce la revisione (allora la sua chiave sostituisce quella locale)."""
    rv = (data or {}).get("review")
    if not isinstance(rv, dict):
        return False
    out = cfg["review"]
    out["from_web"] = True
    sealed = rv.get("api_key_enc")
    key = unseal(sealed) if isinstance(sealed, str) and sealed else rv.get("api_key")
    out["api_key"] = key if isinstance(key, str) and KEY_RE.fullmatch(key) else ""
    out["unreadable_fp"] = str(rv.get("key_fp") or "") if sealed and not out["api_key"] else ""
    if isinstance(rv.get("model"), str) and MODEL_RE.fullmatch(rv["model"]):
        out["model"] = rv["model"]
    if rv.get("effort") in EFFORTS:
        out["effort"] = rv["effort"]
    if isinstance(rv.get("enabled"), bool):
        out["enabled"] = rv["enabled"]
    days = {k: v for k in ("since", "paused_from")
            if isinstance(v := rv.get(k), str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", v)}
    out.update({"paused_from": "", **days})          # senza «since» vale quello locale: mai tutto l'arretrato
    return True


def remember(conn, cfg: dict) -> bool:
    """Tiene da parte nell'archivio (senza la chiave) le impostazioni appena lette: servono a «status» e
    alla pubblicazione, che non le rileggono dal server. True se sono cambiate."""
    rv = cfg["review"]
    now = json.dumps({"has_key": bool(rv.get("api_key")), "model": rv.get("model"), "effort": rv.get("effort"),
                      "enabled": bool(rv.get("enabled")), "since": rv.get("since") or "",
                      "paused_from": rv.get("paused_from") or ""})
    changed = D.meta_get(conn, "web_review") != now
    D.meta_set(conn, "web_review", now)
    conn.commit()
    return changed


def remembered(conn, cfg: dict) -> dict:
    """La configurazione con le ultime impostazioni lette dalla web-app, se ce ne sono."""
    web = json.loads(D.meta_get(conn, "web_review") or "null") or {}
    keep = {k: web[k] for k in ("model", "effort", "enabled", "since", "paused_from") if web.get(k) is not None}
    return {**cfg, "review": {**cfg["review"], **keep}}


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
    try:
        _write(p, target, var + "/review_check.json", json.dumps(result, ensure_ascii=False))
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError) as exc:
        log.warning("Esito della verifica non scritto sul server: %s", exc)
        return False
    return True
