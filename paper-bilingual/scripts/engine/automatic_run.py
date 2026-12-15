"""One authorized entry point, no mid-run human decisions, bounded API delegation."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import sys
from pathlib import Path

from . import PIPELINE_VERSION, VERSION
from .automated_tasks import automatic_references, automatic_summary
from .automatic_quality import final_quality, patch_tables, semantic_quality
from .credentials import CredentialError
from .credentials import api_key as resolve_api_key
from .evidence import completed_quality, quality_matches, restore_images, restore_missing_report
from .layout_cleanup import cleanup_layout
from .model_client import BudgetExceeded, ModelError, TransportError, digest, load_config
from .paperlib import (
    compose,
    ensure_prepared,
    file_hash,
    inspect_pdf,
    prepare,
    write_json,
)
from .summary_pdf import make_summary


def launch_engine(job, config, cache):
    (job / "translation-failure.json").unlink(missing_ok=True)
    marker = job / "translation.json"
    if marker.exists():
        marker.replace(job / "translation.previous.json")
    with (job / "engine.log").open("w") as log:
        process = subprocess.run(
            [
                sys.executable,
                "-m",
                __package__ + ".babel_engine",
                "--job",
                str(job),
                "--config",
                str(config),
                "--cache",
                str(cache),
            ],
            env=dict(
                os.environ,
                PYTHONPATH=os.pathsep.join(
                    [
                        str(Path(__file__).absolute().parents[len(__package__.split("."))]),
                        os.environ.get("PYTHONPATH", ""),
                    ]
                ),
            ),
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if process.returncode:
        failure = job / "translation-failure.json"
        details = json.loads(failure.read_text()) if failure.exists() else {}
        error_type = BudgetExceeded if details.get("type") == "BudgetExceeded" else ModelError
        raise error_type(
            details.get("message", "排版引擎失败；诊断已保留在 engine.log，不需要反复逐段继续。")
        )
    return json.loads(marker.read_text())


def run(pdf, config, job, cache=None, *, summary_required=True):
    os.umask(0o077)
    pdf, config, job = Path(pdf).resolve(), Path(config).resolve(), Path(job).resolve()
    cache = Path(cache).resolve() if cache else job.parent / ".paper-cache"
    job.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with (job / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"status": "already_running", "job": str(job)}
        # Reject mismatched inputs before writing any status for this job.
        original = job / "original.pdf"
        if original.exists() or (job / "analysis.json").exists():
            if (
                original.is_symlink()
                or not original.is_file()
                or not pdf.is_file()
                or file_hash(original) != file_hash(pdf)
            ):
                return {
                    "status": "failed",
                    "stage": "preflight",
                    "job": str(job),
                    "message": "原文缺失或与已有任务不符，保留原任务，请核对输入和目录。",
                }
        stage = "preflight"
        report = {
            "status": "running",
            "job": str(job),
            "stage": stage,
            "human_review_required": False,
        }

        def archive_resolved_failure():
            failure = job / "exceptions.json"
            if failure.exists():
                failure.replace(job / "exceptions.previous.json")

        def progress(name, **details):
            nonlocal stage
            stage = name
            report.update(stage=name, **details)
            write_json(job / "run-state.json", report)

        def record_cleanup(result):
            cleanup = cleanup_layout(
                job, job / "bilingual.pdf", result["output_hashes"]["bilingual.pdf"]
            )
            prior = result.get("layout_cleanup", {})
            if prior.get("status") == "partial":
                cleanup["removed"] = prior["removed"] + cleanup["removed"]
                cleanup["bytes"] += prior["bytes"]
            result["layout_cleanup"] = cleanup
            try:
                write_json(job / "result.json", result)
            except OSError as error:
                cleanup["report_warning"] = str(error)[:240]

        outputs = {}
        try:
            settings, _, _ = load_config(config)
            roles = ["translation", "analysis"]
            if summary_required:
                roles.append("summary")
            if settings.get("workflow", {}).get("semantic_quality", True):
                roles.append("quality")
            checked = set()
            for role in roles:
                _, name, provider = load_config(config, role)
                if name in checked:
                    continue
                checked.add(name)
                try:
                    resolve_api_key(provider)
                except CredentialError as error:
                    raise TransportError(f"模型 {name}：{error}") from None
                for env_name in provider.get("headers_env", {}).values():
                    if env_name and not os.environ.get(env_name):
                        raise TransportError(
                            f"模型 {name} 缺少环境变量 {env_name}；仅检查有无密钥，不显示内容。"
                        )
            progress("inspect")
            if not (job / "analysis.json").exists():
                inspect_pdf(
                    pdf, job, ocr=settings.get("workflow", {}).get("ocr", "auto"), resume=True
                )
            progress("references")
            automatic_references(job, config, cache)
            progress("prepare")
            try:
                ensure_prepared(job)
            except (FileNotFoundError, ValueError):
                prepare(job)
            fingerprint = digest(
                {
                    "source": file_hash(pdf),
                    "config": file_hash(config),
                    "pipeline": PIPELINE_VERSION,
                    "inputs": {
                        p.name: file_hash(p)
                        for p in (
                            job / name
                            for name in (
                                "references.json",
                                "body.pdf",
                                "summary-context.json",
                                "repairs.json",
                                "semantic-qa.codex.json",
                                "semantic-qa.agent.json",
                            )
                        )
                        if p.is_file()
                    },
                }
            )
            expected = {"bilingual.pdf"}
            if summary_required:
                expected.update(("summary.md", "summary.pdf"))
            previous_path = job / "result.json"
            if previous_path.exists():
                previous = json.loads(previous_path.read_text())
                if (
                    previous.get("fingerprint") == fingerprint
                    and previous.get("status") in {"complete", "completed_with_warnings"}
                    and set(previous.get("outputs", {})) == expected
                    and all(
                        (job / name).is_file()
                        and not (job / name).is_symlink()
                        and file_hash(job / name) == previous.get("output_hashes", {}).get(name)
                        and previous["outputs"][name] == str(job / name)
                        for name in expected
                    )
                ):
                    try:
                        restore_missing_report(job, previous)
                        qa = completed_quality(job, previous)
                        if qa is None:
                            raise ValueError(
                                "成品质检记录缺失、异常或已变更，请核对断点与质检记录。"
                            )
                        restore_images(job, qa)
                    except (OSError, RuntimeError, ValueError) as error:
                        # Keep the result and its original hashes available for recovery.
                        write_json(
                            job / "run-state.json",
                            {"stage": "complete", "status": previous["status"]},
                        )
                        return {
                            "status": "integrity_error",
                            "stage": "verify_quality",
                            "job": str(job),
                            "message": str(error),
                        }
                    archive_resolved_failure()
                    if previous.get("layout_cleanup", {}).get("status") in (
                        "pending",
                        "partial",
                        "retained",
                    ):
                        record_cleanup(previous)
                    write_json(
                        job / "run-state.json", {"stage": "complete", "status": previous["status"]}
                    )
                    return {**previous, "reused_completed_job": True}
            checkpoint_path = job / "checkpoints.json"
            checkpoints = (
                json.loads(checkpoint_path.read_text()) if checkpoint_path.exists() else {}
            )

            checkpoint_files = {
                "translation_and_tables": ("translated.pdf", "translation-items.json", "body.pdf"),
                "semantic_quality": (
                    "semantic-qa.json",
                    "translation-items.json",
                    "translated.pdf",
                ),
                "bilingual": ("translated.pdf", "bilingual.pdf", "qa-report.json"),
            }

            def checkpoint_valid(name):
                entry = checkpoints.get(name, {})
                return (
                    entry.get("fingerprint") == fingerprint
                    and set(entry.get("files", {})) == set(checkpoint_files[name])
                    and all(
                        not (job / filename).is_symlink()
                        and (job / filename).is_file()
                        and file_hash(job / filename) == sha
                        for filename, sha in entry.get("files", {}).items()
                    )
                )

            def checkpoint_save(name, data):
                checkpoints[name] = {
                    "fingerprint": fingerprint,
                    "files": {
                        filename: file_hash(job / filename) for filename in checkpoint_files[name]
                    },
                    "data": data,
                }
                write_json(checkpoint_path, checkpoints)

            def save_translation(tables):
                checkpoint_save("translation_and_tables", tables)

            progress("translate")
            if checkpoint_valid("translation_and_tables"):
                tables = checkpoints["translation_and_tables"]["data"]
            else:
                launch_engine(job, config, cache)
                progress("table_cells")
                tables = patch_tables(job, config, cache)
                save_translation(tables)
            progress("semantic_quality")
            quality = {"checked_items": 0, "corrections": 0}
            if settings.get("workflow", {}).get("semantic_quality", True):
                if checkpoint_valid("semantic_quality"):
                    quality = checkpoints["semantic_quality"]["data"]
                else:
                    quality = semantic_quality(job, config, cache)
                    if quality["corrections"]:
                        progress("repair_layout")
                        launch_engine(job, config, cache)
                        tables = patch_tables(job, config, cache)
                        save_translation(tables)
                    checkpoint_save("semantic_quality", quality)
            progress("compose")
            output = job / "bilingual.pdf"
            if (job / "review.json").exists() and json.loads((job / "review.json").read_text()).get(
                "issues"
            ):
                raise ModelError("排版引擎仍报告异常，不能标为已完成。")
            if checkpoint_valid("bilingual"):
                qa = json.loads((job / "qa-report.json").read_text())
                if not quality_matches(qa, file_hash(output), qa.get("review_pages")):
                    raise ModelError("双语断点与质检记录不一致。")
                restore_images(job, qa)
            else:
                pending = job / "bilingual.pending.pdf"
                compose(job, job / "translated.pdf", pending)
                progress("final_quality")
                qa = final_quality(job, pending)
                if qa.get("blocking_pages"):
                    raise ModelError(
                        f"右栏缺失或与英文正文重复，需复核原页 {qa['blocking_pages']}。"
                    )
                pending.replace(output)
                checkpoint_save("bilingual", qa)
            outputs["bilingual.pdf"] = str(output)
            summary = {}
            if summary_required:
                progress("summary")
                summary = automatic_summary(job, config, cache)
                make_summary(job, job / "summary.json")
                outputs.update({name: str(job / name) for name in ("summary.pdf", "summary.md")})
            usage = (
                json.loads((job / "usage.json").read_text())
                if (job / "usage.json").exists()
                else {}
            )
            result = {
                "status": "complete"
                if qa["status"] == "automatic_pass"
                else "completed_with_warnings",
                "job": str(job),
                "fingerprint": fingerprint,
                "outputs": outputs,
                "output_hashes": {name: file_hash(path) for name, path in outputs.items()},
                "human_review_required": False,
                "summary_model": summary.get("model"),
                "summary_status": "complete" if summary_required else "not_requested",
                "version": VERSION,
                "qa_sha256": file_hash(job / "qa-report.json"),
                "review_pages": qa.get("review_pages", []),
                "semantic_sample_items": quality["checked_items"],
                "automatic_corrections": quality["corrections"],
                "table_cells_patched": tables["patched_cells"],
                "warnings": qa["issues"],
                "usage": {
                    key: usage.get(key)
                    for key in (
                        "network_attempts",
                        "cache_hits",
                        "prompt_tokens_reported",
                        "completion_tokens_reported",
                        "unmetered_network_attempts",
                        "role_usage",
                    )
                },
                "limitations": qa["limitations"],
            }
            result["layout_cleanup"] = {"status": "pending"}
            write_json(job / "result.json", result)
            archive_resolved_failure()
            write_json(job / "run-state.json", {"stage": "complete", "status": result["status"]})
            record_cleanup(result)
            return result
        except Exception as error:  # noqa: BLE001 - preserve any pipeline failure for bounded agent recovery
            status = "budget_exceeded" if isinstance(error, BudgetExceeded) else "failed"
            result = {
                "status": status,
                "job": str(job),
                "stage": stage,
                "message": str(error),
                "outputs": outputs,
                "output_hashes": {name: file_hash(path) for name, path in outputs.items()},
                "summary_status": "failed" if stage == "summary" else "not_reached",
                "partial_results_preserved": True,
                "human_review_required": False,
                "note": "本次运行已有限停止；不会在中途反复请求判断、无限重试或自行提高费用上限。",
            }
            if stage == "preflight" and (job / "result.json").exists():
                return result
            write_json(job / "exceptions.json", result)
            write_json(job / "result.json", result)
            write_json(job / "run-state.json", result)
            return result
