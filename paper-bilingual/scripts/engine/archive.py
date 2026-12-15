"""Validate the exact staged batch, then import managed attachments through Zotero 10."""

import hashlib
import json
from pathlib import Path

from . import batch_workflow as wf
from .batch_catalog import pdf_filename
from .evidence import invalid_images, quality_matches
from .local_zotero import LocalError, LocalLibrary
from .paperlib import file_hash, write_json
from .supervision import observations, read, reserve_attempt, snapshot
from .zotero_duplicates import canonical, local_file


def verify_plan(batch, state):
    root = batch / "temp"
    path = root / "zotero-plan.json"
    js = root / "zotero-import.js"
    if any(p.is_symlink() for p in root.rglob("*")):
        raise ValueError("任务中存在链接，停止归档。")
    plan = read(path)
    sha = state.get("plan_sha256")
    if (
        not sha
        or file_hash(path) != sha
        or any(plan.get(k) != state.get(k) for k in ("batch_id", "root_collection", "server_id"))
    ):
        raise ValueError("计划哈希、库或批次不符，请重建计划。")
    if plan["receipt_path"] != str(root / "zotero-receipt.json") or plan["guard_path"] != str(
        batch / ".zotero-operation"
    ):
        raise ValueError("计划路径不匹配。")
    if js.read_bytes() != wf.import_script(path, plan, sha).encode():
        raise ValueError("导入脚本与引擎模板不一致，禁止运行。")
    ready = [d for d in state["documents"] if d["status"] == "ready"]
    if len(ready) != len(plan["items"]) or len({d["id"] for d in ready}) != len(ready):
        raise ValueError("计划文献缺失或重复。")
    for d, e in zip(ready, plan["items"]):
        job = root / d["id"]
        if (
            d["source_sha256"] != e["source_sha256"]
            or file_hash(d["source"]) != d["id"]
            or d.get("revision") != wf.revision(job)
        ):
            raise ValueError("原文或任务修订已变化。")
        if (
            any(
                e[k] != d["catalog"][k]
                for k in ("title_en", "title_zh", "doi", "collection_path", "filename")
            )
            or pdf_filename(e["title_zh"]) != e["filename"]
        ):
            raise ValueError("归档题名或分类不符合计划。")
        files = [("original", job / "original.pdf", d["id"])]
        if e["language"] != d.get("language", "en"):
            raise ValueError("计划语言不匹配。")
        if e["language"] != "zh":
            sha_pdf = d["product"]["sha256"]
            qa = read(job / "qa-report.json")
            if (
                file_hash(job / "bilingual.pdf") != sha_pdf
                or not quality_matches(qa, sha_pdf, d.get("pipeline", {}).get("review_pages") or [])
                or invalid_images(job, qa)
                or (
                    d.get("pipeline", {}).get("qa_sha256")
                    and file_hash(job / "qa-report.json") != d["pipeline"]["qa_sha256"]
                )
            ):
                raise ValueError("双语成品与质检记录不符。")
            files.append(("bilingual", job / "export" / e["filename"], sha_pdf))
        if e["files"] != [{"kind": k, "path": str(p), "sha256": h} for k, p, h in files] or any(
            file_hash(p) != h for _, p, h in files
        ):
            raise ValueError("待导入文件路径、内容或种类不符。")
    return plan


def plan_status(folder):
    batch = Path(folder).resolve()
    state = wf.load_state(batch)
    plan = verify_plan(batch, state)
    pending = snapshot(batch)["pending_review_by_id"]
    return {
        "status": "verified",
        "batch_id": state["batch_id"],
        "plan_sha256": state["plan_sha256"],
        "items": len(plan["items"]),
        "server_bound": bool(state.get("server_id")),
        "pending_review_by_id": pending,
        "writes_performed": False,
    }


def bind(batch, server):
    batch = Path(batch).resolve()
    with wf.batch_lock(batch):
        state = wf.load_state(batch)
        if state.get("server_id"):
            raise ValueError("已绑定的批次禁止重新绑定。")
        lib = LocalLibrary(server)
        if not server or lib.server != server:
            raise ValueError("必须核对原数据库身份。")
        from .zotero_duplicates import verify_existing

        for d in state["documents"]:
            if d["status"] == "skipped_existing":
                verify_existing(d, lib.get)
        if (batch / "temp/zotero-receipt.json").exists():
            raise ValueError("历史批次已有回执，请在原库按原流程核验收尾。")
        state.update(server_id=server, phase="processing")
        state.pop("plan_sha256", None)
        wf.save_state(batch, state)
        write_json(batch / "temp/zotero-plan.json", {"status": "needs_regeneration"})
        return {"status": "bound", "next_action": "resume_batch"}


