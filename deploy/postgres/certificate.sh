#!/bin/bash
# DB server for an AP server on another machine (ADR-087): certificate of the server and access rules.
# The CA is created once and its public part goes to the AP server, which then accepts only this DB server.
set -euo pipefail
cd /tls
umask 077
if [ ! -s ca.crt ] || [ ! -s ca.key ]; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 3650 -sha256 -subj '/CN=Studio database CA' \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' -addext 'keyUsage=critical,keyCertSign,cRLSign' \
        -keyout ca.key -out ca.crt 2>/dev/null
    rm -f server.crt
fi
if [[ "$DB_SERVER" =~ ^[0-9.]+$ ]]; then san="IP:$DB_SERVER"; else san="DNS:$DB_SERVER"; fi
if [ ! -s server.crt ] || [ "$(cat server.name 2>/dev/null)" != "$san" ]; then
    openssl req -newkey rsa:3072 -nodes -subj "/CN=Studio database" -keyout server.key -out server.csr 2>/dev/null
    printf 'subjectAltName=%s\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n' "$san" >server.ext
    openssl x509 -req -in server.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 3650 -sha256 -extfile server.ext -out server.crt 2>/dev/null
    rm -f server.csr server.ext
    echo "$san" >server.name
fi
{
    echo 'local all all trust'                      # inside the container: backup, restore, administration
    echo 'host all all 127.0.0.1/32 scram-sha-256'  # container health check
    for address in ${AP_ADDRESSES//,/ }; do         # only the application roles, only encrypted, only the AP servers
        echo "hostssl $POSTGRES_DB itsm_migrator,itsm_runtime $address scram-sha-256"
    done
} >pg_hba.conf
chown postgres:postgres server.key server.crt pg_hba.conf
chmod 755 /tls
chmod 644 ca.crt
echo "Certificate for $san; AP servers: $AP_ADDRESSES"
