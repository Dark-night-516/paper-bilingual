# 项目来源

本技能自行实现本地流程、接口适配、缓存、参考文献过滤、总结证据与最终拼接。翻译排版通过 Python API 调用 BabelDOC，不复制其源码。

- [BabelDOC](https://github.com/funstory-ai/BabelDOC)：本地科学 PDF 翻译排版核心。本包使用 0.6.4 的 `TranslationConfig` / `translate` / `BaseTranslator` 接口。AGPL v3。
- [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next)：参考其 BabelDOC 集成方式、翻译缓存和部署文档。AGPL v3。
- [PyMuPDF](https://pymupdf.readthedocs.io/)：读取、区域遮除、渲染、拼接与总结 PDF。依许可条款使用。
- [Apple Vision](https://developer.apple.com/documentation/vision/vnrecognizetextrequest)：macOS 本地文字识别，通过 PyObjC 调用。
- [OpenAI Skills](https://developers.openai.com/plugins/concepts/skills)：技能文件结构和复用方式。

GROBID 与 GPT Academic 已作为调研对象，首版不安装它们，以减少依赖和额外服务。不保证参考文献检测在所有论文上正确，实际任务需用原页核验候选边界。

PDF 的翻译质量、扫描公式识别和复杂表格处理需结合具体文件验证。不能把上游 README 的目标或示例视为对任意论文的保证。
