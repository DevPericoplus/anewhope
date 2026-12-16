# ADR 009: Valor probatorio de lo recuperado con la clave de recuperación de producto de LAIM

**Fecha:** 2026-12-16
**Estado:** Aceptado como condición de diseño (decisión del usuario, 2026-12-16). **Sin implementar.** **Pendiente de revisión legal** (§ 8).
**Decisores:** Usuario (responsable de producto) y equipo de desarrollo
**Tags:** laim, seguridad, firma, ed25519, registro-de-instalaciones, rgpd, prueba-digital, cadena-de-custodia
**Repositorios afectados:** laim, anewhope (backend_core, migración, laimweb, middleware, broker), laim_maintenance, fmanagement (no aplica, § 9)

> Este ADR no contiene código ni claves. Recoge una decisión de diseño y sus
> consecuencias. Las cifras de formato son propuestas; las fija el paquete de laim
> que lo implemente.

## Documentos relacionados

- laim `internal/docs/Clave_de_recuperacion_de_producto.md` (pkg229): la clave de
  recuperación de producto `laim_product_recover_key` (custodia asimétrica X25519,
  envoltorio de la clave de cada fichero). Sobre todo § 4.7 («Lo que el envoltorio no
  prueba»), § 4.8 (restauración en otra máquina), § 8 (procedimiento) y § 11 (RGPD).
- laim `internal/docs/Firma_de_almacenes_en_el_rescate.md` (pkg229): opciones (c)
  firma asimétrica por instalación, (e) firma del envoltorio y quién verifica, (f)
  clave maestra protegida por el sistema operativo; § 5 (restauración en otra
  máquina).
- laim `internal/docs/Proteccion_de_identity_dat.md` (pkg232): estudio de la
  protección de `identity.dat` con el sistema operativo y de los cambios de formato
  que hay que reservar en 3.2.12.
- laim `internal/docs/Registro_offline_firmado.md`: registro sin conexión (estudio).
- laim `AGENTS.md` § «Número de serie firmado por el servidor (C16, pkg218)» y
  § «Clave de recuperación de producto».
- anewhope `AGENTS.md` § 37.5.1 «Registro de instalaciones (`laim_installations`)»,
  punto «Firma del serial (LAIM pkg218, C16)».

## Contexto y problema

### La petición

El usuario (2026-12-16) pidió que lo recuperado con la clave de recuperación de
producto pueda servir como **prueba**: «será necesario como condición de diseño para
cumplir con la legalidad vigente; déjalo todo documentado en un documento ADR en el
repositorio donde ya existen otros similares».

El caso de uso principal de la clave de recuperación es una orden judicial que pide
conocer el contenido de un almacén cifrado de LAIM (`laim.dat`, `audit.dat`,
`scheduler.dat`…). Lo usa solo el equipo de desarrollo, fuera de línea, con un
procedimiento con acta (laim, `Clave_de_recuperacion_de_producto.md` § 8).

### Por qué el envoltorio solo no basta

El envoltorio de recuperación garantiza **confidencialidad**, no **autoría**:

- La clave pública de recuperación está en cada binario: es pública a propósito.
- Cualquiera, sin la clave maestra de la instalación, puede fabricar un fichero con
  una clave de fichero elegida por él, envolverla con la pública de producto y
  cifrar un contenido inventado.
- La instalación lo rechazaría (su AES-GCM no cuadra con la clave maestra), pero el
  equipo de desarrollo, al abrirlo con la privada de producto, vería un contenido
  «válido».
- El HMAC `.sig` de cada almacén no ayuda: se calcula con la clave maestra y nadie
  fuera de la instalación puede comprobarlo sin ella.

Es decir: hoy un contenido recuperado **no prueba que lo escribiera esa
instalación**. Un juez, un perito o la otra parte lo podrían impugnar con razón.

### Lo que ya existe y sobre lo que se apoya

