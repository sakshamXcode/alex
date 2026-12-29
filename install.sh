#!/bin/sh
# ALEX installer for Linux and macOS. User level only: no sudo, nothing outside your home folder.
#
#   sh install.sh               # use this folder where it is, put `alex` on your PATH (asks), run `alex setup`
#   sh install.sh --copy-to DIR # copy the code to DIR first (e.g. ~/.local/share/alex)
#   sh install.sh --no-setup    # skip the setup wizard (run `alex setup` later)
#   sh install.sh --yes         # answer yes to the PATH questions (setup still asks its own questions)
set -eu

SRC=$(cd "$(dirname "$0")" && pwd)
DEST=""
RUN_SETUP=1
ASSUME_YES=0
while [ $# -gt 0 ]; do
  case $1 in
    --copy-to) DEST=$2; shift 2 ;;
    --no-setup) RUN_SETUP=0; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) sed -n '2,9p' "$0"; exit 0 ;;
    *) echo "install.sh: unknown option $1" >&2; exit 2 ;;
  esac
done

ask() {  # ask "question" -> 0 for yes, 1 for no (default No)
  if [ "$ASSUME_YES" = 1 ]; then return 0; fi
  printf '%s [y/N]: ' "$1"
  read -r reply || reply=""
  case $reply in y|Y|yes|YES|Yes) return 0 ;; *) return 1 ;; esac
}

# 1. Python 3.9+
PY=""
for cand in python3 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null; then
    PY=$cand; break
  fi
done
if [ -z "$PY" ]; then
  echo "ALEX needs Python 3.9 or newer."
  case $(uname -s) in
    Darwin) echo "  Install it with: brew install python   (or from https://www.python.org/downloads/)" ;;
    *) echo "  Install python3 with your package manager (e.g. apt install python3), then run this again." ;;
  esac
  exit 1
fi
echo "Python: $("$PY" -c 'import sys; print(sys.version.split()[0])') ($(command -v "$PY"))"

# 2. Where the code lives
if [ ! -f "$SRC/bin/alex.py" ]; then
  echo "install.sh must be run from the ALEX folder (git clone it first)." >&2
  exit 1
fi
ROOT=$SRC
if [ -n "$DEST" ]; then
  case $DEST in "~"*) DEST="$HOME${DEST#\~}" ;; esac
  if [ -e "$DEST" ] && [ "$(ls -A "$DEST" 2>/dev/null)" ]; then
    echo "$DEST exists and is not empty; choose another folder." >&2
    exit 1
  fi
  mkdir -p "$DEST"
  (cd "$SRC" && tar cf - --exclude=.git --exclude=__pycache__ --exclude=.pytest_cache .) | (cd "$DEST" && tar xf -)
  ROOT=$(cd "$DEST" && pwd)
  echo "Copied to $ROOT"
fi
chmod +x "$ROOT/bin/alex" "$ROOT/bin/troupe" 2>/dev/null || true

# 3. `alex` on your PATH (user level: a link in ~/.local/bin)
BIN="$HOME/.local/bin"
LINK="$BIN/alex"
if [ -e "$LINK" ] && [ "$(readlink "$LINK" 2>/dev/null || true)" = "$ROOT/bin/alex" ]; then
  echo "Command: $LINK already points here"
elif ask "Create the command $LINK -> $ROOT/bin/alex ?"; then
  mkdir -p "$BIN"
  ln -sf "$ROOT/bin/alex" "$LINK"
  echo "Created $LINK"
else
  echo "Skipped. You can always run: $ROOT/bin/alex"
fi
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    LINE='export PATH="$HOME/.local/bin:$PATH"'
    case ${SHELL:-} in
      */zsh) RC="$HOME/.zshrc" ;;
      */bash) if [ "$(uname -s)" = Darwin ]; then RC="$HOME/.bash_profile"; else RC="$HOME/.bashrc"; fi ;;
      *) RC="$HOME/.profile" ;;
    esac
    echo "$BIN is not on your PATH. The line to add is:"
    echo "  $LINE"
    if [ -f "$RC" ] && grep -F "$LINE" "$RC" >/dev/null 2>&1; then
      echo "($RC already has it; open a new terminal)"
    elif ask "Append it to $RC ?"; then
      printf '\n# added by the ALEX installer\n%s\n' "$LINE" >> "$RC"
      echo "Added to $RC (open a new terminal to use \`alex\`)"
    else
      echo "Not changed. Add the line yourself, or run $ROOT/bin/alex directly."
    fi
    ;;
esac

# 4. Setup wizard
if [ "$RUN_SETUP" = 1 ]; then
  echo
  "$PY" "$ROOT/bin/alex.py" setup
else
  echo "Next: alex setup"
fi
