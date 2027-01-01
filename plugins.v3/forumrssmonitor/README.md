# 论坛动态监控·自用版

原作者：jiangbkvir, bfjy；自用版改造：Wordnas。

## 功能

- 监控 RSS/Atom 源（默认 `https://invites.fun/atom/t/xxzx`），按最近小时数（默认 24 小时）与可选关键词推送新帖。
- 监控蜂巢论坛 `fengchao.chat` 新帖，通过 `/api/feed?sort=newest&page=1` 获取，使用浏览器登录 Cookie 鉴权。

## 3.0.1 改动

- 蜂巢站点由已停用的 `pting.club`（Flarum `/api/discussions` + `X-CSRF-Token`）迁移至 `fengchao.chat`；不再要求 CSRF Token，配置项保留以兼容旧站。
- 通知中的原文链接指向新站详情页 `/posts/{slug}`。
- 插件改名为「论坛动态监控·自用版」，作者署名保留原作者并追加 Wordnas。

## 获取蜂巢 Cookie

登录 `fengchao.chat` → F12 → Network → 点任意 api 请求 → 复制 Request Headers 中的 `Cookie` 整串，填入「蜂巢 Cookie」，开启「启用蜂巢监控」，保存后点击「立即运行一次」验证。
