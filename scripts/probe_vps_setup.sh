#!/usr/bin/env bash
# Probe VPS bootstrap — run on the fresh Ubuntu 22.04 Lightsail instance as ubuntu user.
# Usage: bash probe_vps_setup.sh '<shared-secret>'
set -euo pipefail

SECRET="${1:?usage: probe_vps_setup.sh <shared-secret>}"

sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-dnspython ufw > /dev/null

sudo mkdir -p /opt/mailprobe
sudo cp "$(dirname "$0")/probe_daemon.py" /opt/mailprobe/probe_daemon.py

# firewall: SSH + probe port only; probe port restricted to the main server's IP
sudo ufw --force reset > /dev/null
sudo ufw default deny incoming > /dev/null
sudo ufw default allow outgoing > /dev/null
sudo ufw allow ssh > /dev/null
sudo ufw allow from 3.135.107.147 to any port 8787 proto tcp > /dev/null
sudo ufw --force enable > /dev/null

sudo tee /etc/systemd/system/mailprobe.service > /dev/null <<UNIT
[Unit]
Description=Mailbox probe daemon
After=network-online.target

[Service]
Environment=PROBE_SECRET=${SECRET}
Environment=PROBE_PORT=8787
Environment=PROBE_TIMEOUT=9
ExecStart=/usr/bin/python3 /opt/mailprobe/probe_daemon.py
Restart=always
RestartSec=3
User=nobody

[Install]
WantedBy=multi-user.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now mailprobe
sleep 1
systemctl is-active mailprobe && echo "mailprobe daemon active"
