<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"更好的MAS","en-US":"Better MAS","ja-JP":"Better MAS"},"description_i18n":{"zh-CN":"● Windows自动登录\n● 启动分辨率固定\n● 输入法固定","en-US":"● Windows Auto Sign-in\n● Startup Resolution Lock\n● Input Method Lock","ja-JP":"● Windows 自動サインイン\n● 起動解像度固定\n● 入力方式固定"},"tags_i18n":{"zh-CN":["工具","自动登录","MAS"],"en-US":["Tools","AutoLogin","MAS"],"ja-JP":["ツール","自動サインイン","MAS"]}} -->

# 更好的MAS（BetterMas）

更好的MAS 是 **AUTO-MAS** 的第三方插件（插件 ID 与导入包均为 `bettermas`，PyPI 项目名 `AutoMas-BetterMas`）。它在插件中心统一提供三类能力：

- **Windows 自动登录**：在插件设置里维护账户，经 UAC 提权写入 Winlogon 与 LSA，重启或注销后自动登录 Windows。
- **启动分辨率固定**：任务开始时按「脚本 → 游戏进程」规则固定游戏分辨率，任务结束后恢复运行前的窗口尺寸与 Unity 分辨率记录。
- **输入法固定**：任务运行期间把输入法固定在英语（美国）键盘，任务结束（含取消、异常）后还原任务开始前的输入法。

界面支持简体中文、English、日本語，设置页为原生 Vue 面板，不修改 AUTO-MAS 宿主源码或宿主配置。

## 功能一览

- **插件中心 → 已安装 → 插件设置**：三张卡片统一配置自动登录、启动分辨率固定与输入法固定。
- **可折叠卡片**：点击卡片头部空白区域或右侧展开箭头即可展开 / 收起，箭头在右箭头与下箭头之间切换，展开 / 收起带平滑高度与透明度过渡动画；开关、问号、按钮等交互元素不会误触发折叠。
- **分层帮助提示**：卡片标题旁的小问号点击打开 Popover 说明（滚动时自动收起，避免漂移）；展开页内的小问号悬停或聚焦显示轻量 Tooltip。
- **三语界面**：简体中文、English、日本語。
- **独立工具页**：左侧「工具」页查看自动登录状态，或打开随包附带的 `BetterMas.exe` 独立设置工具。

## 安装与启用

### 从插件市场安装

在 AUTO-MAS「插件中心 → 市场」搜索「更好的MAS」（或项目名 `AutoMas-BetterMas`）后安装。作为第三方 / 个人插件，它不会显示「官方」徽标。

### 本地源码插件

把仓库的 `src\bettermas` 目录放到 AUTO-MAS 安装目录下的 `plugins\bettermas\`，重启 AUTO-MAS 或触发插件重载：

```text
<AUTO-MAS 安装目录>\plugins\bettermas\
├── pyproject.toml
└── src\
    └── bettermas\
        ├── __init__.py
        ├── plugin.py
        ├── runtime.py
        ├── resolution.py
        ├── catalog.py
        ├── winapi.py
        ├── apply_helper.py
        ├── auto_mas_icon.png
        ├── bin\BetterMas.exe
        ├── i18n\*.json
        └── ui\
            ├── manifest.json
            ├── overview.js / overview.css
            └── settings.js / settings.css
