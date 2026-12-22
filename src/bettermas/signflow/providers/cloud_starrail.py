"""云·星穹铁道签到 Provider：复用米游社凭据确认云端签到通知并统计新增免费时长。

协议来自云·星穹铁道网页端公开客户端：
- webLogin：``hkrpg-sdk`` 使用 app_id=8、channel_id=1、game_biz=hkrpg_cn；
- combo token 签名密钥：``4650f3a396d34d576c3d65df26415394``；
- 钱包 / 通知 / 确认通知接口位于 ``cg-hkrpg-api.mihoyo.com/hkrpg_cn/cg``。
"""

from __future__ import annotations

from ._cloud_game import CloudGameProviderBase, parse_cookie

PLATFORM = "cloud_starrail"
LABEL = "云·星穹铁道"
GAME_KEY = "starrail"
GAME_NAME = "崩坏：星穹铁道·云游戏"

BASE_URL = "https://cg-hkrpg-api.mihoyo.com/hkrpg_cn/cg"
WEB_LOGIN_URL = "https://hkrpg-sdk.mihoyo.com/hkrpg_cn/combo/granter/login/webLogin"
WALLET_URL = f"{BASE_URL}/wallet/wallet/get"
NOTIFICATIONS_URL = (
    f"{BASE_URL}/gamer/api/listNotifications"
    "?status=NotificationStatusUnread&type=NotificationTypePopup&is_sort=true"
)
ACK_NOTIFICATION_URL = f"{BASE_URL}/gamer/api/ackNotification"
APP_ID = 8
CHANNEL_ID = 1
GAME_BIZ = "hkrpg_cn"
APP_SIGN_KEY = b"4650f3a396d34d576c3d65df26415394"
AUTH_EXPIRED = frozenset({"-100", "-101", "-103", "10001", "10101", "10102", "10103"})
RISK_CODES = frozenset({"1034", "-3101", "-3503", "10035", "10041"})
WEB_MDK_VERSION = "2.49.0"
WEB_CLIENT_TYPE = "25"
APP_VERSION = "4.7.0"


class CloudStarrailProvider(CloudGameProviderBase):
    PLATFORM = PLATFORM
    LABEL = LABEL
    GAME_KEY = GAME_KEY
    GAME_NAME = GAME_NAME

    BASE_URL = BASE_URL
    WEB_LOGIN_URL = WEB_LOGIN_URL
    WALLET_URL = WALLET_URL
    NOTIFICATIONS_URL = NOTIFICATIONS_URL
    ACK_NOTIFICATION_URL = ACK_NOTIFICATION_URL

    APP_ID = APP_ID
    CHANNEL_ID = CHANNEL_ID
    GAME_BIZ = GAME_BIZ
    APP_SIGN_KEY = APP_SIGN_KEY
    AUTH_EXPIRED = AUTH_EXPIRED
    RISK_CODES = RISK_CODES

    ORIGIN = "https://sr.mihoyo.com"
    REFERER = "https://sr.mihoyo.com/cloud/"
    WEB_CLIENT_TYPE = WEB_CLIENT_TYPE
    WEB_MDK_VERSION = WEB_MDK_VERSION
    WEB_EXTRA_HEADERS = {"x-rpc-app_id": str(APP_ID)}
    TOKEN_FIELDS = ("MiyousheToken",)

    def _api_headers(self, credential: str, raw: str) -> dict[str, str]:
        device_id = "38d7fa104e5d7"
        if "cookie_token" in raw or "stoken" in raw or "ltuid" in raw or "account_id" in raw:
            cookies = parse_cookie(raw)
            device_id = cookies.get("_MHYUUID") or device_id
        return {
            "Accept": "application/json, text/plain, */*",
            "Origin": self.ORIGIN,
            "Referer": self.REFERER,
            "User-Agent": self.USER_AGENT,
            "x-rpc-combo_token": credential,
            "x-rpc-app_id": str(self.APP_ID),
            "x-rpc-client_type": "16",
            "x-rpc-app_version": APP_VERSION,
            "x-rpc-cg_game_biz": self.GAME_BIZ,
            "x-rpc-op_biz": "clgm_hkrpg-cn",
            "x-rpc-cg_game_id": "9000096",
            "x-rpc-channel": "mihoyo",
            "x-rpc-vendor_id": "2",
            "x-rpc-language": "zh-cn",
            "x-rpc-device_id": device_id,
            "x-rpc-device_name": "Chrome",
            "x-rpc-device_model": "Chrome%20140.0.0.0",
            "x-rpc-sys_version": "Windows 10 64-bit",
        }