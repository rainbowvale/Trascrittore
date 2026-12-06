#!/bin/bash
# Lanciato da launchd ogni ora. Il programma decide da solo se c'è da fare: l'aggiornamento
# da Telegram parte una volta al giorno (dopo daily_time), poi trascrive ciò che resta in coda.
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
cd "$ROOT" || exit 1

# Ambiente rotto (es. Homebrew ha rimosso la versione di Python usata): si ripara da solo.
if ! "$ROOT/.venv/bin/python" -c 'import telethon, mlx_whisper' 2>/dev/null; then
  echo "$(date '+%F %T') ambiente Python non valido: lo ricreo"
  if ! "$ROOT/scripts/setup.sh"; then
    osascript -e 'display notification "Ambiente Python da riparare: esegui scripts/setup.sh" with title "Trascrittore"'
    exit 1
  fi
fi

# caffeinate: il Mac non va in stop per inattività mentre lavora (un primo giro può durare ore).
exec /usr/bin/caffeinate -i -m "$ROOT/trascrittore" run --if-due
