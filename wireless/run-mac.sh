#!/bin/bash
# Arranca el Wireless Monitor en primer plano (Ctrl+C para parar).
#   ./run-mac.sh            -> usa config.json si existe; si no, modo automático
#   ./run-mac.sh otra.json
cd "$(dirname "$0")"
exec /usr/bin/env python3 exporter/wireless_exporter.py -c "${1:-config.json}"
