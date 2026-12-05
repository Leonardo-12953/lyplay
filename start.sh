#!/usr/bin/env bash
# Modo local: python3 server.py (use com login; crie o admin uma vez com setup-admin).
cd "$(dirname "$0")"
exec /usr/bin/python3 -u server.py "$@"
