#!/bin/sh
# docker compose for the local dev NetBox (run from anywhere)
cd "$(dirname "$0")" && exec docker compose -p netbox-dut-dev -f netbox-docker/docker-compose.yml -f docker-compose.override.yml "$@"
