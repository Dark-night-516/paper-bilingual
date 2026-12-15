# macOS 安装、试排与更新

在包含 `paper-bilingual/` 的源码根目录执行。使用 macOS 与 Python 3.11 至 3.13，示例中的 `python3.12` 可替换为现有解释器的绝对路径。可以先检查 Codex 自带的 Python。不要写入系统 Python 或关闭系统安全保护。不同芯片与 Python 版本的可用性需验证。

## 首次安装到 Codex

```sh
python3.12 -B paper-bilingual/scripts/setup.py --install
```

安装器创建独立虚拟环境，用 pip 安装依赖和 Vision 桥接，验证模块可导入，创建空白私有配置，安装并比对技能文件，最后生成本机配置向导。它不调用翻译 API，不读取密钥，不接触 Zotero。已有同名技能时会在安装依赖前停止。已有配置不会被覆盖。默认路径如下，后续命令也使用这些变量。

```sh
BASE="$HOME/.local/share/paper-bilingual"
CFG="$BASE/config.local.json"
PY="$BASE/runtime/bin/python"
SKILL="$HOME/.agents/skills/paper-bilingual"
CLI="$SKILL/scripts/paper.py"
"$PY" -B "$CLI" doctor --share
```

看到 `installed: true` 和 `synced: true` 表示技能已安装并核对。首次 `model_config_valid: false` 正常，尚未填写接口。模型配置有效只说明格式检查通过。安装后请新建 Codex 对话。不要把完整自检、路径或私有配置贴到公开讨论。

## 不用翻译 API 也能试排

这一步需要完整源码中的 tests 目录，技能 ZIP 可以跳过。先设置上方变量。用本机模拟接口、合成论文和预设译文跑一次真实排版，检查参考文献、附录、中文摘要及重复执行时的复用。无需输入凭据。程序仅在本机回环端口监听，首次使用 BabelDOC 可能联网下载模型和字体。不要关闭防火墙或对外开放端口。

```sh
"$PY" -B tests/smoke_automatic.py "$CLI" --demo-dir "$BASE/examples"
```

成功时 `demo` 为 `passed`。打开返回的 `bilingual_pdf` 和 `summary_pdf`。每次运行创建独立目录，不覆盖旧样例。样例不验证外部接口，也不代表真实翻译质量。未成功时保留报错，先检查下方对应步骤。

## 配置与排错

初次使用可在访达按 `⌘⇧G`，输入 `~/.local/share/paper-bilingual/`，双击 `Configure.command`。仅本人在本机操作，先核对目标服务，再在系统密码提示中输入密钥。不要让 Agent 代填。也可以直接在本机终端执行以下命令。

```sh
"$PY" -IB "$SKILL/scripts/configure.py"
```

向导仅接受未修改的默认模板，适合兼容 Chat Completions 的接口。仅本机服务可以选择不使用密钥。配置后使用 `"$PY" -B "$CLI" doctor --full --check-credentials` 检查凭据，可能弹出钥匙串授权。核对请求来源和项目名后再决定是否允许。不会请求模型，但会检查本机 Zotero。实际试译需要单独授权，可能计费。

| 卡在哪一步 | 下一步 |
| --- | --- |
| 无法访问仓库 | 检查地址及访问权限，私有仓库需要获得授权。不要将 GitHub 令牌贴进对话。 |
| 缺少 Python 或依赖安装失败 | 优先用已有的 Python 3.12。检查网络和 pip 首条错误。确认没有同名安装后可重新执行安装命令。 |
| 已有同名技能 | 从已安装的 runtime.local.json 确认实际路径，先用下方 --check 比对。不要删除目录或覆盖本机设置。 |
| 样例报字体、模型或端口错误 | 检查网络和本机缓存 `~/.cache/babeldoc`，确认允许本机回环连接。只重试样例，无需更换 Key。 |
| 模型配置无效或凭据不可用 | 按[模型说明](models.md)检查 URL、模型名、密钥来源和钥匙串权限。Codex 可能没有继承终端变量。 |
| Zotero 不可达 | 单篇和样例均可继续。需要批量归档再看[批次说明](batch.md)。 |
| 新对话找不到技能 | 检查安装器返回的 skill 路径下是否有 SKILL.md，重新打开对话。 |

## 手动安装（替代首次安装）

仅在需要自行指定虚拟环境或不装 OCR 时使用。此模式会将 Python 路径记录在源码的 runtime.local.json 中。已经完成首次安装的用户跳过本节。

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
CLI="$HOME/.agents/skills/paper-bilingual/scripts/paper.py"
"$PY" -B "$CLI" runtime
"$PY" -B "$CLI" doctor --full --config "$CFG"
```

安装器把本机路径写入安装目录的 `runtime.local.json`。新建 Codex 对话后可用 `$paper-bilingual`。自检只看本地环境、配置、部分排版资产和 Zotero 可达性。首次运行 BabelDOC 可能需要联网获取版面模型和字体，默认缓存位于 `~/.cache/babeldoc`。扫描件需要 Vision，纯文本 PDF 可按需省略安装选项 `--ocr`。批量归档另见[批次说明](batch.md)。

## 更新

新装默认使用 `~/.agents/skills/paper-bilingual`。已有安装会识别 `$CODEX_HOME/skills/paper-bilingual` 与 `~/.codex/skills/paper-bilingual`。旧用户请根据实际位置设定 SKILL、CLI 和 runtime.local.json 中的 Python，不要照抄新装路径。发现多份时，先核对需要更新的版本，并在两条安装器命令中都增加 `--destination "$SKILL"`。

等待正在执行的任务结束，在新版本源码所在目录运行以下命令。已有虚拟环境可继续使用，若依赖版本变化需先重新执行 setup。

```sh
"$PY" -B paper-bilingual/scripts/install_skill.py --update
"$PY" -B paper-bilingual/scripts/install_skill.py --check
"$PY" -B "$CLI" doctor --full
```

更新会备份被替换的代码。未指定路径参数时保留原安装的本机设置。`--check` 只比对受管文件，不能证明凭据有效。源码、安装目录和本机配置相互独立。

## 停用和卸载

先结束正在处理的任务。按安装器实际返回的路径，将整个技能目录移到技能搜索路径以外，重开 Codex 对话即可停用。确定不再需要后再移除该副本。默认数据目录 `~/.local/share/paper-bilingual/` 中的 output 可能含成品和未完成任务，先备份再决定是否移除 runtime、examples、配置及向导。若使用钥匙串，请在移除配置前记录准确的服务项目名，只删除本人确认不再使用的项目。手动安装可能与其他工具共用环境和字体缓存，请勿整体删除。

## 分享

在完整开发仓库中执行 `"$PY" -B tools/package_skill.py`，分享命令返回的 ZIP。该包只含安装必需的文件，不含开发测试和打包工具。不要上传整个本地目录、任务、缓存、密钥、配置或论文。依赖与许可见[项目来源](sources.md)。
