"""One automated quality pass, bounded repairs and geometry-based PDF checks."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pymupdf as fitz

from .automated_tasks import ask_json, task_client
from .batch_translate import BatchTranslator, validate_translation
from .evidence import image_hashes
from .model_client import ModelError, terms_for, translation_messages
from .overrides import override_path
from .paperlib import ensure_prepared, file_hash, render_pages, validated_regions, write_json


def patch_tables(job, config, cache, client_factory=task_client):
    job = Path(job)
    client = client_factory(config, job, cache, "translation")
    settings = client.config.get("workflow", {})
    if not settings.get("table_cells", True):
        return {"status": "disabled", "patched_cells": 0, "warnings": []}
    cells = []
    detection_warnings = []
    with fitz.open(job / "body.pdf") as source:
        for page_index, page in enumerate(source):
            try:
                tables = page.find_tables().tables
            except Exception as error:  # noqa: BLE001 - retain a page-level detection warning and continue other pages
                detection_warnings.append(
                    {
                        "kind": "table_detection_failed",
                        "page": page_index + 1,
                        "error_type": type(error).__name__,
                    }
                )
                continue
            for table_index, table in enumerate(tables):
                rows = table.extract()
                context = " | ".join(str(cell or "") for row in rows[:2] for cell in row)[:350]
                for row_index, row in enumerate(table.rows):
                    for column, rectangle in enumerate(row.cells):
                        if (
                            rectangle is None
                            or row_index >= len(rows)
                            or column >= len(rows[row_index])
                        ):
                            continue
                        text = (rows[row_index][column] or "").strip()
                        if text and len(text) <= 180:
                            cells.append(
                                {
                                    "id": f"p{page_index + 1:04d}-table{table_index}-r{row_index}-c{column}",
                                    "page": page_index + 1,
                                    "source": text,
                                    "rect": list(rectangle),
                                    "kind": "table",
                                    "context": context,
                                }
                            )
    if len(cells) > settings.get("max_table_cells", 3000):
        raise ModelError("检测到的表格单元格超出配置上限，已停止自动修补。")
    batch = BatchTranslator(client)
    # Numeric and technical code cells are restored directly, without a model call.
    plain, linguistic = {}, []
    for cell in cells:
        text = cell["source"]
        words = re.findall(r"[A-Za-z]{2,}", text)
        if not words or all(
            word.isupper() or word in {"mm", "km", "ms", "cm", "nm", "mW", "GHz", "Hz"}
            for word in words
        ):
            plain[text] = text
        else:
            linguistic.append(cell)
    translations = {**plain, **batch.translate(linguistic, reserve=3)}
    if batch.issues:
        write_json(job / "table-issues.json", batch.issues)
        raise ModelError("表格译文自动修复未通过，已写入异常报告。")
    path = job / "translated.pdf"
    temporary = job / "translated.tables.tmp.pdf"
    font_path = Path.home() / ".cache/babeldoc/fonts/SourceHanSansCN-Regular.ttf"
    font_name = "PaperTableCN" if font_path.exists() else "china-s"
    count, warnings = 0, detection_warnings
    with fitz.open(path) as target:
        planned = {}
        for cell in cells:
            text = translations[cell["source"]]
            rect = fitz.Rect(cell["rect"])
            box = fitz.Rect(rect.x0 + 0.8, rect.y0 + 0.4, rect.x1 - 0.8, rect.y1 - 0.4)
            page = target[cell["page"] - 1]
            if font_path.exists():
                page.insert_font(fontname=font_name, fontfile=str(font_path))
            size = min(8, max(5, box.height / 2.2))
            while size >= 4.5:
                shape = page.new_shape()
                if (
                    shape.insert_textbox(
                        box, text, fontname=font_name, fontsize=size, lineheight=1.12, align=1
                    )
                    >= 0
                ):
                    planned.setdefault(cell["page"] - 1, []).append((box, text, size, cell["id"]))
                    break
                size -= 0.25
            else:
                warnings.append(
                    {"kind": "table_text_does_not_fit", "id": cell["id"], "page": cell["page"]}
                )
        for index, replacements in planned.items():
            page = target[index]
            for rect, text, size, cell_id in replacements:
                page.add_redact_annot(rect, fill=(1, 1, 1))
            page.apply_redactions(images=0, graphics=0, text=0)
            if font_path.exists():
                page.insert_font(fontname=font_name, fontfile=str(font_path))
            for rect, text, size, cell_id in replacements:
                if (
                    page.insert_textbox(
                        rect, text, fontname=font_name, fontsize=size, lineheight=1.12, align=1
                    )
                    < 0
                ):
                    raise ModelError("表格写入与预检结果不一致，停止保存。")
                count += 1
        target.save(temporary, garbage=4, deflate=True)
    temporary.replace(path)
    report = {
        "status": "automatic",
        "detected_cells": len(cells),
        "table_pages": sorted({c["page"] for c in cells}),
        "patched_cells": count,
        "warnings": warnings,
    }
    write_json(job / "table-report.json", report)
    return report


def semantic_quality(job, config, cache, client_factory=task_client):
    job = Path(job)
    records_path = job / "translation-items.json"
    if not records_path.exists():
        raise ModelError("缺少批量译文记录，不能执行自动语义抽查。")
    records = json.loads(records_path.read_text())
    settings = json.loads(Path(config).read_text())
    terms_warnings = []

    def risk(r):
        text = r["source"]
        terms = terms_for(settings, text)
        inconsistent = isinstance(terms, dict) and any(
            isinstance(value, str)
            and key.casefold() in text.casefold()
            and value not in r["translation"]
            for key, value in terms.items()
        )
        if inconsistent:
            terms_warnings.append(
                {"kind": "terminology_review", "id": r["id"], "page": r.get("page")}
            )
        return (
            int(inconsistent)
            + int(len(re.findall(r"\d+(?:\.\d+)?", text)) > 1)
            + int(
                bool(
                    re.search(
                        r"\b(?:not|without|only|less|more|significant|compared|may|caused|higher|lower|versus)\b|p\s*[<>]",
                        text,
                        re.IGNORECASE,
                    )
                )
            ),
            bool(re.search(r"\d", text)),
            len(text),
        )

    candidates = [
        r
        for r in records
        if r.get("translation")
        and (
            len(r["source"]) > 50
            or re.search(r"\d.*\d|takeover|headway|significant", r["source"], re.IGNORECASE)
        )
    ]
    candidates.sort(key=risk, reverse=True)
    chosen, chars = [], 0
    # Small output budgets also include the model's reasoning and any full corrections.
    # Bound the sample to fit that budget instead of requesting the same oversized packet twice.
    output_budget = int(
        json.loads(Path(config).read_text())
        .get("limits", {})
        .get("max_output_tokens_per_call", 4096)
    )
    sample_characters = min(
        10000,
        max(1500, output_budget),
        settings.get("limits", {}).get("max_input_characters_per_call", 24000) - 1600,
    )
    sample_items = min(10, max(1, output_budget // 1024))
    for record in candidates:
        size = len(record["source"]) + len(record["translation"])
        if chars + size <= sample_characters and len(chosen) < sample_items:
            chosen.append(record)
            chars += size
    if not chosen:
        report = {
            "checked_items": 0,
            "term_warnings": terms_warnings,
            "corrections": 0,
            "limitations": ["没有可用于有限语义抽查的段落。"],
        }
        write_json(job / "semantic-qa.json", report)
        return report
    supplied = {r["id"]: r for r in chosen}

    def validate(result):
        if set(result.get("checked_ids", [])) != set(supplied) or not isinstance(
            result.get("issues"), list
        ):
            raise ModelError("语义检查未覆盖指定条目。")
        for issue in result["issues"]:
            if issue.get("id") not in supplied or not isinstance(issue.get("reason"), str):
                raise ModelError("语义检查引用了未知条目。")
            validate_translation(supplied[issue["id"]]["source"], issue.get("corrected", ""))

    override = override_path(job, "semantic-qa")
    if override.exists():
        result = json.loads(override.read_text())
        if result.get("translation_items_sha256") != file_hash(records_path):
            raise ModelError("监督 Agent 抽查记录不对应当前译文，不能复用。")
        validate(result)
        checked_by = "监督 Agent 经原文及必要上下文核对"
    else:
        client = client_factory(config, job, cache, "quality")
        result = ask_json(
            client,
            "Check English-to-Chinese translations for material meaning errors: negation, uncertainty, comparison, units, terminology and invented statements. "
            'Do not flag stylistic preferences. Return {"checked_ids":[all input IDs],"issues":[{"id":"ID","reason":"short material error","corrected":"complete corrected Chinese text"}]}. '
            "Return an empty issues list when no material error is found. Preserve every formula placeholder and numeric value in corrections.",
            {
                "items": [
                    {"id": r["id"], "source": r["source"], "translation": r["translation"]}
                    for r in chosen
                ]
            },
            validate,
        )
        checked_by = client.name
    translation_client = client_factory(config, job, cache, "translation")
    for issue in result["issues"]:
        original = supplied[issue["id"]]["source"]
        if hasattr(translation_client, "repairs") and translation_client.repairs:
            from .model_client import digest

            key = digest(
                {
                    "scope": translation_client.scope,
                    "messages": translation_messages(translation_client.config, original),
                }
            )
            if (
                key in translation_client.repairs
                and translation_client.repairs[key] != issue["corrected"]
            ):
                raise ModelError("语义抽查与本篇已核对的修正冲突，需复核。")
        translation_client.remember(
            translation_messages(translation_client.config, original), issue["corrected"]
        )
    report = {
        "model": checked_by,
        "checked_items": len(chosen),
        "term_warnings": [
            t for t in terms_warnings if t["id"] not in {issue["id"] for issue in result["issues"]}
        ],
        "corrections": len(result["issues"]),
        "sample_characters": chars,
        "sample_character_limit": sample_characters,
        "issues": result["issues"],
        "limitations": ["这是有限样本的自动语义检查，不等于逐句独立校对。"],
    }
    write_json(job / "semantic-qa.json", report)
    return report


def final_quality(job, output):
    job = Path(job)
    state = ensure_prepared(job)
    issues = []
    blocking = set()
    review = set()
    coverage = []
    with (
        fitz.open(job / "original.pdf") as original,
        fitz.open(job / "searchable.pdf") as searchable,
        fitz.open(output) as result,
    ):
        page_count = len(original)
        if len(result) != len(original):
            raise ModelError("最终 PDF 页数不匹配。")
        refs = validated_regions(job, searchable)
        reference_pages = []
        for index, source in enumerate(original):
            page = result[index]
            if index + 1 not in state["body_pages"]:
                if (
                    source.rect != page.rect
                    or source.get_pixmap(alpha=False).samples
                    != page.get_pixmap(alpha=False).samples
                ):
                    raise ModelError("纯参考文献原页不一致。")
                reference_pages.append(index + 1)
                continue
            width, height = source.rect.width, source.rect.height
            if (
                abs(page.rect.width - (width * 2 + 12)) > 0.1
                or abs(page.rect.height - (height + 22)) > 0.1
            ):
                raise ModelError("正文页左右拼接尺寸不匹配。")
            if source.rotation or index in refs or index - 1 in refs:
                review.add(index + 1)
            # Exclude restored reference regions from both sides.
            parts = [[], []]
            for word in page.get_text("words"):
                x, y = (word[0] + word[2]) / 2, (word[1] + word[3]) / 2
                if y < 22:
                    continue
                side = int(x > width)
                at = fitz.Point(x - (width + 12 if side else 0), y - 22)
                if not any(rect.contains(at) for rect in refs.get(index, [])):
                    parts[side].append(word[4])
            left, right = map("".join, parts)
            # Scanned originals have no selectable text on the left. Use the OCR layer for coverage.
            if not left:
                left = "".join(
                    word[4]
                    for word in searchable[index].get_text("words")
                    if not any(
                        rect.contains(fitz.Point(word[0], word[1])) for rect in refs.get(index, [])
                    )
                )
            letters = len(re.findall("[A-Za-z]", left))
            chinese = len(re.findall(r"[\u3400-\u9fff]", right))
            coverage.append(
                {"page": index + 1, "source_letters": letters, "translated_han": chinese}
            )
            if letters >= 45 and (not right or (left == right and not chinese)):
                issues.append({"kind": "missing_or_duplicate_translation", "page": index + 1})
                blocking.add(index + 1)
            elif letters >= 100 and chinese < letters * 0.04:
                issues.append({"kind": "low_chinese_coverage", "page": index + 1})
            for rect in refs.get(index, []):
                target = fitz.Rect(
                    rect.x0 + width + 12, rect.y0 + 22, rect.x1 + width + 12, rect.y1 + 22
                )
                if "".join(searchable[index].get_text(clip=rect, sort=True).split()) != "".join(
                    page.get_text(clip=target, sort=True).split()
                ):
                    raise ModelError(f"第 {index + 1} 页参考文献区域未完整恢复。")
            for block in page.get_text("dict")["blocks"]:
                if block.get("type") == 0:
                    for line in block.get("lines", []):
                        bounds = fitz.Rect(line["bbox"])
                        if not (page.rect + (-2, -2, 2, 2)).contains(bounds):
                            issues.append(
                                {
                                    "kind": "text_outside_page",
                                    "page": index + 1,
                                    "bbox": list(bounds),
                                }
                            )
    table = (
        json.loads((job / "table-report.json").read_text())
        if (job / "table-report.json").exists()
        else {}
    )
    body = state["body_pages"]
    for n in table.get("table_pages", []):
        if 1 <= n <= len(body):
            review.add(body[n - 1])
    semantic = job / "semantic-qa.json"
    terms = json.loads(semantic.read_text()).get("term_warnings", []) if semantic.is_file() else []
    for warning in [*table.get("warnings", []), *terms]:
        n = warning.get("page")
        issues.append({**warning, "page": body[n - 1] if n and 1 <= n <= len(body) else None})
    review.update(issue["page"] for issue in issues if issue.get("page"))
    if review:
        render_pages(output, job / "review-pages", sorted(review), scale=1)

    report = {
        "status": "needs_review"
        if blocking
        else "automatic_pass"
        if not issues
        else "completed_with_warnings",
        "source_pages": page_count,
        "body_page_mapping_valid": True,
        "blocking_pages": sorted(blocking),
        "review_pages": sorted(review),
        "review_sha256": image_hashes(job, sorted(review)),
        "coverage": coverage,
        "reference_pages_pixel_identical": reference_pages,
        "issues": issues,
        "output_sha256": file_hash(output),
        "limitations": [
            "页面尺寸、原页和文字边界经过自动检查；这不等于人工视觉校对或全文语义证明。"
        ],
    }
    write_json(job / "qa-report.json", report)
    return report
