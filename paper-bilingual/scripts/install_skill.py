#!/usr/bin/env python3
"""Install the reviewed, portable skill folder, without keys, caches or papers."""

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from datetime import datetime
from pathlib import Path

from portable import default_target, release_files, update_runtime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--destination", help="新装默认使用 ~/.agents/skills/paper-bilingual，更新沿用旧位置"
    )
    parser.add_argument("--python", help="记录本机已经验证的运行环境 Python 路径，不包含在分享包")
    parser.add_argument(
        "--update", action="store_true", help="备份并更新技能代码，保留本机运行配置和其他用户文件"
    )
    parser.add_argument("--config", help="记录本机默认模型配置路径，不包含在分享包")
    parser.add_argument("--output-root", help="记录本机默认任务输出目录")
    parser.add_argument("--check", action="store_true", help="只读比对安装目录与源码")
    args = parser.parse_args()
    source = Path(__file__).resolve().parents[1]
    codex_home = (
        Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().absolute()
    )
    try:
        target = (
            Path(args.destination).expanduser().absolute()
            if args.destination
            else default_target(Path.home(), codex_home)
        )
    except ValueError as exc:
        parser.error(str(exc))
    if target.is_symlink():
        parser.error("安装目录不能为链接。")
    target = target.resolve()
    if not args.check and (target.is_relative_to(source) or source.is_relative_to(target)):
        parser.error("安装目录与源码目录不能相互包含。")
    if target.exists() and not (args.update or args.check):
        parser.error(f"目标已存在，拒绝覆盖：{target}")
    python = Path(args.python).expanduser().absolute() if args.python else None
    if python and not python.is_file():
        parser.error("指定的 Python 路径不存在。")
    config = Path(args.config).expanduser().resolve() if args.config else None
    if config and not config.is_file():
        parser.error("指定的模型配置文件不存在。")
    backup = None
    if target.exists():
        backup_root = (
            codex_home / "skill-backups"
            if target.parent
            in (
                codex_home / "skills",
                Path.home() / ".agents/skills",
                Path.home() / ".codex/skills",
            )
            else target.parent / "skill-backups"
        )
        backup = backup_root / (target.name + "-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    changed = []
    manifest = hashlib.sha256()
    paths = release_files(source)
    if (target / "runtime.local.json").is_symlink():
        parser.error("运行配置不能为链接。")
    for path in paths:
        relative = path.relative_to(source)
        destination = target / relative
        if destination.resolve() != destination or (
            destination.exists() and not destination.is_file()
        ):
            parser.error(f"目标不是独立文件：{relative}")
    for path in paths:
        relative = path.relative_to(source)
        destination = target / relative
        manifest.update(str(relative).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
        if destination.exists() and destination.read_bytes() == path.read_bytes():
            continue
        changed.append(str(relative))
        if args.check:
            continue
        if backup and destination.exists():
            saved = backup / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destination, saved)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=destination.parent, delete=False) as stream:
            staged = Path(stream.name)
        try:
            shutil.copy2(path, staged)
            if staged.read_bytes() != path.read_bytes():
                parser.error(f"复制失败：{relative}")
            staged.replace(destination)
        finally:
            staged.unlink(missing_ok=True)
    # Preserve and retire the old flat installation only when its module has moved into engine/.
    for module in paths:
        if module.parent != source / "scripts/engine":
            continue
        old = target / "scripts" / module.name
        if (
            module.suffix not in {".py", ".js"}
            or module.name == "__init__.py"
            or not old.is_file()
            or old.is_symlink()
            or (source / "scripts" / module.name).exists()
        ):
            continue
        changed.append(str(old.relative_to(target)))
        if not args.check and backup:
            saved = backup / "scripts" / old.name
            saved.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(old, saved)
    if args.check:
        print(
            json.dumps(
                {
                    "synced": not changed,
                    "source_sha256": manifest.hexdigest(),
                    "differences": changed,
                },
                ensure_ascii=False,
            )
        )
        raise SystemExit(1 if changed else 0)
    if python or config or args.output_root:
        update_runtime(
            target,
            python=python,
            config=config,
            output_root=Path(args.output_root).expanduser().resolve() if args.output_root else None,
        )
    print(f"已安装到 {target}。在 Codex 新建对话后使用 $paper-bilingual。")
    if backup and backup.exists():
        print(f"旧版已备份到 {backup}，本机配置保持不变。")


if __name__ == "__main__":
    main()
