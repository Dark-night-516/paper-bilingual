import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import _skill_path  # noqa: F401
from engine.credentials import CredentialError, api_key


class CredentialTests(unittest.TestCase):
    def test_environment_key_takes_precedence(self):
        with (
            patch.dict(os.environ, {"TEST_PAPER_KEY": "synthetic"}),
            patch("engine.credentials.subprocess.run") as runner,
        ):
            self.assertEqual(
                api_key(
                    {"api_key_env": "TEST_PAPER_KEY", "api_key_keychain_service": "paper.test"}
                ),
                "synthetic",
            )
            runner.assert_not_called()

    def test_keychain_only_returns_secret_to_caller(self):
        with (
            patch("engine.credentials.sys.platform", "darwin"),
            patch(
                "engine.credentials.subprocess.run",
                return_value=SimpleNamespace(returncode=0, stdout="synthetic-secret\n"),
            ) as runner,
        ):
            self.assertEqual(
                api_key(
                    {"api_key_keychain_service": "paper.test", "api_key_keychain_account": "test"}
                ),
                "synthetic-secret",
            )
        self.assertEqual(
            runner.call_args.args[0],
            ["/usr/bin/security", "find-generic-password", "-a", "test", "-s", "paper.test", "-w"],
        )

    def test_keychain_error_does_not_expose_process_output(self):
        with (
            patch("engine.credentials.sys.platform", "darwin"),
            patch(
                "engine.credentials.subprocess.run",
                return_value=SimpleNamespace(
                    returncode=1, stdout="secret-do-not-leak", stderr="secret-do-not-leak"
                ),
            ),
            self.assertRaises(CredentialError) as caught,
        ):
            api_key({"api_key_keychain_service": "paper.test"})
        self.assertNotIn("secret-do-not-leak", str(caught.exception))

    def test_unauthenticated_provider_does_not_read_keychain(self):
        with patch("engine.credentials.subprocess.run") as runner:
            self.assertEqual(api_key({}), "")
            runner.assert_not_called()
