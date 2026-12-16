# Changelog

## [Sin liberar]

### Añadido

- **Notas internas de los tickets de soporte** (usuario, 2026-12-16). Migración
  `038_laim_ticket_notas_internas.sql` y rutas solo de operador
  `GET/POST /api/support/tickets/{id}/notes` (support_ops + AES, 9 → 7 → 8 → 3). laim_maintenance
  anota en el ticket qué se envió al usuario desde «Claves y recuperación» (metadatos y la
  referencia al mensaje del buzón soporte@laim.app, nunca la autorización ni el cuerpo) y el
  técnico puede añadir una nota a mano. El usuario nunca las ve: ni el listado, ni el detalle, ni
  los avisos. Hace falta aplicar la 038 antes del Update. Suben `version_laimweb`,
  `version_middleware`, `version_broker` y `version_backend_core` en el próximo Preparar.

- **backend_core: manifiesto de actualización firmado y firma del número de serie** (LAIM
  pkg218, contrato C5 y C16, 2026-12-13).
  - `/check_last_version`: si laim_maintenance publicó
    `<edición>/patches/manifest/<versión>.json` y su `.sig` (fmanagement
    `POST /product/manifest/upload`) para la versión que se ofrece, la respuesta añade
    `update_manifest` (el texto exacto) y `update_manifest_sig`. El HMAC y `signed_payload` no
    cambian. Sin manifiesto, o si no se puede leer o describe otra versión, la respuesta es la
    de siempre y se anota en el log. Solo el núcleo (no un plugin).
  - Registro: al quedar registrada una instalación (alta manual o Reconocer), backend_core
    firma con Ed25519 `laim-serial-v1|<serial>|<master_key_id o vacío>|<registered_at>` con
    `LAIM_SERIAL_SIGNING_ED25519_KEY` (vault `laim_serial_signing_ed25519_key`) y devuelve
    `serial_signature`, `serial_signature_key_id` y `registered_at`; LAIM los recibe en el ACK.
    Sin la variable, el registro sigue como hoy y se anota en el log.
  - Middleware y broker no cambian: reenvían el JSON tal cual (pruebas de paso).
  Sube `version_backend_core` en el próximo Preparar.

### Corregido

- **dev: el alta de laimweb vuelve a pasar la verificación anti-bot** (laim_qa LAIMWEB User
  access paso 3, 2026-12-08). Las páginas de laimweb de dev pasaron a `laimweb.house.loc`
  (nginx redirige `laim.house.loc`) y `laim_cap_api_endpoint` seguía en `laim.house.loc`: el
  navegador bloqueaba el `POST /redeem` de Cap por CORS. El endpoint va ahora en el mismo host
  que `laimweb_api_url`, y `test_cap_endpoint_same_origin.py` lo exige en silicon, dev y pre.
  Solo configuración: se aplica con el siguiente Update_laimweb de dev, sin subir pines.

- **laimweb 0.13.2: el foro vuelve a cargar y Configuración no bloquea el proceso** (silicon
  2026-12-07, laim_qa LAIMWEB User access paso 20 y Configuration paso 3). En un evento en
  segundo plano Reflex pasa un `StateProxy`: `_run_detached` llamaba a
  `type(self)._run_detached_sync` y fallaba con `AttributeError`, así que el catálogo del
  foro, el avatar, los avisos, Configuración › Foro y el sondeo no cargaban nunca (los tests
  llamaban al estado directo). Ahora usa `self._run_detached_sync` y el aviso lleva la traza
  (`test_background_state_proxy.py`, con un `StateProxy` real). Además, las nueve llamadas de
  soporte de Configuración (`support_admin_call`) van por `asyncio.to_thread`: eran HTTP
  síncrono dentro de eventos asíncronos y, con el ping de Socket.IO a 15/30 s, un backend
  lento podía cortar el websocket (`test_config_support_calls_off_loop.py`). Reproducido en
  local con Redis, granian (4 procesos) y Chromium: 0.13.1 deja el foro vacío, 0.12.73 y la
  corrección lo cargan en 0,2 s.

