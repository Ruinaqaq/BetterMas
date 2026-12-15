<!-- auto-mas:i18n {"display_name_i18n":{"zh-CN":"更好的MAS","en-US":"Better MAS","ja-JP":"Better MAS"},"description_i18n":{"zh-CN":"● Windows自动登录","en-US":"● Windows Auto Sign-in","ja-JP":"● Windows 自動サインイン"},"tags_i18n":{"zh-CN":["工具","自动登录","MAS"],"en-US":["Tools","AutoLogin","MAS"],"ja-JP":["ツール","自動サインイン","MAS"]}} -->

# 更好的MAS

更好的MAS 是一个 Windows 自动登录辅助插件，可在 **AUTO-MAS 插件中心**里直接配置 Windows 自动登录。

## 功能

- **插件中心 → 已安装 → 插件设置**：填写用户名、域、密码，启用或停用自动登录。
- **多账户档案**：把常用的「用户名 + 域」保存成档案，切换账户时选中档案即可填入表单；密码不随档案保存，仍只写入本机 LSA。
- **登录校验**：检查 Winlogon 配置、账户状态（禁用 / 锁定 / 密码过期）、LSA 密钥，并通过一次登录验证确认保存的密码是否正确。
- **左侧工具页**：查看当前自动登录状态，或打开随包附带的独立 `AutoLogon.exe` 设置工具。
- **当前账户检测**：自动读取当前 Windows 登录账户，一键填入用户名和域。
- **三语界面**：简体中文、English、日本語。

> 这是「个人发布」插件的完整参考实现。本地源码插件可直接使用；发布到 PyPI 后，插件市场会把包名 `auto-mas-autologon-tool` 收录为第三方插件。

## 插件设置页

插件中心「已安装」行右侧会出现 **插件设置** 按钮，点开后是原生 Vue 设置面板：

| 字段 | 说明 |
| --- | --- |
| 账户档案 | 选择一份已保存的档案，自动填入用户名和域；旁边的按钮可新建、编辑、删除档案。 |
| 填入当前账户 | 一键读取当前 Windows 登录账户（`DOMAIN\user`），自动填入用户名和域。 |
| 用户名 | Windows 登录用户名；支持 `DOMAIN\user` 写法。 |
| 域 | 本地账户可留空；留空时使用本机计算机名。 |
| 密码 | 只写入本机 LSA 机密，不进入插件配置、日志或前端状态。 |
| 启用自动登录 | 打开后写入 `AutoAdminLogon=1`；关闭后设为 `0` 并删除 LSA 密钥。 |

设置页会先从 Winlogon 读取已配置的 `DefaultUserName` / `DefaultDomainName`；如果没有配置过，则用 `GetUserNameExW(NameSamCompatible)` 检测当前 Windows 登录账户作为初始值。也可以随时点「填入当前账户」重新读取。

表单标签旁有问号气泡，点开可查看用户名、域、密码和启用开关的详细说明；当前状态用三块信息卡展示，页面整体居中限宽，和插件中心的其他设置页保持一致的视觉节奏。设置页只保留表单、状态和必要的安全提示，功能介绍统一放在本 README（插件简介）里。

保存时会弹出 Windows UAC：插件后端以普通权限运行，真正的写操作由 `apply_helper.py` 以管理员权限执行。密码通过临时 JSON 文件传递，助手完成后立即删除临时目录，不会出现在命令行或插件配置中。

### 多账户档案

- 每份档案只保存 **名称、用户名、域**，存放在插件配置文件 `config/plugins/autologon_tool.yaml` 的隐藏分组 `Profiles` 里（JSON 数组）。
- 选择档案只会把用户名和域填入表单，仍需点「保存并应用」才会写入 Winlogon / LSA。
- 密码不随档案保存。**更换账户且没有输入密码时，保存会被拒绝**，避免把上一个账户的 LSA 密钥沿用到新账户；同一账户仍可留空表示保持现有密码。
- 与当前 Winlogon 配置一致且已启用自动登录的档案会标记「当前生效」。

### 登录校验

设置页底部的「登录校验」卡片会调用 `POST /diagnose`，只读检查以下内容：

- Winlogon：`AutoAdminLogon`、`DefaultUserName`、`DefaultDomainName`、明文 `DefaultPassword` 残留、`AutoLogonCount`、Windows Hello 无密码策略；
- 账户状态（`NetUserGetInfo` / `NetUserModalsGet`）：账户是否存在、是否禁用或锁定、是否要求智能卡、密码是否过期或将在 7 天内过期；
- LSA 密码密钥是否存在；
- 密码校验：通过 UAC 提权后的 `apply_helper.py` 读取 LSA 中的密码并调用一次 `LogonUserW`，给出「密码正确 / 密码错误 / 账户禁用 / 锁定 / 密码过期」等结论。