def owned_key(lib, *parts):
    seed = json.dumps(
        [lib.server, "users/0", "paper-bilingual", *parts], ensure_ascii=False
    ).encode()
    return "".join(
        "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"[c & 31] for c in hashlib.sha256(seed).digest()[:8]
    )


def tags(data):
    return {t["tag"] for t in data.get("tags", [])}


def doi(value):
    return (value or "").strip().lower().removeprefix("https://doi.org/")


class Archive:
    def __init__(self, lib, root):
        self.lib = lib
        self.root = root
        self.collections = [r["data"] for r in lib.all("collections")]
        self.parents = [
            r["data"]
            for r in lib.all("items")
            if r["data"]["itemType"] not in ("attachment", "annotation", "note")
            and not r["data"].get("deleted")
        ]

    def collection(self, names):
        parent = False
        for name in [self.root, *names]:
            matches = [
                c
                for c in self.collections
                if c["name"] == name and (c.get("parentCollection") or False) == parent
            ]
            if len(matches) > 1:
                raise ValueError("重复分类，暂停归档。")
            if not matches:
                created = self.lib.create(
                    "collections",
                    {
                        "key": owned_key(self.lib, "collection", parent, name),
                        "name": name,
                        "parentCollection": parent,
                    },
                )
                if created["name"] != name or (created.get("parentCollection") or False) != parent:
                    raise ValueError("分类回读不匹配。")
                self.collections.append(created)
                matches = [created]
            parent = matches[0]["key"]
        return parent

    def parent(self, e):
        tag = "paper-bilingual:source:" + e["source_sha256"]
        title = canonical(e["title_en"])
        source_doi = doi(e["doi"])

        def matches(data):
            return (
                tag in tags(data)
                or canonical(data.get("title", "")) == title
                or (source_doi and doi(data.get("DOI")) == source_doi)
            )

        found = [p for p in self.parents if matches(p)]
        if len(found) > 1:
            raise ValueError("多个父条目匹配，需人工判断。")
        if found:
            data = self.lib.object("items", found[0]["key"])
            if not data or data.get("deleted") or not matches(data):
                raise ValueError("父条目已变动。")
            current = doi(data.get("DOI"))
            if (current and source_doi and source_doi != current) or (
                canonical(data.get("title", "")) != title
                and not (source_doi and current == source_doi)
            ):
                raise ValueError("父条目题名或 DOI 冲突。")
        collection = self.collection(e["collection_path"])
        if not found:
            data = self.lib.create(
                "items",
                {
                    "key": owned_key(self.lib, "parent", e["source_sha256"]),
                    "itemType": "document",
                    "title": e["title_en"],
                    "shortTitle": e["title_zh"],
                    "tags": [{"tag": tag}],
                    "collections": [collection],
                },
            )
            self.parents.append(data)
        else:
            additions = {}
            if tag not in tags(data):
                additions["tags"] = [*data.get("tags", []), {"tag": tag}]
            if collection not in data.get("collections", []):
                additions["collections"] = [*data.get("collections", []), collection]
            if additions:
                data = self.lib.patch(data, additions)
        if not data or tag not in tags(data) or collection not in data["collections"]:
            raise ValueError("父条目写入回读失败。")
        return data["key"], collection

    def attach(self, e, parent, item):
        kind, sha = item["kind"], item["sha256"]
        path = Path(item["path"])
        title = "原文" if kind == "original" else e["title_zh"]
        labels = [f"paper-bilingual:{kind}:{sha}"]
        if kind == "bilingual":
            labels.append(f"paper-bilingual:pair:{e['source_sha256']}:{sha}")
        key = owned_key(self.lib, "attachment", parent, kind, sha, path.name)

        def valid(child):
            return (
                child
                and child.get("itemType") == "attachment"
                and child.get("parentItem") == parent
                and child.get("linkMode") == "imported_file"
                and not child.get("deleted")
                and child.get("contentType") == "application/pdf"
            )

        def receipt(k, p):
            if (
                p.is_relative_to(path.parents[2])
                or file_hash(p) != sha
                or (kind == "bilingual" and p.name != path.name)
            ):
                raise ValueError("托管文件校验失败。")
            return {"kind": kind, "key": k, "path": str(p), "sha256": sha}

        for row in self.lib.get(f"items/{parent}/children"):
            child = row["data"]
            if not valid(child):
                continue
            try:
                actual = local_file(self.lib.get, row["key"])
            except LocalError as exc:
                if exc.code != 404:
                    raise
                continue
            except (ValueError, OSError):
                continue
            if (kind == "original" or actual.name == path.name) and file_hash(actual) == sha:
                return receipt(row["key"], actual)
        child = self.lib.object("items", key)
        if not child:
            child = self.lib.create(
                "items",
                {
                    "key": key,
                    "itemType": "attachment",
                    "parentItem": parent,
                    "linkMode": "imported_file",
                    "filename": path.name,
                    "title": title,
                    "contentType": "application/pdf",
                    "tags": [{"tag": t} for t in labels],
                },
            )
        if (
            not valid(child)
            or not set(labels) <= tags(child)
            or child.get("filename") != path.name
            or child.get("md5")
        ):
            raise ValueError("附件已存在或归属不明确，禁止覆盖。")
        self.lib.upload(key, path, sha)
        return receipt(key, local_file(self.lib.get, key))

    def store(self, e):
        parent, collection = self.parent(e)
        row = {
            "source_sha256": e["source_sha256"],
            "parent_key": parent,
            "collection_key": collection,
            "attachments": [self.attach(e, parent, f) for f in e["files"]],
            "status": "imported",
        }
        wf.verify_import(e, row, self.root, getter=self.lib.get)
        return row


