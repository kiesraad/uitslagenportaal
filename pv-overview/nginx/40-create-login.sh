#!/bin/sh
# Writes the login nginx checks. A failure stops the container, so it never runs without one.
set -eu

: "${PV_OVERVIEW_USERNAME:?must be set}"
: "${PV_OVERVIEW_PASSWORD:?must be set}"

printf '%s' "$PV_OVERVIEW_PASSWORD" | htpasswd -i -B -c /etc/nginx/pv-overview.htpasswd "$PV_OVERVIEW_USERNAME"
