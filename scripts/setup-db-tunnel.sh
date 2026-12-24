#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────
# CookDex Direct DB Tunnel Setup Wizard
#
# Run this on the machine where CookDex's Docker container lives.
# It generates an SSH key, copies it to your Mealie host, enables
# the volume mount in compose.yaml, configures the SSH settings
# in CookDex, and restarts the container.
#
# Usage:  docker cp cookdex:/app/scripts/setup-db-tunnel.sh /tmp/setup-db-tunnel.sh && bash /tmp/setup-db-tunnel.sh
# ─────────────────────────────────────────────────────────────────
set -euo pipefail

# ── Colors ──────────────────────────────────────────────────────
BOLD='\033[1m'
DIM='\033[2m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
CYAN='\033[0;36m'
RED='\033[0;31m'
RESET='\033[0m'

info()  { echo -e "${CYAN}[info]${RESET}  $*"; }
ok()    { echo -e "${GREEN}[ok]${RESET}    $*"; }
warn()  { echo -e "${YELLOW}[warn]${RESET}  $*"; }
err()   { echo -e "${RED}[error]${RESET} $*"; }
step()  { echo -e "\n${BOLD}── Step $1 ──${RESET}"; }

KEY_NAME="cookdex_mealie"
KEY_PATH="$HOME/.ssh/$KEY_NAME"
CONTAINER_KEY_PATH="/app/.ssh/$KEY_NAME"
DEFAULT_SSH_USER="cookdex-tunnel"
DB_PORT=5432
# What the key may do on the Mealie host: forward to the database port, and no
# terminal, agent or X11. Both names are listed because sshd compares them as
# text, and CookDex may ask for either. "restrict" doesn't stop commands, so
# the user itself should have no special rights.
KEY_OPTIONS="restrict,port-forwarding,permitopen=\"127.0.0.1:$DB_PORT\",permitopen=\"localhost:$DB_PORT\""
COMPOSE_FILES=("compose.yaml" "compose.yml" "compose.ghcr.yml" "docker-compose.yaml" "docker-compose.yml")

# ── Find CookDex directory ──────────────────────────────────────
find_cookdex_dir() {
  for dir in "$(pwd)" "$HOME/cookdex" "/opt/cookdex" "/root/cookdex"; do
    for f in "${COMPOSE_FILES[@]}"; do
      if [ -f "$dir/$f" ]; then
        echo "$dir"
        return
      fi
    done
  done
  echo ""
}

find_compose_file() {
  local dir="$1"
  for f in "${COMPOSE_FILES[@]}"; do
    if [ -f "$dir/$f" ]; then
      echo "$dir/$f"
      return
    fi
  done
  echo ""
}

find_state_db() {
  local dir="$1"
  for path in "$dir/cache/webui/state.db" "$dir/cache/state.db"; do
    if [ -f "$path" ]; then
      echo "$path"
      return
    fi
  done
  echo ""
}

# Replace a file with what a filter (sed, awk) makes of it. Works the same
# with GNU and BSD tools (macOS has no "sed -i" without a suffix), and
# writing back over the file keeps its owner and permissions.
rewrite_file() {
  local file="$1"
  shift
  local tmp
  tmp="$(mktemp "${file}.XXXXXX")"
  if "$@" < "$file" > "$tmp"; then
    cat "$tmp" > "$file"
    rm -f "$tmp"
  else
    rm -f "$tmp"
    return 1
  fi
}

# The public half of the key, made from the private key when only that is there.
ensure_public_key() {
  local key="$1"
  if [ ! -f "${key}.pub" ]; then
    info "No ${key}.pub; making it from the private key..."
    ssh-keygen -y -f "$key" > "${key}.pub"
    ok "Created ${key}.pub"
  fi
}

