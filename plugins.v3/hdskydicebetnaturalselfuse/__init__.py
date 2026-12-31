import math
import re
import random
import threading
import time
from collections import Counter
from datetime import datetime, timedelta, date
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, quote

import pytz
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.sdk.config import settings
from app.db.oper.site import SiteOper
from app.sdk.network import SitesHelper
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase
from app.schemas import NotificationType
from app.sdk.network import RequestUtils


class HdskyDiceBetNaturalSelfUse(_PluginBase):
    """HDSky 空论坛掷骰子自用版：按 MoviePilot V3 规范迁移，保留拟人节奏与浏览路径。"""

    plugin_name = "空论坛掷骰子·自用版"
    plugin_desc = "倍投下注：抖动调度、开奖时间窗、进帖停顿、假浏览；支持手动中止当日投注；评分短讯每日清空"
    # 相对文件名：与官方插件一致，走前端本地 ./plugin_icon/
    plugin_icon = "random.png"
    plugin_version = "3.0.8"
    plugin_author = "Kuanghom,Wordnas"
    author_url = "https://github.com/Kuanghom/MoviePilot-Plugins"
    plugin_config_prefix = "hdskydicebetnaturalselfuse_"
    plugin_order = 26
    auth_level = 2

    LOG_TAG = "[HdskyDiceBetNaturalSelfUse] "
    BASE_URL = "https://hdsky.me"
    FORUM_ID = 71
    DEFAULT_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    BET_TYPES = ("豹子", "顺子", "大", "小")
    # 官方近似赔率（净利润倍数，几乎不抽水）
    ODDS = {"大": 1.29, "小": 1.29, "顺子": 7.8, "豹子": 33.0}
    # 倍投方向校验用（保留大/小两种主方向）
    BET_SIDES = ("大", "小")
    RATING_PM_RE = re.compile(r"管理员在您的帖子#\d+评分")
    TOPIC_TITLE_RE = re.compile(
        r"本轮开奖时间:\s*(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})"
        r"(?:\s*【\s*(豹子|顺子|大|小)\s+([\d,]+)\s*】)?"
    )
    BET_BODY_RE = re.compile(
        r"^(豹子|顺子|大|小)\s+(?:\u00a0|\s)*(\d+(?:\.\d+)?[wW]?)\s*$",
        re.I,
    )
    RESULT_IN_TITLE_RE = re.compile(r"【\s*(豹子|顺子|大|小)\s+")
    # 群聊区同款：按站名白名单过滤（天空）
    TARGET_SITE_NAMES = ("天空",)

    _enabled = False
    _notify = False
    _onlyonce = False
    _pause_until_next_day = False  # 一次性：中止当日投注，次日非休息时段恢复
    _cron = "*/3 * * * *"  # 推荐 */3：频次与拟人的平衡点；实际以 MP 已保存配置为准（fallback */5）
    _site_id: Optional[int] = None
    _cookie = ""
    _ua = DEFAULT_UA
    _use_proxy = True
    _site_name = ""
    _bet_mode = "martingale"  # 仅保留倍投模式
    _bet_amount = 100
    _reply_interval = 30
    _max_daily_bets: Optional[int] = None
    _max_daily_tickets: Optional[int] = None
    _stop_loss: Optional[int] = None
    _martingale_start_side = "大"
    # 本地决策（不依赖 AI）：方向来源 trend/anti/fixed，及平票、保护线、封顶、冷却
    _direction_mode = "trend"
    _trend_n = 5
    _tie_policy = "keep"
    _flat_below: Optional[int] = None
    _max_level: Optional[int] = None
    _cooldown_minutes: Optional[int] = None
    _last_get_reason = ""  # 最近一次 GET 结果：""/cookie_invalid/network/http_<code>
    _last_plan_skip = ""
    _auto_delete_rating_pm = True
    _history_days = 90
    # 拟人行为
    _humanize = True
    _scan_jitter_sec = 90
    # 推荐参数（仅注释，不写死；实际值以 MP 配置为准）
    # 发帖下限 3 分：兼顾窗口覆盖与不贴开奖线；再小会贴近开奖、风险上升
    _bet_before_draw_min = 8
    _bet_before_draw_max = 10
    DRAW_CYCLE_MAX_MIN = 10          # 站点倒计时约 10 分，封顶不变
    _pre_bet_delay_min = 8
    _pre_bet_delay_max = 45          # 推荐 30：真人阅读节奏，45 偏长会吃掉窗口
    _reply_jitter_ratio = 0.4
    _skip_bet_prob = 0.15            # 保留 0.15：拟人核心，勿调低
    _amount_jitter_pct = 0.05
    _idle_hours = "2-7"
    _fake_browse_max = 2             # 保留 2：拟人动作，勿调低
    _one_topic_per_run = True
    _username = ""
    _scheduler: Optional[BackgroundScheduler] = None
    _run_lock = threading.Lock()
    _last_referer: Optional[str] = None

    @staticmethod
    def _cfg(config: dict, key: str, default):
        """读取配置：用户输入（含 0 / False）严格优先；仅当字段缺失或空串时才用默认值。
        避免 `config.get(k) or default` 把用户显式填写的 0 误判为未配置。"""
        value = config.get(key)
        return default if value is None or value == "" else value

    @classmethod
    def _cfg_int(cls, config: dict, key: str, default: int, lo: int, hi: int) -> int:
        """读取整数配置：非法值/溢出/超界一律钳制到 [lo, hi]，保证 init_plugin 不抛异常。"""
        value = cls._cfg(config, key, default)
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            n = default
        return max(lo, min(hi, n))

    @staticmethod
    def _cfg_str(config: dict, key: str, default: str) -> str:
        value = config.get(key)
        if value is None or value == "":
            return default
        return str(value).strip()

    @staticmethod
    def _safe_cron(raw: str) -> str:
        """校验 cron 表达式；非法时回退 */5，避免 get_service 抛异常导致定时任务注册失败。"""
        text = (raw or "").strip()
        if not text:
            return "*/5 * * * *"
        try:
            CronTrigger.from_crontab(text)
            return text
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"{HdskyDiceBetNaturalSelfUse.LOG_TAG}执行周期表达式无效({text})，回退 */5 * * * *: {e}"
            )
            return "*/5 * * * *"

    def get_data(self, key: Optional[str] = None):
        """读插件状态：状态库（Postgres）瞬时不可用时短暂重试，仍失败则抛出，由本轮优雅跳过。"""
        last: Optional[Exception] = None
        for attempt in range(3):
            try:
                return super().get_data(key)
            except Exception as e:  # noqa: BLE001
                last = e
                if attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
        raise last  # type: ignore[misc]

    def save_data(self, key: str, value: Any):
        """写插件状态：同上，重试 3 次；仍失败则抛出。"""
        last: Optional[Exception] = None
        for attempt in range(3):
            try:
                return super().save_data(key, value)
            except Exception as e:  # noqa: BLE001
                last = e
                if attempt < 2:
                    time.sleep(0.4 * (attempt + 1))
        raise last  # type: ignore[misc]

    def init_plugin(self, config: dict = None):
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        self._notify = bool(config.get("notify"))
        self._onlyonce = bool(config.get("onlyonce"))
        self._pause_until_next_day = bool(config.get("pause_until_next_day", False))
        self._cron = self._safe_cron(self._cfg_str(config, "cron", "*/5 * * * *"))
        self._site_id = self._normalize_site_id(config.get("site_id"))
        self._bet_mode = "martingale"  # 固定为倍投模式
        self._bet_amount = self._clamp_amount(self._cfg(config, "bet_amount", 500))
        self._reply_interval = self._clamp_interval(self._cfg(config, "reply_interval", 30))
        self._max_daily_bets = self._to_optional_int(config.get("max_daily_bets"))
        self._max_daily_tickets = self._to_optional_int(config.get("max_daily_tickets"))
        self._stop_loss = self._to_optional_int(config.get("stop_loss"))
        side = self._cfg_str(config, "martingale_start_side", "大")
        self._martingale_start_side = side if side in ("大", "小") else "大"
        dm = self._cfg_str(config, "direction_mode", "trend").lower()
        self._direction_mode = dm if dm in ("fixed", "trend", "anti") else "trend"
        self._trend_n = self._cfg_int(config, "trend_n", 5, 1, 20)
        tp = self._cfg_str(config, "tie_policy", "keep")
        self._tie_policy = tp if tp in ("keep", "skip", "大", "小") else "keep"
        self._flat_below = self._to_optional_int(config.get("flat_below"))
        self._max_level = self._to_optional_int(config.get("max_level"))
        self._cooldown_minutes = self._to_optional_int(config.get("cooldown_minutes"))
        self._auto_delete_rating_pm = bool(config.get("auto_delete_rating_pm", True))
        self._history_days = self._cfg_int(config, "history_days", 90, 7, 3650)
        self._humanize = bool(config.get("humanize", True))
        self._scan_jitter_sec = self._cfg_int(config, "scan_jitter_sec", 90, 0, 600)
        self._bet_before_draw_min = self._cfg_int(config, "bet_before_draw_min", 8, 0, 10)  # 推荐 3，仅提示不强制
        self._bet_before_draw_max = max(
            self._bet_before_draw_min,
            self._cfg_int(config, "bet_before_draw_max", 10, 0, 10),
        )
        self._pre_bet_delay_min = self._cfg_int(config, "pre_bet_delay_min", 8, 0, 300)
        self._pre_bet_delay_max = max(
            self._pre_bet_delay_min,
            self._cfg_int(config, "pre_bet_delay_max", 45, 0, 300),  # 推荐 30，仅提示不强制
        )
        try:
            self._reply_jitter_ratio = min(
                0.9, max(0.0, float(self._cfg(config, "reply_jitter_ratio", 0.4)))
            )
        except (TypeError, ValueError):
            self._reply_jitter_ratio = 0.4
        try:
            self._skip_bet_prob = min(
                0.8, max(0.0, float(self._cfg(config, "skip_bet_prob", 0.15)))
            )
        except (TypeError, ValueError):
            self._skip_bet_prob = 0.15
        try:
            self._amount_jitter_pct = min(
                0.3, max(0.0, float(self._cfg(config, "amount_jitter_pct", 0.05)))
            )
        except (TypeError, ValueError):
            self._amount_jitter_pct = 0.05
        self._idle_hours = self._cfg_str(config, "idle_hours", "2-7")
        self._fake_browse_max = self._cfg_int(config, "fake_browse_max", 2, 0, 10)
        self._one_topic_per_run = bool(config.get("one_topic_per_run", True))
        try:
            self._username = str(self.get_data("username") or "").strip()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"{self.LOG_TAG}读取用户名失败（不影响初始化）: {e}")
            self._username = ""

        # 站点固定为天空（HDSky）：不再提供选择项，运行时自动匹配站点管理中的天空站
        hdsky_sites = self._list_hdsky_sites()
        usable_sites = [
            (self._normalize_site_id(s.get("id")), s)
            for s in hdsky_sites
            if isinstance(s, dict) and self._normalize_site_id(s.get("id")) is not None
        ]
        valid_ids = {sid for sid, _ in usable_sites}
        if self._site_id not in valid_ids:
            if usable_sites:
                self._site_id, first_site = usable_sites[0]
                logger.info(
                    f"{self.LOG_TAG}自动匹配天空站点: {first_site.get('name')}#{self._site_id}"
                )
            else:
                self._site_id = None
                logger.warning(
                    f"{self.LOG_TAG}未在站点管理中找到天空（hdsky.me），请先添加并配置 Cookie"
                )


        self.stop_service()
        if self._onlyonce and self._enabled:
            self._onlyonce = False
            config["onlyonce"] = False
            self.update_config(config)
            self._scheduler = BackgroundScheduler(timezone=settings.TZ)
            self._scheduler.add_job(
                func=self.run_once,
                trigger="date",
                run_date=datetime.now(tz=pytz.timezone(settings.TZ)) + timedelta(seconds=3),
                kwargs={"skip_jitter": True},
                name="空论坛掷骰子·拟人 立即执行",
            )
            if self._scheduler.get_jobs():
                self._scheduler.start()
                logger.info(f"{self.LOG_TAG}已加入立即执行任务")

        # 一次性开关：用户勾选「中止今日投注」→ 打停注标记 + 自动复位开关
        if self._pause_until_next_day and self._enabled:
            config["pause_until_next_day"] = False
            self.update_config(config)
            self._activate_manual_pause()

    def _activate_manual_pause(self):
        """用户主动中止当日投注：打 halted_by_manual 标记，次日跨日按初始金额重置恢复。"""
        st = dict(self.get_data("martingale") or {})
        st["halted_by_manual"] = True
        st["date"] = self._today_str()
        self.save_data("martingale", st)
        logger.info(f"{self.LOG_TAG}已手动中止当日投注，次日非休息时段按初始金额恢复")
        self._notify_manual_pause()

    def _notify_manual_pause(self):
        """手动中止当日投注时推送一次通知。"""
        if not self._notify:
            return
        title = "【⏸️ 空论坛已中止今日投注】"
        text = (
            f"📢 执行结果\n"
            f"━━━━━━━━━━\n"
            f"🕐 时间：{self._now_str()}\n"
            f"⏸️ 状态：已中止今日投注\n"
            f"💬 原因：用户主动中止\n"
            f"━━━━━━━━━━\n"
            f"ℹ️ 次日非休息时段将按初始金额自动恢复\n"
            f"━━━━━━━━━━"
        )
        try:
            self._send_notification(title=title, text=text)
            logger.info(f"{self.LOG_TAG}已通知手动中止今日投注")
        except Exception as e:
            logger.warning(f"{self.LOG_TAG}手动中止通知失败: {e}")

    def get_state(self) -> bool:
        return self._enabled

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return []

    def get_service(self) -> List[Dict[str, Any]]:
        if not self._enabled or not self._cron:
            return []
        try:
            trigger = CronTrigger.from_crontab(self._cron)
        except Exception as e:  # noqa: BLE001
            logger.error(
                f"{self.LOG_TAG}执行周期表达式无效({self._cron})，未注册定时任务: {e}"
            )
            return []
        return [
            {
                "id": "HdskyDiceBetNaturalSelfUse.Run",
                "name": "空论坛掷骰子·拟人",
                "trigger": trigger,
                "func": self.run_once,
                "kwargs": {},
            }
        ]

    def stop_service(self):
        try:
            if self._scheduler:
                self._scheduler.remove_all_jobs()
                if self._scheduler.running:
                    self._scheduler.shutdown(wait=False)
                self._scheduler = None
        except Exception as e:
            logger.error(f"{self.LOG_TAG}停止调度器失败: {e}")

    # ------------------------------------------------------------------ #
    # 配置页 / 详情页
    # ------------------------------------------------------------------ #
    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        cron_field = "VTextField"  # V3 稳定前端：cron 文本输入
        site_alert = None
        if not self._list_hdsky_sites():
            site_alert = {
                "component": "VAlert",
                "props": {
                    "type": "warning",
                    "variant": "tonal",
                    "text": "未在站点管理中找到天空（hdsky.me）。请先添加并配置 Cookie。",
                },
            }
        form_content = [
            # 顶部：四个开关同一行，按内容自适应列宽（不再各占固定等分留大空挡），长标签不折行
            {
                "component": "VRow",
                "props": {"class": "ga-6 align-center"},
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": "auto"},
                        "content": [
                            {
                                "component": "VSwitch",
                                "props": {
                                    "model": "enabled",
                                    "label": "启用插件",
                                    "color": "primary",
                                },
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": "auto"},
                        "content": [
                            {
                                "component": "VSwitch",
                                "props": {
                                    "model": "notify",
                                    "label": "开启通知",
                                    "color": "info",
                                },
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": "auto"},
                        "content": [
                            {
                                "component": "VSwitch",
                                "props": {
                                    "model": "onlyonce",
                                    "label": "立即运行一次",
                                    "color": "warning",
                                },
                            }
                        ],
                    },
                    {
                        "component": "VCol",
                        "props": {"cols": "auto"},
                        "content": [
                            {
                                "component": "VSwitch",
                                "props": {
                                    "model": "pause_until_next_day",
                                    "label": "中止今日投注（次日恢复）",
                                    "color": "error",
                                },
                            }
                        ],
                    },
                ],
            },
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VAlert",
                                "props": {
                                    "type": "info",
                                    "variant": "tonal",
                                    "density": "compact",
                                    "text": "🔔 通知：下注成败、开奖盈亏、达上限停止、本轮止损重置、手动中止今日投注、魔力不足时推送。",
                                },
                            }
                        ],
                    }
                ],
            },
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VAlert",
                                "props": {
                                    "type": "error",
                                    "variant": "tonal",
                                    "density": "compact",
                                    "text": "⏸️ 勾选并保存后立即中止当日投注；次日非休息时段按初始金额自动恢复。该开关为一次性，触发后自动复位。",
                                },
                            }
                        ],
                    }
                ],
            },
        ]
        if site_alert:
            form_content.append({"component": "VRow", "content": [{"component": "VCol", "props": {"cols": 12}, "content": [site_alert]}]})
        form_content.extend(
            [
            {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VAlert",
                                                                                "props": {
                                                                                                "type": "success",
                                                                                                "variant": "tonal",
                                                                                                "density": "compact",
                                                                                                "text": "⚙️ 下注核心：仅倍投模式（固定一侧，未中翻倍，开出换边）。"
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "bet_amount",
                                                                                                "label": "下注金额",
                                                                                                "type": "number",
                                                                                                "hint": "100~100000；未中时按此金额翻倍",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VSelect",
                                                                                "props": {
                                                                                                "model": "martingale_start_side",
                                                                                                "label": "倍投起始侧",
                                                                                                "items": [
                                                                                                                {
                                                                                                                                "title": "大",
                                                                                                                                "value": "大"
                                                                                                                },
                                                                                                                {
                                                                                                                                "title": "小",
                                                                                                                                "value": "小"
                                                                                                                }
                                                                                                ],
                                                                                                "hint": "无状态时起始方向，开出后自动换另一侧",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": cron_field,
                                                                                "props": {
                                                                                                "model": "cron",
                                                                                                "label": "执行周期",
                                                                                                "placeholder": "*/5 * * * *",
                                                                                                "hint": "推荐 */3（频次与拟人的平衡）；当前值以你保存的配置为准；拟人启动另有随机抖动",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "reply_interval",
                                                                                                "label": "同帖多注间隔(秒)",
                                                                                                "type": "number",
                                                                                                "hint": "同一帖连续回复间隔，默认 30",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VAlert",
                                                                                "props": {
                                                                                                "type": "warning",
                                                                                                "variant": "tonal",
                                                                                                "density": "compact",
                                                                                                "text": "🛡️ 限额与风控：每日下注次数/观影券按自然天统计，本轮止损按本轮累计盈亏；留空则不限制。"
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "max_daily_bets",
                                                                                                "label": "每日最大下注次数",
                                                                                                "type": "number",
                                                                                                "placeholder": "不填则不限制",
                                                                                                "hint": "已成功下注次数（多注各计 1 次）",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "max_daily_tickets",
                                                                                                "label": "每日观影券次数上限",
                                                                                                "type": "number",
                                                                                                "placeholder": "不填则不限制",
                                                                                                "hint": "评论获观影券续期奖励，达上限停止下注",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "stop_loss",
                                                                                                "label": "本轮亏损止损(魔力)",
                                                                                                "type": "number",
                                                                                                "placeholder": "不填则不限制",
                                                                                                "hint": "本轮亏损达该值后按初始金额重新开始；休息时段暂停则延续",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VAlert",
                                                                                "props": {
                                                                                                "type": "info",
                                                                                                "variant": "tonal",
                                                                                                "density": "compact",
                                                                                                "text": "📮 短讯与记录：评分短讯清理与本地记录留存。"
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 6
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VSwitch",
                                                                                "props": {
                                                                                                "model": "auto_delete_rating_pm",
                                                                                                "label": "评分短讯每日清空",
                                                                                                "color": "primary",
                                                                                                "hint": "每日在休息时段外随机一时刻，删除当前所有评分短讯（不建短讯箱）",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 6
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "history_days",
                                                                                                "label": "本地记录保留天数",
                                                                                                "type": "number",
                                                                                                "placeholder": "90",
                                                                                                "hint": "本地下注记录保留天数",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VAlert",
                                                                                "props": {
                                                                                                "type": "info",
                                                                                                "variant": "tonal",
                                                                                                "density": "compact",
                                                                                                "text": "🎭 拟人行为：抖动启动、开奖时间窗、进帖停顿、假浏览、偶尔跳过、金额微抖。可整体关闭。"
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VSwitch",
                                                                                "props": {
                                                                                                "model": "humanize",
                                                                                                "label": "启用拟人行为",
                                                                                                "color": "primary"
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VSwitch",
                                                                                "props": {
                                                                                                "model": "one_topic_per_run",
                                                                                                "label": "每轮最多下一帖",
                                                                                                "color": "primary"
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "scan_jitter_sec",
                                                                                                "label": "启动抖动上限(秒)",
                                                                                                "type": "number",
                                                                                                "hint": "每次启动前随机 0~N 秒",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "idle_hours",
                                                                                                "label": "不活跃时段",
                                                                                                "type": "text",
                                                                                                "placeholder": "2-7",
                                                                                                "hint": "如 2-7 表示 02:00~07:00 跳过（短讯清理同样避开此时段）",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "bet_before_draw_min",
                                                                                                "label": "最早距开奖(分钟)",
                                                                                                "type": "number",
                                                                                                "max": 10,
                                                                                                "hint": "推荐 3；发帖下限距开奖分钟数，再小会贴近开奖线；选题时会自动预留拟人延迟缓冲",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "bet_before_draw_max",
                                                                                                "label": "最晚距开奖(分钟)",
                                                                                                "type": "number",
                                                                                                "max": 10,
                                                                                                "hint": "站点倒计时约10分钟，实际有效上限固定10分钟（填更大无效）",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "pre_bet_delay_min",
                                                                                                "label": "进帖后最少等待(秒)",
                                                                                                "type": "number",
                                                                                                "hint": "推荐 8；进帖后模拟阅读的等待下限",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "pre_bet_delay_max",
                                                                                                "label": "进帖后最多等待(秒)",
                                                                                                "type": "number",
                                                                                                "hint": "推荐 30；真人阅读节奏，偏大会占用下注窗口（默认 30）",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}, {
                "component": "VRow",
                "content": [
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "skip_bet_prob",
                                                                                                "label": "看了不下概率",
                                                                                                "type": "number",
                                                                                                "hint": "推荐 0.15=15%（拟人核心，勿调低）；0~0.8",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "amount_jitter_pct",
                                                                                                "label": "金额抖动比例",
                                                                                                "type": "number",
                                                                                                "hint": "如 0.05=±5%；倍投链金额不抖",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "reply_jitter_ratio",
                                                                                                "label": "多注间隔抖动比例",
                                                                                                "type": "number",
                                                                                                "hint": "如 0.4 表示间隔 ±40%",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                },
                                {
                                                "component": "VCol",
                                                "props": {
                                                                "cols": 12,
                                                                "md": 3
                                                },
                                                "content": [
                                                                {
                                                                                "component": "VTextField",
                                                                                "props": {
                                                                                                "model": "fake_browse_max",
                                                                                                "label": "假浏览帖数上限",
                                                                                                "type": "number",
                                                                                                "hint": "推荐 2（拟人动作，勿调低）；下注前随机点开 0~N 个已结帖",
                                                                                                "persistent-hint": True
                                                                                }
                                                                }
                                                ]
                                }
                ]
}
            ]
        )
        form_content = list(form_content) + self._local_rule_form_rows()
        return [
            {
                "component": "VForm",
                "content": form_content,
            }
        ], {
            "enabled": False,
            "notify": True,
            "onlyonce": False,
            "pause_until_next_day": False,
            "bet_amount": 500,
            "martingale_start_side": "大",
            "direction_mode": "trend",
            "trend_n": 5,
            "tie_policy": "keep",
            "flat_below": "",
            "max_level": 3,
            "cooldown_minutes": 11,
            "auto_delete_rating_pm": True,
            "reply_interval": 30,
            "cron": "*/3 * * * *",  # 推荐 */3（频次与拟人的平衡）
            "max_daily_bets": "",
            "max_daily_tickets": "",
            "stop_loss": "",
            "history_days": 90,
            "humanize": True,
            "one_topic_per_run": True,
            "scan_jitter_sec": 90,
            "idle_hours": "2-7",
            "bet_before_draw_min": 3,   # 推荐 3
            "bet_before_draw_max": 10,
            "pre_bet_delay_min": 8,
            "pre_bet_delay_max": 30,    # 推荐 30
            "skip_bet_prob": 0.15,
            "amount_jitter_pct": 0.05,
            "reply_jitter_ratio": 0.4,
            "fake_browse_max": 2,
        }

    def get_page(self) -> List[dict]:
        history = self.get_data("history") or []
        last_run = self.get_data("last_run") or {}
        username = self.get_data("username") or self._username or "—"
        site_name = self.get_data("site_name") or self._site_name or "天空"
        bonus_text = self._bonus_text()
        bonus_time = self.get_data("bonus_time") or "—"
        today = self._today_str()
        day_pl = self._summarize_pl(history, "day")
        week_pl = self._summarize_pl(history, "week")
        month_pl = self._summarize_pl(history, "month")
        all_pl = self._summarize_pl(history, "all")
        tickets_today = int((self.get_data("tickets_by_day") or {}).get(today, 0) or 0)
        bets_today = self._count_bets_on(history, today)
        pending_cnt = sum(1 for h in history if h.get("profit") is None)
        win_rate = (
            f"{(all_pl.get('wins', 0) / all_pl.get('settled', 1) * 100):.0f}%"
            if all_pl.get("settled")
            else "—"
        )
        next_run = self._next_cron_time()
        bonus_ser = self._bonus_series_points()
        h24 = self._last24h_stats(history)

        def pl_color(v: float) -> str:
            if v > 0:
                return "success"
            if v < 0:
                return "error"
            return "secondary"

        mode_map = {
            "martingale": "倍投",
            "manual": "手动",
        }
        rows = []
        for item in sorted(history, key=lambda x: x.get("time", ""), reverse=True)[:100]:
            profit = item.get("profit")
            if profit is None:
                status_text, status_color = "待结算", "warning"
                profit_text = "—"
            elif int(profit) > 0:
                status_text, status_color = "盈利", "success"
                profit_text = f"+{int(profit)}"
            elif int(profit) < 0:
                status_text, status_color = "亏损", "error"
                profit_text = str(int(profit))
            else:
                status_text, status_color = "持平", "secondary"
                profit_text = "0"
            rows.append(
                {
                    "component": "tr",
                    "content": [
                        {"component": "td", "text": item.get("time", "—")},
                        {
                            "component": "td",
                            "content": [
                                {
                                    "component": "VChip",
                                    "props": {
                                        "color": status_color,
                                        "size": "small",
                                        "variant": "flat",
                                    },
                                    "text": status_text,
                                }
                            ],
                        },
                        {
                            "component": "td",
                            "content": [
                                {
                                    "component": "a",
                                    "props": {
                                        "href": item.get("url") or "#",
                                        "target": "_blank",
                                    },
                                    "text": f"#{item.get('topic_id', '')}",
                                }
                            ],
                        },
                        {
                            "component": "td",
                            "text": f"{item.get('bet_type', '')} {item.get('amount', '')}",
                        },
                        {
                            "component": "td",
                            "text": mode_map.get(str(item.get("mode")), str(item.get("mode") or "—")),
                        },
                        {"component": "td", "text": str(item.get("result") or "—")},
                        {
                            "component": "td",
                            "content": [
                                {
                                    "component": "span",
                                    "props": {
                                        "class": f"text-{status_color}"
                                        if profit is not None
                                        else ""
                                    },
                                    "text": profit_text,
                                }
                            ],
                        },
                        {
                            "component": "td",
                            "text": "🎫" if item.get("got_ticket") else "—",
                        },
                    ],
                }
            )

        draw_history = self.get_data("draw_history") or []
        mg = self._ensure_martingale_day(persist=False)
        mg_text = (
            f"倍投状态：{mg.get('side') or self._martingale_start_side} "
            f"{self._planned_martingale_amount(mg)}"
            f"｜本轮 {int(mg.get('round_pl') or 0):+d}"
            if (self._bet_mode or "").lower() == "martingale" or mg
            else ""
        )

        page_blocks = [
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "tonal", "class": "mb-2"},
                                "content": [
                                    {
                                        "component": "VCardText",
                                        "props": {"class": "d-flex flex-wrap ga-4"},
                                        "content": [
                                            {
                                                "component": "div",
                                                "text": f"站点：{site_name}",
                                            },
                                            {"component": "div", "text": f"用户：{username}"},
                                            {
                                                "component": "div",
                                                "props": {"class": "text-primary font-weight-medium"},
                                                "text": f"魔力值：{bonus_text}",
                                            },
                                            {
                                                "component": "div",
                                                "text": f"上次执行：{last_run.get('time', '—')}",
                                            },
                                            {
                                                "component": "div",
                                                "text": f"下次周期：{next_run}",
                                            },
                                            {
                                                "component": "div",
                                                "props": {"class": "text-medium-emphasis"},
                                                "text": str(last_run.get("message") or ""),
                                            },
                                            *(
                                                [
                                                    {
                                                        "component": "div",
                                                        "props": {"class": "text-primary"},
                                                        "text": mg_text,
                                                    }
                                                ]
                                                if mg_text
                                                else []
                                            ),
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            },
            {
                "component": "VRow",
                "content": [
                    self._metric_card(
                        "魔力值",
                        bonus_text,
                        f"同步于 {bonus_time}",
                        "deep-purple",
                        "mdi-star-four-points",
                        spark=self._sparkline_svg([p[1] for p in bonus_ser]),
                    ),
                    self._metric_card(
                        "24 小时盈亏",
                        f"{h24.get('net', 0):+d}",
                        f"赢 {h24.get('win', 0):+,d} · 输 {h24.get('loss', 0):+,d} · "
                        f"{h24.get('settled', 0)} 局",
                        pl_color(h24.get("net", 0)),
                        "mdi-chart-areaspline",
                    ),
                    self._metric_card(
                        "今日盈亏",
                        f"{day_pl.get('profit', 0):+d}",
                        f"已结算 {day_pl.get('settled', 0)} / 下注 {day_pl.get('bets', 0)}",
                        pl_color(day_pl.get("profit", 0)),
                        "mdi-calendar-today",
                    ),
                    self._metric_card(
                        "本周盈亏",
                        f"{week_pl.get('profit', 0):+d}",
                        f"胜 {week_pl.get('wins', 0)} / 负 {week_pl.get('losses', 0)}",
                        pl_color(week_pl.get("profit", 0)),
                        "mdi-calendar-week",
                    ),
                    self._metric_card(
                        "本月盈亏",
                        f"{month_pl.get('profit', 0):+d}",
                        f"胜 {month_pl.get('wins', 0)} / 负 {month_pl.get('losses', 0)}",
                        pl_color(month_pl.get("profit", 0)),
                        "mdi-calendar-month",
                    ),
                    self._metric_card(
                        "今日下注",
                        str(bets_today)
                        + (f" / {self._max_daily_bets}" if self._max_daily_bets else ""),
                        f"待结算 {pending_cnt} 笔",
                        "primary",
                        "mdi-dice-multiple",
                    ),
                    self._metric_card(
                        "累计胜率",
                        win_rate,
                        f"胜 {all_pl.get('wins', 0)} / 负 {all_pl.get('losses', 0)}",
                        "info",
                        "mdi-chart-line",
                    ),
                    self._metric_card(
                        "今日观影券",
                        str(tickets_today)
                        + (
                            f" / {self._max_daily_tickets}"
                            if self._max_daily_tickets
                            else ""
                        ),
                        "自然天累计",
                        "warning",
                        "mdi-ticket-confirmation",
                    ),
                    self._metric_card(
                        "本轮止损",
                        f"-{self._stop_loss}" if self._stop_loss is not None else "—",
                        f"本轮盈亏 {self._round_profit():+d}",
                        "secondary",
                        "mdi-shield-check",
                    ),
                ],
            },
            self._build_bonus_chart_card(bonus_ser),
            self._build_draw_history_card(draw_history),
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VCard",
                                "props": {"variant": "outlined"},
                                "content": [
                                    {
                                        "component": "VCardTitle",
                                        "props": {"class": "d-flex align-center"},
                                        "content": [
                                            {
                                                "component": "VIcon",
                                                "props": {"class": "mr-2"},
                                                "text": "mdi-history",
                                            },
                                            {"component": "span", "text": "空论坛下注历史"},
                                        ],
                                    },
                                    {
                                        "component": "VCardText",
                                        "content": [
                                            {
                                                "component": "VTable",
                                                "props": {
                                                    "hover": True,
                                                    "density": "compact",
                                                },
                                                "content": [
                                                    {
                                                        "component": "thead",
                                                        "content": [
                                                            {
                                                                "component": "tr",
                                                                "content": [
                                                                    {"component": "th", "text": "时间"},
                                                                    {"component": "th", "text": "状态"},
                                                                    {"component": "th", "text": "帖子"},
                                                                    {"component": "th", "text": "下注"},
                                                                    {"component": "th", "text": "模式"},
                                                                    {"component": "th", "text": "开奖"},
                                                                    {"component": "th", "text": "盈亏"},
                                                                    {"component": "th", "text": "观影券"},
                                                                ],
                                                            }
                                                        ],
                                                    },
                                                    {
                                                        "component": "tbody",
                                                        "content": rows
                                                        or [
                                                            {
                                                                "component": "tr",
                                                                "content": [
                                                                    {
                                                                        "component": "td",
                                                                        "props": {"colspan": 8},
                                                                        "text": "暂无下注记录",
                                                                    }
                                                                ],
                                                            }
                                                        ],
                                                    },
                                                ],
                                            }
                                        ],
                                    },
                                ],
                            }
                        ],
                    }
                ],
            },
        ]
        return page_blocks

    def _build_draw_history_card(self, draw_history: List[dict]) -> dict:
        """最近 50 局开奖格子（样式对齐蜂巢签到日历）。"""
        # 存的是新→旧，展示时左→右、上→下为旧→新更易读走势
        items = list(reversed(draw_history[:50]))
        cols = 10
        color_map = {
            "大": ("rgba(76, 175, 80, 0.18)", "#2E7D32"),
            "小": ("rgba(33, 150, 243, 0.18)", "#1565C0"),
            "顺子": ("rgba(255, 152, 0, 0.18)", "#EF6C00"),
            "豹子": ("rgba(244, 67, 54, 0.18)", "#C62828"),
        }
        grid_rows = []
        if not items:
            grid_rows.append(
                {
                    "component": "div",
                    "props": {"class": "text-medium-emphasis text-caption"},
                    "text": "暂无开奖缓存，执行一次任务后自动刷新",
                }
            )
        else:
            for i in range(0, len(items), cols):
                chunk = items[i : i + cols]
                cells = []
                for idx, entry in enumerate(chunk):
                    result = str(entry.get("result") or "?")
                    short = {"大": "大", "小": "小", "顺子": "顺", "豹子": "豹"}.get(
                        result, result[:1]
                    )
                    bg, fg = color_map.get(result, ("rgba(158,158,158,0.12)", "#616161"))
                    seq = i + idx + 1
                    cells.append(
                        {
                            "component": "div",
                            "props": {
                                "class": "d-flex justify-center align-center",
                                "style": f"width: {100 / cols}%;",
                            },
                            "content": [
                                {
                                    "component": "div",
                                    "props": {
                                        "class": "d-flex flex-column justify-center align-center",
                                        "style": (
                                            f"width: 36px; height: 36px; border-radius: 6px; "
                                            f"background-color: {bg}; color: {fg}; margin: 2px;"
                                        ),
                                        "title": (
                                            f"#{entry.get('topic_id', '')} "
                                            f"{entry.get('draw_time') or ''} {result}"
                                        ),
                                    },
                                    "content": [
                                        {
                                            "component": "div",
                                            "props": {
                                                "style": "font-size: 0.6rem; line-height: 1; opacity: 0.65;"
                                            },
                                            "text": str(seq),
                                        },
                                        {
                                            "component": "div",
                                            "props": {
                                                "class": "font-weight-bold",
                                                "style": "font-size: 0.85rem; line-height: 1.1;",
                                            },
                                            "text": short,
                                        },
                                    ],
                                }
                            ],
                        }
                    )
                # 末行补空位对齐
                while len(cells) < cols:
                    cells.append(
                        {
                            "component": "div",
                            "props": {"style": f"width: {100 / cols}%; height: 40px;"},
                        }
                    )
                grid_rows.append(
                    {
                        "component": "div",
                        "props": {"class": "d-flex justify-space-between mb-1"},
                        "content": cells,
                    }
                )

        legend = {
            "component": "div",
            "props": {
                "class": "d-flex justify-center mt-2 flex-wrap",
                "style": "font-size: 0.75rem; gap: 10px;",
            },
            "content": [
                {
                    "component": "div",
                    "props": {"class": "d-flex align-center"},
                    "content": [
                        {
                            "component": "div",
                            "props": {
                                "style": "width: 8px; height: 8px; border-radius: 50%; "
                                "background-color: #4CAF50; margin-right: 4px;"
                            },
                        },
                        {"component": "span", "text": "大"},
                    ],
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex align-center"},
                    "content": [
                        {
                            "component": "div",
                            "props": {
                                "style": "width: 8px; height: 8px; border-radius: 50%; "
                                "background-color: #2196F3; margin-right: 4px;"
                            },
                        },
                        {"component": "span", "text": "小"},
                    ],
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex align-center"},
                    "content": [
                        {
                            "component": "div",
                            "props": {
                                "style": "width: 8px; height: 8px; border-radius: 50%; "
                                "background-color: #FF9800; margin-right: 4px;"
                            },
                        },
                        {"component": "span", "text": "顺子"},
                    ],
                },
                {
                    "component": "div",
                    "props": {"class": "d-flex align-center"},
                    "content": [
                        {
                            "component": "div",
                            "props": {
                                "style": "width: 8px; height: 8px; border-radius: 50%; "
                                "background-color: #F44336; margin-right: 4px;"
                            },
                        },
                        {"component": "span", "text": "豹子"},
                    ],
                },
            ],
        }
        grid_rows.append(legend)

        return {
            "component": "VRow",
            "content": [
                {
                    "component": "VCol",
                    "props": {"cols": 12, "md": 6},
                    "content": [
                        {
                            "component": "VCard",
                            "props": {"variant": "outlined", "class": "mb-2"},
                            "content": [
                                {
                                    "component": "VCardTitle",
                                    "props": {
                                        "class": "d-flex align-center justify-center",
                                        "style": "position: relative;",
                                    },
                                    "content": [
                                        {
                                            "component": "VIcon",
                                            "props": {
                                                "class": "mr-2",
                                                "style": "position: absolute; left: 16px;",
                                            },
                                            "text": "mdi-dice-5",
                                        },
                                        {
                                            "component": "span",
                                            "text": f"开奖历史（最近 {len(items)} / 50 局）",
                                        },
                                    ],
                                },
                                {
                                    "component": "VCardText",
                                    "content": grid_rows,
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    @staticmethod
    def _metric_card(
        title: str,
        value: str,
        subtitle: str,
        color: str,
        icon: str,
        spark: str = "",
    ) -> dict:
        card_children = [
            {
                "component": "VCardText",
                "content": [
                    {
                        "component": "div",
                        "props": {"class": "d-flex align-center mb-1"},
                        "content": [
                            {
                                "component": "VIcon",
                                "props": {"size": "small", "class": "mr-1"},
                                "text": icon,
                            },
                            {
                                "component": "span",
                                "props": {"class": "text-caption"},
                                "text": title,
                            },
                        ],
                    },
                    {
                        "component": "div",
                        "props": {"class": "text-h5 font-weight-bold"},
                        "text": value,
                    },
                    {
                        "component": "div",
                        "props": {"class": "text-caption text-medium-emphasis"},
                        "text": subtitle,
                    },
                ],
            }
        ]
        if spark:
            card_children.append(
                {
                    "component": "div",
                    "props": {
                        "style": "position: absolute; right: 12px; top: 12px; "
                        "opacity: .95; pointer-events: none;"
                    },
                    "html": spark,
                }
            )
        return {
            "component": "VCol",
            "props": {"cols": 12, "sm": 6, "md": 4, "lg": 2},
            "content": [
                {
                    "component": "VCard",
                    "props": {
                        "variant": "tonal",
                        "color": color,
                        "class": "mb-2",
                        "style": "position: relative;",
                    },
                    "content": card_children,
                }
            ],
        }

    @staticmethod
    def _fmt_magic(v: float, digits: int = 1) -> str:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return "—"
        if abs(f - round(f)) < 0.05:
            return f"{int(round(f)):,}"
        return f"{f:,.{digits}f}"

    @staticmethod
    def _last24h_stats(history: List[dict]) -> Dict[str, int]:
        """近 24 小时已结算局的盈亏汇总（win/loss/net/settled）。"""
        cutoff = time.time() - 86400
        win = loss = settled = 0
        for h in history or []:
            if not isinstance(h, dict) or h.get("profit") is None:
                continue
            t = str(h.get("time") or "")
            if len(t) < 19:
                continue
            try:
                ts = time.mktime(time.strptime(t[:19], "%Y-%m-%d %H:%M:%S"))
            except (ValueError, OverflowError):
                continue
            if ts < cutoff:
                continue
            try:
                p = int(h.get("profit") or 0)
            except (TypeError, ValueError):
                p = 0
            settled += 1
            if p > 0:
                win += p
            elif p < 0:
                loss += p
        return {"win": win, "loss": loss, "net": win + loss, "settled": settled}

    @staticmethod
    def _sparkline_svg(values: List[float], w: int = 76, h: int = 30) -> str:
        """卡片右上角迷你趋势线（对齐原版看板 spark）。"""
        vals = []
        for v in values or []:
            try:
                vals.append(float(v))
            except (TypeError, ValueError):
                continue
        if len(vals) < 2:
            return ""
        vals = vals[-48:]
        mn, mx = min(vals), max(vals)
        pad = 4
        span = (mx - mn) or 1.0
        pts = []
        for i, v in enumerate(vals):
            x = pad + i * (w - 2 * pad) / max(1, len(vals) - 1)
            y = h - pad - ((v - mn) / span) * (h - 2 * pad)
            pts.append((x, y))
        poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
        lx, ly = pts[-1]
        return (
            f'<svg width="{w}" height="{h}" viewBox="0 0 {w} {h}" '
            f'xmlns="http://www.w3.org/2000/svg" style="display:block">'
            f'<polyline points="{poly}" fill="none" stroke="#f6c453" stroke-width="2" '
            f'stroke-linecap="round" stroke-linejoin="round" opacity=".9"/>'
            f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="3.2" fill="#ffe08a"/></svg>'
        )

    def _bonus_chart_svg(self, points: List[tuple]) -> str:
        """魔力走势面积图（对齐原版看板 renderChart 的样式与交互信息）。"""
        n = len(points)
        if n < 2:
            return ""
        W, H, L, R, T, B = 760, 220, 66, 22, 20, 30
        vals = [p[1] for p in points]
        mn, mx = min(vals), max(vals)
        span = (mx - mn) or max(100.0, mx * 0.01)
        lo = math.floor((mn - span * 0.45) / 50) * 50
        hi = math.ceil((mx + span * 0.25) / 50) * 50
        if hi - lo < 100:
            hi = lo + 100

        def X(i):
            return L + i * (W - L - R) / max(1, n - 1)

        def Y(v):
            return T + (hi - v) / (hi - lo) * (H - T - B)

        parts = []
        for g in range(4):
            gv = lo + (hi - lo) * g / 3
            gy = Y(gv)
            parts.append(
                f'<line x1="{L}" y1="{gy:.1f}" x2="{W - R}" y2="{gy:.1f}" '
                f'stroke="rgba(148,163,184,.14)" stroke-width="1"/>'
                f'<text x="{L - 8}" y="{gy + 3.5:.1f}" text-anchor="end" '
                f'font-size="10.5" fill="#5e6b8c">{self._fmt_magic(round(gv))}</text>'
            )
        pts = [(X(i), Y(v)) for i, (ts, v) in enumerate(points)]
        line = " ".join(
            ("M" if i == 0 else "L") + f"{x:.1f} {y:.1f}"
            for i, (x, y) in enumerate(pts)
        )
        area = (
            line
            + f" L{pts[-1][0]:.1f} {H - B}"
            + f" L{pts[0][0]:.1f} {H - B} Z"
        )
        base_y = Y(points[0][1])
        parts.append(
            '<defs><linearGradient id="hdskyMagArea" x1="0" y1="0" x2="0" y2="1">'
            '<stop offset="0" stop-color="#f6c453" stop-opacity=".30"/>'
            '<stop offset="1" stop-color="#f6c453" stop-opacity="0"/>'
            "</linearGradient></defs>"
        )
        parts.append(
            f'<line x1="{L}" y1="{base_y:.1f}" x2="{W - R}" y2="{base_y:.1f}" '
            f'stroke="rgba(246,196,83,.4)" stroke-dasharray="4 5" stroke-width="1"/>'
            f'<text x="{W - R}" y="{base_y - 5:.1f}" text-anchor="end" '
            f'font-size="10" fill="#8a7647">起点 {self._fmt_magic(points[0][1])}</text>'
        )
        parts.append(f'<path d="{area}" fill="url(#hdskyMagArea)"/>')
        parts.append(
            f'<path d="{line}" fill="none" stroke="#f6c453" stroke-width="2.4" '
            f'stroke-linecap="round" stroke-linejoin="round"/>'
        )
        if n <= 90:
            for i, (x, y) in enumerate(pts):
                last = i == n - 1
                r = 5 if last else 3
                fill = "#ffe08a" if last else "#f6c453"
                parts.append(
                    f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" '
                    f'stroke="#0e1528" stroke-width="2"/>'
                )
                if last:
                    parts.append(
                        f'<circle cx="{x:.1f}" cy="{y:.1f}" r="10" fill="none" '
                        f'stroke="rgba(246,196,83,.35)" stroke-width="1.5"/>'
                    )
        else:
            lx, ly = pts[-1]
            parts.append(
                f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="5" fill="#ffe08a" '
                f'stroke="#0e1528" stroke-width="2"/>'
                f'<circle cx="{lx:.1f}" cy="{ly:.1f}" r="10" fill="none" '
                f'stroke="rgba(246,196,83,.35)" stroke-width="1.5"/>'
            )
        step = max(1, math.ceil(n / 6))
        idxs = list(range(0, n, step))
        if idxs[-1] != n - 1:
            idxs.append(n - 1)
        for i in idxs:
            label = time.strftime("%H:%M", time.localtime(points[i][0]))
            parts.append(
                f'<text x="{X(i):.1f}" y="{H - 8}" text-anchor="middle" '
                f'font-size="10.5" fill="#5e6b8c">{label}</text>'
            )
        lx, ly = pts[-1]
        bw = 78
        bx = min(W - R - bw, max(L, lx - bw / 2))
        by = max(2, ly - 34)
        last_txt = self._fmt_magic(points[-1][1])
        parts.append(
            f'<g><rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="21" rx="6" '
            f'fill="#f6c453"/>'
            f'<text x="{bx + bw / 2:.1f}" y="{by + 14.5:.1f}" text-anchor="middle" '
            f'font-size="11.5" font-weight="700" fill="#1d1505">{last_txt}</text></g>'
        )
        return (
            f'<svg viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg" '
            f'style="display:block;width:100%;height:auto;margin-top:2px">'
            + "".join(parts)
            + "</svg>"
        )

    def _build_bonus_chart_card(self, points: List[tuple]) -> dict:
        """详情页「魔力走势 · 心跳采样」卡片（深色风格对齐原版看板）。"""
        svg = self._bonus_chart_svg(points)
        if svg:
            first_v = points[0][1]
            last_v = points[-1][1]
            diff = last_v - first_v
            pct = (diff / first_v * 100) if first_v else 0.0
            up = diff >= 0
            delta_color = "#4caf50" if up else "#ef5350"
            delta_bg = "rgba(76,175,80,.16)" if up else "rgba(239,83,80,.16)"
            delta_txt = f"{diff:+,.1f}" if abs(diff) < 1000 else f"{diff:+,.0f}"
            meta = (
                f'<span>起点 <b style="color:#e8edf7">{self._fmt_magic(first_v)}</b></span>'
                '<span style="color:#5e6b8c">→</span>'
                f'<span>当前 <b style="color:#ffe08a">{self._fmt_magic(last_v)}</b></span>'
                f'<span style="background:{delta_bg};color:{delta_color};padding:2px 8px;'
                f'border-radius:99px;font-weight:600">{delta_txt} ({pct:+.1f}%)</span>'
            )
            body = svg
            legend = (
                '<div style="display:flex;gap:16px;flex-wrap:wrap;margin-top:8px;'
                'font-size:11px;color:#8f9bb8">'
                '<span><i style="display:inline-block;width:8px;height:8px;border-radius:2px;'
                'background:#f6c453;margin-right:5px"></i>魔力（结算后跳变）</span>'
                '<span><i style="display:inline-block;width:8px;height:8px;border-radius:2px;'
                'background:rgba(246,196,83,.4);margin-right:5px"></i>采样起点基线</span>'
                '<span><i style="display:inline-block;width:8px;height:8px;border-radius:2px;'
                'background:rgba(148,163,184,.4);margin-right:5px"></i>每轮定时采样</span>'
                "</div>"
            )
        else:
            meta = ""
            body = (
                '<div style="height:150px;display:flex;align-items:center;justify-content:center;'
                'color:#5e6b8c;font-size:13px">数据积累中：每次任务同步魔力值后记录一次心跳采样，'
                "积累 2 个点后显示走势…</div>"
            )
            legend = ""
        html = (
            '<div style="background:linear-gradient(180deg,#18223e,#0e162a);'
            'border:1px solid rgba(246,196,83,.18);border-radius:14px;'
            'padding:14px 16px 10px;margin-bottom:8px">'
            '<div style="display:flex;justify-content:space-between;align-items:center;'
            'gap:12px;flex-wrap:wrap;margin-bottom:6px">'
            '<div style="display:flex;align-items:center;gap:8px;color:#e8edf7;'
            'font-weight:700;font-size:14px">'
            '<span style="width:3px;height:14px;border-radius:2px;'
            'background:linear-gradient(180deg,#f6c453,#e0a92e);display:inline-block"></span>'
            "魔力走势 · 心跳采样</div>"
            '<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;'
            f'font-size:12px;color:#8f9bb8">{meta}</div>'
            "</div>" + body + legend + "</div>"
        )
        return {
            "component": "VRow",
            "content": [
                {
                    "component": "VCol",
                    "props": {"cols": 12},
                    "content": [{"component": "div", "html": html}],
                }
            ],
        }

    @staticmethod
    def _summary_card(title: str, summary: Dict[str, Any], color: str) -> dict:
        profit = summary.get("profit", 0)
        return {
            "component": "VCol",
            "props": {"cols": 12, "md": 3},
            "content": [
                {
                    "component": "VCard",
                    "props": {"variant": "tonal", "color": color},
                    "content": [
                        {
                            "component": "VCardText",
                            "content": [
                                {"component": "div", "props": {"class": "text-subtitle-2"}, "text": title},
                                {
                                    "component": "div",
                                    "props": {"class": "text-h5"},
                                    "text": f"{profit:+d}",
                                },
                                {
                                    "component": "div",
                                    "props": {"class": "text-caption"},
                                    "text": f"下注 {summary.get('bets', 0)} 次 | "
                                    f"已结算 {summary.get('settled', 0)} | "
                                    f"胜 {summary.get('wins', 0)} 负 {summary.get('losses', 0)}",
                                },
                            ],
                        }
                    ],
                }
            ],
        }

    # ------------------------------------------------------------------ #
    # 通知（风格对齐蜂巢签到）
    # ------------------------------------------------------------------ #
    def _send_notification(self, title: str, text: str):
        if not self._notify:
            return
        try:
            self.post_message(
                mtype=NotificationType.SiteMessage,
                title=title,
                text=text,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(f"{self.LOG_TAG}通知发送失败（已忽略）: {e}")

    def _try_notify(self, func, *args, **kwargs):
        """通知类附属动作失败只记告警，绝不影响下注、记账与结算主流程。"""
        try:
            return func(*args, **kwargs)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"{self.LOG_TAG}通知处理失败（已忽略）: {e}")
            return None

    def _notify_bet_success(self, record: Dict[str, Any]):
        today = self._today_str()
        history = self.get_data("history") or []
        day_pl = self._summarize_pl(history, "day")
        bets_today = self._count_bets_on(history, today)
        tickets_today = int((self.get_data("tickets_by_day") or {}).get(today, 0) or 0)
        mode_map = {"martingale": "倍投", "manual": "手动"}
        mode_text = mode_map.get(str(record.get("mode")), str(record.get("mode")))
        limit_bet = f" / {self._max_daily_bets}" if self._max_daily_bets else ""
        limit_ticket = f" / {self._max_daily_tickets}" if self._max_daily_tickets else ""
        self._send_notification(
            title="【✅ 空论坛下注成功】",
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{record.get('time') or self._now_str()}\n"
                f"✨ 状态：下注成功\n"
                f"🎲 类型：{record.get('bet_type')} {record.get('amount')}\n"
                f"🧠 模式：{mode_text}\n"
                f"📌 帖子：#{record.get('topic_id')}\n"
                f"⏳ 开奖：{record.get('draw_time') or '—'}\n"
                f"━━━━━━━━━━\n"
                f"📊 今日统计\n"
                f"🧾 下注：{bets_today}{limit_bet} 次\n"
                f"🎫 观影券：{tickets_today}{limit_ticket}\n"
                f"💰 今日盈亏：{day_pl.get('profit', 0):+d}\n"
                f"💫 魔力值：{self._bonus_text()}\n"
                f"━━━━━━━━━━"
            ),
        )

    def _notify_bet_failure(self, topic_id: str, reason: str):
        self._send_notification(
            title="【❌ 空论坛下注失败】",
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{self._now_str()}\n"
                f"❌ 状态：下注失败\n"
                f"📌 帖子：#{topic_id}\n"
                f"💬 原因：{reason}\n"
                f"━━━━━━━━━━"
            ),
        )

    def _notify_settlement(self, item: Dict[str, Any]):
        profit = int(item.get("profit") or 0)
        won = profit > 0
        title = "【🎉 空论坛开奖盈利】" if won else (
            "【💔 空论坛开奖亏损】" if profit < 0 else "【ℹ️ 空论坛已开奖】"
        )
        status = "猜中盈利" if won else ("未中亏损" if profit < 0 else "已结算")
        day_pl = self._summarize_pl(self.get_data("history") or [], "day")
        week_pl = self._summarize_pl(self.get_data("history") or [], "week")
        self._send_notification(
            title=title,
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{self._now_str()}\n"
                f"✨ 状态：{status}\n"
                f"🎲 下注：{item.get('bet_type')} {item.get('amount')}\n"
                f"🏆 开奖：{item.get('result') or '—'}\n"
                f"💵 本局盈亏：{profit:+d}\n"
                f"📌 帖子：#{item.get('topic_id')}\n"
                f"━━━━━━━━━━\n"
                f"📊 汇总\n"
                f"📅 今日盈亏：{day_pl.get('profit', 0):+d}\n"
                f"🗓️ 本周盈亏：{week_pl.get('profit', 0):+d}\n"
                f"🎫 观影券：{'是' if item.get('got_ticket') else '否'}\n"
                f"💫 魔力值：{self._bonus_text()}\n"
                f"━━━━━━━━━━"
            ),
        )

    def _notify_daily_limit_stop(self, kind: str, current: int, limit: int):
        """
        因每日下注次数 / 观影券达上限停止时通知。
        kind: bets | tickets；同一自然日每种原因只发一次，避免 cron 刷屏。
        """
        today = self._today_str()
        state = dict(self.get_data("limit_stop_notified") or {})
        if state.get("date") != today:
            state = {"date": today}
        if state.get(kind):
            return
        state[kind] = True
        self.save_data("limit_stop_notified", state)

        if kind == "bets":
            reason = "每日下注次数已达上限"
            detail = f"🧾 今日下注：{current} / {limit} 次"
            title = "【⏸️ 空论坛停止下注】"
        else:
            reason = "每日观影券次数已达上限"
            detail = f"🎫 今日观影券：{current} / {limit}"
            title = "【⏸️ 空论坛停止下注】"

        day_pl = self._summarize_pl(self.get_data("history") or [], "day")
        self._send_notification(
            title=title,
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{self._now_str()}\n"
                f"⏸️ 状态：已停止自动下注\n"
                f"💬 原因：{reason}\n"
                f"{detail}\n"
                f"💰 今日盈亏：{day_pl.get('profit', 0):+d}\n"
                f"💫 魔力值：{self._bonus_text()}\n"
                f"━━━━━━━━━━\n"
                f"ℹ️ 明日计数重置后将自动恢复\n"
                f"━━━━━━━━━━"
            ),
        )
        logger.info(f"{self.LOG_TAG}已通知达上限停止 kind={kind} {current}/{limit}")

    def _ensure_martingale_day(self, state: Optional[dict] = None, persist: bool = True) -> dict:
        """倍投状态跨日处理。
        - 历史遗留止损停注标记（halted_by_loss=True）：次日按初始设定完整重置；
        - 休息时段暂停等正常跨日：延续整条倍投链（金额/方向/连败/本轮盈亏），仅更新日期。
        - persist=False：只读计算（详情页用），不写回数据。
        """
        state = dict(state if state is not None else (self.get_data("martingale") or {}))
        today = self._today_str()
        if state.get("date") != today:
            if state.get("halted_by_loss") or state.get("halted_by_manual"):
                # 场景①：用户手动中止 / 历史遗留止损停注标记 → 次日按初始设定完整重置
                was_manual = bool(state.get("halted_by_manual"))
                state = {
                    "date": today,
                    "side": self._martingale_start_side or "大",
                    "amount": self._bet_amount,
                    "loss_streak": 0,
                    "round_pl": 0,
                    "halted_by_loss": False,
                    "cooldown_until": 0,
                    "halted_by_manual": False,
                }
                logger.info(
                    f"{self.LOG_TAG}倍投{'手动中止' if was_manual else '历史止损'}后次日重置："
                    f"金额={self._bet_amount} "
                    f"方向={self._martingale_start_side or '大'}，连败与本轮盈亏清零"
                )
            else:
                # 场景②：休息时段暂停等正常跨日 → 延续，仅更新日期
                state = dict(state)
                state["date"] = today
                state.setdefault("side", self._martingale_start_side or "大")
                state.setdefault("amount", self._bet_amount)
                state.setdefault("loss_streak", 0)
                state.setdefault("round_pl", 0)
                state.setdefault("cooldown_until", 0)
                state["halted_by_loss"] = False
                state["halted_by_manual"] = False
                logger.info(
                    f"{self.LOG_TAG}倍投跨日延续（非止损）：金额={state['amount']} "
                    f"方向={state['side']} streak={state['loss_streak']} "
                    f"本轮={int(state.get('round_pl') or 0):+d}"
                )
            if persist:
                self.save_data("martingale", state)
        return state

    def _round_profit(self) -> int:
        """本轮倍投累计盈亏；触及止损重置后归零，时段暂停跨日则延续。"""
        state = self._ensure_martingale_day()
        try:
            return int(state.get("round_pl") or 0)
        except (TypeError, ValueError):
            return 0

    def _reset_martingale_to_initial(self, current_pl: int, tag: str = ""):
        """触及止损线后把倍投重置为设定初始值，继续投注（不中止当日投注）。"""
        st = dict(self.get_data("martingale") or {})
        new_state = {
            "date": self._today_str(),
            "side": self._martingale_start_side or "大",
            "amount": self._bet_amount,
            "loss_streak": 0,
            "round_pl": 0,
            "halted_by_loss": False,
            "halted_by_manual": bool(st.get("halted_by_manual")),
            "cooldown_until": 0,
        }
        self.save_data("martingale", new_state)
        logger.info(
            f"{self.LOG_TAG}{tag}本轮亏损 {current_pl:+d} 达止损线，"
            f"已重置为初始设定：金额={self._bet_amount} 方向={new_state['side']}，继续投注"
        )
        self._try_notify(self._notify_pl_stop, current_pl, self._stop_loss or 0)

    def _check_pl_stop(self) -> bool:
        """兜底：本轮亏损触及止损线时重置为设定初始值并继续投注；返回是否发生重置。"""
        profit = self._round_profit()
        if self._stop_loss is not None and profit <= -abs(self._stop_loss):
            self._reset_martingale_to_initial(profit, "下注前")
            return True
        return False

    def _notify_pl_stop(self, current: int, limit: int):
        """本轮亏损触及止损线并重置为初始设定时通知；每次触发均发送。"""
        reason = "本轮亏损已达止损线，按初始设定重新开始"
        detail = (
            f"🛡️ 止损线：-{limit}\n"
            f"💰 本轮盈亏：{current:+d}\n"
            f"🔄 重置后：{self._bet_amount} 魔力 · {self._martingale_start_side or '大'}"
        )
        title = "【🛡️ 空论坛止损重置】"

        self._send_notification(
            title=title,
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{self._now_str()}\n"
                f"🔄 状态：已重置为初始金额，继续自动下注\n"
                f"💬 原因：{reason}\n"
                f"{detail}\n"
                f"💫 魔力值：{self._bonus_text()}\n"
                f"━━━━━━━━━━\n"
                f"ℹ️ 将从初始金额与起始方向开启新一轮\n"
                f"━━━━━━━━━━"
            ),
        )
        logger.info(f"{self.LOG_TAG}已通知本轮止损重置 current={current} limit={limit}")

    # ------------------------------------------------------------------ #
    # 主流程
    # ------------------------------------------------------------------ #
    def run_once(self, skip_jitter: bool = False):
        if not self._run_lock.acquire(blocking=False):
            logger.warning(f"{self.LOG_TAG}上一次任务仍在执行，跳过")
            return
        try:
            if self._humanize and not skip_jitter and self._scan_jitter_sec > 0:
                jitter = random.randint(0, self._scan_jitter_sec)
                if jitter > 0:
                    logger.info(f"{self.LOG_TAG}拟人启动抖动 {jitter}s")
                    time.sleep(jitter)
            next_run = self._next_cron_time()
            logger.info(f"{self.LOG_TAG}====== 开始执行 ======")
            logger.info(
                f"{self.LOG_TAG}配置: mode={self._bet_mode} "
                f"bet_amount={self._bet_amount} "
                f"interval={self._reply_interval}s humanize={self._humanize} "
                f"window=sel[{self._bet_before_draw_min + self._human_delay_buffer_sec() / 60.0:.1f},"
                f"{self._effective_draw_max_min():g}] bet[{self._bet_before_draw_min},"
                f"{self._effective_draw_max_min():g}]m "
                f"martingale_side={self._martingale_start_side} "
                f"auto_del_pm={self._auto_delete_rating_pm} "
                f"site_id={self._site_id} cron={self._cron} 下次周期≈{next_run}"
            )
            message = self._run_internal()
            try:
                self.save_data(
                    "last_run",
                    {
                        "time": self._now_str(),
                        "message": message,
                        "next_run": next_run,
                    },
                )
            except Exception as e:  # noqa: BLE001
                logger.warning(f"{self.LOG_TAG}last_run 写入失败（不影响本轮结果）: {e}")
            logger.info(f"{self.LOG_TAG}执行结果: {message}")
            logger.info(f"{self.LOG_TAG}====== 结束，下次周期≈{next_run} ======")
        except Exception as e:
            db_down = "OperationalError" in type(e).__name__ or str(
                getattr(type(e), "__module__", "")
            ).startswith("sqlalchemy")
            if db_down:
                # 状态库（Postgres）瞬时不可用：不刷堆栈、不发异常通知，下一周期自动重试
                logger.warning(
                    f"{self.LOG_TAG}状态库暂不可用，本轮跳过（下一周期自动重试）: {e}"
                )
            else:
                logger.error(f"{self.LOG_TAG}执行异常: {e}", exc_info=True)
            try:
                self.save_data(
                    "last_run",
                    {"time": self._now_str(), "message": f"异常: {e}"},
                )
            except Exception:
                logger.warning(f"{self.LOG_TAG}last_run 写入失败（状态库不可用），已忽略")
            if not db_down:
                try:
                    self._send_notification(
                        title="【❌ 空论坛下注异常】",
                        text=(
                            f"📢 执行结果\n"
                            f"━━━━━━━━━━\n"
                            f"🕐 时间：{self._now_str()}\n"
                            f"❌ 状态：执行异常\n"
                            f"💬 原因：{e}\n"
                            f"━━━━━━━━━━"
                        ),
                    )
                except Exception:
                    logger.warning(f"{self.LOG_TAG}异常通知发送失败，已忽略")
        finally:
            self._run_lock.release()

    def _run_internal(self) -> str:
        ok, msg = self._load_site_auth()
        if not ok:
            return msg
        if not self._ensure_username():
            reason = getattr(self, "_last_get_reason", "") or ""
            if reason == "cookie_invalid":
                return "站点 Cookie 无效，请到站点管理更新天空 Cookie"
            if reason.startswith("http_"):
                return f"站点页面获取失败（HTTP {reason[5:]}），本轮跳过"
            if reason == "network":
                return "站点页面获取失败（网络无响应或超时），本轮跳过"
            return "站点 Cookie 无效或无法识别用户名"
        logger.info(f"{self.LOG_TAG}当前用户={self._username}")

        if self._humanize and self._in_idle_hours():
            return f"不活跃时段({self._idle_hours})，跳过下注"

        # 先同步未结算记录与观影券（即使已手动中止，也照常结算/清理）
        self._sync_pending_results()
        self._refresh_today_tickets()
        self._human_pause(0.4, 1.8)

        if self._auto_delete_rating_pm and self._rating_pm_due_today():
            try:
                pm_msg = self._delete_all_rating_messages()
                if pm_msg:
                    logger.info(f"{self.LOG_TAG}评分短讯清空: {pm_msg}")
            except Exception as e:
                logger.warning(f"{self.LOG_TAG}评分短讯清空失败: {e}")
            self._human_pause(0.5, 2.0)

        # 手动中止：当日不再下注（结算/短讯清理仍继续；次日跨日由 _ensure_martingale_day 重置后自动恢复）
        mg_now = dict(self.get_data("martingale") or {})
        if mg_now.get("halted_by_manual") and mg_now.get("date") == self._today_str():
            return "已手动中止今日投注，次日非休息时段按初始金额恢复"

        today = self._today_str()
        history = self.get_data("history") or []
        bets_today = self._count_bets_on(history, today)
        tickets_today = int((self.get_data("tickets_by_day") or {}).get(today, 0) or 0)
        logger.info(
            f"{self.LOG_TAG}今日统计: 下注={bets_today}"
            f"{'/' + str(self._max_daily_bets) if self._max_daily_bets else ''} "
            f"观影券={tickets_today}"
            f"{'/' + str(self._max_daily_tickets) if self._max_daily_tickets else ''}"
        )

        if self._max_daily_bets is not None and bets_today >= self._max_daily_bets:
            self._try_notify(
                self._notify_daily_limit_stop, "bets", bets_today, self._max_daily_bets
            )
            return f"已达每日下注上限 {self._max_daily_bets}"
        if self._max_daily_tickets is not None and tickets_today >= self._max_daily_tickets:
            self._try_notify(
                self._notify_daily_limit_stop,
                "tickets",
                tickets_today,
                self._max_daily_tickets,
            )
            return f"已达每日观影券上限 {self._max_daily_tickets}（今日 {tickets_today}）"

        # 兜底：若存在历史遗留止损停注状态，按初始设定重置后继续投注
        self._check_pl_stop()

        topics = self._list_forum_topics(pages=2)
        self._refresh_draw_history(topics)
        open_topics = [t for t in topics if t.get("open")]
        if self._humanize:
            open_topics = [t for t in open_topics if self._topic_in_select_window(t)]
        logger.info(
            f"{self.LOG_TAG}论坛主题: 解析={len(topics)}，可下注={len(open_topics)}，"
            f"已开奖={sum(1 for t in topics if t.get('result'))}"
            + (
                f"，选题窗={self._bet_before_draw_min + self._human_delay_buffer_sec() / 60.0:.1f}"
                f"-{self._effective_draw_max_min():g}分 "
                f"发帖窗={self._bet_before_draw_min}-{self._effective_draw_max_min():g}分"
                if self._humanize
                else ""
            )
        )
        for t in topics[:8]:
            logger.debug(
                f"{self.LOG_TAG}  topic#{t.get('topic_id')} open={t.get('open')} "
                f"locked={t.get('locked')} result={t.get('result')} draw={t.get('draw_time')}"
            )
        if not open_topics:
            return "当前没有可下注帖子" + ("（或均不在开奖时间窗）" if self._humanize else "")

        # 魔力不足：仅暂停本轮下注，定时任务继续，下轮再判断
        need_bonus = self._estimate_bet_need()
        ok_bonus, low_msg = self._bonus_allows_bet(need_bonus)
        if not ok_bonus:
            self._try_notify(
                self._notify_bonus_insufficient, self._current_bonus() or 0.0, need_bonus
            )
            return low_msg

        # 倍投：有未结算倍投单时不再追新帖，避免同轮多注破坏倍投链
        mode = (self._bet_mode or "").lower()
        if mode == "martingale" and self._martingale_has_pending():
            return "倍投有未结算注单，等待开奖后再下"

        if self._humanize:
            self._fake_browse_topics(topics)

        # 优先最早开奖的开放帖；拟人时打乱同优先级，避免永远压同一顺序
        open_topics.sort(key=lambda x: x.get("draw_time") or "")
        if self._humanize and len(open_topics) > 1:
            # 只在前 3 个候选里随机挑一个先看，更像人工扫帖
            head = open_topics[: min(3, len(open_topics))]
            random.shuffle(head)
            open_topics = head + open_topics[len(head) :]

        acted = []
        for topic in open_topics:
            if self._max_daily_bets is not None and self._count_bets_on(
                self.get_data("history") or [], today
            ) >= self._max_daily_bets:
                self._try_notify(
                    self._notify_daily_limit_stop,
                    "bets",
                    self._count_bets_on(self.get_data("history") or [], today),
                    self._max_daily_bets,
                )
                break
            if self._max_daily_tickets is not None:
                tickets_now = int(
                    (self.get_data("tickets_by_day") or {}).get(today, 0) or 0
                )
                if tickets_now >= self._max_daily_tickets:
                    self._try_notify(
                        self._notify_daily_limit_stop,
                        "tickets",
                        tickets_now,
                        self._max_daily_tickets,
                    )
                    break
            if self._check_pl_stop():
                break

            if self._humanize and self._skip_bet_prob > 0 and random.random() < self._skip_bet_prob:
                logger.info(
                    f"{self.LOG_TAG}拟人跳过主题#{topic['topic_id']} "
                    f"(概率 {self._skip_bet_prob})"
                )
                acted.append(f"拟人跳过#{topic['topic_id']}")
                if self._one_topic_per_run or mode == "martingale":
                    break
                continue

            # 二次确认帖内是否已下注 / 是否已锁定
            detail = self._fetch_topic_detail(topic["topic_id"])
            if not detail:
                continue
            if detail.get("locked") or detail.get("result"):
                logger.debug(f"{self.LOG_TAG}主题#{topic['topic_id']} 已锁定/已开奖，跳过")
                continue

            # 帖内已有自己的楼层：补记本地，并据此决定还缺哪些类型
            forum_types = set()
            self_bets = detail.get("self_bets") or []
            if not self_bets and detail.get("self_bet"):
                self_bets = [detail["self_bet"]]
            for sb in self_bets:
                bt = sb.get("bet_type")
                if not bt:
                    continue
                forum_types.add(bt)
                self._remember_existing_bet(topic, sb)

            plans = self._resolve_bet_plans(topics)
            if not plans:
                skip_reason = self._last_plan_skip or "本地规则跳过本轮"
                logger.info(f"{self.LOG_TAG}{skip_reason}")
                acted.append(skip_reason)
                break
            local_types = self._bet_types_on_topic(topic["topic_id"])
            done_types = local_types | forum_types
            # 倍投同帖只保留一侧主注，避免大/小对冲
            if mode == "martingale" and (done_types & set(self.BET_SIDES)):
                plans = [(t, a) for t, a in plans if t not in self.BET_SIDES]
            todo = [(t, a) for t, a in plans if t not in done_types]
            if not todo:
                logger.debug(
                    f"{self.LOG_TAG}主题#{topic['topic_id']} 计划类型均已下注 "
                    f"done={sorted(done_types)} plans={[p[0] for p in plans]}"
                )
                continue

            if self._humanize:
                delay = random.randint(self._pre_bet_delay_min, self._pre_bet_delay_max)
                logger.info(
                    f"{self.LOG_TAG}拟人进帖停顿 {delay}s 后下注 "
                    f"主题#{topic['topic_id']}"
                )
                time.sleep(delay)

            logger.info(
                f"{self.LOG_TAG}准备下注 主题#{topic['topic_id']} => "
                f"{', '.join(f'{t} {a}' for t, a in todo)} "
                f"(开奖 {topic.get('draw_time')}, 间隔 {self._reply_interval}s)"
            )
            for idx, (bet_type, amount) in enumerate(todo):
                if self._max_daily_bets is not None and self._count_bets_on(
                    self.get_data("history") or [], today
                ) >= self._max_daily_bets:
                    self._try_notify(
                        self._notify_daily_limit_stop,
                        "bets",
                        self._count_bets_on(self.get_data("history") or [], today),
                        self._max_daily_bets,
                    )
                    acted.append(f"达每日上限，停止后续多注@#{topic['topic_id']}")
                    break
                if self._check_pl_stop():
                    acted.append(f"达本轮止损，已重置为初始金额@#{topic['topic_id']}")
                    break
                if idx > 0 and self._reply_interval > 0:
                    wait_s = self._jittered_reply_interval()
                    logger.info(
                        f"{self.LOG_TAG}同帖多注等待 {wait_s}s "
                        f"后继续 {bet_type} {amount}"
                    )
                    time.sleep(wait_s)
                ok_bonus, low_msg = self._bonus_allows_bet(int(amount))
                if not ok_bonus:
                    self._try_notify(
                        self._notify_bonus_insufficient,
                        self._current_bonus() or 0.0,
                        int(amount),
                    )
                    if acted:
                        return "；".join(acted) + f"；{low_msg}"
                    return low_msg
                ok, msg = self._post_bet(topic["topic_id"], bet_type, amount, topic=topic)
                if ok:
                    record = {
                        "time": self._now_str(),
                        "date": today,
                        "topic_id": topic["topic_id"],
                        "draw_time": topic.get("draw_time"),
                        "url": (
                            f"{self.BASE_URL}/forums.php?action=viewtopic"
                            f"&forumid={self.FORUM_ID}&topicid={topic['topic_id']}"
                        ),
                        "bet_type": bet_type,
                        "amount": amount,
                        "mode": self._bet_mode,
                        "result": None,
                        "profit": None,
                        "got_ticket": False,
                        "status": "pending",
                        "settle_notified": False,
                    }
                    self._append_history(record)
                    self._consume_bonus(int(amount))
                    acted.append(f"{bet_type} {amount} @#{topic['topic_id']}")
                    # 发帖后对账：论坛实际下了几笔同类型注就记几笔，
                    # 弥补超时重试造成的漏记（补记 mode=reconcile，不动倍投链）
                    self._reconcile_posted_bets(topic, bet_type, amount, today)
                    self._try_notify(self._notify_bet_success, record)
                    # 倍投一轮只下一帖
                    if mode == "martingale":
                        break
                else:
                    acted.append(f"失败#{topic['topic_id']}:{bet_type}:{msg}")
                    logger.warning(
                        f"{self.LOG_TAG}下注失败 topic={topic['topic_id']} "
                        f"{bet_type} {amount}: {msg}"
                    )
                    # 失败分支也对账：超时/状态未确认时帖子可能已实际写入，
                    # 以论坛楼层为准补记，杜绝"扣了钱却没账"。正常真失败时论坛无楼层，对账自动跳过。
                    self._reconcile_posted_bets(topic, bet_type, amount, today)
                    self._try_notify(
                        self._notify_bet_failure, topic["topic_id"], f"{bet_type}: {msg}"
                    )
                    # 失败则不再继续同帖后续类型，避免间隔后仍撞限制
                    break
            if mode == "martingale" and acted:
                break
            if self._one_topic_per_run and acted:
                break

        if not acted:
            return "有开放帖，但均已下注或不可投"
        return "；".join(acted)

    # ------------------------------------------------------------------ #
    # HTTP / 解析
    # ------------------------------------------------------------------ #
    def _list_hdsky_sites(self) -> List[Dict[str, Any]]:
        """对齐群聊区：SitesHelper.get_indexers() + 自定义站，再按天空白名单过滤。"""
        try:
            helper = SitesHelper()
            all_sites = [
                site for site in (helper.get_indexers() or []) if not site.get("public")
            ] + self.__custom_sites()
        except Exception as e:
            logger.error(f"{self.LOG_TAG}读取站点列表失败: {e}")
            return []
        filtered = [site for site in all_sites if self._is_hdsky_indexer(site)]
        logger.debug(
            f"{self.LOG_TAG}站点列表: 全部非公开={len(all_sites)}，天空候选={len(filtered)}，"
            f"名称={[s.get('name') for s in filtered]}"
        )
        return filtered

    def __custom_sites(self) -> List[Any]:
        custom_sites = []
        try:
            custom_sites_config = self.get_config("CustomSites")
            if custom_sites_config and custom_sites_config.get("enabled"):
                custom_sites = custom_sites_config.get("sites") or []
        except Exception as e:
            logger.debug(f"{self.LOG_TAG}读取 CustomSites 失败: {e}")
        return custom_sites

    @classmethod
    def _is_hdsky_indexer(cls, site: Dict[str, Any]) -> bool:
        name = (site.get("name") or "").strip()
        domain = (site.get("domain") or "").lower()
        url = (site.get("url") or "").lower()
        if name in cls.TARGET_SITE_NAMES or "天空" in name:
            return True
        return "hdsky" in domain or "hdsky.me" in url

    @staticmethod
    def _is_hdsky_site(site: Any) -> bool:
        # 兼容旧 Site 对象判断
        if isinstance(site, dict):
            return HdskyDiceBetNaturalSelfUse._is_hdsky_indexer(site)
        domain = (getattr(site, "domain", None) or "").lower()
        url = (getattr(site, "url", None) or "").lower()
        name = getattr(site, "name", None) or ""
        return (
            "hdsky" in domain
            or "hdsky.me" in url
            or name.strip() == "天空"
            or "天空" in name
        )

    @staticmethod
    def _normalize_site_id(value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        if isinstance(value, list):
            value = value[0] if value else None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def _load_site_auth(self) -> Tuple[bool, str]:
        """从 SitesHelper indexer 加载天空站 Cookie / UA / 代理 / 地址。"""
        if not self._site_id:
            return False, "未匹配到天空站点，请在站点管理中添加天空（hdsky.me）并配置 Cookie"
        sites = self._list_hdsky_sites()
        site = next(
            (
                s for s in sites
                if isinstance(s, dict)
                and self._normalize_site_id(s.get("id")) == self._site_id
            ),
            None,
        )
        if not site:
            # 兜底：直接 SiteOper
            try:
                db_site = SiteOper().get(self._site_id)
            except Exception as e:
                logger.error(f"{self.LOG_TAG}读取站点失败: {e}")
                return False, f"读取站点失败: {e}"
            if not db_site:
                return False, "站点不存在，请在站点管理中添加天空（hdsky.me）并配置 Cookie"
            site = {
                "id": db_site.id,
                "name": db_site.name,
                "url": db_site.url,
                "cookie": db_site.cookie,
                "ua": db_site.ua,
                "proxy": db_site.proxy,
                "domain": db_site.domain,
            }
        if not self._is_hdsky_indexer(site):
            return False, f"当前仅支持天空（hdsky.me），已选：{site.get('name')}"
        cookie = (site.get("cookie") or "").strip()
        if not cookie:
            return False, f"站点「{site.get('name')}」未配置 Cookie，请先在站点管理中更新"
        self._cookie = cookie
        self._ua = (site.get("ua") or "").strip() or self.DEFAULT_UA
        self._use_proxy = bool(site.get("proxy"))
        self._site_name = site.get("name") or "天空"
        if site.get("url"):
            self.BASE_URL = str(site.get("url")).rstrip("/")
        self.save_data("site_name", self._site_name)
        logger.info(
            f"{self.LOG_TAG}已加载站点 {self._site_name}#{self._site_id}，"
            f"代理={'开' if self._use_proxy else '关'}，地址={self.BASE_URL}，"
            f"Cookie长度={len(self._cookie)}，UA={self._ua[:40]}..."
        )
        return True, "ok"

    def _proxies(self) -> Optional[dict]:
        if not self._use_proxy:
            return None
        return settings.PROXY

    def _request_headers(self, referer: Optional[str] = None) -> Dict[str, str]:
        ref = referer or self._last_referer or (
            f"{self.BASE_URL}/forums.php?action=viewforum&forumid={self.FORUM_ID}"
        )
        return {
            "User-Agent": self._ua or self.DEFAULT_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": ref,
        }

    def _get(self, path: str, referer: Optional[str] = None) -> Optional[str]:
        """GET 页面：网络层失败或 5xx/429 最多重试 2 次（0.6s、1.2s 退避），4xx 直接放弃。"""
        url = path if path.startswith("http") else urljoin(self.BASE_URL + "/", path.lstrip("/"))
        headers = self._request_headers(referer=referer)
        logger.debug(f"{self.LOG_TAG}GET => {url}")
        self._last_get_reason = ""
        last_status: Any = None
        for attempt in range(3):
            try:
                res = RequestUtils(
                    cookies=self._cookie,
                    proxies=self._proxies(),
                    timeout=20,
                    headers=headers,
                ).get_res(url=url)
            except Exception as e:  # noqa: BLE001  网络库异常按网络失败处理，不中断任务
                logger.debug(f"{self.LOG_TAG}GET 请求异常 {url}: {e}")
                res = None
            if res is not None:
                try:
                    status: Any = int(getattr(res, "status_code", None))
                except (TypeError, ValueError):
                    status = None
                if status == 200:
                    text = getattr(res, "text", None) or ""
                    logger.debug(f"{self.LOG_TAG}GET <= {url} status=200 bytes={len(text)}")
                    if "该页面必须在登录后才能访问" in text or "<title>HDSky :: 登录" in text:
                        self._last_get_reason = "cookie_invalid"
                        logger.error(
                            f"{self.LOG_TAG}站点 Cookie 已失效，请到站点管理更新天空 Cookie"
                        )
                        return None
                    self._last_referer = url
                    return text
                last_status = status
            else:
                last_status = None
            # 4xx（除 408/425/429 等可重试状态）无重试意义
            if last_status is not None and 400 <= last_status < 500 and last_status not in (408, 425, 429):
                break
            if attempt < 2:
                time.sleep(0.6 * (attempt + 1))
        if last_status is not None and 400 <= last_status < 500 and last_status not in (408, 425, 429):
            self._last_get_reason = f"http_{last_status}"
            logger.warning(f"{self.LOG_TAG}GET 失败 {url}: {last_status}（4xx 不重试）")
        else:
            self._last_get_reason = (
                f"http_{last_status}" if last_status is not None else "network"
            )
            logger.warning(f"{self.LOG_TAG}GET 失败 {url}: {last_status}（已重试 2 次）")
        return None

    def _post(self, path: str, data: Any, referer: Optional[str] = None) -> Optional[str]:
        url = path if path.startswith("http") else urljoin(self.BASE_URL + "/", path.lstrip("/"))
        headers = self._request_headers(referer=referer)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        if isinstance(data, dict):
            preview = str(data.get("body") or list(data.keys()))[:80]
        else:
            preview = str(data)[:80]
        logger.debug(f"{self.LOG_TAG}POST => {url} body={preview}")
        try:
            res = RequestUtils(
                cookies=self._cookie,
                proxies=self._proxies(),
                timeout=30,
                headers=headers,
            ).post_res(url=url, data=data)
        except Exception as e:  # noqa: BLE001  网络库异常不向上抛，按无响应处理
            self._last_post_error = f"请求异常: {e}"
            logger.warning(f"{self.LOG_TAG}POST 请求异常 {url}: {e}")
            return None
        if res is None:
            # 注意：requests 的 4xx/5xx 响应为假值，不能用 `if not res`，否则会误报“无响应”
            self._last_post_error = "无响应"
            logger.warning(f"{self.LOG_TAG}POST 无响应 {url}")
            return None
        status = getattr(res, "status_code", None)
        if status != 200:
            self._last_post_error = f"HTTP {status}"
            logger.warning(f"{self.LOG_TAG}POST 异常状态 {url}: {status}")
            return None
        self._last_post_error = ""
        text = getattr(res, "text", None) or ""
        logger.debug(f"{self.LOG_TAG}POST <= {url} status={status} bytes={len(text)}")
        self._last_referer = url
        return text

    def _ensure_username(self) -> bool:
        html = self._get(f"/forums.php?action=viewforum&forumid={self.FORUM_ID}")
        if not html:
            return False
        self._refresh_bonus_from_html(html)
        # 用户名标签结构可能变化（<b>/<span>/直接文本），多套正则依次尝试
        uid = None
        name = None
        m = re.search(
            r"userdetails\.php\?id=(\d+)[^>]*>\s*<b>([^<]+)</b>", html
        )
        if not m:
            m = re.search(
                r"userdetails\.php\?id=(\d+)[^>]*>\s*<[^>]+>([^<]+)</[^>]+>", html
            )
        if not m:
            m = re.search(r"userdetails\.php\?id=(\d+)[^>]*>\s*([^<]+)", html)
        if m:
            uid = m.group(1)
            name = (m.group(2) or "").strip()
        if uid:
            self.save_data("uid", uid)
        if name:
            self._username = name
            self.save_data("username", name)
            return True
        # 用户名正则均未命中时，用「魔力值能否解析」判定登录态：
        # 未登录页不会显示魔力，能解析到魔力即证明 Cookie 有效，不应阻塞下注。
        if self._parse_bonus_from_html(html) is not None:
            if self._username or self.get_data("username"):
                self._username = self._username or self.get_data("username")
                return True
        return False

    def _refresh_bonus_from_html(self, html: str):
        """从空论坛首页（NexusPHP 信息栏）解析并缓存当前魔力值。"""
        bonus = self._parse_bonus_from_html(html)
        if bonus is None:
            return
        self.save_data("bonus", bonus)
        self.save_data("bonus_time", self._now_str())
        self._record_bonus_sample(bonus)
        logger.debug(f"{self.LOG_TAG}已同步魔力值={self._bonus_text()}")

    def _record_bonus_sample(self, bonus: float):
        """记录魔力值心跳采样，供详情页走势图使用（最多保留 7 天）。"""
        try:
            value = float(bonus)
        except (TypeError, ValueError):
            return
        try:
            now_ts = int(time.time())
            raw = self.get_data("bonus_series") or []
            points = []
            if isinstance(raw, list):
                for p in raw:
                    if isinstance(p, (list, tuple)) and len(p) >= 2:
                        try:
                            points.append([int(p[0]), round(float(p[1]), 1)])
                        except (TypeError, ValueError):
                            continue
            points.sort(key=lambda x: x[0])
            changed = False
            if points and now_ts - points[-1][0] < 90:
                # 90 秒内：值变化才更新最后一点，值不变不写库，避免同一轮多次刷新刷屏
                if abs(points[-1][1] - value) >= 0.05:
                    points[-1] = [now_ts, round(value, 1)]
                    changed = True
            else:
                points.append([now_ts, round(value, 1)])
                changed = True
            cutoff = now_ts - 7 * 86400
            trimmed = [p for p in points if p[0] >= cutoff][-3000:]
            if len(trimmed) != len(points):
                points = trimmed
                changed = True
            if changed:
                self.save_data("bonus_series", points)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"{self.LOG_TAG}魔力采样失败（已忽略）: {e}")

    def _bonus_series_points(self, hours: int = 24) -> List[tuple]:
        """读取近 N 小时的心跳采样（升序 [(ts, value)]，最多 120 点）。"""
        raw = self.get_data("bonus_series") or []
        if not isinstance(raw, list):
            return []
        cutoff = int(time.time()) - max(1, int(hours)) * 3600
        pts = []
        for p in raw:
            if not isinstance(p, (list, tuple)) or len(p) < 2:
                continue
            try:
                ts = int(p[0])
                val = float(p[1])
            except (TypeError, ValueError):
                continue
            if ts >= cutoff:
                pts.append((ts, val))
        pts.sort(key=lambda x: x[0])
        if len(pts) > 120:
            step = math.ceil(len(pts) / 120)
            sampled = pts[::step]
            if sampled[-1][0] != pts[-1][0]:
                sampled.append(pts[-1])
            pts = sampled
        return pts

    @classmethod
    def _parse_bonus_from_html(cls, html: str) -> Optional[float]:
        if not html:
            return None
        # HDSky 信息栏实测：魔力值：</font>[<a href="mybonus.php">使用</a>]: 733.4
        m = re.search(
            r"魔力值.{0,120}?mybonus\.php[^>]*>[^<]*</a>\s*\]?\s*:?\s*([\d,.]+)",
            html,
            re.I | re.S,
        )
        if m:
            return cls._to_bonus_float(m.group(1))
        # 常见：信息栏 mybonus 链接文本即为魔力数字
        m = re.search(
            r'<a[^>]+href=["\'][^"\']*mybonus\.php[^"\']*["\'][^>]*>\s*([\d,.]+)\s*</a>',
            html,
            re.I,
        )
        if m:
            return cls._to_bonus_float(m.group(1))
        # 标签「魔力值」邻近数字
        m = re.search(
            r"魔力值\s*[\]:：]?\s*(?:<[^>]+>\s*)*([\d,.]+)",
            html,
            re.I,
        )
        if m:
            return cls._to_bonus_float(m.group(1))
        # 兼容 MoviePilot / nas-tools 同类正则
        m = re.search(
            r"mybonus.[\[\]:：<>/a-zA-Z_\-=\"'\s#;.(使用魔力值豆]+\s*([\d,.]+)",
            html,
            re.I,
        )
        if m:
            return cls._to_bonus_float(m.group(1))
        return None

    @staticmethod
    def _to_bonus_float(text: str) -> Optional[float]:
        try:
            return float(str(text).replace(",", "").strip().strip('"'))
        except (TypeError, ValueError):
            return None

    def _bonus_text(self) -> str:
        bonus = self.get_data("bonus")
        if bonus is None:
            return "—"
        try:
            value = float(bonus)
        except (TypeError, ValueError):
            return "—"
        if value == int(value):
            return f"{int(value):,}"
        text = f"{value:,.3f}".rstrip("0").rstrip(".")
        return text or "—"

    def _current_bonus(self) -> Optional[float]:
        bonus = self.get_data("bonus")
        if bonus is None:
            return None
        try:
            return float(bonus)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _format_bonus_value(bonus: float) -> str:
        if bonus == int(bonus):
            return f"{int(bonus):,}"
        return f"{bonus:,.3f}".rstrip("0").rstrip(".")

    def _planned_martingale_amount(self, state: Optional[dict] = None) -> int:
        """当前应下注额：新开一轮（loss_streak<=0）取基础注额，链中沿用状态当前档。"""
        if state is None:
            state = self._ensure_martingale_day(persist=False)
        state = state or {}
        try:
            streak = int(state.get("loss_streak") or 0)
        except (TypeError, ValueError):
            streak = 0
        amount = state.get("amount")
        if streak <= 0 or amount is None:
            amount = self._bet_amount
        return self._clamp_amount(amount)

    def _estimate_bet_need(self) -> int:
        """估算本轮提前拦截用的单注魔力（倍投取计划注额，其它取默认金额）。"""
        mode = (self._bet_mode or "").lower()
        if mode == "martingale":
            return self._planned_martingale_amount(self._ensure_martingale_day())
        return int(self._bet_amount)

    def _bonus_allows_bet(self, amount: int) -> Tuple[bool, str]:
        """
        总魔力低于下注金额则本轮不可下注；魔力足够（>= 金额）才允许。
        仅暂停当前循环，不终止定时任务。
        """
        bonus = self._current_bonus()
        if bonus is None:
            return True, ""
        need = float(amount)
        if bonus < need:
            return (
                False,
                f"魔力不足({self._format_bonus_value(bonus)} < {amount})，本轮暂停下注",
            )
        if self.get_data("bonus_low_notified"):
            self.save_data("bonus_low_notified", False)
            logger.info(
                f"{self.LOG_TAG}魔力已恢复 "
                f"{self._format_bonus_value(bonus)} >= {amount}，继续下注"
            )
        return True, ""

    def _consume_bonus(self, amount: int):
        bonus = self._current_bonus()
        if bonus is None:
            return
        left = max(0.0, bonus - float(amount))
        self.save_data("bonus", left)

    def _notify_bonus_insufficient(self, bonus: float, need: int):
        """魔力不足提醒：连续不足期间只通知一次，避免 cron 刷屏。"""
        if self.get_data("bonus_low_notified"):
            return
        self.save_data("bonus_low_notified", True)
        self._send_notification(
            title="【⏸️ 空论坛魔力不足】",
            text=(
                f"📢 执行结果\n"
                f"━━━━━━━━━━\n"
                f"🕐 时间：{self._now_str()}\n"
                f"⏸️ 状态：本轮暂停下注\n"
                f"💬 原因：总魔力低于下注金额\n"
                f"💫 当前魔力：{self._format_bonus_value(bonus)}\n"
                f"🎲 需要魔力：{need}\n"
                f"━━━━━━━━━━\n"
                f"ℹ️ 仅暂停本轮；任务继续，魔力恢复后自动下注\n"
                f"━━━━━━━━━━"
            ),
        )
        logger.warning(
            f"{self.LOG_TAG}魔力不足暂停本轮: "
            f"{self._format_bonus_value(bonus)} < {need}"
        )

    def _list_forum_topics(self, pages: int = 2) -> List[Dict[str, Any]]:
        topics: List[Dict[str, Any]] = []
        seen = set()
        for page in range(pages):
            html = self._get(
                f"/forums.php?action=viewforum&forumid={self.FORUM_ID}&page={page}"
            )
            if not html:
                break
            if page == 0:
                self._refresh_bonus_from_html(html)
            for topic in self._parse_forum_list(html):
                if topic["topic_id"] in seen:
                    continue
                seen.add(topic["topic_id"])
                topics.append(topic)
        return topics

    def _parse_forum_list(self, html: str) -> List[Dict[str, Any]]:
        results = []
        # 每行主题大致在 <tr>...topicid=...本轮开奖...
        row_re = re.compile(
            r'<tr>\s*<td class="rowfollow"[^>]*>.*?'
            r'(?:class="(locked|lockednew|unlocked|unlockednew)"[^>]*>).*?'
            r'href="[^"]*topicid=(\d+)[^"]*"\s*>(.*?)</a>',
            re.S | re.I,
        )
        for m in row_re.finditer(html):
            lock_cls, topic_id, title_html = m.group(1), m.group(2), m.group(3)
            title = re.sub(r"<[^>]+>", "", title_html)
            title = re.sub(r"\s+", " ", title).strip()
            tm = self.TOPIC_TITLE_RE.search(title)
            if not tm:
                continue
            draw_time, result_type, dice = tm.group(1), tm.group(2), tm.group(3)
            locked = lock_cls.startswith("locked") or bool(result_type) or ("锁定" in title)
            openable = (not locked) and (not result_type) and self._is_before_draw(draw_time)
            results.append(
                {
                    "topic_id": topic_id,
                    "title": title,
                    "draw_time": draw_time,
                    "result": result_type,
                    "dice": dice,
                    "locked": locked,
                    "open": openable,
                }
            )
        return results

    def _fetch_topic_detail(
        self, topic_id: str, max_pages: int = 5, latest: bool = False
    ) -> Optional[Dict[str, Any]]:
        first = self._get(
            f"/forums.php?action=viewtopic&forumid={self.FORUM_ID}&topicid={topic_id}"
        )
        if not first:
            return None
        title_m = re.search(r'<span id="top">(.*?)</span>', first, re.S)
        title = re.sub(r"<[^>]+>", "", title_m.group(1) if title_m else "")
        title = re.sub(r"\s+", " ", title).strip()
        tm = self.TOPIC_TITLE_RE.search(title)
        result = tm.group(2) if tm else None
        dice = tm.group(3) if tm else None
        locked = ("锁定" in title) or bool(result) or ("compose" not in first)
        total_pages = max(1, self._topic_page_count(first))
        max_pages = max(1, int(max_pages))
        if latest and total_pages > max_pages:
            # 最新回复在末页：保留首页（标题/锁态）并读取末尾 max_pages-1 页
            keep_tail = max_pages - 1
            page_ids = [0] + list(range(total_pages - keep_tail, total_pages))
        else:
            page_ids = list(range(0, min(total_pages, max_pages)))
        logger.debug(
            f"{self.LOG_TAG}主题#{topic_id} title={title[:60]} result={result} "
            f"locked={locked} pages={len(page_ids)}/{total_pages} username={self._username}"
        )
        html_all = first
        complete = True
        for page in page_ids[1:]:
            more = self._get(
                f"/forums.php?action=viewtopic&forumid={self.FORUM_ID}&topicid={topic_id}&page={page}"
            )
            if not more:
                complete = False
                continue
            html_all += more

        self_bets: List[Dict[str, Any]] = []
        got_ticket = False
        profit_total = None
        if self._username:
            for post in self._parse_posts(html_all):
                if post["username"] != self._username:
                    continue
                logger.debug(
                    f"{self.LOG_TAG}主题#{topic_id} 找到自己的楼层 pid={post.get('pid')} "
                    f"bet={post.get('bet_type')} {post.get('amount')} "
                    f"profit={post.get('settle_profit')} ticket={post.get('got_ticket')}"
                )
                if post.get("bet_type"):
                    self_bets.append(
                        {
                            "bet_type": post["bet_type"],
                            "amount": post["amount"],
                            "profit": post.get("settle_profit"),
                            "got_ticket": post.get("got_ticket", False),
                        }
                    )
                if post.get("got_ticket"):
                    got_ticket = True
                if post.get("settle_profit") is not None:
                    profit_total = (profit_total or 0) + post["settle_profit"]
        else:
            logger.debug(f"{self.LOG_TAG}主题#{topic_id} 未设置 username，跳过楼层匹配")

        # 兼容旧字段：self_bet 取最后一条
        self_bet = self_bets[-1] if self_bets else None
        if self_bet and got_ticket:
            self_bet = dict(self_bet)
            self_bet["got_ticket"] = True

        return {
            "topic_id": topic_id,
            "title": title,
            "result": result,
            "dice": dice,
            "locked": locked,
            "self_bet": self_bet,
            "self_bets": self_bets,
            "got_ticket": got_ticket,
            "profit": profit_total,
            "pages": len(page_ids),
            "total_pages": total_pages,
            "complete": complete,
        }

    @staticmethod
    def _topic_page_count(html: str) -> int:
        """解析主题分页。HTML 中多为 &amp;page=N，需同时兼容。"""
        pages = {0}
        for m in re.finditer(r"(?:[?&]|&amp;)page=(\d+)", html, re.I):
            pages.add(int(m.group(1)))
        return max(pages) + 1

    def _parse_posts(self, html: str) -> List[Dict[str, Any]]:
        posts = []
        # 以 pidXXXX 表头切分
        parts = re.split(r'<table id="(pid\d+)"', html)
        # parts: [before, id1, chunk1, id2, chunk2, ...]
        for i in range(1, len(parts), 2):
            pid = parts[i]
            chunk = parts[i + 1] if i + 1 < len(parts) else ""
            user_m = re.search(
                r"userdetails\.php\?id=\d+[^>]*>\s*<b>([^<]+)</b>",
                chunk,
            )
            body_m = re.search(rf'id="{pid}body">(.*?)</div>', chunk, re.S)
            if not user_m or not body_m:
                continue
            username = user_m.group(1).strip()
            body_html = body_m.group(1)
            body_text = re.sub(r"<br\s*/?>", "\n", body_html)
            body_text = re.sub(r"<[^>]+>", "", body_text)
            first_line = next((ln.strip() for ln in body_text.splitlines() if ln.strip()), "")
            bet_type, amount = None, None
            bm = self.BET_BODY_RE.match(first_line)
            if bm:
                bet_type = bm.group(1)
                amount = self._parse_amount(bm.group(2))

            # 评分在 body 后的橙色块；理由需精确匹配，避免多条评分粘连误判
            rating_block = ""
            rb = re.search(r"\[评分\](.*?)</div>", chunk, re.S)
            if rb:
                rating_block = re.sub(r"<br\s*/?>", "\n", rb.group(1), flags=re.I)
                rating_block = re.sub(r"<[^>]+>", " ", rating_block)
            settle_profit = None
            got_ticket = False
            for rm in re.finditer(
                r"([+-]\d[\d,]*)\s*评分理由\s*[:：]\s*(观影随机续期奖励|兑奖)",
                rating_block,
            ):
                value = int(rm.group(1).replace(",", ""))
                reason = rm.group(2).strip()
                if reason == "观影随机续期奖励":
                    got_ticket = True
                elif reason == "兑奖":
                    settle_profit = (settle_profit or 0) + value

            posts.append(
                {
                    "pid": pid,
                    "username": username,
                    "bet_type": bet_type,
                    "amount": amount,
                    "settle_profit": settle_profit,
                    "got_ticket": got_ticket,
                }
            )
        return posts

    def _site_has_bet_topic_type(self, topic_id: str, bet_type: str) -> Optional[bool]:
        """从站点实际回帖复查是否已下注，防止网络失败重试造成重复下注。

        返回三态：True=确认已下注；False=确认未下注（页面正常且无自己楼层）；
        None=无法确认（网络/CDN 异常、取不到页面）。仅 False 才允许重试。
        """
        try:
            detail = self._fetch_topic_detail(topic_id, max_pages=5, latest=True)
        except Exception as e:
            logger.debug(f"{self.LOG_TAG}复查下注状态异常: {e}")
            return None
        if not detail:
            # 取不到页面：不可判定为“未下注”，否则超时重试会造成双注
            logger.warning(f"{self.LOG_TAG}复查下注状态无页面，判为不确定 #{topic_id}")
            return None
        for sb in detail.get("self_bets") or []:
            if sb.get("bet_type") == bet_type:
                return True
        if detail.get("self_bet") and detail["self_bet"].get("bet_type") == bet_type:
            return True
        if not detail.get("complete", True):
            # 末页读取失败/不完整：无法确认是否已写入，判为不确定，绝不重试
            logger.warning(f"{self.LOG_TAG}复查分页读取不完整，判为不确定 #{topic_id}")
            return None
        return False

    def _post_bet(
        self,
        topic_id: str,
        bet_type: str,
        amount: int,
        topic: Optional[Dict[str, Any]] = None,
    ) -> Tuple[bool, str]:
        # 发帖前二次校验时间窗：拟人延迟与网络往返可能已把窗口耗掉
        if topic is not None and not self._topic_in_bet_window(topic):
            return False, "已离开下注时间窗"
        body = f"{bet_type} {amount}"
        topic_path = (
            f"/forums.php?action=viewtopic&forumid={self.FORUM_ID}&topicid={topic_id}"
        )
        topic_url = urljoin(self.BASE_URL + "/", topic_path.lstrip("/"))
        # 回帖前再看一眼主题，Referer 指向帖内（更像人工）
        if self._get(topic_path, referer=self._last_referer) is None:
            logger.warning(f"{self.LOG_TAG}下注前预览主题失败 #{topic_id}，跳过发帖")
            return False, "预览失败"
        self._human_pause(0.6, 2.2)
        html = self._post(
            "/forums.php?action=post",
            data={"id": topic_id, "type": "reply", "body": body},
            referer=topic_url,
        )
        if html is None:
            # 网络层失败：先复查是否已下注，避免重试造成重复下注。
            # 复查三态：确认已下注→直接成功；无法确认→绝不重试（fail-safe）；
            # 仅明确未下注才重试。CDN/网络不确定时重试正是双注的根因。
            reason = getattr(self, "_last_post_error", "") or "无响应"
            self._human_pause(1.5, 3.0)
            recheck = self._site_has_bet_topic_type(topic_id, bet_type)
            if recheck is True:
                logger.info(f"{self.LOG_TAG}重试前确认已下注 #{topic_id} {bet_type}")
                return True, "ok（复查确认已下注）"
            if recheck is None:
                logger.warning(
                    f"{self.LOG_TAG}复查无法确认下单状态 #{topic_id} {bet_type}，"
                    f"跳过重试以避免重复下注（{reason}）"
                )
                return False, f"发帖状态未确认（{reason}），已跳过重试防重复"
            # recheck is False：页面正常且确无自己楼层，才安全重试一次
            logger.warning(f"{self.LOG_TAG}下注请求失败({reason})，复查确认未下注，重试一次 #{topic_id}")
            html = self._post(
                "/forums.php?action=post",
                data={"id": topic_id, "type": "reply", "body": body},
                referer=topic_url,
            )
            if html is None:
                reason = getattr(self, "_last_post_error", "") or reason
                # 第二次响应同样可能丢失：套用三态复查，帖已写入就按成功认账，
                # 无法确认则判失败交由主循环对账兜底，绝不冒然再重试造成第三注。
                self._human_pause(1.5, 3.0)
                recheck2 = self._site_has_bet_topic_type(topic_id, bet_type)
                if recheck2 is True:
                    logger.info(f"{self.LOG_TAG}重试后复查确认已下注 #{topic_id} {bet_type}")
                    return True, "ok（重试后复查确认已下注）"
                if recheck2 is None:
                    logger.warning(
                        f"{self.LOG_TAG}重试后复查无法确认 #{topic_id} {bet_type}，"
                        f"判为失败并交由对账兜底（{reason}）"
                    )
                    return False, f"重试后状态未确认（{reason}），交由对账复核"
                return False, f"请求失败（{reason}）"
        if "该页面必须在登录后才能访问" in html:
            return False, "Cookie 失效"
        # 成功后通常会跳回主题；再读一次确认对应类型是否出现（最新回复在末页）
        self._human_pause(0.5, 1.5)
        try:
            detail = self._fetch_topic_detail(topic_id, max_pages=2, latest=True)
        except Exception as e:  # noqa: BLE001
            logger.debug(f"{self.LOG_TAG}发帖后确认详情读取异常 #{topic_id}: {e}")
            detail = None
        if detail:
            for sb in detail.get("self_bets") or []:
                if sb.get("bet_type") == bet_type:
                    return True, "ok"
            if detail.get("self_bet") and detail["self_bet"].get("bet_type") == bet_type:
                return True, "ok"
        # 有些站点 post 后直接带上自己的回复
        if self._username and self._username in (html or "") and bet_type in (html or ""):
            return True, "ok"
        if "错误" in (html or "") and "登录" not in (html or ""):
            err = re.search(r"<h1[^>]*>错误[:：]?(.*?)</h1>", html or "", re.S)
            return False, re.sub(r"<[^>]+>", "", err.group(1)).strip() if err else "发帖错误"
        # 宽松成功：没有明显错误页
        if html and "compose" in html and body not in html:
            # 仍在发帖页，可能失败
            return False, "仍停留在发帖页"
        return True, "ok"

    def _resolve_bet_plans(self, recent_topics: List[Dict[str, Any]]) -> List[Tuple[str, int]]:
        """仅倍投模式：返回本轮要下的 (类型, 金额)，金额严格按状态不抖动。"""
        return self._martingale_resolve_plans()

    def _collect_result_entries(
        self, recent_topics: List[Dict[str, Any]], limit: Optional[int] = None
    ) -> List[Dict[str, Any]]:
        """收集最近已开奖条目（论坛列表顺序≈新→旧）。"""
        limit = limit or 50
        entries: List[Dict[str, Any]] = []
        seen_topics = set()
        for t in recent_topics:
            tid, res = t.get("topic_id"), t.get("result")
            if not res or not tid or tid in seen_topics:
                continue
            seen_topics.add(tid)
            entries.append(
                {
                    "topic_id": tid,
                    "result": res,
                    "draw_time": t.get("draw_time") or "",
                }
            )
        if len(entries) < limit:
            for t in self._list_forum_topics(pages=5):
                tid, res = t.get("topic_id"), t.get("result")
                if not res or not tid or tid in seen_topics:
                    continue
                seen_topics.add(tid)
                entries.append(
                    {
                        "topic_id": tid,
                        "result": res,
                        "draw_time": t.get("draw_time") or "",
                    }
                )
                if len(entries) >= limit:
                    break
        return entries[:limit]

    def _collect_result_history(self, recent_topics: List[Dict[str, Any]]) -> List[str]:
        """收集最近 N 轮已开奖结果（论坛列表顺序≈新→旧）。"""
        return [e["result"] for e in self._collect_result_entries(recent_topics)]

    def _refresh_draw_history(self, recent_topics: List[Dict[str, Any]]):
        entries = self._collect_result_entries(recent_topics, limit=50)
        if entries:
            self.save_data("draw_history", entries)

    # ------------------------------------------------------------------ #
    # 倍投
    # ------------------------------------------------------------------ #
    def _martingale_has_pending(self) -> bool:
        history = self.get_data("history") or []
        return any(
            (h.get("mode") or "").lower() == "martingale" and h.get("profit") is None
            for h in history
        )

    # ------------------------------------------------------------------ #
    # 本地决策（纯本地规则，不调用任何 AI / 外部接口）
    # ------------------------------------------------------------------ #
    def _decide_local_direction(self, current_side: str) -> Optional[str]:
        """按本地规则给出本期方向；返回 None 表示本期按平票策略跳过不下注。"""
        side = current_side if current_side in self.BET_SIDES else (
            self._martingale_start_side or "大"
        )
        mode = (self._direction_mode or "trend").lower()
        if mode not in ("trend", "anti"):
            return side
        entries = self.get_data("draw_history") or []
        picks = [
            str(e.get("result") or "")
            for e in entries
            if isinstance(e, dict)
        ]
        # 只认大/小，跳过豹子、顺子；取最近 N 期
        picks = [r for r in picks if r in self.BET_SIDES][: max(1, int(self._trend_n or 5))]
        if not picks:
            return side
        big = sum(1 for r in picks if r == "大")
        small = len(picks) - big
        if big == small:
            policy = self._tie_policy or "keep"
            if policy == "skip":
                return None
            if policy in self.BET_SIDES:
                return policy
            return side
        majority = "大" if big > small else "小"
        if mode == "anti":
            majority = "小" if majority == "大" else "大"
        return majority

    @staticmethod
    def _local_rule_form_rows() -> List[dict]:
        """本地决策配置组（表单行）；与 V3 机器人规则对齐，纯本地无外部依赖。"""

        def col(field: dict, md: int = 3) -> dict:
            return {
                "component": "VCol",
                "props": {"cols": 12, "md": md},
                "content": [field],
            }

        def num(model: str, label: str, hint: str, placeholder: str = "") -> dict:
            props = {
                "model": model,
                "label": label,
                "type": "number",
                "hint": hint,
                "persistent-hint": True,
            }
            if placeholder:
                props["placeholder"] = placeholder
            return {"component": "VTextField", "props": props}

        def sel(model: str, label: str, items, hint: str) -> dict:
            return {
                "component": "VSelect",
                "props": {
                    "model": model,
                    "label": label,
                    "items": [{"title": t, "value": v} for t, v in items],
                    "hint": hint,
                    "persistent-hint": True,
                },
            }

        return [
            {
                "component": "VRow",
                "content": [
                    {
                        "component": "VCol",
                        "props": {"cols": 12},
                        "content": [
                            {
                                "component": "VAlert",
                                "props": {
                                    "type": "info",
                                    "variant": "tonal",
                                    "density": "compact",
                                    "text": "🧠 本地决策（纯本地规则，不调用 AI / 外部接口）：方向由近 N 期开奖的大/小多数决定；倍投只在一条链内翻倍，开新链时重判方向。",
                                },
                            }
                        ],
                    }
                ],
            },
            {
                "component": "VRow",
                "content": [
                    col(
                        sel(
                            "direction_mode",
                            "方向决策",
                            [
                                ("本地趋势（近N期多数）", "trend"),
                                ("本地反趋势（多数反向）", "anti"),
                                ("固定起始侧（旧逻辑）", "fixed"),
                            ],
                            "trend/anti 仅在新开链时判定，链中保持同侧；fixed 沿用开出后换边",
                        )
                    ),
                    col(
                        num(
                            "trend_n",
                            "趋势回看期数",
                            "1~20，默认 5；只统计大/小，跳过豹子、顺子",
                            "5",
                        )
                    ),
                    col(
                        sel(
                            "tie_policy",
                            "平票处理",
                            [
                                ("维持当前侧", "keep"),
                                ("跳过本期不下注", "skip"),
                                ("固定押大", "大"),
                                ("固定押小", "小"),
                            ],
                            "近 N 期大/小票数相同时的处理，默认维持当前侧",
                        )
                    ),
                    col(
                        num(
                            "flat_below",
                            "资金保护线(魔力)",
                            "留空=关闭；魔力低于该值时停止翻倍，只按基础注额下注",
                            "",
                        )
                    ),
                ],
            },
            {
                "component": "VRow",
                "content": [
                    col(
                        num(
                            "max_level",
                            "倍投封顶级数",
                            "留空/0=不封顶（旧行为）；3 即 500/1000/2000，封顶档再输回基础注额",
                            "如 3",
                        )
                    ),
                    col(
                        num(
                            "cooldown_minutes",
                            "封顶冷却(分钟)",
                            "封顶再输回基础注额后暂停下注的分钟数；0/留空=不冷却（1 期约 11 分钟）",
                            "如 11",
                        )
                    ),
                ],
            },
        ]

    # ------------------------------------------------------------------ #
    # 档位封顶：静态 max_level
    # ------------------------------------------------------------------ #
    def _effective_max_level(self) -> Optional[int]:
        """有效封顶级数 = 静态 max_level；留空/0 表示不封顶。"""
        if self._max_level:
            return max(1, int(self._max_level))
        return None

    def _martingale_resolve_plans(self) -> List[Tuple[str, int]]:
        self._last_plan_skip = ""
        state = self._ensure_martingale_day()
        # 封顶冷却：冷却期内不下注，时间到自然恢复
        try:
            cooldown_until = float(state.get("cooldown_until") or 0)
        except (TypeError, ValueError):
            cooldown_until = 0.0
        now_ts = time.time()
        if cooldown_until > now_ts:
            left_min = int((cooldown_until - now_ts + 59) // 60)
            self._last_plan_skip = (
                f"倍投冷却中，约 {left_min} 分钟后恢复（封顶再输触发）"
            )
            return []
        side = state.get("side") or self._martingale_start_side or "大"
        if side not in self.BET_SIDES:
            side = "大"
        # 本地方向规则：仅在新开一轮（loss_streak=0）时判定；链中保持同侧，避免加倍途中换边
        try:
            streak_now = int(state.get("loss_streak") or 0)
        except (TypeError, ValueError):
            streak_now = 0
        if streak_now <= 0 and (self._direction_mode or "trend").lower() in ("trend", "anti"):
            decided = self._decide_local_direction(side)
            if decided is None:
                self._last_plan_skip = (
                    f"本地规则平票（最近{self._trend_n}期大/小持平），策略=跳过，本期不下注"
                )
                return []
            side = decided
        if streak_now <= 0:
            # 新开一轮：起点恒为配置的基础注额，避免改配置后沿用状态里残留的旧金额
            amount = self._bet_amount
        else:
            amount = state.get("amount")
            if amount is None:
                amount = self._bet_amount
        amount = self._clamp_amount(amount)
        # 静态封顶兜底：当前档位超出 max_level 时，回基础注额重开
        eff_cap = self._effective_max_level()
        dirty = False
        if eff_cap is not None:
            lvl_now = int(state.get("loss_streak") or 0) + 1
            if lvl_now > int(eff_cap):
                logger.info(
                    f"{self.LOG_TAG}封顶兜底：当前第 {lvl_now} 档 {amount} 超出封顶 "
                    f"{eff_cap} 档，回基础注额 {self._bet_amount} 重开"
                )
                amount = self._clamp_amount(self._bet_amount)
                state["loss_streak"] = 0
                dirty = True
        # 持久化，便于详情页展示
        if state.get("side") != side or state.get("amount") != amount:
            dirty = True
        if dirty:
            state.update({
                "date": self._today_str(),
                "side": side,
                "amount": amount,
                "loss_streak": int(state.get("loss_streak") or 0),
                "round_pl": int(state.get("round_pl") or 0),
            })
            self.save_data("martingale", state)
        logger.info(
            f"{self.LOG_TAG}倍投计划={side} {amount} "
            f"streak={state.get('loss_streak', 0)} 本轮={int(state.get('round_pl') or 0):+d}"
        )
        return [(side, amount)]

    def _update_martingale_after_settle(self, item: Dict[str, Any]):
        if (item.get("mode") or "").lower() != "martingale":
            return
        state = self._ensure_martingale_day()
        side = item.get("bet_type") or state.get("side") or self._martingale_start_side or "大"
        if side not in self.BET_SIDES:
            side = "大"
        try:
            profit = int(item.get("profit"))
            prev_amount = int(item.get("amount") or self._bet_amount)
        except (TypeError, ValueError):
            return
        try:
            round_pl = int(state.get("round_pl") or 0) + profit
        except (TypeError, ValueError):
            round_pl = profit
        day = self._today_str()
        if profit > 0:
            # 开出即结束本轮：本轮盈亏清零，下一局视为新一轮开始
            # fixed=沿用旧逻辑（开出后换边）；trend/anti=下一轮由本地规则重判方向
            if (self._direction_mode or "trend").lower() == "fixed":
                new_side = "小" if side == "大" else "大"
            else:
                new_side = side
            new_state = {
                "date": day,
                "side": new_side,
                "amount": self._bet_amount,
                "loss_streak": 0,
                "round_pl": 0,
                "halted_by_loss": False,
                "cooldown_until": 0,
                "halted_by_manual": bool(state.get("halted_by_manual")),
            }
            logger.info(
                f"{self.LOG_TAG}倍投开出：{side}→{new_side}，金额回默认 {self._bet_amount} "
                f"本轮盈亏={round_pl:+d}→清零开新一轮"
            )
        else:
            if self._stop_loss is not None and round_pl <= -abs(self._stop_loss):
                self._reset_martingale_to_initial(round_pl, "结算后")
                return
            try:
                prev_streak = int(state.get("loss_streak") or 0)
            except (TypeError, ValueError):
                prev_streak = 0
            prev_level = prev_streak + 1
            bonus = self._current_bonus()
            flat = (
                self._flat_below is not None
                and bonus is not None
                and bonus < float(self._flat_below)
            )
            eff_cap = self._effective_max_level()
            at_cap = eff_cap is not None and prev_level >= int(eff_cap)
            cooldown_until = 0.0
            if flat:
                # 魔力保护线以下：不再翻倍，回到基础注额平推（等同于重新开一轮）
                new_amount = self._bet_amount
                new_streak = 0
                logger.info(
                    f"{self.LOG_TAG}倍投保护线生效：魔力 {self._format_bonus_value(bonus)} "
                    f"< {self._flat_below}，停止翻倍，按基础注额 {self._bet_amount}"
                )
            elif at_cap:
                # 封顶档再输：回基础注额，并按配置进入冷却
                new_amount = self._bet_amount
                new_streak = 0
                if self._cooldown_minutes:
                    cooldown_until = time.time() + int(self._cooldown_minutes) * 60
                logger.info(
                    f"{self.LOG_TAG}倍投封顶（第 {prev_level} 档 {prev_amount}）再输："
                    f"回基础注额 {self._bet_amount}"
                    + (
                        f"，冷却 {self._cooldown_minutes} 分钟"
                        if self._cooldown_minutes
                        else ""
                    )
                )
            else:
                new_amount = self._clamp_amount(prev_amount * 2)
                new_streak = prev_streak + 1
                logger.info(
                    f"{self.LOG_TAG}倍投未中：保持{side}，金额 {prev_amount}→{new_amount} "
                    f"streak={new_streak} 本轮盈亏={round_pl:+d}"
                )
            new_state = {
                "date": day,
                "side": side,
                "amount": new_amount,
                "loss_streak": new_streak,
                "round_pl": round_pl,
                "halted_by_loss": bool(state.get("halted_by_loss")),
                "cooldown_until": cooldown_until,
                "halted_by_manual": bool(state.get("halted_by_manual")),
            }
        self.save_data("martingale", new_state)

    # ------------------------------------------------------------------ #
    # 评分短讯：每日一次，活跃时段内随机时刻，删除当前所有评分短讯（不创建短讯箱）
    # ------------------------------------------------------------------ #
    def _parse_idle_range(self) -> Optional[Tuple[int, int]]:
        """解析休息时段为 (起始分钟, 结束分钟)；跨午夜时 start > end。无效返回 None。"""
        raw = (self._idle_hours or "").strip()
        if not raw or raw in ("0", "-", "无", "off", "none"):
            return None
        m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*[-~～到至]\s*(\d{1,2})(?::(\d{2}))?$", raw)
        if not m:
            return None
        sh, sm = int(m.group(1)), int(m.group(2) or 0)
        eh, em = int(m.group(3)), int(m.group(4) or 0)
        if not (0 <= sh <= 23 and 0 <= eh <= 23 and 0 <= sm < 60 and 0 <= em < 60):
            return None
        return sh * 60 + sm, eh * 60 + em

    def _is_active_minute(self, minute: int) -> bool:
        """某分钟(0-1439)是否处于允许清理的活跃时段（休息时段的补集）。"""
        rng = self._parse_idle_range()
        if rng is None:
            return True
        start, end = rng
        if start == end:
            return True
        if start < end:  # 不跨午夜，休息 [start,end)
            return not (start <= minute < end)
        return end <= minute < start  # 跨午夜，休息 [start,1440)∪[0,end)

    @staticmethod
    def _minute_to_hhmm(minute: int) -> str:
        return f"{minute // 60:02d}:{minute % 60:02d}"

    def _random_active_minute(self) -> int:
        """在活跃时段内均匀随机挑一个分钟点。"""
        active = [m for m in range(1440) if self._is_active_minute(m)]
        if not active:
            return 9 * 60
        return random.choice(active)

    def _rating_pm_due_today(self) -> bool:
        """每日一次：当天在活跃时段随机选一时刻，到点后才返回 True。"""
        today = self._today_str()
        if (self.get_data("rating_pm_cleanup_date") or "") == today:
            return False
        target_date = self.get_data("rating_pm_target_date") or ""
        if target_date != today:
            target = self._random_active_minute()
            self.save_data("rating_pm_target_date", today)
            self.save_data("rating_pm_target_minute", target)
            logger.info(
                f"{self.LOG_TAG}评分短讯今日随机清理时刻={self._minute_to_hhmm(target)}"
            )
        else:
            try:
                target = int(self.get_data("rating_pm_target_minute") or 0)
            except (TypeError, ValueError):
                target = self._random_active_minute()
                self.save_data("rating_pm_target_minute", target)
        now = datetime.now(tz=pytz.timezone(settings.TZ))
        now_min = now.hour * 60 + now.minute
        if now_min < target:
            logger.debug(
                f"{self.LOG_TAG}评分短讯未到随机时刻 "
                f"now={self._minute_to_hhmm(now_min)} target={self._minute_to_hhmm(target)}"
            )
            return False
        if not self._is_active_minute(now_min):
            return False
        return True

    def _delete_all_rating_messages(self) -> str:
        """删除当前所有评分短讯（不建短讯箱），每天仅一次。"""
        today = self._today_str()
        ids = self._list_inbox_rating_message_ids(max_pages=8)
        # 扫描不完整（网络/CDN 异常）：既不能当"无短讯"，也不能写清理日期，
        # 否则漏删会被永久跳过。本轮不操作，下轮重试。
        if getattr(self, "_inbox_scan_complete", True) is not True:
            logger.warning(f"{self.LOG_TAG}评分短讯扫描不完整，本轮跳过清理，下轮重试")
            return "收件箱扫描不完整（网络异常），本轮跳过，下轮重试"
        if not ids:
            self.save_data("rating_pm_cleanup_date", today)
            return "收件箱无评分短讯，今日跳过"
        total = len(ids)
        deleted = self._pm_delete(ids)
        # 仅确认全部删除才写清理日期；未删净或复查不完整则下轮继续尝试，避免永久漏删
        if deleted >= total and getattr(self, "_inbox_scan_complete", True) is True:
            self.save_data("rating_pm_cleanup_date", today)
            msg = f"评分短讯 {total} 条：全部删除成功"
        else:
            msg = f"评分短讯 {total} 条：确认删除 {deleted} 条，剩余 {total - deleted} 条下轮重试"
        logger.info(
            f"{self.LOG_TAG}评分短讯清空 今日={today} 总数={total} 已删={deleted}"
        )
        return msg

    def _list_inbox_rating_message_ids(self, max_pages: int = 5) -> List[str]:
        ids: List[str] = []
        seen = set()
        # 扫描完整性：任一页取不到页面就置 False，供调用方 fail-safe 判定，
        # 避免把"读不到"误当成"已删干净/无短讯"。
        self._inbox_scan_complete = True
        for page in range(max_pages):
            html = self._get(f"/messages.php?action=viewmailbox&box=1&page={page}")
            if not html:
                if page == 0:
                    html = self._get("/messages.php")
                if not html:
                    self._inbox_scan_complete = False
                    break
            page_ids = self._parse_rating_pm_ids(html)
            if not page_ids and page > 0:
                break
            for mid in page_ids:
                if mid in seen:
                    continue
                seen.add(mid)
                ids.append(mid)
            if page > 0 and f"page={page + 1}" not in html and f"page={page+1}" not in html:
                if not page_ids:
                    break
        return ids

    def _parse_rating_pm_ids(self, html: str) -> List[str]:
        ids: List[str] = []
        for m in re.finditer(
            r'messages\.php\?action=viewmessage&(?:amp;)?id=(\d+)[^>]*>([^<]*)<',
            html,
            re.I,
        ):
            mid, subject = m.group(1), m.group(2)
            subject = re.sub(r"\s+", "", subject)
            if self.RATING_PM_RE.search(subject):
                ids.append(mid)
        if ids:
            return ids
        for m in re.finditer(
            r'name=["\']messages\[\]["\'][^>]*value=["\']?(\d+)["\']?',
            html,
            re.I,
        ):
            mid = m.group(1)
            start = max(0, m.start() - 500)
            window = html[start : m.end() + 80]
            if self.RATING_PM_RE.search(re.sub(r"\s+", "", window)):
                ids.append(mid)
        return ids

    def _pm_delete(self, message_ids: List[str]) -> int:
        """删除评分短讯（action=moveordel+delete+messages[]），复查后返回确认已删条数。"""
        if not message_ids:
            return 0
        targets = {str(m) for m in message_ids}
        for i in range(0, len(message_ids), 40):
            batch = message_ids[i : i + 40]
            data: List[Tuple[str, str]] = [
                ("action", "moveordel"),
                ("delete", "删除"),
            ]
            for mid in batch:
                data.append(("messages[]", str(mid)))
            html = self._post("/messages.php", data)
            if html is None:
                logger.warning(f"{self.LOG_TAG}评分短讯删除批次无响应 数量={len(batch)}")
                continue
            if "该页面必须在登录后才能访问" in html or "<title>HDSky :: 登录" in html:
                logger.error(f"{self.LOG_TAG}评分短讯删除失败：Cookie 已失效")
                break
        # 以复查为准：仍在收件箱的目标 ID 视为未删除
        remaining = set(self._list_inbox_rating_message_ids(max_pages=8))
        # 复查不完整时读到的残留会偏少、confirmed 虚高，保守返回 0 不当成功
        if getattr(self, "_inbox_scan_complete", True) is not True:
            logger.warning(f"{self.LOG_TAG}评分短讯删除复查不完整，本轮不确认成功")
            return 0
        confirmed = len(targets - remaining)
        if confirmed < len(targets):
            logger.warning(
                f"{self.LOG_TAG}评分短讯删除复查：目标{len(targets)}条 确认{confirmed}条 "
                f"残留{len(targets - remaining)}条"
            )
        return confirmed

    # ------------------------------------------------------------------ #
    # 记录 / 同步 / 汇总
    # ------------------------------------------------------------------ #
    def _bet_types_on_topic(self, topic_id: str) -> set:
        history = self.get_data("history") or []
        return {
            h.get("bet_type")
            for h in history
            if str(h.get("topic_id")) == str(topic_id) and h.get("bet_type")
        }

    def _already_bet_topic_type(self, topic_id: str, bet_type: str) -> bool:
        return bet_type in self._bet_types_on_topic(topic_id)

    def _already_bet_topic(self, topic_id: str) -> bool:
        """兼容：主题下是否已有任意本地下注记录。"""
        return bool(self._bet_types_on_topic(topic_id))

    def _remember_existing_bet(self, topic: Dict[str, Any], self_bet: Dict[str, Any]):
        bet_type = self_bet.get("bet_type")
        if not bet_type:
            return
        if self._already_bet_topic_type(topic["topic_id"], bet_type):
            return
        record = {
            "time": self._now_str(),
            "date": self._today_str(),
            "topic_id": topic["topic_id"],
            "draw_time": topic.get("draw_time"),
            "url": (
                f"{self.BASE_URL}/forums.php?action=viewtopic"
                f"&forumid={self.FORUM_ID}&topicid={topic['topic_id']}"
            ),
            "bet_type": bet_type,
            "amount": self_bet.get("amount"),
            "mode": "manual",
            "result": topic.get("result"),
            "profit": self_bet.get("profit"),
            "got_ticket": bool(self_bet.get("got_ticket")),
            "status": "settled" if self_bet.get("profit") is not None else "pending",
            "settle_notified": False,
        }
        self._append_history(record)
        logger.info(
            f"{self.LOG_TAG}主题#{topic['topic_id']} 补记已有下注 {bet_type} "
            f"{self_bet.get('amount')}"
        )

    def _append_history(self, record: Dict[str, Any]):
        history = self.get_data("history") or []
        history.append(record)
        # 清理过期
        cutoff = (
            datetime.now(tz=pytz.timezone(settings.TZ)) - timedelta(days=self._history_days)
        ).strftime("%Y-%m-%d")
        history = [h for h in history if (h.get("date") or "") >= cutoff]
        self.save_data("history", history)

    def _reconcile_posted_bets(
        self, topic: Dict[str, Any], bet_type: str, amount: int, today: str
    ) -> int:
        """发帖动作后以论坛实际楼层对账：发了几笔同类型注就记几笔。

        弥补 _post_bet 内超时重试造成的漏记。补记记录 mode=reconcile，
        只进账目统计、不推进倍投链（倍投链由用户另行决策）。
        返回补记条数。
        """
        topic_id = str(topic["topic_id"])
        history = self.get_data("history") or []
        n_hist = sum(
            1 for h in history
            if str(h.get("topic_id")) == topic_id and h.get("bet_type") == bet_type
        )

        def _read_floors():
            try:
                d = self._fetch_topic_detail(topic_id, max_pages=5, latest=True)
            except Exception as e:
                logger.debug(f"{self.LOG_TAG}对账读取主题失败 #{topic_id}: {e}")
                return None, []
            if not d or not d.get("complete", True):
                return None, []
            fl = [
                sb for sb in (d.get("self_bets") or [])
                if sb.get("bet_type") == bet_type
            ]
            return d, fl

        detail, forum_floors = _read_floors()
        n_forum = len(forum_floors)
        # CDN 延迟兜底：首读未发现新增楼层时，隔几秒复读一次取较大值，
        # 避免刚发的帖尚未被 CDN 刷新而漏补记。
        if n_forum <= n_hist:
            self._human_pause(3.0, 5.0)
            detail2, floors2 = _read_floors()
            if len(floors2) > n_forum:
                detail, forum_floors = detail2, floors2
                n_forum = len(floors2)
        if n_forum == 0 or not detail:
            return 0
        missing = n_forum - n_hist
        if missing <= 0:
            return 0
        settled = bool(detail.get("result"))
        added = 0
        for _ in range(missing):
            record = {
                "time": self._now_str(),
                "date": today,
                "topic_id": topic_id,
                "draw_time": topic.get("draw_time"),
                "url": (
                    f"{self.BASE_URL}/forums.php?action=viewtopic"
                    f"&forumid={self.FORUM_ID}&topicid={topic_id}"
                ),
                "bet_type": bet_type,
                "amount": amount,
                "mode": "reconcile",
                "result": detail.get("result"),
                "profit": None,
                "got_ticket": False,
                "status": "settled" if settled else "pending",
                "settle_notified": False,
                "note": "发帖后对账补记（超时重试重复下注）",
            }
            self._append_history(record)
            added += 1
        if added:
            logger.warning(
                f"{self.LOG_TAG}主题#{topic_id} 对账补记 {added} 笔同类型下注 "
                f"（论坛实际 {n_forum} 笔，本地原有 {n_hist} 笔）"
            )
        return added

    def _calc_settle_profit(
        self, bet_type: Optional[str], amount: Optional[int], result: Optional[str]
    ) -> Optional[int]:
        if not bet_type or not result or amount is None:
            return None
        try:
            amount = int(amount)
        except (TypeError, ValueError):
            return None
        if bet_type == result:
            return int(round(amount * self.ODDS.get(bet_type, 0)))
        return -amount

    def _sync_pending_results(self):
        history = self.get_data("history") or []
        changed = False
        tickets_by_day = dict(self.get_data("tickets_by_day") or {})
        newly_settled: List[Dict[str, Any]] = []
        pending_items = [
            item
            for item in history
            if not (
                item.get("status") == "settled"
                and item.get("profit") is not None
                and item.get("settle_notified")
            )
        ]
        logger.info(
            f"{self.LOG_TAG}开始同步未结算记录：history={len(history)}，待处理={len(pending_items)}"
        )

        # 论坛列表可用于快速拿开奖结果（即使帖内翻页失败也能结算）
        forum_map = {}
        try:
            for t in self._list_forum_topics(pages=2):
                forum_map[str(t.get("topic_id"))] = t
            logger.debug(
                f"{self.LOG_TAG}论坛列表缓存 {len(forum_map)} 条，"
                f"含结果={sum(1 for v in forum_map.values() if v.get('result'))}"
            )
        except Exception as e:
            logger.warning(f"{self.LOG_TAG}预拉论坛列表失败: {e}")

        for item in history:
            already_settled = (
                item.get("status") == "settled" and item.get("profit") is not None
            )
            if already_settled and item.get("settle_notified"):
                continue
            topic_id = item.get("topic_id")
            if not topic_id:
                continue
            was_pending = item.get("profit") is None
            need_notify = already_settled and not item.get("settle_notified")

            detail = self._fetch_topic_detail(str(topic_id), max_pages=5)
            forum_info = forum_map.get(str(topic_id)) or {}
            result = None
            if detail and detail.get("result"):
                result = detail["result"]
            elif forum_info.get("result"):
                result = forum_info["result"]
                logger.debug(
                    f"{self.LOG_TAG}主题#{topic_id} 从论坛列表取得开奖结果={result}"
                )

            if result:
                item["result"] = result

            matched_floor = None
            if detail:
                floors = detail.get("self_bets") or []
                if not floors and detail.get("self_bet"):
                    floors = [detail["self_bet"]]
                matched_floor = self._match_self_bet_floor(item, floors)

                if matched_floor and matched_floor.get("profit") is not None:
                    item["profit"] = matched_floor["profit"]
                    item["status"] = "settled"
                    changed = True
                    logger.info(
                        f"{self.LOG_TAG}主题#{topic_id} 兑奖评分结算 "
                        f"{item.get('bet_type')} 盈亏={item['profit']}"
                    )
                elif (
                    not floors
                    and detail.get("profit") is not None
                    and item.get("profit") is None
                    and len([h for h in history if str(h.get("topic_id")) == str(topic_id)]) <= 1
                ):
                    # 仅单注主题可安全使用汇总 profit
                    item["profit"] = detail["profit"]
                    item["status"] = "settled"
                    changed = True

                ticket_hit = bool(
                    (matched_floor and matched_floor.get("got_ticket"))
                    or detail.get("got_ticket")
                    or (detail.get("self_bet") and detail["self_bet"].get("got_ticket"))
                )
                if ticket_hit and not item.get("got_ticket"):
                    # 同帖多注只给一笔记观影券，避免重复累计
                    sibling_has_ticket = any(
                        str(h.get("topic_id")) == str(topic_id)
                        and h is not item
                        and h.get("got_ticket")
                        for h in history
                    )
                    if not sibling_has_ticket:
                        item["got_ticket"] = True
                        day = item.get("date") or self._today_str()
                        tickets_by_day[day] = int(tickets_by_day.get(day, 0) or 0) + 1
                        changed = True

            # 已开奖但评分未刷出 / 翻页未找到楼层：用本地下注记录 + 开奖类型兜底
            if item.get("profit") is None and result:
                locked = bool(
                    (detail and detail.get("locked"))
                    or forum_info.get("locked")
                    or result
                )
                if locked:
                    bet_type = item.get("bet_type")
                    amount = item.get("amount")
                    if matched_floor:
                        bet_type = matched_floor.get("bet_type") or bet_type
                        if matched_floor.get("amount") is not None:
                            amount = matched_floor.get("amount")
                    profit = self._calc_settle_profit(bet_type, amount, result)
                    if profit is not None:
                        item["profit"] = profit
                        item["status"] = "settled"
                        item["result"] = result
                        changed = True
                        logger.info(
                            f"{self.LOG_TAG}主题#{topic_id} 兜底结算：下注={bet_type} {amount} "
                            f"开奖={result} 盈亏={profit}"
                        )

            if (was_pending or need_notify) and item.get("profit") is not None:
                if not item.get("settle_notified"):
                    newly_settled.append(item)
                    item["settle_notified"] = True
                    changed = True

        if changed:
            self.save_data("history", history)
            self.save_data("tickets_by_day", tickets_by_day)
        logger.info(f"{self.LOG_TAG}同步完成，新结算通知 {len(newly_settled)} 条")
        flags_dirty = False
        for item in newly_settled:
            if (item.get("mode") or "").lower() == "martingale" and not item.get("mg_applied"):
                try:
                    self._update_martingale_after_settle(item)
                    item["mg_applied"] = True
                    flags_dirty = True
                except Exception as e:  # noqa: BLE001
                    logger.error(
                        f"{self.LOG_TAG}结算后推进倍投链失败，下轮自动重试: {e}"
                    )
                    item["settle_notified"] = False
                    flags_dirty = True
                    continue
            self._try_notify(self._notify_settlement, item)
        if flags_dirty:
            self.save_data("history", history)

    def _refresh_today_tickets(self):
        """按自然天统计自己评论中的观影券次数。"""
        today = self._today_str()
        history = self.get_data("history") or []
        known_ids = {str(h.get("topic_id")) for h in history if h.get("got_ticket")}
        count = sum(1 for h in history if h.get("date") == today and h.get("got_ticket"))

        # 仅在配置了观影券上限时额外扫今日已结帖，补录非本插件下注获得的券
        if self._max_daily_tickets is not None:
            topics = self._list_forum_topics(pages=2)
            checked = 0
            for t in topics:
                if not (t.get("draw_time") or "").startswith(today):
                    continue
                if not t.get("result") and not t.get("locked"):
                    continue
                tid = str(t["topic_id"])
                if tid in known_ids:
                    continue
                checked += 1
                if checked > 12:
                    break
                detail = self._fetch_topic_detail(tid, max_pages=2)
                if detail and detail.get("got_ticket"):
                    count += 1
                    known_ids.add(tid)

        tickets_by_day = dict(self.get_data("tickets_by_day") or {})
        # 修复：计数必须单调不减。站点抓取失败时补录会漏算，若直接用本次
        # 重算值覆盖，会把已达上限的计数从 3 冲回 2，导致上限判断失效继续下注。
        # 改为与已存值取较大者，确保当日一旦达标不再回退；跨日因 key 不同自然重置。
        try:
            prev_today = int(tickets_by_day.get(today, 0) or 0)
        except (TypeError, ValueError):
            prev_today = 0
        tickets_by_day[today] = max(prev_today, int(count))
        cutoff = (
            datetime.now(tz=pytz.timezone(settings.TZ)) - timedelta(days=60)
        ).strftime("%Y-%m-%d")
        tickets_by_day = {k: v for k, v in tickets_by_day.items() if k >= cutoff}
        self.save_data("tickets_by_day", tickets_by_day)

    def _summarize_pl(self, history: List[dict], period: str) -> Dict[str, Any]:
        today = datetime.now(tz=pytz.timezone(settings.TZ)).date()
        if period == "day":
            start = today
        elif period == "week":
            start = today - timedelta(days=today.weekday())
        elif period == "month":
            start = today.replace(day=1)
        else:
            start = date(1970, 1, 1)
        start_s = start.strftime("%Y-%m-%d")
        bets = 0
        settled = 0
        wins = 0
        losses = 0
        profit = 0
        for h in history:
            d = h.get("date") or ""
            if d < start_s:
                continue
            bets += 1
            if h.get("profit") is None:
                continue
            settled += 1
            p = int(h["profit"])
            profit += p
            if p > 0:
                wins += 1
            elif p < 0:
                losses += 1
        return {
            "bets": bets,
            "settled": settled,
            "wins": wins,
            "losses": losses,
            "profit": profit,
        }

    @staticmethod
    def _count_bets_on(history: List[dict], day: str) -> int:
        return sum(1 for h in history if h.get("date") == day)

    # ------------------------------------------------------------------ #
    # 工具
    # ------------------------------------------------------------------ #
    # ------------------------------------------------------------------ #
    # 拟人辅助
    # ------------------------------------------------------------------ #
    def _human_pause(self, low: float, high: float):
        if not self._humanize:
            return
        low = max(0.0, float(low))
        high = max(low, float(high))
        time.sleep(random.uniform(low, high))

    def _humanize_amount(self, amount: int) -> int:
        if not self._humanize or self._amount_jitter_pct <= 0:
            return self._clamp_amount(amount)
        factor = 1.0 + random.uniform(-self._amount_jitter_pct, self._amount_jitter_pct)
        jittered = int(round(amount * factor))
        # 金额略取整到 10，更像手填
        if jittered >= 100:
            jittered = int(round(jittered / 10.0) * 10)
        return self._clamp_amount(jittered)

    def _jittered_reply_interval(self) -> int:
        base = max(1, int(self._reply_interval))
        if not self._humanize or self._reply_jitter_ratio <= 0:
            return base
        delta = base * self._reply_jitter_ratio
        val = int(round(random.uniform(base - delta, base + delta)))
        return max(5, val)

    def _in_idle_hours(self) -> bool:
        raw = (self._idle_hours or "").strip()
        if not raw or raw in ("0", "-", "无", "off", "none"):
            return False
        m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*[-~～到至]\s*(\d{1,2})(?::(\d{2}))?$", raw)
        if not m:
            logger.warning(f"{self.LOG_TAG}无法解析不活跃时段: {raw}")
            return False
        start_h, start_m = int(m.group(1)), int(m.group(2) or 0)
        end_h, end_m = int(m.group(3)), int(m.group(4) or 0)
        if not (0 <= start_h <= 23 and 0 <= end_h <= 23 and 0 <= start_m < 60 and 0 <= end_m < 60):
            return False
        now = datetime.now(tz=pytz.timezone(settings.TZ))
        minutes = now.hour * 60 + now.minute
        start = start_h * 60 + start_m
        end = end_h * 60 + end_m
        if start == end:
            return False
        if start < end:
            return start <= minutes < end
        # 跨午夜，如 23-6
        return minutes >= start or minutes < end

    def _topic_remain_min(self, topic: Dict[str, Any]) -> Optional[float]:
        """距开奖剩余分钟；无开奖时间/解析失败返回 None（视为可下注）。"""
        draw = (topic.get("draw_time") or "").strip()
        if not draw:
            return None
        try:
            dt = datetime.strptime(draw[:19], "%Y-%m-%d %H:%M:%S")
            tz = pytz.timezone(settings.TZ)
            if dt.tzinfo is None:
                dt = tz.localize(dt)
            return (dt - datetime.now(tz=tz)).total_seconds() / 60.0
        except Exception:
            return None

    def _effective_draw_max_min(self) -> float:
        """窗口上限封顶到站点真实节奏（相邻开奖约 11 分钟）。"""
        return float(min(self._bet_before_draw_max, self.DRAW_CYCLE_MAX_MIN))

    def _human_delay_buffer_sec(self) -> float:
        """选题到发帖之间的拟人延迟预估（秒），选题端据此预留缓冲。"""
        if not self._humanize:
            return 0.0
        sec = self._fake_browse_max * 12.0   # 假浏览：每帖 GET + pause 上界
        sec += 18.0                           # 二次确认详情（多页 GET）
        sec += self._pre_bet_delay_max        # 进帖停顿上界
        sec += 10.0                           # 发帖前预览 GET + pause
        sec += 20.0                           # 网络/结算余量
        return sec

    def _topic_in_select_window(self, topic: Dict[str, Any]) -> bool:
        """选题窗口：下限=基础下限+拟人延迟缓冲，上限封顶真实节奏。
        确保耗完拟人延迟后，发帖时仍落在下注窗口内，不再整轮白跑。"""
        mins = self._topic_remain_min(topic)
        if mins is None:
            return True
        hi = self._effective_draw_max_min()
        lo = self._bet_before_draw_min + self._human_delay_buffer_sec() / 60.0
        if lo >= hi:
            lo = max(1.0, hi - 1.0)
        ok = lo <= mins <= hi
        if not ok:
            logger.debug(
                f"{self.LOG_TAG}选题跳过#{topic.get('topic_id')} "
                f"剩余{mins:.1f}分 需要[{lo:.1f},{hi:g}]"
            )
        return ok

    def _topic_in_bet_window(self, topic: Dict[str, Any]) -> bool:
        """发帖窗口：下限=基础下限，上限封顶真实节奏。
        选题端已预留延迟缓冲，此处仅防止延迟超预期后撞开奖。"""
        mins = self._topic_remain_min(topic)
        if mins is None:
            return True
        lo = self._bet_before_draw_min
        hi = self._effective_draw_max_min()
        ok = lo <= mins <= hi
        if not ok:
            logger.debug(
                f"{self.LOG_TAG}主题#{topic.get('topic_id')} 不在时间窗 "
                f"剩余{mins:.1f}分 需要[{lo:g},{hi:g}]"
            )
        return ok

    def _fake_browse_topics(self, topics: List[Dict[str, Any]]):
        if not self._humanize or self._fake_browse_max <= 0:
            return
        closed = [
            t
            for t in topics
            if t.get("topic_id") and (t.get("result") or t.get("locked") or not t.get("open"))
        ]
        if not closed:
            return
        n = random.randint(0, min(self._fake_browse_max, len(closed)))
        if n <= 0:
            return
        samples = random.sample(closed, n)
        forum_ref = f"{self.BASE_URL}/forums.php?action=viewforum&forumid={self.FORUM_ID}"
        for t in samples:
            tid = t["topic_id"]
            path = f"/forums.php?action=viewtopic&forumid={self.FORUM_ID}&topicid={tid}"
            logger.info(f"{self.LOG_TAG}拟人假浏览主题#{tid}")
            self._get(path, referer=forum_ref)
            self._human_pause(1.0, 4.0)

    @staticmethod
    def _clamp_amount(value: Any) -> int:
        try:
            amount = int(float(value))
        except (TypeError, ValueError, OverflowError):
            amount = 100
        return max(100, min(100000, amount))

    @classmethod
    def _clamp_interval(cls, value: Any) -> int:
        try:
            n = int(float(value))
        except (TypeError, ValueError, OverflowError):
            n = 30
        return max(0, min(600, n))

    @staticmethod
    def _match_self_bet_floor(
        item: Dict[str, Any], floors: List[Dict[str, Any]]
    ) -> Optional[Dict[str, Any]]:
        """按类型(+金额)匹配帖内自己的下注楼层。"""
        if not floors:
            return None
        bet_type = item.get("bet_type")
        amount = item.get("amount")
        typed = [f for f in floors if f.get("bet_type") == bet_type]
        if not typed:
            return None
        if amount is not None:
            for f in typed:
                try:
                    if int(f.get("amount")) == int(amount):
                        return f
                except (TypeError, ValueError):
                    continue
        return typed[0]

    @staticmethod
    def _to_optional_int(value: Any) -> Optional[int]:
        if value is None or value == "":
            return None
        try:
            n = int(value)
            return n if n > 0 else None
        except (TypeError, ValueError, OverflowError):
            return None

    @staticmethod
    def _parse_amount(text: str) -> int:
        text = (text or "").strip().lower().replace(",", "")
        if text.endswith("w"):
            return int(float(text[:-1]) * 10000)
        return int(float(text))

    def _is_before_draw(self, draw_time: str) -> bool:
        try:
            tz = pytz.timezone(settings.TZ)
            dt = tz.localize(datetime.strptime(draw_time, "%Y-%m-%d %H:%M:%S"))
            return datetime.now(tz) < dt
        except Exception:
            return True

    def _next_cron_time(self) -> str:
        try:
            if not self._cron:
                return "—"
            tz = pytz.timezone(settings.TZ)
            trigger = CronTrigger.from_crontab(self._cron, timezone=settings.TZ)
            nxt = trigger.get_next_fire_time(None, datetime.now(tz=tz))
            return nxt.strftime("%Y-%m-%d %H:%M:%S") if nxt else "—"
        except Exception as e:
            logger.debug(f"{self.LOG_TAG}计算下次周期失败: {e}")
            return "—"

    def _now_str(self) -> str:
        return datetime.now(tz=pytz.timezone(settings.TZ)).strftime("%Y-%m-%d %H:%M:%S")

    def _today_str(self) -> str:
        return datetime.now(tz=pytz.timezone(settings.TZ)).strftime("%Y-%m-%d")
