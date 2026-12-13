#!/usr/bin/env bash
# Set up (or update) the backend on a fresh Ubuntu 22.04/24.04 VM, for example Oracle Cloud "Always Free".
# Run on the VM as a user with sudo:
#
#   curl -fsSL https://raw.githubusercontent.com/n21jindal-maker/CapstoneProject/main/scripts/oracle/setup.sh -o setup.sh
#   sudo bash setup.sh                       # HTTPS name defaults to <public-ip>.sslip.io
#   sudo DOMAIN=api.example.com bash setup.sh
#
# Safe to run again: it pulls the latest code, reinstalls dependencies and restarts the service. It never overwrites
# /etc/groww/backend.env, so HASH_SECRET and API_TOKEN stay the same. Docs/oracle-vm-deployment.md explains each step.
set -euo pipefail

REPO="${REPO:-https://github.com/n21jindal-maker/CapstoneProject.git}"
BRANCH="${BRANCH:-main}"
APP_DIR=/opt/groww
DATA_DIR=/var/lib/groww
ENV_FILE=/etc/groww/backend.env
SVC_USER=groww

[ "$(id -u)" -eq 0 ] || { echo "Run with sudo."; exit 1; }

echo "==> Packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
apt-get install -y git curl ca-certificates build-essential sqlite3 debian-keyring debian-archive-keyring apt-transport-https gpg
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' >/etc/apt/sources.list.d/caddy-stable.list
  apt-get update -y && apt-get install -y caddy
fi

# The embedding model needs about 700 MB; a small VM gets swap so a spike does not kill the service.
if [ "$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)" -lt 3500 ] && ! swapon --show | grep -q .; then
  echo "==> Adding 2 GB swap"
  fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
  grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
fi

echo "==> Service user and folders"
id "$SVC_USER" >/dev/null 2>&1 || useradd --system --create-home --home-dir "/home/$SVC_USER" --shell /usr/sbin/nologin "$SVC_USER"
mkdir -p "$DATA_DIR" /etc/groww /var/backups/groww
chown -R "$SVC_USER:$SVC_USER" "$DATA_DIR" /var/backups/groww

echo "==> Code"
if [ -d "$APP_DIR/.git" ]; then
  git -C "$APP_DIR" fetch origin "$BRANCH" && git -C "$APP_DIR" reset --hard "origin/$BRANCH"
else
  git clone --branch "$BRANCH" "$REPO" "$APP_DIR"
fi
chown -R "$SVC_USER:$SVC_USER" "$APP_DIR"

echo "==> Python 3.12 and dependencies (uv installs the Python the lockfile was built for)"
sudo -u "$SVC_USER" bash -c "
  set -euo pipefail
  command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH=\$HOME/.local/bin:\$PATH
  cd '$APP_DIR'
  [ -d .venv ] || uv venv --python \"\$(cat .python-version)\" .venv
  uv pip install --python .venv/bin/python -r requirements.lock
"

echo "==> Settings file (created once)"
if [ ! -f "$ENV_FILE" ]; then
  gen() { python3 -c "import secrets; print(secrets.token_urlsafe(48))"; }
  cat >"$ENV_FILE" <<ENV
APP_ENV=production
HOST=127.0.0.1
PORT=8000
DATABASE_URL=sqlite+aiosqlite:///$DATA_DIR/groww_loop.db
CHROMA_PERSIST_DIR=$DATA_DIR/chroma_db
LLM_USAGE_FILE=$DATA_DIR/llm_usage.json
EMBEDDING_CACHE_DIR=$APP_DIR/.model_cache
EMBEDDING_LOCAL_FILES_ONLY=true
REQUIRE_MODEL_READY=true
API_TOKEN=$(gen)
HASH_SECRET=$(gen)
LLM_PROVIDER=openai
OPENAI_API_KEY=
OPENAI_BASE_URL=https://api.groq.com/openai/v1
OPENAI_LLM_MODEL=openai/gpt-oss-120b
PULSE_LLM_PROVIDER=gemini
PULSE_LLM_MODEL=gemini-3.6-flash
GEMINI_API_KEY=
MCP_SERVER_URL=
GOOGLE_DOCS_DOCUMENT_ID=
GMAIL_DRAFT_TO=
ENV
  chmod 600 "$ENV_FILE"; chown "$SVC_USER:$SVC_USER" "$ENV_FILE"
  NEW_ENV=1
