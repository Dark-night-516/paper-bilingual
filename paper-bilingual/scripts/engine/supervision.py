"""Read-only diagnostics, zero-model preview, and durable human/agent observations."""

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from pathlib import Path

import pymupdf as fitz

from . import batch_workflow as wf
from .batch_catalog import detect_language
from .credentials import CredentialError, api_key
from .evidence import COMPLETED, completed_quality, invalid_images, quality_matches
from .local_zotero import LocalError, LocalLibrary
from .model_client import digest, load_config
from .paperlib import file_hash, write_json
from .zotero_duplicates import find_existing


def read(path):
    if path.is_symlink():
        raise ValueError("不读取链接状态文件。")
    return json.loads(path.read_text()) if path.exists() else {}


def diagnostic(config, credentials=False):
    result = {}
    checked = {}
    for role in ("translation", "analysis", "summary", "quality"):
        try:
            _, name, provider = load_config(config, role)
            result[role] = {"model": provider.get("model", name), "configured": True}
            if credentials and name not in checked:
                try:
                    api_key(provider)
                    accessible = all(
                        not v or os.environ.get(v) for v in provider.get("headers_env", {}).values()
                    )
                except CredentialError:
                    accessible = False
                checked[name] = accessible
            if credentials:
                result[role]["credentials_available"] = checked[name]
        except (ValueError, RuntimeError, KeyError, OSError):
            result[role] = {"configured": False}
    assets = {}
    try:
        from babeldoc.assets import embedding_assets_metadata as meta

        home = Path.home() / ".cache/babeldoc"
        required = {
            "models/doclayout_yolo_docstructbench_imgsz1024.onnx": meta.DOCLAYOUT_YOLO_DOCSTRUCTBENCH_IMGSZ1024ONNX_SHA3_256
        }
        for name in ("SourceHanSansCN-Regular.ttf", "SourceHanSansCN-Bold.ttf"):
            required["fonts/" + name] = meta.EMBEDDING_FONT_METADATA[name]["sha3_256"]
        for rel, expected in required.items():
            path = home / rel
            assets[rel] = False
            if path.is_file():
                with path.open("rb") as f:
                    assets[rel] = hashlib.file_digest(f, "sha3_256").hexdigest() == expected
    except (OSError, ImportError, AttributeError, KeyError):
        assets["inspection_failed"] = True
    try:
        lib = LocalLibrary()
        zotero = {
            "reachable": True,
            "server_id": lib.server,
            "authorization_file_present": lib.keyfile.is_file(),
        }
    except LocalError as error:
        zotero = {"reachable": False, "reason": str(error)}
    return {
        "roles": result,
        "translation_and_quality_same_model": (
            result["translation"]["model"] == result["quality"]["model"]
            if result["translation"].get("model") and result["quality"].get("model")
            else None
        ),
        "asset_checksums": assets,
        "zotero": zotero,
        "model_requests": 0,
        "note": "仅核对本地配置、选定资产与 Zotero 身份。未验证模型连通性或实际写权限。",
    }


