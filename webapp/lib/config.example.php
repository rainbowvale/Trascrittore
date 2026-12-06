<?php
// Copia in lib/config.php (NON versionato). Sul server lo genera deploy_webapp.sh
// copiando token_secret e cookie_name da home_app/config.php.
return [
    'auth' => [
        'enabled'      => true,
        'token_secret' => '',          // IDENTICO a quello di home_app: altrimenti nessuno entra
        'cookie_name'  => 'cdm_auth',
    ],
];