- **Ids del foro con el mismo texto que su padre** (migración 037, usuario
  2026-12-07, todos los entornos). La 017 sembró la categoría `general` y sus
  subcategorías «Presentaciones» y «Debate» con `categoria_id = 'general'`; la
  categoría pasó después a `General` y las hijas no. La colación de MariaDB no
  distingue mayúsculas, así que el foro las contaba bien, pero una comparación
  exacta las separaba (laim_qa: «General muestra 41 hilos y suma 32» en pre).
  La 037 deja cada referencia del foro (subcategorías, hilos, moderadores,
  baneos, infracciones, registro de moderación y notificaciones) con el id tal
  y como está escrito en su tabla padre; solo cambia diferencias de
  mayúsculas y es idempotente. `upsert_subcategory` guarda el id de la
  categoría como está guardado (`_canonical_category_id`). Pines:
  `version_laim_forum` 0.7.24 y `version_backend_core` 0.8.38. En pre las dos
  filas ya se corrigieron a mano el 2026-12-07 (la 037 no cambia nada allí).

### Añadido

- **laimweb: aviso de cookies y reanudación segura de la sesión** (decisión
  del usuario 2026-12-07). En la primera visita a cualquier página sale el
  aviso clásico de cookies en español (ids fijos `#cookie-consent-banner`,
  `#cookie-consent-accept` «Aceptar», `#cookie-consent-reject` «Rechazar»;
  «Cookies» en el pie lo vuelve a abrir). La elección se recuerda 12 meses
  (`laim_cookie_consent`). Solo con «Aceptar», tras el login se emite la
  cookie `__Host-laim_resume` (HttpOnly, Secure, SameSite=Strict, Path=/)
  desde `POST /api/laim-session/resume-cookie` con un nonce de un solo uso
  (60 s); `POST /api/laim-session/resume-cookie/clear` la caduca. Si Reflex da
  un token nuevo (estado vacío) tras un corte del websocket, la sesión se
  recupera: id de 256 bits guardado en Redis solo como sha256, ligado al
  User-Agent, TTL = vida de la sesión, validado contra el middleware,
  rotado en cada uso y revocado al cerrar sesión. Rechazar deja la web como
  antes. `AGENTS.md` § 34.10.3. `version_laimweb → 0.13.0`.

- **Baja de cuentas de laimweb, siempre lógica** (laim_qa D00871559da39). Cada
  usuario puede darse de baja desde el panel «Sesión activa» («Darme de baja»,
  pide la contraseña actual) y un administrador puede dar de baja cuentas de
  usuario desde Configuración › General › Usuarios («Dar de baja» en la ficha,
  con confirmación). La baja es `laim_users.active = 0` con `deactivated_at` y
  `deactivated_by`: no se borra ni se anonimiza ningún dato. Revoca sus
  sesiones y enlaces de recuperación; el login con la clave correcta responde
  «Esta cuenta está dada de baja. Si quieres recuperarla, contacta con
  soporte.» (con una errónea, lo de siempre); ni la recuperación de
  contraseña ni el cambio de clave o de estado del operador la reactivan; el
  listado de administración ya no la muestra. Rutas nuevas
  `POST /laim/support/users/{id}/deactivate` (support_ops) y
  `POST /laim/auth/deactivate` (sesión), en backend_core, broker, middleware y
  laimweb. Migración `036_laim_users_deactivation.sql` (columnas y evento
  `account_deactivated` de `laim_auth_logs`). `AGENTS.md` § 34.10.2.
  `versions.yml` (capa compartida → todas las apps Python): backend_core
  0.8.37, broker 0.8.15, middleware 0.8.19, laimweb 0.12.73, frontend 0.8.31,
  backoffice 0.8.14, backend_ia 0.8.7, laim_forum 0.7.23.

### Corregido

