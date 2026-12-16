"""One explicit release manifest shared by installation, verification and packaging."""

import hashlib
import json
import os
import tempfile
from pathlib import Path

FILES = (
    "LICENSE",
    "SKILL.md",
    "agents/openai.yaml",
    "assets/book.svg",
    "assets/book.png",
    "references/batch.md",
    "references/config.example.json",
    "references/install.md",
    "references/models.md",
    "references/sources.md",
    "references/summary.md",
    "references/validated-environment.txt",
    "requirements.txt",
    "scripts/engine/__init__.py",
    "scripts/engine/archive.py",
    "scripts/engine/automated_tasks.py",
    "scripts/engine/automatic_quality.py",
    "scripts/engine/automatic_run.py",
    "scripts/engine/babel_engine.py",
    "scripts/engine/batch_catalog.py",
    "scripts/engine/batch_translate.py",
    "scripts/engine/batch_workflow.py",
    "scripts/engine/calendar_dates.py",
    "scripts/engine/credentials.py",
    "scripts/engine/evidence.py",
    "scripts/engine/font_compat.py",
    "scripts/engine/layout_cleanup.py",
    "scripts/engine/layout_compat.py",
    "scripts/engine/local_zotero.py",
    "scripts/engine/model_client.py",
    "scripts/engine/native_ocr.py",
    "scripts/engine/overrides.py",
    "scripts/engine/paperlib.py",
    "scripts/engine/summary_pdf.py",
    "scripts/engine/supervision.py",
    "scripts/engine/zotero_duplicates.py",
    "scripts/engine/zotero_import.js",
    "scripts/configure.py",
    "scripts/install_skill.py",
    "scripts/paper.py",
    "scripts/portable.py",
    "scripts/setup.py",
)


# Only the reviewed public template can be distributed, even if someone edits it in place.
TEMPLATE_SHA256 = "6da3bf09bb6cee0c6c457bb4d3d4867352a6ca3176515275792c363ede25b32e"


def default_target(home, codex_home):
    """Use the current user location for new installs. Never shadow an existing copy."""
    candidates = [
        folder.expanduser().absolute() / "skills/paper-bilingual"
        for folder in (home / ".agents", codex_home, home / ".codex")
    ]
    existing = {p.resolve(): p for p in candidates if p.exists() or p.is_symlink()}
    if len(existing) > 1:
        raise ValueError("检测到多个安装位置。请核对来源，用 --destination 明确指定目标。")
    return next(iter(existing.values()), candidates[0])


def public_template(skill):
    path = skill / "references/config.example.json"
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != TEMPLATE_SHA256:
        raise ValueError("公开模板已变化，拒绝复制。请在技能目录外的本地副本中配置接口。")
    return data


def create_config(skill, destination):
    dest = Path(destination).expanduser().absolute()
    if dest.resolve().is_relative_to(skill.resolve()) or dest.is_symlink():
        raise ValueError("请指定技能目录外的独立配置文件。")
    data = public_template(skill)
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(data)
    return dest


def release_files(skill):
    root = Path(skill).resolve()
    paths = [root / name for name in FILES]
    for path in paths:
        if path.resolve() != path or not path.is_file():
            raise ValueError(f"发布文件缺失或为链接：{path.relative_to(root)}")
    public_template(root)
    return paths


def update_runtime(skill, **changes):
    """Preserve machine-specific settings. Never copy them from the source tree."""
    path = skill / "runtime.local.json"
    if path.is_symlink():
        raise ValueError("运行配置不能为链接。")
    data = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError("本地运行配置应为 JSON 对象。")
    data.update({k: str(v) for k, v in changes.items() if v is not None})
    with tempfile.NamedTemporaryFile(dir=skill, delete=False, mode="w", encoding="utf8") as f:
        temp = Path(f.name)
        try:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
