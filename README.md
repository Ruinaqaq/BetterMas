<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"更好的MAS","en-US":"Better MAS","ja-JP":"Better MAS"},"description_i18n":{"zh-CN":"● Windows自动登录\n● 启动分辨率固定\n● 输入法固定\n● 日志汇总\n● 活动日历","en-US":"● Windows Auto Sign-in\n● Startup Resolution Lock\n● Input Method Lock\n● Log Summary\n● Activity Calendar","ja-JP":"● Windows 自動サインイン\n● 起動解像度固定\n● 入力方式固定\n● ログ集計\n● イベントカレンダー"},"tags_i18n":{"zh-CN":["工具","自动登录","MAS","日志汇总","活动日历"],"en-US":["Tools","AutoLogin","MAS","Log Summary","Activity Calendar"],"ja-JP":["ツール","自動サインイン","MAS","ログ集計","イベントカレンダー"]}} -->

<div align="center">

<img src="https://raw.githubusercontent.com/Ruinaqaq/BetterMas/main/src/bettermas/auto_mas_icon.png" width="256" height="256" alt="BetterMas 图标">

# 更好的MAS · BetterMas

**AUTO-MAS 插件 · Windows 自动登录 / 启动分辨率固定 / 输入法固定 / 日志汇总 / 活动日历**

