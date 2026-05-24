#!/bin/bash
# ===================================================
# 清关资料看板 — Docker 构建+启动
# 镜像: qgzlkb:v1 (原 QGZLKB.V1，Docker 要求小写)
# 容器: qgzlkb-v1
# ===================================================
# 用法：
#   在 NAS SSH 下执行:
#     ssh ustar@192.168.178.26
#     cd /opt/data/workspace/customs-clearance-dashboard
#     bash build-and-run.sh
#
#   LAN 端口: 8895
#   数据卷: qgzlkb_data (与旧容器共享数据)
# ===================================================
set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
IMAGE_NAME="qgzlkb:v1"
CONTAINER_NAME="qgzlkb-v1"

echo "📦 清关资料看板 ${IMAGE_NAME}"
echo "========================================"
echo ""

# 0. 先同步最新代码（如果是在 NAS 上直接操作）
#    如果是 NAS SSH 操作，代码已同步，跳过这步

# 1. 构建镜像
echo "🔨 [1/4] 构建 Docker 镜像: ${IMAGE_NAME}..."
docker build -t "${IMAGE_NAME}" "$SCRIPT_DIR"

# 2. 停掉旧容器（如果有）
echo ""
echo "🛑 [2/4] 停掉旧容器..."
docker stop "${CONTAINER_NAME}" 2>/dev/null || true
docker rm "${CONTAINER_NAME}" 2>/dev/null || true

# 3. 复制已有数据库到数据卷（首次启动时）
echo ""
echo "📂 [3/4] 准备数据卷..."
# 检查是否已有数据卷，首次需要导入旧DB
if ! docker volume inspect qgzlkb_data &>/dev/null; then
    docker volume create qgzlkb_data
    echo "   数据卷 qgzlkb_data 已创建"
    # 如果有现有数据库文件，导入
    if [ -f "$SCRIPT_DIR/data/customs_clearance.db" ]; then
        echo "   导入现有数据库..."
        # 先启动一个临时容器来复制
        docker run --rm -v qgzlkb_data:/data -v "$SCRIPT_DIR/data:/src" alpine cp /src/customs_clearance.db /data/ 2>/dev/null || true
        echo "   ✅ 数据库已导入"
    fi
else
    echo "   数据卷 qgzlkb_data 已存在"
fi

# 4. 启动新容器
echo ""
echo "🚀 [4/4] 启动新容器..."
docker run -d \
  --name "${CONTAINER_NAME}" \
  --restart unless-stopped \
  -p 8895:8895 \
  -e CC_DASHBOARD_PORT=8895 \
  -e CC_DATA_DIR=/data \
  -v qgzlkb_data:/data \
  "${IMAGE_NAME}"

# 验证
sleep 2
echo ""
if docker ps --format '{{.Names}}' | grep -q "${CONTAINER_NAME}"; then
    echo "✅ ${IMAGE_NAME} 已成功启动!"
    echo "   本地: http://127.0.0.1:8895"
    echo "   局域网: http://192.168.178.26:8895"
    echo ""
    echo "   日志: docker logs -f ${CONTAINER_NAME}"
    echo "   重启: docker restart ${CONTAINER_NAME}"
    echo "   停止: docker stop ${CONTAINER_NAME}"
    echo "   删除: docker rm -f ${CONTAINER_NAME}"
    echo ""
    echo "   数据卷: qgzlkb_data (持久化SQLite)"
    echo "   代码修改后需重建镜像:"
    echo "     cd $SCRIPT_DIR && docker build -t ${IMAGE_NAME} . && docker restart ${CONTAINER_NAME}"
else
    echo "❌ 启动失败！检查日志: docker logs ${CONTAINER_NAME}"
fi
echo "========================================"
