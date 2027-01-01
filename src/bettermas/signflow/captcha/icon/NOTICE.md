# Third-party notices

本目录内嵌的本地离线极验 v4 图标点选代码来自
[wulu-geetest-bypass-icon](https://pypi.org/project/wulu-geetest-bypass-icon/) `0.2.1`
（上游仓库：[wulu007/geetest-bypass](https://github.com/wulu007/geetest-bypass)），
按 MIT License 使用并做了精简与按需导入等修改。许可证全文见
`LICENSES/wulu-geetest-bypass-icon-MIT.txt`。

随包内置的 ONNX 模型归属如下：

| 文件 | 来源 | 许可 |
| --- | --- | --- |
| `models/direction.onnx` | [gaogzhen/GeekedTest](https://github.com/gaogzhen/GeekedTest) 的 `geeked/models/icon_yolo.onnx`（经 [wulu007/gt](https://huggingface.co/wulu007/gt) 分发）；方向哈希表与检测阈值亦衍生自该项目的 `ICON_MAPPING` / 阈值常量 | MIT，全文见 `LICENSES/GeekedTest-MIT.txt` |
| `models/locate.onnx` | [wulu007/gt](https://huggingface.co/wulu007/gt) | Apache-2.0，全文见 `LICENSES/wulu007-gt-Apache-2.0.txt` |
| `models/siamese.onnx` | [wulu007/gt](https://huggingface.co/wulu007/gt) | Apache-2.0，全文见 `LICENSES/wulu007-gt-Apache-2.0.txt` |

以上模型文件均按原样随插件分发，未修改模型权重。
