"""Skip verified existing Chinese translations before spending translation tokens."""

from __future__ import annotations

import json
import re
import urllib.parse
from pathlib import Path

import pymupdf as fitz

from .batch_catalog import normalized
from .overrides import override_path
from .paperlib import file_hash, write_json


def local_file(getter, key):
    value = getter(f"items/{urllib.parse.quote(key)}/file/view/url")
    url = value if isinstance(value, str) else value.get("url", "")
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != "file" or parsed.netloc not in {"", "localhost"}:
        raise ValueError("附件没有可读取的本机文件。")
    path = Path(urllib.parse.unquote(parsed.path)).resolve()
    if not path.is_file():
        raise ValueError("附件文件不存在。")
    return path


def translation_evidence(path, source_sha):
    if file_hash(path) == source_sha:
        return None
    with fitz.open(path) as doc:
        if doc.needs_pass or not len(doc):
            return None
        pages = sorted({0, len(doc) // 3, len(doc) // 2})
        samples = [page.get_text() for page in (doc[i] for i in pages)]
        chinese = [len(re.findall(r"[\u3400-\u9fff]", text)) for text in samples]
        latin = sum(len(re.findall(r"[A-Za-z]", text)) for text in samples)
        if sum(chinese) < 180 or sum(n >= 50 for n in chinese) < min(2, len(pages)):
            return None
        return {
            "pages": len(doc),
            "sample_chinese_characters": sum(chinese),
            "sample_latin_characters": latin,
            "translation_form": "双语或含英文的中文译文" if latin > 300 else "中文译文",
        }


def canonical(text):
    return re.sub(r"[\W_]", "", normalized(text))


def tags(row):
    return {t.get("tag") for t in row["data"].get("tags", [])}


def correspondence(source, path, parent, child, sha, stored):
    if f"paper-bilingual:pair:{sha}:{stored}" in tags(child):
        return "原文与译文双哈希标记"
    with fitz.open(path) as candidate:
        if len(candidate) == len(source):
            matches = 0
            for n in sorted({0, len(source) // 3, len(source) // 2, 2 * len(source) // 3}):
                page = candidate[n]
                left = page.rect
                if left.width < source[n].rect.width * 1.8:
                    continue
                left.x1 /= 2
                a = canonical(source[n].get_text(sort=True))
                b = canonical(page.get_text(clip=left, sort=True))
                right = page.get_text(clip=fitz.Rect(left.x1, 0, page.rect.width, page.rect.height))
                if (
                    len(a) >= 80
                    and a[:80] in b
                    and a[len(a) // 2 : len(a) // 2 + 35] in b
                    and re.search(r"[\u3400-\u9fff]", right)
                ):
                    matches += 1
            if matches >= min(2, len(source)):
                return "双语左栏正文及右栏中文抽样匹配"
        # Unmarked standalone translations need content anchors, even on the right parent.
        text = "\n".join(candidate[i].get_text() for i in range(min(2, len(candidate))))
        doi = parent["data"].get("DOI", "").lower().removeprefix("https://doi.org/")
        title = canonical(parent["data"].get("title", ""))
        if (len(title) >= 18 and title in canonical(text)) or (doi and doi in text.lower()):

            def values(doc):
                return set(
                    re.findall(
                        r"(?<!\d)\d+\.\d+(?!\d)",
                        "\n".join(doc[i].get_text() for i in range(min(15, len(doc)))),
                    )
                )

            if len(values(candidate) & values(source)) >= 3 and len(candidate) >= len(source) * 0.6:
                return "译文题名或 DOI 与多项小数值匹配"
    return None


def find_existing(document, rows, getter, *, searchable=None, decisions=None):
    document.pop("duplicate_review", None)
    sha = document["source_sha256"]
    with fitz.open(searchable or document["source"]) as source:
        front = "\n".join(
            source[i].get_text() + "\n" + source[i].get_text(sort=True)
            for i in range(min(2, len(source)))
        )
        front_key = canonical(front)
        dois = {v.rstrip(".,;)").lower() for v in re.findall(r"10\.\d{4,9}/[^\s<>]+", front)}
        source_tag = "paper-bilingual:source:" + sha
        original_tag = "paper-bilingual:original:" + sha
        tagged_parents = {
            row["data"].get("parentItem")
            for row in rows
            if not row["data"].get("deleted") and original_tag in tags(row)
        }
        matches = []
        for row in rows:
            data = row["data"]
            if data.get("itemType") in {"attachment", "note", "annotation"} or data.get("deleted"):
                continue
            title = canonical(data.get("title", ""))
            doi = data.get("DOI", "").strip().lower().removeprefix("https://doi.org/")
            if (
                source_tag in tags(row)
                or row["key"] in tagged_parents
                or doi in dois
                or (len(title) >= 12 and title in front_key)
            ):
                matches.append(row)
        if not matches:
            return None
        if len(matches) > 1:
            document["duplicate_review"] = "父条目身份线索冲突：" + ", ".join(
                r["key"] for r in matches
            )
            return None
        parent = matches[0]
        doi = parent["data"].get("DOI", "").strip().lower().removeprefix("https://doi.org/")
        paths = []
        for child in rows:
            data = child["data"]
            if (
                data.get("parentItem") != parent["key"]
                or data.get("itemType") != "attachment"
                or data.get("contentType") != "application/pdf"
                or data.get("deleted")
            ):
                continue
            try:
                path = local_file(getter, child["key"])
                paths.append((child, path, file_hash(path)))
            except (OSError, ValueError):
                continue
        same = any(h == sha for _, _, h in paths)
        if doi and dois and doi not in dois and not same:
            document["duplicate_review"] = "原文 DOI 与父条目不一致，需核实。"
            return None
        if not (same or doi in dois or source_tag in tags(parent)):
            if paths:
                document["duplicate_review"] = "仅有题名匹配，缺少来源证据。"
            return None
        for child, path, stored in paths:
            try:
                evidence = translation_evidence(path, sha)
                if not evidence:
                    continue
                proof = correspondence(source, path, parent, child, sha, stored)
            except (ValueError, RuntimeError, OSError):
                continue
            if not proof:
                decision = (decisions or {}).get(child["key"], {})
                if (
                    decision.get("source_sha256") == sha
                    and decision.get("sha256") == stored
                    and decision.get("parent_key") == parent["key"]
                    and decision.get("reason")
                ):
                    if decision.get("translation") is False:
                        continue
                    if decision.get("translation") is True:
                        proof = "监督 Agent 核对：" + str(decision["reason"])[:300]
                if not proof:
                    document["duplicate_review"] = (
                        f"附件 {child['key']} 有中文但未确认对应关系，需核对。"
                    )
                    continue
            document.pop("duplicate_review", None)
            return {
                "parent_key": parent["key"],
                "parent_title": parent["data"].get("title", ""),
                "translation_key": child["key"],
                "path": str(path),
                "sha256": stored,
                "identity": "原文 SHA-256 一致" if same else "DOI 或来源标记匹配",
                "correspondence": proof,
                **evidence,
            }
    return None


def check_existing(batch, getter=None, rows=None):
    from .batch_workflow import batch_lock

    with batch_lock(batch):
        return _check_existing(batch, getter, rows)


def _check_existing(batch, getter=None, rows=None):
    from .batch_workflow import api_get, language_for_job, load_state, now, save_state, write_report

    getter = getter or api_get
    batch = Path(batch).resolve()
    state = load_state(batch)
    if rows is None:
        rows, start = [], 0
        while True:
            page = getter(f"items?limit=100&start={start}")
            rows.extend(page)
            if len(page) < 100:
                break
            start += 100
    write_json(batch / "temp/zotero-inventory.json", rows)
    for document in state["documents"]:
        if document["status"] in {"ready", "skipped_existing"} or document.get("product"):
            continue
        job = batch / "temp" / document["id"]
        job.mkdir(exist_ok=True)
        document.pop("duplicate_review", None)
        try:
            if file_hash(document["source"]) != document["source_sha256"]:
                raise ValueError("输入文件发生变化。")
            with fitz.open(document["source"]) as src:
                sparse = not any(
                    len(src[i].get_text().strip()) > 40 for i in range(min(2, len(src)))
                )
            if sparse:
                document["language"] = language_for_job(document, job, state["config"])
            else:
                from .batch_catalog import detect_language

                try:
                    document["language"] = detect_language(document["source"])
                except RuntimeError:
                    pass
            if document.get("language") == "zh":
                continue
            decisions = override_path(job, "duplicate")
            searchable = job / "searchable.pdf"
            existing = find_existing(
                document,
                rows,
                getter,
                searchable=searchable if searchable.is_file() else None,
                decisions=json.loads(decisions.read_text()) if decisions.exists() else None,
            )
        except (OSError, ValueError, RuntimeError) as error:
            document["duplicate_review"] = str(error)
            existing = None
        if document.get("duplicate_review"):
            document.update(status="failed", stage="duplicate_check")
            if (
                not document["errors"]
                or document["errors"][-1]["message"] != document["duplicate_review"]
            ):
                document["errors"].append({"at": now(), "message": document["duplicate_review"]})
        elif document.get("stage") == "duplicate_check":
            document.update(status="pending", stage="language")
        if existing:
            document.update(status="skipped_existing", existing_translation=existing)
    save_state(batch, state)
    write_report(batch, state, final=False)
    return {"skipped_existing": sum(d["status"] == "skipped_existing" for d in state["documents"])}


def verify_existing(document, getter):
    existing = document["existing_translation"]
    if file_hash(document["source"]) != document["source_sha256"] or not existing.get(
        "correspondence"
    ):
        raise ValueError("缺少可靠译文对应证据，请重新查重。")
    parent = getter("items/" + existing["parent_key"])["data"]
    attachment = getter("items/" + existing["translation_key"])["data"]
    if (
        parent.get("deleted")
        or attachment.get("deleted")
        or attachment.get("parentItem") != existing["parent_key"]
    ):
        raise ValueError("已存在的译文或父条目发生变化。")
    path = local_file(getter, existing["translation_key"])
    if (
        path != Path(existing["path"])
        or file_hash(path) != existing["sha256"]
        or not translation_evidence(path, document["source_sha256"])
    ):
        raise ValueError("已存在译文不可读取或内容已改变，不能记为成功跳过。")
    return {"status": "existing_verified", **existing}
