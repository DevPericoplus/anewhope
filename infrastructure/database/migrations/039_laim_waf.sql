-- ============================================================================
-- Migración 039: WAF nginx + ModSecurity (eventos, lista negra, modo, GeoIP)
-- Base de datos: laim_core_db (una por entorno: silicon, dev, pre)
--
-- Decisiones del usuario (2026-12-22; laim_maintenance
-- internal/docs/WAF_ModSecurity.md § 9):
--   - se detecta SIEMPRE; lo que se bloquea es «bloqueada» y lo detectado y no
--     bloqueado es «sospechosa» (estado/clasificación editables más adelante);
--   - la IP del atacante se guarda EN CLARO en estos eventos (dato personal
--     tratado por interés legítimo: seguridad de la red, RGPD art. 6.1.f y
--     considerando 49; consta en el registro de actividades de tratamiento y
--     en la política de privacidad de laim.app y getmylllm.com);
--   - el valor exacto que usó el ataque SÍ se guarda, cifrado en reposo
--     (AES-256-GCM, clave HKDF-SHA256 del secreto PROPIO del WAF,
--     LAIM_WAF_SECRET, con info «laim-waf-value-v1»; nunca el de soporte):
--     lo cifra el colector antes de enviarlo y solo
--     backend_core lo descifra para la ruta de detalle del operador;
--   - SIN purga automática: las purgas serán selectivas y tras backup;
--   - lista negra de IPs/redes y solicitudes de bloqueo con alta y baja
--     lógicas (nunca DELETE): quién y cuándo;
--   - cada cambio de modo del motor y de nivel de CRS queda escrito: quién,
--     cuándo, modo, entorno, commit y build de Apply_WAF_Rules;
--   - GeoIP con caché por red: las IPs de una red heredan su país.
--
-- Rotación del secreto: valor_clave / uri_clave guardan la huella de la clave
-- que cifró cada valor; backend_core re-cifra por lotes con el secreto nuevo
-- (POST /laim/support/waf/rotation/reencrypt) y nunca toca un valor que no
-- descifra con ninguno de los dos.
-- Solo la escriben backend_core (ingesta del colector nginx_monitor con
-- operation=waf_ingest) y las rutas de operador (support_ops desde
-- laim_maintenance). Idempotente (CREATE TABLE IF NOT EXISTS).
-- ============================================================================

USE `laim_core_db`;

