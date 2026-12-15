"""A release must install from the extracted ZIP without local runtime files."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from _skill_path import SCRIPTS
from portable import FILES, release_files, update_runtime

SKILL = Path(SCRIPTS).parent
ROOT = SKILL.parent


class DistributionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def invoke(self, *args, check=True):
        return subprocess.run(
            [sys.executable, "-B", *args],
            cwd=self.root,
            check=check,
            text=True,
            capture_output=True,
        )

    def test_archive_install_and_source_match(self):
        package = ROOT / "tools/package_skill.py"
        old = self.root / "paper-bilingual.zip"
        old.write_bytes(b"history")

        def build():
            return Path(self.invoke(package, "--output-dir", self.root).stdout.strip())

        path = build()
        self.assertEqual(build(), path)
        self.assertEqual(old.read_bytes(), b"history")
        with zipfile.ZipFile(path) as z:
            self.assertEqual(z.namelist(), ["paper-bilingual/" + f for f in FILES])
            z.extractall(self.root)
        extracted = self.root / "paper-bilingual"
        target = self.root / "installed"
        self.invoke(extracted / "scripts/install_skill.py", "--destination", target)
        self.assertEqual(
            sorted(str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()),
            sorted(FILES),
        )
        for name in FILES:
            self.assertEqual((target / name).read_bytes(), (SKILL / name).read_bytes(), name)
        result = self.invoke(SKILL / "scripts/install_skill.py", "--destination", target, "--check")
        self.assertTrue(json.loads(result.stdout)["synced"])
        self.invoke(target / "scripts/paper.py", "doctor")

    def test_private_files_never_installed_or_retired(self):
        src = self.root / "src"
        target = self.root / "target"
        for path in release_files(SKILL):
            dest = src / path.relative_to(SKILL)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        for name in (
            "references/private.json",
            "scripts/engine/local.py",
            "scripts/.env",
            "runtime.local.json",
        ):
            (src / name).write_text("private")
        (target / "scripts").mkdir(parents=True)
        local = target / "scripts/local.py"
        local.write_text("mine")
        self.invoke(src / "scripts/install_skill.py", "--destination", target, "--update")
        self.assertEqual(local.read_text(), "mine")
        self.assertEqual(
            {str(p.relative_to(target)) for p in target.rglob("*") if p.is_file()},
            {*FILES, "scripts/local.py"},
        )

    def test_missing_or_linked_source_stops_before_copy(self):
        with self.assertRaises(ValueError):
            release_files(self.root)
        (self.root / FILES[0]).symlink_to(SKILL / FILES[0])
        with self.assertRaisesRegex(ValueError, FILES[0]):
            release_files(self.root)

    def test_runtime_merge_and_link_protection(self):
        path = self.root / "runtime.local.json"
        update_runtime(self.root, config="a", output_root="b", python="old")
        update_runtime(self.root, python="new")
        self.assertEqual(
            json.loads(path.read_text()), {"config": "a", "output_root": "b", "python": "new"}
        )
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        original = path.rename(self.root / "saved.json")
        path.symlink_to(original)
        with self.assertRaises(ValueError):
            update_runtime(self.root, config="wrong")
        self.assertEqual(json.loads(original.read_text())["config"], "a")

    def test_installer_rejects_unsafe_destinations_before_updates(self):
        target = self.root / "target"
        target.mkdir()
        (target / "scripts").symlink_to(self.root)
        result = self.invoke(
            SKILL / "scripts/install_skill.py", "--destination", target, "--update", check=False
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((target / "SKILL.md").exists())

    def test_init_config_is_private_editable_and_never_overwrites(self):
        from engine.model_client import ModelError, load_config

        cfg = self.root / "private/client.json"
        command = [SKILL / "scripts/paper.py", "init-config", "--config", cfg]
        self.assertEqual(json.loads(self.invoke(*command).stdout)["model_requests"], 0)
        self.assertEqual(cfg.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(ModelError):
            load_config(cfg)
        data = json.loads(cfg.read_text())
        provider = data["models"]["custom"]
        self.assertEqual((provider["url"], provider["model"]), ("", ""))
        provider.update(url="https://example.invalid/api", model="test")
        cfg.write_text(json.dumps(data))
        self.assertNotEqual(self.invoke(*command, check=False).returncode, 0)
        for role in ("translation", "analysis", "summary", "quality"):
            self.assertEqual(load_config(cfg, role)[2], provider)
        provider["api_key"] = "synthetic"
        cfg.write_text(json.dumps(data))
        with self.assertRaisesRegex(ModelError, "api_key_env"):
            load_config(cfg)

    def test_edited_public_template_blocks_distribution(self):
        src = self.root / "src"
        for path in release_files(SKILL):
            dest = src / path.relative_to(SKILL)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        (src / "references/config.example.json").write_text('{"private":"do not distribute"}')
        with self.assertRaisesRegex(ValueError, "模板"):
            release_files(src)
