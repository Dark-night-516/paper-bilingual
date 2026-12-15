"""Agent-supervised batches, native Zotero imports, and verified temporary cleanup."""

from __future__ import annotations

import fcntl
import json
import os
import re
import shutil
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import VERSION
from .automatic_run import run
from .evidence import completed_quality, restore_images
from .batch_catalog import catalog, detect_language
from .model_client import load_config
from .paperlib import atomic_text, file_hash, inspect_pdf, write_json

REPORT = "任务处理总结.md"
OWNER = ".paper-bilingual-owner.json"


@contextmanager
def batch_lock(batch):
    # Lock the directory itself so initialization and removal of temp are covered.
    batch = Path(batch).resolve()
    batch.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle = os.open(batch, os.O_RDONLY)
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("批次正在运行，请等待当前操作结束。") from None
        marker = batch / ".zotero-operation"
        # A Python owner cannot still be running after we acquire its directory lock.
        # Zotero uses an empty marker, which must never be taken over automatically.
        owner = marker / "python.lock"
        if (
            not marker.is_symlink()
            and owner.is_file()
            and not owner.is_symlink()
            and owner.read_text() == str(batch)
        ):
            owner.unlink()
            marker.rmdir()
        try:
            marker.mkdir(mode=0o700)
        except FileExistsError:
            raise ValueError("批次写入或导入尚未结束，请先核对 .zotero-operation。") from None
        try:
            owner.write_text(str(batch))
            yield
        finally:
            owner.unlink(missing_ok=True)
            marker.rmdir()
    finally:
        os.close(handle)


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def load_state(batch):
    batch = Path(batch).resolve()
    temp = batch / "temp"
    state = json.loads((temp / "batch-state.json").read_text())
    owner = json.loads((temp / OWNER).read_text())
    if temp.is_symlink() or owner != {"batch_id": state["batch_id"], "batch_dir": str(batch)}:
        raise ValueError("临时目录归属不匹配，拒绝继续或清理。")
    if file_hash(state["config"]) != state["config_sha256"]:
        raise ValueError("本批次模型配置发生变化，不能默默重置用量或切换模型。")
    for d in state["documents"]:
        if (temp / d["id"]).is_symlink():
            raise ValueError("任务目录包含符号链接。")
        if not re.fullmatch("[a-f0-9]{64}", d["id"]) or d["id"] != d["source_sha256"]:
            raise ValueError("批次任务标识无效。")
    return state


def save_state(batch, state):
    write_json(Path(batch) / "temp/batch-state.json", state)


def reconfigure(batch, config):
    with batch_lock(batch):
        return _reconfigure(batch, config)


def _reconfigure(batch, config):
    """Apply an explicitly requested provider correction without resetting budgets."""
    batch, config = Path(batch).resolve(), Path(config).resolve()
    state = load_state(batch)
    old, _, _ = load_config(state["config"])
    new, _, _ = load_config(config)
    defaults = {
        "max_requests_per_document": 300,
        "max_input_characters_per_document": 1200000,
        "max_input_characters_per_call": 24000,
        "max_output_tokens_per_call": 4096,
    }
    for key, default in defaults.items():
        if new.get("limits", {}).get(key, default) > old.get("limits", {}).get(key, default):
            raise ValueError("接口修正不能顺便提高请求或费用相关上限。")
    state.setdefault("config_changes", []).append(
        {
            "at": now(),
            "previous_config": state["config"],
            "previous_sha256": state["config_sha256"],
            "new_config": str(config),
            "new_sha256": file_hash(config),
            "budgets_preserved": True,
        }
    )
    state.update(config=str(config), config_sha256=file_hash(config), phase="needs_codex_recovery")
    state.pop("halt_reason", None)
    save_state(batch, state)
    return {"status": "reconfigured", "budgets_preserved": True, "config": str(config)}


def input_files(source, batch, recursive):
    if source.is_file():
        candidates = [source] if source.suffix.lower() == ".pdf" else []
    elif source.is_dir():
        candidates = sorted(
            p.resolve()
            for p in (source.rglob("*") if recursive else source.iterdir())
            if p.is_file() and p.suffix.lower() == ".pdf" and not p.resolve().is_relative_to(batch)
        )
    else:
        raise ValueError("输入 PDF 或文件夹不存在。")
    if not candidates:
        raise ValueError("输入中没有 PDF。")
    return candidates


