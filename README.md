# Trascrittore

Archivia ogni giorno una chat di gruppo Telegram, trascrive i messaggi vocali e mette
tutto in una web-app privata di `cittadinodelmondo.com`. Si entra dalla card
«Trascrittore» di [home.cittadinodelmondo.com](https://home.cittadinodelmondo.com).

- Archivio a partire dal **1° aprile 2025**.
- Testi, vocali e videomessaggi trascritti, più foto, sticker, sondaggi ecc. come segnaposto.
- Gira da solo ogni giorno e recupera i giorni persi se il Mac era spento.
- Nella web-app: calendario, lettura giorno per giorno, ricerca nei testi e nei vocali
  (con filtri per tipo, persone e periodo), export del giorno o del mese in TXT, Markdown
  o Word. Si usa anche dal telefono, dove si può aggiungere alla schermata Home, e segue il
  tema chiaro o scuro del dispositivo.
- Facoltativo: Claude rilegge le trascrizioni e corregge le parole capite male da Whisper.
  Chiave API, modello ed effort si scelgono nella pagina Impostazioni della web-app (vedi
  [Revisione con Claude](#revisione-con-claude)).
- Ogni giorno una copia dell'archivio va sul server: se il Mac si rompe o si cambia, si
  riparte da lì (vedi [Backup e cambio di Mac](#backup-e-cambio-di-mac)).

> **Il repository è pubblico.** Qui c'è solo il codice. Chat, trascrizioni, vocali,
> sessione Telegram, credenziali e dati del server restano sul Mac, in file esclusi da git
> (vedi `.gitignore`).

## Come funziona

```
 Mac (worker Python, ogni ora via launchd)              Server (Hostinger)
 ┌───────────────────────────────────────────┐   scp    ┌──────────────────────────────┐
 │ Telegram (account utente, Telethon)       │ ───────▶ │ trascrittore_app/  (web-app) │
 │   → data/archivio.sqlite  (archivio)      │          │   var/archivio.sqlite (lett.)│
 │   → data/media/…          (vocali .ogg)   │          │   PHP + JS, login SSO di home│
 │ Whisper large-v3-turbo su GPU (MLX)       │          │ backups/trascrittore/        │
 │   → trascrizioni nell'archivio            │          │   archivio-<data>.sqlite.gz  │
 │ Claude via API (facoltativo, solo testo)  │          └──────────────────────────────┘
 │   → correzioni alle trascrizioni          │
 └───────────────────────────────────────────┘
```

1. **Aggiornamento da Telegram.** Una volta al giorno, dopo le 06:00, scarica i messaggi
   nuovi e rilegge gli ultimi 3 giorni per prendere le modifiche. La prima volta scarica
   tutto dal 1° aprile 2025. Si usa l'account Telegram dell'utente, non un bot: un bot non
   vede i messaggi arrivati prima che entrasse nel gruppo. Un vocale che non si scarica resta
   in attesa e si riprova a ogni giro. Se il gruppo diventa un supergruppo, l'archivio
   continua da lì senza interruzioni.
2. **Trascrizione.** I vocali e i videomessaggi sono trascritti sul Mac, con il modello
   `mlx-community/whisper-large-v3-turbo` sulla GPU Apple Silicon (circa 50 volte più veloce
   del tempo reale). Niente servizi cloud, niente costi, l'audio non esce dal Mac.
   Un filtro toglie le «allucinazioni» tipiche di Whisper in italiano (es. «Sottotitoli
   creati dalla comunità Amara.org»). Sul silenzio finale Whisper a volte inventa un
   «Grazie»: se il vocale finisce così il Mac ne riascolta la coda, e se non lo sente di nuovo
   lo toglie. Se in un tratto si sente parlare ma nel testo non c'è quasi niente, oppure
   compaiono lettere di altri alfabeti, Whisper si è inceppato e il vocale si riprova subito.
3. **Revisione (facoltativa).** Claude rilegge le trascrizioni dei giorni già chiusi e le
   rende scorrevoli: frasi, punteggiatura e parole capite male, senza riassumere né
   riscrivere. Ogni giornata torna in un minuto o due, nello stesso giro.
4. **Pubblicazione.** Dall'archivio si crea una copia di sola lettura con l'indice di
   ricerca e la si carica sul server, al posto della precedente. Durante una
   trascrizione lunga, come la prima, la copia si aggiorna ogni 20 minuti.
5. **Backup.** Alla fine del giro, se l'archivio è cambiato (di solito una volta al
   giorno), una copia compressa e verificata va sul server, fuori dal sito.

Il job di launchd parte ogni ora e al login. Se il Mac dormiva o era spento, recupera al
risveglio o all'accensione. Mentre lavora tiene il Mac sveglio (`caffeinate`).

**Se qualcosa non va.** Ogni parte del giro è indipendente: se la revisione o Whisper si
fermano, backup e pubblicazione si fanno lo stesso. Arriva una notifica di macOS per ogni tipo
di problema (al massimo una ogni 12 ore per tipo) e la web-app lo segnala in alto e nel
riquadro sullo stato dell'archivio; un errore di pubblicazione lì non può arrivare, quindi si
vede solo nella notifica e in `./trascrittore status`. In particolare:

- se Whisper non funziona per nessun file (per esempio manca `ffmpeg`) i vocali restano in
  coda; se il problema è un singolo file, dopo tre tentativi risulta non riuscito;
- se per 4 giorni non arriva nessun messaggio arriva un avviso: può essere un silenzio vero,
  oppure la chat non si legge più.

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
| `./trascrittore run` | giro completo adesso: Telegram, trascrizioni, revisione, backup, pubblicazione |
| `./trascrittore sync [--since AAAA-MM-GG]` | solo l'aggiornamento da Telegram (con `--since` rilegge da quella data) |
| `./trascrittore transcribe [--limit N]` | solo le trascrizioni in coda |
| `./trascrittore publish` | ricrea e carica la copia per la web-app |
| `./trascrittore backup` | carica subito un backup dell'archivio sul server |
| `./trascrittore restore --check` | scarica l'ultimo backup e lo verifica, senza toccare niente |
| `./trascrittore restore [--date AAAA-MM-GG] [--force]` | rimette l'archivio dal backup (con `--force` sostituisce quello esistente, che resta in `data/`) |
| `./trascrittore review` | revisione con Claude: riepilogo e stima dei costi (vedi [sotto](#revisione-con-claude)) |
| `./trascrittore retry` | rimette in coda i vocali non scaricati o non trascritti e le revisioni non riuscite |
| `./trascrittore chats` | elenca le conversazioni dell'account (per trovare il nome esatto) |
| `./trascrittore login` | accesso a Telegram e scelta della chat |

Log: `data/logs/trascrittore.log` (worker) e `data/logs/launchd.log` (avvii automatici).

## Configurazione

`config.local.json` contiene solo i valori diversi dai predefiniti, che sono in
`worker/trascrittore/config.py`:

- `start_date`: primo giorno archiviato (predefinito `2025-04-01`).
- `daily_time`: ora dopo la quale parte l'aggiornamento del giorno (predefinito `06:00`).
- `quiet_days`: dopo quanti giorni senza messaggi avvisare (predefinito 4, `0` = mai).
- `transcription.initial_prompt`: frase con i nomi propri ricorrenti, per farli scrivere
  bene a Whisper.
- `transcription.kinds`: cosa trascrivere (predefinito `voice` e `video_note`: vocali e
  videomessaggi).
- `aliases`: `{"<id mittente Telegram>": "Nome"}` per cambiare il nome mostrato.
- `publish.every_minutes`: ogni quanto ripubblicare durante le trascrizioni lunghe.
- `backup`: `remote_dir` (cartella sul server, relativa alla home e fuori da
  `public_html`; predefinita `backups/trascrittore`), `keep_days` (14), `keep_months` (12),
  `enabled` (`true`). Usa lo stesso accesso SSH di `publish`.
- `review`: `enabled` (revisione automatica dei giorni nuovi, predefinito `false`),
  `model` (`claude-opus-5-5`), `effort` (`medium`), `since` (primo giorno della revisione
  automatica), `context` (chi c'è nel gruppo, soprannomi, luoghi e parole che Whisper sbaglia
  spesso: Claude lo legge prima di ogni giornata; se vuoto usa
  `transcription.initial_prompt`), `api_key` (la scrive `./trascrittore review --key`).
  Se nella pagina Impostazioni della web-app c'è qualcosa di salvato, chiave, modello,
  effort, interruttore e `since` vengono da lì.

## Revisione con Claude

Whisper spesso non mette la punteggiatura, mette le maiuscole a caso e a volte sbaglia nomi,
parole rare o frasi dette male: ne esce un blocco unico che si legge a fatica. Claude rilegge
ogni giornata già chiusa, con i messaggi scritti intorno come contesto, e restituisce il testo
di ogni vocale in un italiano scorrevole: diviso in frasi, con la punteggiatura, con le parole
capite male corrette e senza esitazioni («ehm») né parole ripetute per sbaglio. Resta una
trascrizione: non riassume, non aggiunge niente e lascia il modo di parlare, il dialetto e le
parole di chi parla. I pezzi che non si capiscono restano com'erano e sono segnati come incerti.

- La trascrizione di Whisper resta nell'archivio: il testo rivisto è un livello in più. Il Mac
  lo confronta parola per parola con quello di Whisper e scarta le risposte troppo diverse dal
  vocale (riscritto, riassunto o allungato).
- Quello che non torna bene (testo scartato, vocale saltato, giornata rifiutata o troncata) si
  rimanda al giro dopo, con meno vocali per volta. Dopo tre tentativi quei vocali restano con il
  testo di Whisper e risultano «non riusciti»: lo dicono una notifica e la web-app. Se il Mac si
  spegne a metà, la revisione riparte da sola al giro successivo.
- Nella web-app i vocali riletti da Claude hanno l'etichetta «Rivisto dall'AI». I punti
  incerti sono sempre sottolineati a puntini. «Evidenzia le correzioni» segna in verde le
  parole cambiate: toccandole si vede che cosa aveva scritto Whisper. Punteggiatura e
  maiuscole non si evidenziano. «Testo di Whisper» fa vedere l'originale.
- La ricerca trova sia il testo rivisto sia quello di Whisper. Gli export usano il testo
  rivisto, con «(?)» dopo i punti incerti.
- Le richieste partono subito, una per giornata e quattro alla volta, e ogni giornata
  torna in un minuto o due. Si paga il prezzo pieno: la Batch API di Anthropic costerebbe la
  metà, ma può metterci ore (fino alla v0.6 si usava quella).
- Ad Anthropic va solo il testo: i messaggi del giorno e gli ultimi 12 prima di quel
  giorno, con i nomi di chi scrive. Mai l'audio. Anthropic non usa i dati mandati tramite
  API per addestrare i modelli.
- Costi indicativi con `claude-opus-5-5`: circa 3 $ per un mese di vocali, circa 60 $
  per tutti i circa 4.000 vocali da aprile 2025, poi una decina di centesimi al giorno. Claude
  riscrive ogni vocale per intero, quindi la risposta pesa più della lettura.
  `./trascrittore review` mostra la stima aggiornata, che dopo il primo invio usa i
  consumi misurati.

**Collegare Claude.** Serve un account sulla Console di Anthropic
(<https://platform.claude.com>), separato dall'abbonamento a Claude, con del credito in
Billing. Il modo più semplice è la pagina **Impostazioni** della web-app (l'ingranaggio in
alto a destra):

- **Chiave API di Anthropic.** Si crea su <https://platform.claude.com/settings/keys> e si
  incolla nella pagina. Sul server resta cifrata, in `var/settings.json` (permessi 600, mai
  raggiungibile dal web): la può aprire solo il Mac, con la chiave privata che tiene in
  `data/impostazioni.pem`. La pagina ne mostra le ultime quattro cifre e rifiuta le chiavi
  Admin. Il Mac manda al server quello che serve per cifrarla al primo giro: fino ad allora la
  pagina non accetta chiavi. Con un Mac nuovo, senza la vecchia cartella `data/`, la chiave si
  incolla di nuovo.
- **Modello.** L'elenco non è fisso: il Mac lo legge dall'account Anthropic (Models API,
  gratis) una volta al giorno, insieme alla prova della chiave, così i modelli nuovi
  compaiono da soli. In vista c'è il più recente di ogni famiglia (Opus consigliato, Sonnet,
  Haiku, Fable); le versioni precedenti sono sotto «Altri modelli». Restano fuori i
  modelli che non accettano l'effort (Haiku 4.5): la revisione lo manda sempre. Accanto a ognuno c'è il
  costo stimato al mese, calcolato sui vocali degli ultimi 30 giorni; per un modello non
  ancora in listino si usa il prezzo del più recente della stessa famiglia.
- **Ragionamento (effort).** Basso, medio o alto. Per questo lavoro il consigliato è
  **medio**: si tratta di dividere le frasi, mettere la punteggiatura e riconoscere le
  parole capite male usando il contesto della giornata, e medio basta. Alto costa di più e qui aggiunge poco.
- **Revisione automatica.** L'interruttore. Quando si accende vale da quel giorno in poi: i
  giorni precedenti sono l'arretrato (vedi sotto). Se la si spegne e poi la si riaccende, la
  pagina dice quanti vocali sono rimasti da rivedere nel frattempo e quanto costano, e chiede
  se mandarli. Finché non si risponde non parte niente.

Il Mac legge queste impostazioni a ogni giro, cioè ogni ora. Quando cambiano la chiave o il
modello, e comunque una volta al giorno, prova l'accesso, gratis, e rimanda l'esito alla pagina: «Funziona» oppure «Non
funziona» con il motivo. Per non aspettare il giro c'è `./trascrittore review --check`.
Quello che è salvato nella pagina vale più di `config.local.json`.

In alternativa ci si collega dal Terminale del Mac, in uno di questi due modi:

- Accesso dal browser, senza chiavi da copiare:

  ```bash
  brew install anthropics/tap/ant
  ant auth login
  ```

  Si approva nella scheda del browser che si apre. L'accesso scade dopo qualche settimana:
  da allora la revisione si ferma, con una notifica, finché non si rifà il login.

- Chiave API, creata su <https://platform.claude.com/settings/keys>. Non scade, quindi va
  meglio per la revisione automatica di tutti i giorni:

  ```bash
  ./trascrittore review --key
  ```

  La chiede senza mostrarla e la salva in `config.local.json`, che ha permessi 600 ed è
  escluso da git.

Poi `./trascrittore review --check` verifica l'accesso senza spendere niente.

> Chi usa Claude Code: se avvisa che il suo `/login` sta per scadere o è scaduto, va
> rifatto subito. Altrimenti Claude Code può passare da solo all'accesso di
> `ant auth login`, e la conversazione verrebbe mandata all'organizzazione della Console e
> fatturata lì.

**Uso.**

| Comando | Cosa fa |
|---|---|
| `./trascrittore review` | riepilogo e stima dei costi di tutti i giorni da rivedere |
| `./trascrittore review --month 2025-04` | rivede un mese adesso e aggiorna la web-app |
| `./trascrittore review --from AAAA-MM-GG --to AAAA-MM-GG` | manda un periodo |
| `./trascrittore review --all` | manda tutti i giorni ancora da rivedere |
| `./trascrittore review --yes --month …` | come sopra, senza chiedere conferma |
| `./trascrittore review --estimate --all` | solo la stima, senza mandare niente (va con ogni scelta dei giorni) |
| `./trascrittore review --model claude-sonnet-5-5 --month …` | usa un altro modello per questo invio |
| `./trascrittore review --cancel` | ferma la revisione in corso, anche quella del giro automatico |
| `./trascrittore review --export --all` | scrive i giorni da rivedere in file per Claude Code (vedi sotto) |
| `./trascrittore review --export --redo --all` | come sopra, più i vocali rivisti con le regole di prima (fino alla v0.5), da rifare |
| `./trascrittore review --import` | applica le risposte scritte da Claude Code e aggiorna la web-app |

Prima di mandare qualcosa il comando mostra giorni, vocali e costo stimato, e chiede conferma.
Poi aspetta le risposte, giornata per giornata, e alla fine aggiorna la web-app. Ctrl-C non fa
partire altre giornate e aspetta quelle già mandate, che si pagano comunque; un secondo Ctrl-C
esce subito, e quelle a metà restano da rivedere. Si rivedono solo i giorni chiusi, mai quello
in corso. Se un vocale viene ritrascritto, la sua revisione si azzera e torna da fare.

**Revisione automatica.** Si accende dalla pagina Impostazioni, oppure con
`"review": {"enabled": true}` in `config.local.json`. Ogni giro manda in revisione i giorni
chiusi non ancora rivisti: tutti, oppure solo quelli da `review.since` in poi. Dalla pagina
`since` è il giorno in cui la si accende. Da `config.local.json`, senza `since`, il primo giro
manda anche tutto l'arretrato.

**L'arretrato con Claude Code, senza API.** I giorni già archiviati si possono far rivedere
da Claude Code invece che dall'API. Non si paga l'API, ma si usano i limiti del proprio
abbonamento a Claude.

```bash
./trascrittore review --export --all
```

Scrive in `data/claude-code/` un file di testo per giorno (`giorni/AAAA-MM-GG.txt`, lo
stesso testo che andrebbe all'API) e `ISTRUZIONI.md`, con le stesse regole che riceve
l'API. Claude Code scrive una risposta per giorno in `risposte/AAAA-MM-GG.json`. Conviene
dividere i giorni in gruppi di circa due settimane, uno per agente, con effort medio.
Poi:

```bash
./trascrittore review --import
```

Applica le risposte e aggiorna la web-app. Si può ripetere quando si vuole: salta le
risposte già applicate e riapplica quelle ritoccate dopo. Lascia stare i vocali che nel
frattempo sono stati ritrascritti o rivisti con l'API. Anche `data/claude-code/` resta sul
Mac, fuori da git. Contiene i testi della chat e, finita l'importazione, non serve più: si può
buttare.

Fino alla versione 0.5 la revisione correggeva solo le parole sbagliate e lasciava la
punteggiatura di Whisper. `./trascrittore status` dice quanti vocali sono stati rivisti così;
`--export --redo` li esporta di nuovo, partendo dal testo di Whisper, per rifarli con le regole
del testo scorrevole. Se la risposta nuova è troppo diversa dal vocale resta la revisione di
prima.

## Backup e cambio di Mac

| | Mac (`data/`) | Server |
|---|---|---|
| Archivio: messaggi, trascrizioni, revisioni di Claude, mittenti | `archivio.sqlite` | un backup al giorno in `~/backups/trascrittore/` |
| Copia per la web-app (sola lettura) | `publish/` | `trascrittore_app/var/` |
| Vocali (audio) | `media/` | no: restano su Telegram e si riscaricano |
| Sessione Telegram e credenziali | `telegram.session`, `config.local.json` | mai |
| Accesso a Claude | chiave in `config.local.json` o login di `ant` in `~/.config/anthropic/` | solo la chiave messa nella pagina Impostazioni, cifrata: si apre con `impostazioni.pem`, che resta sul Mac |

Il backup è un file `archivio-AAAA-MM-GG.sqlite.gz`, in una cartella con permessi 700
fuori dal sito, raggiungibile solo via SSH. Arriva come `.part` e prende il nome definitivo
solo se il checksum calcolato sul server coincide con quello del Mac. Restano le ultime 14
copie più la più recente di ognuno degli ultimi 12 mesi. Se un backup non riesce arriva una
notifica, la web-app lo segnala nel riquadro sullo stato dell'archivio e il giro successivo
riprova. Ogni tanto conviene una prova: `./trascrittore restore --check`.

**Mac nuovo con Assistente Migrazione.** La cartella del progetto passa intera, con
`data/`. Sul vecchio Mac si toglie prima l'avvio automatico
(`scripts/install_launchd.sh --remove`): due Mac sulla stessa sessione Telegram
rischiano che Telegram la revochi. Sul nuovo si rilanciano `scripts/setup.sh` e
`scripts/install_launchd.sh`, che non fanno danni se è già tutto a posto.

**Mac nuovo da zero, o il vecchio non c'è più.**

1. `git clone https://github.com/rainbowvale/Trascrittore.git` e `scripts/setup.sh`.
2. `config.local.json` con la sezione `publish` (modello in `config.local.example.json`).
   Serve una chiave SSH per il server: se la vecchia è persa se ne crea una nuova
   (`ssh-keygen -t ed25519`) e la si aggiunge in hPanel → Avanzate → Accesso SSH.
3. `./trascrittore restore`: scarica l'ultimo backup, lo verifica e lo mette in `data/`.
4. `./trascrittore login`: nuovo accesso a Telegram, perché la sessione non è nel backup.
   Alla fine propone di attivare l'avvio automatico.
5. Se si usa la revisione con Claude: dopo il primo giro si incolla di nuovo la chiave nella
   pagina Impostazioni, oppure `ant auth login` o `./trascrittore review --key` (le revisioni
   già fatte sono nel backup), più la sezione `review` di `config.local.json`.

Il primo giro scarica solo i messaggi arrivati dopo il backup. I vocali già trascritti non
servono più: la trascrizione è nel backup. Se il backup mancasse si riparte da zero: il
primo giro riscarica da Telegram tutta la chat dal 1° aprile 2025 e ritrascrive i vocali in
qualche ora, ma i messaggi cancellati da Telegram nel frattempo non tornano.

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
worker/trascrittore/   worker Python: telegram_sync, transcribe, review, publish, backup, db, config
webapp/                web-app PHP (index.php, api/, assets/, lib/), versione in VERSION
scripts/               setup, deploy, launchd, dati di prova
trascrittore           comando da terminale (usa .venv)
```

La versione dell'app è in `webapp/VERSION`, che vale anche per il worker.
