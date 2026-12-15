"""Render an evidence-grounded summary without another model request."""

import json
import shutil
from pathlib import Path

import pymupdf as fitz

from .paperlib import ensure_prepared


def make_summary(job, source):
    job, source = Path(job).resolve(), Path(source).resolve()
    state = ensure_prepared(job)
    data = json.loads(source.read_text())
    if (
        not data.get("one_sentence")
        or not isinstance(data.get("keywords"), list)
        or not 3 <= len(data["keywords"]) <= 5
    ):
        raise ValueError("总结需包含 one_sentence 与 3-5 个 keywords。")
    chunks = {
        c["id"]: c
        for c in (json.loads(line) for line in (job / "body.jsonl").read_text().splitlines())
    }
    claims = data.get("claims", [])
    if not claims:
        raise ValueError("总结需提供 claims 及对应的正文 evidence 块 ID。")
    for claim in claims:
        if (
            not claim.get("text")
            or not claim.get("evidence")
            or any(block not in chunks for block in claim["evidence"])
        ):
            raise ValueError("总结结论缺少有效正文证据 ID；参考文献不能作为本工具总结证据。")
    paragraphs = [
        ("论文速读", 20),
        ("关键词：" + " · ".join(data["keywords"]), 11),
        (data["one_sentence"], 12),
    ]
    for claim in claims:
        evidence = "；".join(f"原文第 {chunks[c]['page']} 页，{c}" for c in claim["evidence"])
        paragraphs.extend(
            [(claim.get("label", "研究内容"), 12), (claim["text"], 11), ("依据：" + evidence, 8)]
        )
    if data.get("uncertainties"):
        paragraphs.extend([("待核实事项", 12), ("\n".join(data["uncertainties"]), 10)])
    author = data.get("generated_by", "当前监督 Agent")
    paragraphs.append((f"本摘要由{author}生成。证据编号指向提取的英文正文。", 8))
    markdown = "\n\n".join(text for text, size in paragraphs)
    (job / "summary.md").write_text(markdown)
    if source != job / "summary.json":
        shutil.copy2(source, job / "summary.json")
    doc = fitz.open()
    page = None
    y = 0
    font_path = Path.home() / ".cache/babeldoc/fonts/SourceHanSansCN-Regular.ttf"
    font = fitz.Font(fontfile=str(font_path)) if font_path.exists() else fitz.Font("china-s")
    font_name = "PaperSummaryCN" if font_path.exists() else "china-s"

    def next_page():
        page = doc.new_page(width=595, height=842)
        if font_path.exists():
            page.insert_font(fontname=font_name, fontfile=str(font_path))
        page.draw_line((44, 36), (551, 36), color=(0.15, 0.38, 0.48), width=2)
        page.insert_text((44, 817), f"PAPER NOTES | {len(doc)}", fontsize=8, color=(0.4, 0.4, 0.4))
        return page, 64

    for text, size in paragraphs:
        if page is None:
            page, y = next_page()
        line = ""
        for character in text + "\n":
            if character == "\n" or font.text_length(line + character, fontsize=size) > 500:
                if y + size * 1.7 > 790:
                    page, y = next_page()
                page.insert_text(
                    (44, y), line, fontname=font_name, fontsize=size, color=(0.12, 0.17, 0.22)
                )
                y += size * 1.7
                line = "" if character == "\n" else character
            else:
                line += character
        y += 10
    doc.set_metadata({"title": "论文速读", "creator": "paper-bilingual / 监督 Agent"})
    doc.save(job / "summary.pdf", garbage=4, deflate=True)
    doc.close()
    return {
        "summary_pdf": str(job / "summary.pdf"),
        "summary_markdown": str(job / "summary.md"),
        "source_sha256": state["source_sha256"],
        "evidence_ids_validated": True,
        "note": "脚本仅校验证据 ID 存在，结论是否受证据支持仍由监督 Agent 核对。",
    }