def preview(source, config, batch, recursive, root, library=None):
    source, config, batch = (Path(x).resolve() for x in (source, config, batch))
    load_config(config)
    if source == batch or source.is_relative_to(batch) or not root.strip():
        raise ValueError("输入位置或分类根无效。")
    candidates = wf.input_files(source, batch, recursive)
    rows = library.all("items") if library else None
    docs = {}
    for p in candidates:
        sha = file_hash(p)
        if sha in docs:
            docs[sha]["duplicates"].append(str(p))
            continue
        d = docs[sha] = {
            "source": str(p),
            "source_sha256": sha,
            "duplicates": [],
            "language": "unknown",
            "action": "review",
            "characters": None,
        }
        try:
            with fitz.open(p) as pdf:
                if pdf.needs_pass or not len(pdf):
                    raise ValueError("PDF 加密或为空")
                d["characters"] = sum(len(page.get_text().strip()) for page in pdf)
            d["language"] = detect_language(p)
            if d["language"] == "zh":
                d["action"] = "catalog_only"
            elif rows is None:
                d["action"] = "unchecked"
            else:
                match = find_existing(d, rows, library.get)
                if match:
                    d.update(
                        action="skip",
                        attachment=match["translation_key"],
                        attachment_sha256=match["sha256"],
                    )
                elif not d.get("duplicate_review"):
                    d["action"] = "translate"
        except LocalError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            d["reason"] = str(exc)[:180]
    items = list(docs.values())
    counts = {
        k: sum(d["action"] == k for d in items)
        for k in ("translate", "catalog_only", "skip", "review", "unchecked")
    }
    identity = {
        "source": str(source),
        "batch": str(batch),
        "recursive": recursive,
        "config": file_hash(config),
        "root": root,
        "server": library.server if library else None,
        "items": items,
    }
    return {
        "status": "preview",
        "model_requests": 0,
        "input_count": len(candidates),
        "unique": len(items),
        "duplicates": len(candidates) - len(items),
        "counts": counts,
        "library_checked": library is not None,
        "skipped_existing": counts["skip"] if library else None,
        "extracted_characters": sum(d["characters"] or 0 for d in items),
        "translation_characters": sum(
            d["characters"] or 0 for d in items if d["action"] == "translate"
        )
        if library
        else None,
        "preview_id": digest(identity) if library else None,
        "items": items,
        "note": "只读预演。字符数为可提取全文，含参考文献，未做 OCR，非计费额度。中文分类也可能调用模型。",
    }


def single_status(job, full):
    data = {
        "pipeline": read(job / "run-state.json"),
        "engine": read(job / "engine-progress.json") or None,
    }
    if not data["pipeline"]:
        failed = read(job / "result.json")
        if failed.get("status") not in ("failed", "budget_exceeded"):
            raise ValueError("未找到单篇任务状态。")
        data["pipeline"] = {k: failed.get(k) for k in ("status", "stage")}
    if not full:
        return data
    result = read(job / "result.json")
    qa = {}
    usage = read(job / "usage.json")
    status = data["pipeline"].get("status")
    current = status not in ("running", "already_running") and result.get("status") == status
    outputs = {}
    if current:
        for name, sha in result.get("output_hashes", {}).items():
            if name not in ("bilingual.pdf", "summary.pdf", "summary.md"):
                continue
            p = job / name
            outputs[name] = {
                "path": str(p),
                "verified": p.is_file() and not p.is_symlink() and file_hash(p) == sha,
            }
    data.update(
        status=status,
        outputs=outputs,
        usage={
            k: usage.get(k)
            for k in (
                "network_attempts",
                "cache_hits",
                "prompt_tokens_reported",
                "completion_tokens_reported",
                "role_usage",
            )
        },
        layout_cleanup=result.get("layout_cleanup") if current else None,
    )
    if current and status in ("failed", "budget_exceeded"):
        failure = read(job / "exceptions.json")
        data["failure"] = {k: failure.get(k) for k in ("stage", "message")}
    if current and status in COMPLETED:
        qa = completed_quality(job, result) or {}
    elif current and outputs.get("bilingual.pdf"):
        qa = read(job / "qa-report.json")
    if status in COMPLETED:
        required = {"bilingual.pdf"}
        if result.get("summary_status") != "not_requested":
            required.update({"summary.md", "summary.pdf"})
        invalid = invalid_images(job, qa) if qa else []
        data["integrity"] = {
            "outputs_verified": set(outputs) == required
            and all(o["verified"] for o in outputs.values()),
            "quality_verified": bool(qa),
            "invalid_review_pages": invalid,
        }
        if invalid or not qa or not data["integrity"]["outputs_verified"]:
            data["status"] = "integrity_error"
    data["quality"] = (
        {k: qa.get(k) for k in ("status", "blocking_pages", "review_pages")}
        if current
        and outputs.get("bilingual.pdf", {}).get("verified")
        and qa.get("output_sha256")
        and qa["output_sha256"] == result.get("output_hashes", {}).get("bilingual.pdf")
        else None
    )
    data["warnings"] = result.get("warnings", [])[:10] if current else []
    return data


