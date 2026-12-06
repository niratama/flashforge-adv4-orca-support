#!/usr/bin/with-contenv bashio
set -e

bashio::log.info "Starting Flashforge Adventurer 4 Bridge..."

export PYTHONUNBUFFERED=1
exec python3 -m proxy.main
