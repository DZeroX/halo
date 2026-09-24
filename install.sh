#!/usr/bin/env bash
# Convenience installer. Puts halo on your PATH; does not touch the system.
set -euo pipefail

case "${1:-}" in
  -h|--help)
    cat <<'EOF'
install.sh - put halo on your PATH

Copies halo, halo-resolve, models.json and uninstall.sh into
~/.local/share/halo, then symlinks ~/.local/bin/halo to it. The four files
must stay together: halo locates its siblings relative to itself.

Touches nothing else. No sudo, no packages, no system files. Safe to re-run;
it replaces a stale copy cleanly, symlink or not.

  bash install.sh          install or upgrade
  bash install.sh --help   this message

After installing:
  halo setup               build llama.cpp and install the service
  halo setup --with-hf     also install the Hugging Face CLI in a venv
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
for f in halo halo-resolve models.json uninstall.sh; do
  [ -f "$here/$f" ] || { echo "error: missing $f beside install.sh" >&2; exit 1; }
done
mkdir -p "$HOME/.local/bin" "$HOME/.local/share/halo"
# halo locates halo-resolve and models.json beside itself, so keep them together.
install -m 0755 "$here/halo"         "$HOME/.local/share/halo/halo"
install -m 0755 "$here/halo-resolve" "$HOME/.local/share/halo/halo-resolve"
install -m 0644 "$here/models.json"  "$HOME/.local/share/halo/models.json"
# Keep the uninstaller with the install, so deleting the extracted archive
# does not leave you without a way to remove halo.
install -m 0755 "$here/uninstall.sh" "$HOME/.local/share/halo/uninstall.sh"
# Install tests so they can be run from the install location.
if [ -d "$here/tests" ]; then
  mkdir -p "$HOME/.local/share/halo/tests"
  install -m 0644 "$here/tests/test_resolve.py" "$HOME/.local/share/halo/tests/test_resolve.py"
  if [ -f "$here/tests/test_config.sh" ]; then
    install -m 0644 "$here/tests/test_config.sh" "$HOME/.local/share/halo/tests/test_config.sh"
    mkdir -p "$HOME/.local/share/halo/tests/golden"
    install -m 0644 "$here"/tests/golden/*.yaml "$HOME/.local/share/halo/tests/golden/"
  fi
fi
ln -sf "$HOME/.local/share/halo/halo" "$HOME/.local/bin/halo"
echo "Installed to $HOME/.local/bin/halo"
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Note: add ~/.local/bin to your PATH." ;;
esac
echo "Next: halo setup        (add --with-hf to include the Hugging Face CLI)"
echo "To remove later: bash ~/.local/share/halo/uninstall.sh"