- **laimweb: un corte transitorio ya no cierra la sesión.** La renovación
  distingue el rechazo real (401/403, o el 401 del backend core envuelto en
  502) de un fallo transitorio (red, timeout, 5xx, 429): reintenta con backoff
  0,5/1/2 s + jitter y solo el rechazo o la sesión caducada piden el login;
  ante un 401 relee `laim:session_tokens` por si otra pestaña rotó el token.
  Los bucles de fondo paran cuando el cliente lleva 120 s sin socket en
  Redis, usan latidos en vez de booleanos que sobrevivían a un reinicio del
  worker, y no llaman a la red con el lock del estado (renovación, auditoría,
  sondeo del foro, Configuración › Foro, `set_menu`). El foro deja de
  sondearse al salir de `/foro` y el intervalo pasa de 3 a 15 s en todos los
  `env.yaml`. Redis de la sesión con `ConnectionPool` único y reintentos
  50/200/500 ms; una lectura fallida ya no equivale a «sin sesión».
  `clear_session` no limpiaba el estado (`super().clear_session()` solo creaba
  un EventSpec): corregido. Logs `[LAIM WS]` / `[LAIM SESSION]` (tokens a 8
  caracteres) y los avisos «token owner not found» / «lost and found»
  limitados a uno por minuto y token. Ping de Socket.IO 15 s / 30 s por
  defecto en el entrypoint. Solo laimweb usa
  `reflex_shared/laim_shared_session_state.py`: `version_laimweb → 0.13.0`.

## [2026-11-17] - Login de laimweb: bloqueo tras 5 claves erróneas y mensajes honestos

**Por qué:** en pre, `laimone` veía «Credenciales no válidas» una y otra vez
sin ningún fallo suyo en `laim_auth_logs`. Las peticiones no llegaban a
comprobar la clave en backend_core (campos vacíos por autorrelleno → 422 del
middleware, o fallos de servicio) y toda la cadena los rotulaba como clave
errónea: laimweb (`_sanitize_login_error`) por defecto y broker/middleware por
cualquier «400» (que además tapaba «El usuario no está habilitado»).

**Qué:**
- **Seguridad:** 5 contraseñas erróneas seguidas desde el último login correcto,
  bloqueo/desbloqueo o cambio de clave bloquean la cuenta (`login_blocked`,
  `TOO_MANY_ATTEMPTS`); sin ventana de 10 minutos que se pueda esperar. El
  contador va por `id` (la comparación de `timestamp` con un `datetime` UTC
  dependía de la zona horaria de MariaDB). «Activar» en Configuración ›
  General › Usuarios pone el contador a cero.
- La cuenta bloqueada por intentos ve que está bloqueada por seguridad y que
  puede pedir el desbloqueo en el menú **Contacto** (botón **Contactar**).
- «Credenciales no válidas» solo cuando backend_core rechaza la clave (mismo
  texto para usuario inexistente). Red/5xx/422: «No se pudo iniciar sesión.
  Inténtelo más tarde.». Campos vacíos: se piden sin llamar al middleware.
  Broker y middleware responden 400/403/502 según el caso.
- El modal de login es un formulario: envía los valores reales de los campos
  (autorrelleno) y Enter envía.
- Páginas `config_general.md` y `contacto.md`; `AGENTS.md` § 34.10.1.

**Archivos:** `src/2_shared_application/adapters/laim_user_repository.py`,
`src/apps/3_backend/laim_auth_service.py`, `src/apps/8_service_backend/{apibe,routerbroker}.py`,
`src/apps/7_service_frontend/{apife,routermiddleware}.py`,
`src/apps/9_laimweb/laim_web/{adapters/laim_api_client,laim_state,components/auth_modals}.py`,
tests nuevos en backend, broker, middleware y laimweb. Sin cambio de esquema
ni migración. `versions.yml` (capa compartida → todas las apps Python):
backend_core 0.8.36, broker 0.8.14, middleware 0.8.18, laimweb 0.12.72,
frontend 0.8.30, backoffice 0.8.13, backend_ia 0.8.6, laim_forum 0.7.22.

## [2026-11-16] - Cap de silicon con la site key nueva (como dev)

**Por qué:** el `env.yaml` de silicon ya usaba la site key nueva (`3f9ea24d4c`)
en la ruta pública, pero el siteverify interno seguía con la anterior
(`dcbb5f3bb8`): el despliegue paraba en «misma site key» y el alta fallaba.

**Qué:** las dos rutas de silicon usan `3f9ea24d4c`, igual que dev. El secret
de esa clave se rota con el job `silicon/Rotate_Cap_Secret` y se guarda en el
vault (`env/silicon/backend.yml › laim_cap_secret`).

## [2026-11-15] - Canal de paquetes Linux en /check_last_version (LAIM pkg148)