def import_batch(folder, confirmed, agent):
    batch = Path(folder).resolve()
    with wf.batch_lock(batch):
        state = wf.load_state(batch)
        plan = verify_plan(batch, state)
        if (
            not state.get("server_id")
            or confirmed != state["plan_sha256"]
            or not agent.strip()
            or len(agent) > 80
        ):
            raise ValueError("必须核对库身份、执行者和当前计划哈希。")
        view = snapshot(batch)
        if (
            view["pending_review_by_id"]
            or view["pending"]
            or state["phase"] == "waiting_credentials"
        ):
            raise ValueError("还有待处理任务或待核对的页面。")
        lib = LocalLibrary(state["server_id"])
        path = Path(plan["receipt_path"])
        old = read(path)
        if old and (
            old.get("batch_id") != plan["batch_id"]
            or old.get("server_id", lib.server) != lib.server
        ):
            raise ValueError("回执属于其他批次或库。")
        prior = {
            r["source_sha256"]: r for r in old.get("items", []) if r.get("status") == "imported"
        }
        if len(old.get("items", [])) != len({r["source_sha256"] for r in old.get("items", [])}):
            raise ValueError("回执中存在重复来源，请先核对。")
        rows = []
        todo = []
        for e in plan["items"]:
            row = prior.get(e["source_sha256"])
            if row and old.get("plan_sha256") == confirmed:
                try:
                    wf.verify_import(e, row, state["root_collection"], getter=lib.get)
                    rows.append(row)
                    continue
                except ValueError:
                    pass
            todo.append(e)
        logs = observations(batch / "temp", state["batch_id"])
        receipt = {
            "server_id": lib.server,
            "batch_id": plan["batch_id"],
            "plan_sha256": confirmed,
            "root_collection": plan["root_collection"],
            "items": rows,
        }
        if todo:
            lib.enable_write()
            archive = Archive(lib, state["root_collection"])
            for e in todo:
                if len(logs["attempts"].get(e["source_sha256"], [])) >= 3:
                    rows.append(
                        {
                            "source_sha256": e["source_sha256"],
                            "status": "failed",
                            "message": "已达导入恢复上限。",
                        }
                    )
                    continue
                reserve_attempt(logs, {"items": [e]}, agent, "local_api")
                logs.update(agent=agent, updated_at=wf.now(), next_action="batch-finish")
                write_json(batch / "temp/supervision.json", logs)
                try:
                    rows.append(archive.store(e))
                except (ValueError, RuntimeError, OSError, KeyError) as exc:
                    rows.append(
                        {
                            "source_sha256": e["source_sha256"],
                            "status": "failed",
                            "message": str(exc)[:400],
                        }
                    )
                    write_json(path, receipt)
                    if isinstance(exc, LocalError) and exc.code not in (400, 404):
                        raise
                write_json(path, receipt)
        write_json(path, receipt)
        failed = sum(r["status"] != "imported" for r in rows)
        return {
            "status": "needs_agent_recovery" if failed else "needs_verification",
            "imported": len(rows) - failed,
            "failed": failed,
            "receipt": str(path),
            "next_action": "batch-finish",
        }
