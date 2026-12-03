#!/usr/bin/env bash
# =========================================================================
# 智能股票分析助手 — 一键部署脚本（在服务器上执行）
#
# 用法:
#   bash deploy.sh            # 构建并启动全部服务（Postgres + Redis + 后端 + 前端）
#   bash deploy.sh logs       # 跟踪后端日志
#   bash deploy.sh restart    # 重启全部服务
#   bash deploy.sh down       # 停止并移除容器（保留数据卷与 data/ outputs/）
#   bash deploy.sh ps         # 查看服务状态
# =========================================================================
set -euo pipefail

cd "$(dirname "$0")"

if [ -t 1 ]; then
  C_RED=$'\033[31m'; C_GRN=$'\033[32m'; C_YEL=$'\033[33m'; C_OFF=$'\033[0m'
else
  C_RED=''; C_GRN=''; C_YEL=''; C_OFF=''
fi

info() { printf '%s[INFO]%s %s\n' "$C_GRN" "$C_OFF" "$1"; }
warn() { printf '%s[WARN]%s %s\n' "$C_YEL" "$C_OFF" "$1"; }
fail() { printf '%s[FAIL]%s %s\n' "$C_RED" "$C_OFF" "$1" >&2; exit 1; }

ACTION="${1:-up}"

case "$ACTION" in
  logs)    exec docker compose logs -f backend ;;
  restart) exec docker compose restart ;;
  down)    exec docker compose down ;;
  ps)      exec docker compose ps ;;
  up)      ;;
  *)       fail "未知参数: $ACTION（可用: up | logs | restart | down | ps）" ;;
esac

# -------------------------------------------------------------------------
# 1. 环境检查
# -------------------------------------------------------------------------
command -v docker >/dev/null 2>&1 || fail "未检测到 docker，请先安装 Docker Engine 24+"
docker info >/dev/null 2>&1 || fail "Docker 守护进程不可用（未启动，或当前用户无权限；可尝试 sudo 或加入 docker 组）"
docker compose version >/dev/null 2>&1 || fail "未检测到 docker compose 插件（需要 v2+）"

if [ ! -f .env ]; then
  if [ -f .env.example ]; then
    cp .env.example .env
    warn "未找到 .env，已从 .env.example 生成。请填写 API Key 后重新执行: vi .env && bash deploy.sh"
    exit 1
  fi
  fail "缺少 .env，且无 .env.example 可复制"
fi

# -------------------------------------------------------------------------
# 2. 配置自检（缺失仅告警，akshare 行情主链路免 Key）
# -------------------------------------------------------------------------
has_key() { grep -Eq "^[[:space:]]*$1=[^[:space:]]+" .env; }

if ! has_key DASHSCOPE_API_KEY && ! has_key LLM_API_KEY; then
  warn "未配置 DASHSCOPE_API_KEY / LLM_API_KEY：AI 分析、深度报告解读等功能不可用"
fi
if ! has_key MX_APIKEY; then
  warn "未配置 MX_APIKEY：选股、自选股、模拟交易接口不可用"
fi

# 稳定 JWT 密钥：否则容器重建后随机密钥变化，所有已登录用户 token 失效
if ! has_key JWT_SECRET_KEY; then
  SECRET=$(od -An -tx1 -N32 /dev/urandom | tr -d ' \n')
  printf '\n# 由 deploy.sh 自动生成：保证容器重建后登录态不失效\nJWT_SECRET_KEY=%s\n' "$SECRET" >> .env
  info "已生成 JWT_SECRET_KEY 并写入 .env"
fi

# -------------------------------------------------------------------------
# 3. 数据目录与编排校验
# -------------------------------------------------------------------------
mkdir -p data outputs
docker compose config -q || fail "docker-compose.yml 解析失败"

# -------------------------------------------------------------------------
# 4. 构建并启动
# -------------------------------------------------------------------------
info "开始构建并启动（首次构建需拉取基础镜像与 Python 依赖，约 5-10 分钟）"
docker compose up -d --build

# -------------------------------------------------------------------------
# 5. 等待后端健康检查
# -------------------------------------------------------------------------
info "等待后端健康检查通过（最长 300 秒）"
DEADLINE=$(( $(date +%s) + 300 ))
while :; do
  STATUS=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' stock-analyzer-backend 2>/dev/null || echo missing)
  if [ "$STATUS" = "healthy" ]; then
    break
  fi
  if [ "$(date +%s)" -ge "$DEADLINE" ]; then
    warn "后端健康检查超时（当前状态: $STATUS），最近 40 行日志："
    docker compose logs --tail=40 backend || true
    fail "部署未通过健康检查"
  fi
  sleep 5
done
info "后端已就绪"

# -------------------------------------------------------------------------
# 6. 输出访问信息
# -------------------------------------------------------------------------
HOST_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
[ -n "${HOST_IP:-}" ] || HOST_IP=$(ip route get 1.1.1.1 2>/dev/null | awk '{print $7; exit}' || true)
[ -n "${HOST_IP:-}" ] || HOST_IP="<服务器IP>"

WEB_PORT=$(grep -E '^WEB_PORT=' .env 2>/dev/null | tail -1 | cut -d= -f2 | tr -d '"' | tr -d "'" | tr -d ' \r' || true)
[ -n "${WEB_PORT:-}" ] || WEB_PORT=8080

echo
docker compose ps
echo
info "部署完成"
printf '  访问地址:   http://%s:%s\n' "$HOST_IP" "$WEB_PORT"
printf '  健康检查:   curl http://127.0.0.1:%s/api/v1/system/health\n' "${API_PORT:-8000}"
printf '  后端日志:   bash deploy.sh logs\n'
printf '  停止服务:   bash deploy.sh down\n'