**Por qué:** una instalación deb/rpm de LAIM está en `/opt/laim`, de root, y
no puede reemplazarse con un parche: LAIM 3.2.10 (pkg148) se actualiza con el
paquete firmado y la confirmación sudo del administrador.

**Qué:** `/check_last_version` acepta `artifact=package` en `linux_deb` y
`linux_rpm` (núcleo, sin plugin) y ofrece el `.deb`/`.rpm` de
`<storage>/<edición>/packages/linux/{deb,rpm}/latest` con la carga firmada
`edition|platform|package|<versión>|<fichero>|sha256=<hex>`. `/product/download`
sirve `artifact_type=package` con la misma guarda de ruta. Middleware y broker
pasan `artifact`; sin él, el canal de parches no cambia. Sin paquete, sin SHA o
con extensión equivocada no hay oferta.

**Archivos:** `src/apps/3_backend/apicore.py`, `src/apps/7_service_frontend/{apife,routermiddleware,broker_backend_client}.py`,
`src/apps/8_service_backend/{apibe,routerbroker,interfacetocore}.py`, tests
nuevos en las tres apps, `versions.yml` (backend_core 0.8.35, broker 0.8.13,
middleware 0.8.17), `AGENTS.md` § 37.2.

## [2026-11-15] - Cap de dev con la site key nueva (como silicon y pre)

**Síntoma:** en `infrastructure/environments/dev/env.yaml` la ruta pública de
Cap ya usaba la site key nueva de dev (`4d019fa90c`), pero
`laim_cap_verify_endpoint` (siteverify interno, :3301 y :3300) seguía con la
antigua (`6f5eec940d`). El navegador pedía el reto con una clave y el backend
lo verificaba con otra: el alta fallaba, `test_cap_siteverify` también y el
despliegue de dev se paraba en la comprobación de `backend.yml`
(anh_ansible_environments: misma site key en las dos rutas).

**Fix:** las dos rutas de dev usan `4d019fa90c`. El secret de esa site key va
en el vault de dev (`laim_cap_secret`, anh_ansible_environments
`env/dev/backend.yml`).

**Archivos:** `infrastructure/environments/dev/env.yaml`.

## [2026-11-15] - /check_last_version firmado con el SHA del parche (LAIM 3.2.10)

**Síntoma:** producción respondía «hay actualización» sin firma: no existía la
clave `exchange` del major 3 en `laim_exchange_keys` y nada la sembraba. LAIM
descarta una respuesta sin firma, así que nunca se ofrecía la actualización.

**Fix:**
- La clave `exchange` se siembra en el primer `/check_last_version`, igual que
  `serial_signing` (fila → `LAIM_EXCHANGE_KEY` → constante de producto, solo
  para el major de producto).
- La carga firmada lleva el SHA-256 del parche servido
  (`…|<fichero>|sha256=<hex>`), como exige LAIM 3.2.10 (pkg139).
- Sin clave o sin SHA, no se ofrece la actualización (nunca una respuesta sin
  firma).
- `key_fingerprint` en la respuesta y
  `scripts/laim_exchange_key_fingerprint.py` para comparar la clave de
  laimweb con la de LAIM sin revelarlas.

**Archivos:** `src/2_shared_application/security/laim_update_signing.py`
(nuevo), `adapters/laim_exchange_key.py`, `security/laim_serial.py`,
`src/apps/3_backend/apicore.py`, `scripts/laim_exchange_key_fingerprint.py`,
tests en `src/apps/3_backend/tests/test_laim_update_signing.py`.

---

## [2026-06-29] - Fix refresco del explorador tras operaciones de menú contextual

### Bug 4: El explorador no refresca la vista al crear carpetas

**Síntoma:** Al crear una carpeta mediante el menú contextual del explorador, el mensaje
de éxito aparecía ("Carpeta creada exitosamente") pero la vista no se actualizaba visualmente.
El usuario debía navegar fuera y volver para ver los cambios.

**Causa raíz:** El método `process_fmanagementlist()` reconstruía todos los items desde cero
con `is_expanded=depth < 1`, lo que significa que las carpetas de versión (depth 1) se colapsaban
al refrescar. El usuario tenía la versión expandida para ver su contenido, pero tras el refresh
la versión se colapsaba, ocultando la nueva carpeta creada.

