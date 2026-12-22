#!/usr/bin/env bash

set -eu

REPO="WaytoAIC/amazon-competitor-monitor"
REF="main"
SKILL_NAME="amazon-competitor-monitor"
TARGET="auto"
DEST_ROOT=""

usage() {
  cat <<'EOF'
Usage:
  install.sh [--target codex|openclaw|auto] [--dest DIR] [--ref REF] [--repo OWNER/REPO]

Examples:
  install.sh --target codex
  install.sh --target openclaw
  install.sh --dest "$HOME/.openclaw/skills"
  install.sh --dest "$(pwd)/skills"

Options:
  --target   Install target. auto|codex|openclaw. Default: auto
  --dest     Override the skills root directory. The script installs into DIR/amazon-competitor-monitor
  --ref      Branch or tag to install. Default: main
  --repo     GitHub repo in OWNER/REPO form. Default: WaytoAIC/amazon-competitor-monitor
  -h, --help Show this help

Reinstalling replaces agents/, assets/, references/ and scripts/ as a whole. Any other file that did not
come with the skill, such as monitoring data and reports, is kept.
EOF
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --target)
      TARGET="$2"
      shift 2
      ;;
    --dest)
      DEST_ROOT="$2"
      shift 2
      ;;
    --ref)
      REF="$2"
      shift 2
      ;;
    --repo)
      REPO="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [ -z "$DEST_ROOT" ]; then
  case "$TARGET" in
    codex)
      DEST_ROOT="${CODEX_HOME:-$HOME/.codex}/skills"
      ;;
    openclaw)
      DEST_ROOT="${OPENCLAW_HOME:-$HOME/.openclaw}/skills"
      ;;
    auto)
      if [ -d "${CODEX_HOME:-$HOME/.codex}/skills" ]; then
        DEST_ROOT="${CODEX_HOME:-$HOME/.codex}/skills"
      elif [ -d "${OPENCLAW_HOME:-$HOME/.openclaw}/skills" ]; then
        DEST_ROOT="${OPENCLAW_HOME:-$HOME/.openclaw}/skills"
      else
        DEST_ROOT="${CODEX_HOME:-$HOME/.codex}/skills"
      fi
      ;;
    *)
      echo "Unsupported --target value: $TARGET" >&2
      exit 1
      ;;
  esac
fi

INSTALL_DIR="${DEST_ROOT%/}/$SKILL_NAME"
TMP_DIR="$(mktemp -d)"
ARCHIVE_PATH="$TMP_DIR/archive.tar.gz"
EXTRACT_DIR="$TMP_DIR/extracted"
mkdir -p "$EXTRACT_DIR"

cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT

download_archive() {
  branch_url="https://github.com/$REPO/archive/refs/heads/$REF.tar.gz"
  tag_url="https://github.com/$REPO/archive/refs/tags/$REF.tar.gz"

  if command -v curl >/dev/null 2>&1; then
    if curl -fsL "$branch_url" -o "$ARCHIVE_PATH"; then
      return 0
    fi
    curl -fsL "$tag_url" -o "$ARCHIVE_PATH"
    return 0
  fi

  if command -v wget >/dev/null 2>&1; then
    if wget -qO "$ARCHIVE_PATH" "$branch_url"; then
      return 0
    fi
    wget -qO "$ARCHIVE_PATH" "$tag_url"
    return 0
  fi

  echo "Neither curl nor wget is available. Please install one of them first." >&2
  exit 1
}

download_archive

tar -xzf "$ARCHIVE_PATH" -C "$EXTRACT_DIR"

SOURCE_DIR="$(find "$EXTRACT_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
if [ -z "$SOURCE_DIR" ]; then
  echo "Failed to extract repository archive." >&2
  exit 1
fi

mkdir -p "$INSTALL_DIR"

# Never empty this folder: our examples used to put the monitoring workspace here, so it may hold the user's
# data. Only these four folders are surely ours as a whole. docs/ is shared with the user's reports, so
# everywhere else we replace just the files this package brings and leave the rest alone.
for name in agents assets references scripts; do
  rm -rf "${INSTALL_DIR:?}/${name:?}"
done
(cd "$SOURCE_DIR" && find . ! -type d ! -path './.git/*' ! -name .DS_Store) | while IFS= read -r file; do
  mkdir -p "$(dirname "$INSTALL_DIR/$file")"
  rm -f "${INSTALL_DIR:?}/${file:?}"
  cp -RP "$SOURCE_DIR/$file" "$INSTALL_DIR/$file"
done

echo "Installed $SKILL_NAME to: $INSTALL_DIR"
echo "If your app caches skills, restart it to pick up the latest version."

kept="$( (cd "$INSTALL_DIR" && find . ! -type d ! -path './.git/*' ! -name .DS_Store) | while IFS= read -r file; do
  [ -e "$SOURCE_DIR/$file" ] || echo "${file#./}"
done | cut -d/ -f1 | sort | uniq -c)"
if [ -n "$kept" ]; then
  echo
  echo "技能目录里还有不是技能自带的文件，比如你的监控数据，这次都原样留着（前面的数字是文件数）："
  echo "$kept"
  echo "建议把它们搬到技能目录外面，比如 \$HOME/competitor-monitor，以后命令和定时任务里的 --workspace 也写那个目录。"
  echo "The files above did not come with the skill, so they were kept. Better move them out of the skill folder,"
  echo "for example to \$HOME/competitor-monitor, and use that folder as --workspace from now on."
fi
