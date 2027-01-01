# 本地离线极验 v4 图标点选识别

本目录内嵌了开源求解器 [wulu-geetest-bypass-icon](https://pypi.org/project/wulu-geetest-bypass-icon/) `0.2.1` 的精简代码（上游仓库：[wulu007/geetest-bypass](https://github.com/wulu007/geetest-bypass)，MIT License），并随插件打包了 3 个 ONNX 模型：

| 文件 | 用途 | 来源 / 许可 |
| --- | --- | --- |
| `models/direction.onnx` | 方向箭头图标检测（8 方向 YOLO） | [gaogzhen/GeekedTest](https://github.com/gaogzhen/GeekedTest)（MIT，经 [wulu007/gt](https://huggingface.co/wulu007/gt) 分发） |
| `models/locate.onnx` | 通用图标候选框检测 | wulu007/gt（Apache-2.0） |
| `models/siamese.onnx` | 通用图标相似度匹配（ConvNeXtV2-Atto Siamese） | wulu007/gt（Apache-2.0） |

第三方归属与完整许可证全文随包附带，参见 `NOTICE.md` 与 `LICENSES/` 目录。

与上游相比的改动：

- 去掉了 `pooch` / `platformdirs` 在线下载依赖，直接读取随包模型（可用环境变量 `BETTERMAS_ICON_MODEL_DIR` 覆盖模型目录）；
- `onnxruntime` 改为按需导入，缺失时抛出 `LocalIconUnavailable` 让上层回退；
- 仅保留被 `solve_icon` 用到的代码路径。

运行时依赖：`onnxruntime`、`opencv-python`、`numpy`（AUTO-MAS 运行时通常已自带）。
