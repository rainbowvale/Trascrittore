<?php
declare(strict_types=1);
// Calendario: mesi e giorni con messaggi, mittenti e stato dell'archivio.
require __DIR__ . '/../lib/app.php';
tr_api_start();

$db = tr_db();
if ($db === null) tr_json(['empty' => true, 'meta' => null, 'senders' => [], 'months' => []]);

$months = [];
foreach ($db->query('SELECT day, n, n_voice, voice_secs, n_pending FROM days ORDER BY day') as $d) {
    $ym = substr($d['day'], 0, 7);
    if (!isset($months[$ym])) {
        $months[$ym] = ['ym' => $ym, 'label' => tr_month_label($ym), 'n' => 0, 'n_voice' => 0,
                        'voice_secs' => 0.0, 'n_pending' => 0, 'days' => []];
    }
    $months[$ym]['n'] += (int) $d['n'];
    $months[$ym]['n_voice'] += (int) $d['n_voice'];
    $months[$ym]['voice_secs'] += (float) $d['voice_secs'];
    $months[$ym]['n_pending'] += (int) $d['n_pending'];
    $months[$ym]['days'][] = ['day' => $d['day'], 'n' => (int) $d['n'], 'v' => (int) $d['n_voice'],
                              'p' => (int) $d['n_pending']];
}

$senders = $db->query('SELECT key, name, n FROM senders ORDER BY key')->fetchAll();
$meta = tr_meta($db);
unset($meta['timezone']);
tr_json(['empty' => false, 'meta' => $meta, 'senders' => $senders, 'months' => array_values($months)]);
