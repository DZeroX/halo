#!/usr/bin/env bash
# Convenience installer. Puts halo on your PATH; does not touch the system.
set -euo pipefail

case "${1:-}" in
  -h|--help)
    cat <<'EOF'
install.sh - put halo on your PATH

Copies halo and its Python package (src/), halo-resolve, halo-metrics,
halo-mcp, models.json, upstream.lock.json, uninstall.sh, the desktop app
(gui/) and the tests into ~/.local/share/halo,
then symlinks ~/.local/bin/halo to it. The files must stay together: halo
locates its siblings relative to itself. Your settings, models and service
are not touched, so re-running it upgrades in place.

On an upgrade it also refreshes the catalog halo reads,
~/.config/halo/models.json, as 'halo setup' does: a changed copy is backed up
beside it (models.json.<date>.bak; the three newest are kept) first. Your
additions live in
models.user.json, which is never touched. A first install leaves the config
directory to 'halo setup'.

With fish installed, it also writes fish tab completion to
~/.config/fish/completions/halo.fish (unless you wrote that file yourself).

Touches nothing else. No sudo, no packages, no system files. Safe to re-run;
it replaces a stale copy cleanly, symlink or not.

  bash install.sh          install or upgrade
  bash install.sh --help   this message

After installing:
  halo setup               build llama.cpp and install the service
  halo setup --with-hf     also install the Hugging Face CLI in a venv
  halo gui                 the desktop app (needs python-pyqt6 and qt6-svg)
  halo gui --install-desktop   add it to the application menu
  halo restart             after an upgrade, so the service uses the new unit
  halo help                everything else

To remove later:
  bash ~/.local/share/halo/uninstall.sh
EOF
    exit 0
    ;;
  "") ;;
  *)
    echo "unknown option: $1  (try: bash install.sh --help)" >&2
    exit 2
    ;;
esac

here="$(cd "$(dirname "$0")" && pwd)"
for f in halo src/halo/cli.py halo-resolve halo-metrics halo-mcp models.json upstream.lock.json uninstall.sh; do
  [ -f "$here/$f" ] || { echo "error: missing $f beside install.sh" >&2; exit 1; }
done
# Where halo, the uninstaller and halo's own paths all look.
dest="${XDG_DATA_HOME:-$HOME/.local/share}/halo"
mkdir -p "$HOME/.local/bin" "$dest"
# The Python package and the desktop app. Each is replaced whole, so files
# removed upstream do not linger: copied into a staging directory beside it
# first, then swapped in, so an interrupted or failed copy (a full disk)
# leaves the installed one working.
stage_tree() {  # stage_tree <from dir> <to dir> <start within from> [name pattern]
  local from="$1" to="$2" start="$3" pattern="${4:-*}"
  rm -rf "$to.new"
  mkdir -p "$to.new"
  (cd "$from" && find "$start" -type d -name __pycache__ -prune -o -type f -name "$pattern" -print) |
    while IFS= read -r f; do
      install -D -m 0644 "$from/$f" "$to.new/$f" || exit 1
    done || { rm -rf "$to.new"; echo "error: could not copy $from; the installed copy is unchanged" >&2; exit 1; }
}
swap_tree() {  # swap_tree <dir>: <dir>.new replaces it
  local to="$1"
  rm -rf "$to.old"
  [ ! -e "$to" ] || mv "$to" "$to.old"
  mv "$to.new" "$to"
  rm -rf "$to.old"
}
stage_tree "$here/src" "$dest/src" . '*.py'
[ ! -d "$here/gui/halo_gui" ] || stage_tree "$here/gui" "$dest/gui" halo_gui
# halo locates halo-resolve and models.json beside itself, so keep them together.
install -m 0755 "$here/halo"         "$dest/halo"
install -m 0755 "$here/halo-resolve" "$dest/halo-resolve"
install -m 0755 "$here/halo-metrics" "$dest/halo-metrics"
install -m 0755 "$here/halo-mcp"     "$dest/halo-mcp"
# The bash implementation halo was ported from; gone since 3.0.
rm -rf "$dest/libexec"
# Both copied: swap them in, a rename each.
swap_tree "$dest/src"
[ ! -d "$here/gui/halo_gui" ] || swap_tree "$dest/gui"
install -m 0644 "$here/models.json"  "$dest/models.json"
install -m 0644 "$here/upstream.lock.json" "$dest/upstream.lock.json"
# halo reads the catalog from its config dir, which only 'halo setup' used to
# refresh, so an upgrade kept showing the old models. Do what setup's
# install_catalog does: replace a differing copy, keeping a timestamped
# backup. Before setup (no copy yet) leave it to setup.
catalog="${XDG_CONFIG_HOME:-$HOME/.config}/halo/models.json"
catalog_msg=""
if [ -f "$catalog" ] && ! cmp -s "$here/models.json" "$catalog"; then
  backup="$catalog.$(date +%Y%m%d-%H%M%S).bak"
  cp "$catalog" "$backup"
  install -m 0644 "$here/models.json" "$catalog"
  catalog_msg="Catalog updated: $catalog (previous saved as $(basename "$backup")). Run 'halo restart' if the service is running."
