<?php
declare(strict_types=1);
/**
 * Funzioni comuni: apertura dell'archivio (SQLite in sola lettura), risposte JSON,
 * date in italiano, redirect al sottodominio.
 */
require_once __DIR__ . '/auth.php';

const TR_DB_FILE = __DIR__ . '/../var/archivio.sqlite';
const TR_SUBDOMAIN = 'trascrittore.cittadinodelmondo.com';

/** Pagine private: mai in cache (né nel browser né nella CDN di Hostinger). */
function tr_no_cache(): void {
    header('Cache-Control: no-store, private, max-age=0');
    header('Pragma: no-cache');
}

function tr_db(): ?PDO {
    static $db = false;
    if ($db !== false) return $db;
    if (!is_file(TR_DB_FILE)) return $db = null;
    // PHP 8.4+ ha le costanti in Pdo\Sqlite (quelle su PDO sono deprecate); il server usa 8.3.
    $hasNew = class_exists('Pdo\Sqlite');
    $attr = $hasNew ? constant('Pdo\Sqlite::ATTR_OPEN_FLAGS') : constant('PDO::SQLITE_ATTR_OPEN_FLAGS');
    $ro   = $hasNew ? constant('Pdo\Sqlite::OPEN_READONLY')   : constant('PDO::SQLITE_OPEN_READONLY');
    $db = new PDO('sqlite:' . TR_DB_FILE, null, null, [
        PDO::ATTR_ERRMODE            => PDO::ERRMODE_EXCEPTION,
        PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        $attr                        => $ro,
    ]);
    $db->exec('PRAGMA query_only = 1');
    return $db;
}

function tr_json(array $data, int $code = 200): never {
    http_response_code($code);
    header('Content-Type: application/json; charset=utf-8');
    tr_no_cache();
    echo json_encode($data, JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
    exit;
}

/** Ogni endpoint API: autenticazione + errori sempre in JSON (mai pagine HTML di errore). */
function tr_api_start(): void {
    auth_check_api();
    set_exception_handler(static function (Throwable $e): void {
        error_log('[trascrittore] ' . $e->getMessage() . ' @ ' . $e->getFile() . ':' . $e->getLine());
        tr_json(['error' => 'Errore interno del server'], 500);
    });
}

/**
 * Le richieste che cambiano qualcosa arrivano solo dalla web-app stessa: JSON (un altro sito non
 * può mandarlo senza un permesso CORS che qui non c'è) e, se il browser li indica, stessa origine.
 */
function tr_require_same_origin(): void {
    $type = strtolower((string) ($_SERVER['CONTENT_TYPE'] ?? ''));
    $site = strtolower((string) ($_SERVER['HTTP_SEC_FETCH_SITE'] ?? ''));
    $origin = (string) ($_SERVER['HTTP_ORIGIN'] ?? '');
    $host = strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''));
    $from = '';
    if ($origin !== '') {
        $port = parse_url($origin, PHP_URL_PORT);
        $from = strtolower((string) parse_url($origin, PHP_URL_HOST)) . ($port ? ':' . $port : '');
    }
    if (!str_starts_with($type, 'application/json') || ($site !== '' && $site !== 'same-origin')
        || ($origin !== '' && $from !== $host)) {
        tr_json(['error' => 'Richiesta non consentita'], 403);
    }
}

function tr_meta(PDO $db): array {
    $m = [];
    foreach ($db->query('SELECT k, v FROM meta') as $r) $m[$r['k']] = $r['v'];
    $m['totals'] = isset($m['totals']) ? (json_decode((string) $m['totals'], true) ?: []) : [];
    $m['review'] = isset($m['review']) ? (json_decode((string) $m['review'], true) ?: null) : null;
    return $m;
}

function tr_valid_day(string $d): bool {
    if (!preg_match('/^(\d{4})-(\d{2})-(\d{2})$/', $d, $m)) return false;
    return checkdate((int) $m[2], (int) $m[3], (int) $m[1]);
}

function tr_valid_month(string $ym): bool {
    return (bool) preg_match('/^\d{4}-(0[1-9]|1[0-2])$/', $ym);
}

const TR_MESI = ['', 'gennaio', 'febbraio', 'marzo', 'aprile', 'maggio', 'giugno', 'luglio',
                 'agosto', 'settembre', 'ottobre', 'novembre', 'dicembre'];
const TR_GIORNI = ['domenica', 'lunedì', 'martedì', 'mercoledì', 'giovedì', 'venerdì', 'sabato'];

/** "sabato 5 aprile 2025" */
function tr_day_label(string $day): string {
    $t = strtotime($day . ' 12:00:00 UTC');
    return TR_GIORNI[(int) gmdate('w', $t)] . ' ' . (int) gmdate('j', $t) . ' '
         . TR_MESI[(int) gmdate('n', $t)] . ' ' . gmdate('Y', $t);
}

/** "aprile 2025" */
function tr_month_label(string $ym): string {
    return TR_MESI[(int) substr($ym, 5, 2)] . ' ' . substr($ym, 0, 4);
}

function tr_duration(?float $secs): string {
    $s = (int) round((float) $secs);
    $h = intdiv($s, 3600);
    $m = intdiv($s % 3600, 60);
    $s = $s % 60;
    return $h ? sprintf('%d:%02d:%02d', $h, $m, $s) : sprintf('%d:%02d', $m, $s);
}

/**
 * Finché il sottodominio non esiste l'app risponde anche dal percorso del dominio principale
 * (cittadinodelmondo.com/trascrittore_app/). Appena trascrittore.cittadinodelmondo.com risponde
 * in HTTPS, chi arriva dal vecchio percorso viene portato lì. Esito in cache per non rallentare.
 */
function tr_redirect_to_subdomain(): void {
    $host = strtolower((string) ($_SERVER['HTTP_HOST'] ?? ''));
    if ($host === TR_SUBDOMAIN || !preg_match('/^(www\.)?cittadinodelmondo\.com$/', $host)) return;
    $cache = __DIR__ . '/../var/subdomain_check.json';
    $c = is_file($cache) ? json_decode((string) @file_get_contents($cache), true) : null;
    $fresh = is_array($c) && isset($c['ok'], $c['at']) && (time() - (int) $c['at']) < ($c['ok'] ? 86400 : 600);
    if (!$fresh) {
        $ok = false;
        if (function_exists('curl_init')) {
            $ch = curl_init('https://' . TR_SUBDOMAIN . '/');
            curl_setopt_array($ch, [CURLOPT_NOBODY => true, CURLOPT_RETURNTRANSFER => true,
                CURLOPT_FOLLOWLOCATION => false, CURLOPT_CONNECTTIMEOUT => 3, CURLOPT_TIMEOUT => 4]);
            curl_exec($ch);
            $code = (int) curl_getinfo($ch, CURLINFO_HTTP_CODE);
            // 302 = redirect al login SSO: risponde la nostra app (non una pagina di parcheggio)
            $loc = (string) curl_getinfo($ch, CURLINFO_REDIRECT_URL);
            $ok = $code === 302 && str_starts_with($loc, 'https://home.cittadinodelmondo.com/');
        }
        $c = ['ok' => $ok, 'at' => time()];
        @file_put_contents($cache, json_encode($c), LOCK_EX);
    }
    if (!empty($c['ok'])) {
        header('Cache-Control: no-store, private');
        header('Location: https://' . TR_SUBDOMAIN . '/', true, 302);
        exit;
    }
}