def initialize(source, config, batch, root_collection, recursive):
    source, config, batch = Path(source).resolve(), Path(config).resolve(), Path(batch).resolve()
    if (batch / "temp/batch-state.json").exists():
        state = load_state(batch)
        if state["input"] != str(source) or state["config_sha256"] != file_hash(config):
            raise ValueError("批次目录的输入或配置不同，请使用新批次目录。")
        return state
    if batch.exists() and any(p.name != ".zotero-operation" for p in batch.iterdir()):
        raise ValueError("批次目录非空且无有效状态，拒绝混用或删除已有文件。")
    if source == batch or source.is_relative_to(batch):
        raise ValueError("输入不能位于批次输出目录内。")
    load_config(config)
    if (
        not root_collection.strip()
        or len(root_collection) > 80
        or any(c in root_collection for c in "\x00\n\r")
    ):
        raise ValueError("独立分类根名称无效。")
    candidates = input_files(source, batch, recursive)
    documents, hashes = [], {}
    for path in candidates:
        sha = file_hash(path)
        if sha in hashes:
            hashes[sha]["duplicate_inputs"].append(str(path))
            continue
        item = {
            "source": str(path),
            "source_sha256": sha,
            "id": sha,
            "status": "pending",
            "recoveries": 0,
            "errors": [],
            "duplicate_inputs": [],
        }
        documents.append(item)
        hashes[sha] = item
    state = {
        "version": VERSION,
        "batch_id": uuid.uuid4().hex,
        "started_at": now(),
        "input": str(source),
        "config": str(config),
        "config_sha256": file_hash(config),
        "root_collection": root_collection,
        "documents": documents,
        "input_count": len(candidates),
        "phase": "processing",
    }
    temp = batch / "temp"
    temp.mkdir(parents=True, mode=0o700)
    write_json(temp / OWNER, {"batch_id": state["batch_id"], "batch_dir": str(batch)})
    save_state(batch, state)
    return state


def small_report(batch, state):
    return {
        "batch_id": state["batch_id"],
        "phase": state["phase"],
        "agent_phase": "needs_agent_recovery"
        if state["phase"] == "needs_codex_recovery"
        else state["phase"],
        "server_bound": bool(state.get("server_id")),
        "pending": sum(d["status"] in ("processing", "pending") for d in state["documents"]),
        "batch_dir": str(batch),
        "documents": len(state["documents"]),
        "ready": sum(d["status"] == "ready" for d in state["documents"]),
        "skipped_existing": sum(d["status"] == "skipped_existing" for d in state["documents"]),
        "failed": [
            {
                "id": d["id"],
                "source": d["source"],
                "recoveries": d["recoveries"],
                "error": d["errors"][-1],
                "stage": d.get("stage"),
                "job": str(Path(batch) / "temp" / d["id"]),
            }
            for d in state["documents"]
            if d["status"] == "failed"
        ],
        "layout_cleanup_bytes": sum(
            (d.get("pipeline", {}).get("layout_cleanup") or {}).get("bytes", 0)
            for d in state["documents"]
        ),
        "review_pages": {
            d["id"]: d["pipeline"]["review_pages"]
            for d in state["documents"]
            if d.get("pipeline", {}).get("review_pages")
        },
        "import_script": str(Path(batch) / "temp/zotero-import.js")
        if (Path(batch) / "temp/zotero-import.js").exists()
        else None,
        "report": str(Path(batch) / REPORT),
    }


def export_plan(batch, state):
    temp = Path(batch) / "temp"
    items = []
    for document in state["documents"]:
        if document["status"] != "ready":
            continue
        job = temp / document["id"]
        data = document["catalog"]
        files = [
            {
                "kind": "original",
                "path": str(job / "original.pdf"),
                "sha256": document["source_sha256"],
            }
        ]
        if document.get("language", "en") != "zh":
            staged = job / "export" / data["filename"]
            if staged.parent != job / "export" or staged.is_symlink() or staged.parent.is_symlink():
                raise ValueError("导出路径不安全。")
            staged.parent.mkdir(exist_ok=True)
            if (
                document.get("product")
                and file_hash(job / "bilingual.pdf") != document["product"]["sha256"]
            ):
                raise ValueError("导出前发现双语文件变化，保留 temp。")
            shutil.copy2(job / "bilingual.pdf", staged)
            files.append({"kind": "bilingual", "path": str(staged), "sha256": file_hash(staged)})
        items.append(
            {
                **{
                    k: data[k]
                    for k in ("title_en", "title_zh", "doi", "collection_path", "filename")
                },
                "source_sha256": document["source_sha256"],
                "language": document.get("language", "en"),
                "files": files,
            }
        )
    plan = {
        **({"server_id": state["server_id"]} if state.get("server_id") else {}),
        "batch_id": state["batch_id"],
        "root_collection": state["root_collection"],
        "guard_path": str(Path(batch) / ".zotero-operation"),
        "receipt_path": str(temp / "zotero-receipt.json"),
        "items": items,
    }
    plan_path = temp / "zotero-plan.json"
    write_json(plan_path, plan)
    state["plan_sha256"] = file_hash(plan_path)
    save_state(batch, state)
    script = import_script(plan_path, plan, state["plan_sha256"])
    atomic_text(temp / "zotero-import.js", script)
    return plan


def import_script(plan_path, plan, sha):
    template = Path(__file__).with_name("zotero_import.js").read_text()
    constants = {
        "__PLAN_PATH__": str(plan_path),
        "__PLAN_HASH__": sha,
        "__GUARD_PATH__": plan["guard_path"],
    }
    script = re.sub(
        "|".join(constants), lambda match: json.dumps(constants[match.group()]), template
    )
    return script