CREATE TABLE IF NOT EXISTS `laim_waf_networks` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `cidr` varchar(49) NOT NULL COMMENT 'Red más específica que devolvió RDAP (o reservada)',
  `ip_version` tinyint(4) NOT NULL,
  `ip_inicio` varbinary(16) NOT NULL COMMENT 'Primera dirección (bytes en orden de red)',
  `ip_fin` varbinary(16) NOT NULL COMMENT 'Última dirección (bytes en orden de red)',
  `pais` char(2) NOT NULL DEFAULT 'ZZ' COMMENT 'ISO 3166-1; ZZ = desconocido o red privada',
  `rir` varchar(16) NOT NULL DEFAULT '',
  `handle` varchar(128) NOT NULL DEFAULT '',
  `nombre` varchar(255) NOT NULL DEFAULT '',
  `fuente` varchar(32) NOT NULL COMMENT 'rdap | reservada',
  `consultado_en` timestamp NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_laim_waf_networks_cidr` (`cidr`),
  KEY `idx_laim_waf_networks_rango` (`ip_version`, `ip_inicio`, `ip_fin`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Caché GeoIP por red (las IPs de la red heredan el país)';

CREATE TABLE IF NOT EXISTS `laim_waf_events` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `entorno` varchar(16) NOT NULL,
  `rid` varchar(64) NOT NULL COMMENT '$request_id de nginx = unique_id de ModSecurity',
  `ts` datetime NOT NULL COMMENT 'UTC',
  `app` varchar(32) NOT NULL,
  `host` varchar(255) NOT NULL DEFAULT '',
  `port` int(11) NOT NULL DEFAULT 0,
  `method` varchar(16) NOT NULL DEFAULT '',
  `path` varchar(512) NOT NULL DEFAULT '' COMMENT 'Sin query',
  `uri_cifrada` text DEFAULT NULL
    COMMENT 'URI completa con la query (parte A del registro de auditoría), cifrada como el valor del ataque',
  `uri_clave` varchar(16) NOT NULL DEFAULT '' COMMENT 'Huella de la clave que cifró uri_cifrada (rotación)',
  `status` smallint(6) NOT NULL DEFAULT 0,
  `accion` enum('bloqueada','sospechosa') NOT NULL,
  `origen` enum('modsecurity','lista_negra') NOT NULL,
  `motor` varchar(16) NOT NULL DEFAULT '' COMMENT 'DetectionOnly | On (waf_state.json)',
  `reglas_sha256` varchar(64) NOT NULL DEFAULT '',
  `ip` varchar(45) NOT NULL COMMENT 'IP del atacante en claro (interés legítimo)',
  `visitor` varchar(64) NOT NULL DEFAULT '' COMMENT 'HMAC con sal del colector',
  `pais` char(2) DEFAULT NULL COMMENT 'NULL = pendiente de GeoIP',
  `red_id` bigint(20) DEFAULT NULL,
  `categoria` varchar(32) NOT NULL DEFAULT 'otros' COMMENT 'Tag OWASP más grave',
  `anomalia` int(11) NOT NULL DEFAULT 0,
  `estado` enum('nuevo','revisado') NOT NULL DEFAULT 'nuevo',
  `clasificacion` varchar(32) DEFAULT NULL COMMENT 'Editable más adelante (p. ej. falso_positivo)',
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_laim_waf_events_rid` (`entorno`, `rid`),
  KEY `idx_laim_waf_events_ts` (`entorno`, `ts`),
  KEY `idx_laim_waf_events_ip` (`entorno`, `ip`),
  KEY `idx_laim_waf_events_accion` (`entorno`, `accion`, `ts`),
  KEY `idx_laim_waf_events_pais` (`pais`),
  CONSTRAINT `laim_waf_events_red_fk`
    FOREIGN KEY (`red_id`) REFERENCES `laim_waf_networks` (`id`) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Transacciones bloqueadas o sospechosas (sin purga automática)';

CREATE TABLE IF NOT EXISTS `laim_waf_event_rules` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `event_id` bigint(20) NOT NULL,
  `rule_id` int(11) NOT NULL,
  `mensaje` varchar(255) NOT NULL DEFAULT '',
  `severidad` varchar(16) NOT NULL DEFAULT '',
  `tags` varchar(512) NOT NULL DEFAULT '' COMMENT 'Separados por comas',
  `fase` tinyint(4) NOT NULL DEFAULT 0,
  `fichero` varchar(128) NOT NULL DEFAULT '' COMMENT 'Solo el nombre del fichero de reglas',
  `variable` varchar(128) NOT NULL DEFAULT '' COMMENT 'Dónde casó (ARGS:q, REQUEST_URI…)',
  `campo_sensible` tinyint(1) NOT NULL DEFAULT 0
    COMMENT '1 si la variable es de credenciales (password, token, cookie…): pregunta abierta § 12',
  `valor_cifrado` text DEFAULT NULL COMMENT 'Sobre AES-256-GCM JSON {v,iv,ct}; nunca en claro',
  `valor_clave` varchar(16) NOT NULL DEFAULT ''
    COMMENT 'Huella de la clave (LAIM_WAF_SECRET) que cifró el valor; vacía = ningún secreto lo descifró',
  `valor_sha256` varchar(64) NOT NULL DEFAULT '',
  `valor_longitud` int(11) NOT NULL DEFAULT 0,
  PRIMARY KEY (`id`),
  KEY `idx_laim_waf_event_rules_event` (`event_id`),
  KEY `idx_laim_waf_event_rules_rule` (`rule_id`),
  CONSTRAINT `laim_waf_event_rules_event_fk`
    FOREIGN KEY (`event_id`) REFERENCES `laim_waf_events` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Reglas de cada evento, con el valor del ataque cifrado';

