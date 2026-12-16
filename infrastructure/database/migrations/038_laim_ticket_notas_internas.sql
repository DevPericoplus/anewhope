-- ============================================================================
-- Migración 038: notas internas de los tickets de soporte LAIM
-- Tabla: laim_ticket_notas_internas
-- Base de datos: laim_core_db
-- Decisión del usuario (2026-12-16): cualquier técnico que abra un ticket ve
-- qué se le envió al usuario (p. ej. el correo de «Claves y recuperación»),
-- y el usuario **nunca** ve estas notas. Solo las leen y escriben las rutas
-- de operador (/laim/support/tickets/{id}/notes, support_ops + AES desde
-- laim_maintenance). Las rutas del usuario (/laim/tickets*) no las tocan.
-- La nota guarda metadatos y la referencia al correo del buzón
-- soporte@laim.app (gmail_message_id, gmail_thread_id); nunca la autorización
-- ni el cuerpo del correo, que ya están en el buzón.
-- source_ref hace idempotente el reintento de laim_maintenance: la misma
-- referencia en el mismo ticket devuelve la nota que ya existe.
-- Idempotente (CREATE TABLE IF NOT EXISTS).
-- ============================================================================

USE `laim_core_db`;

CREATE TABLE IF NOT EXISTS `laim_ticket_notas_internas` (
  `id` bigint(20) NOT NULL AUTO_INCREMENT,
  `ticket_id` bigint(20) NOT NULL,
  `autor` enum('operador','tecnico') NOT NULL
    COMMENT 'operador = escrita por laim_maintenance al hacer algo; tecnico = escrita a mano',
  `actor_name` varchar(128) NOT NULL COMMENT 'Quién (técnico de soporte); nunca un usuario del portal',
  `tipo` enum('recovery_mail','manual') NOT NULL,
  `texto` varchar(500) NOT NULL,
  `metadatos` text DEFAULT NULL COMMENT 'JSON de metadatos; nunca secretos, autorización ni serie completa',
  `source_ref` varchar(191) DEFAULT NULL COMMENT 'Referencia del origen para reintentos idempotentes',
  `gmail_message_id` varchar(64) DEFAULT NULL,
  `gmail_thread_id` varchar(64) DEFAULT NULL,
  `created_at` timestamp NOT NULL DEFAULT current_timestamp(),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uk_laim_ticket_notas_source` (`ticket_id`, `source_ref`),
  KEY `idx_laim_ticket_notas_ticket` (`ticket_id`, `created_at`),
  CONSTRAINT `laim_ticket_notas_ticket_fk`
    FOREIGN KEY (`ticket_id`) REFERENCES `laim_tickets` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
  COMMENT='LAIM - Notas internas de tickets (solo operador; el usuario nunca las ve)';

GRANT SELECT ON `laim_core_db`.`laim_ticket_notas_internas` TO 'laim_reader'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE ON `laim_core_db`.`laim_ticket_notas_internas` TO 'laim_writer'@'localhost';
GRANT SELECT ON `laim_core_db`.`laim_ticket_notas_internas` TO 'laim_reader'@'%';
GRANT SELECT, INSERT, UPDATE, DELETE ON `laim_core_db`.`laim_ticket_notas_internas` TO 'laim_writer'@'%';

FLUSH PRIVILEGES;