def reuse_completed(document, job, root):
    if not root:
        return None
    for candidate in sorted(Path(root).resolve().glob("*/result.json")):
        try:
            prior = candidate.parent
            analysis = json.loads((prior / "analysis.json").read_text())
            result = json.loads(candidate.read_text())
            if (
                analysis.get("source_sha256") != document["source_sha256"]
                or result.get("status") not in {"complete", "completed_with_warnings"}
                or file_hash(prior / "original.pdf") != document["source_sha256"]
            ):
                continue
            expected = result.get("output_hashes", {}).get("bilingual.pdf")
            if not expected or file_hash(prior / "bilingual.pdf") != expected:
                continue
            for name in (
                "original.pdf",
                "searchable.pdf",
                "analysis.json",
                "references.json",
                "body.pdf",
                "body.jsonl",
                "prepared.json",
                "summary-context.json",
                "translated.pdf",
                "translation-items.json",
                "translation.json",
                "summary.json",
                "bilingual.pdf",
                "qa-report.json",
                "semantic-qa.json",
                "review.json",
            ):
                if (prior / name).exists():
                    shutil.copy2(prior / name, job / name)
            from .automatic_quality import final_quality

            qa = final_quality(job, job / "bilingual.pdf")
            if qa.get("blocking_pages"):
                raise RuntimeError("历史译文右栏需复核。")
            document["reused_job"] = str(prior)
            return {
                "status": "complete" if not qa["issues"] else "completed_with_warnings",
                "warnings": qa["issues"],
                "qa_sha256": file_hash(job / "qa-report.json"),
                "review_pages": qa.get("review_pages", []),
                "limitations": qa["limitations"],
            }
        except (ValueError, OSError, KeyError):
            continue
    return None


def revision(job):
    files = [
        job / name
        for name in (
            "references.json",
            "repairs.json",
            "semantic-qa.codex.json",
            "semantic-qa.agent.json",
            "catalog.agent.json",
            "catalog.codex.json",
        )
    ]
    return {p.name: file_hash(p) for p in files if p.is_file()} or None


def language_for_job(document, job, config):
    source = document["source"]
    text = job / "searchable.pdf"
    if not text.exists():
        try:
            return detect_language(source)
        except RuntimeError:
            settings = load_config(config)[0].get("workflow", {})
            inspect_pdf(source, job, ocr=settings.get("ocr", "auto"), resume=True)
    if file_hash(job / "original.pdf") != document["source_sha256"]:
        raise ValueError("语言检测文件与输入不符。")
    return detect_language(text)