**Fix:** Se preserva el estado de expansión (`is_expanded`) de los items existentes antes de
reconstruir el árbol, y se restaura después. Así los nodos que el usuario tenía abiertos
permanecen abiertos tras la operación.

**Archivos corregidos:**
- `src/apps/5_web_frontend/components/explorador.py` - `process_fmanagementlist()`
- `src/apps/6_web_backoffice/components/explorador.py` - `process_fmanagementlist()`

---

## [2026-06-29] - Fix conexión fmanagement al crear versiones en AWS

### Bug 3: Error de conexión con fmanagement al crear versiones en AWS

**Síntoma:** Al crear una nueva versión para un proyecto en el entorno AWS (pre),
se producía el error: `[Errno 2] No such file or directory: '/opt/anewhope/app/infrastructure/environments/macbook/env.yaml'`

**Causa raíz:** El archivo `apicore.py` y `routercore.py` importaban el `FmanagementClient`
desde un archivo legacy (`4_infrastructure/web/fmanagement_client.py`) que tenía la ruta
`macbook` hardcodeada en la lógica de resolución de `basepath`. El archivo correcto es
`clients/fmanagement_client.py` que resuelve la configuración dinámicamente.

**Archivos corregidos:**
- `src/apps/3_backend/apicore.py` - Cambiada la ruta de importación de `4_infrastructure/web/` a `clients/`
- `src/apps/3_backend/routercore.py` - Cambiada la ruta de importación y eliminada reimportación redundante
- `src/apps/3_backend/clients/fmanagement_client.py` - Añadida clase `FmanagementClientError`

---

## [2026-06-29] - Corrección de bugs críticos: Organizaciones y Versiones

### Bug 1: Nuevas organizaciones no aparecen en selectores

**Síntoma:** Las organizaciones creadas desde el panel de backoffice no aparecían
en los selectores de organización para usuarios no-SuperAdmin.

**Causa raíz:**
1. `store_organizations()` en `storage_adapter.py` solo escribía en JSON local,
   sin persistir en MariaDB. Los selectores en modo `db_only` leen directamente
   de la tabla `myllm_core_db.organizations`.
2. `routermiddleware.create_organization()` no delegaba la escritura al broker
   en modo `db_only`, quedando los datos solo en el JSON local.
3. Al crear una organización, no se generaba automáticamente la asignación en
   `asignaciones_organizaciones_internas`, por lo que usuarios no-SuperAdmin
   nunca podían ver la organización.

**Correcciones aplicadas:**
- `src/apps/3_backend/4_infrastructure/persistence/storage_adapter.py`:
  - `store_organizations()` ahora sincroniza con MariaDB (INSERT ... ON DUPLICATE
    KEY UPDATE) cuando `storage_mode=db_only`.
  - Nueva función `_sync_organizations_to_mariadb()` implementa la persistencia.
- `src/apps/7_service_frontend/routermiddleware.py`:
  - `create_organization()` ahora replica al broker en modo `db_only` para
    garantizar persistencia end-to-end.
- `src/apps/3_backend/routercore.py`:
  - `create_organization()` ahora auto-asigna todos los SuperAdmin activos a la
    nueva organización mediante `_auto_assign_superadmins_to_org()`.

---

### Bug 2: Nuevas versiones no reflejan contenido en explorador

**Síntoma:** Al crear una nueva versión en la página Proyecciones, el backend
reportaba éxito pero el explorador no mostraba la nueva carpeta de versión.
Las versiones existentes previamente sí funcionaban.

**Causa raíz:**
1. `create_version_full()` usaba `/fmo/newversion` (clone) que requiere que la
   versión origen exista físicamente. Para proyectos nuevos sin carpeta en disco,
   la operación fallaba silenciosamente.
2. El backend retornaba `success: True` incluso cuando fmanagement fallaba,
   causando desincronización entre BD y filesystem.
3. `clone_from_version_id` se fijaba siempre a la versión SELECCIONADA en la UI
   (típicamente la primera), en vez de la última existente.

