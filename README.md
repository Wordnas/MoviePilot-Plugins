# MoviePilot 插件仓库（自用）

个人自用的 MoviePilot 插件仓库，按官方 V3 插件规范组织。

## 仓库结构

```
.
├── package.v3.json
└── plugins.v3/
    └── hdskydicebetnaturalselfuse/
        ├── __init__.py
        └── README.md
```

## 插件列表

| 插件 | 说明 | 版本 |
|------|------|------|
| 空论坛掷骰子(拟人·自用) | HDSky 掷骰子论坛自动下注，拟人化节奏与浏览路径 | 2.0.0 |

## 在 MoviePilot 中加载

1. 打开 **设置 → 插件 → 插件市场设置**
2. 在「输入插件仓库地址」填入：
   ```
   https://github.com/Wordnas/MoviePilot-Plugins
   ```
3. 点击 **+** 添加，然后 **保存**
4. 回到 **插件市场**，刷新列表，搜索「空论坛掷骰子」并安装
5. 配置中选择天空站点（需在站点管理中先配置好 Cookie），执行周期建议 `*/3 * * * *`

## 说明

- 本仓库插件基于社区插件 `Kuanghom/MoviePilot-Plugins` 的 `HdskyDiceBetNatural` 迁移，按 V3 规范改用 `app.sdk` 稳定导入，并改用独立插件 ID 与原版共存。
- 数据仅保存在插件自身数据目录；升级不会覆盖原有配置。
- 仅供个人学习与自用，请遵守目标站点规则。
