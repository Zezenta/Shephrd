#!/usr/bin/env bash
# Shepherd installer: downloads Shepherd and starts its guided setup.
#
#   curl -fsSL https://raw.githubusercontent.com/Zezenta/herdr-whatsapp/master/install.sh | bash
#
# Running it again updates Shepherd and repeats the setup, which keeps every step already done.
# It installs the latest release. SHEPHERD_REF installs a branch or tag instead (e.g. master),
# and SHEPHERD_DIR changes where it is installed.
set -euo pipefail

REPO="${SHEPHERD_REPO:-https://github.com/Zezenta/herdr-whatsapp.git}"
DIR="${SHEPHERD_DIR:-$HOME/.local/share/shepherd/app}"

say() { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || fail "Run it as your own user, not root: Shepherd is a per-user service."
[ "$(uname -s)" = "Linux" ] || fail "Shepherd needs Linux with systemd."
for tool in git python3; do
    command -v "$tool" >/dev/null || fail "$tool is missing. Install it and run this again."
done
# Node.js is only needed for WhatsApp; setup checks it when you choose WhatsApp
command -v herdr >/dev/null || fail "Herdr is missing. Install it first: https://herdr.dev"

# The newest release tag (v1.2.3), or master while there is none
latest_release() {
    git ls-remote --tags --refs --sort=-version:refname "$REPO" 'v*' 2>/dev/null \
        | sed -n '1s|.*refs/tags/||p'
}
REF="${SHEPHERD_REF:-$(latest_release)}"
REF="${REF:-master}"

if [ -d "$DIR/.git" ]; then
    say "Updating Shepherd in $DIR to $REF"
    [ -z "$(git -C "$DIR" status --porcelain --untracked-files=no)" ] || fail "$DIR has local changes; update it by hand."
    git -C "$DIR" fetch --quiet --tags origin
    if git -C "$DIR" rev-parse --quiet --verify "refs/tags/$REF" >/dev/null; then
        git -C "$DIR" -c advice.detachedHead=false checkout --quiet "refs/tags/$REF"
    else
        git -C "$DIR" fetch --quiet origin "$REF"
        git -C "$DIR" checkout --quiet -B "$REF" FETCH_HEAD
    fi
elif [ -e "$DIR" ]; then
    fail "$DIR exists and is not a Shepherd checkout. Move it away or set SHEPHERD_DIR."
else
    say "Downloading Shepherd $REF to $DIR"
    mkdir -p "$(dirname "$DIR")"
    git -c advice.detachedHead=false clone --quiet --branch "$REF" "$REPO" "$DIR"
fi

cd "$DIR"
# When piped from curl, stdin is the script itself: the setup reads the terminal instead
if [ -t 0 ]; then
    exec python3 onboard.py
elif { : </dev/tty; } 2>/dev/null; then
    exec python3 onboard.py </dev/tty
else
    say "Shepherd is downloaded. Finish the setup in a terminal: cd $DIR && ./onboard.py"
fi