- **Alta en línea en laim.app** (anewhope § 37.5.1): LAIM propone su instalación
  (`POST /laim/installations/propose`, sobre AES `laim-install-register-aes-v1` + MAC
  con `KeySerialSigning`); el usuario la reconoce en laimweb; LAIM recibe el ACK.
- **Firma del serial por el servidor (C16, pkg218):** al quedar registrada, backend_core
  firma con Ed25519 `laim-serial-v1|<serial>|<master_key_id o vacío>|<registered_at>`
  con `LAIM_SERIAL_SIGNING_ED25519_KEY` (vault) y LAIM guarda la firma en
  `identity.dat`. Es el precedente directo: una afirmación del servidor, verificable por
  un tercero con una pública conocida.
- **`identity.dat`** guarda la clave maestra y ya guarda claves privadas Ed25519
  cifradas con ella (`update_signing_keys` del LAIM de publicación, pkg218).
- **Límite conocido (M1):** `identity.dat` se cifra con `KeyLocalIdentity`, una clave
  global que está en el código y en todos los binarios. Quien tiene el `identity.dat`
  de una instalación y el binario obtiene su clave maestra (y, con este ADR, su clave
  de firma). Lo estudia laim `Proteccion_de_identity_dat.md` (pkg232).

## Decisión

**Cada instalación de LAIM firma el envoltorio de cada almacén con una clave Ed25519
propia, y la clave pública de esa firma queda registrada en laim.app ligada al número
de serie, para que quien abra el envoltorio pueda comprobar qué instalación lo
escribió.**

### D1. Clave de firma de la instalación

- **Tipo:** Ed25519 (biblioteca estándar de Go, como pkg218 y pkg225).
- **Nombre propuesto:** `install_signing_key` (campo de `identity.dat`), con su
  `key_id` = 8 primeros hex del sha256 de los 32 bytes de la pública (regla de
  pkg218).
- **Dónde vive la privada:** en `identity.dat`, cifrada con la clave maestra, con la
  misma forma que `update_signing_keys` (pública en claro dentro del JSON, privada
  como texto cifrado v2). Nunca se imprime, nunca va a un registro, a Export, a un
  correo, a laim.app ni al contexto de un asistente de IA. Backup/Restore la lleva
  dentro de `identity.dat`, como la clave maestra.
- **Cuándo se crea:** en `laim init` (y en `laim unattended_setup`, que usa el mismo
  init) y, en una instalación existente, en un paso de migración registrado
  (`UpgradeSteps()`, regla pkg140). Una sola clave vigente por instalación.
- **Sin atarla al hardware:** la clave no se deriva del equipo, del hostname, de la
  ruta ni de un llavero, TPM o DPAPI que no sobreviva a la máquina. Tiene que seguir
  valiendo tras una restauración en otra máquina (laim
  `Clave_de_recuperacion_de_producto.md` § 4.8 y `Firma_de_almacenes_en_el_rescate.md`
  § 5). Si algún día `identity.dat` se protege con el sistema operativo, la clave de
  firma sigue la misma regla que la clave maestra: siempre con una copia que
  sobreviva a la máquina (pkg232).

### D2. Registro de la pública en laim.app

- **Cuándo:** en el **alta en línea** (propose → Reconocer → ACK), que ya firma el
  serial (C16). LAIM añade al sobre cifrado del propose y del ACK su pública de firma,
  su `key_id` y una **prueba de posesión**: una firma con la privada de
  `laim-install-key-v1|<serial>|<key_id>|<fecha>`. backend_core la comprueba antes de
  guardar nada.