# Mount the key into the container: uncomment a line naming it, or add one
# after the last /app volume.
add_key_volume() {
  local compose="$1"
  if grep -q "$KEY_NAME" "$compose" 2>/dev/null; then
    if grep -qE '^[[:space:]]*#.*'"$KEY_NAME" "$compose" 2>/dev/null; then
      info "Uncommenting SSH key volume in $compose..."
      rewrite_file "$compose" sed 's|^\([[:space:]]*\)#[[:space:]]*\(- .*'"$KEY_NAME"'.*\)|\1\2|'
      ok "Volume mount enabled"
    else
      ok "SSH key volume already enabled"
    fi
    return
  fi
  info "Adding SSH key volume to $compose..."
  local last_line indent
  last_line=$(grep -n '^[[:space:]]*-.*:/app/' "$compose" | tail -1 | cut -d: -f1)
  if [ -n "$last_line" ]; then
    indent=$(sed -n "${last_line}p" "$compose" | sed 's/^\([[:space:]]*\).*/\1/')
    rewrite_file "$compose" awk -v n="$last_line" -v line="${indent}- ${KEY_PATH}:${CONTAINER_KEY_PATH}:ro" \
      '{ print } NR == n { print line }'
    ok "Volume mount added"
  else
    warn "Could not find volumes section. Add this line manually under volumes:"
    echo "      - ${KEY_PATH}:${CONTAINER_KEY_PATH}:ro"
  fi
}

# Whether the key can really forward to the database port. The login alone
# doesn't tell: some systems (Alpine) turn forwarding off for everyone.
check_forwarding() {
  local target="$1" said
  # Keeps what ssh says and drops what the database sends.
  if said="$(ssh -i "$KEY_PATH" -o BatchMode=yes -o ConnectTimeout=5 -W "localhost:$DB_PORT" "$target" \
    2>&1 >/dev/null </dev/null)"; then
    ok "The key can reach port $DB_PORT"
    return 0
  fi
  case "$said" in
    *"administratively prohibited"*)
      err "$target can log in, but the SSH server there doesn't allow forwarding, which the tunnel needs."
      echo "      On the Mealie host, set this in /etc/ssh/sshd_config, restart the SSH server, then run this script again:"
      echo "      AllowTcpForwarding yes"
      return 1
      ;;
    *"open failed"*)
      warn "Forwarding is allowed, but nothing answers on localhost:$DB_PORT there. Check that Mealie's database"
      echo "      is running and that its port is published on the Mealie host."
      ;;
    *) warn "Couldn't check that the key can reach port $DB_PORT: ${said:-ssh gave no reason}" ;;
  esac
}

# tests/test_setup_db_tunnel.py sources the script for the functions above.
if [ "${COOKDEX_TUNNEL_FUNCTIONS_ONLY:-}" = 1 ]; then
  return 0
fi

# ── Welcome ─────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}╔══════════════════════════════════════════════════════╗${RESET}"
echo -e "${BOLD}║       CookDex Direct DB Tunnel Setup Wizard         ║${RESET}"
echo -e "${BOLD}╚══════════════════════════════════════════════════════╝${RESET}"
echo ""
echo -e "This wizard sets up an SSH tunnel so CookDex can connect"
echo -e "to your Mealie database directly for fast bulk operations."
echo ""
echo -e "${DIM}Run this on the machine where CookDex Docker runs.${RESET}"
echo ""

# ── Locate CookDex ──────────────────────────────────────────────
COOKDEX_DIR="$(find_cookdex_dir)"
if [ -z "$COOKDEX_DIR" ]; then
  echo -e -n "Where is your CookDex directory? ${DIM}(e.g. /root/cookdex)${RESET}: "
  read -r COOKDEX_DIR
  COOKDEX_DIR="${COOKDEX_DIR/#\~/$HOME}"
fi

COMPOSE_FILE="$(find_compose_file "$COOKDEX_DIR")"
if [ -z "$COMPOSE_FILE" ]; then
  err "No compose file found in $COOKDEX_DIR"
  exit 1
fi

ok "Found CookDex at ${BOLD}$COOKDEX_DIR${RESET}"

# ── Step 1: Collect Mealie host info ────────────────────────────
step "1/5: Mealie Host Info"
echo ""
echo -e "Enter the ${BOLD}IP address${RESET} or hostname of the machine running Mealie."
echo -e "${DIM}This is the server CookDex will SSH into to read the database.${RESET}"
echo ""
echo -e -n "${BOLD}Mealie host IP:${RESET} "
read -r MEALIE_HOST

