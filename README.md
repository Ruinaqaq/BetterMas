<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"更好的MAS","en-US":"Better MAS","ja-JP":"Better MAS"},"description_i18n":{"zh-CN":"● Windows自动登录\n● 启动分辨率固定\n● 输入法固定","en-US":"● Windows Auto Sign-in\n● Startup Resolution Lock\n● Input Method Lock","ja-JP":"● Windows 自動サインイン\n● 起動解像度固定\n● 入力方式固定"},"tags_i18n":{"zh-CN":["工具","自动登录","MAS"],"en-US":["Tools","AutoLogin","MAS"],"ja-JP":["ツール","自動サインイン","MAS"]}} -->

# 更好的MAS

更好的MAS 是一个 Windows 自动登录辅助插件，可在 **AUTO-MAS 插件中心**里直接配置 Windows 自动登录。

## 功能

- **插件中心 → 已安装 → 插件设置**：填写用户名、域、密码，启用或停用自动登录。
- **紧凑卡片**：卡片标题为「Windows自动登录」，启用开关（无文字标签，说明气泡在标题旁）和展开箭头按钮放在标题右侧，其余内容默认收起：未展开时是右箭头，展开后是下箭头。
- **密码校验**：顶部状态条右侧的「校验」按钮会校验表单里输入的密码；密码留空时校验当前已保存的密码，只读不改设置，结果以顶部居中的胶囊弹窗提示：通过时白底显示「校验通过」，未通过时红底显示具体原因（如「密码不正确」「账户已被锁定」），两者停留时间相同。
- **左侧工具页**：查看当前自动登录状态，或打开随包附带的独立 `BetterMas.exe` 设置工具。
- **启动分辨率固定**：任务开始时按「脚本 → 游戏进程」规则，用 Unity 启动参数固定游戏分辨率；脚本自己拉起游戏时自动校正该游戏窗口。任务结束后按 Unity 注册表快照恢复运行前分辨率，游戏未退出则等退出后还原。
- **输入法固定**：任务运行期间把输入法固定为英语（美国）并持续纠正偏离的前台窗口，任务结束（含取消 / 异常）后还原任务开始前的输入法。
- **当前账户检测**：自动读取当前 Windows 登录账户，一键填入用户名和域。
- **三语界面**：简体中文、English、日本語。

> 这是「个人发布」插件的完整参考实现。本地源码插件可直接使用；发布到 PyPI 后，插件市场会把项目 `AutoMas-BetterMas`（导入包与插件 ID 为 `bettermas`）收录为第三方插件。

## 插件设置页

插件中心「已安装」行右侧会出现 **插件设置** 按钮，点开后是原生 Vue 设置面板：

| 字段 | 说明 |
| --- | --- |
| 启用开关 | 位于卡片标题右侧：打开后写入 `AutoAdminLogon=1`；关闭后设为 `0` 并删除 LSA 密钥。修改后需展开并点「保存并应用」。 |
| 展开箭头 | 位于启用开关旁，只显示箭头：未展开是右箭头，展开后是下箭头；展开 / 收起带平滑高度过渡动画，展开后显示下方表单和当前状态。 |
| 填入当前账户 | 一键读取当前 Windows 登录账户（`DOMAIN\user`），自动填入用户名和域。 |
| 用户名 | Windows 登录用户名；支持 `DOMAIN\user` 写法。 |
| 域 | 本地账户可留空；留空时使用本机计算机名。 |
| 密码 | 只写入本机 LSA 机密，不进入插件配置、日志或前端状态。 |
| 校验 | 位于顶部状态条右侧（当前账户旁）：校验输入的密码；密码留空时校验当前已保存的密码。只读不改设置，结果以顶部居中的胶囊弹窗提示：通过时白底显示「校验通过」，未通过时红底显示具体原因（如「密码不正确」「账户已被锁定」），两者停留时间相同。 |

设置页会先从 Winlogon 读取已配置的 `DefaultUserName` / `DefaultDomainName`；如果没有配置过，则用 `GetUserNameExW(NameSamCompatible)` 检测当前 Windows 登录账户作为初始值。也可以随时点「填入当前账户」重新读取。