def review_state(job, pages, sha, stored):
    checked = []
    pending = []
    if not pages:
        return checked, pending
    pdf = job / "bilingual.pdf"
    valid = sha and pdf.is_file() and not pdf.is_symlink() and file_hash(pdf) == sha
    for page in pages:
        image = job / "review-pages" / f"page-{page:04d}.png"
        row = stored.get(str(page), {})
        if (
            valid
            and image.resolve() == image
            and image.is_file()
            and not image.is_symlink()
            and row.get("pdf") == sha
            and row.get("image") == file_hash(image)
        ):
            checked.append(page)
        else:
            pending.append(page)
    return checked, pending


def observations(folder, identity):
    data = read(folder / "supervision.json") or {
        "identity": identity,
        "reviews": {},
        "attempts": {},
    }
    if data.get("identity") != identity:
        raise ValueError("监督记录与任务身份不匹配。")
    return data


@contextmanager
def job_lock(job):
    with (job / ".run.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def handoff(
    folder,
    *,
    single=False,
    agent=None,
    document=None,
    pages=None,
    next_action=None,
    manual_import=False,
):
    folder = Path(folder).resolve()
    writing = any((agent, pages, next_action, manual_import))
    if writing:
        if not agent or not agent.strip() or len(agent) > 80:
            raise ValueError("写监督记录需要 --agent。")
        if not folder.is_dir() or (not single and not (folder / "temp/batch-state.json").is_file()):
            raise ValueError("无有效任务目录。")
        if single and (
            (folder.parent / wf.OWNER).exists() or not (folder / "run-state.json").is_file()
        ):
            raise ValueError("批次请使用 --batch-dir，单篇须有有效状态。")
        with job_lock(folder) if single else wf.batch_lock(folder):
            return snapshot(folder, single, agent, document, pages, next_action, manual_import)
    return snapshot(folder, single)


