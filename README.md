# Trascrittore

Archivia ogni giorno una chat di gruppo Telegram, trascrive i messaggi vocali e mette
tutto in una web-app privata di `cittadinodelmondo.com`. Si entra dalla card
«Trascrittore» di [home.cittadinodelmondo.com](https://home.cittadinodelmondo.com).

- Archivio a partire dal **1° aprile 2025**.
- Testi, vocali e videomessaggi trascritti, più foto, sticker, sondaggi ecc. come segnaposto.
- Gira da solo ogni giorno e recupera i giorni persi se il Mac era spento.
- Nella web-app: calendario, lettura giorno per giorno, ricerca nei testi e nei vocali
  (con filtri per tipo, persone e periodo), export del giorno o del mese in TXT, Markdown
  o Word. Si usa anche dal telefono.

> **Il repository è pubblico.** Qui c'è solo il codice. Chat, trascrizioni, vocali,
> sessione Telegram, credenziali e dati del server restano sul Mac, in file esclusi da git
> (vedi `.gitignore`).

## Come funziona

```
 Mac (worker Python, ogni ora via launchd)                 Server (Hostinger)
 ┌──────────────────────────────────────────┐   scp    ┌──────────────────────────────┐
 │ Telegram (account utente, Telethon)       │ ───────▶ │ trascrittore_app/            │
 │   → data/archivio.sqlite  (archivio)      │          │   var/archivio.sqlite (lett.)│
 │   → data/media/…          (vocali .ogg)   │          │   PHP + JS, login SSO di home│
 │ Whisper large-v3-turbo su GPU (MLX)       │          └──────────────────────────────┘
 │   → trascrizioni nell'archivio            │
 └──────────────────────────────────────────┘
```

1. **Aggiornamento da Telegram.** Una volta al giorno, dopo le 06:00, scarica i messaggi
   nuovi e rilegge gli ultimi 3 giorni per prendere le modifiche. La prima volta scarica
   tutto dal 1° aprile 2025. Si usa l'account Telegram dell'utente, non un bot: un bot non
   vede i messaggi arrivati prima che entrasse nel gruppo.
2. **Trascrizione.** I vocali e i videomessaggi sono trascritti sul Mac, con il modello
   `mlx-community/whisper-large-v3-turbo` sulla GPU Apple Silicon (circa 50 volte più veloce
   del tempo reale). Niente servizi cloud, niente costi, l'audio non esce dal Mac.
   Un filtro toglie le «allucinazioni» tipiche di Whisper in italiano (es. «Sottotitoli
   creati dalla comunità Amara.org»).
3. **Pubblicazione.** Dall'archivio si crea una copia di sola lettura con l'indice di
   ricerca e la si carica sul server, al posto della precedente. Durante una
   trascrizione lunga, come la prima, la copia si aggiorna ogni 20 minuti.

Il job di launchd parte ogni ora e al login. Se il Mac dormiva o era spento, recupera al
risveglio o all'accensione. Mentre lavora tiene il Mac sveglio (`caffeinate`). Se qualcosa
non va arriva una notifica di macOS e la web-app lo segnala in alto e nel riquadro sullo stato
dell'archivio.

## Installazione (una volta sola)

Serve un Mac con Apple Silicon, Homebrew, Python 3.12 o più recente e `ffmpeg`
(`brew install ffmpeg`).

```bash
scripts/setup.sh
```

Crea l'ambiente Python in `.venv` e scarica il modello Whisper (1,6 GB).

**Credenziali Telegram.** Su <https://my.telegram.org> → «API development tools» si crea
un'app: titolo «Trascrittore», nome breve «trascrittore», piattaforma Desktop. Poi:

```bash
./trascrittore login
```

Chiede `api_id` e `api_hash`, il numero di telefono, il codice che arriva nell'app
Telegram e l'eventuale password della verifica in due passaggi, poi trova la chat.
Credenziali e sessione restano in `config.local.json` e `data/`, con permessi 600.

**Server.** In `config.local.json`, sezione `publish` (il modello è in
`config.local.example.json`): host, porta, utente e chiave SSH. Poi:

```bash
scripts/deploy_webapp.sh
```

Pubblica la web-app in `public_html/trascrittore_app` e crea sul server `lib/config.php`
con il segreto dell'SSO copiato da `home_app`. Alla fine verifica che le pagine
rispondano come devono (login richiesto, file interni non raggiungibili).
`scripts/deploy_webapp.sh --check` fa solo le verifiche.

Il sottodominio `trascrittore.cittadinodelmondo.com` si crea in hPanel → Domini →
Sottodomini, con cartella personalizzata `public_html/trascrittore_app`. Finché non esiste,
l'app risponde su `https://cittadinodelmondo.com/trascrittore_app/`. Quando il sottodominio
risponde, quel percorso porta lì da solo.

**Avvio automatico.** Alla fine di `./trascrittore login` il programma propone di
attivarlo. Si può fare anche a mano:

```bash
scripts/install_launchd.sh            # installa e avvia subito il primo giro
scripts/install_launchd.sh --remove   # lo toglie
```

## Comandi

| Comando | Cosa fa |
|---|---|
| `./trascrittore status` | riepilogo: periodo, messaggi, vocali, coda, ultimo aggiornamento, errori |
| `./trascrittore run` | giro completo adesso: Telegram, trascrizioni, pubblicazione |
| `./trascrittore sync [--since AAAA-MM-GG]` | solo l'aggiornamento da Telegram (con `--since` rilegge da quella data) |
| `./trascrittore transcribe [--limit N]` | solo le trascrizioni in coda |
| `./trascrittore publish` | ricrea e carica la copia per la web-app |
| `./trascrittore retry` | rimette in coda i vocali non scaricati o non trascritti |
| `./trascrittore chats` | elenca le conversazioni dell'account (per trovare il nome esatto) |
| `./trascrittore login` | accesso a Telegram e scelta della chat |

Log: `data/logs/trascrittore.log` (worker) e `data/logs/launchd.log` (avvii automatici).

## Configurazione

`config.local.json` contiene solo i valori diversi dai predefiniti, che sono in
`worker/trascrittore/config.py`:

- `start_date`: primo giorno archiviato (predefinito `2025-04-01`).
- `daily_time`: ora dopo la quale parte l'aggiornamento del giorno (predefinito `06:00`).
- `transcription.initial_prompt`: frase con i nomi propri ricorrenti, per farli scrivere
  bene a Whisper.
- `transcription.kinds`: cosa trascrivere (predefinito `voice` e `video_note`: vocali e
  videomessaggi).
- `aliases`: `{"<id mittente Telegram>": "Nome"}` per cambiare il nome mostrato.
- `publish.every_minutes`: ogni quanto ripubblicare durante le trascrizioni lunghe.

## Sviluppo

```bash
.venv/bin/python worker/tests/test_offline.py   # prove senza rete (dati inventati)
.venv/bin/python scripts/demo_data.py           # archivio DI PROVA in webapp/var/
php -S 127.0.0.1:8097 -t webapp                 # web-app in locale
```

In locale serve `webapp/lib/config.php` con `'enabled' => false` (vedi
`config.example.php`): lo script di deploy non lo pubblica mai, e non pubblica nulla di
`webapp/var/`.

Struttura:

```
worker/trascrittore/   worker Python: telegram_sync, transcribe, publish, db, config
webapp/                web-app PHP (index.php, api/, assets/, lib/), versione in VERSION
scripts/               setup, deploy, launchd, dati di prova
trascrittore           comando da terminale (usa .venv)
```

La versione dell'app è in `webapp/VERSION`, che vale anche per il worker.
