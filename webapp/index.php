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
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trascrittore · Cittadino del Mondo</title>
<meta name="robots" content="noindex, nofollow">
<meta name="theme-color" content="#0f2a44">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%23229ed9'/%3E%3Cpath d='M8 9h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9l-5 4v-4H8a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2z' fill='white'/%3E%3Cpath d='M10 13h12M10 17h8' stroke='%23229ed9' stroke-width='2' stroke-linecap='round'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&display=swap">
<link rel="stylesheet" href="assets/app.css?v=<?= $e($cssV) ?>">
</head>
<body>
<header class="topbar">
  <div class="topbar-inner">
    <div class="brand">
      <a href="https://home.cittadinodelmondo.com" class="back" title="Torna alla home" aria-label="Torna alla home">←</a>
      <h1>Trascrittore <small class="ver">v<?= $e($VERSION) ?></small></h1>
      <span class="chat-name" id="chat-name"></span>
    </div>
    <form class="search" id="search-form" role="search" autocomplete="off">
      <input type="search" id="q" name="q" placeholder="Cerca nei messaggi e nei vocali…" aria-label="Cerca nei messaggi e nei vocali" spellcheck="false">
    </form>
  </div>
</header>

<div class="layout">
  <aside class="side" id="side" aria-label="Calendario">
    <button class="cal-toggle" id="cal-toggle" type="button" aria-expanded="false">📅 Calendario</button>
    <nav class="cal" id="cal"></nav>
  </aside>
  <main class="content" id="content" tabindex="-1">
    <div class="loading">Caricamento…</div>
  </main>
</div>

<footer class="status" id="status" role="status" aria-live="polite"></footer>

<script src="assets/app.js?v=<?= $e($jsV) ?>"></script>
</body>
</html>
