#!/usr/bin/env bash
# =========================================================================
# 版本更新脚本（服务器端，在部署目录内执行）
#
# 用法:
#   bash update.sh /opt/stocksage-deploy-20261203-2100.tar.gz            # 全量更新
#   bash update.sh /opt/stocksage-deploy-20261203-2100.tar.gz frontend   # 仅更新前端（约 1-2 分钟）
#   bash update.sh /opt/stocksage-deploy-20261203-2100.tar.gz backend    # 仅更新后端
#
# 边界:
#   - 覆盖源码，但**不覆盖 .env**（保留服务器上的 Key / 数据库密码 / 端口配置）
#   - data/ 与 outputs/ 是宿主机目录挂载，解压空目录不影响已有文件
#   - PostgreSQL 数据在 docker volume 中，容器重建不丢
#   - 回滚：用上一个 tar.gz 再执行一次本脚本即可
# =========================================================================
set -euo pipefail

PKG="${1:-}"
SERVICE="${2:-}"

if [ -z "$PKG" ] || [ ! -f "$PKG" ]; then
  echo "用法: bash update.sh <包路径> [frontend|backend]" >&2
  exit 1
fi

cd "$(dirname "$0")"
if [ ! -f docker-compose.yml ]; then
  echo "当前目录不是部署根目录（缺少 docker-compose.yml）" >&2
  exit 1
fi

wait_healthy() {
  local deadline=$(( $(date +%s) + 300 ))
  local st
  while :; do
    st=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' stock-analyzer-backend 2>/dev/null || echo missing)
    if [ "$st" = "healthy" ]; then
      return 0
    fi
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo "后端健康检查超时（状态: $st），最近 40 行日志：" >&2
      docker compose logs --tail=40 backend || true
      return 1
    fi
    sleep 5
  done
}

echo "[1/4] 解压新版本（保留 .env）"
tar -xzf "$PKG" --strip-components=1 --exclude='stocksage/.env' -C .

echo "[2/4] 重建镜像并重启"
if [ -n "$SERVICE" ]; then
  docker compose up -d --build "$SERVICE"
else
  docker compose up -d --build
fi

if [ -z "$SERVICE" ] || [ "$SERVICE" = "backend" ]; then
  echo "[3/4] 等待后端健康检查（最长 300 秒）"
  wait_healthy || exit 1
else
  echo "[3/4] 仅更新前端，跳过后端健康检查"
fi

echo "[4/4] 更新完成"
docker compose ps
