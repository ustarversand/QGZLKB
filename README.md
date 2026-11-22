
## 🔐 凭据配置

本仓库**不再硬编码任何凭据**。所有密码从环境变量读取（环境变量 > 仓库根 `.env` 文件）：

```bash
cp .env.example .env    # 填入真实值
```

| 变量 | 用途 |
|---|---|
| `HEUTE_PASSWORD_CAIWU` | 财务(admin) 账号 |
| `HEUTE_PASSWORD_USTAR` | USTAR 主账号 |
| `HEUTE_PASSWORD_MSCJ` | MSCJ 账号 |
| `CC_DASHBOARD_PORT` / `CC_DATA_DIR` | 看板端口与数据目录 |
