# 领克签到助手

MoviePilot V3 插件骨架：每日自动执行领克 App 签到与分享任务，并通过 MoviePilot 已有的通知渠道统一推送结果。

## 功能

- 每日定时签到，支持查询今日签到状态、能量体积分、成长信息与任务进度。
- 可选执行分享任务（简化两步法：`getShareCode` → `shareReporting`）。
- 自动使用 `refreshToken` 续期 access token；`token` 缓存写入插件数据区，不写入源码目录。
- 执行结果通过 `post_message()` 推送到 MoviePilot 已配置的 Telegram / 微信 / 企微 / 飞书等渠道。
- 插件详情页显示最近一次执行摘要；最近 30 条记录保存在插件数据中。
- 提供手动触发 API，便于安装完成后立即验证。

## 安装

1. 将本插件源加入 MoviePilot 插件市场：`https://github.com/Wordnas/MoviePilot-Plugins/`
2. 在插件市场同步插件源，安装「领克签到助手」。
3. 启用插件并填写配置，保存后等待定时任务触发；也可先调用手动 API 验证。

## 配置项

| 配置项 | 说明 |
| --- | --- |
| 启用插件 | 控制插件是否注册定时任务与 API |
| 推送执行结果 | 是否调用 MoviePilot 通知通道发送结果 |
| 同时执行分享任务 | 关闭则只签到、查积分 |
| 定时表达式 | 五字段 cron，默认 `0 8 * * *` |
| 接口超时 | 默认 30 秒 |
| 分享文章 ID | 留空使用内置默认文章；固定文章存在下架风险 |
| token | 可选，约 30 分钟有效；优先级低于自动续期 |
| refreshToken + deviceId | 推荐，约 30 天有效，可自动续期 |
| nativeAppKey / nativeAppSecret | 从领克 App APK 提取的应用级签名密钥 |
| nativeAppCode | 可选；用于 APPCODE 续期，留空则走 HMAC 签名续期 |

## 获取凭据

- `refreshToken` 与 `deviceId`：通过抓包领克 App 登录，或参考 `LynkCoHelper` 的 `lynkco_login.py` 交互式流程人工获取一次。极验滑块无法完全自动化。
- `nativeAppKey` / `nativeAppSecret` / `nativeAppCode`：通过 `LynkCoHelper/tools/extract_appsecret_github_action.py` 从已验证的 APK 离线提取。

所有凭据仅保存在 MoviePilot 插件配置与插件数据区，**不要提交到公开仓库**。

## 手动触发

插件启用后注册以下 API（路径前缀为 `/api/v1/plugin/LynkCoSignInAssistant`）：

- `POST /run`：立即执行一次签到与分享。
- `GET /history`：返回最近 30 条执行记录。

使用 MoviePilot 的 `API_TOKEN` 以 Bearer 方式访问。

## 已知限制

- 本版本使用固定文章 ID 作为分享内容；固定文章下架后需更新配置，后续可扩展为动态获取探索广场最新文章。
- 分享接口返回成功不代表一定加分，应以能量体积分前后变化为准。
- 插件与 MoviePilot 同进程、同依赖环境；接口超时不宜设置过短。
- 领克接口或签名规则变化时，需要更新插件版本。

## 文件结构

```text
plugins.v3/lynkcosigninassistant/
├── __init__.py   # 插件生命周期、配置页、定时任务、通知与 API
├── client.py     # 领克网关签名、token 续期、签到、分享与状态查询
└── README.md
```