if [ -z "$MEALIE_HOST" ]; then
  err "Mealie host is required."
  exit 1
fi

echo ""
echo -e "Enter the ${BOLD}SSH username${RESET} on that machine."
echo -e "${DIM}Use a user made only for this, with no sudo and not in the docker group.${RESET}"
echo -e "${DIM}To create one, run these on the Mealie host:${RESET}"
echo ""
echo "      sudo useradd --create-home --shell /bin/sh $DEFAULT_SSH_USER"
echo "      sudo passwd $DEFAULT_SSH_USER"
echo ""
echo -e -n "${BOLD}SSH user${RESET} ${DIM}(default: $DEFAULT_SSH_USER)${RESET}: "
read -r SSH_USER
SSH_USER="${SSH_USER:-$DEFAULT_SSH_USER}"

ok "Will connect as ${BOLD}$SSH_USER@$MEALIE_HOST${RESET}"

# ── Step 2: SSH Key ─────────────────────────────────────────────
step "2/5: SSH Key"

if [ -f "$KEY_PATH" ]; then
  ok "SSH key already exists at $KEY_PATH"
else
  info "Generating SSH key..."
  mkdir -p "$HOME/.ssh"
  chmod 700 "$HOME/.ssh"
  ssh-keygen -t ed25519 -f "$KEY_PATH" -N "" -q
  ok "Created $KEY_PATH"
fi
ensure_public_key "$KEY_PATH"

echo ""
info "Copying public key to $SSH_USER@$MEALIE_HOST..."
echo -e "${DIM}You may be asked for $SSH_USER's password.${RESET}"
echo ""

# ssh-copy-id can't add options, so the line is written here. Any earlier line
# for this key is replaced: sshd uses the first one that matches.
AUTH_LINE="$KEY_OPTIONS $(cat "${KEY_PATH}.pub")"
read -r _ KEY_BLOB KEY_COMMENT < "${KEY_PATH}.pub"
REMOTE_INSTALL="umask 077; mkdir -p ~/.ssh && cd ~/.ssh && touch authorized_keys \
  && { grep -vF '$KEY_BLOB' authorized_keys > authorized_keys.cookdex; [ \$? -le 1 ]; } \
  && cat >> authorized_keys.cookdex && cat authorized_keys.cookdex > authorized_keys \
  && rm authorized_keys.cookdex && chmod 700 . && chmod 600 authorized_keys"

if printf '%s\n' "$AUTH_LINE" | ssh -i "$KEY_PATH" "$SSH_USER@$MEALIE_HOST" "$REMOTE_INSTALL"; then
  ok "Public key installed (limited to port $DB_PORT)"
else
  err "Could not install the key. Add this line to ~$SSH_USER/.ssh/authorized_keys on the Mealie host, then run this script again:"
  echo "      $AUTH_LINE"
  exit 1
fi

if [ "$SSH_USER" != "root" ]; then
  echo -e "${DIM}Earlier versions of this script used root. If you ran one, remove the${RESET}"
  echo -e "${DIM}'$KEY_COMMENT' key from /root/.ssh/authorized_keys on the Mealie host.${RESET}"
fi

echo ""
info "Verifying passwordless SSH..."
if ssh -i "$KEY_PATH" -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=5 \
    "$SSH_USER@$MEALIE_HOST" "echo OK" >/dev/null 2>&1; then
  ok "SSH connection verified"
else
  err "SSH verification failed. Check that the key was copied correctly."
  exit 1
fi
check_forwarding "$SSH_USER@$MEALIE_HOST" || exit 1

# ── Step 3: Volume mount ────────────────────────────────────────
step "3/5: Docker Volume Mount"

add_key_volume "$COMPOSE_FILE"

# ── Step 4: Save settings to CookDex ───────────────────────────
step "4/5: Configure CookDex Settings"

STATE_DB="$(find_state_db "$COOKDEX_DIR")"
SETTINGS_SAVED=false

