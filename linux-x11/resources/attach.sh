#!/bin/bash
# TmuxManager console wrapper for Linux X11 + WezTerm.
# Usage: attach.sh <entry-uuid>
#
# Owns one WezTerm window for one configured entry: runs local or remote tmux, writes a
# state file so the app knows the window is alive, and reconnects on SIGUSR1.

set -u

ENTRY_ID="${1:-}"
if [ -z "$ENTRY_ID" ]; then
    echo "attach.sh: missing entry id" >&2
    exit 64
fi

if [ -n "${TMUX_MANAGER_DIR:-}" ]; then
    SUPPORT="$TMUX_MANAGER_DIR"
elif [ -n "${XDG_DATA_HOME:-}" ]; then
    SUPPORT="$XDG_DATA_HOME/tmux-manager"
else
    SUPPORT="$HOME/.local/share/tmux-manager"
fi

ENV_FILE="$SUPPORT/env/$ENTRY_ID.sh"
STATE_FILE="$SUPPORT/state/$ENTRY_ID.json"
LOG_FILE="$SUPPORT/log.txt"

RESET_SEQ=$'\033[0m\033[?1l\033>\033[?1000l\033[?1002l\033[?1003l\033[?1004l\033[?1006l\033[?1015l\033[?2004l\033[?1049l\033[?25h'

CLIENT_PID=""
RECONNECT_REQUESTED=0
STARTED_AT=$(date +%s)

log() {
    printf '%s [%s] %s\n' "$(date -u +%FT%TZ)" "$ENTRY_ID" "$*" >>"$LOG_FILE" 2>/dev/null || true
    if [ -f "$LOG_FILE" ]; then
        local size
        size=$(stat -c%s "$LOG_FILE" 2>/dev/null || echo 0)
        if [ "$size" -gt 1000000 ]; then
            mv -f "$LOG_FILE" "$LOG_FILE.1" 2>/dev/null || true
        fi
    fi
}

say() {
    printf '%s\n' "$*"
    log "$*"
}

json_string_or_null() {
    if [ -z "${1:-}" ]; then
        printf 'null'
    else
        local escaped="${1//\\/\\\\}"
        escaped="${escaped//\"/\\\"}"
        printf '"%s"' "$escaped"
    fi
}

write_state() {
    # Keep the existing ssh_pid field for either ssh or the local tmux client.
    local tmp
    mkdir -p "$SUPPORT/state" 2>/dev/null || true
    tmp="$SUPPORT/state/.$ENTRY_ID.$$.tmp"
    printf '{"entry_id":%s,"wrapper_pid":%s,"ssh_pid":%s,"window_class":%s,"wezterm_pane_id":%s,"tty":%s,"started_at":%s}\n' \
        "$(json_string_or_null "$ENTRY_ID")" \
        "$$" \
        "${CLIENT_PID:-null}" \
        "$(json_string_or_null "${WINDOW_CLASS:-}")" \
        "$(json_string_or_null "${WEZTERM_PANE_ID:-}")" \
        "$(json_string_or_null "${TTY_NAME:-}")" \
        "$STARTED_AT" >"$tmp" 2>/dev/null && mv -f "$tmp" "$STATE_FILE" 2>/dev/null
}

remove_state() {
    # Only remove the file when it still describes this wrapper: a newer wrapper
    # for the same entry may already have replaced it.
    if [ -f "$STATE_FILE" ] && grep -q "\"wrapper_pid\":$$," "$STATE_FILE" 2>/dev/null; then
        rm -f "$STATE_FILE"
    fi
}

reset_terminal() {
    stty sane 2>/dev/null || true
    printf '%s' "$RESET_SEQ"
}

kill_client() {
    if [ -n "$CLIENT_PID" ]; then
        kill -9 "$CLIENT_PID" 2>/dev/null || true
        CLIENT_PID=""
    fi
}

on_usr1() {
    RECONNECT_REQUESTED=1
    kill_client
}

on_hup() {
    log "terminal hung up"
    kill_client
    remove_state
    exit 0
}

on_term() {
    log "terminated"
    kill_client
    remove_state
    exit 0
}

on_exit() {
    kill_client
    remove_state
}

trap on_usr1 USR1
trap on_hup HUP
trap on_term TERM
trap on_exit EXIT

has_tty() {
    (: </dev/tty >/dev/tty) 2>/dev/null
}

