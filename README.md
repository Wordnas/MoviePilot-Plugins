# MoviePilot-Plugins

个人自用的 MoviePilot V3 插件仓库，按官方 V3 插件规范组织。

## 插件列表

| 插件 | 说明 | 版本 |
|------|------|------|
| 论坛动态监控·自用版 | 监控论坛 RSS/Atom 动态和蜂巢(fengchao.chat) API，按最近小时数与可选关键词推送新帖 | 3.0.2 |
| 空论坛掷骰子·自用版 | HDSky 掷骰子论坛自动下注：固定起始侧倍投（未中×2、开出换边）、本轮亏损止损停注（下注前预判不超调）、开奖时间窗、休息时段暂停下注（无拟人行为） | 3.0.21 |
| 领克签到助手 | 每日自动签到、分享任务，并把执行结果推送到 MoviePilot 已配置的通知渠道 | 0.1.3 |

## 仓库结构

```text
.
├── package.v3.json
├── README.md
├── icons/
│   ├── forumrssmonitor.png
│   └── lynkco.png
└── plugins.v3/
    ├── forumrssmonitor/
    │   ├── __init__.py
    │   └── README.md
    ├── hdskydicebetnaturalselfuse/
    │   ├── __init__.py
    │   └── README.md
    └── lynkcosigninassistant/
        ├── __init__.py
        ├── client.py
        └── README.md
```

### 论坛动态监控·自用版

1. 在插件配置中填写 RSS/Atom 地址（默认 `https://invites.fun/atom/t/xxzx`）；需要登录的源填写对应浏览器 Cookie。
2. 蜂巢监控默认关闭；开启「启用蜂巢监控」并填入 `fengchao.chat` 登录 Cookie，保存后点击「立即运行一次」验证。
3. 新版蜂巢通过 `/api/feed?sort=newest&page=1` 获取帖子列表，无需 `X-CSRF-Token`；该配置项仅作旧版 Flarum 兼容保留。
4. 凭据仅保存在 MoviePilot 插件配置与插件数据目录中，**不要提交到公开仓库**。
5. 详细配置与作者信息见 `plugins.v3/forumrssmonitor/README.md`。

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
5. 搜索 **论坛动态监控**、**领克签到助手** 或 **空论坛掷骰子**，点击安装。
6. 配置对应插件并启用。

## 更新插件

1. 修改 `plugins.v3/<插件目录>/__init__.py` 中的 `plugin_version`。
2. 同步更新 `package.v3.json` 中对应插件的 `version` 与 `history`（所有版本历史统一写 `本次更新：\n- 解决了一些已知问题。`）。
3. 推送到 GitHub，并刷新插件市场缓存后回读版本信息。
4. 在 MoviePilot 插件市场执行带 `force: true` 的来源安装完成升级；升级不会覆盖原有配置。

## 说明

- 论坛动态监控·自用版基于社区插件 `jiangbkvir/MoviePilot-Plugins` 的 `ForumRssMonitor` 迁移，保留原作者署名 `jiangbkvir, bfjy`，自用版改造 `Wordnas`，并把蜂巢站点从已停用的 `pting.club` 切换为 `fengchao.chat`。
- 空论坛掷骰子·自用版基于社区插件 `Kuanghom/MoviePilot-Plugins` 的 `HdskyDiceBetNatural` 迁移，按 V3 规范改用 `app.sdk` 稳定导入，并改用独立插件 ID 与原版共存。
- 领克签到助手的技术协议参考开源项目 `LynkCoHelper`，已封装为自包含插件客户端。
- 插件数据仅保存在 MoviePilot 插件自身数据目录；升级不会覆盖原有配置。
- 仅供个人学习与自用，请遵守目标站点规则。
