#!/bin/bash
# Crea (o ripara) l'ambiente Python del Trascrittore e scarica il modello Whisper.
# Idempotente: si può rilanciare quando si vuole.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# Python di Homebrew con il numero di versione nel percorso: se Homebrew aggiorna
# "python3", l'ambiente resta agganciato alla stessa versione.
PY=""
for cand in /opt/homebrew/opt/python@3.14/bin/python3.14 /opt/homebrew/opt/python@3.13/bin/python3.13 \
            /opt/homebrew/opt/python@3.12/bin/python3.12 "$(command -v python3 || true)"; do
  if [ -n "$cand" ] && [ -x "$cand" ]; then PY="$cand"; break; fi
done
[ -n "$PY" ] || { echo "Python 3 non trovato (brew install python)" >&2; exit 1; }
command -v ffmpeg >/dev/null || { echo "ffmpeg non trovato (brew install ffmpeg)" >&2; exit 1; }

if ! "$ROOT/.venv/bin/python" -c 'import sys' 2>/dev/null; then
  echo "▶ Creo l'ambiente Python con $PY"
  rm -rf "$ROOT/.venv"
  "$PY" -m venv "$ROOT/.venv"
fi
echo "▶ Installo le dipendenze"
"$ROOT/.venv/bin/python" -m pip install -q --upgrade pip
"$ROOT/.venv/bin/python" -m pip install -q -r "$ROOT/worker/requirements.txt"

echo "▶ Controllo il modello Whisper (la prima volta scarica ~1,6 GB)"
PYTHONPATH="$ROOT/worker" "$ROOT/.venv/bin/python" - <<'EOF'
from trascrittore import config as C
from trascrittore.transcribe import Transcriber
print("  modello:", Transcriber(C.load()["transcription"]).model_dir())
EOF

mkdir -p "$ROOT/data"
chmod 700 "$ROOT/data"
echo "✔ Ambiente pronto"