if [ -n "$STATE_DB" ]; then
  # Try sqlite3 CLI first, then fall back to docker exec with Python
  if command -v sqlite3 >/dev/null 2>&1; then
    NOW="$(date -u +%Y-%m-%dT%H:%M:%S)Z"
    sqlite3 "$STATE_DB" <<SQL
INSERT INTO app_settings(key, value_json, updated_at) VALUES('MEALIE_DB_SSH_HOST', '"$MEALIE_HOST"', '$NOW')
  ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at;
INSERT INTO app_settings(key, value_json, updated_at) VALUES('MEALIE_DB_SSH_USER', '"$SSH_USER"', '$NOW')
  ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at;
INSERT INTO app_settings(key, value_json, updated_at) VALUES('MEALIE_DB_SSH_KEY', '"$CONTAINER_KEY_PATH"', '$NOW')
  ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at;
SQL
    SETTINGS_SAVED=true
    ok "SSH settings saved to CookDex"
  fi
fi

if [ "$SETTINGS_SAVED" = false ]; then
  # Fall back to docker exec — works even without sqlite3 on the host
  if docker exec cookdex python3 -c "
from pathlib import Path
from cookdex.webui_server.state import StateStore
s = StateStore(db_path=Path('/app/cache/webui/state.db'))
s.set_settings({
    'MEALIE_DB_SSH_HOST': '$MEALIE_HOST',
    'MEALIE_DB_SSH_USER': '$SSH_USER',
    'MEALIE_DB_SSH_KEY': '$CONTAINER_KEY_PATH',
})
print('OK')
" 2>/dev/null | grep -q OK; then
    SETTINGS_SAVED=true
    ok "SSH settings saved to CookDex"
  fi
fi

if [ "$SETTINGS_SAVED" = false ]; then
  warn "Could not auto-configure settings. Set these in Settings > Direct DB:"
  echo "      SSH Tunnel Host: $MEALIE_HOST"
  echo "      SSH Tunnel User: $SSH_USER"
  echo "      SSH Key Path:    $CONTAINER_KEY_PATH"
fi

# ── Step 5: Restart container ───────────────────────────────────
step "5/5: Restart Container"

echo ""
echo -e "Ready to restart CookDex with the SSH key mounted."
echo -e -n "${BOLD}Restart now?${RESET} ${DIM}[Y/n]${RESET}: "
read -r RESTART_CONFIRM
RESTART_CONFIRM="${RESTART_CONFIRM:-y}"

if [[ "$RESTART_CONFIRM" =~ ^[Yy] ]]; then
  info "Restarting CookDex..."
  cd "$COOKDEX_DIR"
  if docker compose up -d cookdex 2>/dev/null; then
    ok "Container restarted"
  elif docker-compose up -d cookdex 2>/dev/null; then
    ok "Container restarted"
  else
    err "Failed to restart. Run 'docker compose up -d cookdex' manually."
  fi
else
  warn "Skipped restart. Run 'docker compose up -d cookdex' when ready."
fi

# ── Done ────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}╔══════════════════════════════════════════════════════╗${RESET}"
echo -e "${BOLD}║                    Setup Complete!                   ║${RESET}"
echo -e "${BOLD}╚══════════════════════════════════════════════════════╝${RESET}"
echo ""
echo -e "  ${BOLD}Last step:${RESET}"
echo ""
echo -e "  1. Open CookDex in your browser"
echo -e "  2. Go to ${BOLD}Settings${RESET} → Direct database → ${BOLD}Find and save over SSH${RESET}"
echo -e "  3. Click ${BOLD}Test connection${RESET} to confirm"
echo ""
echo -e "  ${DIM}Auto-detect reads Mealie's config over SSH, so it only works if"
echo -e "  $SSH_USER can read it. If it can't, enter the database details yourself.${RESET}"
echo ""
echo -e "  ${DIM}The key only reaches localhost:$DB_PORT on $MEALIE_HOST, so use localhost"
echo -e "  as the database host. For any other address or port, edit permitopen"
echo -e "  in $SSH_USER's authorized_keys (running this script again resets it).${RESET}"
echo ""
