<?php
declare(strict_types=1);
/**
 * Esporta un giorno o un mese della chat: testo semplice (.txt), Markdown (.md) o Word (.docx).
 *   api/export.php?month=2025-04&format=docx
 *   api/export.php?day=2025-04-05&format=txt
 */
require __DIR__ . '/../lib/app.php';
tr_api_start();

$format = (string) ($_GET['format'] ?? 'txt');
if (!in_array($format, ['txt', 'md', 'docx'], true)) tr_json(['error' => 'Formato non valido'], 400);
$month = (string) ($_GET['month'] ?? '');
$day = (string) ($_GET['day'] ?? '');
if ($month !== '' && tr_valid_month($month)) {
    $where = 'substr(day, 1, 7) = ?';
    $arg = $month;
    $title = tr_month_label($month);
    $slug = $month;
} elseif ($day !== '' && tr_valid_day($day)) {
    $where = 'day = ?';
    $arg = $day;
    $title = tr_day_label($day);
    $slug = $day;
} else {
    tr_json(['error' => 'Indica month=AAAA-MM oppure day=AAAA-MM-GG'], 400);
}
$db = tr_db();
if ($db === null) tr_json(['error' => 'Archivio non ancora pubblicato'], 404);
$meta = tr_meta($db);
$chat = (string) ($meta['chat_title'] ?? 'Chat');