def snapshot(
    folder,
    single=False,
    agent=None,
    document=None,
    pages=None,
    next_action=None,
    manual_import=False,
):
    if single:
        base = single_status(folder, True)
        root = folder
        if not (folder / "original.pdf").is_file():
            if agent:
                raise ValueError("尚无原文，不写入监督记录。")
            return {
                **base,
                "identity": None,
                "supervisor": None,
                "suggested_action": "resolve_preflight",
            }
        identity = file_hash(folder / "original.pdf")
        targets = {
            identity: (
                folder,
                (base.get("quality") or {}).get("review_pages") or [],
                read(folder / "result.json").get("output_hashes", {}).get("bilingual.pdf"),
            )
        }
        document = identity
        if base["status"] == "integrity_error":
            if pages:
                raise ValueError("成品或质检证据异常，请先恢复原任务。")
            base["suggested_action"] = "verify_outputs"
        if manual_import:
            raise ValueError("单篇模式不记录归档。")
    else:
        root = folder / "temp"
        state = wf.load_state(folder)
        base = wf.small_report(folder, state)
        identity = state["batch_id"]
        targets = {
            d["id"]: (
                root / d["id"],
                d.get("pipeline", {}).get("review_pages") or [],
                d.get("product", {}).get("sha256"),
            )
            for d in state["documents"]
        }
        base["recovery_attempts_by_id"] = {d["id"]: d["recoveries"] for d in state["documents"]}
        base["archive_errors"] = {
            d["id"]: d["archive"].get("message")
            for d in state["documents"]
            if d.get("archive", {}).get("status") == "failed"
        }
        base["plan_sha256"] = state.get("plan_sha256")
        receipt = read(root / "zotero-receipt.json")
        base["receipt_errors"] = [
            {"id": r["source_sha256"], "message": r.get("message")}
            for r in receipt.get("items", [])
            if r.get("status") == "failed"
        ]
        base["receipt_current"] = bool(
            receipt
            and receipt.get("batch_id") == identity
            and receipt.get("plan_sha256") == state.get("plan_sha256")
        )
    logs = observations(root, identity)
    recorded = logs["reviews"]
    if pages:
        if document not in targets:
            raise ValueError("请指定本批次的 --document 完整哈希。")
        job, expected, sha = targets[document]
        if not set(pages) <= set(expected) or not sha or file_hash(job / "bilingual.pdf") != sha:
            raise ValueError("复核页码或成品哈希不匹配。")
        qa = read(job / "qa-report.json")
        if not quality_matches(qa, sha, expected) or set(pages).intersection(
            invalid_images(job, qa)
        ):
            raise ValueError("质检报告或待复核页图与成品不一致。")
        for page in pages:
            img = job / "review-pages" / f"page-{page:04d}.png"
            if img.resolve() != img or not img.is_file():
                raise ValueError("复核页图不存在或为链接。")
            recorded.setdefault(document, {})[str(page)] = {
                "pdf": sha,
                "image": file_hash(img),
                "agent": agent,
                "at": wf.now(),
            }
    reviewed = {}
    pending = {}
    for doc, (job, expected, sha) in targets.items():
        if expected:
            done, left = review_state(job, expected, sha, recorded.get(doc, {}))
            if done:
                reviewed[doc] = done
            if left:
                pending[doc] = left
    if agent:
        if manual_import:
            if (
                not state.get("server_id")
                or base["pending"]
                or pending
                or not state.get("plan_sha256")
            ):
                raise ValueError("复核未完成或无导入计划。")
            from .archive import verify_plan

            plan = verify_plan(folder, state)
            if manual_import != state["plan_sha256"]:
                raise ValueError("导入计划已变化。")
            reserve_attempt(logs, plan, agent, "javascript")
        logs.update(
            previous_agent=logs.get("agent"),
            agent=agent,
            updated_at=wf.now(),
            next_action=next_action,
        )
        write_json(root / "supervision.json", logs)
    if single and base["status"] in COMPLETED:
        base["suggested_action"] = "review_pages" if pending else "verify_delivery"
    if not single:
        base["usage"] = {
            k: sum((d.get("usage") or {}).get(k, 0) or 0 for d in state["documents"])
            for k in ("network_attempts", "prompt_tokens_reported", "completion_tokens_reported")
        }
        base["operation_marker"] = (folder / ".zotero-operation").exists() if not agent else False
        base["suggested_action"] = (
            "observe"
            if base["operation_marker"]
            else "resolve_credentials"
            if state["phase"] == "waiting_credentials"
            else "check_process_before_resume"
            if base["pending"]
            else "review_pages"
            if pending
            else "diagnose_failed_items"
            if base["failed"]
            or base["archive_errors"]
            or (base["receipt_current"] and base["receipt_errors"])
            else "verify_receipt_before_finish"
            if base["receipt_current"] or not base["ready"]
            else "batch-verify-plan"
        )
    base.update(
        reviewed_pages_by_id=reviewed,
        pending_review_by_id=pending,
        import_attempts=logs["attempts"],
        supervisor=logs.get("agent"),
        next_action=logs.get("next_action"),
        import_retries={k: max(0, len(v) - 1) for k, v in logs["attempts"].items()},
        supervision_updated=logs.get("updated_at"),
        identity=identity,
    )
    return base


def reserve_attempt(logs, plan, agent, mode):
    for entry in plan["items"]:
        attempts = logs["attempts"].setdefault(entry["source_sha256"], [])
        if len(attempts) >= 3:
            raise ValueError("已用完首次导入和两轮恢复。")
        attempts.append({"agent": agent, "mode": mode, "at": wf.now()})
