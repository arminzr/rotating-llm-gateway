#!/usr/bin/env bash
# Rotating LLM Gateway installer
# Usage: sudo bash install.sh          (installs to /opt/rotating-llm-gateway)
# Override dir: INSTALL_DIR=/srv/rlg sudo -E bash install.sh
set -e
INSTALL_DIR="${INSTALL_DIR:-/opt/rotating-llm-gateway}"
SERVICE=rotating-llm-gateway

cd "$(dirname "$0")"
mkdir -p "$INSTALL_DIR"
cp -r app tests systemd requirements.txt README.md LICENSE .env.example "$INSTALL_DIR"/ 2>/dev/null || true

cd "$INSTALL_DIR"
python3 -m venv .venv 2>/dev/null || { apt-get update -qq && apt-get install -y python3-venv; python3 -m venv .venv; }
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
mkdir -p config

if [ ! -f .env ]; then
  KEY=$(openssl rand -hex 24 2>/dev/null || head -c 24 /dev/urandom | xxd -p)
  cp .env.example .env
  sed -i "s/GATEWAY_API_KEY=change-me/GATEWAY_API_KEY=$KEY/" .env
fi

sed "s|/opt/rotating-llm-gateway|$INSTALL_DIR|g" systemd/$SERVICE.service > /etc/systemd/system/$SERVICE.service
systemctl daemon-reload
systemctl enable --now $SERVICE
sleep 2
systemctl is-active $SERVICE

PORT=$(grep LISTEN_PORT .env | cut -d= -f2 | tr -d ' ')
echo
echo "Gateway is up:  http://127.0.0.1:${PORT:-8893}/health"
echo "API key:        $(grep GATEWAY_API_KEY .env)"
echo "Next: put a reverse proxy (nginx/caddy) with TLS in front and add proxy IPs via /admin/proxies."
