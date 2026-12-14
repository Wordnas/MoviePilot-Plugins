# -*- coding: utf-8 -*-
"""领克签到助手：MoviePilot V3 每日签到与分享插件骨架。"""

from datetime import datetime
from typing import Any, Dict, List, Tuple

from apscheduler.triggers.cron import CronTrigger
from app.sdk.logging import logger
from app.sdk.plugin import _PluginBase

from .client import DEFAULT_ARTICLE_ID, LynkCoClient


class LynkCoSignInAssistant(_PluginBase):
    """每日自动执行领克签到与分享任务，并通过 MoviePilot 统一通知结果。"""

    plugin_name = "领克签到助手"
    plugin_desc = "每日自动签到、分享任务，并把执行结果推送到 MoviePilot 已配置的通知渠道。"
    plugin_icon = "https://raw.githubusercontent.com/Wordnas/MoviePilot-Plugins/main/icons/lynkco.png?h=e0af85a9"
    plugin_version = "0.1.2"
    plugin_author = "Wordnas"
    author_url = "https://github.com/Wordnas"
    plugin_config_prefix = "lynkcosigninassistant_"
    plugin_order = 50
    auth_level = 2

    _enabled = False
    _notify = True
    _do_share = True
    _cron = "0 8 * * *"
    _article_id = DEFAULT_ARTICLE_ID
    _timeout = 30
    _token = ""
    _refresh_token = ""
    _device_id = ""
    _native_app_key = ""
    _native_app_secret = ""
    _native_app_code = ""
    _last_result: Dict[str, Any] = {}

    def init_plugin(self, config: dict = None) -> None:
        """读取配置并建立运行状态；不在此处发起网络请求。"""
        config = config or {}
        self._enabled = bool(config.get("enabled"))
        self._notify = bool(config.get("notify", True))
        self._do_share = bool(config.get("do_share", True))
        self._cron = str(config.get("cron") or "0 8 * * *").strip()
        self._article_id = str(config.get("article_id") or DEFAULT_ARTICLE_ID).strip()
        self._timeout = int(config.get("timeout") or 30)
        self._token = str(config.get("token") or "").strip()
        self._refresh_token = str(config.get("refresh_token") or "").strip()
        self._device_id = str(config.get("device_id") or "").strip()
        self._native_app_key = str(config.get("native_app_key") or "").strip()
        self._native_app_secret = str(config.get("native_app_secret") or "").strip()
        self._native_app_code = str(config.get("native_app_code") or "").strip()

    def get_state(self) -> bool:
        return self._enabled

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        """插件配置页：按 MoviePilot V3 的 VRow/VCol 规范排版，避免提示文字与字段重叠。"""

        def row(*cols: dict) -> dict:
            return {"component": "VRow", "content": list(cols)}

        def col(component: dict, md: int = 12) -> dict:
            return {
                "component": "VCol",
                "props": {"cols": 12, "md": md},
                "content": [component],
            }

        def text_field(model: str,
                       label: str,
                       placeholder: str = "",
                       password: bool = False,
                       md: int = 12) -> dict:
            props: Dict[str, Any] = {"model": model, "label": label}
            if placeholder:
                props["placeholder"] = placeholder
            if password:
                props["type"] = "password"
            return col({"component": "VTextField", "props": props}, md)

        def switch(model: str, label: str, color: str = "primary", md: int = 4) -> dict:
            return col(
                {
                    "component": "VSwitch",
                    "props": {"model": model, "label": label, "color": color},
                },
                md,
            )

        def alert(text: str, kind: str = "info") -> dict:
            return col(
                {
                    "component": "VAlert",
                    "props": {"type": kind, "variant": "tonal", "text": text},
                }
            )

        form_content = [
            alert(
                "首次使用需人工获取一次 refreshToken + deviceId；之后由插件自动续期。"
                "凭据仅保存在 MoviePilot 插件数据中。"
            ),
            row(
                switch("enabled", "启用插件", "primary"),
                switch("notify", "推送执行结果", "info"),
                switch("do_share", "同时执行分享任务", "warning"),
            ),
            row(
                col(
                    {
                        "component": "VCronField",
                        "props": {
                            "model": "cron",
                            "label": "定时表达式",
                            "placeholder": "五字段 cron，默认 0 8 * * *",
                        },
                    }
                )
            ),
            row(
                text_field("timeout", "接口超时（秒）", "默认 30", md=6),
                text_field("article_id", "分享文章 ID（可选）", "留空使用内置默认文章", md=6),
            ),
            alert(
                "分享接口每日有加分上限，重复调用不会重复加分；固定文章 ID 可能下架，后续可改为动态获取。",
                "warning",
            ),
            row(
                text_field(
                    "token",
                    "access token（可选）",
                    "约 30 分钟有效；优先级低于 refreshToken",
                    password=True,
                    md=6,
                ),
                text_field(
                    "refresh_token",
                    "refreshToken（推荐）",
                    "约 30 天有效，需与 deviceId 配对",
                    password=True,
                    md=6,
                ),
            ),
            row(
                text_field(
                    "device_id",
                    "deviceId",
                    "与 refreshToken 配对",
                    password=True,
                    md=6,
                ),
                text_field(
                    "native_app_code",
                    "nativeAppCode（可选）",
                    "留空则走 HMAC 签名续期",
                    password=True,
                    md=6,
                ),
            ),
            row(
                text_field(
                    "native_app_key",
                    "nativeAppKey",
                    "从领克 App 提取",
                    password=True,
                    md=6,
                ),
                text_field(
                    "native_app_secret",
                    "nativeAppSecret",
                    "从领克 App 提取",
                    password=True,
                    md=6,
                ),
            ),
            alert("凭据仅保存在 MoviePilot 插件数据中，不会回显明文；请勿提交到公开仓库。", "warning"),
        ]

        return [{
            "component": "VForm",
            "content": form_content,
        }], {
            "enabled": False,
            "notify": True,
            "do_share": True,
            "cron": "0 8 * * *",
            "timeout": 30,
            "article_id": DEFAULT_ARTICLE_ID,
            "token": "",
            "refresh_token": "",
            "device_id": "",
            "native_app_key": "",
            "native_app_secret": "",
            "native_app_code": "",
        }

    def get_service(self) -> List[Dict[str, Any]]:
        """由 MoviePilot 宿主调度器管理的周期任务。"""
        if not self._enabled or not self._cron:
            return []
        return [{
            "id": "LynkCoSignInAssistant.Run",
            "name": "领克签到助手 · 每日任务",
            "trigger": CronTrigger.from_crontab(self._cron),
            "func": self.run_daily,
            "kwargs": {},
        }]

    def get_api(self) -> List[Dict[str, Any]]:
        if not self._enabled:
            return []
        return [
            {
                "path": "/run",
                "endpoint": self.api_run,
                "methods": ["POST"],
                "auth": "bear",
                "summary": "手动执行一次签到与分享",
            },
            {
                "path": "/history",
                "endpoint": self.api_history,
                "methods": ["GET"],
                "auth": "bear",
                "summary": "查询最近执行记录",
            },
        ]

    def get_page(self) -> List[dict]:
        return [{
            "component": "VAlert",
            "props": {
                "type": "info",
                "variant": "tonal",
                "text": self._summary_text(),
            },
        }]

    def stop_service(self) -> None:
        """本插件不创建后台线程或自有调度器，无需额外释放资源。"""
        logger.info("[LynkCoSignInAssistant] 插件已停止")

    def _build_client(self) -> LynkCoClient:
        cache = self.get_data("token_cache") or {}
        return LynkCoClient({
            "native_app_key": self._native_app_key,
            "native_app_secret": self._native_app_secret,
            "native_app_code": self._native_app_code,
            "token": cache.get("token") or self._token,
            "refresh_token": cache.get("refresh_token") or self._refresh_token,
            "device_id": self._device_id,
            "token_expire_at": cache.get("expire_at") or 0,
            "refresh_expire_at": cache.get("refresh_expire_at") or 0,
            "timeout": self._timeout,
        })

    @staticmethod
    def _point(data: Any) -> Any:
        if not isinstance(data, dict):
            return None
        payload = data.get("data")
        if not isinstance(payload, dict):
            return None
        for key in ("point", "energy", "myEnergy"):
            if key in payload:
                return payload[key]
        return None

    def _summary_text(self) -> str:
        result = self._last_result or {}
        if not result:
            return "暂无执行记录，可在插件配置中启用定时任务，或调用 /run 手动执行一次。"
        if result.get("error"):
            return f"最近一次执行失败：{result['error']}"
        return (
            f"最近一次执行：{'成功' if result.get('ok') else '部分失败'}；"
            f"签到={'今日已完成' if result.get('already_signed') else '已尝试'}；"
            f"分享={'已执行' if result.get('share_result', {}).get('ok') else '未执行或失败'}"
        )

    def _build_report(self, result: Dict[str, Any]) -> str:
        if result.get("error"):
            return f"领克每日任务执行失败：{result['error']}"

        sign_result = result.get("sign_result") or {}
        share_result = result.get("share_result") or {}
        if result.get("already_signed"):
            sign_text = "今日已签到，跳过"
        elif sign_result.get("success") is True or str(sign_result.get("code")) in ("200", "success"):
            sign_text = "签到成功"
        else:
            sign_text = "签到失败"

        if share_result.get("skipped"):
            share_text = "未启用"
        elif share_result.get("ok"):
            share_text = "分享已上报（请以积分变化为准）"
        else:
            share_text = f"分享失败：{share_result.get('error') or '接口未返回成功'}"

        before = self._point(result.get("energy_before"))
        after = self._point(result.get("energy_after"))
        energy_text = f"{before} → {after}" if before is not None and after is not None else "未获取"

        return (
            f"签到：{sign_text}\n"
            f"分享：{share_text}\n"
            f"能量体：{energy_text}\n"
            f"Token：{'已自动续期' if result.get('token_refreshed') else '复用缓存'}\n"
            f"时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
        )

    def run_daily(self, manual: bool = False) -> Dict[str, Any]:
        """执行一次完整的签到 + 分享流程，并写入历史与通知。"""
        prefix = "[手动触发]" if manual else "[定时任务]"
        try:
            client = self._build_client()
            result = client.run_daily(do_share=self._do_share, article_id=self._article_id)
            self.save_data("token_cache", client.token_state())
        except Exception as exc:
            result = {"ok": False, "error": str(exc)}
            logger.warning(f"[LynkCoSignInAssistant] {prefix} 构建客户端失败: {exc}")

        self._last_result = result
        entry = {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "manual": manual,
            "ok": bool(result.get("ok")),
            "already_signed": bool(result.get("already_signed")),
            "error": result.get("error") or "",
        }
        try:
            history = self.get_data("history") or []
            history.insert(0, entry)
            self.save_data("history", history[:30])
            self.save_data("last_result", result)
        except Exception as exc:
            logger.warning(f"[LynkCoSignInAssistant] 保存运行记录失败: {exc}")

        report = self._build_report(result)
        if self._notify and self._enabled:
            try:
                self.post_message(title="领克签到助手 · 每日任务", text=report)
            except Exception as exc:
                logger.warning(f"[LynkCoSignInAssistant] 通知发送失败: {exc}")

        logger.info(f"[LynkCoSignInAssistant] {prefix} 执行完成: ok={result.get('ok')}")
        return result

    def api_run(self) -> Dict[str, Any]:
        return self.run_daily(manual=True)

    def api_history(self) -> List[dict]:
        return self.get_data("history") or []
