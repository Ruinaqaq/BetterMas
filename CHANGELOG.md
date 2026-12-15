# Changelog

## [0.2.13] - 2026-12-16

### Changed

- 新建 GitHub 仓库 `Ruinaqaq/better-mas`（仓库名不支持中文，用「更好的MAS」的英文写法），项目链接全部指向它。

## [0.2.12] - 2026-12-15

### Changed

- 插件作者改为 GitHub 用户名 `Ruinaqaq`，仓库链接同步指向 `github.com/Ruinaqaq/auto-mas-autologon-tool`。

## [0.2.11] - 2026-12-15

### Changed

- 简介收敛为单条「● Windows自动登录」，其余功能名不再列出。
- 加入插件图标 `auto_mas_icon.png`（256×256 透明 PNG），插件中心列表与详情显示头像。

## [0.2.10] - 2026-12-15

### Changed

- 简介只保留功能名，并把行首的「·」换成更大的「●」，卡片两行内即可看全四项。

## [0.2.9] - 2026-12-15

### Changed

- 简介定稿为「·」开头的要点行：每行一个功能，功能名后加括号说明，后续新增功能直接追加一行。

## [0.2.8] - 2026-12-15

### Changed

- 简介改为「·」开头的要点式：功能名后加括号说明，便于后续继续追加功能条目。

## [0.2.7] - 2026-12-15

### Fixed

- 标题恢复为「更好的MAS」；简介以「Windows自动登录」开头承接功能介绍。

## [0.2.6] - 2026-12-15

### Changed

- 简介去掉重复的插件名前缀，直接接在显示名后展示。

## [0.2.5] - 2026-12-15

### Changed

- 插件显示名改为「Windows自动登录」/「Windows Auto Sign-in」/「Windows 自動サインイン」，简介以插件名开头。

## [0.2.4] - 2026-12-15

### Changed

- 插件显示名改为「更好的MAS」/「Better MAS」，功能介绍集中到插件简介。
- 设置页移除介绍性副标题和重复的内联说明，只保留字段问号气泡和必要的状态/安全提示。

## [0.2.3] - 2026-12-15

### Changed

- 设置页视觉优化：页面居中限宽、账户信息双栏布局、统一表单间距和按钮对齐。
- 用户名、域、密码、启用开关旁增加问号气泡，点击查看对应说明。
- 当前状态改为三块信息卡：当前 Windows 账户、已配置账户、密码密钥。

## [0.2.2] - 2026-12-15

### Added

- 设置页新增「填入当前账户」按钮，自动读取当前 Windows 登录账户（`DOMAIN\user`）并填入用户名/域。
- `/status` 新增 `currentUserName`、`currentDomain` 字段；Winlogon 未配置账户时，设置页用当前登录账户作为初始值。

### Changed

- 设置页底部同时显示「当前 Windows 账户」和「当前账户」，便于区分系统登录账户与已配置的自动登录账户。

## [0.2.1] - 2026-12-15

### Added

- 插件中心新增原生「插件设置」页：用户名、域、密码、启用开关，可直接配置 Windows 自动登录。
- 新增 `apply_helper.py` 提权助手：通过 UAC 以管理员权限写入 LSA 机密和 Winlogon 注册表，密码经临时文件传递，完成后立即删除。
- 新增 `config_class` 只读提示分组，保证插件中心稳定显示「插件设置」入口；账户密码仍不进入插件配置。

### Changed

- 插件设置页的「停用自动登录」会删除 LSA 密钥并关闭 `AutoAdminLogon`。
- 工具页保留状态查看与独立 `AutoLogon.exe` 入口，作为排障备用路径。
- 版本号升至 `0.2.1`，README 与发布检查清单同步更新。

## [0.1.0] - 2026-12-15

### Added

- 新增 AUTO-MAS 工具页插件骨架，展示 Windows 自动登录状态。
- 读取 Winlogon 的 `AutoAdminLogon`、`DefaultUserName`、`DefaultDomainName`，并尝试读取 LSA 机密 `DefaultPassword` 是否存在。
- 检测旧式明文 `DefaultPassword` 注册表值并给出提醒。
- 通过 `ShellExecuteW("runas")` 打开随包附带的 `AutoLogon.exe`，由 Windows UAC 提权。
- 三语界面：简体中文、English、日本語。