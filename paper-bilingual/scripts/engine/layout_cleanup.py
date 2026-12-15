"""Release only BabelDOC scratch PDFs produced by a verified job, under its task lock."""

import json
import os
import stat
from contextlib import ExitStack, contextmanager
from pathlib import Path

from .paperlib import file_hash

SCRATCH = ("input.pdf", "temp_subset_input_mono.pdf", "temp_subset_output_mono.pdf")


@contextmanager
def _body_dir(job):
    # Anchor unlink operations to the opened directory, never to paths supplied by a manifest.
    with ExitStack() as stack:
        fd = None
        for part in (job, "engine-work", "body"):
            fd = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


def _signature(fd, name):
    try:
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError(f"非独立普通文件，保留 {name}")
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def snapshot(job):
    """None means unknown ownership. Never fail translation just to collect cleanup data."""
    try:
        with _body_dir(job) as fd:
            return {name: sig for name in SCRATCH if (sig := _signature(fd, name))}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None


def generated_files(job, before):
    after = snapshot(job)
    if before is None or after is None:
        return None
    return {name: sig for name, sig in after.items() if before.get(name) != sig}


def cleanup_layout(job, output, expected_hash):
    """Best effort. Missing evidence or unresolved issues always preserve the working files."""
    job, output = Path(job), Path(output)
    report = {"status": "retained", "removed": [], "bytes": 0}
    try:
        current = snapshot(job)
        if current == {}:
            return {**report, "status": "empty"}
        if current is None:
            return {**report, "reason": "工作目录或临时文件不安全或不可读取"}
        translation = json.loads((job / "translation.json").read_text())
        owned = translation.get("layout_scratch")
        if not owned or any(current[name] != owned.get(name) for name in current):
            return {**report, "reason": "临时文件未登记或已变更"}
        qa = json.loads((job / "qa-report.json").read_text())
        review = json.loads((job / "review.json").read_text())
        if (
            translation.get("status") != "translated"
            or translation.get("issues") != 0
            or review.get("issues") != []
            or qa.get("status") != "automatic_pass"
            or qa.get("issues") != []
            or qa.get("blocking_pages")
        ):
            return {**report, "reason": "尚有质检警告或待复核项"}
        if (
            not expected_hash
            or qa.get("output_sha256") != expected_hash
            or file_hash(output) != expected_hash
            or translation.get("body_sha256") != file_hash(job / "body.pdf")
        ):
            return {**report, "reason": "正文或成品哈希与记录不符"}
        with _body_dir(job) as fd:
            for name, sig in current.items():
                if _signature(fd, name) != sig:
                    raise ValueError(f"临时文件已变更，保留 {name}")
                os.unlink(name, dir_fd=fd)
                report["removed"].append(name)
                report["bytes"] += sig[2]
        report["status"] = "cleaned"
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        report.update(status="partial" if report["removed"] else "retained", reason=str(exc)[:240])
    return report
