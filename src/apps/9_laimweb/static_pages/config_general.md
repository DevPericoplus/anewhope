# Configuración general

El menú **Configuración** lo ve el administrador del portal. Tiene dos
páginas: **General** (esta) y **Foro LAIM**.

## General

Desde aquí se administran las cuentas del portal y las instalaciones de
este entorno.

### Usuarios

Abre las cuentas de este portal.

- **Buscar** filtra por usuario o por email.
- La tabla muestra identificador, usuario, email, móvil y estado
  (**activo** o **bloqueado**). Pulsar el estado lo cambia. Si el
  servidor no confirma el cambio, la fila se queda como estaba.
- **Abrir** edita el usuario, el nombre completo, el email y el móvil.
  **Guardar** aplica esos datos.
- **Actualizar contraseña** pide la contraseña y su confirmación. No
  muestra la clave anterior.
- Una cuenta se bloquea sola tras **5 contraseñas erróneas seguidas**
  desde su último inicio de sesión correcto (no caducan con el tiempo).
  El usuario ve que su cuenta está bloqueada por seguridad y que puede
  pedir el desbloqueo desde **Contacto**. **Activar** la desbloquea y
  pone el contador a cero: los fallos anteriores ya no cuentan.
  **Actualizar contraseña** también la desbloquea.
- **Dar de baja** (en la ficha que abre **Abrir**) pide confirmación y la
  cuenta deja de poder iniciar sesión. Es una baja lógica: sus datos se
  conservan, pero la cuenta sale de esta lista. No se puede dar de baja la
  propia cuenta (para eso está **Darme de baja** en «Sesión activa») ni la
  de otro administrador.

### Registro

Abre el inventario de instalaciones de este entorno: identificador,
usuario, alias, número de serie enmascarado, sistema, edición, estado
y fecha de registro.

**Evolución de registros** abre el cuadro de la evolución de altas.
El menú público **Registro** sigue siendo el alta que hace cada usuario.

## Foro LAIM

Abre el panel del servicio de foro. Arriba se ve si está **En línea** o
**Detenido**. El resto son estos botones. Dentro de una acción,
**Volver al panel del servicio** regresa a esta rejilla.

Prefijos, permisos, reglas, URLs y moderadores comparten unas pestañas
(Ajustes, Prefijos, Palabras, URLs, Moderadores y Avatares) para pasar
de una a otra sin volver al panel.

### Configuración general

Muestra, sin poder editarlos, el host, el puerto, el estado, el
intervalo de sondeo y los strikes de URL. **Actualizar estado del
servicio** vuelve a leerlos.

### Categorías

Crea o edita una categoría: identificador, nombre, descripción, orden
y si está activa. **Guardar categoría** la escribe. El árbol de la
derecha lista las categorías, también las inactivas. El clic derecho
sobre una ofrece **Nueva subcategoría**, **Editar categoría** y
**Eliminar categoría**. Eliminar una categoría elimina también sus
subcategorías y sus hilos, y pide confirmación.

### Subcategorías

El mismo árbol, con el formulario de subcategoría: identificador,
nombre, descripción, orden, si está activa, la duración del ban en
segundos y la rotación del log (`weekly`, `daily` o `none`).
**Guardar subcategoría** la escribe. **Nueva subcategoría** abre el
alta dentro de la categoría elegida, con **Crear** y **Cancelar**.

### Prefijos de hilo

Etiquetas que el usuario puede poner a un hilo. Se rellenan el
identificador, el texto, el color y si está activo. **Guardar prefijo**
lo escribe. **Modificar** carga uno ya existente y deja el
identificador en solo lectura; **Nuevo prefijo** vacía el formulario.
La tabla muestra el ID, el texto y el color.

### Moderadores

Tres selectores, en este orden: usuario, categoría y subcategoría.
**Asignar moderador** añade la fila y refresca la tabla (usuario,
categoría, subcategoría y estado). **Desactivar** marca la fila
Inactivo. **Activar** la vuelve a poner.

### Baneos activos

Lista los baneos en vigor: usuario, subcategoría, motivo, moderador y
caducidad. **Recargar baneos** vuelve a pedirlos. **Revocar** levanta
ese baneo.

### Permisos moderación

Cada ajuste se guarda con **Modificar** en su fila. La casilla es
**Anunciar ban en el log**. Las plantillas admiten `{usuario}`,
`{subcategoria}` y `{motivo}`. **Restablecer** devuelve el texto de
semilla.

### Reglas automáticas

Una palabra, una acción (**Agradecimientos**, **Amonestaciones**,
**Sugerencias**, **Ban** o **Kick**), el mensaje que verá el usuario y
si la regla está activa. **Añadir regla** crea una nueva y **Guardar
regla** actualiza la que se está editando. Al guardar, el formulario
vuelve a alta. **Cancelar** lo vacía sin guardar. En la lista,
**Editar** rellena el formulario y **Activar** o **Desactivar** cambia
su estado.

### URLs autorizadas

Un dominio y una descripción. **Guardar dominio** lo incorpora a la
lista. **Modificar** carga esa fila: guardar actualiza el mismo
dominio aunque se le cambie el nombre, y el aviso es **Dominio
actualizado.** **Cancelar** vuelve al alta. **Eliminar** lo quita.

### Visor de logs

Registra los cambios de configuración del foro (categorías,
subcategorías, prefijos, reglas, dominios, moderadores y ajustes),
además de baneos y eliminaciones. Categoría y subcategoría empiezan
en **ALL**, que significa ese nivel sin acotar, y el resto de valores
son las categorías y subcategorías que existan en ese momento.
**Desde** y **Hasta** abren un calendario para el intervalo de días.
La tabla muestra fecha, categoría, subcategoría, tipo, quién y la
actividad. Debajo, la actividad de los hilos lista cada hilo y cada
respuesta con el título. Crear un hilo o responder no entra en el
log de moderación: eso queda en el propio foro.

### Estadísticas

Abre la ventana **Estadísticas del foro**: categorías, subcategorías,
hilos, respuestas, valoraciones, promedio, usuarios activos, baneos
activos, infracciones de hoy y adjuntos. **Cerrar** vuelve al panel.

### Actualizar estado

Vuelve a preguntar al servicio si está en línea y refresca el indicador
del panel.

El menú público **Foro** (Foro, Mi perfil, Mis hilos y Mis respuestas)
no incluye estas acciones.
