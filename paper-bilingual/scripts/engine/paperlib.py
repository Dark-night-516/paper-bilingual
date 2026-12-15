"""Local PDF analysis, reference exclusion, evidence packets and composition."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path

import pymupdf as fitz

REFERENCE_HEADING = re.compile(
    r"^(?:(?:\d+[.\s]*|[IVX]+[.\s]+))?(references(?:\s+and\s+notes)?|bibliography|literature\s+cited)\s*[:.]?$",
    re.IGNORECASE,
)
APPENDIX_HEADING = re.compile(
    r"^(?:[\d.]+\s+)?(?:appendix(?:\s+[A-Z0-9])?|appendices|supplementary\s+(?:materials?|information)|supporting\s+information)\s*[:.]?$",
    re.IGNORECASE,
)


def atomic_text(path, text):
    path = Path(path)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, delete=False, mode="w", encoding="utf-8"
    ) as stream:
        temp = Path(stream.name)
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
    try:
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, value):
    atomic_text(path, json.dumps(value, ensure_ascii=False, indent=2))


def file_hash(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def lines_of(page):
    lines = []
    for block_id, block in enumerate(page.get_text("dict")["blocks"]):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            text = "".join(span["text"] for span in line["spans"]).strip()
            if text:
                lines.append({"text": text, "bbox": list(line["bbox"]), "block": block_id})
    mid = page.rect.width / 2
    right = [line for line in lines if line["bbox"][0] >= mid - 4]
    left = [line for line in lines if line["bbox"][2] < mid + 16]
    two_columns = len(right) >= 4 and len(left) >= 4
    # A table can create apparent left/right columns above a full-width article.
    lower_wide = [
        line
        for line in lines
        if line["bbox"][1] > page.rect.height * 0.35
        and line["bbox"][2] - line["bbox"][0] > page.rect.width * 0.6
        and len(line["text"]) > 60
    ]
    lower_characters = sum(
        len(line["text"]) for line in lines if line["bbox"][1] > page.rect.height * 0.35
    )
    if (
        len(lower_wide) >= 4
        and sum(len(line["text"]) for line in lower_wide) > lower_characters * 0.5
    ):
        two_columns = False
    if two_columns:
        # Full-width title/abstract material precedes the first actual column.
        spanning = [l for l in lines if l["bbox"][0] < mid - 4 and l["bbox"][2] > mid + 16]
        span_end = max(
            (l["bbox"][3] for l in spanning if l["bbox"][1] < page.rect.height * 0.35), default=0
        )
        for line in lines:
            line["column"] = (
                0 if line["bbox"][1] <= span_end else (1 if line["bbox"][0] < mid - 4 else 2)
            )
        lines.sort(key=lambda l: (l["column"], l["bbox"][1], l["bbox"][0]))
    else:
        for line in lines:
            line["column"] = 0
        lines.sort(key=lambda l: (l["bbox"][1], l["bbox"][0]))
    return lines, two_columns


def range_regions(page, lines, start, end, two_columns):
    selected = lines[start:end]
    if not selected:
        return []
    if not two_columns:
        y1 = (
            min(lines[end]["bbox"][1] - 1, max(line["bbox"][3] for line in selected) + 1)
            if end < len(lines)
            else page.rect.height
        )
        return [[0, max(0, selected[0]["bbox"][1] - 1), page.rect.width, y1]]
    regions = []
    for column in sorted({line["column"] for line in selected}):
        group = [line for line in selected if line["column"] == column]
        x0, x1 = (
            (0, page.rect.width)
            if column == 0
            else (
                (0, page.rect.width / 2) if column == 1 else (page.rect.width / 2, page.rect.width)
            )
        )
        stop = (
            min(lines[end]["bbox"][1] - 1, max(line["bbox"][3] for line in group) + 1)
            if end < len(lines) and lines[end]["column"] == column
            else page.rect.height
        )
        regions.append([x0, max(0, group[0]["bbox"][1] - 1), x1, stop])
    return regions


def detect_references(doc):
    active = False
    found = []
    regions = []
    excerpts = []
    ended = False
    for page_index, page in enumerate(doc):
        lines, columns = lines_of(page)
        start = 0
        if not active:
            candidates = [(i, l) for i, l in enumerate(lines) if REFERENCE_HEADING.match(l["text"])]
            if not candidates:
                continue
            start, heading = candidates[0]
            active = True
            found.append(
                {"page": page_index + 1, "heading": heading["text"], "bbox": heading["bbox"]}
            )
            excerpts.append(
                {
                    "page": page_index + 1,
                    "before": [l["text"] for l in lines[max(0, start - 5) : start]],
                    "after": [l["text"] for l in lines[start : start + 10]],
                }
            )
        end = next(
            (i for i in range(start + 1, len(lines)) if APPENDIX_HEADING.match(lines[i]["text"])),
            len(lines),
        )
        # An appendix may also start at the top of the next page.
        if start == 0 and lines and APPENDIX_HEADING.match(lines[0]["text"]):
            end = 0
        if end == 0:
            ended = True
            break
        for rect in range_regions(page, lines, start, end, columns):
            regions.append({"page": page_index + 1, "rect": rect})
        if not lines and active:
            regions.append({"page": page_index + 1, "rect": list(page.rect)})
        if end < len(lines):
            ended = True
            break
    return {
        "confirmed": False,
        "no_references": False,
        "regions": regions,
        "candidates": found,
        "boundary_excerpt": excerpts,
        "appendix_boundary_detected": ended,
        "review_note": "需由监督 Agent 结合页图和上下文核对，确认后将 confirmed 设为 true。未发现标题不代表没有参考文献。",
    }


def inspect_pdf(source, job, ocr="auto", resume=False):
    source, job = Path(source).resolve(), Path(job).resolve()
    if job.exists() and any(job.iterdir()) and not resume:
        raise ValueError("任务目录非空，请使用新目录；已有任务可直接继续 prepare/translate。")
    job.mkdir(parents=True, exist_ok=True)
    if (job / "original.pdf").exists() and file_hash(source) != file_hash(job / "original.pdf"):
        raise ValueError("任务目录属于其他源文件，拒绝混用。")
    if source != (job / "original.pdf").resolve():
        shutil.copy2(source, job / "original.pdf")
    with fitz.open(source) as doc:
        if doc.needs_pass:
            raise ValueError("PDF 已加密，请提供可正常读取的文件。")
        for page in doc:
            if page.rotation:
                page.remove_rotation()
        suspect = []
        for i, page in enumerate(doc):
            text = page.get_text().strip()
            bad = text.count("\ufffd") / max(1, len(text)) > 0.05
            image_coverage = sum(
                (fitz.Rect(item["bbox"]) & page.rect).get_area() for item in page.get_image_info()
            ) / max(1, page.rect.get_area())
            vector_text = not text and len(page.get_drawings()) > 80
            if (
                ocr == "always"
                or bad
                or vector_text
                or (len(re.sub(r"\s", "", text)) < 40 and image_coverage > 0.3)
            ):
                suspect.append(i)
        ocr_notes = []
        if suspect and ocr == "never":
            raise ValueError(f"第 {[i + 1 for i in suspect]} 页可能需要 OCR；请启用 --ocr auto。")
        if suspect:
            from .native_ocr import add_searchable_text, recognize_page

            for i in suspect:
                page = doc[i]
                observations = recognize_page(page)
                if not observations:
                    raise ValueError(f"第 {i + 1} 页 OCR 未提取到文字，需核对原页。")
                add_searchable_text(page, observations)
                low = sum(1 for item in observations if item["confidence"] < 0.6)
                ocr_notes.append(
                    {"page": i + 1, "lines": len(observations), "low_confidence_lines": low}
                )
        doc.save(job / "searchable.pdf", garbage=4, deflate=True)
    with fitz.open(job / "searchable.pdf") as doc:
        reference_map = detect_references(doc)
        reference_map["source_sha256"] = file_hash(job / "original.pdf")
        write_json(job / "references.json", reference_map)
        analysis = {
            "source": str(source),
            "source_sha256": reference_map["source_sha256"],
            "pages": len(doc),
            "ocr_pages": ocr_notes,
            "reference_candidates": reference_map["candidates"],
            "status": "needs_reference_review",
            "job": str(job),
        }
        write_json(job / "analysis.json", analysis)
    return analysis


def validated_regions(job, doc):
    refmap = json.loads((job / "references.json").read_text())
    if refmap.get("source_sha256") != file_hash(job / "original.pdf"):
        raise ValueError("参考文献区域与当前源文件不匹配。")
    if not refmap.get("confirmed"):
        raise ValueError(
            "请先核对 references.json 的候选区域与页图，由监督 Agent 确认后设置 confirmed=true。"
        )
    if not refmap.get("regions") and not refmap.get("no_references"):
        raise ValueError("没有参考文献区域时，需明确设置 no_references=true。")
    mapping = {}
    for item in refmap["regions"]:
        page_index = int(item["page"]) - 1
        if page_index < 0 or page_index >= len(doc):
            raise ValueError("参考文献页码越界。")
        rect = fitz.Rect(item["rect"])
        if rect.is_empty or rect.is_infinite or not doc[page_index].rect.contains(rect):
            raise ValueError("参考文献区域必须是页面内的有效矩形。")
        mapping.setdefault(page_index, []).append(rect)
    return mapping


def in_reference(bbox, regions):
    rect = fitz.Rect(bbox)
    return any((rect & region).get_area() / max(1, rect.get_area()) > 0.25 for region in regions)


def prepare(job):
    job = Path(job).resolve()
    with fitz.open(job / "searchable.pdf") as doc:
        refs = validated_regions(job, doc)
        chunks = []
        body_pages = []
        page_lines = [lines_of(p)[0] for p in doc]
        repeating = Counter()
        for p, lines in zip(doc, page_lines):
            repeating.update(
                {
                    re.sub(r"\d+", "#", l["text"])
                    for l in lines
                    if l["bbox"][1] < 36 or l["bbox"][3] > p.rect.height - 36
                }
            )
        for i, page in enumerate(doc):
            regions = refs.get(i, [])
            fully_refs = any(region.get_area() > page.rect.get_area() * 0.97 for region in regions)
            lines = [l for l in page_lines[i] if not in_reference(l["bbox"], regions)]
            # Reference continuation pages often have only a header above the first entry.
            meaningful = [
                l
                for l in lines
                if 28 < l["bbox"][1] < page.rect.height - 28 and not l["text"].isdigit()
            ]
            if fully_refs or (regions and not meaningful):
                continue
            body_pages.append(i + 1)
            groups = []
            for line in lines:
                key = re.sub(r"\d+", "#", line["text"])
                if (line["bbox"][1] < 36 or line["bbox"][3] > page.rect.height - 36) and repeating[
                    key
                ] >= max(2, len(doc) // 2):
                    continue
                if (
                    groups
                    and groups[-1][0]["block"] == line["block"]
                    and groups[-1][0]["column"] == line["column"]
                    and sum(len(x["text"]) for x in groups[-1]) < 6000
                ):
                    groups[-1].append(line)
                else:
                    groups.append([line])
            for n, group in enumerate(groups):
                text = "\n".join(line["text"] for line in group)
                rect = fitz.Rect(group[0]["bbox"])
                for line in group[1:]:
                    rect |= fitz.Rect(line["bbox"])
                chunks.append(
                    {
                        "id": f"p{i + 1:04d}-b{n + 1:04d}",
                        "page": i + 1,
                        "bbox": list(rect),
                        "text": text,
                    }
                )
        if not body_pages or not chunks:
            raise ValueError("未提取到正文，请检查 OCR 和参考文献边界。")
        body = fitz.open()
        for page_no in body_pages:
            body.insert_pdf(doc, from_page=page_no - 1, to_page=page_no - 1)
            page = body[-1]
            for rect in refs.get(page_no - 1, []):
                page.add_redact_annot(rect, fill=(1, 1, 1))
            if refs.get(page_no - 1):
                page.apply_redactions(images=2, graphics=1, text=0)
        body.save(job / "body.pdf", garbage=4, deflate=True)
        body.close()
    (job / "body.jsonl").write_text(
        "".join(json.dumps(c, ensure_ascii=False) + "\n" for c in chunks)
    )
    state = {
        "body_pages": body_pages,
        "chunks": len(chunks),
        "source_sha256": file_hash(job / "original.pdf"),
        "reference_map_sha256": file_hash(job / "references.json"),
        "input_characters": sum(len(c["text"]) for c in chunks),
    }
    write_json(job / "prepared.json", state)
    packet = summary_packet(chunks)
    write_json(job / "summary-context.json", packet)
    return {**state, "summary_context": str(job / "summary-context.json"), "status": "prepared"}


def summary_packet(chunks, max_characters=16000):
    # Extractive selection only: no extra model call, no translated text in agent context.
    section = "front"
    weighted = []
    for chunk in chunks:
        first = chunk["text"].splitlines()[0].strip()
        stripped = re.sub(r"^[\d.]+\s*", "", first).lower()
        if len(first) < 100:
            for label in (
                "abstract",
                "introduction",
                "methods",
                "methodology",
                "results",
                "discussion",
                "conclusions",
                "conclusion",
                "limitations",
            ):
                if stripped == label or stripped.startswith(label + ":"):
                    section = label
                    break
        score = {
            "abstract": 8,
            "conclusion": 8,
            "conclusions": 8,
            "results": 6,
            "limitations": 6,
            "methods": 4,
            "methodology": 4,
        }.get(section, 2)
        if chunk["page"] == 1:
            score += 2
        if re.search(
            r"\b(we (?:propose|develop|demonstrate|introduce|find)|our (?:method|approach)|outperform|limitation|significan\w*|accuracy|compared with)\b",
            chunk["text"],
            re.IGNORECASE,
        ):
            score += 3
        weighted.append((score, chunk))
    selected, used = [], 0
    for score, chunk in sorted(weighted, key=lambda item: -item[0]):
        if used + len(chunk["text"]) <= max_characters:
            selected.append(chunk)
            used += len(chunk["text"])
    selected.sort(key=lambda c: c["id"])
    return {
        "selection": "local extractive ranking; this is not a whole-paper summary",
        "complete_body_included": len(selected) == len(chunks),
        "selected_characters": used,
        "total_body_characters": sum(len(c["text"]) for c in chunks),
        "chunks": selected,
        "instruction": "只总结有证据的研究对象、方法、结果，给出 3-5 个关键词和一句话概括。关键结论标注页码和块 ID。信息不足时读取 body.jsonl 中相关块；无确切信息时明确标注。",
    }


def ensure_prepared(job):
    job = Path(job)
    state = json.loads((job / "prepared.json").read_text())
    if state["source_sha256"] != file_hash(job / "original.pdf") or state[
        "reference_map_sha256"
    ] != file_hash(job / "references.json"):
        raise ValueError("源文件或参考文献区域已改变，请重新运行 prepare。")
    return state


def subtract_rect(rect, cut):
    overlap = rect & cut
    if overlap.is_empty:
        return [rect]
    return [
        piece
        for piece in [
            fitz.Rect(rect.x0, rect.y0, rect.x1, overlap.y0),
            fitz.Rect(rect.x0, overlap.y1, rect.x1, rect.y1),
            fitz.Rect(rect.x0, overlap.y0, overlap.x0, overlap.y1),
            fitz.Rect(overlap.x1, overlap.y0, rect.x1, overlap.y1),
        ]
        if not piece.is_empty
    ]


def compose(job, translated_pdf, output):
    job, translated_pdf, output = Path(job), Path(translated_pdf), Path(output)
    state = ensure_prepared(job)
    if output.resolve() in {
        (job / "original.pdf").resolve(),
        (job / "searchable.pdf").resolve(),
        translated_pdf.resolve(),
    }:
        raise ValueError("输出不能覆盖源文件或译文输入。")
    with (
        fitz.open(job / "original.pdf") as original,
        fitz.open(job / "searchable.pdf") as normalized,
        fitz.open(translated_pdf) as translated,
    ):
        page_count = len(original)
        if len(translated) != len(state["body_pages"]):
            raise ValueError("译文页数与正文页数不匹配，拒绝错误拼接。")
        refs = validated_regions(job, normalized)
        body_map = {page_no: index for index, page_no in enumerate(state["body_pages"])}
        # Finish all source-document mutations before show_pdf_page caches a graft map.
        for page_no, index in body_map.items():
            target = translated[index]
            work_page = normalized[page_no - 1]
            if (
                abs(work_page.rect.width - target.rect.width) > 2
                or abs(work_page.rect.height - target.rect.height) > 2
            ):
                raise ValueError(f"第 {page_no} 页译文尺寸改变，参考文献区域无法可靠恢复。")
            restored = []
            for region in refs.get(page_no - 1, []):
                pending = [region]
                for prior in restored:
                    pending = [
                        piece for rectangle in pending for piece in subtract_rect(rectangle, prior)
                    ]
                restored.extend(pending)
            # A column mask can bisect page numbers or full-width licensing footers.
            # Merge overlapping footer boxes so every glyph is restored only once.
            footer_boxes = []
            for line in lines_of(work_page)[0]:
                rect = fitz.Rect(line["bbox"])
                footer_text = line["text"].strip()
                if rect.y0 > work_page.rect.height - 55 and (
                    re.fullmatch(r"\d+", footer_text)
                    or re.match(
                        r"(?:Authorized licensed use|IEEE Intelligent.*magazine)",
                        footer_text,
                        re.IGNORECASE,
                    )
                ):
                    footer = (rect + (-2, -2, 2, 2)) & work_page.rect
                    overlapping = [other for other in footer_boxes if other.intersects(footer)]
                    for other in overlapping:
                        footer |= other
                        footer_boxes.remove(other)
                    footer_boxes.append(footer)
            for footer in footer_boxes:
                if any(region.contains(footer) for region in restored):
                    continue
                pieces = [piece for region in restored for piece in subtract_rect(region, footer)]
                restored = pieces + [footer]
            for rect in restored:
                target.add_redact_annot(rect, fill=(1, 1, 1))
            if restored:
                target.apply_redactions(images=2, graphics=1, text=0)
                for rect in restored:
                    target.show_pdf_page(rect, normalized, page_no - 1, clip=rect)
        out = fitz.open()
        for i, source in enumerate(original):
            if i + 1 not in body_map:
                out.insert_pdf(original, from_page=i, to_page=i)
                continue
            index = body_map[i + 1]
            width, height = source.rect.width, source.rect.height
            page = out.new_page(width=width * 2 + 12, height=height + 22)
            page.show_pdf_page(fitz.Rect(0, 22, width, height + 22), original, i)
            page.show_pdf_page(
                fitz.Rect(width + 12, 22, width * 2 + 12, height + 22), translated, index
            )
            page.insert_text(
                (10, 14), f"ENGLISH | original p.{i + 1}", fontsize=8, color=(0.32, 0.35, 0.4)
            )
            page.insert_text(
                (width + 22, 14),
                f"CHINESE | translated p.{i + 1}",
                fontsize=8,
                color=(0.32, 0.35, 0.4),
            )
            page.draw_line(
                (width + 6, 22), (width + 6, height + 22), color=(0.83, 0.85, 0.88), width=0.5
            )
        out.set_metadata(
            {
                "title": "Bilingual academic paper",
                "creator": "paper-bilingual",
                "subject": "Original left, Chinese translation right; references retained untranslated",
            }
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        out.save(output, garbage=4, deflate=True)
        out.close()
    return {"output": str(output.resolve()), "pages": page_count, "status": "composed"}


def render_pages(pdf, output_dir, pages, scale=1.2):
    output_dir = Path(output_dir)
    if output_dir.is_symlink():
        raise ValueError("拒绝向链接目录渲染页图。")
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    with fitz.open(pdf) as doc:
        for page_no in pages:
            if not 1 <= page_no <= len(doc):
                raise ValueError("渲染页码越界。")
            path = output_dir / f"page-{page_no:04d}.png"
            if path.is_symlink():
                raise ValueError("拒绝覆盖链接页图。")
            pix = doc[page_no - 1].get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            with tempfile.NamedTemporaryFile(dir=output_dir, delete=False) as stream:
                temp = Path(stream.name)
                try:
                    stream.write(pix.tobytes("png"))
                    stream.flush()
                    temp.replace(path)
                finally:
                    temp.unlink(missing_ok=True)
            paths.append(str(path.resolve()))
    return paths