- **Qué guarda backend_core:** la pública ligada al **serial** (no al hostname, no al
  hardware, no al usuario de laimweb como tal), con su `key_id`, su fecha de alta, el
  origen (propose/ACK) y su estado. Tabla nueva propuesta
  `laim_installation_signing_keys` (migración siguiente a la 038), **solo añadir**:
  - una clave nunca se sustituye ni se borra; una nueva para el mismo serial (una
    reinstalación que creó otra, una rotación) se añade con su fecha y la anterior
    queda como «sustituida el <fecha>», no borrada, porque lo escrito con ella sigue
    necesitando verificarse;
  - una nueva alta del mismo serial con la misma pública (equipo restaurado que vuelve
    a registrarse) es idempotente;
  - el borrado lógico del usuario de laimweb (`active = 0`) no borra las públicas;
    el borrado físico y el plazo de conservación los fija la revisión legal (§ 8).
- **Contrafirma del servidor:** backend_core firma
  `laim-install-key-v1|<serial>|<key_id>|<pública>|<registered_at>` con su clave Ed25519
  de servidor (la de C16 u otra dedicada; lo decide la implementación, con prefijo de
  dominio propio para que una firma no valga por la otra). La respuesta lleva esa
  contrafirma y LAIM la guarda en `identity.dat`. Así la vinculación serial ↔ pública
  se puede comprobar también con una copia de `identity.dat`, sin consultar la base de
  datos.
- **laimweb** solo transporta (sobre opaco, salto 7 → 8 → 3) y puede mostrar al
  usuario, en su instalación registrada, el `key_id` de la firma y su fecha
  (transparencia). Nunca la privada (no la tiene) ni otra cosa.
- **Sin registro en línea no hay pública fuera de la instalación** (§ D5).

### D3. Qué se firma

- Solo los almacenes que llevan el **envoltorio de recuperación** (laim
  `Clave_de_recuperacion_de_producto.md` § 4.4): `laim.dat`, `audit.dat`,
  `soul.dat`, `soulmachine.dat`, `notifications.dat`, `scheduler.dat`, `voice.dat`,
  `install_prefs.dat`, y los futuros (`support_requests.dat`, `memory/`, `notes/`,
  `reports/` en v2). `identity.dat` y los `.dat` comunes de producto no.
- La firma cubre la **cabecera completa** (versión, KDF, etiqueta del almacén, bloque
  de recuperación), el **texto cifrado** y su etiqueta GCM, y los metadatos de
  escritura propuestos en laim pkg229 opción (d) cuando existan (`epoch`,
  `generation`, `written_at`, versión del escritor). Va **dentro del mismo fichero**
  (sin fichero hermano que se pueda desparejar, como pasó con `.sig`).
- Se añade al formato v2 con la regla de **dos fases** de pkg218 (primero una versión
  lectora que la acepta y la salta; los escritores solo cuando la versión más antigua
  a la que se puede volver la lee). El hueco de formato se reserva ya en 3.2.12
  (laim pkg232, «Qué hay que reservar en 3.2.12»). Nunca hacia atrás: lo escrito antes
  no lleva firma.
- El `.sig` (HMAC) se sigue escribiendo mientras alguna versión a la que se pueda
  volver lo exija; la firma Ed25519 no lo sustituye dentro de la instalación (laim
  pkg229, opción c).

### D4. Quién verifica y con qué

- **Verifica quien abre el envoltorio:** el equipo de desarrollo, en el procedimiento
  de emergencia de laim `Clave_de_recuperacion_de_producto.md` § 8, con la
  herramienta de apertura fuera de línea (`tools/product_recover/`, propuesta). La
  verificación de la firma **no necesita la privada de recuperación**: se puede hacer
  (y se hace) antes de abrir el contenido, y la puede repetir un perito.
- **Con la pública registrada:** la de backend_core para ese serial, obtenida por una
  persona mediante una consulta documentada de solo lectura (fecha, quién, sha256 de
  la exportación, en el acta), junto con su contrafirma del servidor. **Nunca** con
  la pública que traiga el propio fichero o un `identity.dat` aportado por la parte,
  salvo que la contrafirma del servidor la vincule al serial.
- **Resultado en el acta**, uno de:
  - «firmado por la instalación `<serial>` con la clave `<key_id>`, registrada en
    laim.app el `<fecha>`»;
  - «firma no válida» (el fichero cambió después de escribirse, o no es de esa clave);
  - «firmado con una clave que no consta registrada para ese serial»;
  - «sin firma» (escrito antes de la fase escritora, o por una instalación sin firma).
