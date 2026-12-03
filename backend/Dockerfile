# =========================================================================
# 智能股票分析助手 — 后端 Dockerfile
#
# 基于 Python 3.12，运行 FastAPI 应用
# 构建: docker build -t stock-analyzer-backend -f backend/Dockerfile .
#
# 环境变量由编排层注入（docker compose 的 env_file: .env），镜像内不落盘任何密钥。
# =========================================================================

FROM python:3.12-slim

WORKDIR /app

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1

# 安装系统依赖（gcc 用于编译 BCrypt 等扩展，tzdata 保证 A 股交易日/报告日期按东八区计算）
RUN apt-get update && apt-get install -y --no-install-recommends gcc tzdata && \
    ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone && \
    rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖（默认走国内镜像源，海外服务器可通过 --build-arg PIP_INDEX_URL 覆盖）
ARG PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
COPY backend/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -i "$PIP_INDEX_URL" -r /tmp/requirements.txt

# 复制项目文件
COPY backend/ /app/backend/
COPY agents/ /app/agents/
COPY skills/ /app/skills/

# 创建运行时目录（data / outputs 由 compose 挂载宿主机目录覆盖）
RUN mkdir -p /app/data /app/outputs

# 暴露端口
EXPOSE 8000

# 启动 FastAPI 应用
CMD ["python", "-m", "uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
