# 总结数据

自动流程由 `roles.summary` 配置的外部模型根据 `summary-context.json` 中的筛选正文证据生成。无需监督 Agent 再写一次总结。结构示例：

```json
{
  "keywords": ["研究对象", "关键方法", "主要发现"],
  "one_sentence": "研究使用什么方法解决什么问题，并在什么范围得到什么结果。",
  "claims": [
    {"label": "做了什么", "text": "有证据支持的研究工作。", "evidence": ["p0001-b0001"], "quote_id": "p0001-b0001-s001", "quote": "脚本按编号回填的英文原句"},
    {"label": "主要结果", "text": "仅陈述论文实际报告的结果。", "evidence": ["p0003-b0002"], "quote_id": "p0003-b0002-s001", "quote": "脚本按编号回填的英文原句"}
  ],
  "uncertainties": ["没有确切证据的事项，或 OCR 需要核对的部分。"]
}
```

示例 ID 与引句必须换成当前证据。外部模型仅返回正文块与句段编号，脚本校验编号归属并回填原句，避免模型重新抄写英文；这不证明中文结论必然得到充分支持。`complete_body_included` 为 false 时在摘要中注明仅基于筛选证据。正文参考文献已在 `prepare` 阶段按区域排除。`generated_by` 标记实际外部模型名称，`evidence_scope` 标记证据范围。