- La verificación **nunca** mira hostname, hardware, ruta ni fecha del sistema de
  ficheros: una firma válida antigua es válida, también tras una restauración en otra
  máquina.
- **Nunca** en laim_maintenance, en laim_qa, en una orden de `laim`, en un endpoint ni
  en una página: la apertura y su verificación viven solo en la herramienta fuera de
  línea (regla de pkg229).

### D5. Registro sin conexión

**Pendiente**, igual que en C16: una instalación que nunca se registra en línea (redes
privadas) tiene su clave de firma y firma sus almacenes, pero su pública no consta
fuera de ella. Sus ficheros se pueden verificar contra la pública que trae su
`identity.dat`, lo que solo prueba coherencia interna, no la vinculación con un serial
registrado por un tercero. El estudio del registro offline firmado (laim
`Registro_offline_firmado.md`) tendrá que incluir la pública de firma y su prueba de
posesión. Mientras tanto, el acta lo dice: «instalación sin registro en línea; la
pública no consta en laim.app».

## Qué demuestra y qué no

### Demuestra (con firma válida y pública registrada)

- Que el fichero, tal como se recibió, lo escribió **alguien que tenía la clave
  privada de firma de la instalación `<serial>`**, y que no ha cambiado ni un byte
  desde entonces (cabecera, envoltorio y contenido cifrado).
- Que esa clave pública estaba registrada en laim.app para ese serial **desde la fecha
  de alta** (cota inferior temporal de la existencia de la clave, no del fichero).
- Que lo abierto con la clave de recuperación es el contenido de ese fichero firmado:
  el envoltorio y el texto cifrado están dentro de lo firmado, y la apertura se puede
  repetir.

### No demuestra

- **Quién tiene la clave maestra puede fabricar contenido firmado.** La privada de
  firma vive en `identity.dat` cifrada con la clave maestra, y `identity.dat` se abre
  con `KeyLocalIdentity`, que está en cada binario (M1). Quien tenga el `identity.dat`
  de la instalación (una copia, un Backup, un disco, una copia de `upgrade_backups/`)
  y el binario puede firmar como ella. La firma prueba «escrito con la clave de esa
  instalación», **no** «escrito por esa instalación en el equipo del usuario» ni «por
  una persona concreta». La protección de `identity.dat` con el sistema operativo
  (pkg232) reduciría ese riesgo para lo escrito después de activarla; nunca para las
  copias anteriores.
- **Quién usaba LAIM:** la instalación no identifica a la persona física; los usuarios
  de LAIM son cuentas locales.
- **La fecha de escritura:** `written_at` la declara la propia instalación (reloj
  local, manipulable). Solo un sellado de tiempo externo daría una fecha oponible
  (§ «Cadena de custodia»).
- **Veracidad del contenido:** que algo esté escrito no prueba que sea cierto.
- **Lo escrito antes de la fase escritora** ni lo que no lleva envoltorio.
- **Que sea la última versión:** un fichero firmado antiguo sigue siendo válido; la
  firma no detecta una vuelta atrás (para eso, la generación de pkg229 opción d, que
  tampoco es prueba frente a quien tiene la clave).

Estas limitaciones **se escriben en cada acta**; nunca se presenta la firma como más
de lo que es.

### Cadena de custodia

Se apoya en el procedimiento de laim `Clave_de_recuperacion_de_producto.md` § 8 y lo
completa:

1. **Recepción:** sha256 del fichero al recibirlo, quién lo entrega, cómo y cuándo; se
   trabaja sobre copias.
2. **Pública:** exportación de la fila de `laim_installation_signing_keys` del serial
   (pública, `key_id`, fecha, contrafirma del servidor) con su sha256 y quién la
   obtuvo; la pública del servidor que contrafirma consta en el código publicado.
