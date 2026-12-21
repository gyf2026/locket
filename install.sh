#!/bin/sh
# Locket installer for macOS and Linux. Run again to upgrade; data, config and keys are kept.
#
#   curl -LsSf https://raw.githubusercontent.com/gyf2026/locket-memory/main/install.sh | sh
#
# Environment variables:
#   LOCKET_HOME      install folder (default ~/Locket)
#   LOCKET_FRESH     set to 1 to archive a previous install and start with new data
#   LOCKET_REF       branch or tag to install (default main)
#   LOCKET_MIRROR    optional GitHub download mirror prefix (e.g. https://ghfast.top)
#   LOCKET_ARCHIVE   use this local .tar.gz instead of downloading (for testing)
#   LOCKET_NO_START  set to 1 to skip starting Locket at the end
#   LOCKET_DEFAULTS  set to 1 to answer every question with its default (no prompts)
set -eu

REPO="gyf2026/locket-memory"
DEFAULT_MIRROR="https://ghfast.top"
REF="${LOCKET_REF:-main}"
TARGET="${LOCKET_HOME:-$HOME/Locket}"
MARK=".locket-install"
PORT=8765

is_zh() {
  case "${LC_ALL:-}${LANG:-}" in *zh*) return 0 ;; esac
  return 1
}

say() { # say "中文" "English"
  if is_zh; then printf '%s\n' "$1"; else printf '%s\n' "$2"; fi
}

fail() {
  if is_zh; then printf '错误: %s\n' "$1" >&2; else printf 'Error: %s\n' "$2" >&2; fi
  exit 1
}

has_tty() {
  [ "${LOCKET_DEFAULTS:-}" != "1" ] && (: </dev/tty) 2>/dev/null
}

ask() { # ask "中文问题" "English question" y|n  -> 0 for yes
  answer=""
  if has_tty; then
    if is_zh; then printf '%s ' "$1" >/dev/tty; else printf '%s ' "$2" >/dev/tty; fi
    read -r answer </dev/tty || answer=""
  fi
  [ -n "$answer" ] || answer="$3"
  case "$answer" in y | Y | yes | YES | 是) return 0 ;; esac
  return 1
}

# ---- 检查环境 ----

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) fail "这个脚本只支持 macOS 和 Linux;Windows 请用 install.ps1" "this script supports macOS and Linux only; on Windows use install.ps1" ;;
esac
command -v tar >/dev/null 2>&1 || fail "需要 tar" "tar is required"
if [ -z "${LOCKET_ARCHIVE:-}" ]; then
  command -v curl >/dev/null 2>&1 || fail "需要 curl" "curl is required"
fi

if [ -e "$TARGET" ] && [ ! -d "$TARGET" ]; then
  fail "$TARGET 已存在,而且不是文件夹" "$TARGET exists and is not a folder"
fi
if [ -d "$TARGET" ] && [ -n "$(ls -A "$TARGET")" ] && [ ! -f "$TARGET/$MARK" ]; then
  if [ -d "$TARGET/.git" ]; then
    fail "$TARGET 是 git 仓库,请在里面运行 git pull 升级" "$TARGET is a git clone; upgrade it with git pull"
  fi
  fail "$TARGET 不是空文件夹,也不是之前的安装。请换一个位置:LOCKET_HOME=~/其他位置" \
    "$TARGET is not empty and was not created by this installer. Choose another folder with LOCKET_HOME=..."
fi

# ---- uv ----

if ! command -v uv >/dev/null 2>&1; then
  if [ -x "$HOME/.local/bin/uv" ]; then
    PATH="$HOME/.local/bin:$PATH"
  else
    say "正在安装 uv(Python 和依赖由它管理)…" "Installing uv (it manages Python and the dependencies)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh
    PATH="$HOME/.local/bin:$PATH"
  fi
fi
command -v uv >/dev/null 2>&1 || fail "uv 安装失败,请看上面的输出" "uv was not installed, see the output above"
export PATH

# ---- 下载并解压 ----

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
if [ -n "${LOCKET_ARCHIVE:-}" ]; then
  cp "$LOCKET_ARCHIVE" "$tmp/locket.tar.gz"
