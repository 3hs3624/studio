#!/bin/sh
# Runs inside the sandbox "acceptance" container (see compose.yaml).
set -eu
if [ "${SANDBOX_SKIP_INSTALL:-0}" != "1" ]; then
  pip install --quiet --disable-pip-version-check -r requirements.txt
fi
CA=/caddy/caddy/pki/authorities/local/root.crt
for i in $(seq 1 60); do [ -f "$CA" ] && break; sleep 1; done
[ -f "$CA" ] || { echo "gateway CA not found" >&2; exit 1; }
# Only sandbox hosts are called, so the gateway's local CA is the whole trust store.
export SSL_CERT_FILE="$CA"
export SANDBOX=1 DEBUG=1 AUTH_MODE=hybrid ALLOWED_HOSTS='*'
export EMAIL_HOST=mailpit EMAIL_PORT=1025 EMAIL_USE_TLS=0 DEFAULT_FROM_EMAIL=itsm@sandbox.test
exec python manage.py test desk.test_sandbox_acceptance --verbosity 2