3. **Verificación de la firma** antes de abrir; resultado al acta.
4. **Apertura** con la privada de recuperación (2 de 3 custodios, fuera de línea);
   sha256 de lo abierto y de lo entregado.
5. **Sellado de tiempo, si procede:** el acta y los sha256 se sellan con un servicio de
   sellado de tiempo (RFC 3161; cualificado según eIDAS si la revisión legal lo
   pide), para fijar una fecha oponible de la operación. Lo decide la revisión legal.
6. **Cierre:** borrado de la privada reconstruida y del contenido; firma del acta por
   las personas presentes.

### Actas de cada uso

Cada uso deja un acta (fuera de git y de laim_maintenance, en el archivo legal de la
empresa) con: fecha, personas presentes, motivo y base legal (referencia de la orden
o de la petición del usuario), sha256 del fichero recibido, resultado de la
verificación de la firma (§ D4) con el `key_id` y la fecha de registro, sha256 de lo
abierto y de lo entregado, alcance entregado (minimización), la advertencia «Qué no
demuestra», el sellado de tiempo si lo hay y la destrucción posterior. Revisión anual
de las actas. Las consultas a backend_core para obtener una pública también se
anotan (quién y cuándo).

## Alternativas descartadas

| Alternativa | Motivo del descarte |
|---|---|
| Seguir solo con el HMAC `.sig` | Usa la clave maestra: nadie fuera de la instalación lo puede comprobar sin ella; no aporta autoría frente a un tercero |
| Solo el envoltorio de recuperación, sin firma | Confidencialidad sin autoría: cualquiera puede fabricar un fichero que se «recupera» bien (§ Contexto) |
| Clave de firma derivada del hardware, en el TPM, en el Llavero o en DPAPI | Rompe la restauración en otra máquina (requisito del usuario); los datos firmados dejarían de poder verificarse o la instalación de firmar |
| Pública registrada ligada al hostname o al equipo | Mismo motivo: un equipo restaurado o renombrado parecería otra instalación |
| Que laim.app firme cada escritura (o reciba el hash de cada almacén) | Exige red en cada guardado (LAIM funciona sin internet, redes privadas) y enviaría metadatos de actividad del usuario al servidor: más datos personales tratados sin necesidad |
| Registro de transparencia (anclar periódicamente hashes en laim.app) | Útil para fechar, pero con el mismo problema de red y de metadatos; se puede estudiar más adelante como complemento, no como base |
| Certificado X.509 por instalación con una CA de LAIM | Equivale a la pública + contrafirma del servidor, con más infraestructura (CA, revocación, caducidad) sin ganancia para este caso |
| Firma electrónica de la persona usuaria | LAIM no tiene identidad personal verificada; los usuarios son cuentas locales |
| Clave simétrica de producto para firmar o para abrir | Estaría en cada binario: cualquiera podría firmar o abrir (regla de pkg229) |
| Sustituir el `.sig` por la firma Ed25519 dentro de la instalación | No aporta seguridad dentro de la instalación (misma custodia que la clave maestra) y rompería la vuelta atrás; la firma se añade, no sustituye (pkg229 c) |

## Base legal — **PENDIENTE DE REVISIÓN LEGAL**

> Nada de esta sección es una conclusión jurídica. Es la lista de puntos que la
> asesoría legal tiene que revisar **antes** de implementar la fase escritora. Hasta
> esa revisión, este ADR fija una condición de diseño, no un cumplimiento.

### RGPD

- **Art. 13 (información):** en el alta en línea hay que informar de que se registra
  una clave pública de la instalación ligada al serial y a la cuenta, para qué
  (verificar en el futuro la autoría de ficheros en un procedimiento con base legal),
  cuánto tiempo se conserva y que no permite leer los datos. La política de privacidad
  tiene que reflejar también la clave de recuperación de producto (laim pkg229 § 11) y
  lo que permite hoy `identity.dat` (M1).
