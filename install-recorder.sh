#!/bin/sh
# Locket Recorder installer for macOS. Run again to upgrade; saved connection and queued audio are kept.
#
#   curl -LsSf https://raw.githubusercontent.com/gyf2026/locket/main/install-recorder.sh | sh
#
# Environment variables:
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://gh-proxy.org)
#   LOCKET_VERSION   release tag to install (default latest)
#   LOCKET_NO_START  set to 1 to skip launching Locket Recorder at the end
set -eu

REPO="gyf2026/locket"
DEFAULT_MIRROR="https://ghfast.top"
FALLBACK_MIRROR="https://gh-proxy.org"
APP_NAME="Locket Recorder.app"
ASAR_ASSET="recorder-locket-app.asar"
MANIFEST_ASSET="recorder-locket-manifest.json"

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

SUMS="${TMP_DIR}/SHA256SUMS.txt"
MANIFEST="${TMP_DIR}/${MANIFEST_ASSET}"
EXTRACT_DIR="${TMP_DIR}/extract"

download_fast() {
  _url="$1"
  _dest="$2"
  _show_progress="${3:-1}"
  if command -v python3 >/dev/null 2>&1; then
    if python3 - "$_url" "$_dest" "$_show_progress" <<'PY'
import concurrent.futures
import os
import sys
import threading
import time
import urllib.request

url, dest, show_flag = sys.argv[1], sys.argv[2], sys.argv[3] == "1"
CHUNK_BYTES = 2 * 1024 * 1024
WORKERS = 6
UA = "locket-recorder-installer/1.0"
lock = threading.Lock()
done_bytes = 0
started = time.monotonic()
last_print = 0.0

def report(done, total, force=False):
    global last_print
    if not show_flag:
        return
    now = time.monotonic()
    if not force and now - last_print < 0.15:
        return
    last_print = now
    elapsed = max(0.2, now - started)
    kbps = done / 1024.0 / elapsed
    speed = f"{kbps / 1024.0:.1f} MB/s" if kbps >= 1024.0 else f"{kbps:.0f} KB/s"
    if total > 0:
        pct = min(100, int(done * 100 / total))
        if total >= 1024 * 1024:
            sz = f"{done / 1048576:.1f}/{total / 1048576:.1f} MB"
        else:
            sz = f"{done // 1024}/{max(1, total // 1024)} KB"
        line = f"\r  [{pct:3d}%] {sz} ({speed})   "
    else:
        line = f"\r  {done / 1048576:.1f} MB ({speed})   "
    sys.stderr.write(line)
    sys.stderr.flush()

head_req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
target_url = url
total = 0
accept_ranges = ""
try:
    with urllib.request.urlopen(head_req, timeout=15) as resp:
        target_url = resp.geturl() or url
        accept_ranges = (resp.headers.get("Accept-Ranges") or "").lower()
        total = int(resp.headers.get("Content-Length") or 0)
except Exception:
    total = 0

if "bytes" in accept_ranges and total > CHUNK_BYTES:
    with open(dest, "wb") as fh:
        fh.truncate(total)
    slices = []
    pos = 0
    while pos < total:
        end = min(total - 1, pos + CHUNK_BYTES - 1)
        slices.append((pos, end))
        pos = end + 1

    def fetch_slice(rng):
        global done_bytes
        s, e = rng
        expected = e - s + 1
        last_err = None
        for attempt in range(3):
            u = target_url if attempt == 0 else url
            req = urllib.request.Request(u, headers={"Range": f"bytes={s}-{e}", "User-Agent": UA})
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    if resp.status not in (200, 206):
                        raise RuntimeError(f"HTTP {resp.status}")
                    buf = bytearray()
                    while len(buf) < expected:
                        piece = resp.read(min(65536, expected - len(buf)))
                        if not piece:
                            break
                        buf.extend(piece)
                        with lock:
                            done_bytes += len(piece)
                            report(min(done_bytes, total), total)
                    if len(buf) != expected:
                        raise RuntimeError(f"short read {len(buf)}/{expected}")
                    with open(dest, "r+b") as fh:
                        fh.seek(s)
                        fh.write(buf)
                    return
            except Exception as exc:
                last_err = exc
        raise last_err

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(WORKERS, len(slices))) as pool:
        futs = [pool.submit(fetch_slice, sl) for sl in slices]
        for f in concurrent.futures.as_completed(futs):
            f.result()
    report(total, total, force=True)
    if show_flag:
        sys.stderr.write("\n")
        sys.stderr.flush()
    sys.exit(0)

