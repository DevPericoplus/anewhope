# Lista negra de IPs y redes de origen (vacía en la imagen). La genera
# laim_maintenance desde la base de datos del entorno («Security level 3»)
# y la aplica Apply_WAF_Rules con nginx -t + reload. Formato del bloque geo
# de nginx: «<ip o red CIDR> 1;». Bloquea siempre, con el motor en
# DetectionOnly u On: es un deny de nginx, no una regla de ModSecurity.