- **Art. 6 (base jurídica):** el registro de la pública, probablemente 6.1.b
  (ejecución del contrato, alta del producto) o 6.1.f (interés legítimo, con
  ponderación); el uso en una orden judicial, **6.1.c** (obligación legal); a petición
  del propio usuario, 6.1.a o 6.1.b. A decidir por la asesoría.
- **Art. 5.1.c (minimización):** solo la pública, el `key_id`, el serial y las fechas;
  nunca contenido, hashes de almacenes ni actividad.
- **Art. 30 (registro de actividades):** nueva actividad «registro de claves de firma
  de instalaciones» y «verificación y apertura en procedimientos legales».
- **Art. 32 (seguridad):** integridad de la tabla (solo añadir, auditoría), custodia de
  la clave de servidor que contrafirma, control de acceso a la consulta de una
  pública, actas.
- **Art. 35 (evaluación de impacto, EIPD):** recomendable antes de activar la fase
  escritora de la firma y del envoltorio, porque afecta a todas las instalaciones y a
  datos que pueden incluir terceros (notificaciones, voz, tareas). La EIPD tiene que
  cubrir la clave de recuperación de producto y esta firma juntas.
- **Plazo de conservación** de las públicas tras la baja de la cuenta: lo fija la
  asesoría (una pública borrada impide verificar ficheros antiguos).
- **LOPDGDD** y el cauce concreto de las órdenes: lo concreta la asesoría.

### Admisibilidad de la prueba digital

Puntos a revisar (la asesoría confirma la normativa aplicable y su alcance):

- **Integridad:** la firma Ed25519 sobre cabecera, envoltorio y texto cifrado permite
  demostrar que el fichero no cambió desde que se firmó; los sha256 del acta, que no
  cambió durante el procedimiento.
- **Autenticidad / origen:** la vinculación serial ↔ pública la acredita un tercero
  (laim.app, con su contrafirma), no la parte. Límite: la custodia de la privada no es
  exclusiva mientras exista M1 (§ «No demuestra»). Hay que valorar si esto encaja como
  firma electrónica simple o avanzada (Reglamento eIDAS, UE 910/2014, art. 26: la
  firma avanzada exige, entre otros, datos de creación bajo control exclusivo del
  firmante, que hoy no se cumple) y qué valor probatorio le da la normativa procesal
  española (documentos electrónicos y medios de prueba digitales).
- **Cadena de custodia:** el procedimiento y las actas (§ «Cadena de custodia»);
  referencia práctica, ISO/IEC 27037 (identificación, recogida y preservación de
  evidencia digital).
- **Sellado de tiempo, si procede:** sellos de tiempo (RFC 3161; cualificados según
  eIDAS, arts. 41–42, y Ley 6/2020) para fijar la fecha del acta y de los hashes. La
  firma de la instalación **no** fecha el fichero de forma oponible.
- **Pericial:** la verificación tiene que poder repetirla un perito independiente con
  la pública exportada y un programa estándar (Ed25519 es un algoritmo público y
  normalizado, RFC 8032).

## Consecuencias

### Positivas

- Un contenido recuperado puede presentarse con un resultado de verificación honesto y
  repetible, en lugar de «lo abrió el equipo de LAIM».
- La firma detecta un fichero fabricado o alterado por quien no tiene `identity.dat`.
- Sigue funcionando sin internet (salvo el alta, que ya es en línea) y tras una
  restauración en otra máquina.

### Negativas y costes

- Cambio coordinado en laim (formato, `identity.dat`, alta), anewhope (migración,
  backend_core, rutas) y, si se quiere, laim_maintenance (Registro).
- Un dato personal más en laim.app (la pública ligada al serial), con su información,
  base y plazo.
- ~64 bytes y una firma Ed25519 (decenas de µs) por escritura de cada almacén firmado.
- El valor probatorio está limitado por M1 mientras `identity.dat` dependa de una
  clave global (pkg232).
- Instalaciones sin registro en línea: sin pública fuera (§ D5).

