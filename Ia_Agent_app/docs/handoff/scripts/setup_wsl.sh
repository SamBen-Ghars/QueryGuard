#!/usr/bin/env bash
# Installe Python (venv), PostgreSQL et Ollama dans Ubuntu (WSL) pour Ia_Agent_app.
# A lancer avec : sudo bash setup_wsl.sh
set -euo pipefail

PROJ="/mnt/c/Users/Semah/Desktop/Test Projects/Ia_Agent_app/Ia_Agent_app"

if [ "$(id -u)" -ne 0 ]; then echo "Lancez ce script avec sudo."; exit 1; fi

echo "== Paquets systeme =="
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  python3-venv python3-dev python3-pip build-essential libpq-dev \
  postgresql postgresql-contrib curl zstd

echo "== Demarrage de PostgreSQL =="
service postgresql start

# Mot de passe lu depuis le .env (retire CR Windows et guillemets eventuels)
PW="$(grep -E '^\s*DB_PASSWORD\s*=' "$PROJ/.env" | head -1 | cut -d= -f2- | tr -d '\r' | sed -E 's/^\s+|\s+$//g; s/^"(.*)"$/\1/; s/^'"'"'(.*)'"'"'$/\1/')"
if [ -z "$PW" ]; then echo "DB_PASSWORD introuvable dans .env"; exit 1; fi

echo "== Mot de passe de l'utilisateur postgres (repris du .env) =="
echo "ALTER USER postgres PASSWORD :'pw';" | sudo -u postgres psql -v ON_ERROR_STOP=1 -v pw="$PW" -q

echo "== Base metier Odoo 'sofabi' (vide) =="
if ! sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='sofabi'" | grep -q 1; then
  sudo -u postgres createdb sofabi && echo "[OK] sofabi creee"
else
  echo "[OK] sofabi existe deja"
fi

echo "== Ollama (installeur officiel ollama.com) =="
if ! command -v ollama >/dev/null 2>&1; then
  curl -fsSL https://ollama.com/install.sh | sh
else
  echo "[OK] Ollama deja installe"
fi

echo
echo "Termine. Revenez dans Claude et dites que c'est fait."
