<?php
declare(strict_types=1);
// Messaggi di un giorno (ora locale), con anteprima dei messaggi a cui rispondono.
require __DIR__ . '/../lib/app.php';
tr_api_start();

$day = (string) ($_GET['d'] ?? '');
if (!tr_valid_day($day)) tr_json(['error' => 'Data non valida'], 400);
$db = tr_db();
if ($db === null) tr_json(['error' => 'Archivio non ancora pubblicato'], 404);

$st = $db->prepare('SELECT id, time, sender_key, sender, kind, text, transcript, tstatus, duration,
                           reply_to, fwd, edited, extra, review, marks, rv
                    FROM messages WHERE day = ? ORDER BY ts, id');
$st->execute([$day]);
$messages = [];
$replyIds = [];
foreach ($st as $m) {
    $m['id'] = (int) $m['id'];
    $m['sender_key'] = $m['sender_key'] === null ? null : (int) $m['sender_key'];
    $m['duration'] = $m['duration'] === null ? null : (float) $m['duration'];
    $m['reply_to'] = $m['reply_to'] === null ? null : (int) $m['reply_to'];
    $m['edited'] = (bool) $m['edited'];
    $m['extra'] = $m['extra'] ? json_decode((string) $m['extra'], true) : null;
    // revisione con Claude: il testo a pezzi, con le correzioni e i dubbi
    $m['marks'] = $m['marks'] ? json_decode((string) $m['marks'], true) : null;
    $m['rv'] = (bool) $m['rv'];        // riletta da Claude, anche se non ha corretto niente
    if ($m['reply_to']) $replyIds[$m['reply_to']] = true;
    $messages[] = $m;
}

// anteprime delle risposte (anche a messaggi di altri giorni)
$replies = [];
if ($replyIds) {
    $ids = array_keys($replyIds);
    $in = implode(',', array_fill(0, count($ids), '?'));
    $q = $db->prepare("SELECT id, day, sender, sender_key, kind,
                              substr(coalesce(nullif(text, ''), review, transcript, ''), 1, 160) AS snip
                       FROM messages WHERE id IN ($in)");
    $q->execute($ids);
    foreach ($q as $r) {
        $replies[(string) $r['id']] = ['day' => $r['day'], 'sender' => $r['sender'],
            'sender_key' => $r['sender_key'] === null ? null : (int) $r['sender_key'],
            'kind' => $r['kind'], 'snip' => $r['snip']];
    }
}

$stats = $db->prepare('SELECT n, n_voice, voice_secs, n_pending FROM days WHERE day = ?');
$stats->execute([$day]);
$prev = $db->prepare('SELECT max(day) FROM days WHERE day < ?');
$prev->execute([$day]);
$next = $db->prepare('SELECT min(day) FROM days WHERE day > ?');
$next->execute([$day]);

tr_json([
    'day'      => $day,
    'label'    => tr_day_label($day),
    'stats'    => $stats->fetch() ?: null,
    'prev'     => $prev->fetchColumn() ?: null,
    'next'     => $next->fetchColumn() ?: null,
    'messages' => $messages,
    'replies'  => (object) $replies,
]);
