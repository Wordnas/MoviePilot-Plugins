# -*- coding: utf-8 -*-
"""领克接口最小客户端：签名、token 续期、签到、分享、积分查询。

本模块不读取 env.json，不修改全局环境变量；所有凭据由插件配置显式传入。
仅实现「领克签到助手」所需的最小接口集合，便于在 MoviePilot V3 中内嵌。
"""

import base64
import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Dict, Optional

import requests

BASE_URL = "https://app-api-gw-toc.lynkco.com"
NATIVE_BASE_URL = "https://app-services.lynkco.com.cn"

APP_VERSION = "4.2.8"
APP_BUILD = "40208072"
NATIVE_APP_UA = "CA_iOS_SDK_2.0"
IOS_SIGNATURE_HEADERS = "X-Ca-Key,X-Ca-Nonce,X-Ca-Signature-Method,X-Ca-Timestamp,X-Ca-Version,token"

EP_SIGN_DAY_INFO = "/up/api/v1/user/sign/day/info"
EP_SIGN_UPGRADE = "/up/api/v1/user/sign/upgrade"
EP_MY_ENERGY = "/app/energy/myEnergy"
EP_MY_GROWTH = "/app/energy/my/growth"
EP_TASK_LIST = "/up/api/v1/userReward/getTaskList"
EP_REFRESH = "/auth/login/refresh"
EP_GET_SHARE_CODE = "/app/v1/task/getShareCode"
EP_SHARE_REPORTING = "/app/v1/task/shareReporting"

DEFAULT_ARTICLE_ID = "2075054309774663680"
TOKEN_SAFETY_MARGIN_MS = 60000

# 领克 App 应用级网关密钥（公开厂商常量，非用户个人凭据）。
# 经网关实测：iOS 签名构造 + 以下密钥对可正常通过签名校验；APPCODE 可用于续期。
# 内置后用户无需填写这些字段，只需提供一次性登录得到的 refreshToken + deviceId。
BUNDLED_NATIVE_APP_KEY = "204644386"
BUNDLED_NATIVE_APP_SECRET = "QCl7udM3PB9cOIOwquwPglikFQnzJRsX"
BUNDLED_NATIVE_APP_CODE = "3fa3314998bd4195a9fe2df3e85e6a12"


class LynkCoConfigError(ValueError):
    """配置缺少必要字段时抛出。"""


def article_share_url(article_id: str) -> str:
    """构造分享任务使用的文章落地页 URL。"""
    return (
        "https://h5.lynkco.com/app-h5/dist/web/pages/exploration/article/index.html"
        f"?id={article_id}&isShare=lynkco%3A%2F%2Fwx%2F%3FrouteUrl%3D%2Fpages%2Fexploration%2Farticle%2Findex.js%3Fid%3D{article_id}"
    )


