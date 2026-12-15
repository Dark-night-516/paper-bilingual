#!/usr/bin/env python3
"""Install for Codex, or prepare a standalone macOS runtime for manual use."""

import argparse
import json
import os
import platform
import shlex
import subprocess
import sys
import venv
from pathlib import Path

from portable import create_config, default_target, release_files, update_runtime

ROOT = Path(__file__).resolve().parents[1]


def prepare_runtime(runtime, ocr):
    python = runtime / "bin/python"
    if not python.exists():
        venv.EnvBuilder(with_pip=True).create(runtime)
    if not (runtime / "pyvenv.cfg").is_file() or not python.is_file():
        raise ValueError("目标并非 Python 虚拟环境，已停止。请检查 runtime 目录。")
    subprocess.run(
        [
            str(python),
            "-I",
            "-c",
            "import sys; sys.exit(not (sys.prefix != sys.base_prefix and (3,11)<=sys.version_info[:2]<(3,14)))",
        ],
        check=True,
    )
    packages = ["-r", str(ROOT / "requirements.txt")]
    if ocr:
        packages.append("pyobjc-framework-Vision==12.2.2")
    subprocess.run(
        [str(python), "-I", "-m", "pip", "install", "--disable-pip-version-check", *packages],
        check=True,
    )
    imports = "import pymupdf, babeldoc, bitstring" + (", Vision" if ocr else "")
    subprocess.run([str(python), "-I", "-c", imports], check=True)
    return python


def install(base, target):
    release_files(ROOT)
    base = base.expanduser().absolute()
    runtime, cfg = base / "runtime", base / "config.local.json"
    launcher = base / "Configure.command"
    if target.is_symlink() or target.exists():
        raise ValueError("已有安装或同名目录，未覆盖。请先自检，更新见 references/install.md。")
    if any(p.is_symlink() for p in (base, runtime, cfg, launcher)):
        raise ValueError("安装路径含链接，已停止。请按手动安装说明检查路径。")
    if base.resolve().is_relative_to(ROOT) or target.resolve().is_relative_to(ROOT):
        raise ValueError("安装与配置目录必须位于技能源码目录外。")
    if launcher.exists() or (cfg.exists() and not cfg.is_file()):
        raise ValueError("配置入口或配置路径冲突，未覆盖，请按手动安装说明检查。")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    python = prepare_runtime(runtime, True)
    if not cfg.exists():
        create_config(ROOT, cfg)
    installer = [
        str(python),
        "-B",
        str(ROOT / "scripts/install_skill.py"),
        "--destination",
        str(target),
    ]
    subprocess.run(
        [
            *installer,
            "--python",
            str(python),
            "--config",
            str(cfg),
            "--output-root",
            str(base / "output"),
        ],
        check=True,
    )
    subprocess.run([*installer, "--check"], check=True)
    command = shlex.join([str(python), "-IB", str(target / "scripts/configure.py")])
    with os.fdopen(os.open(launcher, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700), "w") as stream:
        stream.write("#!/bin/sh\nexec " + command + "\n")
    return {
        "installed": True,
        "skill": str(target),
        "configure": str(launcher),
        "model_requests": 0,
        "next": "已安装并核对文件。模型尚未实测。可先运行仓库中的合成示例，或在本机打开配置向导。",
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--install", action="store_true", help="首次安装到 Codex，包含 macOS OCR")
    mode.add_argument("--runtime", type=Path, help="手动模式，仅准备指定虚拟环境并记录到本地")
    parser.add_argument("--ocr", action="store_true", help="手动模式也安装 macOS OCR 桥接")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("首版仅支持 macOS。")
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        parser.error("请使用 Python 3.11、3.12 或 3.13。可优先检查 Codex 内置 Python。")
    try:
        if args.install:
            home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
            result = install(
                Path.home() / ".local/share/paper-bilingual", default_target(Path.home(), home)
            )
        else:
            python = prepare_runtime(args.runtime.expanduser().resolve(), args.ocr)
            update_runtime(ROOT, python=python)
            result = {
                "python": str(python),
                "next": "运行 paper.py doctor 检查环境，再配置翻译模型",
            }
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    except subprocess.CalledProcessError:
        parser.error("子步骤未通过，请检查上方错误和 references/install.md，不要继续翻译。")
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