fi

echo "==> Embedding model (downloaded now, never on a request)"
sudo -u "$SVC_USER" bash -c "set -a; . '$ENV_FILE'; set +a; cd '$APP_DIR' && EMBEDDING_LOCAL_FILES_ONLY=false .venv/bin/python scripts/prefetch_model.py"

echo "==> systemd service"
cat >/etc/systemd/system/groww.service <<UNIT
[Unit]
Description=Groww support and product intelligence loop (backend)
After=network-online.target
Wants=network-online.target

[Service]
User=$SVC_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
Environment=PATH=$APP_DIR/.venv/bin:/usr/local/bin:/usr/bin:/bin
ExecStart=/bin/sh scripts/start.sh
Restart=on-failure
RestartSec=5
# A deploy or restart gives a running pipeline time to stop cleanly.
TimeoutStopSec=60

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload && systemctl enable groww >/dev/null && systemctl restart groww

echo "==> HTTPS (Caddy)"
PUBLIC_IP="$(curl -fsS https://api.ipify.org || true)"
if [ -z "${DOMAIN:-}" ]; then
  [ -n "$PUBLIC_IP" ] || { echo "Could not find the public IP; pass DOMAIN=..."; exit 1; }
  DOMAIN="$(echo "$PUBLIC_IP" | tr . -).sslip.io"   # a free name that resolves to the IP, so Let's Encrypt can issue a certificate
fi
cat >/etc/caddy/Caddyfile <<CADDY
$DOMAIN {
    reverse_proxy 127.0.0.1:8000
}
CADDY
systemctl restart caddy

echo "==> Firewall (Ubuntu images on Oracle block 80/443 by default)"
for port in 80 443; do
  iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null || iptables -I INPUT 1 -p tcp --dport "$port" -j ACCEPT
done
command -v netfilter-persistent >/dev/null || apt-get install -y iptables-persistent
netfilter-persistent save >/dev/null 2>&1 || true

echo "==> Daily backup (03:00, keeps 14)"
cat >/etc/cron.d/groww-backup <<CRON
0 3 * * * $SVC_USER sqlite3 $DATA_DIR/groww_loop.db ".backup '/var/backups/groww/db-\$(date +\%F).sqlite'" && tar -czf /var/backups/groww/chroma-\$(date +\%F).tgz -C $DATA_DIR chroma_db && find /var/backups/groww -type f -mtime +14 -delete
CRON

echo
echo "Waiting for the backend to be ready..."
for _ in $(seq 1 40); do
  curl -fsS http://127.0.0.1:8000/healthz >/dev/null 2>&1 && READY=1 && break
  sleep 3
done

TOKEN="$(grep '^API_TOKEN=' "$ENV_FILE" | cut -d= -f2-)"
echo "-----------------------------------------------------------------"
[ "${READY:-0}" = 1 ] && echo "Backend is up: $(curl -s http://127.0.0.1:8000/healthz)" || echo "Backend not ready yet: journalctl -u groww -n 80"
echo "BACKEND_URL = https://$DOMAIN"
if [ "${NEW_ENV:-0}" = 1 ]; then
  echo "API_TOKEN   = $TOKEN      (put it in Vercel and the GitHub secret; it is also in $ENV_FILE)"
  echo
  echo "Next: sudo nano $ENV_FILE   # fill in OPENAI_API_KEY, GEMINI_API_KEY, MCP_SERVER_URL, GOOGLE_DOCS_DOCUMENT_ID, GMAIL_DRAFT_TO"
  echo "      sudo systemctl restart groww"
fi
echo "Also open ports 80 and 443 in the Oracle console (Networking > VCN > Security List > Ingress rules)."
echo "-----------------------------------------------------------------"