TTY_DEV=$(tty 2>/dev/null || true)
TTY_NAME=${TTY_DEV#/dev/}
WINDOW_CLASS="${TMUX_MANAGER_WINDOW_CLASS:-}"
WEZTERM_PANE_ID="${WEZTERM_PANE:-}"
SSH_BIN="${TMUX_MANAGER_SSH_BIN:-/usr/bin/ssh}"

log "wrapper start pid=$$ ppid=$PPID tty=${TTY_NAME:-none} pane=${WEZTERM_PANE_ID:-none}"

while :; do
    RECONNECT_REQUESTED=0
    if [ ! -r "$ENV_FILE" ]; then
        say "This entry is no longer configured. Closing."
        exit 0
    fi
    # shellcheck disable=SC1090
    if ! . "$ENV_FILE"; then
        say "Cannot read entry configuration. Closing."
        exit 0
    fi

    if ! [[ "$SESSION" =~ ^[A-Za-z0-9_.-]+$ ]]; then
        say "Invalid tmux session name: $SESSION"
        exit 65
    fi

    # The managed window formatter reads this user variable instead of the
    # program's OSC title. Base64 keeps names safe inside the escape.
    printf '\033]1337;SetUserVar=tmux_manager_title=%s\007' \
        "$(printf '%s' "$DISPLAY_NAME" | base64 -w 0)"

    TMUX_ARGS=( new-session -A )
    if [ "${DETACH_OTHER_CLIENTS:-0}" = "1" ]; then
        TMUX_ARGS+=( -D )
    fi
    TMUX_ARGS+=( -s "$SESSION" )

    if [ "${IS_LOCAL:-0}" = "1" ]; then
        CLIENT=tmux
        # tmux 3.7 accepts dots in new names, but -A can parse them as pane
        # separators on reattach. Use an explicit session target in that case.
        if [[ "$SESSION" == *.* ]] && "${LOCAL_TMUX[@]}" has-session -t "=$SESSION:" 2>/dev/null; then
            TMUX_ARGS=( attach-session )
            if [ "${DETACH_OTHER_CLIENTS:-0}" = "1" ]; then
                TMUX_ARGS+=( -d )
            fi
            TMUX_ARGS+=( -t "=$SESSION:" )
        fi
        log "connect local session=$SESSION tmux=$TMUX_PATH"
        printf 'opening local tmux session %s\n' "$SESSION"
        # tmux needs the real terminal open read-write, not /dev/tty.
        if [ -t 0 ]; then
            "${LOCAL_TMUX[@]}" "${TMUX_ARGS[@]}" <>"$TTY_DEV" >&0 2>&0 &
        else
            "${LOCAL_TMUX[@]}" "${TMUX_ARGS[@]}" &
        fi
    else
        CLIENT=ssh
        SSH_OPTS=( -o ServerAliveInterval=30 -o ServerAliveCountMax=20 -o ConnectTimeout=10 )
        SSH_OPTS+=( "${EXTRA_SSH_OPTS[@]}" )
        printf -v REMOTE_CMD '%q ' "$TMUX_PATH" "${TMUX_ARGS[@]}"
        REMOTE_CMD=${REMOTE_CMD% }
        log "connect host=$HOST session=$SESSION cmd=$REMOTE_CMD"
        printf 'connecting to %s (tmux session %s)\n' "$HOST" "$SESSION"
        if has_tty; then
            "$SSH_BIN" -t "${SSH_OPTS[@]}" "$HOST" "$REMOTE_CMD" </dev/tty >/dev/tty 2>&1 &
        else
            "$SSH_BIN" -t "${SSH_OPTS[@]}" "$HOST" "$REMOTE_CMD" &
        fi
    fi
    CLIENT_PID=$!
    write_state

    wait "$CLIENT_PID"
    RC=$?
    CLIENT_PID=""
    write_state
    reset_terminal

    if [ "$RECONNECT_REQUESTED" = "1" ]; then
        log "reconnect requested by app"
        printf 'reconnecting...\n'
        continue
    fi

    case "$RC" in
        0)
            log "$CLIENT exited 0 (detached or session ended)"
            exit 0
            ;;
        137|143)
            log "$CLIENT exited $RC (killed) - reconnecting"
            printf 'reconnecting...\n'
            continue
            ;;
        *)
            log "$CLIENT exited $RC"
            if [ "$CLIENT" = tmux ] && [ "$RC" = 127 ]; then
                printf '\nLocal tmux not found (%s). Install tmux or set the tmux path.\n' "$TMUX_PATH"
            else
                printf '\n%s exited with status %s.\n' "$CLIENT" "$RC"
            fi
            printf '[Enter] retry   [Ctrl-C] close window\n'
            while [ "${RECONNECT_REQUESTED}" = "0" ]; do
                if has_tty; then
                    if read -r -t 1 _ </dev/tty 2>/dev/null; then
                        break
                    fi
                else
                    sleep 1
                fi
            done
            continue
            ;;
    esac
done