编辑表单时「保存并应用」按钮保持常态；当存在未保存修改、用户点击左侧其他页面或页头返回箭头表现出离开意图时，跳转会被拦截并弹窗提示先保存，此时保存按钮才变红并左右摇晃提醒（关闭弹窗后恢复常态）。

展开后按「状态条 → 表单区块 → 底部操作栏 → 安全提示」分区排版：表单采用标签在左、控件在右的横向布局，用户名与域并排，密码独占一行；状态条和操作栏使用浅底圆角区块；校验结果以窗口顶部居中的胶囊弹窗显示：通过时为白底「校验通过」，未通过时为红底并只显示未通过原因，停留时间与通过一致，不在密码框下方内联展示。表单标签和标题旁有问号气泡，点开可查看用户名、域、密码和启用开关的详细说明；页面整体居中限宽，和插件中心的其他设置页保持一致的视觉节奏。设置页顶部只显示「更好的MAS」标题，版本号作为角标贴在标题右下角；设置页只保留表单、状态和必要的安全提示，功能介绍统一放在本 README（插件简介）里。卡片默认收起，只显示标题、启用开关和右箭头按钮；开关状态与已保存状态不一致时，会显示「未保存」标记。

底部安全提示告示右侧有「×」关闭按钮，点击后不再提示；之后只有主 / 次版本更新会重新显示，热修（补丁版本）不会重新弹出。

保存时会弹出 Windows UAC：插件后端以普通权限运行，真正的写操作由 `apply_helper.py` 以管理员权限执行。密码通过临时 JSON 文件传递，助手完成后立即删除临时目录，不会出现在命令行或插件配置中。

### 密码校验

展开卡片后，顶部状态条右侧（当前账户旁）有「校验」按钮，调用 `POST /verify`：

- 密码框里填了密码：用表单里的用户名、域和这个密码调用一次 `LogonUserW`，只返回结果，不会保存。
- 密码框为空：读取 Winlogon 中已配置的账户和 LSA 中保存的密码密钥，再用 `LogonUserW` 验证一次。

校验会通过 UAC 提权运行 `apply_helper.py`，只读、不修改任何设置；结果以顶部居中胶囊弹窗提示：通过时白底显示「校验通过」；未通过时红底只显示未通过原因（如密码不正确、账户已被锁定等），两者停留时间相同。如果账户配置了输错锁定策略请谨慎使用。

### 任务期护航

设置页下方新增两张卡片，配置保存在插件自己的 `bettermas.yaml`（`Resolution` / `InputMethod` 两组），不涉及密码或 LSA。

**启动分辨率固定**

- 标题右侧总开关控制是否启用；展开后每行一条规则：`脚本 -> 游戏进程 = 宽x高 模式`，例如：

  ```text
  BetterGI -> YuanShen.exe = 1920x1080 窗口
  MAA -> MuMuPlayer.exe = 1280x720 无边框
  * = 1600x900 窗口
  ```