fi
# Keep the three newest catalog backups; every upgrade used to add one more.
if [ -d "$(dirname "$catalog")" ]; then
  find "$(dirname "$catalog")" -maxdepth 1 -name 'models.json.*.bak' -printf '%f\n' 2>/dev/null \
    | LC_ALL=C sort -r | tail -n +4 | while IFS= read -r old; do rm -f -- "$(dirname "$catalog")/$old"; done
fi
# Keep the uninstaller with the install, so deleting the extracted archive
# does not leave you without a way to remove halo.
install -m 0755 "$here/uninstall.sh" "$dest/uninstall.sh"
# Install tests so they can be run from the install location.
if [ -d "$here/tests" ]; then
  # Replace it whole, so tests removed or renamed upstream do not linger.
  rm -rf "$dest/tests"
  mkdir -p "$dest/tests"
  for f in "$here"/tests/*.py "$here"/tests/*.sh "$here"/tests/*.json; do
    [ -f "$f" ] && install -m 0644 "$f" "$dest/tests/$(basename "$f")"
  done
  if compgen -G "$here/tests/golden/*.yaml" >/dev/null; then
    mkdir -p "$dest/tests/golden"
    install -m 0644 "$here"/tests/golden/*.yaml "$dest/tests/golden/"
  fi
  if compgen -G "$here/tests/snapshots/*.txt" >/dev/null; then
    mkdir -p "$dest/tests/snapshots"
    install -m 0644 "$here"/tests/snapshots/*.txt "$dest/tests/snapshots/"
  fi
  if compgen -G "$here/tests/snapshots/diff/*.txt" >/dev/null; then
    mkdir -p "$dest/tests/snapshots/diff"
    install -m 0644 "$here"/tests/snapshots/diff/*.txt "$dest/tests/snapshots/diff/"
  fi
  if compgen -G "$here/tests/gui/*.py" >/dev/null; then
    mkdir -p "$dest/tests/gui"
    install -m 0644 "$here"/tests/gui/*.py "$dest/tests/gui/"
  fi
  if compgen -G "$here/tests/fixtures/*.py" >/dev/null; then
    mkdir -p "$dest/tests/fixtures"
    install -m 0755 "$here"/tests/fixtures/*.py "$dest/tests/fixtures/"
  fi
fi
ln -sf "$dest/halo" "$HOME/.local/bin/halo"
echo "Installed to $HOME/.local/bin/halo"
# Tab completion for fish users (bash and zsh: see 'halo help completions').
# A completion file you wrote yourself is left alone.
fish_completion="${XDG_CONFIG_HOME:-$HOME/.config}/fish/completions/halo.fish"
# An empty file is one an older install.sh left when generating it failed.
if command -v fish >/dev/null 2>&1 && { [ ! -s "$fish_completion" ] || head -n1 "$fish_completion" | grep -q '^# halo completions'; }; then
  mkdir -p "$(dirname "$fish_completion")"
  # Written to a temp file and moved into place only when it worked, so a
  # failure never leaves an empty file behind.
  if "$dest/halo" completions fish >"$fish_completion.halo-new" 2>/dev/null && [ -s "$fish_completion.halo-new" ]; then
    mv -f "$fish_completion.halo-new" "$fish_completion" && echo "Fish completion: $fish_completion"
  else
    rm -f "$fish_completion.halo-new"
    echo "Note: could not write fish completion to $fish_completion" >&2
  fi
fi
[ -z "$catalog_msg" ] || echo "$catalog_msg"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Note: add ~/.local/bin to your PATH." ;;
esac
echo "Next: halo setup        (add --with-hf to include the Hugging Face CLI)"
echo "      halo gui          the desktop app; 'halo gui --install-desktop' adds it to the menu"
echo "To remove later: bash $dest/uninstall.sh"
