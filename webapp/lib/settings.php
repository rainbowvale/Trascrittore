<?php
declare(strict_types=1);
/**
 * Impostazioni della revisione con Claude, scelte nella pagina «Impostazioni».
 *
 * Stanno in var/settings.json (permessi 600; var/ non esiste per il web). Il Mac le legge via
 * SSH a ogni giro. La chiave API non torna mai al browser, che ne vede solo le ultime quattro
 * cifre. Dopo averla provata il Mac scrive l'esito in var/review_check.json.
 */

const TR_SETTINGS_FILE = __DIR__ . '/../var/settings.json';
const TR_CHECK_FILE = __DIR__ . '/../var/review_check.json';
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

/** Le impostazioni per il browser: della chiave solo se c'è e le ultime quattro cifre. */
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

function tr_settings_public(): array {
    $r = tr_settings_read()['review'] ?? [];
    $r = is_array($r) ? $r : [];
    $key = is_string($r['api_key'] ?? null) ? $r['api_key'] : '';
    $saved = $r['model'] ?? null;
    $model = is_string($saved) && preg_match(TR_MODEL_RE, $saved) ? $saved : TR_DEFAULT_MODEL;
    $check = null;
    $c = json_decode((string) @file_get_contents(TR_CHECK_FILE), true);
    if ($key !== '' && is_array($c) && hash_equals(tr_key_fp($key), (string) ($c['key_fp'] ?? ''))) {
        $check = [
            'ok'         => (bool) ($c['ok'] ?? false),
            'model'      => (string) ($c['model'] ?? ''),
            'model_name' => isset($c['model_name']) ? (string) $c['model_name'] : null,
            'error'      => isset($c['error']) ? mb_substr((string) $c['error'], 0, 300) : null,
            'checked_at' => (string) ($c['checked_at'] ?? ''),
        ];
    }
    return [
        'has_key'    => $key !== '',
        'key_end'    => strlen($key) > 12 ? substr($key, -4) : '',
        'model'      => $model,
        'effort'     => in_array($r['effort'] ?? null, TR_REVIEW_EFFORTS, true) ? $r['effort'] : TR_DEFAULT_EFFORT,
        'enabled'    => (bool) ($r['enabled'] ?? false),
        'since'      => is_string($r['since'] ?? null) ? $r['since'] : '',
        'updated_at' => is_string($r['updated_at'] ?? null) ? $r['updated_at'] : '',
        'check'      => $check,
        'models'     => tr_models(),
    ];
}

/**
 * Applica le modifiche chieste dalla pagina. Campi: api_key, remove_key, model, effort, enabled.
 * Torna un messaggio d'errore per chi legge, oppure null se è andata bene.
 */
function tr_settings_update(array $in): ?string {
    $lock = fopen(TR_SETTINGS_FILE . '.lock', 'c');
    if ($lock === false || !flock($lock, LOCK_EX)) return 'Impostazioni non salvate: riprova.';
    try {
        $all = tr_settings_read();
        $r = is_array($all['review'] ?? null) ? $all['review'] : [];
        if (array_key_exists('api_key', $in)) {
            $k = trim((string) $in['api_key']);
            if (str_starts_with($k, 'sk-ant-admin')) {
                return 'Questa è una chiave Admin: serve una chiave API normale (API Keys nella Console).';
            }
            if (!preg_match('/^sk-ant-[A-Za-z0-9_\-]{20,250}$/', $k)) {
                return 'Non sembra una chiave API di Anthropic: comincia con sk-ant- e non ha spazi.';
            }
            $r['api_key'] = $k;
        }
        if (!empty($in['remove_key'])) unset($r['api_key']);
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
            // la prima volta che si accende parte da oggi: i giorni prima si rivedono a parte
            if ($in['enabled'] && empty($r['since'])) {
                $r['since'] = (new DateTimeImmutable('now', new DateTimeZone('Europe/Rome')))->format('Y-m-d');
            }
            $r['enabled'] = $in['enabled'];
        }
        $r['updated_at'] = date(DATE_ATOM);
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