def advance(
    source,
    config,
    batch,
    root_collection="自动分类文献",
    recursive=False,
    retry_failed=False,
    reuse_root=None,
    *,
    check_library=False,
    refresh=False,
    library=None,
    preview_id=None,
):
    os.umask(0o077)
    batch = Path(batch).resolve()
    with batch_lock(batch):
        if preview_id is not None:
            if not preview_id or not library or not check_library:
                raise ValueError("缺少有效预演签名或数据库身份。")
            from .supervision import preview

            if (batch / "temp/batch-state.json").exists():
                raise ValueError("预演签名仅适用于新批次，续跑请先检查原状态。")
            result = preview(source, config, batch, recursive, root_collection, library)
            if result["preview_id"] != preview_id:
                raise ValueError("输入、分类根、配置或查重结果已改变，请重新预演。")
        state = initialize(source, config, batch, root_collection, recursive)
        if state.get("server_id") and not library:
            raise ValueError("已绑定库的批次需通过本地 API 恢复。")
        if library:
            if state.get("server_id") and state["server_id"] != library.server:
                raise ValueError("Zotero 数据库已变化，停止处理。")
            if not state.get("server_id") and any(
                d["status"] != "pending" for d in state["documents"]
            ):
                raise ValueError("历史批次缺少库身份，请先核对并执行 batch-bind。")
            if state.get("server_id") and state["root_collection"] != root_collection:
                raise ValueError("续跑须使用原分类根。")
            state.update(
                server_id=library.server,
                recursive=recursive,
                reuse_root=str(Path(reuse_root).resolve())
                if reuse_root
                else state.get("reuse_root"),
            )
            save_state(batch, state)
        if library and preview_id:
            checked = {d["source_sha256"]: d for d in result["items"]}
            if set(checked) != {d["id"] for d in state["documents"]}:
                raise ValueError("输入在预演后变化。")
        if check_library:
            from .zotero_duplicates import _check_existing

            _check_existing(
                batch,
                getter=library.get if library else None,
                rows=library.all("items") if library else None,
            )
            if refresh:
                refresh_taxonomy(batch, library)
            state = load_state(batch)
            if preview_id and any(
                checked[d["id"]]["action"] == "skip" and d["status"] != "skipped_existing"
                for d in state["documents"]
            ):
                raise ValueError("预演时可跳过的译文已变化，请核对后再执行。")
        state.pop("halt_reason", None)
        for document in state["documents"]:
            job = batch / "temp" / document["id"]
            if job.is_symlink():
                raise ValueError("拒绝写入链接任务目录。")
            if (
                document["status"] == "ready"
                and file_hash(document["source"]) != document["source_sha256"]
            ):
                raise ValueError("待归档原文已变化，暂停生成计划。")
            if document.get("duplicate_review"):
                continue
            if (
                document["status"] == "ready"
                and "revision" in document
                and document.get("revision") != revision(job)
            ):
                document.update(status="pending")
                document.pop("archive", None)
            if document["status"] == "ready" and document.get("pipeline", {}).get("qa_sha256"):
                sha = document["product"]["sha256"]
                qa = completed_quality(
                    job, {**document["pipeline"], "output_hashes": {"bilingual.pdf": sha}}
                )
                if (
                    not qa
                    or (job / "bilingual.pdf").is_symlink()
                    or file_hash(job / "bilingual.pdf") != sha
                ):
                    raise ValueError("待归档成品与质检证据不符，保留批次。")
                restore_images(job, qa)
            if document["status"] in {"ready", "skipped_existing"}:
                continue
            if document["status"] == "failed":
                if not retry_failed or document["recoveries"] >= 2:
                    continue
                document["recoveries"] += 1
            cache = batch / "temp/.paper-cache"
            document["status"] = "processing"
            save_state(batch, state)
            try:
                if file_hash(document["source"]) != document["source_sha256"]:
                    raise ValueError("输入文件在批次运行期间发生变化。")
                job.mkdir(parents=True, exist_ok=True)
                document["stage"] = "language"
                language = document.get("language") or language_for_job(document, job, config)
                document["language"] = language
                if language == "zh":
                    shutil.copy2(document["source"], job / "original.pdf")
                    if not (job / "searchable.pdf").exists():
                        shutil.copy2(document["source"], job / "searchable.pdf")
                    result = {
                        "status": "complete",
                        "warnings": [],
                        "limitations": ["中文原文仅分类归档，未翻译。"],
                    }
                else:
                    document["stage"] = "translation"
                    reusable = (
                        not (job / "repairs.json").exists() and not (job / "bilingual.pdf").exists()
                    )
                    rev = revision(job) or {}
                    previous = document.get("revision") or {}
                    unchanged = all(
                        rev.get(k) == previous.get(k)
                        for k in set(rev) | set(previous)
                        if k not in ("catalog.codex.json", "catalog.agent.json")
                    )
                    if (
                        document.get("product")
                        and unchanged
                        and document.get("pipeline", {}).get("status")
                        in {"complete", "completed_with_warnings"}
                        and file_hash(job / "bilingual.pdf") == document["product"]["sha256"]
                        and file_hash(job / "original.pdf") == document["source_sha256"]
                    ):
                        result = document["pipeline"]
                    else:
                        result = (reusable and reuse_completed(document, job, reuse_root)) or run(
                            document["source"], config, job, cache, summary_required=False
                        )
                document["pipeline"] = {
                    k: result.get(k)
                    for k in (
                        "status",
                        "warnings",
                        "usage",
                        "limitations",
                        "semantic_sample_items",
                        "review_pages",
                        "qa_sha256",
                        "layout_cleanup",
                    )
                }
                if result["status"] not in {"complete", "completed_with_warnings"}:
                    raise ValueError(result.get("message", result["status"]))
                document["revision"] = revision(job)
                if language != "zh":
                    sha = file_hash(job / "bilingual.pdf")
                    if result.get("output_hashes", {}).get("bilingual.pdf", sha) != sha:
                        raise ValueError("双语成品校验不符。")
                    document["product"] = {"sha256": sha, "quality": result["status"]}
                document["stage"] = "catalog"
                save_state(batch, state)
                paths = state.get("taxonomy_paths", []) + [
                    d["catalog"]["collection_path"] for d in state["documents"] if d.get("catalog")
                ]
                data = catalog(job, config, cache, paths, language=language)
                document.update(status="ready", stage="archive", catalog=data)
            except Exception as error:  # noqa: BLE001 - isolate a failed paper, retain its error, continue the batch
                document["status"] = "failed"
                document["errors"].append({"at": now(), "message": str(error)[:1600]})
            usage = job / "usage.json"
            if usage.exists():
                document["usage"] = json.loads(usage.read_text())
            save_state(batch, state)
            if document["status"] == "failed" and re.search(
                r"HTTP\s+(?:401|403)\b|钥匙串项目不存在|缺少环境变量",
                document["errors"][-1]["message"],
            ):
                state["halt_reason"] = (
                    "认证或凭据问题需要先修复，停止后续模型调用；其余文献保留待处理状态。"
                )
                save_state(batch, state)
                break
        export_plan(batch, state)
        state["phase"] = (
            "waiting_credentials"
            if state.get("halt_reason")
            else "needs_codex_recovery"
            if any(d["status"] == "failed" for d in state["documents"])
            else "needs_zotero_import"
        )
        save_state(batch, state)
        write_report(batch, state, final=False)
    return small_report(batch, state)


def api_get(path):
    request = urllib.request.Request(
        "http://127.0.0.1:23119/api/users/0/" + path, headers={"Zotero-API-Version": "3"}
    )
    # Never route localhost through an external HTTP proxy.
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
        request, timeout=20
    ) as response:
        text = response.read().decode("utf-8")
        return json.loads(text) if "json" in response.headers.get("Content-Type", "") else text