$st = $db->prepare("SELECT day, time, sender, kind, text, transcript, tstatus, duration, fwd, extra, review, marks
                    FROM messages WHERE $where ORDER BY ts, id");
$st->execute([$arg]);

/** Etichetta tra parentesi dopo il nome: (vocale 1:23), (foto), ... */
function tr_kind_label(array $m): string {
    $extra = $m['extra'] ? (json_decode((string) $m['extra'], true) ?: []) : [];
    switch ($m['kind']) {
        case 'voice':      return 'vocale ' . tr_duration($m['duration']);
        case 'video_note': return 'videomessaggio ' . tr_duration($m['duration']);
        case 'audio':      return 'audio' . (!empty($extra['title']) ? ' «' . $extra['title'] . '»' : '');
        case 'photo':      return 'foto';
        case 'video':      return 'video';
        case 'gif':        return 'GIF';
        case 'sticker':    return 'sticker ' . ($extra['emoji'] ?? '');
        case 'document':   return 'file' . (!empty($extra['name']) ? ' «' . $extra['name'] . '»' : '');
        case 'poll':       return 'sondaggio';
        case 'location':   return 'posizione' . (!empty($extra['title']) ? ' «' . $extra['title'] . '»' : '');
        case 'contact':    return 'contatto' . (!empty($extra['name']) ? ' «' . $extra['name'] . '»' : '');
        case 'dice':       return 'dado ' . ($extra['emoji'] ?? '') . ' ' . ($extra['value'] ?? '');
        case 'other':      return 'contenuto';
        default:           return '';
    }
}

/** Trascrizione da esportare: quella corretta da Claude se c'è, con «(?)» dopo i pezzi incerti. */
function tr_transcript(array $m): string {
    $marks = $m['marks'] ? json_decode((string) $m['marks'], true) : null;
    if (!is_array($marks)) return (string) ($m['review'] ?? $m['transcript']);
    $out = '';
    foreach ($marks as $p) {
        if (is_string($p)) { $out .= $p; continue; }
        $out .= (string) ($p['t'] ?? '') . (isset($p['d']) ? ' (?)' : '');
    }
    return $out;
}

/** Testo del messaggio: trascrizione per i vocali, testo/didascalia per il resto. */
function tr_body(array $m): string {
    $parts = [];
    if (in_array($m['kind'], ['voice', 'video_note'], true)) {
        $parts[] = match ($m['tstatus']) {
            'done'    => tr_transcript($m),
            'empty'   => '[nessun parlato riconoscibile]',
            'failed'  => '[trascrizione non riuscita]',
            default   => '[trascrizione in attesa]',
        };
    }
    if ($m['kind'] === 'poll') {
        $e = json_decode((string) $m['extra'], true) ?: [];
        $parts[] = ($e['question'] ?? '') . ' — ' . implode(' / ', $e['options'] ?? []);
    }
    if ((string) $m['text'] !== '') $parts[] = (string) $m['text'];
    return trim(implode("\n", $parts));
}

// Raggruppa per giorno
$days = [];
foreach ($st as $m) $days[$m['day']][] = $m;
// nome del file dal titolo della chat, solo lettere e cifre (es. «Chat di prova» → Chat_di_prova_…)
$ascii = function_exists('iconv') ? (string) @iconv('UTF-8', 'ASCII//TRANSLIT//IGNORE', $chat) : $chat;
$fname = (trim((string) preg_replace('/[^A-Za-z0-9]+/', '_', $ascii), '_') ?: 'Chat') . '_' . $slug;

if ($format === 'docx') {
    tr_send_docx($fname . '.docx', $chat . ' — ' . $title, $days);
}

$md = $format === 'md';
$out = $md ? '# ' . $chat . ' — ' . $title . "\n\n" : mb_strtoupper($chat . ' — ' . $title) . "\n\n";
foreach ($days as $d => $msgs) {
    $out .= $md ? '## ' . ucfirst(tr_day_label($d)) . "\n\n" : '=== ' . ucfirst(tr_day_label($d)) . " ===\n\n";
    foreach ($msgs as $m) {
        $t = substr((string) $m['time'], 0, 5);
        if ($m['kind'] === 'service') {
            $out .= $md ? "*{$t} — {$m['sender']} {$m['text']}*\n\n" : "[{$t}] — {$m['sender']} {$m['text']}\n";
            continue;
        }
        $label = tr_kind_label($m);
        $fwd = $m['fwd'] ? ' [inoltrato da ' . $m['fwd'] . ']' : '';
        $head = $md ? "**{$t} {$m['sender']}**" . ($label ? " _({$label})_" : '') . $fwd
                    : "[{$t}] {$m['sender']}" . ($label ? " ({$label})" : '') . $fwd;
        $body = tr_body($m);
        $out .= $head . ($body !== '' ? ': ' . $body : '') . ($md ? "\n\n" : "\n");
    }
    $out .= "\n";
}
header('Content-Type: ' . ($md ? 'text/markdown' : 'text/plain') . '; charset=utf-8');
header('Content-Disposition: attachment; filename="' . $fname . '.' . $format . '"');
tr_no_cache();
echo $out;
exit;

// ── Word (.docx) minimale, senza librerie: XML WordprocessingML dentro uno ZIP ──────────

function tr_x(string $s): string {
    return htmlspecialchars($s, ENT_XML1 | ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8');
}

function tr_run(string $text, bool $bold = false, bool $italic = false, string $color = ''): string {
    $rpr = ($bold ? '<w:b/>' : '') . ($italic ? '<w:i/>' : '') . ($color ? '<w:color w:val="' . $color . '"/>' : '');
    $lines = explode("\n", $text);
    $xml = '';
    foreach ($lines as $i => $line) {
        if ($i > 0) $xml .= '<w:r><w:br/></w:r>';
        $xml .= '<w:r>' . ($rpr ? "<w:rPr>$rpr</w:rPr>" : '') . '<w:t xml:space="preserve">' . tr_x($line) . '</w:t></w:r>';
    }
    return $xml;
}

function tr_send_docx(string $filename, string $title, array $days): never {
    if (!class_exists('ZipArchive')) tr_json(['error' => 'Esportazione Word non disponibile su questo server'], 500);
    $body = '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>' . tr_run($title) . '</w:p>';
    foreach ($days as $d => $msgs) {
        $body .= '<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr>' . tr_run(ucfirst(tr_day_label($d))) . '</w:p>';
        foreach ($msgs as $m) {
            $t = substr((string) $m['time'], 0, 5);
            if ($m['kind'] === 'service') {
                $body .= '<w:p>' . tr_run("$t — {$m['sender']} {$m['text']}", false, true, '7F7F7F') . '</w:p>';
                continue;
            }
            $label = tr_kind_label($m);
            $p = tr_run("$t ", false, false, '7F7F7F') . tr_run((string) $m['sender'], true);
            if ($label !== '') $p .= tr_run(" ($label)", false, true, '7F7F7F');
            if ($m['fwd']) $p .= tr_run(' [inoltrato da ' . $m['fwd'] . ']', false, true, '7F7F7F');
            $text = tr_body($m);
            if ($text !== '') $p .= tr_run(': ' . $text);
            $body .= '<w:p>' . $p . '</w:p>';
        }
    }
    $ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"';
    $document = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        . "<w:document $ns><w:body>$body"
        . '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        . '<w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="709" w:footer="709" w:gutter="0"/>'
        . '</w:sectPr></w:body></w:document>';
    $styles = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        . "<w:styles $ns>"
        . '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial" w:cs="Arial" w:eastAsia="Arial"/>'
        . '<w:sz w:val="22"/><w:lang w:val="it-IT"/></w:rPr></w:rPrDefault>'
        . '<w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults>'
        . '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>'
        . '<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/>'
        . '<w:pPr><w:spacing w:after="240"/></w:pPr><w:rPr><w:b/><w:sz w:val="40"/></w:rPr></w:style>'
        . '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/>'
        . '<w:pPr><w:keepNext/><w:spacing w:before="360" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr>'
        . '<w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
        . '</w:styles>';
    $types = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        . '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        . '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        . '<Default Extension="xml" ContentType="application/xml"/>'
        . '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        . '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>'
        . '</Types>';
    $rels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        . '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        . '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        . '</Relationships>';
    $docRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        . '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        . '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        . '</Relationships>';

    $tmp = tempnam(sys_get_temp_dir(), 'trdocx');
    $zip = new ZipArchive();
    $zip->open($tmp, ZipArchive::OVERWRITE);
    $zip->addFromString('[Content_Types].xml', $types);
    $zip->addFromString('_rels/.rels', $rels);
    $zip->addFromString('word/_rels/document.xml.rels', $docRels);
    $zip->addFromString('word/document.xml', $document);
    $zip->addFromString('word/styles.xml', $styles);
    $zip->close();
    header('Content-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document');
    header('Content-Disposition: attachment; filename="' . $filename . '"');
    header('Content-Length: ' . filesize($tmp));
    tr_no_cache();
    readfile($tmp);
    @unlink($tmp);
    exit;
}
