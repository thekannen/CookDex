#!/usr/bin/env bash
set -euo pipefail

# Runs as root first to make the mounted folders writable, then drops to the
# app user and starts the web UI. Everything else (tasks, schedules,
# automations) is run by the web UI itself.
WRITABLE_DIRS=(/app/configs /app/cache /app/logs /app/reports)

if [ "$(id -u)" = "0" ]; then
  for dir in "${WRITABLE_DIRS[@]}"; do
    mkdir -p "$dir"
    # Bind mounts often arrive owned by root. Only walk a folder when it is
    # not already the app user's, so a large cache doesn't slow every start.
    if [ "$(stat -c %U "$dir")" != "app" ]; then
      chown -R app:app "$dir" 2>/dev/null || true
    fi
    if ! gosu app sh -c "touch '$dir/.write_test' && rm -f '$dir/.write_test'" 2>/dev/null; then
      echo "[warn] CookDex cannot write to $dir. Check the ownership of that folder on the host."
    fi
  done

  # Earlier versions copied the SSH keys to /tmp/.ssh-app, in the
  # container's writable layer. Remove any copy left behind.
  rm -rf /tmp/.ssh-app

  # SSH keys for Direct DB are mounted read-only at /app/.ssh. CookDex reads
  # them where they are when the app user can. When it can't (a key owned by
  # root with mode 600 is the usual case), they are copied to a memory-only
  # folder the app user owns, gone when the container stops; nothing is
  # written to disk. Python's SSH_KEY_DIRS (db_client.py) lists both.
  if [ -d /app/.ssh ]; then
    SSH_DIR="/app/.ssh"
    # shellcheck disable=SC2016  # expanded by the app user's shell, not this one
    # A folder the app user can't open or list counts as unreadable too: its
    # glob wouldn't expand, so the loop alone would pass it.
    if ! gosu app sh -c '[ -x /app/.ssh ] && [ -r /app/.ssh ] || exit 1
        for k in /app/.ssh/*; do [ ! -f "$k" ] || [ -r "$k" ] || exit 1; done'; then
      SSH_DIR="/dev/shm/cookdex-ssh"
      rm -rf "$SSH_DIR"
      if (umask 077 && mkdir -p "$SSH_DIR" && cp -a /app/.ssh/. "$SSH_DIR/") 2>/dev/null; then
        chown -R app:app "$SSH_DIR" 2>/dev/null || true
        find "$SSH_DIR" -type f -exec chmod 600 {} \; 2>/dev/null || true
        chmod 700 "$SSH_DIR"
      else
        rm -rf "$SSH_DIR"
        SSH_DIR="/app/.ssh"
        echo "[warn] CookDex can't read the SSH key in /app/.ssh. Make it readable by uid $(id -u app), for example with chmod 644."
      fi
    fi
    export HOME="/tmp/app-home"
    mkdir -p "$HOME"
    chown app:app "$HOME"
    ln -sfn "$SSH_DIR" "$HOME/.ssh"
  fi

  exec gosu app "$0" "$@"
fi

if [ -n "${TASK:-}" ] && [ "${TASK}" != "webui-server" ]; then
  echo "[warn] TASK=${TASK} is no longer supported and was ignored; starting the web UI." \
       "Run tasks from Tools or Automations instead."
fi

exec python -m cookdex.webui_server.main "$@"
