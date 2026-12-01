#!/bin/sh
# Liveness probe for Celery workers: fails when the heartbeat file is missing or stale.
# Usage: celery-liveness.sh [file] [max age in seconds]
file=${1:-${CELERY_HEARTBEAT_FILE:-/tmp/celery-heartbeat}}
max_age=${2:-120}

modified=$(stat -c %Y "$file") || exit 1
[ $(($(date +%s) - modified)) -le "$max_age" ]
