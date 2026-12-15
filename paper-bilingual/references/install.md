# macOS 安装与更新

在包含 `paper-bilingual/` 的目录执行。示例使用 Python 3.12，安装脚本接受 3.11 至 3.13。不同芯片及 Python 版本的依赖可用性需要实测。虚拟环境、私有配置和输出文件保存在分发目录外。

## 首次配置

```sh
BASE="$HOME/.local/share/paper-bilingual"
CFG="$BASE/config.local.json"
PY="$BASE/runtime/bin/python"
python3.12 paper-bilingual/scripts/setup.py --runtime "$BASE/runtime" --ocr
"$PY" -B paper-bilingual/scripts/paper.py init-config --config "$CFG"
```

`init-config` 以 0600 权限创建新文件，拒绝覆盖，不调用模型。已有配置可直接复用，跳过这条命令。只在本机编辑 `$CFG`，按[模型说明](models.md)填写 `models.custom.url` 与 `models.custom.model`，密钥通过环境变量或钥匙串提供。模板默认不绑定任何服务。

```sh
"$PY" -B paper-bilingual/scripts/install_skill.py --python "$PY" --config "$CFG" --output-root "$BASE/output"
CLI="${CODEX_HOME:-$HOME/.codex}/skills/paper-bilingual/scripts/paper.py"
"$PY" -B "$CLI" runtime
"$PY" -B "$CLI" doctor --full --config "$CFG"
```

安装器把本机路径写入安装目录的 `runtime.local.json`。新建 Codex 对话后可用 `$paper-bilingual`。自检只看本地环境、配置、部分排版资产和 Zotero 可达性。首次运行 BabelDOC 可能需要联网获取版面模型和字体，默认缓存位于 `~/.cache/babeldoc`。扫描件需要 Vision，纯文本 PDF 可按需省略安装选项 `--ocr`。批量归档另见[批次说明](batch.md)。

## 更新

等待正在执行的任务结束，在新版本源码所在目录运行以下命令。已有虚拟环境可继续使用，若依赖版本变化需先重新执行 setup。

```sh
"$PY" -B paper-bilingual/scripts/install_skill.py --update
"$PY" -B paper-bilingual/scripts/install_skill.py --check
"$PY" -B "$CLI" doctor --full
```

更新会备份被替换的代码。未指定路径参数时保留原安装的本机设置。`--check` 只比对受管文件，不能证明凭据有效。源码、安装目录和本机配置相互独立。

## 分享

在完整开发仓库中执行 `"$PY" -B tools/package_skill.py`，分享命令返回的 ZIP。该包只含安装必需的文件，不含开发测试和打包工具。不要上传整个本地目录、任务、缓存、密钥、配置或论文。依赖与许可见[项目来源](sources.md)。
