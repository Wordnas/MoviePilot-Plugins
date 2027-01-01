# MoviePilot-Plugins

个人自用的 MoviePilot V3 插件仓库，按官方 V3 插件规范组织。

## 插件列表

| 插件 | 说明 | 版本 |
|------|------|------|
| 空论坛掷骰子·自用版 | HDSky 掷骰子论坛自动下注：固定起始侧倍投（未中×2、开出换边）、本轮亏损止损停注（下注前预判不超调）、开奖时间窗、休息时段暂停下注（无拟人行为） | 3.0.20 |
| 领克签到助手 | 每日自动签到、分享任务，并把执行结果推送到 MoviePilot 已配置的通知渠道 | 0.1.3 |

## 仓库结构

```text
.
├── package.v3.json
├── README.md
├── icons/
│   └── lynkco.png
└── plugins.v3/
    ├── hdskydicebetnaturalselfuse/
    │   ├── __init__.py
    │   └── README.md
    └── lynkcosigninassistant/
        ├── __init__.py
        ├── client.py
        └── README.md
```

### 空论坛掷骰子·自用版

1. 在站点管理中添加天空（hdsky.me）并配置 Cookie，插件自动匹配，无需选择站点。
2. 执行周期建议 `*/3 * * * *`。
3. 数据仅保存在插件自身数据目录，升级不会覆盖原有配置。

### 领克签到助手

1. 首次使用需人工获取一次 `refreshToken` + `deviceId`，之后由插件自动续期。
2. 配置 `nativeAppKey` / `nativeAppSecret`（应用级签名密钥）；`nativeAppCode` 可选，配置后优先走 APPCODE 续期。
3. 定时表达式默认为 `0 8 * * *`，可按需修改；分享任务与结果通知默认开启。
4. 凭据仅保存在 MoviePilot 插件配置与插件数据目录中，**不要提交到公开仓库**。
5. 手动验证：
   - `POST /api/v1/plugin/LynkCoSignInAssistant/run`：立即执行一次签到与分享。
   - `GET /api/v1/plugin/LynkCoSignInAssistant/history`：查询最近 30 条执行记录。
6. 详细配置与已知限制见 `plugins.v3/lynkcosigninassistant/README.md`。

## 在 MoviePilot 中加载

1. 打开 **设置 → 插件 → 插件市场设置**。
2. 在「输入插件仓库地址」填入：
   ```text
   https://github.com/Wordnas/MoviePilot-Plugins
   ```
3. 点击 **+** 添加，然后 **保存**。
4. 回到 **插件市场**，刷新列表。
5. 搜索 **领克签到助手** 或 **空论坛掷骰子**，点击安装。
6. 配置对应插件并启用。

## 更新插件

1. 修改 `plugins.v3/<插件目录>/__init__.py` 中的 `plugin_version`。
2. 同步更新 `package.v3.json` 中对应插件的 `version` 与 `history`。
3. 推送到 GitHub。
4. 在 MoviePilot 插件市场点击更新/重装；若列表未刷新，可先刷新插件市场。

## 说明

- 空论坛掷骰子·自用版基于社区插件 `Kuanghom/MoviePilot-Plugins` 的 `HdskyDiceBetNatural` 迁移，按 V3 规范改用 `app.sdk` 稳定导入，并改用独立插件 ID 与原版共存。
- 领克签到助手的技术协议参考开源项目 `LynkCoHelper`，已封装为自包含插件客户端。
- 插件数据仅保存在 MoviePilot 插件自身数据目录；升级不会覆盖原有配置。
- 仅供个人学习与自用，请遵守目标站点规则。