### Reglas que deja (para los AGENTS.md de cada repositorio, al implementar)

- **Nunca** atar la clave de firma ni su registro al hardware, al hostname o a un
  llavero sin copia que sobreviva a la máquina.
- **Nunca** sustituir ni borrar una pública registrada; solo añadir.
- **Nunca** una orden, endpoint o página que verifique y abra un envoltorio de
  producto; la verificación con apertura vive en la herramienta fuera de línea.
- **Nunca** presentar una firma válida como prueba de la persona, de la fecha o de la
  veracidad del contenido; el acta lleva siempre «Qué no demuestra».
- **Un agente nunca** crea, lee ni usa una clave privada (de firma, de servidor ni de
  recuperación) ni escribe una pública en el código por su cuenta.

## Impacto por repositorio

| Repositorio | Qué cambia | Cuándo |
|---|---|---|
| **laim** | Campo `install_signing_key` (y contrafirma) en `identity.dat`; creación en `laim init`/`unattended_setup` y paso de migración; pública, `key_id` y prueba de posesión en el sobre del propose y del ACK; firma dentro de la cabecera v2 con dos fases (hueco reservado ya en 3.2.12, pkg232); verificación en `tools/product_recover/`; `laim version` y `GET /api/v1/status` dicen si la instalación firma y si su pública consta registrada; vectores de prueba con una pareja de prueba en `security.SelfTest`; pruebas con los datos de 3.2.11 y con la restauración en otra máquina | Formato: 3.2.12 (reserva). Escritores: cuando lo decida el usuario tras la revisión legal |
| **anewhope · backend_core** | Validar la prueba de posesión en propose/ACK; guardar en `laim_installation_signing_keys` (solo añadir); contrafirmar con la clave Ed25519 de servidor; devolver la contrafirma en el ACK, el alta manual y Reconocer; consulta de solo lectura de las públicas de un serial para el procedimiento (operador, `support_ops`, con registro de quién consulta) | Con la fase escritora |
| **anewhope · migración** | `039_laim_installation_signing_keys.sql` (o el número libre siguiente): serial, `key_id`, pública, `registered_at`, origen, estado (`vigente`/`sustituida`), contrafirma, auditoría; nunca columnas de contenido | Con la fase escritora |
| **anewhope · laimweb** | Solo transporta (sobre opaco); en «Mis instalaciones», `key_id` y fecha de la clave de firma (transparencia) y el texto de información del art. 13 en el alta | Con la fase escritora |
| **anewhope · middleware y broker** | Reenvían el sobre y la ruta de consulta del operador (salto 7 → 8 → 3); sin lógica nueva | Con la fase escritora |
| **laim_maintenance** | Registro (`/registro`): como mucho, una columna «firma registrada» (sí/no y `key_id`) en la tabla de instalaciones, nunca la pública completa ni una acción de verificación o apertura (la clave de recuperación nunca aparece en laim_maintenance). Si el usuario lo quiere | Opcional |
| **fmanagement** | **No aplica:** no participa en el alta ni guarda datos de instalaciones. El manifiesto firmado de actualizaciones (pkg218, C5) es otra clave y otro uso | — |

## Preguntas abiertas

1. ¿La contrafirma la hace la misma clave de servidor de C16
   (`LAIM_SERIAL_SIGNING_ED25519_KEY`, con otro prefijo de dominio) o una clave
   dedicada?
2. ¿Laimweb muestra al usuario el `key_id` de su clave de firma (transparencia,
   recomendado)?
3. ¿laim_maintenance › Registro muestra la columna «firma registrada»?
4. Plazo de conservación de las públicas tras la baja de la cuenta (revisión legal).
5. ¿Sellado de tiempo cualificado en las actas siempre, o solo cuando la orden lo pida?
6. ¿Firmar también en instalaciones sin registro en línea (recomendado: sí; su firma
   tiene menos valor, pero no cuesta y queda lista si se registran después)?