[![Platform](https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-1677ff?style=flat-square)](#安装与启用)
[![Plugin API](https://img.shields.io/badge/AUTO--MAS-plugin%20API%20v6-52c41a?style=flat-square)](#安装与启用)
[![Python](https://img.shields.io/badge/python-3.12-3776ab?style=flat-square&logo=python&logoColor=white)](#开发与构建)
[![License](https://img.shields.io/badge/license-MIT-8c8c8c?style=flat-square)](LICENSE)
[![PyPI](https://img.shields.io/badge/PyPI-AutoMas--BetterMas-006cff?style=flat-square&logo=pypi&logoColor=white)](https://pypi.org/project/AutoMas-BetterMas/)

[功能特性](#功能特性) · [安装与启用](#安装与启用) · [插件设置](#插件设置) · [安全设计](#安全设计) · [开发与构建](#开发与构建)

</div>

---

**更好的MAS** 是 [AUTO-MAS](https://github.com/AUTO-MAS/AUTO-MAS) 的第三方插件（插件 ID / 导入包：`bettermas`，PyPI 项目：`AutoMas-BetterMas`）。它把任务前后的环境保障与日志汇总放到插件中心统一配置，不修改 AUTO-MAS 宿主源码或宿主配置。

| 模块 | 解决问题 |
| --- | --- |
| 🪟 **Windows 自动登录** | 经 UAC 提权写入 Winlogon 与 LSA 机密，重启或注销后自动登录 Windows |
| 🖥️ **启动分辨率固定** | 任务开始时按「脚本 → 游戏进程」规则固定游戏分辨率，任务结束后还原 |
| ⌨️ **输入法固定** | 任务运行期间锁定英语（美国）键盘，结束或异常时还原任务开始前的输入法 |
| 📋 **日志汇总（收尾汇总）** | 读取 BetterGI、三月七小助手、MAA 等软件日志，按游戏汇总材料与掉落并生成汇总图，可随通知附送 |
| 📅 **活动日历** | 自动同步各游戏活动的开始 / 结束时间，聚合为一份「时效台账 + 未来 7 天时间线」的日历视图（由「时效预警中心」的活动同步能力拆分而来） |

界面支持 **简体中文 / English / 日本語**，设置页为原生 Vue 面板。

---

## 功能特性

- **五卡片统一配置**：自动登录、启动分辨率固定、输入法固定、日志汇总、活动日历集中在「插件中心 → 已安装 → 插件设置」。
- **可折叠卡片**：点击卡片头部空白区域或右侧展开箭头即可展开 / 收起；箭头自动切换，展开与收起带平滑高度、透明度过渡。启动分辨率固定 / 输入法固定 / 日志汇总 / 活动日历卡片每次重新进入设置页时均默认收起（无论是否启用），关闭总开关时自动展开便于修改。
- **分层帮助提示**：卡片标题旁的小问号点击打开 Popover（滚动自动收起）；展开页内的小问号悬停或聚焦显示 Tooltip。
- **即时操作反馈**：校验、保存、导入已配置托管、刷新设置统一使用顶部居中气泡弹窗。
- **三语界面**：所有界面文案与帮助说明均提供简体中文、English、日本語。
- **独立工具页**：左侧「工具」页查看自动登录状态，也可打开随包附带的 `BetterMas.exe` 独立设置工具。

---

## 安装与启用

### 从插件市场安装

在 AUTO-MAS「**插件中心 → 市场**」搜索「**更好的MAS**」（或项目名 `AutoMas-BetterMas`）后安装。作为第三方 / 个人插件，它不会显示「官方」徽标。

### 本地源码插件

将仓库的 `src\bettermas` 目录放到 AUTO-MAS 安装目录下的 `plugins\bettermas\`，然后重启 AUTO-MAS 或触发插件重载：

```text
<AUTO-MAS 安装目录>\plugins\bettermas\
├── pyproject.toml
└── src\
    └── bettermas\
        ├── plugin.py / runtime.py / resolution.py / catalog.py / log_summary.py / log_summary_image.py / activity_calendar.py / activity_notify_image.py / item_icons.py / winapi.py
        ├── apply_helper.py
        ├── bin\BetterMas.exe
        ├── auto_mas_icon.png
        ├── i18n\zh-CN.json · en-US.json · ja-JP.json
        └── ui\
            ├── manifest.json
            ├── overview.js / overview.css
            ├── settings.js / settings.css
            └── assets\（游戏图标与活动封面）
```

打开「**插件中心 → 已安装**」应看到「更好的MAS」，带 **本地** 标记并处于「运行中」；点击行右侧 **插件设置** 即可配置。本地源码插件不需要打包 wheel，修改 `plugin.py` 或 `ui/*.js` 后重载插件即可生效。

**环境要求**

- Windows 10 / 11
- Python 3.12（AUTO-MAS 宿主环境）
- AUTO-MAS 插件 API v6，依赖 `auto-mas-core>=5.10.0b1,<6`

---

## 插件设置

设置页顶部显示「更好的MAS」标题与版本角标，右上角提供 **刷新**。页面包含五张卡片：

| 卡片 | 默认状态 | 头部开关 | 展开后的主要内容 |
| --- | --- | --- | --- |
| **Windows自动登录** | 收起 | 打开写入 `AutoAdminLogon=1`；关闭设为 `0` 并删除 LSA 密钥 | 状态条、账户 / 域 / 密码表单、保存并应用与安全提示 |
| **启动分辨率固定** | 收起 | 控制任务期是否启用分辨率护航 | 规则列表、导入已配置托管、任务结束还原开关、保存并应用 |
| **输入法固定** | 收起 | 控制任务期是否固定英文输入法 | 固定英文输入法、任务结束后还原输入法、保存并应用 |
| **日志汇总** | 收起 | 控制是否启用日志汇总 | 材料汇总、日志来源、汇总设置、读取 / 发送汇总图 / 保存 |
| **活动日历** | 收起 | 活动日历总开关（与启动后自动同步独立） | 启动后自动同步、随通知附送、同步游戏选择、活动同步状态、活动日历（周视图 / 展开全部、游戏筛选与活动通知） |

五张卡片共用同一套交互：

- 点击卡片头部空白区域或右侧展开箭头可展开 / 收起；展开箭头支持再次点击收起。
- 卡片标题旁的小问号点击打开 Popover；展开内容里的小问号悬停或聚焦显示 Tooltip。
- 自动登录卡片保留 **保存并应用** 手动提交；启动分辨率固定 / 输入法固定 / 日志汇总 / 活动日历四张卡片修改后约 600ms 自动保存，底部显示「已自动保存」/「正在自动保存…」/ 失败原因，规则不完整时暂不提交并显示行内提示。
- 存在未保存修改时标题右侧都会显示「未保存」标记；自动登录卡片点击左侧其他页面或页头返回会被拦截并弹窗提示，触发提示时对应「保存并应用」按钮变红并左右摇晃；下面四张卡片离开时会先立即自动保存并继续跳转，仅在规则不完整或保存失败时弹窗提示并打开对应卡片。宿主支持 `panel.registerBeforeLeave` 时优先使用宿主离页守卫；旧宿主不支持时由卸载前立即排队保存与 `beforeunload` 离开确认兜底。
- 自动保存不会触发卡片自动收起；每次重新进入设置页四张卡片仍默认收起。

### 🪟 Windows 自动登录

| 字段 / 控件 | 说明 |
| --- | --- |
| **状态条** | 显示当前已启用 / 未启用状态、检测到的当前 Windows 账户，以及「校验」按钮。 |
| **用户名** | Windows 登录用户名；支持 `DOMAIN\user` 写法。 |
| **域名** | 本地账户可留空（使用本机计算机名）；AD 域账户填 NetBIOS 域名；微软账户填 `MicrosoftAccount`。 |
| **密码** | 只写入本机 LSA 机密，不进入插件配置、日志或前端状态；留空表示保持当前密码。更换账户后必须重新输入密码。 |
| **填入当前账户** | 一键读取当前 Windows 登录账户（`DOMAIN\user`），自动填入用户名和域。 |
| **校验** | 位于状态条右侧：密码框有内容时校验输入的用户名、域和密码；密码留空时校验已保存的 LSA 密钥。经 UAC 提权只读调用 `LogonUserW`，不修改任何设置。 |
| **保存并应用** | 写入 Winlogon 与 LSA；关闭自动登录时删除 LSA 密钥并关闭 `AutoAdminLogon`。 |

补充行为：

- 初始值优先读取 Winlogon 的 `DefaultUserName` / `DefaultDomainName`；尚未配置时使用 `GetUserNameExW(NameSamCompatible)` 检测当前登录账户。
- 校验结果与保存结果使用顶部居中的胶囊气泡弹窗：通过为白底「校验通过」，失败为红底并显示具体原因（如密码不正确、账户已被锁定等）。
- 账户表单存在未保存修改时，点击左侧其他页面或页头返回会被拦截并弹窗提示；仅在触发离开提示时「保存并应用」按钮变红并左右摇晃，关闭弹窗后恢复常态（下面三张自动保存卡片会先尝试立即保存再跳转）。
- 检测到旧式明文 `DefaultPassword` 时会提示，重新「保存并应用」即可清理。
- 底部安全提示可通过右侧「×」关闭；之后只有主 / 次版本更新会重新显示，补丁版本不会重新弹出。

### 🖥️ 启动分辨率固定

规则保存在插件自己的 `bettermas.yaml` 的 `Resolution` 分组，不涉及密码或 LSA。每条规则由「脚本 → 游戏进程 = 分辨率 + 模式」组成：

```text
BetterGI -> YuanShen.exe = 1920x1080 窗口
MAA -> MuMuPlayer.exe = 1280x720 无边框
* = 1600x900 窗口
```

**规则编辑**

- **脚本**：下拉选择，不允许手动输入。选项包含 `* · 任意脚本`、已配置托管与内置预设脚本，匹配时不区分大小写；通配规则不会遮蔽带具体脚本名的专属规则。
- **游戏进程**：下拉选择，不允许手动输入。选项包含运行中进程、预设进程、已配置托管进程以及已有规则里的自定义进程（以「（当前）」保留）；可保持为空以读取托管配置里的进程名。
- **分辨率**：固定选项为 `1280×720`、`1600×900`、`1920×1080`、`2560×1440`、`3840×2160`，推荐项显示「（推荐）」；旧配置里的自定义分辨率以「（当前）」保留。推荐值随脚本 / 进程自动切换：原神、崩铁、绝区零、鸣潮、异环等 PC 端推荐 `1920×1080`；明日方舟、终末地、蔚蓝档案、M9A、星塔旅人等推荐 `1280×720`。
- **模式**：`窗口`、`无边框`、`全屏`。
- **规则列表**：所有规则共用同一块灰底区域，行间用细分隔线区分；新增 / 删除规则带平滑展开收起动画；删除前会弹出确认提示。
- **导入已配置托管**：读取 AUTO-MAS 中已有托管自动填入脚本名和游戏进程；托管绑定模拟器时按模拟器配置推断窗口进程（支持 MuMu、雷电、蓝叠、夜神、逍遥等常见模拟器）。保存后无法解析的规则会在列表下方以警告列出。
- 选择脚本或进程后会自动带出推荐分辨率；停止编辑约 600ms 后自动写入配置，规则不完整时暂不保存并在底部显示行内提示。

**生效方式**

- 宿主直接启动客户端游戏（`AutoProxyTask`）时，为游戏进程追加 `-screen-width` / `-screen-height` / `-screen-fullscreen`（无边框额外追加 `-popupwindow`），并剔除旧的分辨率参数。
- 游戏由脚本自己拉起、插件适配器脚本（`UserExpander`）或宿主发现游戏已在运行而跳过启动时，按进程名找到游戏主窗口并把客户区校正到规则尺寸，不触碰脚本窗口。窗口稳定存在 3 秒后才开始尝试和计失败，连续失败最多 8 次，按指数退避（封顶 20 秒）后停止重试并记录警告；目标窗口消失后会重置连续失败计数。
- 模拟器适配器（MAA / M9A / MSS 等）托管模拟器时，会从绑定的模拟器配置、管理器路径、控制器类型推断模拟器窗口进程；规则写入候选别名之一时，窗口校正会尝试同家族候选进程，并把实际命中的进程校正为规则目标。规则指定了游戏进程但仍无法识别或匹配时，会在事件时间线写明原因。

**任务结束还原**

- 还原游戏窗口尺寸，并按 Unity 的 `Screenmanager Resolution *` 注册表快照恢复运行前分辨率及 `Screenmanager *` 整组记录。
- 游戏尚未退出时先写入 journal，等进程退出后还原；宿主崩溃后下次启用插件会按 journal 补做恢复。
- 「任务结束后恢复运行前分辨率」可单独关闭；关闭后只固定本次启动、不做还原。

### ⌨️ 输入法固定

配置保存在 `bettermas.yaml` 的 `InputMethod` 分组。

- **任务期间固定英文输入法**：任务开始向所有窗口广播切换到英语（美国）键盘布局，任务运行期间持续纠正偏离英文的前台窗口；系统未安装英语（美国）布局时在任务日志里提示，不中断任务。
- **任务结束后还原输入法**：任务结束（含取消 / 异常）时把任务开始前前台窗口的键盘布局还原；还原失败会保留 `pendingInput` 记录，下次启用插件时重试，并在展开页显示上次任务开始前的输入法语言与 HKL。
- 卡片头部总开关对应 `InputMethod.Enabled`，与展开页内的「任务期间固定英文输入法」`InputMethod.LockEnglish` 相互独立：关闭总开关不会改动英文锁定开关，任务期实际生效需两者同时开启。旧配置没有 `Enabled` 时按 `LockEnglish` 自动迁移。
- 展开页实时显示当前挂接状态；修改 `InputMethod.Enabled`、`InputMethod.LockEnglish` 与 `InputMethod.RestoreAfterTask` 后自动保存。

### 📋 日志汇总

参考「收尾汇总」思路：读取各个软件的日志，把日志里的收尾汇总通知与材料记录提取出来，按材料累计收集。配置保存在 `bettermas.yaml` 的 `LogSummary` 分组。

- **日志来源**：优先读取 AUTO-MAS 已配置托管的真实配置字段：通用托管读取 `Script.LogPath` / `Script.LogPathFormat` / `Info.RootPath`，MaaEnd 读取 `Info.Path`（`debug/maa.log`），HSR 读取 `Info.M7APath` / `Info.SRAPath`（`userdata/logs` 与旧版 `logs`），BAAH 读取 `Script.BAAHPath.parent`（`DATA/LOGS`），MaaFW / M9A / MSS 解析宿主内嵌托管视图 `data/mfw/<script_id 前 12 位>/`：MaaFW 读取 `debug/maafw.log`，MSS 读取 `debug/custom` 与 `debug`，M9A 只优先读取业务日志目录 `debug/custom/*.log`（不重复扫描框架原生日志 `debug/maafw.log`，避免奖励重复计入）；未配置或没有发现有效日志文件时自动发现常见安装目录与运行中进程路径中的 BetterGI、三月七小助手、MAA、M9A 等软件日志。
- **材料汇总**：内置解析 BetterGI「通知发送成功：日期:…，狗粮经验…，摩拉…」「一条龙结束汇总」「汇总通知」以及 `交互或拾取："名称"` 的怪物掉落 / 采集物 / 食材记录（按天聚合，数量按日志中的拾取次数统计；自动忽略「精英 / 小怪 / 调查 / 拾取」等非物品交互标记和圣遗物套装名），还支持三月七小助手步骤记录、MAA「掉落统计」里的 `(+N)` 增量、MaaEnd「获得以下物品」块、M9A「掉落统计 / 材料掉落总结」（有总结时只用总结避免重复计数）、BAAH 进出游戏 OCR 资源差值（信用点 / 青辉石）；MSS / AALC / MaaFGO 的 `0.log` 仅含任务运行信息时不会产生虚假材料，通用规则兜底提取「获得 / 获取 / 奖励 … ×数量」类记录（兑换码不属于采集范围，自动忽略）。材料汇总按游戏分组展示，不同游戏的材料不会混在一起，每组标题显示该游戏的材料种数与总数量；材料汇总按「读取最近几天」的日期范围过滤（旧记录保留在存储里，切换天数后汇总数值随之变化），每张材料卡片带物品图标（原神沿用内置名称 → 图标 ID 映射，首次读取时优先从 Snap.Hutao 静态资源站下载原图，缺失时回退 Enka.Network；其他游戏通过 B 站 BWIKI 各游戏分站（原神 / 星穹铁道 / 明日方舟 / 重返未来：1999 / 绝区零 / 鸣潮 / 终末地等）按中文物品名解析页面图标原图，原图与缩略图缓存到 `<宿主 data>/bettermas/icons`，拿不到图标时显示首字占位）。
- **累计去重**：解析结果按「文件完整路径 + 内容签名」去重后保存到 `<宿主 data>/bettermas/log_summary.json`，重复读取不会重复计数，不同目录下的同名日志（如 `run1/0.log` 与 `run2/0.log`）也会分别统计；日志追加或新增当日日志时自动增量更新；解析规则升级（`parserVersion`）时会使旧文件缓存失效并重新解析，记录去重键格式变化时同步重建旧记录。
- **自动读取**：默认开启「任务结束后自动读取日志」，每次任务收尾时在后台线程扫描最近 `Days` 天（默认 7 天，可选 1 / 3 / 7 / 14 / 30 天）的日志并累计新材料。日志汇总总开关默认启用；如果升级后不需要自动扫描，可在日志汇总卡片标题右侧关闭总开关。
- **随通知附送**：开启后，任务结束自动读取日志时按游戏（原神 / 崩坏：星穹铁道 / 明日方舟等）各生成一张完整的材料汇总长图（顶部信息栏 + 完整图标材料网格，不再截断材料种数），通过 AUTO-MAS 已配置的通知渠道发送；通知正文只保留一句“最近 N 天共收集 X 种材料”的文字提示，并与汇总图聚合在同一条通知内容中（不再发送重复的文字材料清单），多个游戏会生成多张图片、分别发送。也可随时点击 **发送汇总图** 手动触发（使用当前选择的读取天数）。生成的图片保存在 `<宿主 data>/bettermas/summary_images/`。
- 卡片内展示状态条、按游戏分组的材料汇总卡片、日志来源（已配置托管 / 自动发现，文件数与记录数），材料汇总面板下方紧邻 **读取日志**、**发送汇总图**、**清空收集** 操作；总开关与汇总设置修改后自动保存。

### 📅 活动日历

从「时效预警中心」插件拆分出来的活动同步能力：自动同步各游戏活动的开始 / 结束时间，并把时效台账与未来 7 天时间线聚合为一份「活动日历」日期轴视图。配置保存在 `bettermas.yaml` 的 `ActivityCalendar` 分组，活动数据保存在 `<宿主 data>/bettermas/activity_calendar.json`。

- **活动日历总开关**（`ActivityCalendar.Enabled`，默认关闭）：控制活动日历功能与随通知附送是否启用；与「启动后自动同步」相互独立，关闭总开关不会改动自动同步设置。
- **启动后自动同步**（`ActivityCalendar.AutoSync`，默认开启）：使用活动日历功能时，在 AUTO-MAS / 插件启动后自动同步一次（启动时需已开启该开关并选择了游戏；首次巡检后运行期再修改开关或游戏选择不会触发同步，修改配置后不会自动拉取）。距上次**成功**同步不足 30 分钟且已覆盖当前所选游戏时复用缓存；失败同步、新增未同步的游戏或超过 30 分钟后，下次启动会重新同步。手动点 **立即同步** 可随时触发（不受缓存限制）。
- **随通知附送**（`ActivityCalendar.AttachToNotification`，默认关闭，受总开关约束）：任务结束时附带未来 7 天内即将结束 / 即将开始活动的图片提醒（多个游戏合并为一张图，每条带活动封面；通知采用短文字提示与图片聚合在同一条通知内容中，图片生成失败时回退文字通知）；也可在设置页点 **发送活动通知** 手动发送当前所选游戏的提醒图。
- **同步活动的游戏**（`ActivityCalendar.Games`，英文逗号分隔的游戏标识，如 `ys,sr`）：支持原神、崩坏：星穹铁道、绝区零、鸣潮、明日方舟、终末地、异环、星塔旅人、蔚蓝档案、无限暖暖、重返未来 1999、碧蓝航线 12 款游戏的活动源与游戏图标；选择区默认收起为已选摘要，点 **选择游戏** 展开全宽卡片网格。取消选择的游戏不会显示在活动日历里，也不会保留其旧活动。
- **活动同步间隔**（`ActivityCalendar.IntervalHours`）：旧版配置字段，仅为兼容保留，不再参与自动同步调度。
- **活动同步状态**：显示最近一次同步的时间、成功 / 异常状态与明细（如新增、更新、移除数量，部分游戏失败时列出原因）；手动同步前会先自动保存当前游戏选择等配置，从未同步过时提示先同步。
- **活动日历（时间线 + 时效台账合一）**：参考任务调度时间轴的卡片布局，跟随系统主题的容器底色与次级边框，自动铺满面板宽度（不出现横向滚动条）。默认只展示今天起未来 7 天的信息（日期标尺显示完整 7 天日期），底部提供 **展开完整活动 / 收起为一周** 切换：展开后时间轴延伸到全部活动的结束日，并同时列出今天之前的历史活动与全部未来活动。顶部工具栏显示月份范围与状态图例，其下为按游戏切换标签（全部 / 各游戏，带官方游戏图标与活动数量），可只看某个游戏的活动、节点与统计；下方是未来 7 天节点条（节点活动名旁同样带游戏图标）。主体为「左侧活动标签列 + 右侧日期轴」：左侧圆角方形游戏图标 + 活动标题 + 游戏 / 起止日期，标签右侧显示距开始 / 距结束天数胶囊——未开始为蓝色、进行中为常规色、开放时间已过半为橙色、剩余不超过 3 天为红色、已结束为灰色；右侧日期轴按起止日期绘制纯色活动色条——进行中为系统主色蓝色实心条、即将结束为橙红色实心条、未开始为蓝色虚线浅色条；今天用蓝色竖线贯穿时间轴，日期标尺上的圆点标出未来 7 天开始 / 结束节点，底部为灰色提示条。一周视图从今天开始，今天之前已经开始的活动在标签与色条中统一从今天起截断显示，超出当前窗口的色条以直角截断。
- **未来 7 天节点**：今天起 7 天内活动的开始 / 结束节点同时标在日期标尺（带彩点）和日历上方的节点条里（日期、时刻、开始 / 结束、活动名），与活动色条共处同一张日历卡片。活动封面在同步时缓存到 `<宿主 data>/bettermas/activity_covers`，部分常驻 / 缺图活动使用随插件打包的活动图补齐。
- 同步失败的游戏会保留上一次成功的数据；活动结束超过 24 小时且不再出现在活动源里时自动从日历移除。总开关、自动同步、随通知附送与游戏选择修改后自动保存，但自动保存本身不会触发活动同步；同步进行中会暂时禁用活动日历开关与游戏选择，避免中途修改配置导致返回视图与本次同步结果不一致。

### 🤝 与其他护航插件共存

- 如果另一个插件（例如「前置环境层」）已接管任务入口，本插件会拒绝重复挂接并在卡片内显示冲突提示，避免双重锁输入法 / 双重追加启动参数。
- 完全未挂接且发生冲突时，下次启用仍会按 journal 恢复上次异常留下的分辨率记录，但会跳过输入法恢复并保留 `pendingInput`，避免把接管插件正锁定的英文切走；若本插件先挂接，对方同类护航会自动让位。

---

## 安全设计

- 插件后端**不接收、不保存、不记录明文密码**到插件配置、日志或前端状态。
- 密码只在设置页输入，经临时 JSON 文件交给提权助手，完成后立即删除临时目录；密码不会出现在命令行中。
- 插件后端保持普通权限；需要管理员权限的操作交给 Windows UAC 提权助手。
- 设置页不显示密码密钥内容，只通过「校验」按钮间接验证已保存的密钥是否可用。
- 停用自动登录时会删除 LSA 密钥，并关闭 `AutoAdminLogon`。
- 分辨率规则只作用于游戏进程，不修改脚本窗口和系统缩放设置。

---

## 实现说明

插件通过可逆的进程内包装挂接宿主入口，不修改宿主源码、不写宿主配置：

| 挂接入口 | 作用 |
| --- | --- |
| `app.task.lifecycle.TaskBase.run` | 任务级会话计数、输入法守护与结束恢复 |
| `app.task.script_expander.ScriptExpander._run_task` | 脚本级分辨率规则解析与启动前准备 |
| `app.task.general.AutoProxy.AutoProxyTask.main_task` | 账号级通行证与启动参数注入 |
| `app.task.user_expander.UserExpander.main_task` | 插件适配器脚本的分辨率护航 |

自动登录设置仍经 UAC 提权 `apply_helper.py` 写入；任务期护航在插件进程内完成，配置只写入插件自己的 `bettermas.yaml`。

---

## 开发与构建

<details>
<summary><strong>🛠️ 本地构建与发布前检查</strong></summary>

需要 Python 3.12 和 `uv`（或 `build`）：

```powershell
uv build --python <Python 3.12 可执行文件>
```

也可以使用仓库自带的 `build.ps1`（默认使用本机 AUTO-MAS 的 Python 与 uv，可按实际安装路径调整）。构建后检查 `dist\automas_bettermas-<版本>-py3-none-any.whl` 包含：

- `bettermas/ui/manifest.json`、`overview.js`、`overview.css`、`settings.js`、`settings.css`
- `bettermas/apply_helper.py`、`runtime.py`、`resolution.py`、`catalog.py`、`winapi.py`
- `bettermas/i18n/zh-CN.json`、`en-US.json`、`ja-JP.json`
- `bettermas/bin/BetterMas.exe`、`auto_mas_icon.png`
- 元数据 `Keywords` 含 `auto-mas-plugin` 和 `auto-mas-id:bettermas`

发布前检查：

- `PLUGIN_API_VERSION = "6"`，且 `PLUGIN` 继承 `BasePlugin`。
- `ui/manifest.json` 同时提供 `overview` 与 `settings` 页面，`panelApi` 为 `2`，`bindings` 同时绑定工具页与设置页。
- `config_class` 包含 `Status`、`Resolution`、`InputMethod`、`LogSummary`、`ActivityCalendar` 分组。
- 样式全部包在 `@scope (.mas-plugin-root[data-plugin-id='bettermas'])` 内，没有 `:root`、`body`、`*` 或裸元素选择器。
- 三个语言文件 key 一致，界面没有裸露的 i18n key。
- `CHANGELOG.md` 使用 `## [版本] - 日期` 格式；版本号只在发布时修改。
- 在 Windows 10/11 实测：插件中心出现「插件设置」，保存自动登录会弹 UAC 且密码只写入 LSA；任务期护航可以正常挂接 / 还原。

</details>

<details>
<summary><strong>🚀 发布到 PyPI（第三方 / 个人插件）</strong></summary>

1. 确认 `pyproject.toml` 的 `name`、`version`、`authors`、`[project.urls]` 无误，并把 `version` 改为新版本号，同步更新 `CHANGELOG.md`。
2. 提交并推送到 `main`。
3. 打同名标签并推送（版本 `0.4.4` 对应 `v0.4.4`）：

   ```powershell
   git tag v0.4.4
   git push origin v0.4.4
   ```

4. GitHub Actions 工作流 `.github/workflows/publish.yml`（「构建并发布 PyPI 包」）会自动校验标签与版本号一致、构建并检查发行包，再通过 PyPI Trusted Publishing 发布到 PyPI，无需在本机保存或填写 PyPI API token；成功后仓库主页右侧「部署」会出现 `pypi` 记录。
5. 在 AUTO-MAS「插件中心 → 市场」点「刷新目录」；如果新版本刚发布尚未被数据站收录，可临时设置环境变量后重启后端从 PyPI 补录：

   ```powershell
   $env:AUTO_MAS_PLUGIN_EXTRA_PACKAGES = 'AutoMas-BetterMas'
   ```

</details>

---

## 许可

插件代码使用 MIT License。`BetterMas.exe` 为同一作者的实现，随插件一起分发；AUTO-MAS 宿主本身使用 AGPL-3.0-or-later，插件通过 `auto-mas-core` 与其交互。

<div align="center">

如果这个插件帮到了你，欢迎给仓库点一个 ⭐

</div>