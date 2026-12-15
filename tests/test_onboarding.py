"""First use must work without a model, a real Codex home or Keychain access."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import _skill_path  # noqa: F401
import configure
import setup as bootstrap
from portable import default_target, public_template, release_files

TEMPLATE = public_template(bootstrap.ROOT)


class Onboarding(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve() / "Mac user's 测试"
        self.base = self.home / "data"
        self.codex = self.home / "Codex Dir"
        self.target = self.codex / "skills/paper-bilingual"
        self.cfg = self.base / "config.local.json"
        self.base.mkdir(parents=True)

    def install(self):
        with patch.object(bootstrap, "prepare_runtime", return_value=Path(sys.executable)):
            return bootstrap.install(self.base, self.target)

    def test_current_and_legacy_locations(self):
        current = self.home / ".agents/skills/paper-bilingual"
        self.assertEqual(default_target(self.home, self.codex), current)
        self.target.mkdir(parents=True)
        self.assertEqual(default_target(self.home, self.codex), self.target)
        current.mkdir(parents=True)
        with self.assertRaises(ValueError):
            default_target(self.home, self.codex)

    def test_first_install_isolated_without_secrets(self):
        result = self.install()
        self.assertEqual(result["model_requests"], 0)
        self.assertEqual(self.cfg.read_bytes(), TEMPLATE)
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads((self.target / "runtime.local.json").read_text())["config"], str(self.cfg)
        )
        for path in release_files(bootstrap.ROOT):
            self.assertEqual(
                path.read_bytes(), (self.target / path.relative_to(bootstrap.ROOT)).read_bytes()
            )
        self.assertTrue(os.access(result["configure"], os.X_OK))
        proc = subprocess.run([result["configure"]], capture_output=True, text=True, input="secret")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("Configure.command", proc.stderr)
        self.assertNotIn("secret", proc.stderr)
        self.assertEqual(self.cfg.read_bytes(), TEMPLATE)
        with patch.object(bootstrap, "prepare_runtime") as prepare:
            with self.assertRaises(ValueError):
                bootstrap.install(self.base, self.target)
            prepare.assert_not_called()

    def test_preserves_old_private_configuration(self):
        self.cfg.write_text("custom settings")
        self.install()
        with self.assertRaises(ValueError):
            configure.configure(self.cfg, TEMPLATE)
        self.assertEqual(self.cfg.read_text(), "custom settings")

    def test_linked_config_blocked_before_pip(self):
        self.cfg.symlink_to(self.home / "missing")
        with patch.object(bootstrap, "prepare_runtime") as prepare:
            with self.assertRaises(ValueError):
                bootstrap.install(self.base, self.target)
            prepare.assert_not_called()

    def test_rejects_credential_urls_remote_http_and_base_urls(self):
        for url in (
            "http://external.test/chat/completions",
            "https://external.test/v1",
            "https://a:b@external.test/chat/completions",
            "https://external.test/chat/completions?key=x",
            "https://external.test/chat/completions#x",
            "ftp://localhost/chat/completions",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                configure.validate(url, "sample")

    def invoke(self, answers, failure=False):
        self.cfg.write_bytes(TEMPLATE)
        with (
            patch("builtins.input", side_effect=answers),
            patch("builtins.print"),
            patch.object(configure.subprocess, "run") as run,
        ):
            if failure:
                run.side_effect = subprocess.CalledProcessError(1, ["security"])
            configure.configure(self.cfg, TEMPLATE)
            return run

    def test_no_key_in_files_or_command_arguments(self):
        args = ["https://service.test/v1/chat/completions", "demo", "yes"]
        run = self.invoke(args)
        run.assert_called_once()
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:2], ["/usr/bin/security", "add-generic-password"])
        self.assertEqual(cmd[-1], "-w")
        self.assertNotIn("-U", cmd)
        self.assertNotIn("-A", cmd)
        model = json.loads(self.cfg.read_text())["models"]["custom"]
        self.assertIn(model["api_key_keychain_service"], cmd)
        self.assertEqual(model["api_key_env"], "")
        self.assertNotIn("api_key", model)
        self.assertEqual(self.cfg.stat().st_mode & 0o777, 0o600)

    def test_cancel_or_keychain_failure_keeps_template(self):
        args = ["https://service.test/v1/chat/completions", "sample"]
        self.invoke([*args, "no"]).assert_not_called()
        self.assertEqual(self.cfg.read_bytes(), TEMPLATE)
        with self.assertRaises(subprocess.CalledProcessError):
            self.invoke([*args, "yes"], failure=True)
        self.assertEqual(self.cfg.read_bytes(), TEMPLATE)

    def test_loopback_without_auth(self):
        self.invoke(
            ["http://127.0.0.1:8000/v1/chat/completions", "sample", "n", "yes"]
        ).assert_not_called()
        model = json.loads(self.cfg.read_text())["models"]["custom"]
        self.assertEqual(model["api_key_env"], "")
        self.assertNotIn("api_key_keychain_service", model)

    def test_feedback_allowlist(self):
        self.install()
        command = [sys.executable, "-B", str(self.target / "scripts/paper.py"), "doctor", "--share"]
        for content, valid in (
            ("invalid", False),
            (TEMPLATE.decode(), False),
            (
                TEMPLATE.decode()
                .replace('"url": ""', '"url": "https://private.test/chat/completions"')
                .replace('"model": ""', '"model": "private-model"'),
                True,
            ),
        ):
            self.cfg.write_text(content)
            output = subprocess.check_output(command, text=True)
            self.assertNotIn(str(self.home), output)
            self.assertNotIn("private", output)
            self.assertNotIn("PAPER_TRANSLATOR_API_KEY", output)
            self.assertEqual(json.loads(output)["model_config_valid"], valid)
        self.assertNotEqual(
            subprocess.run([*command, "--check-credentials"], capture_output=True).returncode, 0
        )
