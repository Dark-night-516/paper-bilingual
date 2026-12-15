"""Bind final quality, review images and resumable outputs to the same PDF."""

import hashlib
import json

from .paperlib import file_hash, render_pages, write_json

COMPLETED = {"complete": "automatic_pass", "completed_with_warnings": "completed_with_warnings"}


def quality_matches(report, sha, pages, status=None):
    expected = COMPLETED.get(status)
    return bool(
        sha
        and isinstance(report, dict)
        and report.get("output_sha256") == sha
        and report.get("status") in COMPLETED.values()
        and (status is None or report["status"] == expected)
        and report.get("blocking_pages") == []
        and isinstance(pages, list)
        and all(type(n) is int and n > 0 for n in pages)
        and report.get("review_pages") == pages
    )


def image_path(job, n):
    return job / "review-pages" / f"page-{n:04d}.png"


def image_hashes(job, pages):
    return {str(n): file_hash(image_path(job, n)) for n in pages}


def invalid_images(job, report):
    # Old jobs have no generation hashes. They still require the files and a separate review.
    hashes = report.get("review_sha256")
    bad = []
    for n in report["review_pages"]:
        path = image_path(job, n)
        if (
            path.resolve() != path
            or not path.is_file()
            or (
                hashes is not None
                and (not isinstance(hashes, dict) or hashes.get(str(n)) != file_hash(path))
            )
        ):
            bad.append(n)
    return bad


def restore_images(job, report):
    bad = invalid_images(job, report)
    if not bad:
        return
    render_pages(job / "bilingual.pdf", job / "review-pages", bad, scale=1)
    if invalid_images(job, report):
        raise ValueError("重新渲染的页图与原质检记录不符，请检查渲染环境。")


def completed_quality(job, result):
    path = job / "qa-report.json"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if result.get("qa_sha256") and file_hash(path) != result["qa_sha256"]:
            return None
        qa = json.loads(path.read_text())
    except (ValueError, OSError):
        return None
    sha = result.get("output_hashes", {}).get("bilingual.pdf")
    return (
        qa if quality_matches(qa, sha, result.get("review_pages"), result.get("status")) else None
    )


def restore_missing_report(job, result):
    """Recover only an absent file from an independently hashed checkpoint, never overwrite."""
    path = job / "qa-report.json"
    if path.is_symlink() or path.exists():
        return
    checkpoint = job / "checkpoints.json"
    if checkpoint.is_symlink() or not checkpoint.is_file():
        return
    entry = json.loads(checkpoint.read_text()).get("bilingual", {})
    files = entry.get("files", {})
    qa = entry.get("data", {})
    sha = result["output_hashes"]["bilingual.pdf"]
    encoded = json.dumps(qa, ensure_ascii=False, indent=2).encode()
    digest = hashlib.sha256(encoded).hexdigest()
    if (
        entry.get("fingerprint") == result["fingerprint"]
        and files.get("bilingual.pdf") == sha
        and files.get("qa-report.json") == digest
        and result.get("qa_sha256", digest) == digest
        and quality_matches(qa, sha, result.get("review_pages"), result["status"])
    ):
        write_json(path, qa)