def refresh_taxonomy(batch, library=None):
    """Read only the independent root; never repurpose the user's old collections."""
    state = load_state(batch)
    collections, start = ([r["data"] for r in library.all("collections")] if library else []), 0
    while not library:
        page = api_get(f"collections?limit=100&start={start}")
        collections.extend(row["data"] for row in page)
        if len(page) < 100:
            break
        start += 100
    roots = [
        row
        for row in collections
        if row["name"] == state["root_collection"] and not row.get("parentCollection")
    ]
    if len(roots) > 1:
        raise ValueError("独立分类根节点重复，需监督 Agent 处理后再继续。")
    paths = []
    if roots:
        by_parent = {}
        for row in collections:
            by_parent.setdefault(row.get("parentCollection"), []).append(row)

        def walk(key, prefix):
            for row in by_parent.get(key, []):
                path = prefix + [row["name"]]
                if len(path) <= 3:
                    paths.append(path)
                    walk(row["key"], path)

        walk(roots[0]["key"], [])
    state["taxonomy_paths"] = paths
    save_state(batch, state)
    return {"independent_paths": len(paths), "root_collection": state["root_collection"]}


def verify_import(entry, row, root_collection, getter=api_get):
    if row.get("status") != "imported" or row.get("source_sha256") != entry["source_sha256"]:
        raise ValueError(row.get("message", "缺少成功的 Zotero 导入回执。"))
    parent = getter("items/" + urllib.parse.quote(row["parent_key"]))["data"]
    if parent.get("deleted") or parent.get("itemType") in {"attachment", "note"}:
        raise ValueError("回执中的父条目无效。")
    parent_doi = str(parent.get("DOI", "")).lower().removeprefix("https://doi.org/").strip()
    import re
    import unicodedata

    canonical = lambda text: re.sub(r"[\W_]", "", unicodedata.normalize("NFKC", text)).casefold()
    if entry.get("doi") and parent_doi and parent_doi != entry["doi"].lower():
        raise ValueError("父条目 DOI 冲突。")
    if canonical(parent.get("title", "")) != canonical(entry["title_en"]) and not (
        entry.get("doi") and parent_doi == entry["doi"].lower()
    ):
        raise ValueError("Zotero 父条目的题名或 DOI 与输入不符。")
    children = {
        item["key"]: item["data"]
        for item in getter("items/" + urllib.parse.quote(row["parent_key"]) + "/children")
    }
    receipts = row.get("attachments", [])
    expected_kinds = {"original"} if entry.get("language") == "zh" else {"original", "bilingual"}
    if (
        {file["kind"] for file in entry["files"]} != expected_kinds
        or len(receipts) != len(expected_kinds)
        or {a.get("kind") for a in receipts} != expected_kinds
    ):
        raise ValueError("回执附件种类与计划不一致。")
    for file in entry["files"]:
        stored = next(a for a in receipts if a["kind"] == file["kind"])
        child = children.get(stored["key"], {})
        if child.get("parentItem") != row["parent_key"] or child.get("linkMode") != "imported_file":
            raise ValueError("附件父条目或 Zotero 托管模式不正确。")
        urls = getter("items/" + urllib.parse.quote(stored["key"]) + "/file/view/url")
        url = urls if isinstance(urls, str) else urls.get("url", "")
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "file" or parsed.netloc not in {"", "localhost"}:
            raise ValueError("Zotero 未返回本机文件路径。")
        actual = Path(urllib.parse.unquote(parsed.path)).resolve()
        if (
            actual != Path(stored["path"]).resolve()
            or not actual.is_file()
            or file_hash(actual) != file["sha256"]
        ):
            raise ValueError("Zotero 托管文件不存在或 SHA-256 不一致。")
        if file["kind"] == "bilingual" and actual.name != entry["filename"]:
            raise ValueError("双语附件文件名未使用文献中文题名。")
    # Check the actual hierarchy, not just a claimed collection key.
    key = row["collection_key"]
    if key not in parent.get("collections", []):
        raise ValueError("父条目没有加入目标分类。")
    for expected in reversed([root_collection, *entry["collection_path"]]):
        data = getter("collections/" + urllib.parse.quote(key))["data"]
        if data.get("name") != expected:
            raise ValueError("Zotero 分类层次与计划不符。")
        key = data.get("parentCollection")
    if key:
        raise ValueError("独立分类根节点不能位于旧分类之下。")


