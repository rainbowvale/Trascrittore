#!/usr/bin/env bash
# Pubblica la web-app (cartella webapp/) sul server e controlla che risponda come deve.
#
#   scripts/deploy_webapp.sh           deploy + verifiche
#   scripts/deploy_webapp.sh --check   solo le verifiche HTTP
#
# Server, porta, utente e chiave SSH si leggono da config.local.json (sezione "publish"),
# che resta su questo Mac: il repository è pubblico.
#
# Si pubblicano SOLO i file che git considera parte del progetto (tracciati o nuovi ma non
# ignorati): le regole di .gitignore valgono anche qui, quindi non partono mai il
# lib/config.php di sviluppo (autenticazione spenta) né il contenuto di var/ (archivio di
# prova, cache). L'archivio vero lo carica il worker (trascrittore publish).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/webapp"
CFG="${TRASCRITTORE_CONFIG:-$ROOT/config.local.json}"

command -v jq >/dev/null || { echo "✖ Serve jq (su macOS è in /usr/bin/jq)." >&2; exit 1; }
[ -f "$CFG" ] || { echo "✖ Manca $CFG (sezione \"publish\": ssh_host, ssh_port, ssh_user, ssh_key)." >&2; exit 1; }

cfg() { jq -r "$1 // empty" "$CFG"; }
SSH_HOST=$(cfg .publish.ssh_host)
SSH_PORT=$(cfg .publish.ssh_port); SSH_PORT=${SSH_PORT:-22}
SSH_USER=$(cfg .publish.ssh_user)
SSH_KEY=$(cfg .publish.ssh_key); SSH_KEY=${SSH_KEY/#\~/$HOME}
APP_DIR=$(cfg .publish.remote_app_dir); APP_DIR=${APP_DIR:-domains/cittadinodelmondo.com/public_html/trascrittore_app}
HOME_APP_DIR=$(cfg .publish.home_app_dir); HOME_APP_DIR=${HOME_APP_DIR:-domains/cittadinodelmondo.com/public_html/home_app}
SUBDOMAIN_URL="https://trascrittore.cittadinodelmondo.com"

# URL del percorso sul dominio principale (domains/<dominio>/public_html/<cartella> → https://<dominio>/<cartella>)
if [[ "$APP_DIR" =~ ^domains/([^/]+)/public_html/(.+)$ ]]; then
  APEX_URL="https://${BASH_REMATCH[1]}/${BASH_REMATCH[2]%/}"
else
  APEX_URL=""
fi

# ── Verifiche HTTP (anche da sole, con --check) ─────────────────────────────
FAILED=0
expect() {  # expect <url> <codici accettati, es. "403 404"> [prefisso del redirect]
  local url=$1 want=$2 loc_prefix=${3:-} out code loc
  out=$(curl -s -o /dev/null --max-time 25 -w '%{http_code} %{redirect_url}' "$url" || true)
  code=${out%% *}; loc=${out#* }
  if [[ " $want " == *" $code "* ]] && { [ -z "$loc_prefix" ] || [[ "$loc" == $loc_prefix* ]]; }; then
    printf '  ✔ %-3s %s\n' "$code" "$url"
  else
    printf '  ✖ %-3s %s   (atteso: %s%s)\n' "$code" "$url" "$want" "${loc_prefix:+ → $loc_prefix…}" >&2
    FAILED=1
  fi
}

expect_header() {  # expect_header <url> <nome dell'intestazione>
  if curl -sI --max-time 25 "$1" | grep -qi "^$2:"; then
    printf '  ✔ %s: %s\n' "$2" "$1"
  else
    printf '  ✖ manca %s: %s\n' "$2" "$1" >&2
    FAILED=1
  fi
}

check_site() {  # check_site <url base>
  local base=$1
  # pagina: senza login si va al login centralizzato di home (o, dal vecchio percorso, al sottodominio)
  expect "$base/" "302" "https://"
  expect "$base/api/calendar.php" "401"              # API: 401 in JSON, mai la pagina
  expect "$base/assets/app.css" "200"
  expect "$base/assets/app.js" "200"
  expect "$base/assets/icon-180.png" "200"           # icona per la schermata Home del telefono
  expect "$base/trascrittore.webmanifest" "200"
  # sulla pagina e non su un file di assets/: quelli li tiene in memoria la CDN, anche con intestazioni vecchie
  expect_header "$base/" "Strict-Transport-Security"
  expect "$base/lib/config.php" "403 404"            # interni: non esistono per il web
  expect "$base/lib/auth.php" "403 404"
  expect "$base/var/archivio.sqlite" "403 404"
  expect "$base/var/subdomain_check.json" "403 404"
  expect "$base/var/settings.json" "403 404"           # c'è la chiave API (cifrata): mai leggibile dal web
  expect "$base/var/review_check.json" "403 404"
  expect "$base/var/mac_key.pem" "403 404"
  expect "$base/lib/settings.php" "403 404"
  expect "$base/.htaccess" "403 404"
  expect "$base/default.php" "403 404"                 # la pagina segnaposto di Hostinger
}

run_checks() {
  echo "▶ Verifiche HTTP"
  if [ -n "$APEX_URL" ]; then check_site "$APEX_URL"; fi
  if curl -s -o /dev/null --max-time 15 "$SUBDOMAIN_URL/"; then
    check_site "$SUBDOMAIN_URL"
  else
    echo "  · $SUBDOMAIN_URL non risponde ancora (sottodominio da creare in hPanel): salto"
  fi
  if [ "$FAILED" -ne 0 ]; then
    echo "✖ Qualche verifica non è andata: leggi le righe con ✖ qui sopra." >&2
    exit 1
  fi
}

if [ "${1:-}" = "--check" ]; then run_checks; echo "✔ Verifiche superate."; exit 0; fi

for k in ssh_host ssh_user; do
  [ -n "$(cfg ".publish.$k")" ] || { echo "✖ In $CFG manca publish.$k" >&2; exit 1; }
done
SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=30 -o StrictHostKeyChecking=accept-new -o LogLevel=ERROR)
[ -n "$SSH_KEY" ] && SSH_OPTS=(-i "$SSH_KEY" -o IdentitiesOnly=yes "${SSH_OPTS[@]}")
TARGET="$SSH_USER@$SSH_HOST"

# ── Pacchetto: solo i file del progetto, con un controllo in più sui file privati ──────
echo "▶ Impacchetto webapp/ (v$(cat "$SRC/VERSION")) …"
FILES=()
while IFS= read -r -d '' f; do
  [ -f "$SRC/$f" ] || continue                       # tracciato ma cancellato in locale
  case "$f" in
    lib/config.php|*.sqlite|*.sqlite-*|*.session|*.db|*.log|*.bak*|*config.local*)
      echo "✖ $f non deve essere pubblicato: controlla .gitignore" >&2; exit 1 ;;
    var/*)
      [[ "$f" == var/.htaccess || "$f" == var/.gitkeep ]] || { echo "✖ var/ contiene $f: fermo il deploy" >&2; exit 1; } ;;
  esac
  FILES+=("$f")
done < <(git -C "$SRC" ls-files -z --cached --others --exclude-standard -- .)
[ ${#FILES[@]} -gt 0 ] || { echo "✖ Nessun file da pubblicare (la cartella è un repository git?)" >&2; exit 1; }

TAR=$(mktemp "${TMPDIR:-/tmp}/trascrittore_webapp.XXXXXX")
trap 'rm -f "$TAR"' EXIT
# COPYFILE_DISABLE=1 + --no-xattrs: niente file AppleDouble "._*" né attributi estesi di macOS
(cd "$SRC" && printf '%s\0' "${FILES[@]}" | COPYFILE_DISABLE=1 tar --no-xattrs --null -czf "$TAR" -T -)
echo "  ${#FILES[@]} file, $(( $(stat -f %z "$TAR") / 1024 )) KB"

echo "▶ Carico sul server …"
REMOTE_TAR=".trascrittore_webapp.tar.gz"
scp -q -P "$SSH_PORT" "${SSH_OPTS[@]}" "$TAR" "$TARGET:$REMOTE_TAR"

echo "▶ Installo e configuro …"
# Heredoc fra apici ('EOF'): arriva sul server così com'è; i percorsi passano come argomenti.
REMOTE_CMD="bash -s -- $(printf '%q ' "$APP_DIR" "$HOME_APP_DIR" "$REMOTE_TAR")"
if ! ssh -p "$SSH_PORT" "${SSH_OPTS[@]}" "$TARGET" "$REMOTE_CMD" <<'EOF'
set -euo pipefail
APP="$HOME/$1"
HOME_APP="$HOME/$2"
TARF="$HOME/$3"
trap 'rm -f "$TARF"' EXIT

mkdir -p "$APP/var"
NEW_LIST=$(mktemp)
tar -tzf "$TARF" | sed 's#^\./##' | grep -v '/$' | LC_ALL=C sort > "$NEW_LIST"
tar -xzf "$TARF" -C "$APP"
find "$APP" -name '._*' -delete

# File tolti dal progetto: il tar aggiunge ma non cancella. Si rimuovono solo i file
# pubblicati dal deploy precedente e assenti in questo (mai var/ né lib/config.php).
MANIFEST="$APP/var/.deploy-manifest"
if [ -f "$MANIFEST" ]; then
  LC_ALL=C comm -23 "$MANIFEST" "$NEW_LIST" | while IFS= read -r f; do
    case "$f" in ""|/*|*..*|var/*|lib/config.php) continue ;; esac
    rm -f -- "$APP/$f" && echo "  rimosso (non più nel progetto): $f"
  done
fi
mv -f "$NEW_LIST" "$MANIFEST"

# Permessi espliciti (non quelli del tar): il web server deve leggere i file pubblici,
# mentre archivio, cache e configurazione restano solo dell'utente.
find "$APP" -type d -exec chmod 755 {} +
find "$APP" -type f -exec chmod 644 {} +
chmod 700 "$APP/var"
find "$APP/var" -type f ! -name '.htaccess' ! -name '.gitkeep' -exec chmod 600 {} +

# lib/config.php: creato solo se manca. Il token_secret dell'SSO dev'essere identico a
# quello di home_app: si copia dentro UN'UNICA invocazione PHP, così il segreto non passa
# per argomenti, variabili d'ambiente o output.
if [ ! -f "$APP/lib/config.php" ]; then
  /usr/bin/php -r '
    $h = @include $argv[1];
    $secret = is_array($h) ? (string) ($h["auth"]["token_secret"] ?? "") : "";
    if ($secret === "") { fwrite(STDERR, "ERRORE: token_secret non trovato in " . $argv[1] . "\n"); exit(1); }
    $cfg = ["auth" => [
      "enabled"      => true,
      "token_secret" => $secret,
      "cookie_name"  => (string) ($h["auth"]["cookie_name"] ?? "cdm_auth"),
    ]];
    umask(077);
    $tmp = $argv[2] . ".tmp";
    if (file_put_contents($tmp, "<?php\nreturn " . var_export($cfg, true) . ";\n") === false || !rename($tmp, $argv[2])) {
      fwrite(STDERR, "ERRORE: impossibile scrivere " . $argv[2] . "\n"); exit(1);
    }
  ' "$HOME_APP/config.php" "$APP/lib/config.php"
  echo "  config.php creato (token_secret copiato da home_app)"
else
  echo "  config.php già presente: lasciato invariato"
fi
chmod 600 "$APP/lib/config.php"

# (sul server non c'è /dev/fd, quindi niente "< <(...)": si legge l'output di php -l)
LINT=$(find "$APP" -path "$APP/var" -prune -o -name '*.php' -exec /usr/bin/php -l {} \; 2>&1 || true)
if printf '%s\n' "$LINT" | grep -v '^No syntax errors detected' | grep -q .; then
  printf '%s\n' "$LINT" | grep -v '^No syntax errors detected' >&2
  exit 1
fi
echo "  lint PHP: $(printf '%s\n' "$LINT" | grep -c '^No syntax errors detected') file senza errori"

# SSO: se il token_secret manca o è diverso da quello di home_app nessuno riesce a
# entrare e il sito non mostra errori. Confronto a tempo costante, nulla stampato.
/usr/bin/php -r '
  $h = @include $argv[1];
  $v = @include $argv[2];
  $a = is_array($h) ? (string) ($h["auth"]["token_secret"] ?? "") : "";
  $b = is_array($v) ? (string) ($v["auth"]["token_secret"] ?? "") : "";
  if ($b === "")            { fwrite(STDERR, "ATTENZIONE: config.php senza token_secret: il login SSO non funziona\n"); exit(1); }
  if ($a === "")            { fwrite(STDERR, "ATTENZIONE: impossibile leggere il token_secret di home_app per la verifica\n"); exit(1); }
  if (!hash_equals($a, $b)) { fwrite(STDERR, "ATTENZIONE: token_secret diverso da quello di home_app: il login SSO non funziona\n"); exit(1); }
  echo "  SSO: token_secret allineato a home_app\n";
' "$HOME_APP/config.php" "$APP/lib/config.php"

# Archivio già pubblicato dal worker? (solo i numeri)
/usr/bin/php -r '
  $f = $argv[1];
  if (!is_file($f)) { echo "  archivio: non ancora pubblicato (lo carica il worker)\n"; exit(0); }
  $db = new PDO("sqlite:" . $f, null, null, [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION]);
  $r = $db->query("SELECT COUNT(*) AS n, MIN(day) AS a, MAX(day) AS b FROM messages")->fetch(PDO::FETCH_ASSOC);
  printf("  archivio: %d messaggi (%s → %s)\n", $r["n"], $r["a"] ?? "-", $r["b"] ?? "-");
' "$APP/var/archivio.sqlite"
EOF
then
  echo "✖ Deploy NON concluso correttamente: leggi i messaggi qui sopra." >&2
  exit 1
fi

run_checks
echo "✔ Deploy completato."
