# anewhope-nginx-modsec: el nginx de publicación con ModSecurity v3 y el
# OWASP Core Rule Set horneados. Todas las versiones están fijadas: Nexus
# nunca reconstruye un tag, así que la imagen tiene que ser reproducible
# (decisión del usuario, 2026-12-22: aplicación propia 11_nginx_modsec con
# version_nginx_modsec; nunca «latest»).
#
# Lo fijo vive en /etc/nginx/modsec-base/ (motor, CRS, unicode.mapping).
# Lo variable (main.conf con el modo y el nivel de CRS, reglas propias por
# aplicación, lista negra, waf_state.json) lo monta Ansible en
# /etc/nginx/modsec/ sin tapar nada de la base.
ARG NGINX_VERSION=1.31.8
# ModSecurity >= 3.0.15: CRS 4.25 usa destinos XML://@* (REQUEST-901, regla
# 901181) que 3.0.14 no entiende y nginx no arranca (lo encontró la prueba con
# el motor real, anh_ansible_environments test/test_nginx_modsec_engine.py).
ARG MODSECURITY_VERSION=v3.0.19
ARG MODSECURITY_NGINX_VERSION=v1.0.6
ARG CRS_VERSION=4.25.2
ARG CRS_SHA256=a3ecf5d5b0f8001e2eaf2006448fc8e22d6b645d7fc1c71268be5b99a7395a2d

FROM nginx:${NGINX_VERSION} AS build
ARG MODSECURITY_VERSION
ARG MODSECURITY_NGINX_VERSION
ARG CRS_VERSION
ARG CRS_SHA256
RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates curl git gcc g++ make automake autoconf libtool pkg-config \
        libpcre2-dev libxml2-dev libyajl-dev libcurl4-openssl-dev \
        liblua5.3-dev zlib1g-dev libssl-dev \
    && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch "${MODSECURITY_VERSION}" \
        https://github.com/owasp-modsecurity/ModSecurity /src/ModSecurity \
    && cd /src/ModSecurity && git submodule update --init --recursive --depth 1 \
    && ./build.sh && ./configure --with-pcre2 --without-geoip --without-maxmind \
        --disable-doxygen-doc --disable-examples \
    && make -j"$(nproc)" && make install
RUN git clone --depth 1 --branch "${MODSECURITY_NGINX_VERSION}" \
        https://github.com/owasp-modsecurity/ModSecurity-nginx /src/ModSecurity-nginx \
    && NGINX_V="$(nginx -v 2>&1 | sed 's|.*/||')" \
    && curl -fsSL "https://nginx.org/download/nginx-${NGINX_V}.tar.gz" | tar xz -C /src \
    && cd "/src/nginx-${NGINX_V}" \
    && ./configure --with-compat --add-dynamic-module=/src/ModSecurity-nginx \
    && make modules \
    && cp objs/ngx_http_modsecurity_module.so /ngx_http_modsecurity_module.so
RUN curl -fsSL -o /crs.tar.gz \
        "https://github.com/coreruleset/coreruleset/archive/refs/tags/v${CRS_VERSION}.tar.gz" \
    && if [ -n "${CRS_SHA256}" ]; then echo "${CRS_SHA256}  /crs.tar.gz" | sha256sum -c -; fi \
    && mkdir -p /crs && tar xzf /crs.tar.gz -C /crs --strip-components=1 \
    && cp /src/ModSecurity/unicode.mapping /unicode.mapping

FROM nginx:${NGINX_VERSION}
ARG MODSECURITY_VERSION
ARG CRS_VERSION
RUN apt-get update && apt-get install -y --no-install-recommends \
        libpcre2-8-0 libxml2 libyajl2 libcurl4 liblua5.3-0 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=build /usr/local/modsecurity/lib/ /usr/local/modsecurity/lib/
COPY --from=build /ngx_http_modsecurity_module.so /etc/nginx/modules/ngx_http_modsecurity_module.so
COPY --from=build /crs/rules/ /etc/nginx/modsec-base/crs/rules/
COPY --from=build /crs/crs-setup.conf.example /etc/nginx/modsec-base/crs/crs-setup.conf.example
COPY --from=build /unicode.mapping /etc/nginx/modsec-base/unicode.mapping
COPY conf/modsecurity.conf /etc/nginx/modsec-base/modsecurity.conf
COPY conf/crs-setup.conf /etc/nginx/modsec-base/crs-setup.conf
COPY conf/main.conf /etc/nginx/modsec/main.conf
COPY conf/waf_state.json /etc/nginx/modsec/waf_state.json
COPY conf/blocklist.geo /etc/nginx/modsec/blocklist.geo
RUN echo "/usr/local/modsecurity/lib" > /etc/ld.so.conf.d/modsecurity.conf && ldconfig \
    && sed -i '1iload_module /etc/nginx/modules/ngx_http_modsecurity_module.so;' /etc/nginx/nginx.conf \
    && mkdir -p /etc/nginx/modsec/custom /var/log/nginx \
    && printf '%s\n' \
        "nginx=$(nginx -v 2>&1 | sed 's|.*/||')" \
        "modsecurity=${MODSECURITY_VERSION#v}" \
        "crs=${CRS_VERSION}" > /etc/nginx/modsec-base/VERSIONS
LABEL org.anewhope.modsecurity="${MODSECURITY_VERSION}" org.anewhope.crs="${CRS_VERSION}"
# Mismo sello que el resto de imágenes de anewhope (Push_Artifacts).
ARG ANEWHOPE_BUILD_SHA=unknown
RUN mkdir -p /app && printf '%s\n' "$ANEWHOPE_BUILD_SHA" > /app/.anewhope_build_sha
