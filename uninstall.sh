#!/usr/bin/env bash
#
# Remove everything halo created.
#
# This script deletes only files under $HOME, and only after you confirm.
# It never calls sudo. If it finds system files left by a pre-release build
# that wrote to /etc, it reports them with the exact commands to revert, and
# leaves them alone.
#
# Groups: the router service; the telemetry recorder, the studio's SwarmUI
# unit, desktop entries and halo's fish files (environment and tab
# completion); downloaded models; program files (scripts, desktop app,
# llama.cpp, whisper.cpp and stable-diffusion.cpp builds, the studio's
# ComfyUI and SwarmUI, the HF venv, bench and telemetry history, chats); configuration (settings, slots, profiles,
# API keys); the launcher on your PATH. Config that 'halo export --write'
# merged into other programs is listed, not removed.
#
#   bash uninstall.sh              # ask before each group
#   bash uninstall.sh --keep-models   # keep downloaded weights and LoRAs
#   bash uninstall.sh --dry-run    # show what would happen, change nothing
#
set -euo pipefail

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/halo"
DATA_DIR_EARLY="${XDG_DATA_HOME:-$HOME/.local/share}/halo"

# install.sh places this script inside $DATA_DIR, which this script removes.
# Bash reads scripts incrementally, so run from a copy in /tmp instead.
if [ "${HALO_UNINSTALL_RELOCATED:-0}" != "1" ]; then
  self="$(readlink -f "$0")"
  # $self is resolved, so compare it with the resolved data dir as well (it
  # may be a symlink to another disk).
  data_real="$(readlink -f "$DATA_DIR_EARLY" 2>/dev/null || printf '%s' "$DATA_DIR_EARLY")"
  case "$self" in
    "$DATA_DIR_EARLY"/*|"$data_real"/*)
      relocated="$(mktemp /tmp/halo-uninstall.XXXXXX)"
      cp "$self" "$relocated"
      chmod +x "$relocated"
      HALO_UNINSTALL_RELOCATED=1 exec "$relocated" "$@"
      ;;
  esac
fi
# Clean up the relocated copy on exit.
if [ "${HALO_UNINSTALL_RELOCATED:-0}" = "1" ]; then
  trap 'rm -f -- "$(readlink -f "$0")"' EXIT
fi
DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/halo"
MODEL_DIR="$DATA_DIR/models"
LORA_DIR="$DATA_DIR/loras"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE="halo-swap.service"
LAUNCHER="$HOME/.local/bin/halo"

DRY_RUN=0
KEEP_MODELS=0
for arg in "$@"; do
  case "$arg" in
    --dry-run)     DRY_RUN=1 ;;
    --keep-models) KEEP_MODELS=1 ;;
    # The comment block at the top is the help: printed up to its first code line.
    -h|--help)     awk 'NR > 2 && /^#/ { sub(/^# ?/, ""); print; next } NR > 2 { exit }' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then
  BOLD=$'\033[1m'; DIM=$'\033[2m'; RESET=$'\033[0m'
  YELLOW=$'\033[33m'; GREEN=$'\033[32m'
else
  BOLD=""; DIM=""; RESET=""; YELLOW=""; GREEN=""
fi

say()  { printf '%s==>%s %s\n' "$BOLD" "$RESET" "$*"; }
ok()   { printf '  %s[ ok ]%s %s\n' "$GREEN" "$RESET" "$*"; }
warn() { printf '  %s[warn]%s %s\n' "$YELLOW" "$RESET" "$*"; }
note() { printf '  %s%s%s\n' "$DIM" "$*" "$RESET"; }

# Human-readable size of a path, or "-" if absent (of its target, for a link).
size_of() {
  [ -e "$1" ] || { printf '%s' "-"; return 0; }
  du -sh -L "$1" 2>/dev/null | cut -f1
}

confirm() {
  [ "$DRY_RUN" -eq 0 ] || { note "(dry run: skipping)"; return 1; }
  printf '  Remove? [y/N] '
  local answer
  read -r answer || answer=""
  case "$answer" in [yY]|[yY][eE][sS]) return 0 ;; *) note "kept"; return 1 ;; esac
}

# Refuse to delete anything that is not clearly one of our own paths. This is
# an rm -rf script; a mangled XDG variable should stop it, not redirect it.
safe_target() {
  local path="$1"
  case "$path" in
    ""|/|/*/|"$HOME"|"$HOME"/) return 1 ;;
    */halo|*/halo/*|*/halo-swap.service|*/halo-monitor.service|*/halo-swarm.service) ;;
    */applications/halo.desktop|*/autostart/halo.desktop|*/apps/halo.svg|*/conf.d/halo.fish|*/completions/halo.fish) ;;
    *) return 1 ;;
  esac
  # Require at least three path components, so "/halo" can never match.
  [ "$(printf '%s' "${path#/}" | tr -cd '/' | wc -c)" -ge 2 ] || return 1
  return 0
}

remove_path() {
  local path="$1"
  if ! safe_target "$path"; then
    warn "refusing to remove an unexpected path: $path"
    return 1
  fi
  # A symlink (a data or models directory moved to another disk): rm takes
  # the link only. Say so, and ask separately about what it points to.
  if [ -L "$path" ]; then
    local target
    target="$(readlink -f "$path" 2>/dev/null || true)"
    if [ "$DRY_RUN" -eq 1 ]; then
      note "would remove the link $path"
    else
      rm -f -- "$path"
      ok "removed the link $path"
    fi
    [ -n "$target" ] && [ -e "$target" ] || return 0
    if ! safe_target "$target"; then
      note "its target $target was left (not a path halo would remove)"
      return 0
    fi
    printf '  its target: %s  (%s)\n' "$target" "$(size_of "$target")"
    if confirm; then
      rm -rf -- "$target"
      ok "removed $target"
    else
      note "its target $target was left"
    fi
    return 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    note "would remove $path"
    return 0
  fi
  rm -rf -- "$path"
  ok "removed $path"
}

# ---------------------------------------------------------------------------

say "halo uninstall"
[ "$DRY_RUN" -eq 1 ] && note "Dry run. Nothing will be changed."
echo

# --- 1. Stop the service ---------------------------------------------------

say "Service"
if [ -f "$UNIT_DIR/$SERVICE" ]; then
  printf '  %s  (stopped and disabled first)\n' "$UNIT_DIR/$SERVICE"
  if confirm; then
    if [ "$DRY_RUN" -eq 0 ]; then
      if systemctl --user stop "$SERVICE" 2>/dev/null; then ok "stopped"; else note "was not running"; fi
      if systemctl --user disable "$SERVICE" 2>/dev/null; then ok "disabled"; else note "was not enabled"; fi
    else
      note "would stop and disable $SERVICE"
    fi
    remove_path "$UNIT_DIR/$SERVICE" || true
    systemctl --user daemon-reload 2>/dev/null || true
  fi
else
  note "no unit file installed"
fi
echo

# --- 1b. Telemetry recorder and desktop entries ----------------------------

say "Telemetry recorder and desktop entries"
MONITOR_UNIT="$UNIT_DIR/halo-monitor.service"
# The image and video studio's web UI (halo setup --with-swarm).
SWARM_UNIT="$UNIT_DIR/halo-swarm.service"
APP_ENTRY="${XDG_DATA_HOME:-$HOME/.local/share}/applications/halo.desktop"
AUTOSTART_ENTRY="${XDG_CONFIG_HOME:-$HOME/.config}/autostart/halo.desktop"
APP_ICON="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps/halo.svg"
# halo export fish writes this; only remove it if halo wrote it.
FISH_FILE="${XDG_CONFIG_HOME:-$HOME/.config}/fish/conf.d/halo.fish"
head -n1 "$FISH_FILE" 2>/dev/null | grep -q '^# Generated by halo' || FISH_FILE="/nonexistent/halo.fish"
# install.sh puts tab completion here for fish users; same rule.
FISH_COMPLETION="${XDG_CONFIG_HOME:-$HOME/.config}/fish/completions/halo.fish"
head -n1 "$FISH_COMPLETION" 2>/dev/null | grep -q '^# halo completions' || FISH_COMPLETION="/nonexistent/halo.fish"
extras_found=0
for extra in "$MONITOR_UNIT" "$SWARM_UNIT" "$APP_ENTRY" "$AUTOSTART_ENTRY" "$APP_ICON" "$FISH_FILE" "$FISH_COMPLETION"; do
  if [ -e "$extra" ]; then
    printf '  %s\n' "$extra"
    extras_found=1
  fi
done
if [ "$extras_found" -eq 1 ]; then
  if confirm; then
    if [ -e "$MONITOR_UNIT" ] && [ "$DRY_RUN" -eq 0 ]; then
      systemctl --user disable --now halo-monitor.service 2>/dev/null || true
    fi
    if [ -e "$SWARM_UNIT" ] && [ "$DRY_RUN" -eq 0 ]; then
      systemctl --user stop halo-swarm.service 2>/dev/null || true
    fi
    for extra in "$MONITOR_UNIT" "$SWARM_UNIT" "$APP_ENTRY" "$AUTOSTART_ENTRY" "$APP_ICON" "$FISH_FILE" "$FISH_COMPLETION"; do
      [ -e "$extra" ] && { remove_path "$extra" || true; }
    done
    systemctl --user daemon-reload 2>/dev/null || true
  fi
else
  note "none installed"
fi
echo

if [ -e "$MONITOR_UNIT" ] && [ "$DRY_RUN" -eq 0 ]; then
  note "halo-monitor.service stays; it stops working if you remove the program files below."
fi

# --- 2. Models (large, asked about separately) -----------------------------

# Set once models are gone (or were never there). Until then, nothing may
# delete a parent directory that still contains them.
MODELS_PRESENT=0

say "Downloaded models and LoRAs"
# Your LoRAs (loras/<slot>/) count as models: kept with --keep-models.
for weights in "$MODEL_DIR" "$LORA_DIR"; do
  if [ -d "$weights" ] && [ -n "$(ls -A "$weights/" 2>/dev/null)" ]; then
    MODELS_PRESENT=1
  fi
done
if [ "$MODELS_PRESENT" -eq 1 ]; then
  for weights in "$MODEL_DIR" "$LORA_DIR"; do
    [ -d "$weights" ] && [ -n "$(ls -A "$weights/" 2>/dev/null)" ] && printf '  %s  (%s)\n' "$weights" "$(size_of "$weights")"
  done
  if [ "$KEEP_MODELS" -eq 1 ]; then
    note "keeping (--keep-models)"
  else
    note "These are large and slow to re-download."
    if confirm; then
      MODELS_PRESENT=0
      for weights in "$MODEL_DIR" "$LORA_DIR"; do
        if [ -e "$weights" ] || [ -L "$weights" ]; then
          remove_path "$weights" || MODELS_PRESENT=1
        fi
      done
    fi
  fi
else
  note "none downloaded"
fi
echo

# --- 3. Binaries and build tree --------------------------------------------

say "Program files, llama.cpp source, and the Hugging Face venv"
if [ -d "$DATA_DIR" ]; then
  if [ "$MODELS_PRESENT" -eq 1 ]; then
    # $DATA_DIR contains $MODEL_DIR. Removing it here would delete models the
    # user just chose to keep, which is exactly the opposite of their answer.
    printf '  %s\n' "$DATA_DIR"
    note "Skipped: it still contains the models or LoRAs you kept."
    note "Removing everything except them instead:"
    # Everything halo puts here but the models and LoRAs (and install.sh's
    # staging copies, should an install have been interrupted).
    SUBS="llama.cpp whisper.cpp stable-diffusion.cpp bin venv last-known-good.sha llama.cpp.installed upstream.lock.json upstream.installed.json halo libexec src halo-resolve halo-metrics halo-mcp gui models.json uninstall.sh tests telemetry.sqlite telemetry.sqlite-wal telemetry.sqlite-shm bench.jsonl chats cache busy sd-server studio comfyui_nodes __pycache__ src.new src.old gui.new gui.old"
    subs_found=0
    for sub in $SUBS; do
      if [ -e "$DATA_DIR/$sub" ]; then
        printf '    %s  (%s)\n' "$DATA_DIR/$sub" "$(size_of "$DATA_DIR/$sub")"
        subs_found=1
      fi
    done
    [ "$subs_found" -eq 1 ] || note "nothing left to remove here"
    if [ "$subs_found" -eq 1 ] && confirm; then
      for sub in $SUBS; do
        [ -e "$DATA_DIR/$sub" ] && { remove_path "$DATA_DIR/$sub" || true; }
      done
    fi
  else
    printf '  %s  (%s)\n' "$DATA_DIR" "$(size_of "$DATA_DIR")"
    { confirm && remove_path "$DATA_DIR"; } || true
  fi
else
  note "nothing installed"
fi
echo

# --- 4. Configuration ------------------------------------------------------

say "Configuration"
if [ -d "$CONFIG_DIR" ]; then
  printf '  %s  (%s)\n' "$CONFIG_DIR" "$(size_of "$CONFIG_DIR")"
  # Hand-edited catalogs and their timestamped backups live here.
  if ls "$CONFIG_DIR"/*.bak >/dev/null 2>&1; then
    warn "contains catalog backups you may have hand-edited:"
    find "$CONFIG_DIR" -maxdepth 1 -name '*.bak' -printf '    %p\n'
  fi
  { confirm && remove_path "$CONFIG_DIR"; } || true
else
  note "no configuration"
fi
echo

# --- 5. Launcher -----------------------------------------------------------

say "Launcher"
if [ -L "$LAUNCHER" ] && case "$(readlink "$LAUNCHER")" in "$DATA_DIR"/*|*/.local/share/halo/*) true ;; *) false ;; esac \
   || { [ -f "$LAUNCHER" ] && grep -q 'manage a local LLM stack on AMD Strix Halo' "$LAUNCHER" 2>/dev/null; }; then
  printf '  %s\n' "$LAUNCHER"
  { confirm && remove_path "$LAUNCHER"; } || true
else
  note "not on PATH at $LAUNCHER"
fi
echo

# --- 6. Stray system files (reported, never touched) -----------------------

say "System files"
note "halo writes nothing outside \$HOME. Checking for stray files anyway."
echo

found=0
check_system_file() {
  local path="$1" why="$2"
  if [ -e "$path" ]; then
    found=1
    warn "$path"
    note "  $why"
  fi
}

check_system_file /etc/modprobe.d/halo-amdgpu.conf \
  "raised the GTT limit; removing it reverts to the kernel default (~half of RAM)"
check_system_file /etc/systemd/zram-generator.conf.d/10-halo.conf \
  "shrank ZRAM; removing it restores the CachyOS default on reboot"
check_system_file /etc/udev/rules.d/99-halo-zram.rules \
  "set vm.swappiness to 10; removing it restores the packaged value"

if [ "$found" -eq 1 ]; then
  echo
  warn "These need root. This script will not touch them. Run yourself:"
  cat <<'EOF'

    sudo rm -f /etc/modprobe.d/halo-amdgpu.conf \
               /etc/systemd/zram-generator.conf.d/10-halo.conf \
               /etc/udev/rules.d/99-halo-zram.rules

    # amdgpu loads from the initramfs, which carries its own copy of
    # /etc/modprobe.d, so the removal only takes effect after a rebuild:
    sudo mkinitcpio -P        # or limine-mkinitcpio, or dracut-rebuild

EOF
  note "A pre-release build may also have changed two things silently:"
  note "  tuned profile   ->  sudo tuned-adm profile balanced"
  note "  removed amdvlk  ->  sudo pacman -S amdvlk   (only if you want it back)"
else
  ok "none found"
fi
echo

# --- 7. Anything else worth mentioning -------------------------------------

say "Not removed"
# Client config that 'halo export --write' changed belongs to those programs:
# list it so you can take halo out of it, never delete it.
exported=0
pi_dir="${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}"
# A literal ~ (quoted when set) means home, as halo export pi reads it.
# shellcheck disable=SC2088  # matching a literal ~ is the point
case "$pi_dir" in "~") pi_dir="$HOME" ;; "~/"*) pi_dir="$HOME/${pi_dir#\~/}" ;; esac
for f in "$pi_dir/models.json" "$pi_dir/settings.json" "$pi_dir/mcp.json" "$HOME/.config/opencode/opencode.json" "$HOME/.aider.conf.yml" \
         "$HOME/.continue/config.yaml" "$HOME/open-webui.env" "$HOME/.config/litellm/halo.yaml" \
         "$HOME/.codex/config.toml" "$HOME/.qwen/settings.json"; do
  if [ -f "$f" ] && grep -q 'halo' "$f" 2>/dev/null; then
    [ "$exported" -eq 1 ] || note "Client config that mentions halo (from 'halo export --write'); edit or restore it yourself:"
    exported=1
    note "  $f"
  fi
done
# One existing backup is enough (a single ls fails as soon as any one
# pattern matches nothing).
backups=0
for f in "$pi_dir"/*.halo-backup-* "$HOME"/.config/opencode/*.halo-backup-* "$HOME"/.*.halo-backup-* \
         "$HOME"/.continue/*.halo-backup-* "$HOME"/.config/litellm/*.halo-backup-* "$HOME"/.codex/*.halo-backup-* \
         "$HOME"/.qwen/*.halo-backup-*; do
  [ -e "$f" ] && { backups=1; break; }
done
if [ "$backups" -eq 1 ]; then
  note "  Backups from before halo changed them are beside them (*.halo-backup-<date>)."
fi
if command -v claude >/dev/null 2>&1 && claude mcp get halo >/dev/null 2>&1; then
  note "Claude Code still has halo as an MCP server:  claude mcp remove halo   (add --scope user if you added it that way)"
fi
made=0
for d in "$HOME/Pictures/halo" "$HOME/Videos/halo"; do
  if [ -d "$d" ]; then
    [ "$made" -eq 1 ] || note "Pictures and clips you made with halo image / halo video; yours to keep or delete:"
    made=1
    note "  $d   $(size_of "$d")"
  fi
done
note "Hugging Face cache (models may also be cached here):"
note "  ~/.cache/huggingface   $(size_of "$HOME/.cache/huggingface")"
note "Shared with other tools, so removing it is your call."
if command -v pipx >/dev/null 2>&1 && pipx list 2>/dev/null | grep -qi huggingface; then
  note "huggingface_hub installed via pipx:  pipx uninstall huggingface-hub"
fi
echo

say "Done."
[ "$DRY_RUN" -eq 1 ] && note "Dry run: nothing was changed."
exit 0