req = urllib.request.Request(url, headers={"User-Agent": UA})
with urllib.request.urlopen(req, timeout=45) as resp:
    single_total = int(resp.headers.get("Content-Length") or total or 0)
    got = 0
    with open(dest, "wb") as fh:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            fh.write(chunk)
            got += len(chunk)
            report(got, single_total)
    report(got, single_total or got, force=True)
    if show_flag:
        sys.stderr.write("\n")
        sys.stderr.flush()
PY
    then
      return 0
    fi
  fi
  if [ "$_show_progress" = "1" ]; then
    curl -fL --progress-bar --connect-timeout 15 --speed-limit 20000 --speed-time 20 -o "$_dest" "$_url"
  else
    curl -fsSL --connect-timeout 15 -o "$_dest" "$_url"
  fi
}

try_bases() {
  _rel_file="$1"
  _dest="$2"
  _show="${3:-1}"
  if [ -n "$MIRROR" ]; then
    download_fast "${MIRROR}/${BASE_URL}/${_rel_file}" "$_dest" "$_show" && return 0
    download_fast "${BASE_URL}/${_rel_file}" "$_dest" "$_show" && return 0
    return 1
  elif [ "$DISABLE_FALLBACK" = "1" ]; then
    download_fast "${BASE_URL}/${_rel_file}" "$_dest" "$_show" && return 0
    return 1
  else
    if download_fast "${BASE_URL}/${_rel_file}" "$_dest" "$_show"; then
      return 0
    fi
    say "GitHub 直连较慢或失败，切换加速镜像下载…" "Direct GitHub download failed, trying mirror..."
    download_fast "${DEFAULT_MIRROR}/${BASE_URL}/${_rel_file}" "$_dest" "$_show" && return 0
    download_fast "${FALLBACK_MIRROR}/${BASE_URL}/${_rel_file}" "$_dest" "$_show" && return 0
    return 1
  fi
}

verify_sha() {
  _name="$1"
  _file="$2"
  _sums="$3"
  _expected="$(awk -v name="$_name" '{ f=$NF; sub(/^\*/, "", f); if (f == name) { print tolower($1); exit } }' "$_sums")"
  [ -n "$_expected" ] || fail "SHA256SUMS.txt 中未找到 ${_name}。" "${_name} was not found in SHA256SUMS.txt."
  _actual="$(shasum -a 256 "$_file" | awk '{ print tolower($1) }')"
  [ "$_expected" = "$_actual" ] || fail "SHA-256 校验失败，已中止安装。" "SHA-256 verification failed."
}

quit_running_app() {
  if pgrep -x "Locket Recorder" >/dev/null 2>&1; then
    say "正在关闭运行中的 Locket Recorder 以便更新…" "Stopping running Locket Recorder to update..."
    osascript -e 'tell application "Locket Recorder" to quit' >/dev/null 2>&1 || true
    _i=0
    while pgrep -x "Locket Recorder" >/dev/null 2>&1 && [ "$_i" -lt 12 ]; do
      sleep 0.5
      _i=$((_i + 1))
    done
    if pgrep -x "Locket Recorder" >/dev/null 2>&1; then
      pkill -x "Locket Recorder" >/dev/null 2>&1 || true
      sleep 0.5
    fi
  fi
}

EXISTING_APP=""
if [ -d "/Applications/${APP_NAME}" ] && [ -w "/Applications/${APP_NAME}" ]; then
  EXISTING_APP="/Applications/${APP_NAME}"
elif [ -d "${HOME}/Applications/${APP_NAME}" ] && [ -w "${HOME}/Applications/${APP_NAME}" ]; then
  EXISTING_APP="${HOME}/Applications/${APP_NAME}"
fi

