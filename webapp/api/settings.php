<?php
declare(strict_types=1);
// Impostazioni della revisione con Claude: GET le legge (la chiave mai), POST le cambia.
require __DIR__ . '/../lib/app.php';
require __DIR__ . '/../lib/settings.php';
tr_api_start();
tr_settings_seal();

function tr_settings_reply(): never {
    $db = tr_db();
    $meta = $db === null ? [] : tr_meta($db);
    tr_json(['review' => tr_settings_public(), 'stats' => $meta['review'] ?? null,
             'review_error' => $meta['review_error'] ?? null]);
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
if ($method === 'GET') tr_settings_reply();
if ($method !== 'POST') tr_json(['error' => 'Metodo non consentito'], 405);
tr_require_same_origin();
$in = json_decode((string) file_get_contents('php://input', false, null, 0, 8192), true);
if (!is_array($in)) tr_json(['error' => 'Richiesta non valida'], 400);
$err = tr_settings_update($in);
if ($err !== null) tr_json(['error' => $err], 400);
tr_settings_reply();
