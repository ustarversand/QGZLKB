FROM python:3.13-slim

LABEL name="清关资料看板 qgzlkb:v1" \
      description="货易达订单 + 身份证认证 + 清关资料导出" \
      version="1.0"

WORKDIR /app

# 安装系统依赖
RUN apt-get update && apt-get install -y --no-install-recommends \
    sqlite3 curl && \
    rm -rf /var/lib/apt/lists/*

# 安装 Python 依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制应用代码
COPY dashboard/ dashboard/
COPY customs_db.py idcard_verify.py heute_api_client.py sync_orders.py check_new_missing.py maintain-db.sh ./

# 数据卷（SQLite 持久化）
VOLUME ["/data"]

# 默认端口（可通过 CC_DASHBOARD_PORT 覆盖）
ENV CC_DASHBOARD_PORT=8895
ENV CC_DATA_DIR=/data

EXPOSE 8895

# 启动脚本
CMD ["sh", "-c", "python3 dashboard/app.py"]