**Correcciones aplicadas:**
- `src/apps/3_backend/routercore.py`:
  - `create_version_full()` ahora usa `_create_empty_version` para v001 (sin
    clone_from) y `/fmo/newversion` (clone) para versiones posteriores.
  - Si fmanagement falla, se hace rollback de la transacción SQL y se retorna
    `success: False` con el error específico.
- `src/apps/6_web_backoffice/web_backoffice/web_backoffice.py`:
  - `create_new_version()` ahora usa la ÚLTIMA versión existente como fuente de
    clonación, no la versión seleccionada en la UI.
- `src/apps/5_web_frontend/web_frontend/web_frontend.py`:
  - Misma corrección que en backoffice para consistencia.

---

### Bug 2.1: Versiones nuevas creaban subcarpetas internas no deseadas

**Síntoma:** Las carpetas de versión nuevas (v001, v002, etc.) contenían
subcarpetas internas (`datos`, `modelos`, `evaluaciones`, `resultados`) que no
deberían existir. Comparando con PRJ00004 (creado correctamente desde el
explorador), una v001 debe estar **vacía** y las subcarpetas las crea el
usuario manualmente.

**Causa raíz:**
`_create_empty_version()` en `fmanagement_client.py` creaba automáticamente
una "estructura base" con 4 subcarpetas predefinidas. Esto era incorrecto:
la versión debe contener solo lo que el usuario decida crear.

**Correcciones aplicadas:**
- `src/apps/3_backend/clients/fmanagement_client.py`:
  - `_create_empty_version()` ahora solo crea la carpeta raíz de versión (vacía).
    Se eliminó la creación automática de subcarpetas base.
- `src/apps/3_backend/routercore.py`:
  - `create_version_full()` restaura la lógica de clonado: si hay versión previa
    (`clone_from_version > 0`) usa `/fmo/newversion` para copiar el contenido
    existente. Solo la primera versión usa `_create_empty_version` (vacía).
- **Limpieza en AWS**: Se eliminaron las subcarpetas internas erróneas de
  PRJ00014, PRJ00015, PRJ00016, PRJ00017.

**Referencia**: PRJ00004 v001 (vacía, solo contiene `images/` y `text/` creadas
por el usuario) demuestra el comportamiento correcto.

---

### Bug 1.1: organization_id no se asigna tras crear organización en formulario

**Síntoma:** Los usuarios `julio` y `juangarcia` fueron creados con
`organization_id=1` (myllm) a pesar de que se debía crear una organización
nueva para cada uno.

**Causa raíz:**
En `save_organization()` de `user_creation.py` (tanto frontend como backoffice),
tras crear una organización exitosamente y obtener su nuevo `organization_id`,
el valor NO se asignaba a `self.organization_id`. Al guardar el usuario
posteriormente, `self.organization_id` seguía vacío y la línea:
```python
org_id_int = int(self.organization_id) if self.organization_id else 1
```
asignaba `1` (myllm) por defecto.

**Correcciones aplicadas:**
- `src/apps/6_web_backoffice/pages/user_creation.py`:
  - Añadido `self.organization_id = str(organization_id)` tras creación exitosa.
- `src/apps/5_web_frontend/pages/user_creation.py`:
  - Misma corrección que en backoffice.

---

### Archivos modificados

| Archivo | Cambio |
|---------|--------|
| `src/apps/3_backend/4_infrastructure/persistence/storage_adapter.py` | Persistencia de organizaciones en MariaDB |
| `src/apps/3_backend/routercore.py` | Auto-asignación SuperAdmin + rollback fmanagement + lógica de clonado |
| `src/apps/3_backend/clients/fmanagement_client.py` | Versión vacía sin subcarpetas internas |
| `src/apps/7_service_frontend/routermiddleware.py` | Replicación al broker en db_only |
| `src/apps/6_web_backoffice/web_backoffice/web_backoffice.py` | Clone desde última versión |
| `src/apps/5_web_frontend/web_frontend/web_frontend.py` | Clone desde última versión |
| `src/apps/6_web_backoffice/pages/user_creation.py` | Asignar organization_id al formulario tras crear org |
| `src/apps/5_web_frontend/pages/user_creation.py` | Misma corrección que backoffice |

### Entornos verificados

- [x] MacBook (desarrollo local)
- [x] AWS Pre (producción)
