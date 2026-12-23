<?php
declare(strict_types=1);
require __DIR__ . '/lib/app.php';
tr_redirect_to_subdomain();   // dal percorso del dominio principale al sottodominio, quando esiste
auth_check();                 // login centralizzato su home (SSO): qui solo la verifica
tr_no_cache();

$VERSION = trim((string) (@file_get_contents(__DIR__ . '/VERSION') ?: '0.0.0'));
$cssV = @filemtime(__DIR__ . '/assets/app.css') ?: $VERSION;   // cache-bust automatico
$jsV  = @filemtime(__DIR__ . '/assets/app.js') ?: $VERSION;
$e = static fn($s) => htmlspecialchars((string) $s, ENT_QUOTES, 'UTF-8');
?>
<!doctype html>
<html lang="it">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Trascrittore · Cittadino del Mondo</title>
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#FFFFFF" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#181D24" media="(prefers-color-scheme: dark)">
<meta name="apple-mobile-web-app-title" content="Trascrittore">
<link rel="apple-touch-icon" href="assets/icon-180.png?v=<?= $e($VERSION) ?>">
<link rel="manifest" href="trascrittore.webmanifest?v=<?= $e($VERSION) ?>">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%231677B3'/%3E%3Cpath d='M8 9h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9l-5 4v-4H8a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z' fill='white'/%3E%3Cpath d='M10 13h12M10 17h8' stroke='%231677B3' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="assets/app.css?v=<?= $e($cssV) ?>">
</head>
<body class="v-day" data-version="<?= $e($VERSION) ?>">
<a class="skip" href="#content">Vai al contenuto</a>
<header class="topbar" id="topbar">
  <div class="topbar-inner">
    <a href="https://home.cittadinodelmondo.com" class="iconbtn back" id="back" aria-label="Torna alla home" title="Torna alla home"><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m12 19-7-7 7-7"/><path d="M19 12H5"/></svg></a>
    <div class="brand">
      <span class="logo" aria-hidden="true"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 17a2 2 0 0 1-2 2H6.828a2 2 0 0 0-1.414.586l-2.202 2.202A.71.71 0 0 1 2 21.286V5a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2z"/><path d="M7 11h10"/><path d="M7 15h6"/><path d="M7 7h8"/></svg></span>
      <div class="brand-text">
        <span class="app-name">Trascrittore</span>
        <span class="slash" aria-hidden="true">/</span>
        <span class="chat-name" id="chat-name"></span>
      </div>
    </div>
    <button class="iconbtn only-mobile" id="side-toggle" type="button" aria-controls="side" aria-expanded="false" aria-label="Apri il calendario"></button>
    <button class="iconbtn only-mobile" id="search-toggle" type="button" aria-controls="search-form" aria-expanded="false" aria-label="Cerca"><svg aria-hidden="true" width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg></button>
    <form class="search" id="search-form" role="search" autocomplete="off">
      <label for="q" class="sr">Cerca nei messaggi e nei vocali</label>
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
      <input type="search" id="q" name="q" placeholder="Cerca nei messaggi e nei vocali" spellcheck="false" enterkeyhint="search">
      <kbd aria-hidden="true">/</kbd>
      <button type="button" class="clear" id="q-clear" aria-label="Cancella la ricerca" hidden><svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
    </form>
    <div class="sync" id="sync"></div>
    <a class="iconbtn" id="settings-link" href="#/impostazioni" aria-label="Impostazioni" title="Impostazioni"><svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/></svg></a>
  </div>
</header>

<div class="layout">
  <aside class="side" id="side" aria-label="Calendario e archivio">
    <div class="side-head">
      <span class="side-title" id="side-title">Calendario</span>
      <button class="iconbtn" id="side-close" type="button" aria-label="Chiudi"><svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg></button>
    </div>
    <div class="side-body" id="side-body"></div>
  </aside>
  <main class="content" id="content" tabindex="-1">
    <section class="card notice"><p>Caricamento…</p></section>
  </main>
</div>
<div class="backdrop" id="backdrop" hidden></div>
<div id="live" class="sr" role="status" aria-live="polite"></div>

<script src="assets/app.js?v=<?= $e($jsV) ?>"></script>
</body>
</html>