class LynkCoClient:
    """封装领克 App 原生网关签名与每日任务接口。"""

    def __init__(self, config: Dict[str, Any]):
        # 应用级密钥优先使用用户显式配置，未配置时回退到内置公开厂商常量。
        self.native_app_key = str(config.get("native_app_key") or "").strip() or BUNDLED_NATIVE_APP_KEY
        self.native_app_secret = str(config.get("native_app_secret") or "").strip() or BUNDLED_NATIVE_APP_SECRET
        self.native_app_code = str(config.get("native_app_code") or "").strip() or BUNDLED_NATIVE_APP_CODE
        if not self.native_app_key or not self.native_app_secret:
            raise LynkCoConfigError("缺少 nativeAppKey 或 nativeAppSecret，无法计算网关签名")

        self.refresh_token = str(config.get("refresh_token") or "").strip()
        self.device_id = str(config.get("device_id") or "").strip()
        self.token = str(config.get("token") or "").strip()
        self.token_expire_at = config.get("token_expire_at") or 0
        self.refresh_expire_at = config.get("refresh_expire_at") or 0
        self.timeout = int(config.get("timeout") or 30)
        self.session = requests.Session()

    @staticmethod
    def _is_success(data: Any) -> bool:
        if not isinstance(data, dict):
            return False
        if data.get("success") is True:
            return True
        return str(data.get("code")) in ("200", "success")

    @staticmethod
    def _gmt_date() -> str:
        return time.strftime("%a, %d %b %Y %H:%M:%S GMT", time.gmtime())

    def _sign_headers(self, method: str, path: str, *, query: Optional[dict] = None,
                      body: Optional[bytes] = None, token: str = "") -> Dict[str, str]:
        """复刻 iOS 原生网关签名：METHOD/Accept/Content-MD5/Content-Type/Date/签名头/Path。"""
        nonce = uuid.uuid4().hex
        timestamp = str(int(time.time() * 1000))
        date_str = self._gmt_date()
        content_md5 = ""
        if body:
            content_md5 = base64.b64encode(hashlib.md5(body).digest()).decode()

        accept = "application/json"
        content_type = "application/json; charset=UTF-8"
        items = [
            ("X-Ca-Key", self.native_app_key),
            ("X-Ca-Nonce", nonce),
            ("X-Ca-Signature-Method", "HmacSHA256"),
            ("X-Ca-Timestamp", timestamp),
            ("X-Ca-Version", "1"),
            ("token", token or ""),
        ]

        parts = [method.upper(), "\n", accept, "\n", content_md5, "\n", content_type, "\n", date_str, "\n"]
        for name, value in items:
            parts.append(f"{name}:{value}")
            parts.append("\n")
        parts.append(path)
        if query:
            sorted_query = "&".join(
                f"{key}={value}" for key, value in sorted(query.items())
                if value is not None and value != ""
            )
            if sorted_query:
                parts.append("?")
                parts.append(sorted_query)

        signature = base64.b64encode(
            hmac.new(
                self.native_app_secret.encode("utf-8"),
                "".join(parts).encode("utf-8"),
                hashlib.sha256,
            ).digest()
        ).decode()

        headers = {name: value for name, value in items}
        headers.update({
            "x-ca-signature-headers": IOS_SIGNATURE_HEADERS,
            "x-ca-signature": signature,
            "date": date_str,
            "accept": accept,
            "content-type": content_type,
        })
        if content_md5:
            headers["content-md5"] = content_md5
        return headers

    def _device_headers(self, token: str = "") -> Dict[str, str]:
        headers = {
            "User-Agent": NATIVE_APP_UA,
            "appVersionCode": APP_VERSION,
            "appVersionName": APP_BUILD,
            "appversion": APP_VERSION,
            "publicPlatform": "iOS",
            "gl_dev_name": "iPhone",
            "gl_dev_model": "iPhone 15 Pro",
            "gl_dev_brand": "Apple",
            "gl_dev_platform": "iOS",
            "gl_os_version": "27.0.1",
            "gl_app_version": APP_VERSION,
            "gl_app_build": APP_BUILD,
        }
        if self.device_id:
            headers["gl_dev_id"] = self.device_id
        if token:
            headers["svcsid"] = token
        return headers

    def _request(self, method: str, path: str, *, base: str = BASE_URL,
                 query: Optional[dict] = None, body_bytes: Optional[bytes] = None,
                 json_body: Optional[dict] = None, token: str = "",
                 extra: Optional[dict] = None) -> dict:
        if json_body is not None and body_bytes is None:
            body_bytes = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        headers = self._sign_headers(method, path, query=query, body=body_bytes, token=token)
        headers.update(self._device_headers(token))
        headers["ca_version"] = "1"
        headers["x-requiretoken"] = "false"
        if extra:
            headers.update(extra)

        response = self.session.request(
            method,
            base + path,
            params=query,
            data=body_bytes,
            headers=headers,
            timeout=self.timeout,
        )
        try:
            return response.json()
        except ValueError:
            raise RuntimeError(
                f"[{method} {path}] 接口未返回 JSON，HTTP {response.status_code}，"
                f"响应前 200 字符: {response.text[:200]!r}"
            ) from None

    def _parse_token_response(self, data: dict) -> dict:
        if not self._is_success(data):
            raise RuntimeError(f"refreshToken 续期失败: {data}")
        dto = (data.get("data") or {}).get("centerTokenDto") or {}
        token = dto.get("token")
        if not token:
            raise RuntimeError(f"续期响应缺少 token: {data}")
        self.token = token
        self.refresh_token = dto.get("refreshToken") or self.refresh_token
        self.token_expire_at = dto.get("expireAt") or 0
        self.refresh_expire_at = dto.get("refreshExpireAt") or self.refresh_expire_at
        return {"token": token, "refresh_token": self.refresh_token, "expire_at": self.token_expire_at}

    def _refresh_by_appcode(self) -> dict:
        if not self.native_app_code:
            raise RuntimeError("未配置 nativeAppCode")
        query = {
            "refreshToken": self.refresh_token,
            "deviceId": self.device_id,
            "deviceType": "IOS",
            "appVersion": APP_VERSION,
        }
        headers = {
            "Authorization": f"APPCODE {self.native_app_code}",
            "accept": "application/json",
            "content-type": "application/json; charset=UTF-8",
            "token": "",
            "x-ca-version": "1",
        }
        headers.update(self._device_headers(""))
        response = self.session.get(
            NATIVE_BASE_URL + EP_REFRESH,
            params=query,
            headers=headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        return self._parse_token_response(response.json())

    def _refresh_by_signature(self) -> dict:
        query = {"deviceId": self.device_id, "refreshToken": self.refresh_token}
        data = self._request(
            "GET",
            EP_REFRESH,
            base=NATIVE_BASE_URL,
            query=query,
            token="",
            extra={"oauth": "false"},
        )
        return self._parse_token_response(data)

    def refresh_access_token(self) -> dict:
        """优先 APPCODE，失败后回退 HMAC 签名。"""
        errors = []
        if self.native_app_code:
            try:
                return self._refresh_by_appcode()
            except Exception as exc:
                errors.append(f"APPCODE: {exc}")
        try:
            return self._refresh_by_signature()
        except Exception as exc:
            errors.append(f"HMAC: {exc}")
        raise RuntimeError("refreshToken 续期失败；" + " | ".join(errors))

    def ensure_token(self) -> str:
        now_ms = time.time() * 1000
        try:
            remain = float(self.token_expire_at) - now_ms
        except (TypeError, ValueError):
            remain = 0
        if self.token and remain > TOKEN_SAFETY_MARGIN_MS:
            return self.token
        if self.refresh_token and self.device_id:
            self.refresh_access_token()
            return self.token
        if self.token:
            return self.token
        raise RuntimeError("缺少有效 token；请配置 token，或配置 refreshToken + deviceId")

    def token_state(self) -> dict:
        return {
            "token": self.token,
            "refresh_token": self.refresh_token,
            "expire_at": self.token_expire_at,
            "refresh_expire_at": self.refresh_expire_at,
        }

    def get_energy(self, token: str) -> dict:
        return self._request("GET", EP_MY_ENERGY, token=token)

    def get_growth(self, token: str) -> dict:
        return self._request("GET", EP_MY_GROWTH, token=token)

    def get_task_list(self, token: str) -> dict:
        return self._request("GET", EP_TASK_LIST, token=token)

    def get_sign_day_info(self, token: str) -> dict:
        return self._request("GET", EP_SIGN_DAY_INFO, token=token)

    def do_sign(self, token: str) -> dict:
        """执行签到；即使 body 为空对象也要计算 Content-MD5。"""
        return self._request("POST", EP_SIGN_UPGRADE, body_bytes=b"{}", token=token)

    def _security_info(self) -> str:
        return json.dumps({
            "osVersion": "27.0.1",
            "platform": "ios",
            "os": "iOS",
            "brand": "Apple",
            "model": "iPhone 15 Pro",
            "appVersion": APP_VERSION,
            "isUsingVpn": "true",
            "isSetProxy": "true",
            "isJailbreak": "false",
            "isCharging": "4",
            "battery": "95",
            "networkType": "NETWORK_5G",
            "screenResolution": "1179 * 2556",
            "channel": "ios%E5%AE%98%E6%96%B9",
            "geelyDeviceId": self.device_id,
            "deviceUUID": self.device_id,
            "deviceToken": "",
        }, ensure_ascii=False, separators=(",", ":"))

    def do_share(self, token: str, article_id: Optional[str] = None) -> dict:
        """简化两步法：getShareCode -> shareReporting。"""
        target_id = str(article_id or DEFAULT_ARTICLE_ID)
        risk_request_info = json.dumps({
            "openTimeStamp": time.strftime("%Y-%m-%d %H:%M:%S"),
            "shareContentType": 1,
            "shareContentURL": article_share_url(target_id),
        }, ensure_ascii=False, separators=(",", ":"))

        code_info = self._request(
            "GET",
            EP_GET_SHARE_CODE,
            token=token,
            extra={
                "risk_type": "1",
                "risk_request_info": risk_request_info,
                "sweet_security_info": self._security_info(),
                "os": "13",
            },
        )
        share_code = code_info.get("data")
        if not share_code:
            return {"ok": False, "article_id": target_id, "detail": {"getShareCode": code_info}}

        body = {
            "businessNo": target_id,
            "eventData": {
                "firstClassification": "文章",
                "secondClassification": "",
            },
        }
        report = self._request(
            "POST",
            EP_SHARE_REPORTING,
            query={"shareCode": share_code},
            json_body=body,
            token=token,
            extra={
                "Origin": "https://h5.lynkco.cn",
                "Referer": "https://h5.lynkco.cn/",
            },
        )
        message = str(report.get("message") or "")
        ok = self._is_success(report) or any(
            keyword in message for keyword in ("已分享", "已领取", "今日已", "已结束")
        )
        return {
            "ok": ok,
            "article_id": target_id,
            "detail": {"getShareCode": code_info, "shareReporting": report},
        }

    def run_daily(self, *, do_share: bool = True, article_id: Optional[str] = None) -> dict:
        """编排一次签到 + 分享 + 状态查询，返回结构化结果。"""
        result: Dict[str, Any] = {"ok": False, "token_refreshed": False}
        try:
            old_token = self.token
            token = self.ensure_token()
            result["token_refreshed"] = bool(self.refresh_token and self.token != old_token)

            energy_before = self.get_energy(token)
            day_info = self.get_sign_day_info(token)
            already_signed = (day_info.get("data") or {}).get("signStatus") == 1

            if already_signed:
                sign_result = {"skipped": True}
            else:
                sign_result = self.do_sign(token)

            if do_share:
                try:
                    share_result = self.do_share(token, article_id)
                except Exception as exc:
                    share_result = {"ok": False, "error": str(exc)}
            else:
                share_result = {"skipped": True}

            if (not already_signed) or share_result.get("ok"):
                time.sleep(3)

            energy_after = self.get_energy(token)
            try:
                growth = self.get_growth(token)
            except Exception:
                growth = {}
            try:
                tasks = self.get_task_list(token)
            except Exception:
                tasks = {}

            sign_ok = already_signed or self._is_success(sign_result)
            share_ok = bool(share_result.get("skipped")) or bool(share_result.get("ok"))

            result.update({
                "ok": sign_ok and share_ok,
                "already_signed": already_signed,
                "sign_result": sign_result,
                "share_result": share_result,
                "energy_before": energy_before,
                "energy_after": energy_after,
                "growth": growth,
                "tasks": tasks,
            })
        except Exception as exc:
            result["error"] = str(exc)
        return result