# Incremental upgrade path when Electron runtime matches
if [ -n "$EXISTING_APP" ] && [ -f "${EXISTING_APP}/Contents/Resources/app.asar" ] && [ -f "${EXISTING_APP}/Contents/Resources/electron-version.txt" ]; then
  LOCAL_ELECTRON="$(tr -d '[:space:]' < "${EXISTING_APP}/Contents/Resources/electron-version.txt")"
  if [ -n "$LOCAL_ELECTRON" ] && command -v python3 >/dev/null 2>&1; then
    say "检测到已安装客户端，正在检查增量更新…" "Existing installation found, checking incremental update..."
    try_bases "$MANIFEST_ASSET" "$MANIFEST" 0 >/dev/null 2>&1 || true
    if [ -f "$MANIFEST" ] && try_bases "SHA256SUMS.txt" "$SUMS" 0; then
      REMOTE_ELECTRON="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("electronVersion") or "").strip())' "$MANIFEST" 2>/dev/null || true)"
      MANIFEST_SHA="$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print((d.get("asarSha256") or "").strip().lower())' "$MANIFEST" 2>/dev/null || true)"
      if [ -n "$REMOTE_ELECTRON" ] && [ "$REMOTE_ELECTRON" = "$LOCAL_ELECTRON" ]; then
        say "Electron 内核一致（${LOCAL_ELECTRON}），正在秒级增量更新代码包（~150 KB）…" "Runtime matches (${LOCAL_ELECTRON}); downloading incremental code update (~150 KB)..."
        ASAR_FILE="${TMP_DIR}/${ASAR_ASSET}"
        if try_bases "$ASAR_ASSET" "$ASAR_FILE" 1; then
          verify_sha "$ASAR_ASSET" "$ASAR_FILE" "$SUMS"
          if [ -n "$MANIFEST_SHA" ]; then
            ACTUAL_ASAR_SHA="$(shasum -a 256 "$ASAR_FILE" | awk '{ print tolower($1) }')"
            [ "$MANIFEST_SHA" = "$ACTUAL_ASAR_SHA" ] || fail "增量代码包校验与清单不一致。" "Incremental update manifest checksum mismatch."
          fi
          RES_DIR="${EXISTING_APP}/Contents/Resources"
          STAGE_ASAR="${RES_DIR}/.app.asar.new-$$"
          OLD_ASAR="${RES_DIR}/.app.asar.old-$$"
          quit_running_app
          rm -f "$STAGE_ASAR" "$OLD_ASAR"
          cp "$ASAR_FILE" "$STAGE_ASAR"
          chmod 644 "$STAGE_ASAR" 2>/dev/null || true
          mv "${RES_DIR}/app.asar" "$OLD_ASAR"
          if mv "$STAGE_ASAR" "${RES_DIR}/app.asar"; then
            rm -f "$OLD_ASAR"
          else
            [ -e "$OLD_ASAR" ] && mv "$OLD_ASAR" "${RES_DIR}/app.asar" || true
            rm -f "$STAGE_ASAR"
            fail "无法写入 ${RES_DIR}/app.asar。" "Could not write ${RES_DIR}/app.asar."
          fi
          if command -v codesign >/dev/null 2>&1; then
            codesign --force --sign - --deep "$EXISTING_APP" >/dev/null 2>&1 || true
          fi
          if command -v xattr >/dev/null 2>&1; then
            xattr -dr com.apple.quarantine "$EXISTING_APP" 2>/dev/null || true
          fi
          say "已完成增量更新：${EXISTING_APP}（已保留连接配置与待上传录音）。" "Incremental update complete: ${EXISTING_APP} (saved config and queue kept)."
          if [ "${LOCKET_NO_START:-}" != "1" ]; then
            open -a "$EXISTING_APP" >/dev/null 2>&1 || open "$EXISTING_APP" >/dev/null 2>&1 || true
          fi
          exit 0
        fi
      fi
    fi
  fi
fi

ARCHIVE="${TMP_DIR}/${ASSET}"
say "正在使用多线程下载 ${ASSET} 与校验文件…" "Downloading ${ASSET} (multi-connection) and checksums..."
try_bases "$ASSET" "$ARCHIVE" 1 || fail "下载 ${ASSET} 失败，请检查网络或镜像地址。" "Failed to download ${ASSET}."
try_bases "SHA256SUMS.txt" "$SUMS" 0 || fail "下载 SHA256SUMS.txt 失败。" "Failed to download SHA256SUMS.txt."

verify_sha "$ASSET" "$ARCHIVE" "$SUMS"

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

quit_running_app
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
