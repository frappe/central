#!/bin/bash
# Installs the Datum agent on the machine that runs Central. Run it as root. It is safe to repeat.
#
# BENCH        The path of the bench, such as /home/frappe/pilot/benches/central.
# SITE         The Central site, such as dashboard.frappe.io.
# RESOURCE_ID  The name of this machine in Datum. Not "central", which the app uses.
set -euo pipefail

: "${BENCH:?BENCH is required}" "${SITE:?SITE is required}" "${RESOURCE_ID:?RESOURCE_ID is required}"

datum_commit=a08c5555f080ecf9ab969374e3891dafe8bffe55
installer_sha256=49c063c3acdde61a6a623031baa7300744b5f8dbbd5e680a3480bc62d1132dd7
source=$(dirname "$(realpath "$0")")
logs=$BENCH/logs

installer=$(mktemp)
trap 'rm -f "$installer"' EXIT
curl -fsSL -o "$installer" "https://raw.githubusercontent.com/frappe/datum/$datum_commit/datum_client/agent/install.sh"
echo "$installer_sha256  $installer" | sha256sum -c --quiet

# Vector gets these two files only. The group of the bench user would also open the site configuration.
# This is before the first start, because Vector sends all of a file that it finds later.
getent passwd vector > /dev/null || useradd --system --user-group --no-create-home --home-dir /var/lib/vector --shell /usr/sbin/nologin vector
setfacl -m u:vector:r "$logs/nginx-access.log" "$logs/monitor.json.log"
directory=$logs
while [ "$directory" != / ]; do
	setfacl -m u:vector:x "$directory"
	directory=$(dirname "$directory")
done

install -d -m 755 /etc/vector
install -m 755 "$source/refresh-token.sh" /usr/local/sbin/datum-refresh-token
cat > /etc/systemd/system/datum-refresh-token.service <<UNIT
[Unit]
Description=Get the Datum token of this machine from Central
Wants=network-online.target
After=network-online.target

[Service]
Type=oneshot
Environment="BENCH=$BENCH" "SITE=$SITE" "RESOURCE_ID=$RESOURCE_ID"
ExecStart=/usr/local/sbin/datum-refresh-token
Restart=on-failure
RestartSec=5min
UNIT
# A token lasts 2 days.
cat > /etc/systemd/system/datum-refresh-token.timer <<'UNIT'
[Unit]
Description=Get the Datum token of this machine from Central each 12 hours

[Timer]
OnCalendar=*-*-* 00/12:00:00
RandomizedDelaySec=30min
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
BENCH=$BENCH SITE=$SITE RESOURCE_ID=$RESOURCE_ID /usr/local/sbin/datum-refresh-token

# The info lines of SSH hold each login.
PRODUCT=central SEND_METRICS=false INFO_UNITS=ssh.service ROLE_ENVIRONMENT="BENCH_LOGS=$logs" \
	ROLE_CONFIG=$(cat "$source/web_logs.yaml") bash "$installer"
systemctl enable --quiet --now datum-refresh-token.timer
