<?php
declare(strict_types=1);
/**
 * Impostazioni della revisione con Claude, scelte nella pagina «Impostazioni».
 *
 * Stanno in var/settings.json (permessi 600; var/ non esiste per il web). Il Mac le legge via
 * SSH a ogni giro. La chiave API si salva cifrata con la chiave pubblica del Mac, che la manda in
 * var/mac_key.pem: da quel momento la può leggere solo lui, non chi arrivasse ai file del server.
 * Accanto restano le ultime quattro cifre, che la pagina mostra, e un'impronta, che lega alla
 * chiave l'esito della prova scritto dal Mac in var/review_check.json.
 */

const TR_SETTINGS_FILE = __DIR__ . '/../var/settings.json';
const TR_CHECK_FILE = __DIR__ . '/../var/review_check.json';
const TR_MAC_KEY_FILE = __DIR__ . '/../var/mac_key.pem';
// Finché il Mac non ha letto dall'API i modelli dell'account (a ogni prova della chiave), questi.
const TR_REVIEW_MODELS = ['claude-opus-5-6', 'claude-sonnet-5-6', 'claude-haiku-5-5', 'claude-fable-5-2',
                          'claude-opus-5-5', 'claude-sonnet-5-5'];
const TR_MODEL_RE = '/^claude-[a-z0-9][a-z0-9.\\-]{1,62}$/';
const TR_REVIEW_EFFORTS = ['low', 'medium', 'high'];
const TR_DEFAULT_MODEL = 'claude-opus-5-5';
const TR_DEFAULT_EFFORT = 'medium';

function tr_settings_read(): array {
    $raw = @file_get_contents(TR_SETTINGS_FILE);
    $d = $raw === false ? null : json_decode($raw, true);
    return is_array($d) ? $d : [];
}

/** Impronta della chiave, la stessa che calcola il Mac: lega l'esito di una prova alla chiave. */
function tr_key_fp(string $key): string {
    return $key === '' ? '' : substr(hash('sha256', $key), 0, 16);
}

/** Mette nella revisione la chiave API cifrata per il Mac. False se il Mac non ha ancora mandato la sua. */
function tr_key_store(array &$r, string $key): bool {
    $pem = @file_get_contents(TR_MAC_KEY_FILE);
    if ($pem === false || !function_exists('openssl_public_encrypt')) return false;
    if (!@openssl_public_encrypt($key, $sealed, $pem, OPENSSL_PKCS1_OAEP_PADDING)) return false;
    unset($r['api_key']);
    $r['api_key_enc'] = base64_encode($sealed);
    $r['key_end'] = substr($key, -4);
    $r['key_fp'] = tr_key_fp($key);
    return true;
}

/** I modelli dell'account letti dall'API dal Mac: [{id, name, created_at}], dal più nuovo. */
function tr_models(): array {
    $c = json_decode((string) @file_get_contents(TR_CHECK_FILE), true);
    $out = [];
    foreach ((is_array($c) && is_array($c['models'] ?? null)) ? $c['models'] : [] as $m) {
        $id = is_array($m) ? (string) ($m['id'] ?? '') : '';
        if (!preg_match(TR_MODEL_RE, $id)) continue;
        $out[] = ['id' => $id, 'name' => mb_substr((string) ($m['name'] ?? $id), 0, 80),
                  'created_at' => (string) ($m['created_at'] ?? '')];
    }
    return $out;
}

function tr_model_ids(): array {
    $ids = array_column(tr_models(), 'id');
    return $ids ?: TR_REVIEW_MODELS;
}

/** Le impostazioni per il browser: della chiave solo se c'è e le ultime quattro cifre. */
function tr_settings_public(): array {
    $r = tr_settings_read()['review'] ?? [];
    $r = is_array($r) ? $r : [];
    $str = static fn(string $k): string => is_string($r[$k] ?? null) ? $r[$k] : '';
    $clear = $str('api_key');                      // in chiaro: solo se salvata prima della v0.7
    $hasKey = $clear !== '' || $str('api_key_enc') !== '';
    $fp = $clear !== '' ? tr_key_fp($clear) : $str('key_fp');
    $saved = $r['model'] ?? null;
    $model = is_string($saved) && preg_match(TR_MODEL_RE, $saved) ? $saved : TR_DEFAULT_MODEL;
    $check = null;
    $c = json_decode((string) @file_get_contents(TR_CHECK_FILE), true);
    if ($hasKey && $fp !== '' && is_array($c) && hash_equals($fp, (string) ($c['key_fp'] ?? ''))) {
        $check = [
            'ok'         => (bool) ($c['ok'] ?? false),
            'model'      => (string) ($c['model'] ?? ''),
            'model_name' => isset($c['model_name']) ? (string) $c['model_name'] : null,
            'error'      => isset($c['error']) ? mb_substr((string) $c['error'], 0, 300) : null,
            'checked_at' => (string) ($c['checked_at'] ?? ''),
        ];
    }
    return [
        'has_key'    => $hasKey,
        'key_end'    => $clear !== '' ? substr($clear, -4) : $str('key_end'),
        'model'      => $model,
        'effort'     => in_array($r['effort'] ?? null, TR_REVIEW_EFFORTS, true) ? $r['effort'] : TR_DEFAULT_EFFORT,
        'enabled'    => (bool) ($r['enabled'] ?? false),
        'since'      => $str('since'),
        'paused_from' => $str('paused_from'),
        'updated_at' => $str('updated_at'),
        'check'      => $check,
        'models'     => tr_models(),
    ];
}