CREATE TABLE IF NOT EXISTS `laim_waf_blocklist` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `entorno` varchar(16) NOT NULL,
  `cidr` varchar(49) NOT NULL COMMENT 'IP (/32, /128) o red',
  `motivo` varchar(300) NOT NULL,
  `alta_por` varchar(128) NOT NULL,
  `alta_en` timestamp NOT NULL DEFAULT current_timestamp(),
  `activa` tinyint(1) NOT NULL DEFAULT 1,
  `baja_por` varchar(128) DEFAULT NULL,
  `baja_en` timestamp NULL DEFAULT NULL,
  `baja_motivo` varchar(300) DEFAULT NULL,
  `evento_id` bigint(20) DEFAULT NULL,
  `solicitud_id` bigint(20) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_laim_waf_blocklist_activa` (`entorno`, `activa`),
  KEY `idx_laim_waf_blocklist_cidr` (`entorno`, `cidr`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Lista negra de IPs/redes (alta y baja lógicas, nunca DELETE)';

CREATE TABLE IF NOT EXISTS `laim_waf_block_requests` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `entorno` varchar(16) NOT NULL,
  `cidr` varchar(49) NOT NULL,
  `motivo` varchar(300) NOT NULL,
  `solicitado_por` varchar(128) NOT NULL,
  `solicitado_en` timestamp NOT NULL DEFAULT current_timestamp(),
  `estado` enum('pendiente','aprobada','rechazada') NOT NULL DEFAULT 'pendiente',
  `resuelto_por` varchar(128) DEFAULT NULL,
  `resuelto_en` timestamp NULL DEFAULT NULL,
  `resolucion` varchar(300) DEFAULT NULL,
  `evento_id` bigint(20) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_laim_waf_block_requests_estado` (`entorno`, `estado`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Solicitudes de bloqueo (Security level 3)';

CREATE TABLE IF NOT EXISTS `laim_waf_mode_changes` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `entorno` varchar(16) NOT NULL,
  `solicitado_por` varchar(128) NOT NULL,
  `solicitado_en` timestamp NOT NULL DEFAULT current_timestamp(),
  `modo_anterior` varchar(16) NOT NULL,
  `modo_nuevo` varchar(16) NOT NULL,
  `paranoia` tinyint(4) NOT NULL,
  `umbral` int(11) NOT NULL,
  `commit_entornos` varchar(64) NOT NULL DEFAULT '',
  `jenkins_build` int(11) DEFAULT NULL,
  `resultado` enum('solicitado','aplicado','fallido') NOT NULL DEFAULT 'solicitado',
  `detalle` varchar(500) NOT NULL DEFAULT '',
  `resuelto_en` timestamp NULL DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_laim_waf_mode_changes_entorno` (`entorno`, `solicitado_en`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM WAF - Cambios de modo del motor y nivel de CRS (Modsec Rules)';

GRANT SELECT ON `laim_core_db`.`laim_waf_networks` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_networks` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_events` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_events` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_event_rules` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_event_rules` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_blocklist` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_blocklist` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_block_requests` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_block_requests` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_mode_changes` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_mode_changes` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_waf_networks` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_networks` TO 'laim_writer'@'%';
GRANT SELECT ON `laim_core_db`.`laim_waf_events` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_events` TO 'laim_writer'@'%';
GRANT SELECT ON `laim_core_db`.`laim_waf_event_rules` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_event_rules` TO 'laim_writer'@'%';
GRANT SELECT ON `laim_core_db`.`laim_waf_blocklist` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_blocklist` TO 'laim_writer'@'%';
GRANT SELECT ON `laim_core_db`.`laim_waf_block_requests` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_block_requests` TO 'laim_writer'@'%';
GRANT SELECT ON `laim_core_db`.`laim_waf_mode_changes` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE ON `laim_core_db`.`laim_waf_mode_changes` TO 'laim_writer'@'%';

FLUSH PRIVILEGES;