else
  say "正在下载 Locket($REF)…" "Downloading Locket ($REF)..."
  ARCHIVE_URL="https://github.com/$REPO/archive/$REF.tar.gz"
  MIRROR="${LOCKET_MIRROR:-}"
  MIRROR="${MIRROR%/}"
  case "$MIRROR" in
    none | NONE | off | OFF | false | FALSE | 0) MIRROR="" ; DISABLE_FALLBACK=1 ;;
    *) DISABLE_FALLBACK=0 ;;
  esac
  if [ -n "$MIRROR" ]; then
    case "$MIRROR" in
      https://*) ;;
      *) fail "LOCKET_MIRROR 必须使用 https://" "LOCKET_MIRROR must start with https://" ;;
    esac
    curl -fsSL "${MIRROR}/${ARCHIVE_URL}" -o "$tmp/locket.tar.gz" ||
      curl -fsSL "$ARCHIVE_URL" -o "$tmp/locket.tar.gz" ||
      fail "下载失败,请检查网络" "download failed, check your network"
  elif [ "$DISABLE_FALLBACK" = "1" ]; then
    curl -fsSL "$ARCHIVE_URL" -o "$tmp/locket.tar.gz" ||
      fail "下载失败,请检查网络" "download failed, check your network"
  else
    curl -fsSL --connect-timeout 15 "$ARCHIVE_URL" -o "$tmp/locket.tar.gz" || {
      say "GitHub 直连超时或失败，尝试镜像下载…" "Direct GitHub download failed, trying mirror..."
      curl -fsSL "${DEFAULT_MIRROR}/${ARCHIVE_URL}" -o "$tmp/locket.tar.gz" ||
        fail "下载失败,请检查网络" "download failed, check your network"
    }
  fi
fi
if [ -n "${LOCKET_SHA256:-}" ]; then
  expected_sha="$(printf '%s' "$LOCKET_SHA256" | tr '[:upper:]' '[:lower:]')"
  if command -v sha256sum >/dev/null 2>&1; then
    actual_sha="$(sha256sum "$tmp/locket.tar.gz" | awk '{ print tolower($1) }')"
  elif command -v shasum >/dev/null 2>&1; then
    actual_sha="$(shasum -a 256 "$tmp/locket.tar.gz" | awk '{ print tolower($1) }')"
  else
    fail "缺少 sha256sum 或 shasum，无法校验压缩包" "sha256sum or shasum is required to verify LOCKET_SHA256"
  fi
  [ "$actual_sha" = "$expected_sha" ] || fail "压缩包 SHA-256 校验失败" "archive SHA-256 checksum mismatch"
fi
mkdir "$tmp/src"
tar -xzf "$tmp/locket.tar.gz" -C "$tmp/src"
src="$(find "$tmp/src" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
[ -f "$src/server/pyproject.toml" ] || fail "压缩包里没有 Locket" "the archive does not contain Locket"

fresh="${LOCKET_FRESH:-0}"
if [ "$fresh" = 1 ]; then
  say "本次更新将需要重新配置。旧安装将单独保留，不自动迁移。请先关闭前台服务和 stdio 客户端。" \
      "Reconfiguration required. The previous installation will be kept separately. Close foreground servers and stdio clients first."
  [ -z "${LOCKET_CONFIG:-}${LOCKET_DATA_DIR:-}${LOCKET_ENV_FILE:-}${UV_PROJECT_ENVIRONMENT:-}" ] ||
    fail "请先取消自定义配置、数据和虚拟环境路径" "Unset custom configuration, data and virtual environment paths first"
  TARGET=${TARGET%/}
  [ -n "$TARGET" ] && [ ! -L "$TARGET" ] && [ ! -d "$TARGET/.git" ] ||
    fail "请指定原生安装目录" "Use a regular installer-managed directory"
fi

# Only stop an existing service once the archive is ready.
was_running=0
if [ -x "$TARGET/server/.venv/bin/python" ]; then
  service_action() { (cd "$TARGET/server" && .venv/bin/python -m locket_server service "$1"); }
  status=$(service_action status) || fail "无法检查后台服务" "Cannot check service status"
  if printf '%s' "$status" | grep -q '"running": true'; then
    was_running=1
    service_action stop
    status=$(service_action status)
    printf '%s' "$status" | grep -q '"running": false' || fail "旧服务仍在运行" "Previous service still running"
  fi
  if [ "$fresh" = 1 ] && printf '%s' "$status" | grep -q '"installed": true'; then
    service_action uninstall
    status=$(service_action status)
    printf '%s' "$status" | grep -q '"installed": false' || fail "请先关闭旧服务" "Stop the previous service first"
  fi
fi
if [ "$fresh" = 1 ] && [ -f "$TARGET/$MARK" ]; then
  previous=$(mktemp -d "$TARGET.previous.XXXXXXXX")
  mv "$TARGET" "$previous/install"
  say "旧安装保留在 $previous/install" "Previous installation saved in $previous/install"
fi

# ---- 替换代码,保留数据、配置、密钥和虚拟环境 ----

mkdir -p "$TARGET"
if [ "$fresh" = 1 ]; then
  [ -z "$(ls -A "$TARGET")" ] || fail "重装目标目录非空" "Fresh install requires an empty directory"
