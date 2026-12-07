-- ============================================================================
-- Migración 036: baja lógica de cuentas de laimweb (laim_qa D00871559da39)
-- Dar de baja = laim_users.active = 0. Nunca se borra ni se anonimiza nada:
-- la fila, su contacto, tickets, foro y logs se conservan. Estas columnas
-- dicen cuándo y quién la dio de baja («self» o el usuario administrador).
-- laim_auth_logs gana el evento account_deactivated. Idempotente.
-- ============================================================================

USE `laim_core_db`;

SET @add_deactivation := (
  SELECT IF(
    EXISTS(
      SELECT 1 FROM information_schema.COLUMNS
      WHERE TABLE_SCHEMA = 'laim_core_db'
        AND TABLE_NAME = 'laim_users'
        AND COLUMN_NAME = 'deactivated_at'
    ),
    'SELECT 1',
    'ALTER TABLE `laim_users`
       ADD COLUMN `deactivated_at` DATETIME NULL
         COMMENT ''Baja lógica: cuándo pasó active a 0'' AFTER `blocked`,
       ADD COLUMN `deactivated_by` VARCHAR(255) NULL
         COMMENT ''self o user_name del administrador'' AFTER `deactivated_at`'
  )
);
PREPARE laim_add_deactivation FROM @add_deactivation;
EXECUTE laim_add_deactivation;
DEALLOCATE PREPARE laim_add_deactivation;

-- MODIFY con la lista completa: repetirlo no cambia nada.
ALTER TABLE `laim_auth_logs`
  MODIFY COLUMN `event` enum('login_success','login_failed','logout','password_change','otp_verification','token_refresh','permission_denied','login_attempt','login_blocked','otp_request','account_deactivated') NOT NULL;