/**
 * Una modifica alla volta: legge le impostazioni, le passa a $change e le riscrive. $change cambia
 * la parte «review» e torna null, oppure un messaggio d'errore (allora non si scrive niente).
 */
function tr_settings_change(callable $change): ?string {
    $lock = fopen(TR_SETTINGS_FILE . '.lock', 'c');
    if ($lock === false || !flock($lock, LOCK_EX)) return 'Impostazioni non salvate: riprova.';
    try {
        $all = tr_settings_read();
        $r = is_array($all['review'] ?? null) ? $all['review'] : [];
        $err = $change($r);
        if ($err !== null) return $err;
        $all['review'] = $r;
        $json = json_encode($all, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PRETTY_PRINT);
        $tmp = TR_SETTINGS_FILE . '.tmp';
        $old = umask(077);
        $ok = $json !== false && file_put_contents($tmp, $json . "\n") !== false && rename($tmp, TR_SETTINGS_FILE);
        umask($old);
        return $ok ? null : 'Impostazioni non salvate: il server non riesce a scrivere il file.';
    } finally {
        flock($lock, LOCK_UN);
        fclose($lock);
    }
}

/**
 * Cifra una chiave salvata in chiaro prima della v0.7, appena c'è la chiave pubblica del Mac.
 * La chiama il Mac quando la manda, e la pagina quando si apre. True se l'ha cifrata adesso.
 */
function tr_settings_seal(): bool {
    $r = tr_settings_read()['review'] ?? null;
    if (!is_array($r) || !is_string($r['api_key'] ?? null)) return false;
    return tr_settings_change(static function (array &$r): ?string {
        $k = is_string($r['api_key'] ?? null) ? $r['api_key'] : '';
        return $k !== '' && tr_key_store($r, $k) ? null : 'niente da cifrare';
    }) === null;
}

/**
 * Applica le modifiche chieste dalla pagina. Campi: api_key, remove_key, model, effort, enabled,
 * catch_up. Torna un messaggio d'errore per chi legge, oppure null se è andata bene.
 */
function tr_settings_update(array $in): ?string {
    return tr_settings_change(static function (array &$r) use ($in): ?string {
        if (array_key_exists('api_key', $in)) {
            $k = trim((string) $in['api_key']);
            if (str_starts_with($k, 'sk-ant-admin')) {
                return 'Questa è una chiave Admin: serve una chiave API normale (API Keys nella Console).';
            }
            if (!preg_match('/^sk-ant-[A-Za-z0-9_\-]{20,180}$/', $k)) {
                return 'Non sembra una chiave API di Anthropic: comincia con sk-ant- e non ha spazi.';
            }
            if (!tr_key_store($r, $k)) {
                return 'Chiave non salvata: il Mac non ha ancora mandato quello che serve per cifrarla. '
                     . 'Riprova dopo il prossimo giro, entro un\'ora.';
            }
        }
        if (!empty($in['remove_key'])) unset($r['api_key'], $r['api_key_enc'], $r['key_end'], $r['key_fp']);
        if (array_key_exists('model', $in)) {
            if (!is_string($in['model']) || !in_array($in['model'], tr_model_ids(), true)) return 'Modello non disponibile.';
            $r['model'] = $in['model'];
        }
        if (array_key_exists('effort', $in)) {
            if (!in_array($in['effort'], TR_REVIEW_EFFORTS, true)) return 'Valore di effort non valido.';
            $r['effort'] = $in['effort'];
        }
        if (array_key_exists('enabled', $in)) {
            if (!is_bool($in['enabled'])) return 'Valore non valido.';
            if ($in['enabled'] && empty($r['enabled'])) {
                // Quando si accende parte da oggi. I giorni in cui era spenta si rivedono solo se lo si
                // chiede (catch_up), perché si pagano: «paused_from» è da dove riprenderli.
                $today = (new DateTimeImmutable('now', new DateTimeZone('Europe/Rome')))->format('Y-m-d');
                $since = is_string($r['since'] ?? null) ? $r['since'] : '';
                if ($since !== '' && $since < $today && empty($r['paused_from'])) $r['paused_from'] = $since;
                $r['since'] = $today;
            }
            $r['enabled'] = $in['enabled'];
        }
        if (array_key_exists('catch_up', $in)) {
            if (!is_bool($in['catch_up'])) return 'Valore non valido.';
            if ($in['catch_up'] && is_string($r['paused_from'] ?? null)) $r['since'] = $r['paused_from'];
            unset($r['paused_from']);
        }
        $r['updated_at'] = date(DATE_ATOM);
        return null;
    });
}
