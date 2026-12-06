<?php
declare(strict_types=1);
// Ricerca full-text (SQLite FTS5) nei testi e nelle trascrizioni dei vocali.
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
if (mb_strlen($q) < 2) tr_json(['q' => $q, 'total' => 0, 'results' => []]);
$match = tr_fts_query($q);
if ($match === '') tr_json(['q' => $q, 'total' => 0, 'results' => []]);
$db = tr_db();
if ($db === null) tr_json(['q' => $q, 'total' => 0, 'results' => []]);

$tot = $db->prepare('SELECT count(*) FROM fts WHERE fts MATCH ?');
$tot->execute([$match]);
$total = (int) $tot->fetchColumn();

// snippet() marca le parole trovate con due caratteri dell'area privata Unicode:
// si sostituiscono con <mark> DOPO l'escape dell'HTML.
$st = $db->prepare("SELECT m.id, m.day, m.time, m.sender, m.sender_key, m.kind,
                           snippet(fts, 0, char(57344), char(57345), '…', 28) AS snip
                    FROM fts JOIN messages m ON m.id = fts.rowid
                    WHERE fts MATCH ? ORDER BY m.ts DESC LIMIT ? OFFSET ?");
$st->bindValue(1, $match);
$st->bindValue(2, PER_PAGE, PDO::PARAM_INT);
$st->bindValue(3, $page * PER_PAGE, PDO::PARAM_INT);
$st->execute();
$results = [];
foreach ($st as $r) {
    $html = htmlspecialchars((string) $r['snip'], ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
    $html = str_replace(["\u{E000}", "\u{E001}"], ['<mark>', '</mark>'], $html);
    $results[] = ['id' => (int) $r['id'], 'day' => $r['day'], 'time' => $r['time'], 'sender' => $r['sender'],
                  'sender_key' => $r['sender_key'] === null ? null : (int) $r['sender_key'],
                  'kind' => $r['kind'], 'html' => $html];
}
tr_json(['q' => $q, 'total' => $total, 'page' => $page, 'per_page' => PER_PAGE,
         'more' => ($page + 1) * PER_PAGE < $total, 'results' => $results]);
