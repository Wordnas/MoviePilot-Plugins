# 论坛动态监控·自用版

- 原作者：jiangbkvir, bfjy（原仓库：`https://github.com/jiangbkvir/MoviePilot-Plugins`）
- 自用版改造：Wordnas（本仓库：`https://github.com/Wordnas/MoviePilot-Plugins`）
- 插件 ID：`ForumRssMonitor`
- 当前版本：`3.0.3`

## 功能

- 监控 RSS/Atom 源（默认 `https://invites.fun/atom/t/xxzx`），按最近小时数（默认 24 小时）与可选关键词推送新帖。
- 监控蜂巢论坛 `fengchao.chat` 新帖，通过 `/api/feed?sort=newest&page=1` 获取，使用浏览器登录 Cookie 鉴权，通知链接指向 `/posts/{slug}`。
- 支持立即运行一次、清除推送缓冲、插件状态页查看最近记录与错误。

## 配置要点

| 配置项 | 说明 |
|--------|------|
| `enabled` / `notify` | 启用插件、发送通知 |
| `interval` / `recent_hours` | 检查间隔（分钟，默认 10）、推送最近小时数（默认 24） |
| `rss_urls` / `cookie` | RSS/Atom 地址列表（一行一个）与登录 Cookie |
| `keywords` | 可选关键词，逗号或换行分隔；留空则只按时间过滤 |
| `pting_enabled` / `pting_cookie` | 启用蜂巢监控与蜂巢登录 Cookie |
| `pting_csrf_token` | 可选；新版蜂巢不需要，仅兼容旧版 Flarum 站点 |
| `pting_base_url` | 蜂巢站点地址，默认 `https://fengchao.chat` |

## 获取蜂巢 Cookie

登录 `fengchao.chat` → F12 → Network → 点任意 api 请求 → 复制 Request Headers 中的 `Cookie` 整串，填入「蜂巢 Cookie」，开启「启用蜂巢监控」，保存后点击「立即运行一次」验证。

## 安装与升级来源

仓库地址：`https://github.com/Wordnas/MoviePilot-Plugins`

升级通过插件市场的来源安装（`force: true`）完成；历史版本说明统一见根目录 `package.v3.json` 的 `history`。

## 安全提示

Cookie 属于个人登录凭据，仅保存在 MoviePilot 插件配置与插件数据目录中，**不要提交到公开仓库**。
