# paper-bilingual

把一篇英文论文交给 Mac 上的 Codex，得到**左英右中的对照 PDF** 和一份**能回到原文找证据的中文摘要**。中断后可以接着处理。需要整理多篇论文时，还可以预演查重、分类和 Zotero 个人库归档。

![合成论文第一页的上半部。英文在左，中文在右，矢量图形保留在对应位置](docs/preview.png)

上图来自仓库的合成测试，使用预设译文。你可以在自己的 Mac 上跑出这份样例，**无需翻译 API Key，也无需安装 Zotero**。处理真实论文时需要自备兼容模型，外部服务可能计费。Codex 的使用额度另计。

## 第一次用，复制给 Codex

在 Mac 上打开 Codex，选一个可以存放项目的目录。将下面整段发给它。先查看准备运行的命令，再按需允许下载依赖和写入自己的技能目录。

```text
请帮我在 Mac 安装 paper-bilingual，并且只试跑合成样例。
从 https://github.com/Dark-night-516/paper-bilingual.git 获取源码到新目录，已有可信副本可直接用。
阅读 paper-bilingual/references/install.md，检查 macOS 和 Python 3.11 至 3.13，优先找现有 3.12。
在仓库根目录用该解释器执行 paper-bilingual/scripts/setup.py --install。
如果已装过，先检查，不要覆盖或自动升级。不要改系统 Python。
按安装指南用已安装的技能运行 tests/smoke_automatic.py 的 --demo-dir 示例。
不索取或读取我的密钥，不调用真实翻译服务，不碰我的论文或 Zotero。
分别报告安装、样例、真实接口的状态，给我可点击的双语 PDF、摘要和 Configure.command 路径。
遇到错误先解释卡在哪一步，不要把模拟翻译当成真实接口已可用。
```

实测环境为 Apple Silicon 和 Python 3.12。其他芯片与版本组合需验证。首次安装要下载 Python 依赖，首次排版还可能下载版面模型和字体。样例会启动仅监听本机的模拟服务。想自己执行命令或只安装不试排，见[安装与排错](paper-bilingual/references/install.md)。

## 翻译自己的论文

1. **准备接口。** 从服务商的开发者控制台或实验室管理员处取得完整 Chat Completions 地址、模型 ID 和 API Key。仅有聊天网页账号时，先确认是否提供 API。已有本机兼容服务也可以用。
2. **在 Mac 填写。** 在访达按 `⌘⇧G`，粘贴 `~/.local/share/paper-bilingual/`，双击 `Configure.command`。按提示输入地址和模型 ID，核对服务商后确认。仅在系统密码提示中输入 Key，输入时不显示字符。密钥存入 macOS 钥匙串。不要发给 Codex 或填写到仓库。自定义协议、已有配置或更换密钥见[模型设置](paper-bilingual/references/models.md)。
3. **新建 Codex 对话。** 先发第一句。自检仅验证本机条件。确认允许将文本发给服务商并接受可能的费用后，附上可分享的英文 PDF，发送第二句。

```text
$paper-bilingual 只做本地自检，检查模型配置和凭据是否可用。不要调用模型或写入 Zotero。
```

```text
$paper-bilingual 翻译我附上的一篇英文 PDF，生成左右双语 PDF 和中文摘要。只保存到本机，告诉我哪些页需要复核。
```

## 常见任务

| 需求 | 可以直接对 Codex 说 |
| --- | --- |
| 实际测通接口，可能计费 | 只用内置测试句试译一次，不发送论文。 |
| 中断后恢复 | 先检查这个任务目录和已用额度，告诉我是否能从断点继续，暂不重跑。 |
| 批量整理 | 先预演这个文件夹，列出查重结果和待处理清单，不翻译、不写入 Zotero。 |
| 反馈安装问题 | 运行 `doctor --share`，只给我脱敏自检结果和失败步骤。 |

PDF 解析、OCR 和排版在本机运行。实际调用模型会发送正文、边界候选、摘要证据和抽查片段。任务目录和缓存可能含论文内容。Zotero 归档会将原文和译文交给 Zotero，需另行授权。复杂公式、表格、扫描页及摘要结论请对照原文复核。

## 文档与开发

[技能流程](paper-bilingual/SKILL.md) · [批量与归档](paper-bilingual/references/batch.md) · [架构和恢复](docs/architecture.md) · [依赖与来源](paper-bilingual/references/sources.md) · [AGPL v3](LICENSE)

在仓库根目录运行测试和打包。Node.js 仅用于下面的导入脚本测试。

```sh
PY="$HOME/.local/share/paper-bilingual/runtime/bin/python"
"$PY" -B -m unittest discover -s tests
node tests/smoke_zotero_import.mjs
"$PY" -B tools/package_skill.py
```

`dist/` 里的版本化 ZIP 只包含清单中的技能源码、模板和许可。完整样例和测试请使用仓库源码。分享前检查差异，勿直接压缩工作目录或安装目录。反馈时只提交脱敏的错误描述和可复现的合成样例，切勿上传论文、配置、完整日志或钥匙串截图。