```

打开「插件中心 → 已安装」应看到「更好的MAS」，带 **本地** 标记并处于「运行中」；点击行右侧 **插件设置** 即可配置。本地源码插件不需要打包 wheel，修改 `plugin.py` 或 `ui/*.js` 后重载插件即可生效。

环境要求：Windows 10/11，Python 3.12（宿主环境），插件 API v6，依赖 `auto-mas-core>=5.10.0b1,<6`。

## 插件设置页

设置页顶部只显示「更好的MAS」标题，版本号作为胶囊角标贴在标题右下角，右上角提供 **刷新**。页面包含三张卡片：

| 卡片 | 默认状态 | 右侧开关 | 展开后的主要内容 |
| --- | --- | --- | --- |
| Windows自动登录 | 收起 | 打开写入 `AutoAdminLogon=1`；关闭设为 `0` 并删除 LSA 密钥 | 状态条、账户 / 域 / 密码表单、底部保存栏与安全提示 |
| 启动分辨率固定 | 展开 | 控制任务期是否启用分辨率护航 | 规则列表、导入已配置托管、任务结束还原开关、保存并应用 |
| 输入法固定 | 展开 | 控制任务期是否固定英文输入法 | 固定英文输入法与结束后还原两个开关、保存并应用 |

三张卡片共用同一套交互：

- 点击卡片头部空白区域或右侧展开箭头可展开 / 收起；展开箭头支持再次点击收起，展开 / 收起带高度与透明度过渡动画。
- 卡片标题旁的小问号点击打开 Popover；展开内容里的小问号悬停 / 聚焦显示 Tooltip。
- 卡片右上角的开关只修改当前草稿状态，需要展开后点击 **保存并应用** 才会写入。
- 自动登录卡片存在未保存修改时会显示「未保存」标记。

### Windows 自动登录

| 字段 / 控件 | 说明 |
| --- | --- |
| 状态条 | 显示当前已启用 / 未启用状态、检测到的当前 Windows 账户，以及「校验」按钮。 |
| 用户名 | Windows 登录用户名；支持 `DOMAIN\user` 写法。 |
| 域名 | 本地账户可留空（使用本机计算机名）；AD 域账户填 NetBIOS 域名；微软账户填 `MicrosoftAccount`。 |
| 密码 | 只写入本机 LSA 机密，不进入插件配置、日志或前端状态；留空表示保持当前密码。更换账户后必须重新输入密码。 |
| 填入当前账户 | 一键读取当前 Windows 登录账户（`DOMAIN\user`），自动填入用户名和域。 |
| 校验 | 位于状态条右侧：密码框有内容时校验输入的用户名、域和密码；密码留空时校验当前已保存的 LSA 密钥。经 UAC 提权只读调用 `LogonUserW`，不修改任何设置。 |
| 保存并应用 | 写入 Winlogon 与 LSA；关闭自动登录时删除 LSA 密钥并关闭 `AutoAdminLogon`。 |

补充行为：

- 初始值优先读取 Winlogon 的 `DefaultUserName` / `DefaultDomainName`；尚未配置时使用 `GetUserNameExW(NameSamCompatible)` 检测当前登录账户。
- 校验结果与保存结果使用页面顶部居中的胶囊弹窗：通过为白底「校验通过」，失败为红底并显示具体原因（如密码不正确、账户已被锁定等）；停留时间一致。
- 账户表单存在未保存修改时，点击左侧其他页面或页头返回会被拦截并弹窗提示；仅在触发离开提示时「保存并应用」按钮变红并左右摇晃，关闭弹窗后恢复常态。
- 检测到旧式明文 `DefaultPassword` 时会提示，重新「保存并应用」即可清理。
- 底部安全提示可以通过右侧「×」关闭；之后只有主 / 次版本更新会重新显示，补丁版本不会重新弹出。

### 启动分辨率固定

规则保存在插件自己的 `bettermas.yaml` 的 `Resolution` 分组，不涉及密码或 LSA。每条规则由「脚本 → 游戏进程 = 分辨率 + 模式」组成，例如：

```text
BetterGI -> YuanShen.exe = 1920x1080 窗口
MAA -> MuMuPlayer.exe = 1280x720 无边框
* = 1600x900 窗口
```

**规则编辑**

- **脚本**：匹配托管名或脚本 exe，不区分大小写；`*` 表示任意脚本。通配规则不会遮蔽带具体脚本名的专属规则。
- **游戏进程**：匹配游戏 exe / 进程名 / 路径，可留空以读取托管配置里的进程名；从下拉选择脚本或进程时会自动带出对应进程与推荐分辨率。
- **分辨率**：固定选项为 `1280×720`、`1600×900`、`1920×1080`、`2560×1440`、`3840×2160`，推荐项显示「（推荐）」；旧配置里的自定义分辨率以「（当前）」保留。按脚本 / 游戏自动推荐：原神、崩铁、绝区零、鸣潮、异环等 PC 端推荐 1920×1080；明日方舟、终末地、蔚蓝档案、M9A、星塔旅人等推荐 1280×720。
- **模式**：`窗口`、`无边框`、`全屏`。
- **导入已配置托管**：读取 AUTO-MAS 中已有托管，自动填入脚本名和游戏进程；托管绑定模拟器时按模拟器配置推断窗口进程（支持 MuMu、雷电、蓝叠、夜神、逍遥等常见模拟器）。
- 删除规则前会弹出确认提示，避免误点；保存后无法解析的规则会在规则列表下方以警告列出。

**生效方式**

- 宿主直接启动客户端游戏（通用脚本自动代理 `AutoProxyTask`）时，为游戏进程追加 `-screen-width` / `-screen-height` / `-screen-fullscreen`（无边框额外追加 `-popupwindow`），并剔除旧的分辨率参数。
- 游戏由脚本自己拉起、插件适配器脚本（`UserExpander`）或宿主发现游戏已在运行而跳过启动时，按进程名找到游戏主窗口并把客户区校正到规则尺寸，不触碰脚本窗口。窗口稳定存在 3 秒后才开始尝试和计失败，连续失败最多 8 次，按指数退避（封顶 20 秒）后停止重试并记录警告；目标窗口消失后会重置连续失败计数。
- 模拟器适配器（MAA / M9A / MSS 等）托管模拟器时，会从绑定的模拟器配置、管理器路径、控制器类型推断模拟器窗口进程；规则写入候选别名之一时，窗口校正会尝试同家族候选进程，并将实际命中的进程校正为规则目标。规则指定了游戏进程但仍无法识别或匹配时，会在事件时间线写明原因。

**任务结束还原**

- 还原游戏窗口尺寸，并按 Unity 的 `Screenmanager Resolution *` 注册表快照恢复运行前分辨率及 `Screenmanager *` 整组记录。
- 游戏尚未退出时先写入 journal，等进程退出后还原；宿主崩溃后下次启用插件会按 journal 补做恢复。
- 「任务结束后恢复运行前分辨率」可单独关闭；关闭后只固定本次启动、不做还原。

**保存并应用**：写入 `Resolution.FixedLaunch`、`Resolution.GameResolutions`、`Resolution.RestoreAfterTask`，并显示保存结果弹窗。

### 输入法固定

配置保存在 `bettermas.yaml` 的 `InputMethod` 分组。

- **任务期间固定英文输入法**：任务开始向所有窗口广播切换到英语（美国）键盘布局，任务运行期间持续纠正偏离英文的前台窗口；系统未安装英语（美国）布局时在任务日志里提示，不中断任务。
- **任务结束后还原输入法**：任务结束（含取消 / 异常）时把任务开始前前台窗口的键盘布局还原；还原失败会保留 `pendingInput` 记录，下次启用插件时重试，并在展开页显示上次任务开始前的输入法语言与 HKL。
- 展开页实时显示当前挂接状态；**保存并应用** 保存 `InputMethod.FixEnglish` 与 `InputMethod.RestoreAfterTask`。

**与其他护航插件共存**

- 如果另一个插件（例如「前置环境层」）已接管任务入口，本插件会拒绝重复挂接并在卡片内显示冲突提示，避免双重锁输入法 / 双重追加启动参数。
- 完全未挂接且发生冲突时，下次启用仍会按 journal 恢复上次异常留下的分辨率记录，但会跳过输入法恢复并保留 `pendingInput`，避免把接管插件正锁定的英文切走；若本插件先挂接，对方同类护航会自动让位。

## 实现说明

本插件通过可逆的进程内包装挂接宿主入口，不修改宿主源码、不写宿主配置：

- `app.task.lifecycle.TaskBase.run`：任务级会话计数、输入法守护与结束恢复。
- `app.task.script_expander.ScriptExpander._run_task`：脚本级分辨率规则解析与启动前准备。
- `app.task.general.AutoProxy.AutoProxyTask.main_task`：账号级通行证与启动参数注入。
- `app.task.user_expander.UserExpander.main_task`：插件适配器脚本的分辨率护航。

自动登录设置仍按原有方式经 UAC 提权 `apply_helper.py` 写入；任务期护航在插件进程内完成，配置只写入插件自己的 `bettermas.yaml`。

## 安全设计

- 插件后端**不接收、不保存、不记录明文密码**到插件配置、日志或前端状态。
- 密码只在设置页输入，经临时 JSON 文件交给提权助手，完成后立即删除临时目录；密码不会出现在命令行中。
- 插件后端保持普通权限；需要管理员权限的操作交给 Windows UAC 提权助手。
- 设置页不显示密码密钥内容，只通过「校验」按钮间接验证已保存的密钥是否可用。
- 停用自动登录时会删除 LSA 密钥，并关闭 `AutoAdminLogon`。
- 分辨率规则只作用于游戏进程，不修改脚本窗口和系统缩放设置。

## 本地开发与构建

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
- `config_class` 包含 `Status`、`Resolution`、`InputMethod` 分组。
- 样式全部包在 `@scope (.mas-plugin-root[data-plugin-id='bettermas'])` 内，没有 `:root`、`body`、`*` 或裸元素选择器。
- 三个语言文件 key 一致，界面没有裸露的 i18n key。
- `CHANGELOG.md` 使用 `## [版本] - 日期` 格式；版本号只在发布时修改。
- 在 Windows 10/11 实测：插件中心出现「插件设置」，保存自动登录会弹 UAC 且密码只写入 LSA；任务期护航可以正常挂接 / 还原。

## 发布到 PyPI（第三方 / 个人插件）

1. 确认 `pyproject.toml` 的 `name`、`version`、`authors`、`[project.urls]` 无误。
2. 推送到 GitHub 仓库 `Ruinaqaq/BetterMas`。
3. 使用 PyPI API token 发布：

   ```powershell
   $env:UV_PUBLISH_TOKEN = 'pypi-...'
   uv publish dist\*
   ```

   或使用 `twine upload dist\*`。

4. 在 AUTO-MAS「插件中心 → 市场」点「刷新目录」；如果新版本刚发布尚未被数据站收录，可临时设置环境变量后重启后端从 PyPI 补录：

   ```powershell
   $env:AUTO_MAS_PLUGIN_EXTRA_PACKAGES = 'AutoMas-BetterMas'
   ```

## 许可

插件代码使用 MIT License。`BetterMas.exe` 为同一作者的实现，随插件一起分发；AUTO-MAS 宿主本身使用 AGPL-3.0-or-later，插件通过 `auto-mas-core` 与其交互。