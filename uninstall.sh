#!/usr/bin/env bash
#
# Remove everything halo created.
#
# This script deletes only files under $HOME, and only after you confirm.
# It never calls sudo. If it finds system files left by a pre-release build
# that wrote to /etc, it reports them with the exact commands to revert, and
# leaves them alone.
#
#   bash uninstall.sh              # ask before each group
#   bash uninstall.sh --keep-models   # keep downloaded weights
#   bash uninstall.sh --dry-run    # show what would happen, change nothing
#
set -euo pipefail

CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/halo"
DATA_DIR_EARLY="${XDG_DATA_HOME:-$HOME/.local/share}/halo"

# install.sh places this script inside $DATA_DIR, which this script removes.
# Bash reads scripts incrementally, so run from a copy in /tmp instead.
if [ "${HALO_UNINSTALL_RELOCATED:-0}" != "1" ]; then
  self="$(readlink -f "$0")"
  case "$self" in
    "$DATA_DIR_EARLY"/*)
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
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVICE="halo-swap.service"
LAUNCHER="$HOME/.local/bin/halo"

DRY_RUN=0
KEEP_MODELS=0
for arg in "$@"; do
  case "$arg" in
    --dry-run)     DRY_RUN=1 ;;
    --keep-models) KEEP_MODELS=1 ;;
    -h|--help)     sed -n '3,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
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

# Human-readable size of a path, or "-" if absent.
size_of() {
  [ -e "$1" ] || { printf '%s' "-"; return 0; }
  du -sh "$1" 2>/dev/null | cut -f1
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
    */halo|*/halo/*|*/halo-swap.service) ;;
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
  if [ "$DRY_RUN" -eq 0 ]; then
    if systemctl --user stop "$SERVICE" 2>/dev/null; then
      ok "stopped"
    else
      note "was not running"
    fi
    if systemctl --user disable "$SERVICE" 2>/dev/null; then
      ok "disabled"
    else
      note "was not enabled"
    fi
  else
    note "would stop and disable $SERVICE"
  fi
  printf '  %s\n' "$UNIT_DIR/$SERVICE"
  if confirm; then
    remove_path "$UNIT_DIR/$SERVICE"
    systemctl --user daemon-reload 2>/dev/null || true
  fi
else
  note "no unit file installed"
fi
echo

# --- 2. Models (large, asked about separately) -----------------------------

# Set once models are gone (or were never there). Until then, nothing may
# delete a parent directory that still contains them.
MODELS_PRESENT=0

say "Downloaded models"
if [ -d "$MODEL_DIR" ] && [ -n "$(ls -A "$MODEL_DIR" 2>/dev/null)" ]; then
  MODELS_PRESENT=1
  printf '  %s  (%s)\n' "$MODEL_DIR" "$(size_of "$MODEL_DIR")"
  if [ "$KEEP_MODELS" -eq 1 ]; then
    note "keeping (--keep-models)"
  else
    note "These are large and slow to re-download."
    if confirm; then
      remove_path "$MODEL_DIR" && MODELS_PRESENT=0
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
    note "Skipped: it still contains the models you kept."
    note "Removing everything except the models instead:"
    subs_found=0
    for sub in llama.cpp bin venv last-known-good.sha halo halo-resolve models.json uninstall.sh tests; do
      if [ -e "$DATA_DIR/$sub" ]; then
        printf '    %s  (%s)\n' "$DATA_DIR/$sub" "$(size_of "$DATA_DIR/$sub")"
        subs_found=1
      fi
    done
    [ "$subs_found" -eq 1 ] || note "nothing left to remove here"
    if [ "$subs_found" -eq 1 ] && confirm; then
      for sub in llama.cpp bin venv last-known-good.sha halo halo-resolve models.json uninstall.sh tests; do
        [ -e "$DATA_DIR/$sub" ] && remove_path "$DATA_DIR/$sub"
      done
    fi
  else
    printf '  %s  (%s)\n' "$DATA_DIR" "$(size_of "$DATA_DIR")"
    confirm && remove_path "$DATA_DIR"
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
  confirm && remove_path "$CONFIG_DIR"
else
  note "no configuration"
fi
echo

# --- 5. Launcher -----------------------------------------------------------

say "Launcher"
if [ -e "$LAUNCHER" ] || [ -L "$LAUNCHER" ]; then
  printf '  %s\n' "$LAUNCHER"
  confirm && remove_path "$LAUNCHER"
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