def write_report(batch, state, final):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ")

    docs = state["documents"]
    imported = sum(d.get("archive", {}).get("status") == "verified" for d in docs)
    skipped = sum(d.get("archive", {}).get("status") == "existing_verified" for d in docs)
    lines = [
        "# 文献批次处理总结",
        "",
        f"批次：{state['batch_id']}",
        f"引擎版本：{VERSION}",
        f"开始：{state['started_at']}",
        f"状态：{'已结束' if final else '处理中，尚未完成归档核验'}",
        f"输入：{state['input']}",
        f"独立分类根节点：{state['root_collection']}",
        "",
        f"输入文件 {state['input_count']} 份，按文件内容去重后 {len(docs)} 篇，已核验归档 {imported} 篇，已有译文跳过 {skipped} 篇。",
        "",
        "| 文献 | 状态 | 分类 | Zotero 条目 | 处理情况 |",
        "|---|---|---|---|---|",
    ]
    for d in docs:
        cat, archive = d.get("catalog", {}), d.get("archive", {})
        title = cat.get(
            "title_zh",
            d.get("existing_translation", {}).get("parent_title", Path(d["source"]).name),
        )
        status = (
            "已有译文，已核验跳过"
            if archive.get("status") == "existing_verified"
            else "已有译文，待复核"
            if d["status"] == "skipped_existing"
            else "已归档并核验"
            if archive.get("status") == "verified"
            else "待归档"
            if d["status"] == "ready"
            else "待处理"
            if d["status"] in {"pending", "processing"}
            else "处理失败"
        )
        key = archive.get("parent_key", "")
        link = f"[打开](zotero://select/library/items/{key})" if key else "无"
        messages = [e["message"] for e in d["errors"]]
        if d.get("stage") and d["status"] == "failed":
            messages.append("失败环节：" + d["stage"])
        if d.get("pipeline", {}).get("semantic_sample_items") is not None:
            messages.append(f"语义抽查 {d['pipeline']['semantic_sample_items']} 条")
        messages += [archive["message"]] if archive.get("message") else []
        messages += [f"监督 Agent 恢复次数：{d['recoveries']}"] if d["recoveries"] else []
        messages += ["中文原文，直接分类归档"] if d.get("language") == "zh" else []
        cleanup = d.get("pipeline", {}).get("layout_cleanup") or {}
        if cleanup.get("removed"):
            messages.append(
                f"已清理 {len(cleanup['removed'])} 份排版临时文件，共 {cleanup['bytes'] / 1048576:.2f} MiB"
            )
        if cleanup.get("reason"):
            messages.append("逐篇清理保留现场：" + cleanup["reason"])
        messages += ["复用已校验的双语文献"] if d.get("reused_job") else []
        messages += (
            ["数据库已有可读取中文译文，直接跳过翻译及导入"]
            if d.get("existing_translation")
            else []
        )
        if d.get("pipeline", {}).get("warnings"):
            messages.append(
                "自动检查警告：" + json.dumps(d["pipeline"]["warnings"], ensure_ascii=False)
            )
        messages += ["未归档，已保留文件：" + d["fallback"]] if d.get("fallback") else []
        lines.append(
            "| "
            + " | ".join(
                [
                    cell(title),
                    status,
                    cell(" / ".join(cat.get("collection_path", []))),
                    link,
                    cell("；".join(messages) or "正常"),
                ]
            )
            + " |"
        )
    prompt = sum(d.get("usage", {}).get("prompt_tokens_reported", 0) or 0 for d in docs)
    completion = sum(d.get("usage", {}).get("completion_tokens_reported", 0) or 0 for d in docs)
    requests = sum(d.get("usage", {}).get("network_attempts", 0) or 0 for d in docs)
    # Include legacy provider-specific probe directories without naming a deployment.
    probes = sorted((Path(batch) / "temp").glob("*-probe/probe-usage.json"))
    if probes:
        probe = {}
        for path in probes:
            if path.is_symlink() or path.parent.is_symlink():
                raise ValueError("探测用量路径不能为链接。")
            record = json.loads(path.read_text())
            for key in ("network_attempts", "prompt_tokens_reported", "completion_tokens_reported"):
                probe[key] = probe.get(key, 0) + (record.get(key) or 0)
        state["diagnostic_usage"] = probe
    diagnostic_usage = state.get("diagnostic_usage", {})
    prompt += diagnostic_usage.get("prompt_tokens_reported", 0)
    completion += diagnostic_usage.get("completion_tokens_reported", 0)
    requests += diagnostic_usage.get("network_attempts", 0)
    lines += [
        "",
        f"外部接口累计报告：输入 {prompt} token，输出 {completion} token，网络尝试 {requests} 次。",
        "未返回的用量及监督 Agent 对话用量不在以上统计内。",
        "",
        "原始输入文件保持不动。中文文献仅分类并归档原文；英文文献归档原文和最终双语 PDF，不导入摘要或中间文件。",
        "语义检查为有限样本；自动结构检查不能证明全文翻译准确。新条目无确切信息的作者、年份等字段留空。",
    ]
    if state.get("config_changes"):
        lines += [
            "",
            "接口配置已按用户提供的信息修正，之前失败的请求记录和累计上限保留。",
            "配置变更记录：" + json.dumps(state["config_changes"], ensure_ascii=False),
        ]
    if final:
        lines += [
            "",
            f"结束：{state['finished_at']}",
            "本批次 temp 中的模型响应缓存、正文、译文、摘要、日志和运行状态均已清理。",
        ]
    # The report itself is the durable audit trail; no extra permanent manifests.
    ledger = [
        {
            "source": d["source"],
            "source_sha256": d["source_sha256"],
            "duplicate_inputs": d["duplicate_inputs"],
            "language": d.get("language"),
            "reused_job": d.get("reused_job"),
            "existing_translation": d.get("existing_translation"),
            "catalog": d.get("catalog"),
            "archive": d.get("archive"),
            "product": d.get("product"),
            "stage": d.get("stage"),
            "pipeline": d.get("pipeline"),
            "fallback_hashes": d.get("fallback_hashes"),
            "errors": d["errors"],
            "recoveries": d["recoveries"],
            "reviewed_pages": d.get("visual_reviews", {}),
            "import_attempts": d.get("import_attempts", []),
            "fallback": d.get("fallback"),
            "usage": {
                k: d.get("usage", {}).get(k)
                for k in (
                    "network_attempts",
                    "prompt_tokens_reported",
                    "completion_tokens_reported",
                    "role_usage",
                )
            },
        }
        for d in docs
    ]
    lines += [
        "",
        "<details><summary>文件与归档核验记录</summary>",
        "",
        "```json",
        json.dumps(ledger, ensure_ascii=False, indent=2),
        "```",
        "</details>",
        "",
    ]
    atomic_text(Path(batch) / REPORT, "\n".join(lines))


