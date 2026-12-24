# Carrier Monitor

三大运营商（中国电信、中国联通、中国移动）话费、流量与语音余量监控服务，内置 **Web 管理面板**、**统一 JSON API**、**长效会话持久化与保活** 以及 **多渠道失效/阈值告警推送**。

## 核心特性

- **三家统一接入 + 开箱演示**：支持中国电信、中国联通、中国移动及内置 Mock 演示数据源。
- **尽可能延长登录态**：
  - 所有 `Cookie` / `Token` / `OpenID` 均使用 Fernet 加密持久化到 SQLite（挂载 Docker Volume 重启不丢）。
  - 每个账号第一次创建时生成并固定 `device_id` / `User-Agent`，避免被风控识别为频繁换设备。
  - 每次接口响应自动合并 `Set-Cookie` 并回写数据库，配合低频保活任务（`keep_alive_interval_minutes`）尽量延长服务端滑动窗口。
  - **失效保护（Fail-Fast）**：检测到登录态失效后立即停止自动重试，保留最后一次成功数据，并通过推送提醒人工更新凭证。
- **多渠道提醒推送**：支持 Bark、企业微信、钉钉（含可选加签）、Telegram、通用 Webhook，内置通知冷却防刷屏。
- **可接入生态**：提供简洁的 `GET /api/summary` 接口，方便对接 Home Assistant、iOS Scriptable 或桌面小组件。

## Docker 快速部署

```bash
docker compose up -d --build
```

启动后访问：`http://localhost:8080`

> 数据与自动生成的加密密钥保存在 `./data/` 目录中，请勿删除或提交到公开仓库。

## 本地开发运行

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8080 --reload
```

## 常用 API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/api/summary` | 汇总数据（推荐给 Home Assistant / Scriptable） |
| `GET` | `/api/accounts` | 账号列表（凭证已脱敏） |
| `POST` | `/api/accounts` | 新增账号 |
| `PATCH` | `/api/accounts/{id}` | 修改轮询间隔、告警阈值等配置 |
| `DELETE` | `/api/accounts/{id}` | 删除账号 |
| `POST` | `/api/accounts/{id}/session` | 快速更新 Cookie / Token / OpenID 并立即重连 |
| `POST` | `/api/accounts/{id}/refresh` | 手动立即同步 |
| `POST` | `/api/accounts/{id}/keep-alive` | 手动执行一次保活 |
| `GET` | `/api/accounts/{id}/history` | 历史快照 |
| `GET/PUT` | `/api/notifications` | 读取/保存推送设置 |
| `POST` | `/api/notifications/test` | 测试推送 |

如配置了环境变量 `API_KEY`，调用上述接口时需带上请求头 `X-API-Key: <API_KEY>`。

## 注意事项

1. 三大运营商官方接口和风控规则会不定期调整（尤其是中国移动最严格）。项目已将三家适配器拆分为独立模块（`app/providers/telecom.py`、`unicom.py`、`mobile.py`），后续若某个接口字段变动，只需调整对应文件。
2. 请仅查询本人或已授权的手机号，并**不要**将服务或 `data/` 目录暴露给不可信第三方。
3. 建议同步间隔保持在 `30~60` 分钟以上，保活间隔 `180` 分钟以上，避免高频请求触发风控。
