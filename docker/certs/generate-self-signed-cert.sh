#!/bin/sh
# Phase 54: one-time, manual pre-step (same convention as `migrate`/`seed` —
# not auto-run by compose) that generates a local self-signed TLS cert for
# the Load Balancer (the only publicly-reachable ingress component). Idempotent:
# skips if the files already exist. Local demo only — self-signed means
# every browser will show a trust warning; there is no real CA here. See
# docs/architecture/ingress-and-identity.md's Production hardening section.
set -eu

cd "$(dirname "$0")"

if [ -f loadbalancer.crt ] && [ -f loadbalancer.key ]; then
    echo "docker/certs/loadbalancer.crt and .key already exist, skipping."
    exit 0
fi

openssl req -x509 -newkey rsa:2048 -days 365 -nodes \
    -subj "/CN=localhost" \
    -addext "subjectAltName=DNS:localhost,IP:127.0.0.1" \
    -keyout loadbalancer.key \
    -out loadbalancer.crt

echo "Generated docker/certs/loadbalancer.crt and loadbalancer.key."
