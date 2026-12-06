<?php
declare(strict_types=1);
// Ricerca full-text (SQLite FTS5) nei testi e nelle trascrizioni dei vocali,
// con filtri per tipo (k), persone (w), periodo (from, to) e ordine (o).
require __DIR__ . '/../lib/app.php';
tr_api_start();

const PER_PAGE = 40;

/**
 * Costruisce un'espressione FTS5 sicura: le "frasi tra virgolette" restano frasi, le altre
 * parole diventano prefissi (vocal → vocale, vocali). Tutte le parti devono comparire.
 */
function tr_fts_query(string $q): string {
    preg_match_all('/"([^"]+)"|(\S+)/u', $q, $m, PREG_SET_ORDER);
    $parts = [];
    foreach ($m as $t) {
        if (($t[1] ?? '') !== '') {
            $phrase = trim((string) preg_replace('/[^\p{L}\p{N}]+/u', ' ', $t[1]));
            if ($phrase !== '') $parts[] = '"' . $phrase . '"';
            continue;
        }
        $words = preg_split('/[^\p{L}\p{N}]+/u', (string) ($t[2] ?? ''), -1, PREG_SPLIT_NO_EMPTY) ?: [];
        foreach ($words as $w) {
            $parts[] = '"' . $w . '"' . (mb_strlen($w) >= 3 ? '*' : '');
        }
    }
    return implode(' ', $parts);
}

$q = trim((string) ($_GET['q'] ?? ''));
$page = max(0, (int) ($_GET['page'] ?? 0));
$kind = (string) ($_GET['k'] ?? 'all');                 // all | text | voice
$order = (($_GET['o'] ?? '') === 'asc') ? 'ASC' : 'DESC';
$from = (string) ($_GET['from'] ?? '');
$to = (string) ($_GET['to'] ?? '');
$who = (string) ($_GET['w'] ?? '');                       // chiavi dei mittenti, es. "0,2"

$none = ['q' => $q, 'total' => 0, 'page' => 0, 'per_page' => PER_PAGE, 'more' => false,
         'by_sender' => (object) [], 'results' => []];
if (mb_strlen($q) < 2) tr_json($none);
$match = tr_fts_query($q);
if ($match === '') tr_json($none);
$db = tr_db();
if ($db === null) tr_json($none);

$where = ['fts MATCH ?'];
$params = [$match];
if ($kind === 'voice') $where[] = "m.kind IN ('voice', 'video_note')";
elseif ($kind === 'text') $where[] = "m.kind NOT IN ('voice', 'video_note')";
if ($from !== '' && tr_valid_day($from)) { $where[] = 'm.day >= ?'; $params[] = $from; }
if ($to !== '' && tr_valid_day($to)) { $where[] = 'm.day <= ?'; $params[] = $to; }

// Risultati per persona con gli altri filtri ma senza quello sulle persone: sono i numeri
// accanto alle caselle dei filtri.
$bs = $db->prepare('SELECT m.sender_key AS k, count(*) AS n FROM fts JOIN messages m ON m.id = fts.rowid
                    WHERE ' . implode(' AND ', $where) . ' GROUP BY m.sender_key');
$bs->execute($params);
$bySender = [];
foreach ($bs as $r) {
    if ($r['k'] !== null) $bySender[(string) $r['k']] = (int) $r['n'];
}

if ($who !== '' && preg_match('/^\d{1,6}(,\d{1,6}){0,49}$/', $who)) {
    $keys = array_map('intval', explode(',', $who));
    $where[] = 'm.sender_key IN (' . implode(',', array_fill(0, count($keys), '?')) . ')';
    array_push($params, ...$keys);
}
$cond = implode(' AND ', $where);

$tot = $db->prepare("SELECT count(*) FROM fts JOIN messages m ON m.id = fts.rowid WHERE $cond");
$tot->execute($params);
$total = (int) $tot->fetchColumn();

// snippet() marca le parole trovate con due caratteri dell'area privata Unicode:
// si sostituiscono con <mark> DOPO l'escape dell'HTML. Colonna -1: il pezzo viene dalla colonna
// dove c'è la parola (di solito il testo corretto; la trascrizione di Whisper se solo lì).
$st = $db->prepare("SELECT m.id, m.day, m.time, m.sender, m.sender_key, m.kind, m.duration, m.rv,
                           snippet(fts, -1, char(57344), char(57345), '…', 28) AS snip
                    FROM fts JOIN messages m ON m.id = fts.rowid
                    WHERE $cond ORDER BY m.ts $order, m.id $order LIMIT ? OFFSET ?");
$i = 1;
foreach ($params as $p) $st->bindValue($i++, $p, is_int($p) ? PDO::PARAM_INT : PDO::PARAM_STR);
$st->bindValue($i++, PER_PAGE, PDO::PARAM_INT);
$st->bindValue($i, $page * PER_PAGE, PDO::PARAM_INT);
$st->execute();
$results = [];
foreach ($st as $r) {
    $html = htmlspecialchars((string) $r['snip'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
    $html = str_replace(["\u{E000}", "\u{E001}"], ['<mark>', '</mark>'], $html);
    $results[] = ['id' => (int) $r['id'], 'day' => $r['day'], 'time' => $r['time'], 'sender' => $r['sender'],
                  'sender_key' => $r['sender_key'] === null ? null : (int) $r['sender_key'],
                  'kind' => $r['kind'], 'duration' => $r['duration'] === null ? null : (float) $r['duration'],
                  'rv' => (bool) $r['rv'], 'html' => $html];
}
tr_json(['q' => $q, 'total' => $total, 'page' => $page, 'per_page' => PER_PAGE,
         'more' => ($page + 1) * PER_PAGE < $total, 'by_sender' => (object) $bySender, 'results' => $results]);
