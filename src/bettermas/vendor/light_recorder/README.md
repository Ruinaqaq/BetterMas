# 轻录屏 · Light Recorder

简体中文 · [English](README.en.md)

**31 KB 的 Windows 录屏工具。** 双击即可录制主屏或自选区域，支持同时录制系统声音和麦克风，保存为 MP4。无需安装，也无需另装 FFmpeg。

**[下载 Windows x64 版（LightRecorder.exe）](https://github.com/3haobianliang/1m-screen-recorder/releases/latest/download/LightRecorder.exe)** · [查看所有版本](https://github.com/3haobianliang/1m-screen-recorder/releases)

<p align="center">
  <img src="assets/main.png" width="410" alt="轻录屏主界面，可选择录制区域、帧率、声音来源和保存位置">
</p>

## 录制第一段视频

1. **选画面。** 打开 `LightRecorder.exe`，点击「主屏全屏」或「拖选区域」。框选时，黄色定位环标出鼠标位置，按 Esc 可取消。定位环不会录入视频。默认 30 FPS，也可选 60 FPS，实际帧率取决于设备和录制区域大小。
2. **选声音。** 默认录制系统声音和鼠标指针。录教程时可勾选「麦克风」加入解说。要录制无声视频，取消勾选两项声音来源。
3. **确认保存位置。** 默认使用 Windows 的「视频」文件夹。点击「更改位置」后，软件会在本机记住你选的目录。如果下次启动时找不到该目录，软件会使用默认位置。截图中的 `D:\Videos` 是示例。
4. **开始和停止。** 点击「开始录制」，用悬浮控制栏暂停、继续或停止。等到出现「已保存」后，点击「打开目录」即可找到视频。

<p align="center">
  <img src="assets/controls.png" width="308" alt="录制中悬浮控制栏，显示计时、暂停和停止按钮">
</p>

| 操作 | 快捷键 |
| --- | --- |
| 开始或停止 | `Ctrl + Alt + F9` |
| 暂停或继续 | `Ctrl + Alt + F8` |

快捷键被占用时可直接使用窗口按钮。录制前请关闭含隐私信息的窗口，并确认有权录制相关画面和声音。

## 常见问题

**为什么只有 31 KB？**

轻录屏调用 Windows 自带的媒体组件。v1.0.2 的程序大小为 31,744 字节。录制文件大小取决于画面、帧率和时长。视频采用 H.264 编码，开启声音时使用 AAC。

**录制失败怎么办？**

适用于 Windows 10/11 x64。先取消勾选「允许硬件编码」，再尝试缩小录制区域。Windows N 版可能需要安装[媒体功能包](https://support.microsoft.com/en-us/windows/experience/platform-variants/media-feature-pack-for-windows-10-11-n-february-2023)。

**没有声音怎么办？**

检查 Windows 的默认播放设备、默认录音设备和麦克风权限。如果只录解说，可以关闭「系统声音」，只勾选「麦克风」。

## 从源码编译

在装有 .NET Framework 4.x 编译器的 64 位 Windows 上，进入全新源码目录并运行以下命令。

```powershell
.\build.cmd
```

成功后会在当前目录生成 `LightRecorder.exe`。若已有 `mini32.exe` 或 `LightRecorder.exe`，脚本会退出以避免覆盖。音频采样需要的 `/unsafe` 参数已包含在脚本中。

| 文件 | 用途 |
| --- | --- |
| [UI.cs](UI.cs) | 界面、选区与快捷键 |
| [Capture.cs](Capture.cs) | 画面采集与录制控制 |
| [Sound.cs](Sound.cs) | 音频采集 |
| [Media.cs](Media.cs) | 媒体编码与写入 |
| [rec.ico](rec.ico) | 应用图标 |

## 🥤 支持作者

如果轻录屏帮到了你，欢迎给项目点个 ⭐ Star，或者请我喝个可乐！

<p align="center">
  <img src="assets/wechat-tip.png" width="260" alt="微信打赏二维码">
</p>

轻录屏免费使用，打赏完全自愿。谢谢你的支持！