def preserve_products(batch, state):
    """Only remove an output after accounting for its exact bytes, even outside the plan."""
    temp = batch / "temp"
    known = {temp / d["id"] for d in state["documents"]}
    if any(path.parent not in known for path in temp.rglob("bilingual.pdf")):
        raise ValueError("发现未登记的双语文件，保留 temp。")
    for d in state["documents"]:
        job = temp / d["id"]
        final = job / "bilingual.pdf"
        pending = job / "bilingual.pending.pdf"
        if pending.exists():
            if final.exists():
                raise ValueError("另有未完成质检的合成文件，保留 temp。")
            final = pending
        expected = d.get("product", {}).get("sha256")
        if expected and (not final.is_file() or file_hash(final) != expected):
            raise ValueError("双语成品缺失或 SHA-256 发生变化，保留 temp。")
        if any(file_hash(path) != expected for path in (job / "export").glob("*.pdf")):
            raise ValueError("导出文件与已登记成品不一致，保留 temp。")
        if d.get("archive", {}).get("status") == "verified":
            if final.exists() and not expected:
                raise ValueError("未核验的双语文件，保留 temp。")
            continue
        if not final.exists() and not (
            d.get("language") == "zh" and (job / "original.pdf").exists()
        ):
            continue
        # A legacy or interrupted job may have an unreviewed output. Keep it separate.
        category = "待复核" if final.exists() and not expected else "待归档"
        parent = batch / category
        folder = parent / d["id"]
        if parent.is_symlink() or folder.is_symlink():
            raise ValueError("转存目录存在符号链接，保留 temp。")
        folder.mkdir(parents=True, exist_ok=True)
        source = job / "original.pdf"
        if not source.exists():
            source = Path(d["source"])
        files = [(source, "原文.pdf", d["source_sha256"])]
        if final.exists():
            name = d.get("catalog", {}).get("filename") or f"双语_{d['id'][:12]}.pdf"
            if name == "原文.pdf":
                name = "双语_原文.pdf"
            files.append((final, name, expected or file_hash(final)))
        hashes = {}
        for src, name, sha in files:
            dest = folder / name
            if not name or Path(name).name != name or dest.is_symlink() or file_hash(src) != sha:
                raise ValueError("转存文件名或哈希无效，保留 temp。")
            if not dest.exists():
                partial = folder / ("." + uuid.uuid4().hex + ".partial")
                try:
                    shutil.copy2(src, partial)
                    if file_hash(partial) != sha:
                        raise ValueError("转存文件校验失败，保留 temp。")
                    os.link(partial, dest)
                finally:
                    partial.unlink(missing_ok=True)
            if file_hash(dest) != sha:
                raise ValueError("已有待归档副本哈希不一致，保留 temp。")
            hashes[name] = sha
        d.update(fallback=str(folder), fallback_hashes=hashes)


def finish(batch, close_failures=False):
    batch = Path(batch).resolve()
    with batch_lock(batch):
        return _finish(batch, close_failures)


