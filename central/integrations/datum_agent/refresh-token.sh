#!/bin/bash
# Asks Central for the Datum token of this machine and restarts Vector with it. install.sh copies it to
# /usr/local/sbin, because root must not run a file that the bench user can change.
set -euo pipefail

: "${BENCH:?BENCH is required}" "${SITE:?SITE is required}" "${RESOURCE_ID:?RESOURCE_ID is required}"

cd "$BENCH/sites"
credential=$(runuser -u "$(stat -c %U .)" -- "$BENCH/env/bin/python" -m frappe.utils.bench_helper frappe \
	--site "$SITE" execute central.integrations.datum.get_machine_credential --args "['$RESOURCE_ID']" | tail -n 1)

# One pattern for each value, so the reply cannot add another line to the environment file.
endpoint=$(sed -nE 's/.*"endpoint": "(https:\/\/[A-Za-z0-9.-]+)".*/\1/p' <<<"$credential")
token=$(sed -nE 's/.*"token": "([A-Za-z0-9._-]+)".*/\1/p' <<<"$credential")
if [ -z "$endpoint" ] || [ -z "$token" ]; then
	echo "Central gave no Datum token" >&2
	exit 1
fi

install -m 640 -g vector /dev/null /etc/vector/datum.env.next
printf 'DATUM_ENDPOINT=%s\nDATUM_TOKEN=%s\n' "$endpoint" "$token" > /etc/vector/datum.env.next
mv /etc/vector/datum.env.next /etc/vector/datum.env
systemctl try-restart vector