else
  find "$TARGET" -mindepth 1 -maxdepth 1 ! -name server ! -name "$MARK" -exec rm -rf {} +
  if [ -d "$TARGET/server" ]; then
    find "$TARGET/server" -mindepth 1 -maxdepth 1 ! -name data ! -name locket.toml ! -name .env ! -name .venv -exec rm -rf {} +
  fi
fi
cp -R "$src/." "$TARGET/"
touch "$TARGET/$MARK"

# ---- 依赖 ----

cd "$TARGET/server"
say "正在安装依赖(第一次需要几分钟)…" "Installing dependencies (a few minutes the first time)..."
uv sync --locked --no-dev --inexact
if [ ! -f locket.toml ] && [ ! -f data/locket.toml ]; then
  set -- features --install --scenes agent
  if ask "需要对话或会议转写？[y/N]" "Transcribe meetings and recordings? [y/N]" n; then set -- "$@" meetings; fi
  if ask "需要图片目录索引？[y/N]" "Index image directories? [y/N]" n; then set -- "$@" library; fi
  set -- "$@" --enable
  if ask "需要电脑麦克风组件？[y/N]" "Install microphone support? [y/N]" n; then set -- "$@" mic; fi
  if ask "需要声纹组件？[y/N]" "Install voiceprint support? [y/N]" n; then set -- "$@" voiceprint; fi
  if ask "需要 ESP32 录音接入？[y/N]" "Enable ESP32 audio input? [y/N]" n; then set -- "$@" devices; fi
  if ask "需要此电脑语音讲述？[y/N]" "Enable console narration? [y/N]" n; then set -- "$@" --narrators desktop; fi
  if ask "安装语义检索运行库（不下载模型）？[y/N]" "Install semantic search runtime without model weights? [y/N]" n; then set -- "$@" --semantic-runtime; fi
  .venv/bin/locket "$@"
fi

# ---- 国内网络:模型下载镜像 ----

if is_zh && ! grep -q '^HF_ENDPOINT=' .env 2>/dev/null; then
  if ask "使用国内镜像 hf-mirror.com 下载语音识别和检索模型?[Y/n]" "Download models from the hf-mirror.com mirror? [Y/n]" y; then
    (umask 077; printf 'HF_ENDPOINT=https://hf-mirror.com\n' >>.env)
    chmod 600 .env
  fi
fi
if grep -q '^HF_ENDPOINT=' .env 2>/dev/null; then
  HF_ENDPOINT="$(sed -n 's/^HF_ENDPOINT=//p' .env | head -n 1)"
  export HF_ENDPOINT # 后台服务登记时会带上它
fi

if [ "$(uname -s)" = Darwin ] && [ -f src/locket_server/desktop_launch.py ]; then
  .venv/bin/python -m locket_server.desktop_launch --install || say "无法创建桌面快捷方式" "Could not create desktop shortcut"
fi

say "Locket 已安装到 $TARGET" "Locket is installed in $TARGET"

# ---- 全局命令入口 (~/.local/bin/locket) ----

sh_quote() {
  printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"
}
mkdir -p "$HOME/.local/bin"
server_q="$(sh_quote "$TARGET/server")"
bin_q="$(sh_quote "$TARGET/server/.venv/bin/locket")"
cat >"$HOME/.local/bin/locket" <<EOF
#!/bin/sh
cd $server_q || exit 1
if [ -x $bin_q ]; then
  exec $bin_q "\$@"
fi
exec uv run --no-sync locket "\$@"
EOF
chmod 755 "$HOME/.local/bin/locket"
if [ "${LOCKET_NO_START:-}" != "1" ]; then
  case ":${PATH}:" in
    *":$HOME/.local/bin:"*) ;;
    *) say "提示: 请将 $HOME/.local/bin 加入 PATH 后即可在任意位置运行 locket" "Note: add $HOME/.local/bin to your PATH to run locket from anywhere" ;;
  esac
fi

# ---- 启动 ----

open_console() {
  url="http://localhost:$PORT/"
  sleep 3
  if command -v open >/dev/null 2>&1; then open "$url" || true; elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$url" || true; fi
  say "管理后台: $url" "Admin console: $url"
}

if [ "${LOCKET_NO_START:-}" = "1" ]; then
  exit 0
fi
if [ "$was_running" = "1" ]; then
  if [ "$fresh" = 1 ]; then uv run --no-sync locket service install; fi
  uv run --no-sync locket service start
  open_console
  exit 0
fi
if ask "登录电脑后自动在后台运行 Locket?[y/N]" "Start Locket in the background whenever you log in? [y/N]" n; then
  uv run --no-sync locket service install
  uv run --no-sync locket service start
  open_console
else
  say "以后启动: cd $TARGET/server && uv run --no-sync locket serve" "To start it later: cd $TARGET/server && uv run --no-sync locket serve"
  exec uv run --no-sync locket serve
fi