def _finish(batch, close_failures=False):
    batch = Path(batch).resolve()
    state = load_state(batch)
    temp = batch / "temp"
    library = None
    if state.get("server_id"):
        from .archive import verify_plan
        from .local_zotero import LocalLibrary
        from .supervision import observations, snapshot

        library = LocalLibrary(state["server_id"])
        view = snapshot(batch)
        if (
            view["pending_review_by_id"]
            or view["pending"]
            or state["phase"] == "waiting_credentials"
        ):
            raise ValueError("存在待复核或未处理任务，不能清理。")
        verify_plan(batch, state)
        logs = observations(temp, state["batch_id"])
        for doc in state["documents"]:
            doc["visual_reviews"] = {
                str(p): logs["reviews"][doc["id"]][str(p)]
                for p in view["reviewed_pages_by_id"].get(doc["id"], [])
            }
            doc["import_attempts"] = logs["attempts"].get(doc["id"], [])
    if any(p.is_symlink() for p in temp.rglob("*")):
        raise ValueError("临时目录包含符号链接，拒绝自动清理。")
    plan_path = temp / "zotero-plan.json"
    plan = json.loads(plan_path.read_text())
    if (
        plan.get("batch_id") != state["batch_id"]
        or plan.get("root_collection") != state["root_collection"]
    ):
        raise ValueError("导入计划与批次不匹配。")
    if state.get("plan_sha256") and state["plan_sha256"] != file_hash(plan_path):
        raise ValueError("导入计划已改变，保留 temp，请重新生成计划。")
    for d in state["documents"]:
        d.pop("archive", None)
        if d["status"] == "ready" and "revision" in d and d["revision"] != revision(temp / d["id"]):
            raise ValueError("任务修正尚未应用，请重新运行 batch。")
    receipt_path = batch / "temp/zotero-receipt.json"
    receipt = json.loads(receipt_path.read_text()) if receipt_path.exists() else {}
    if receipt.get("plan_sha256") and receipt["plan_sha256"] != state.get("plan_sha256"):
        raise ValueError("回执与当前计划不匹配，请按最新计划重新导入。")
    if receipt and receipt.get("batch_id") != state["batch_id"]:
        raise ValueError("Zotero 回执属于其他批次。")
    rows = {row["source_sha256"]: row for row in receipt.get("items", [])}
    by_hash = {d["source_sha256"]: d for d in state["documents"]}
    if len(rows) != len(receipt.get("items", [])) or len(
        {item["source_sha256"] for item in plan["items"]}
    ) != len(plan["items"]):
        raise ValueError("计划或回执存在重复条目。")
    for entry in plan["items"]:
        doc = by_hash[entry["source_sha256"]]
        if doc["status"] != "ready" or doc.get("language", "en") != entry.get("language", "en"):
            raise ValueError("计划中的任务状态不一致。")
        for item in entry["files"]:
            if item["kind"] == "original" and item["sha256"] != doc["source_sha256"]:
                raise ValueError("计划的原文哈希不符。")
            if item["kind"] == "bilingual":
                if doc.get("product", {}).get("sha256", item["sha256"]) != item["sha256"]:
                    raise ValueError("计划和双语成品哈希不一致。")
                doc.setdefault("product", {"sha256": item["sha256"], "quality": "planned"})
        row = rows.get(entry["source_sha256"], {})
        try:
            if any(
                Path(x["path"]).resolve().is_relative_to(temp) for x in row.get("attachments", [])
            ):
                raise ValueError("回执指向临时目录。")
            if library:
                if (
                    receipt.get("server_id") != state["server_id"]
                    or receipt.get("plan_sha256") != state["plan_sha256"]
                ):
                    raise ValueError("导入回执缺少当前库或计划凭证。")
                verify_import(entry, row, state["root_collection"], getter=library.get)
            else:
                verify_import(entry, row, state["root_collection"])
            doc["archive"] = {**row, "status": "verified", "verified_at": now()}
        except Exception as error:  # noqa: BLE001 - a failed verification must preserve results and allow recovery
            doc["archive"] = {"status": "failed", "message": str(error)}
    from .zotero_duplicates import verify_existing

    for document in state["documents"]:
        if document["status"] == "skipped_existing":
            try:
                document["archive"] = verify_existing(document, library.get if library else api_get)
            except (OSError, ValueError, RuntimeError) as error:
                document["archive"] = {"status": "failed", "message": str(error)}
    incomplete = any(
        d.get("archive", {}).get("status") not in {"verified", "existing_verified"}
        for d in state["documents"]
    )
    if incomplete and not close_failures:
        state["phase"] = "needs_codex_recovery"
        save_state(batch, state)
        write_report(batch, state, final=False)
        return {
            **small_report(batch, state),
            "archive_errors": [
                d["archive"]
                for d in state["documents"]
                if d.get("archive", {}).get("status") == "failed"
            ],
            "note": "尚未清理 temp；监督 Agent 应先修复或有限重试导入。",
        }
    preserve_products(batch, state)
    state.update(phase="partial" if incomplete else "complete", finished_at=now())
    save_state(batch, state)
    # Write report first; if cleanup fails, leave a truthful recoverable state.
    write_report(batch, state, final=False)
    load_state(batch)  # Recheck ownership immediately before deleting owned work only.
    temp = batch / "temp"
    if library:
        LocalLibrary(state["server_id"])
        verify_plan(batch, state)
    if any(p.is_symlink() for p in temp.rglob("*")):
        raise ValueError("临时目录包含符号链接，拒绝自动清理。")
    shutil.rmtree(temp)
    write_report(batch, state, final=True)
    return {
        "status": state["phase"],
        "report": str(batch / REPORT),
        "temp_deleted": not temp.exists(),
        "preserved": [d["fallback"] for d in state["documents"] if d.get("fallback")],
        "verified_archives": sum(
            d.get("archive", {}).get("status") == "verified" for d in state["documents"]
        ),
        "skipped_existing": sum(
            d.get("archive", {}).get("status") == "existing_verified" for d in state["documents"]
        ),
        "failed": sum(
            d.get("archive", {}).get("status") not in {"verified", "existing_verified"}
            for d in state["documents"]
        ),
    }
