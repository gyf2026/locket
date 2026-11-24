# Locket 电脑端服务。容器里只支持网络(ESP32 设备)和文件输入,不支持电脑麦克风。
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    LOCKET_IN_CONTAINER=1 \
    LOCKET_DATA_DIR=/data \
    LOCKET_SERVER_HOST=0.0.0.0 \
    HF_HOME=/data/models \
    PATH=/app/.venv/bin:$PATH

WORKDIR /app

# 先装依赖再拷代码,改代码时不用重新下载依赖
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY src ./src
COPY locket.example.toml ./
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 1000 locket \
    && mkdir -p /data \
    && chown locket:locket /data
USER locket

# 数据库、录音、模型缓存、备份都在这里,必须挂载命名卷
VOLUME ["/data"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/api/status', timeout=4)"

STOPSIGNAL SIGTERM
CMD ["locket", "serve", "--source", "network"]
