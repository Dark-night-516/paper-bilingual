"""Build a deterministic, source-only skill archive without overwriting prior releases."""

import argparse
import hashlib
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "paper-bilingual"
sys.path.insert(0, str(SKILL / "scripts"))
from portable import release_files


def package(output_dir):
    paths = release_files(SKILL)
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output_dir) as tmp:
        staged = Path(tmp) / "skill.zip"
        with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in paths:
                info = zipfile.ZipInfo(path.relative_to(ROOT).as_posix())
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
        digest = hashlib.sha256(staged.read_bytes()).hexdigest()
        output = output_dir / f"paper-bilingual-{digest[:12]}.zip"
        try:
            output.hardlink_to(staged)
        except FileExistsError:
            if output.is_symlink() or output.read_bytes() != staged.read_bytes():
                raise
        return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    print(package(parser.parse_args().output_dir))
