"""更好的MAS：导出自动登录插件的宿主加载入口与协议版本。"""

from auto_mas_core import PLUGIN_API_VERSION

from .plugin import AutologonToolPlugin as PLUGIN

__all__ = ["PLUGIN", "PLUGIN_API_VERSION"]