#!/bin/sh
# Start command for the source-built API image (Dockerfile). The API never runs as root.
#
# The image runs as UID 10001 by default. Some hosts hand the container a data volume
# that only root can write (an older volume from when this image ran as root, or a
# platform disk that is mounted root-owned). For those the container may be started
# as root: this script then gives the data directory to UID 10001 and drops to that
# user before the API starts. If either step fails the container stops.
set -eu

RUN_UID=10001
RUN_GID=10001
DATA_DIR="${ROARING_LION_DATA_DIR:-/data}"

if [ "$(id -u)" = "0" ]; then
  mkdir -p "$DATA_DIR"
  if [ "$(stat -c %u "$DATA_DIR")" != "$RUN_UID" ]; then
    chown -R "$RUN_UID:$RUN_GID" "$DATA_DIR"
  fi
  export HOME=/home/kraken
  exec setpriv --reuid="$RUN_UID" --regid="$RUN_GID" --clear-groups "$@"
fi

exec "$@"
