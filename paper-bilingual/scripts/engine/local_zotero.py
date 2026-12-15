"""Zotero 10 personal-library transport. Never forward credentials or follow redirects."""

import hashlib
import json
import os
import re
import stat
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .paperlib import atomic_text

BASE = "http://127.0.0.1:23119/api/"
LIB = "users/0/"


class LocalError(RuntimeError):
    def __init__(self, message, code=None):
        self.code = code
        super().__init__(message)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class LocalLibrary:
    def __init__(self, expected=None):
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect)
        self.server = None
        self.key = None
        _, headers = self.request("", raw=True)
        self.server = headers.get("Zotero-Server-ID")
        if not self.server or (expected is not None and (not expected or expected != self.server)):
            raise LocalError("Zotero 10 数据库身份缺失或不匹配，已停止。")
        name = hashlib.sha256(self.server.encode()).hexdigest() + ".key"
        self.keyfile = Path.home() / ".local/share/paper-bilingual" / name

    def request(
        self, route, method="GET", data=None, headers=None, *, raw=False, upload=False, status=None
    ):
        if route.startswith("/") or ".." in route.split("/") or not route.isascii():
            raise ValueError("无效的本地 API 路径。")
        hdr = {"Zotero-API-Version": "3"}
        if self.server and not upload:
            hdr["Zotero-Server-ID"] = self.server
        if method != "GET" and route != "local/authorize" and not upload:
            if not self.key:
                raise LocalError("需要先执行 zotero-authorize。", 401)
            hdr["Zotero-API-Key"] = self.key
        if isinstance(data, (dict, list)):
            data = json.dumps(data, ensure_ascii=False).encode()
            hdr["Content-Type"] = "application/json"
        hdr.update(headers or {})
        req = urllib.request.Request(BASE + route, method=method, headers=hdr, data=data)
        try:
            with self.opener.open(req, timeout=120 if method != "GET" else 20) as resp:
                if status and resp.status != status:
                    raise LocalError("Zotero 上传响应状态异常。")
                if (
                    self.server
                    and not upload
                    and resp.headers.get("Zotero-Server-ID") != self.server
                ):
                    raise LocalError("Zotero 响应的数据库身份不符。")
                body = resp.read()
                return (body.decode() if raw else json.loads(body) if body else None), resp.headers
        except urllib.error.HTTPError as exc:
            reason = {
                401: "授权无效，请重新授权",
                403: "访问未获批准",
                412: "库、文件或条目版本已变化，先回读核对",
                429: "请求过于频繁",
            }.get(exc.code, "请求失败")
            raise LocalError(f"Zotero HTTP {exc.code}，{reason}。", exc.code) from None
        except (OSError, ValueError) as exc:
            raise LocalError(
                f"Zotero 本地接口异常 ({type(exc).__name__})，请核对运行状态及本地 API。"
            ) from None

    def authorize(self):
        result, _ = self.request("local/authorize", "POST", {"appName": "Paper Bilingual"})
        if not result.get("remember"):
            return {
                "status": "single_use_only",
                "saved": False,
                "note": "未保存临时密钥。多步自动归档需持久授权，或使用原生导入脚本。",
            }
        key = result["key"]
        if not re.fullmatch(r"[A-Za-z0-9]{32}", key):
            raise LocalError("授权响应格式异常。")
        self.keyfile.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.check_directory()
        atomic_text(self.keyfile, key)
        return {"status": "authorized", "saved": True}

    def check_directory(self):
        folder = self.keyfile.parent
        if (
            folder.resolve() != folder
            or folder.stat().st_uid != os.getuid()
            or stat.S_IMODE(folder.stat().st_mode) & 0o077
        ):
            raise LocalError("授权目录必须为本机当前用户的私有目录。")

    def enable_write(self):
        if not self.keyfile.is_file():
            raise LocalError("未找到本库的持久授权，需执行 zotero-authorize 或使用原生导入。", 401)
        self.check_directory()
        st = self.keyfile.lstat()
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_mode & 0o077
        ):
            raise LocalError("授权文件权限或归属异常。")
        self.key = self.keyfile.read_text().strip()
        if not re.fullmatch(r"[A-Za-z0-9]{32}", self.key):
            raise LocalError("本地授权无效。", 401)

    def get(self, path):
        return self.request(LIB + path, raw=path.endswith("/file/view/url"))[0]

    def all(self, kind):
        rows = []
        seen = set()
        stamp = None
        while True:
            page, h = self.request(LIB + kind + f"?limit=100&start={len(rows)}")
            current = (h.get("Last-Modified-Version"), h.get("Total-Results"))
            if stamp and stamp != current:
                raise LocalError("Zotero 分页读取期间内容发生变化，请重新核对。")
            stamp = current
            if not isinstance(page, list):
                raise LocalError("文献库列表格式异常。")
            for row in page:
                if row["key"] in seen:
                    raise LocalError("分页条目重复。")
                seen.add(row["key"])
            rows.extend(page)
            if (
                not page
                or (current[1] is None and len(page) < 100)
                or (current[1] and len(rows) >= int(current[1]))
            ):
                if current[1] and len(rows) != int(current[1]):
                    raise LocalError("文献库分页不完整。")
                return rows

    def object(self, kind, key):
        try:
            return self.get(kind + "/" + key)["data"]
        except LocalError as exc:
            if exc.code == 404:
                return None
            raise

    def create(self, kind, obj):
        key = obj["key"]
        if self.object(kind, key) is not None:
            raise LocalError("目标键已有对象，停止创建并重新核对。")
        reply, _ = self.request(LIB + kind, "POST", [dict(obj, version=0)])
        if reply.get("failed") or "0" not in reply.get("successful", {}):
            raise LocalError("Zotero 未确认新对象，请回读后重试。")
        result = self.object(kind, key)
        if not result or result.get("deleted"):
            raise LocalError("新对象未通过回读。")
        return result

    def patch(self, row, values):
        key = row["key"]
        self.request(
            LIB + "items/" + key,
            "PATCH",
            values,
            {"If-Unmodified-Since-Version": str(row["version"])},
        )
        return self.object("items", key)

    def upload(self, key, path, sha256):
        # Never replace an existing file. The local upload token only authorizes the binary POST.
        route = LIB + "items/" + key + "/file"
        headers = {"If-None-Match": "*", "Content-Type": "application/x-www-form-urlencoded"}
        with path.open("rb") as stream:
            st = os.fstat(stream.fileno())
            if not 0 < st.st_size < 2**32:
                raise ValueError("文件大小不符合 Zotero 本地接口要求。")
            md5 = hashlib.md5(usedforsecurity=False)
            sha = hashlib.sha256()
            for part in iter(lambda: stream.read(1024 * 1024), b""):
                md5.update(part)
                sha.update(part)
            if sha.hexdigest() != sha256:
                raise ValueError("上传前文件哈希已变化。")
            params = {
                "md5": md5.hexdigest(),
                "filename": path.name,
                "filesize": st.st_size,
                "mtime": st.st_mtime_ns // 1000000,
                "contentType": "application/pdf",
            }
            reply, _ = self.request(
                route, "POST", urllib.parse.urlencode(params).encode(), headers, status=200
            )
            if reply.get("exists") == 1:
                return
            token = reply["uploadKey"]
            receive = "local/uploads/" + token
            if (
                not re.fullmatch("[A-Za-z0-9]{32}", token)
                or reply["url"] != BASE + receive
                or reply.get("prefix")
                or reply.get("suffix")
            ):
                raise LocalError("拒绝非预期上传地址或格式。")
            stream.seek(0)
            self.request(
                receive,
                "POST",
                stream,
                {"Content-Type": "application/octet-stream", "Content-Length": str(st.st_size)},
                raw=True,
                upload=True,
                status=201,
            )
        self.request(
            route,
            "POST",
            urllib.parse.urlencode({"upload": token}).encode(),
            headers,
            raw=True,
            status=204,
        )