- `脚本` 匹配托管名或脚本 exe（不区分大小写），`*` 表示任意；`游戏进程` 可留空，留空时读托管配置里的进程名。通配规则（`* -> 进程` 或 `*`）不会遮蔽带具体脚本名的专属规则。
- 分辨率从固定选项里选：`1280×720`、`1600×900`、`1920×1080`、`2560×1440`、`3840×2160`；推荐项会按脚本自动切换（PC 端原神 / 崩铁 / 绝区零 / 鸣潮 / 异环等推荐 1920×1080，明日方舟 / 终末地 / 蔚蓝档案 / M9A 等推荐 1280×720），也可以手动改。
- 「导入已配置托管」会读取 AUTO-MAS 里已有的托管，自动填入脚本名和游戏进程（插件托管绑定模拟器时按模拟器配置推断窗口进程，如 MuMu/雷电）；也可以直接在下拉里选脚本或进程，插件会带出对应进程与推荐分辨率。
- 旧配置里已有的自定义分辨率会以「（当前）」保留，不会被清掉。
- 模式支持 `窗口` / `无边框` / `全屏`。
- 通用脚本自动代理（`AutoProxyTask`）由宿主启动 Client 游戏时，直接给游戏进程追加 `-screen-width` / `-screen-height` / `-screen-fullscreen`（无边框再加 `-popupwindow`），旧的分辨率参数会先被剔除；脚本自己拉起游戏、插件适配器脚本（`UserExpander`）或宿主检测到游戏已在运行而跳过启动时，会在任务期间按进程名找到游戏主窗口，把客户区校正到规则尺寸（不碰脚本窗口）；窗口稳定存在 3 秒后才开始尝试和计失败，连续失败最多 8 次并指数退避后停止重试并记录警告。
- 插件适配器（MAA / M9A / MSS 等）托管模拟器时，会从绑定的模拟器配置/管理器路径/控制器类型推断模拟器窗口进程并参与规则匹配；规则里写的是候选别名之一时，窗口校正会一并尝试同家族候选进程；若规则指定了游戏进程但仍无法识别或匹配，会在事件时间线写明原因，不再静默跳过。
- 任务结束时还原游戏窗口尺寸，并按 Unity 的 `Screenmanager Resolution *` 注册表记录还原运行前的分辨率；游戏还没退出时先记入 journal，等进程退出后再还原。宿主崩溃后下次启用插件会按 journal 补做恢复。
- 「任务结束后恢复运行前分辨率」可单独关闭，关闭后只固定本次启动、不做还原。
- 保存后无法解析的规则会在规则列表下方以警告列出，不会静默忽略。

**输入法固定**

- 「任务期间固定英文输入法」：任务开始向所有窗口广播切换到英语（美国）键盘布局，并在任务运行期间持续纠正偏离英文的前台窗口；系统未安装英语（美国）布局时会在任务日志里提示，不会中断任务。
- 「任务结束后还原输入法」：任务结束（含取消 / 异常）时把任务开始前前台窗口的键盘布局还原。
- 如果另一个插件（例如「前置环境层」）已经接管任务入口，本插件会拒绝重复挂接以避免双重锁输入法 / 双重追加参数；设置页会显示冲突提示。完全未挂接且发生冲突时，下次启用仍会恢复上次异常留下的分辨率记录，但会跳过输入法恢复并保留 `pendingInput` 记录，避免把接管插件正锁定的英文切走。反过来说，本插件先挂接时，「前置环境层」的同类护航会自动让位。

> 实现说明：本插件通过可逆的进程内包装挂接宿主 `TaskBase.run` 与 `ScriptExpander._run_task` / `AutoProxyTask.main_task` / `UserExpander.main_task`（覆盖任务级输入法守护与账号级分辨率护航，旧专项 `_LegacyExecution` 会解包到其 owner），不修改宿主源码、不写宿主配置；与「前置环境层（preflight）」插件在 `runtime.py` / `resolution.py` / `winapi.py` 上的设计有重叠，两者应只启用其一，冲突时会在设置页提示，不会静默双重执行。

## 安全设计

- 插件后端**不接收、不保存、不记录明文密码**到插件配置。
- 密码只在设置页输入，经临时文件交给提权助手，写入本机 LSA 机密。
- 插件后端保持普通权限；需要管理员权限的操作交给 UAC 提权助手。
- 设置页不显示密码密钥内容，只通过「校验」按钮间接验证已保存的密钥是否可用。
- 停用自动登录时会删除 LSA 密钥，并关闭 `AutoAdminLogon`。

## 本地安装（先跑通）

AUTO-MAS 的**本地源码插件**目录是：

```text
D:\程序\AUTO-MAS\repo-b533ddeb\plugins\bettermas\
```

把本仓库的 `src\bettermas` 内容放进去后，目录应为：

```text
bettermas\
├── pyproject.toml
└── src\
    └── bettermas\
        ├── __init__.py
        ├── plugin.py
        ├── runtime.py
        ├── resolution.py
        ├── winapi.py
        ├── apply_helper.py
        ├── bin\BetterMas.exe
        ├── i18n\*.json
        └── ui\
            ├── manifest.json
            ├── overview.js / overview.css
            └── settings.js / settings.css
```

1. 重启 AUTO-MAS（或触发插件重载）。
2. 打开「插件中心 → 已安装」，找到「更好的MAS」，应显示 **本地** 标记并处于「运行中」。
3. 点击行右侧的 **插件设置**，即可配置账户。
4. 左侧「工具」页仍可查看状态或打开独立设置工具。

