#!/usr/bin/env python3
"""Create a private skill runtime. Invoke using an existing Python 3.11-3.13."""

import argparse
import json
import platform
import subprocess
import sys
import venv

from pathlib import Path

from portable import update_runtime


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", required=True, help="虚拟环境目录，不要放进分享压缩包")
    parser.add_argument("--ocr", action="store_true", help="安装本地 macOS OCR 桥接")
    args = parser.parse_args()
    if platform.system() != "Darwin":
        parser.error("首版仅支持 macOS。")
    if not (3, 11) <= sys.version_info[:2] < (3, 14):
        parser.error("请使用 Python 3.11、3.12 或 3.13。Codex 内置 Python 可优先使用。")
    root = Path(__file__).resolve().parents[1]
    runtime = Path(args.runtime).expanduser().resolve()
    if not (runtime / "bin" / "python").exists():
        venv.EnvBuilder(with_pip=True).create(runtime)
    python = runtime / "bin" / "python"
    subprocess.run(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "-r",
            str(root / "requirements.txt"),
        ],
        check=True,
    )
    if args.ocr:
        subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "pyobjc-framework-Vision==12.2.2",
            ],
            check=True,
        )
    update_runtime(root, python=python)
    print(
        json.dumps(
            {"python": str(python), "next": "运行 paper.py doctor 检查环境，再配置翻译模型"},
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
