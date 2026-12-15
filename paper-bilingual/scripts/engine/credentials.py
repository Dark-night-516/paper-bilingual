"""Resolve a configured secret without printing it or saving it with paper data."""

from __future__ import annotations

import getpass
import os
import subprocess
import sys


class CredentialError(RuntimeError):
    pass


def api_key(provider):
    env_name = provider.get("api_key_env", "")
    value = os.environ.get(env_name, "") if env_name else ""
    if value:
        return value
    service = provider.get("api_key_keychain_service", "")
    if service:
        if sys.platform != "darwin":
            raise CredentialError("此凭据配置需要 macOS 钥匙串。")
        account = provider.get("api_key_keychain_account") or getpass.getuser()
        try:
            result = subprocess.run(
                ["/usr/bin/security", "find-generic-password", "-a", account, "-s", service, "-w"],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise CredentialError(
                "读取已配置的钥匙串项目失败或超时，请在本机检查解锁和访问授权。"
            ) from None
        if result.returncode or not result.stdout.strip():
            raise CredentialError(
                "已配置的钥匙串项目不存在或不可访问；请在本机保存密钥并完成系统授权。"
            )
        return result.stdout.strip()
    if env_name:
        raise CredentialError(f"缺少环境变量 {env_name}，请通过本机配置提供密钥。")
    return ""
