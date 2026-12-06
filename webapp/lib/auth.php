<?php
/**
 * Trascrittore — "relying party" del SSO cittadinodelmondo.com (stesso schema di Video Grabber).
 * Verifica il cookie `cdm_auth` emesso da home (firma HMAC con token_secret + scadenza).
 * Se manca o non è valido: redirect al login centralizzato su home (?next=URL),
 * oppure 401 JSON per gli endpoint /api/.
 * Qui c'è solo `token_secret` (in lib/config.php, copiato da home_app dal deploy).
 */

function auth_cfg(): array {
    static $c = null;
    if ($c !== null) return $c;
    $f = __DIR__ . '/config.php';
    // Fail-closed: senza config.php l'app NON si apre (token_secret vuoto → ogni cookie fallisce).
    $c = is_file($f) ? (require $f) : ['auth' => ['enabled' => true, 'token_secret' => '']];
    return $c;
}

function auth_enabled(): bool {
    return !empty(auth_cfg()['auth']['enabled']);
}

function cdm_token_verify(string $tok, string $secret): bool {
    if ($tok === '' || $secret === '' || strpos($tok, '.') === false) return false;
    [$payload, $sig] = explode('.', $tok, 2);
    if (!hash_equals(hash_hmac('sha256', $payload, $secret), $sig)) return false;
    $raw = base64_decode($payload, true);
    if ($raw === false) return false;
    $p = explode('|', $raw);
    if (count($p) !== 3) return false;
    return ctype_digit((string) $p[2]) && time() <= (int) $p[2];
}

function cdm_auth_ok(): bool {
    if (!auth_enabled()) return true;
    $a = auth_cfg()['auth'];
    return cdm_token_verify($_COOKIE[$a['cookie_name'] ?? 'cdm_auth'] ?? '', $a['token_secret'] ?? '');
}

function cdm_login_url(): string {
    $host = $_SERVER['HTTP_HOST'] ?? 'trascrittore.cittadinodelmondo.com';
    $next = 'https://' . $host . ($_SERVER['REQUEST_URI'] ?? '/');
    return 'https://home.cittadinodelmondo.com/?next=' . rawurlencode($next);
}

function auth_check(): void {
    if (cdm_auth_ok()) return;
    header('Cache-Control: no-store, private');
    header('Location: ' . cdm_login_url(), true, 302);
    exit;
}

/** Per gli endpoint JSON: solo 401, mai redirect HTML. L'unica scrittura è api/settings.php (POST). */
function auth_check_api(): void {
    if (cdm_auth_ok()) return;
    http_response_code(401);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store, private');
    echo json_encode(['error' => 'unauthorized']);
    exit;
}