校验只读、不修改任何设置；它会弹出一次 Windows UAC，取消授权时仍会展示无需管理员权限的检查结果，并提示密码未校验。该验证会尝试一次真实登录，如果账户配置了输错锁定策略请谨慎使用。

### 为什么插件里有一个 `config_class`

`AutologonConfig` 只声明了一个 **只读提示字段**（保证设置入口可见）和一个隐藏的 `Profiles` 分组（保存多账户档案）。真正的账户和密码仍然由自定义设置面板处理，不写入插件配置。

## 安全设计

- 插件后端**不接收、不保存、不记录明文密码**到插件配置。
- 密码只在设置页输入，经临时文件交给提权助手，写入本机 LSA 机密。
- 插件后端保持普通权限；需要管理员权限的操作交给 UAC 提权助手。
- 设置页的「密码密钥」只显示是否存在，不显示内容；普通权限下显示「无法读取（需要管理员权限）」。
- 停用自动登录时会删除 LSA 密钥，并关闭 `AutoAdminLogon`。

## 本地安装（先跑通）

AUTO-MAS 的**本地源码插件**目录是：

```text
D:\程序\AUTO-MAS\repo-b533ddeb\plugins\autologon_tool\
```

把本仓库的 `src\autologon_tool` 内容放进去后，目录应为：

```text
autologon_tool\
├── pyproject.toml
└── src\
    └── autologon_tool\
        ├── __init__.py
        ├── plugin.py
        ├── apply_helper.py
        ├── bin\AutoLogon.exe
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

构建后检查 `dist\auto_mas_autologon_tool-<版本>-py3-none-any.whl`，确认包含：

- `autologon_tool/ui/manifest.json`
- `autologon_tool/ui/overview.js`、`overview.css`
- `autologon_tool/ui/settings.js`、`settings.css`
- `autologon_tool/apply_helper.py`
- `autologon_tool/i18n/zh-CN.json`、`en-US.json`、`ja-JP.json`
- `autologon_tool/bin/AutoLogon.exe`
- 元数据 `Keywords` 含 `auto-mas-plugin` 和 `auto-mas-id:autologon_tool`

## 发布到 PyPI（第三方/个人插件）

1. 修改 `pyproject.toml`：
   - `authors` 改成你的名字；
   - `[project.urls]` 的 `your-name` 改成你的 GitHub 用户名；
   - 版本号按 `0.2.11` → `0.2.12` 递增。
2. 在 GitHub 创建仓库 `auto-mas-autologon-tool`，推送源码。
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
   $env:AUTO_MAS_PLUGIN_EXTRA_PACKAGES = 'auto-mas-autologon-tool'
   ```

5. 市场里你的插件不会显示「官方」徽标；`publisher_organization` 为空或不是 `auto-mas` 时，它就是一个第三方/个人插件。

## 发布前检查清单

- [ ] `PLUGIN_API_VERSION = "6"`，且 `PLUGIN` 继承 `BasePlugin`。
- [ ] `keywords` 含 `auto-mas-plugin` 和唯一的 `auto-mas-id:autologon_tool`。
- [ ] `ui/manifest.json` 的 `pages` 同时包含 `overview` 和 `settings`，`panelApi` 为 `2`。
- [ ] `bindings` 同时包含 `{"surface":"tools","page":"overview"}` 和 `{"surface":"settings","page":"settings"}`。
- [ ] `config_class` 存在且至少有一个可见分组（本插件用只读提示保证设置入口）。
- [ ] wheel 包含 `ui/*`、`i18n/*.json`、`apply_helper.py`、`bin/*.exe`。
- [ ] 样式全部包在 `@scope (.mas-plugin-root[data-plugin-id='autologon_tool'])` 内，没有 `:root`、`body`、`*` 或裸元素选择器。
- [ ] 三个语言文件都有同一组 key，界面无裸 i18n key。
- [ ] `CHANGELOG.md` 使用 `## [版本] - 日期` 格式，`[project.urls]` 有公开 `Changelog` 链接。
- [ ] 在 Windows 10/11 上实测：插件中心出现「插件设置」，设置页能读取状态，保存会弹 UAC，密码只写入 LSA。

## 可扩展方向

- 在设置页增加「导出诊断」按钮，把登录校验结果复制或保存为文本。
- 把独立 `AutoLogon.exe` 作为离线排障入口保留，主路径走插件设置页。
- 需要多语言时，在 `i18n/*.json` 增加 key，页面用 `panel.t('settings.xxx')` 读取。

## 许可

插件代码使用 MIT License。`AutoLogon.exe` 为同一作者的实现，随插件一起分发；AUTO-MAS 宿主本身使用 AGPL-3.0-or-later，插件通过 `auto-mas-core` 与其交互。