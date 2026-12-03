#!/usr/bin/env bash
# =========================================================================
# 生成可上传服务器的部署包（本地执行，不参与服务器运行）
#
# 产物: .local/deploy/stocksage-deploy-<时间戳>.tar.gz
# 服务器: tar -xzf 包名 && cd stocksage && bash deploy.sh
# =========================================================================
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)

STAMP=$(date +%Y%m%d-%H%M)
OUT_DIR=".local/deploy"
STAGE="$OUT_DIR/stage"
PKG="stocksage-deploy-${STAMP}.tar.gz"

rm -rf "$STAGE"
mkdir -p "$STAGE/stocksage" "$OUT_DIR"

# 复制源码，排除本地开发产物与运行时数据（数据目录在服务器上新建为空）
tar -cf - \
  --exclude='./.git' \
  --exclude='./.venv' \
  --exclude='./venv' \
  --exclude='./node_modules' \
  --exclude='./frontend/node_modules' \
  --exclude='./frontend/dist' \
  --exclude='./.local' \
  --exclude='./.workbuddy-ai' \
  --exclude='./.superpowers' \
  --exclude='./.jbeval' \
  --exclude='./.idea' \
  --exclude='./.vscode' \
  --exclude='./data' \
  --exclude='./outputs' \
  --exclude='./.jwt_secret' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.log' \
  . | tar -xf - -C "$STAGE/stocksage"

# 服务器上需要的空目录
mkdir -p "$STAGE/stocksage/data" "$STAGE/stocksage/outputs"

# 统一 LF 换行 + 可执行位（在 Windows 上打包时必要）
for f in deploy.sh update.sh docker-compose.yml; do
  if [ -f "$STAGE/stocksage/$f" ]; then
    sed -i 's/\r$//' "$STAGE/stocksage/$f"
  fi
done
chmod +x "$STAGE/stocksage/deploy.sh" "$STAGE/stocksage/update.sh"

tar -czf "$OUT_DIR/$PKG" -C "$STAGE" stocksage

echo "打包完成: $ROOT/$OUT_DIR/$PKG"
echo "体积: $(du -h "$OUT_DIR/$PKG" | cut -f1)   文件数: $(tar -tzf "$OUT_DIR/$PKG" | wc -l)"
