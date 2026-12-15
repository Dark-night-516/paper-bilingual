# paper-bilingual

在 macOS 上将英文论文排成左英右中的双语 PDF。单篇模式同时生成带证据定位的中文摘要。需要归档时，批量模式先查重，再按内容分类，将原文和译文作为 Zotero 个人库的托管附件导入。

本仓库可独立使用。它包含 [Codex 技能](paper-bilingual/SKILL.md)、Python 引擎、命令行工具与合成测试。其他文献队列工具无需安装。

## 快速开始

使用 macOS 和 Python 3.11 至 3.13。以下命令从仓库根目录执行，以 Python 3.12 为例。首次安装需要下载依赖，首次排版可能需要下载模型与字体。

```sh
BASE="$HOME/.local/share/paper-bilingual"
CFG="$BASE/config.local.json"
PY="$BASE/runtime/bin/python"
python3.12 paper-bilingual/scripts/setup.py --runtime "$BASE/runtime" --ocr
"$PY" -B paper-bilingual/scripts/paper.py init-config --config "$CFG"
```

在本机编辑 `$CFG` 的 `models.custom`。填入服务商提供的完整 Chat Completions 地址和模型名。下例仅示意字段。

```json
{
  "url": "https://your-service.example/v1/chat/completions",
  "model": "your-model-name",
  "api_key_env": "PAPER_TRANSLATOR_API_KEY"
}
```

`api_key_env` 填环境变量名。密钥保存在本机环境变量或 macOS 钥匙串。使用无认证的本地模型时可将该字段留空。也可使用自定义 JSON HTTP 服务，详见[模型配置](paper-bilingual/references/models.md)。请保留仓库内的公开模板原样。

```sh
"$PY" -B paper-bilingual/scripts/install_skill.py --python "$PY" --config "$CFG" --output-root "$BASE/output"
CLI="${CODEX_HOME:-$HOME/.codex}/skills/paper-bilingual/scripts/paper.py"
"$PY" -B "$CLI" doctor --full --config "$CFG"
```

自检不调用翻译模型。安装成功后新建 Codex 对话，例如输入 `$paper-bilingual 处理 /绝对路径/paper.pdf，生成双语 PDF 和中文摘要`。实际翻译和摘要会按配置发送文本，可能计费。只做批次预演可明确要求只读预演，禁止翻译和写库。

## 使用与核验

| 想做什么 | 入口 | 应检查的结果 |
| --- | --- | --- |
| 单篇翻译 | [单篇流程](paper-bilingual/SKILL.md) | 双语 PDF、摘要 PDF 和 Markdown、质检报告及复核页 |
| 批量分类归档 | [批次协议](paper-bilingual/references/batch.md) | 预演范围、视觉复核、归档计划、附件回读和清理报告 |
| 安装、更新与迁移 | [安装指南](paper-bilingual/references/install.md) | 本机配置路径、源码同步、依赖与资产 |
| 排查断点或参与开发 | [架构与验证](docs/architecture.md) | 各阶段的输入、证据、恢复条件与测试范围 |

PDF 解析、OCR 与排版在本机运行。模型服务会收到必要的正文、边界候选、摘要证据及抽查片段。工作目录与缓存可能包含原文和模型返回。Zotero 归档另需授权，会将原文和译文交给 Zotero。自动质检无法证明整篇译文语义正确，复杂公式、表格及扫描页尤其需要复核。

## 开发与分发

```sh
"$PY" -B -m unittest discover -s tests
node tests/smoke_zotero_import.mjs
"$PY" -B tools/package_skill.py
```

打包脚本仅收录清单中的文件，输出带内容哈希的 ZIP 到 `dist/`。请用这个 ZIP 或经过检查的 Git 提交分享。不要直接压缩安装目录或整个工作区。

项目沿用 [AGPL v3](LICENSE)。依赖与来源见[说明](paper-bilingual/references/sources.md)。
