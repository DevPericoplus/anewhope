#!/bin/bash
# Entrypoint para ejecutar LAIM Web (9_laimweb) en contenedor.
# Arranca el servidor Reflex del portal (backend 8010 / frontend Vite 3110).
#
# NOTA de arquitectura: el daemon del foro LAIM (API 8766) NO se arranca aquí.
# Igual que en pre, el foro corre junto al backend (acceso a MariaDB laim_core_db
# y storage en /data/backend/laim/forum) y laimweb lo consume vía la URL
# configurada en laim_forum_api_base_url. Este contenedor solo sirve el portal.
#
# En el contenedor las dependencias ya están instaladas por pip (sin venv).
set -e

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -d "$ROOT_DIR/src/apps/9_laimweb" ]; then
    ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
fi
APP_DIR="$ROOT_DIR/src/apps/9_laimweb"
export PYTHONPATH="$ROOT_DIR"

mkdir -p "$APP_DIR/logs"

# Persistir reflex.db en el volumen montado (carpeta reflex_db/).
# rxconfig.py usa db_url="sqlite:///reflex.db" (relativo al working dir).
if [ -d "$APP_DIR/reflex_db" ]; then
    if [ -f "$APP_DIR/reflex.db" ] && [ ! -L "$APP_DIR/reflex.db" ]; then
        mv "$APP_DIR/reflex.db" "$APP_DIR/reflex_db/reflex.db" 2>/dev/null || true
    fi
    [ -e "$APP_DIR/reflex_db/reflex.db" ] || touch "$APP_DIR/reflex_db/reflex.db"
    ln -sfn "$APP_DIR/reflex_db/reflex.db" "$APP_DIR/reflex.db"
fi

cd "$APP_DIR"

# public tiene que llevar el icono y el widget antes de que Reflex arranque.
# El plan de frontend solo copiaba crt_*.css y esos dos no viajaban.
mkdir -p "$APP_DIR/.web/public/crt"
if [ -d "$APP_DIR/assets/crt" ]; then
    cp -a "$APP_DIR/assets/crt/." "$APP_DIR/.web/public/crt/"
fi
for name in favicon.ico favicon-32.png apple-touch-icon.png; do
    if [ -f "$APP_DIR/assets/$name" ]; then
        cp -a "$APP_DIR/assets/$name" "$APP_DIR/.web/public/$name"
    fi
done

# laimweb regenera .web/vite.config.js al arrancar (reflex run), perdiendo el
# patch del build. Un vigilante en segundo plano reaplica allowedHosts y
# Permissions-Policy (Chrome LNA) en bucle; Vite observa vite.config.js
# y recarga en caliente.
(
    while true; do
        cfg="$APP_DIR/.web/vite.config.js"
        if [ -f "$cfg" ] && { ! grep -q allowedHosts "$cfg" || ! grep -q Permissions-Policy "$cfg"; }; then
            python "$APP_DIR/patch_vite_config.py" 2>/dev/null || true
        fi
        sleep 5
    done
) &

# Ping de Socket.IO (Reflex 0.8.25: 25 s / 120 s por defecto). Con 15/30 un
# socket muerto se detecta en <= 45 s: su registro en Redis desaparece antes
# y una pestaña que se reconecta no recibe un token nuevo (estado vacío)
# tan a menudo. El compose puede fijar otros valores (2026-12-07).
export REFLEX_SOCKET_INTERVAL="${REFLEX_SOCKET_INTERVAL:-15}"
export REFLEX_SOCKET_TIMEOUT="${REFLEX_SOCKET_TIMEOUT:-30}"

echo "=========================================="
echo "LAIM Web — backend 8010 / frontend 3110"
echo "Socket.IO ping ${REFLEX_SOCKET_INTERVAL}s / timeout ${REFLEX_SOCKET_TIMEOUT}s"
echo "Foro consumido via: ${LAIM_FORUM_API_BASE_URL:-(backend)}"
echo "=========================================="
# Producción: --env dev sirve el React de desarrollo y la consola
# imprime UNSAFE_componentWillMount de una librería de terceros
# (QA silicon, 2026-10-29). --env prod sirve el build de producción
# y ese aviso no sale. El rótulo «LAIM vX.Y.Z» sigue saliendo de
# versions.yml horneado en la imagen.
exec reflex run --env prod
