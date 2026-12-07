-- ============================================================================
-- Migración 037: referencias del foro con el id exacto de su padre
-- La 017 sembró la categoría «general» y sus subcategorías «presentaciones» y
-- «debate» con categoria_id «general»; la categoría pasó después a «General» y
-- las hijas siguieron con «general». La colación utf8mb4_unicode_ci no
-- distingue mayúsculas, así que la base de datos y el foro las cuentan bien,
-- pero cualquier comparación exacta (Python, JSON, caché) las separa: laim_qa
-- vio «General muestra 41 hilos y suma 32» en pre (2026-12-07).
-- Regla (usuario, 2026-12-07, todos los entornos): cada referencia guarda el
-- id tal y como está escrito en su tabla padre. Idempotente: solo cambia las
-- filas cuyo valor difiere del padre únicamente en mayúsculas/minúsculas.
-- ============================================================================

USE `laim_core_db`;

UPDATE `laim_forum_subcategories` s
  JOIN `laim_forum_categories` c ON s.`categoria_id` = c.`id`
   SET s.`categoria_id` = c.`id`
 WHERE BINARY s.`categoria_id` <> BINARY c.`id`;

UPDATE `laim_forum_threads` t
  JOIN `laim_forum_subcategories` s ON t.`subcategory_id` = s.`id`
   SET t.`subcategory_id` = s.`id`
 WHERE BINARY t.`subcategory_id` <> BINARY s.`id`;

UPDATE `laim_forum_moderators` m
  JOIN `laim_forum_subcategories` s ON m.`subcategory_id` = s.`id`
   SET m.`subcategory_id` = s.`id`
 WHERE BINARY m.`subcategory_id` <> BINARY s.`id`;

UPDATE `laim_forum_bans` b
  JOIN `laim_forum_subcategories` s ON b.`subcategory_id` = s.`id`
   SET b.`subcategory_id` = s.`id`
 WHERE BINARY b.`subcategory_id` <> BINARY s.`id`;

UPDATE `laim_forum_infractions` i
  JOIN `laim_forum_subcategories` s ON i.`subcategory_id` = s.`id`
   SET i.`subcategory_id` = s.`id`
 WHERE BINARY i.`subcategory_id` <> BINARY s.`id`;

UPDATE `laim_forum_moderation_logs` l
  JOIN `laim_forum_subcategories` s ON l.`subcategory_id` = s.`id`
   SET l.`subcategory_id` = s.`id`
 WHERE BINARY l.`subcategory_id` <> BINARY s.`id`;

UPDATE `laim_forum_notifications` n
  JOIN `laim_forum_categories` c ON n.`category_id` = c.`id`
   SET n.`category_id` = c.`id`
 WHERE BINARY n.`category_id` <> BINARY c.`id`;

UPDATE `laim_forum_notifications` n
  JOIN `laim_forum_subcategories` s ON n.`subcategory_id` = s.`id`
   SET n.`subcategory_id` = s.`id`
 WHERE BINARY n.`subcategory_id` <> BINARY s.`id`;
