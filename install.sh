#!/usr/bin/env bash
# Shepherd installer: downloads Shepherd and starts its guided setup.
#
#   curl -fsSL https://raw.githubusercontent.com/Zezenta/herdr-whatsapp/master/install.sh | bash
#
# Running it again updates Shepherd and repeats the setup, which keeps every step already done.
# SHEPHERD_DIR changes where it is installed; SHEPHERD_REF installs a branch or tag.
set -euo pipefail

REPO="${SHEPHERD_REPO:-https://github.com/Zezenta/herdr-whatsapp.git}"
REF="${SHEPHERD_REF:-master}"
DIR="${SHEPHERD_DIR:-$HOME/.local/share/shepherd/app}"

say() { printf '\033[1m%s\033[0m\n' "$*"; }
fail() { printf '\033[31m✗ %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(id -u)" -ne 0 ] || fail "Run it as your own user, not root: Shepherd is a per-user service."
[ "$(uname -s)" = "Linux" ] || fail "Shepherd needs Linux with systemd."
for tool in git python3 node npm; do
    command -v "$tool" >/dev/null || fail "$tool is missing. Install it and run this again."
done
command -v herdr >/dev/null || fail "Herdr is missing. Install it first: https://herdr.dev"

if [ -d "$DIR/.git" ]; then
    say "Updating Shepherd in $DIR"
    git -C "$DIR" fetch --quiet origin "$REF"
    git -C "$DIR" checkout --quiet "$REF"
    git -C "$DIR" merge --quiet --ff-only "origin/$REF" || fail "$DIR has local changes; update it by hand."
elif [ -e "$DIR" ]; then
    fail "$DIR exists and is not a Shepherd checkout. Move it away or set SHEPHERD_DIR."
else
    say "Downloading Shepherd to $DIR"
    mkdir -p "$(dirname "$DIR")"
    git clone --quiet --branch "$REF" "$REPO" "$DIR"
fi

cd "$DIR"
python3 onboard.py --check || fail "Fix the items marked ❌ above and run this again."

# When piped from curl, stdin is the script itself: the setup reads the terminal instead
if [ -t 0 ]; then
    exec python3 onboard.py
elif [ -r /dev/tty ]; then
    exec python3 onboard.py </dev/tty
else
    say "Shepherd is downloaded. Finish the setup in a terminal: cd $DIR && ./onboard.py"
fi
