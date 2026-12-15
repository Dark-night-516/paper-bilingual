#!/usr/bin/env python3
"""Interactive first configuration. Only macOS security handles the API key."""

import getpass
import json
import secrets
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from engine.paperlib import write_json
from portable import public_template


def validate(url, model):
    parsed = urlsplit(url)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or any(c.isspace() for c in url)
        or not parsed.path.endswith("/chat/completions")
        or parsed.scheme not in (("http", "https") if loopback else ("https",))
    ):
        raise ValueError(
            "请填写不带凭据和查询参数的完整 HTTPS 地址，以 /chat/completions 结尾。本机也支持 HTTP。"
        )
    if (
        parsed.port == 0
        or not model
        or model.startswith(("sk-", "replace-with-"))
        or any(c.isspace() for c in model)
    ):
        raise ValueError("请检查端口和模型 ID。密钥只在系统密码提示中输入。")
    return loopback


def configure(cfg, template):
    if cfg.is_symlink() or cfg.read_bytes() != template:
        raise ValueError(
            "仅支持初次配置。已有设置不会被覆盖，需要修改请查看 references/models.md。"
        )
    print("配置兼容 Chat Completions 的接口。不会联网或试译。请勿在下面两项中输入密钥。")
    url = input("1. 完整接口地址（以 /chat/completions 结尾）> ").strip()
    model = input("2. 服务商提供的模型 ID > ").strip()
    local = validate(url, model)
    data = json.loads(template)
    provider = data["models"]["custom"]
    provider.update(url=url, model=model, api_key_env="")
    use_key = not local or input("本机服务是否需要密钥？需要请输入 y > ").strip().lower() == "y"
    print(f"论文文本将发给 {urlsplit(url).netloc}，请核对服务商。外部服务可能计费。")
    if input("3. 确认请键入 yes，其他输入退出 > ").strip() != "yes":
        print("已取消，配置未更改。")
        return
    if use_key:
        service = "paper-bilingual.custom." + secrets.token_hex(6)
        print("请在接下来的系统密码提示中输入 API Key。输入时不会显示字符。")
        subprocess.run(
            [
                "/usr/bin/security",
                "add-generic-password",
                "-a",
                getpass.getuser(),
                "-s",
                service,
                "-T",
                "",
                "-w",
            ],
            check=True,
        )
        provider["api_key_keychain_service"] = service
        print("钥匙串项目名（如需删除请按此名称查找）", service)
    if cfg.is_symlink() or cfg.read_bytes() != template:
        raise ValueError("本地配置已发生变化，未覆盖。")
    write_json(cfg, data)
    print("配置已保存，尚未验证连通性。在 Codex 新对话中输入 $paper-bilingual 只做本地自检。")


def main():
    if sys.platform != "darwin" or not sys.stdin.isatty():
        sys.exit("请本人在 Mac 本机终端打开 Configure.command，不能通过聊天或管道输入密钥。")
    try:
        runtime = json.loads((HERE.parent / "runtime.local.json").read_text())
        configure(Path(runtime["config"]), public_template(HERE.parent))
    except (KeyboardInterrupt, EOFError):
        sys.exit("已取消。")
    except (OSError, KeyError, TypeError, subprocess.CalledProcessError):
        sys.exit("请检查安装路径、文件权限和钥匙串授权。不要将密钥发到对话中。")
    except ValueError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