> 本地源码插件不需要打包 wheel。修改 `plugin.py` 或 `ui/*.js` 后重载插件即可生效。

## 构建 wheel

在插件根目录执行（使用 AUTO-MAS 自带的 Python 3.12 和 uv）：

```powershell
$py = 'D:\程序\AUTO-MAS\runtime\environment\venv\Scripts\python.exe'
$uv = 'D:\程序\AUTO-MAS\runtime\tools\uv\0.12.3\uv.exe'
& $uv build --python $py
```

构建后检查 `dist\automas_bettermas-<版本>-py3-none-any.whl`，确认包含：

- `bettermas/ui/manifest.json`
- `bettermas/ui/overview.js`、`overview.css`
- `bettermas/ui/settings.js`、`settings.css`
- `bettermas/apply_helper.py`
- `bettermas/i18n/zh-CN.json`、`en-US.json`、`ja-JP.json`
- `bettermas/bin/BetterMas.exe`
- 元数据 `Keywords` 含 `auto-mas-plugin` 和 `auto-mas-id:bettermas`

## 发布到 PyPI（第三方/个人插件）

1. 确认 `pyproject.toml` 的 `name`、`authors`、`[project.urls]` 和版本号无误。
2. 把源码推送到 GitHub 仓库 `Ruinaqaq/BetterMas`。
3. 在 PyPI 创建 API token，然后发布：

   ```powershell
   $env:UV_PUBLISH_TOKEN = 'pypi-...'
   & $uv publish dist\*
   ```

   或者：

   ```powershell
   python -m pip install twine
   python -m twine upload dist\*
   ```

4. 在 AUTO-MAS「插件中心 → 市场」点「刷新目录」。如果刚发布、数据站目录还没收录，可以临时设置环境变量后重启后端，让客户端直接从 PyPI 补录：

   ```powershell
   $env:AUTO_MAS_PLUGIN_EXTRA_PACKAGES = 'AutoMas-BetterMas'
   ```

5. 市场里你的插件不会显示「官方」徽标；`publisher_organization` 为空或不是 `auto-mas` 时，它就是一个第三方/个人插件。

## 发布前检查清单

- [ ] `PLUGIN_API_VERSION = "6"`，且 `PLUGIN` 继承 `BasePlugin`。
- [ ] `keywords` 含 `auto-mas-plugin` 和唯一的 `auto-mas-id:bettermas`。
- [ ] `ui/manifest.json` 的 `pages` 同时包含 `overview` 和 `settings`，`panelApi` 为 `2`。
- [ ] `bindings` 同时包含 `{"surface":"tools","page":"overview"}` 和 `{"surface":"settings","page":"settings"}`。
- [ ] `config_class` 存在且至少有一个可见分组（`Status` 只读提示 + `Resolution` / `InputMethod` 两组护航设置）。
- [ ] wheel 包含 `ui/*`、`i18n/*.json`、`apply_helper.py`、`runtime.py`、`resolution.py`、`winapi.py`、`bin/*.exe`。
- [ ] 样式全部包在 `@scope (.mas-plugin-root[data-plugin-id='bettermas'])` 内，没有 `:root`、`body`、`*` 或裸元素选择器。
- [ ] 三个语言文件都有同一组 key，界面无裸 i18n key。
- [ ] `CHANGELOG.md` 使用 `## [版本] - 日期` 格式，`[project.urls]` 有公开 `Changelog` 链接。
- [ ] 在 Windows 10/11 上实测：插件中心出现「插件设置」，设置页能读取状态，保存会弹 UAC，密码只写入 LSA。

## 可扩展方向

- 把独立 `BetterMas.exe` 作为离线排障入口保留，主路径走插件设置页。
- 需要多语言时，在 `i18n/*.json` 增加 key，页面用 `panel.t('settings.xxx')` 读取。

## 许可

插件代码使用 MIT License。`BetterMas.exe` 为同一作者的实现，随插件一起分发；AUTO-MAS 宿主本身使用 AGPL-3.0-or-later，插件通过 `auto-mas-core` 与其交互。