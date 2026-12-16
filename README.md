<picture>
  <source media="(max-width: 760px)" srcset="docs/compact.png">
  <img src="docs/banner.png" alt="paper-bilingual · 英文论文双语对照与中文摘要" width="100%">
</picture>

<p align="center"><strong>简体中文</strong> · <a href="README.en.md">English</a> · <a href="paper-bilingual/references/install.md">安装与排错</a> · <a href="https://github.com/Dark-night-516/paper-bilingual/issues/new/choose">反馈</a></p>

<p align="center"><img src="docs/status.svg" width="350" alt="macOS · Codex Skill · Beta · AGPL v3"></p>

把英文论文交给 Mac 上的 Codex，得到**左英右中的双语 PDF** 和**标出原文页码、段落编号的中文摘要**。

<picture>
  <source media="(max-width: 760px), (prefers-reduced-motion: reduce)" srcset="docs/mobile.png">
  <img src="docs/demo.gif" width="100%" alt="双语对照示意。合成摘要的证据编号 p0001-b0001 对应第一页的英文标题。">
</picture>

合成示例使用预设译文。红线示意如何从 `p0001-b0001` 找回第 1 页的标题。[查看实际双语 PDF 截图](docs/preview.png) · [查看静态示意图](docs/mobile.png)

## 复制给 Codex，先试一篇

在 Codex 里选一个项目目录，发送下面整段。**试排无需翻译 API Key 或 Zotero**。首次需联网下载依赖、排版模型和字体。

```text
请在 Mac 上安装 paper-bilingual，按仓库安装指南只试跑合成示例。
优先使用本地完整源码，否则克隆到新目录：
https://github.com/Dark-night-516/paper-bilingual.git
已有安装先检查，不覆盖，不改系统 Python。
不读密钥和个人论文，不访问真实翻译服务或 Zotero。
用已安装的技能运行 --demo-dir 示例并返回两份 PDF。
```

**试排通过意味着什么？** 打开 `bilingual.pdf` 可以对照阅读，`summary.pdf` 可以核对摘要出处。试排不检测真实翻译接口，也不代表实际译文质量。已在 Apple Silicon 和 Python 3.12 上用已有依赖验证，尚未验证全新 Mac 从零安装。暂不支持 Windows。

## 换成自己的论文

1. **准备模型。** 从服务商或实验室取得完整的 Chat Completions 地址、模型 ID 和所需密钥。真实翻译会向所选服务发送论文文本，可能计费。请先确认有权处理该论文。Codex 使用额度另计。
2. **在 Mac 本机配置。** 首次按推荐方式安装后，在访达按 `⌘⇧G`，粘贴 `~/.local/share/paper-bilingual/`，双击 `Configure.command`。核对目标主机后，仅在系统密码提示中输入 Key，密钥由 macOS 钥匙串保存。不要粘贴到聊天或仓库。[自定义接口与旧配置](paper-bilingual/references/models.md)
3. **新建 Codex 对话。** 先发下面的自检指令。确认模型和费用后，再附上英文 PDF，发送第二条指令。

```text
$paper-bilingual 只检查本机依赖、模型配置和凭据是否可用。
不要试译或写入 Zotero。
```

```text
$paper-bilingual 翻译我附上的一篇英文 PDF，生成双语 PDF 和中文摘要。
只保存在本机，告诉我哪些页需要复核。
```

## 继续阅读或整理文献

- **中断后继续**　把原任务目录交给 Codex，先检查进度、完整性和已用额度。保留目录和缓存可减少重复请求。
- **多篇归档**　先让 Codex 预演文件夹并列出查重结果。只有明确授权后才将原文和译文作为托管附件导入 Zotero 个人库。[批量流程](paper-bilingual/references/batch.md)
- **发现问题**　请 Codex 仅运行 `doctor --share`，检查脱敏结果后再[提交反馈](https://github.com/Dark-night-516/paper-bilingual/issues/new/choose)。不要上传论文、配置、个人路径或完整日志。

PDF 解析、OCR 和排版在本机运行。模型可能收到正文、边界候选、摘要证据和抽查片段。工作目录与缓存可能包含原文和模型返回。公式、表格、扫描页及摘要结论请对照原文复核。

## 开发与许可

[技能说明](paper-bilingual/SKILL.md) · [架构与恢复](docs/architecture.md) · [测试与打包](docs/architecture.md#验证与维护) · [依赖与来源](paper-bilingual/references/sources.md) · [AGPL v3](LICENSE)

试排请使用包含 `tests/` 的完整源码。精简技能包只包含安装所需文件，不含示例。分享时请使用经过检查的源码或打包脚本生成的 ZIP，勿直接压缩个人工作目录。
