#!/bin/sh
# Locket Recorder installer for macOS. Run again to upgrade; saved connection and queued audio are kept.
#
#   curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install-recorder.sh | sh
#
# Environment variables:
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://gh-proxy.com)
#   LOCKET_VERSION   release tag to install (default latest)
#   LOCKET_NO_START  set to 1 to skip launching Locket Recorder at the end
set -eu

REPO="gyf2026/locket"
DEFAULT_MIRROR="https://ghfast.top"
APP_NAME="Locket Recorder.app"

is_zh() {
  case "${LC_ALL:-}${LANG:-}" in *zh*) return 0 ;; esac
  return 1
}

say() {
  if is_zh; then printf '%s\n' "$1"; else printf '%s\n' "$2"; fi
}

fail() {
  if is_zh; then printf '错误: %s\n' "$1" >&2; else printf 'Error: %s\n' "$2" >&2; fi
  exit 1
}

[ "$(uname -s)" = "Darwin" ] || fail "这个脚本仅支持 macOS；Windows 请用 install-recorder.ps1。" "This script supports macOS only; on Windows use install-recorder.ps1."
command -v curl >/dev/null 2>&1 || fail "需要 curl。" "curl is required."
command -v ditto >/dev/null 2>&1 || fail "需要 ditto。" "ditto is required."
command -v shasum >/dev/null 2>&1 || fail "需要 shasum。" "shasum is required."

case "$(uname -m)" in
  arm64) ASSET="recorder-locket-macos-arm64.zip" ;;
  x86_64) ASSET="recorder-locket-macos-x64.zip" ;;
  *) fail "暂不支持的 CPU 架构: $(uname -m)" "Unsupported CPU architecture: $(uname -m)" ;;
esac

if [ -n "${LOCKET_VERSION:-}" ]; then
  BASE_URL="https://github.com/${REPO}/releases/download/${LOCKET_VERSION}"
else
  BASE_URL="https://github.com/${REPO}/releases/latest/download"
fi

MIRROR="${LOCKET_MIRROR:-}"
MIRROR="${MIRROR%/}"
case "$MIRROR" in
  none | NONE | off | OFF | false | FALSE | 0) MIRROR="" ; DISABLE_FALLBACK=1 ;;
  *) DISABLE_FALLBACK=0 ;;
esac

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/locket-recorder-XXXXXX")"
cleanup() {
  rm -rf "$TMP_DIR"
}
trap cleanup EXIT INT TERM

ARCHIVE="${TMP_DIR}/${ASSET}"
SUMS="${TMP_DIR}/SHA256SUMS.txt"
EXTRACT_DIR="${TMP_DIR}/extract"

say "正在下载 ${ASSET} 与校验文件…" "Downloading ${ASSET} and checksums..."
if [ -n "$MIRROR" ]; then
  DL_BASE="${MIRROR}/${BASE_URL}"
  (curl -fsSL -L -o "$ARCHIVE" "${DL_BASE}/${ASSET}" && curl -fsSL -L -o "$SUMS" "${DL_BASE}/SHA256SUMS.txt") ||
    (curl -fsSL -L -o "$ARCHIVE" "${BASE_URL}/${ASSET}" && curl -fsSL -L -o "$SUMS" "${BASE_URL}/SHA256SUMS.txt") ||
    fail "下载 ${ASSET} 或校验文件失败，请检查网络或镜像地址。" "Failed to download ${ASSET} or SHA256SUMS.txt."
elif [ "$DISABLE_FALLBACK" = "1" ]; then
  curl -fsSL -L -o "$ARCHIVE" "${BASE_URL}/${ASSET}" || fail "下载 ${ASSET} 失败，请检查网络。" "Failed to download ${ASSET}."
  curl -fsSL -L -o "$SUMS" "${BASE_URL}/SHA256SUMS.txt" || fail "下载 SHA256SUMS.txt 失败。" "Failed to download SHA256SUMS.txt."
else
  if ! (curl -fsSL --connect-timeout 15 -L -o "$ARCHIVE" "${BASE_URL}/${ASSET}" && curl -fsSL --connect-timeout 15 -L -o "$SUMS" "${BASE_URL}/SHA256SUMS.txt"); then
    say "GitHub 直连超时或失败，尝试镜像下载…" "Direct GitHub download failed, trying mirror..."
    DL_BASE="${DEFAULT_MIRROR}/${BASE_URL}"
    curl -fsSL -L -o "$ARCHIVE" "${DL_BASE}/${ASSET}" || fail "下载 ${ASSET} 失败，请检查网络或镜像地址。" "Failed to download ${ASSET}."
    curl -fsSL -L -o "$SUMS" "${DL_BASE}/SHA256SUMS.txt" || fail "下载 SHA256SUMS.txt 失败。" "Failed to download SHA256SUMS.txt."
  fi
fi

EXPECTED="$(awk -v name="$ASSET" '{ f=$NF; sub(/^\*/, "", f); if (f == name) { print tolower($1); exit } }' "$SUMS")"
[ -n "$EXPECTED" ] || fail "SHA256SUMS.txt 中未找到 ${ASSET}。" "${ASSET} was not found in SHA256SUMS.txt."
ACTUAL="$(shasum -a 256 "$ARCHIVE" | awk '{ print tolower($1) }')"
[ "$EXPECTED" = "$ACTUAL" ] || fail "SHA-256 校验失败，已中止安装。" "SHA-256 verification failed."

mkdir -p "$EXTRACT_DIR"
ditto -x -k "$ARCHIVE" "$EXTRACT_DIR"
[ -d "${EXTRACT_DIR}/${APP_NAME}" ] || fail "压缩包内未找到 ${APP_NAME}。" "${APP_NAME} was not found in the archive."

if command -v xattr >/dev/null 2>&1; then
  xattr -dr com.apple.quarantine "${EXTRACT_DIR}/${APP_NAME}" 2>/dev/null || true
fi

if [ -d "/Applications" ] && [ -w "/Applications" ]; then
  APP_DIR="/Applications"
else
  APP_DIR="${HOME}/Applications"
  mkdir -p "$APP_DIR"
fi

TARGET_APP="${APP_DIR}/${APP_NAME}"
STAGE_APP="${APP_DIR}/.${APP_NAME}.new-$$"
OLD_APP="${APP_DIR}/.${APP_NAME}.old-$$"

rm -rf "$STAGE_APP" "$OLD_APP"
ditto "${EXTRACT_DIR}/${APP_NAME}" "$STAGE_APP"
if [ -e "$TARGET_APP" ]; then
  mv "$TARGET_APP" "$OLD_APP"
fi
if mv "$STAGE_APP" "$TARGET_APP"; then
  rm -rf "$OLD_APP"
else
  [ -e "$OLD_APP" ] && mv "$OLD_APP" "$TARGET_APP" || true
  rm -rf "$STAGE_APP"
  fail "无法写入 ${TARGET_APP}。" "Could not write ${TARGET_APP}."
fi

if command -v xattr >/dev/null 2>&1; then
  xattr -dr com.apple.quarantine "$TARGET_APP" 2>/dev/null || true
fi

say "已安装到 ${TARGET_APP}（可在启动台与聚焦搜索中打开）。" "Installed to ${TARGET_APP} (available in Launchpad and Spotlight)."

if [ "${LOCKET_NO_START:-}" != "1" ]; then
  open -a "$TARGET_APP" >/dev/null 2>&1 || open "$TARGET_APP" >/dev/null 2>&1 || true
fi
