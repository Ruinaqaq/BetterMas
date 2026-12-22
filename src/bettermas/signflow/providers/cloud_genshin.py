"""云原神签到 Provider：确认云原神签到通知并统计新增免费时长。

支持直接填写云原神 combo token（``ai=..;ci=..;oi=..;ct=..;si=..;bi=..``），
也兼容粘贴米游社 Cookie 后在本地换取当轮 combo token。协议参考社区公开实现，
独立实现于 BetterMas（MIT）。
"""

from __future__ import annotations

from ._cloud_game import CloudGameProviderBase, build_combo_token

PLATFORM = "cloud_genshin"
LABEL = "云原神"
GAME_KEY = "genshin"
GAME_NAME = "原神·云游戏"

BASE_URL = "https://api-cloudgame.mihoyo.com/hk4e_cg_cn"
WEB_LOGIN_URL = "https://hk4e-sdk.mihoyo.com/hk4e_cn/combo/granter/login/webLogin"
WALLET_URL = f"{BASE_URL}/wallet/wallet/get"
NOTIFICATIONS_URL = (
    f"{BASE_URL}/gamer/api/listNotifications"
    "?status=NotificationStatusUnread&type=NotificationTypePopup&is_sort=true"
)
ACK_NOTIFICATION_URL = f"{BASE_URL}/gamer/api/ackNotification"
APP_ID = 4
CHANNEL_ID = 1
GAME_BIZ = "hk4e_cn"
APP_SIGN_KEY = b"d0d3a7342df2026a70f650b907800111"
AUTH_EXPIRED = frozenset({"-100", "10001"})


def _build_combo_token(combo_token: str, open_id: str) -> str:
    return build_combo_token(
        app_id=APP_ID,
        channel_id=CHANNEL_ID,
        combo_token=combo_token,
        open_id=open_id,
        app_sign_key=APP_SIGN_KEY,
        game_biz=GAME_BIZ,
    )


class CloudGenshinProvider(CloudGameProviderBase):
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

    ORIGIN = "https://ys.mihoyo.com"
    REFERER = "https://ys.mihoyo.com/"
    WEB_CLIENT_TYPE = "22"
    WEB_MDK_VERSION = "2.24.0"
    TOKEN_FIELDS = ("CloudGenshinToken", "MiyousheToken")