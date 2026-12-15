"""Exercise the actual CLI engine and Zotero request serialization without network or credentials."""

import hashlib
import json
import shutil
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine import archive, automatic_run
from engine import batch_workflow as wf
from engine import supervision as sup
from engine.local_zotero import BASE, LocalError, LocalLibrary
from engine.overrides import override_path
from engine.paperlib import file_hash, write_json


class Response:
    def __init__(self, body, code, headers):
        self.headers = headers
        self.status = code
        self.body = (body if isinstance(body, str) else json.dumps(body)).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def read(self):
        return self.body


class FakeServer:
    """Only the subset used by this client, including optimistic writes and binary staging."""

    def __init__(self, root):
        self.server = "mock"
        self.storage = root / "storage"
        self.key = "k" * 32
        self.token = "t" * 32
        self.data = {"items": {}, "collections": {}}
        self.files = {}
        self.posts = 0
        self.fail = False
        self.host = BASE
        self.remember = True

    def open(self, req, timeout):
        path = req.full_url.removeprefix(BASE)
        method = req.get_method()
        h = {k.lower(): v for k, v in req.header_items()}
        response = {"Zotero-Server-ID": self.server}

        def reply(data="", code=200):
            return Response(data, code, response)

        def error(code):
            raise urllib.error.HTTPError(req.full_url, code, "test", {}, None)

        if not path:
            return reply()
        if path == "local/uploads/" + self.token:
            assert "zotero-api-key" not in h and "zotero-server-id" not in h
            assert h["content-type"] == "application/octet-stream"
            self.staged = req.data.read()
            assert int(h["content-length"]) == len(self.staged)
            assert hashlib.md5(self.staged).hexdigest() == self.meta["md5"]
            if self.fail:
                error(500)
            return reply(code=201)
        assert h["zotero-server-id"] == self.server
        if path == "local/authorize":
            return reply({"key": self.key, "remember": self.remember})
        assert path.startswith("users/0/")
        parts = path.split("?")[0].split("/")[2:]
        kind = parts[0]
        db = self.data[kind]
        if method != "GET":
            self.posts += 1
            assert h["zotero-api-key"] == self.key
        else:
            assert "zotero-api-key" not in h
        if len(parts) == 1:
            if method == "GET":
                response.update({"Total-Results": str(len(db)), "Last-Modified-Version": "1"})
                return reply(list(db.values()))
            obj = json.loads(req.data)[0]
            k = obj["key"]
            assert k not in db and obj["version"] == 0
            obj["version"] = 1
            db[k] = {"data": obj, "key": k}
            return reply({"successful": {"0": db[k]}, "failed": {}})
        k = parts[1]
        if k not in db:
            error(404)
        if len(parts) == 2:
            if method == "PATCH":
                obj = db[k]["data"]
                assert h["if-unmodified-since-version"] == str(obj["version"])
                obj.update(json.loads(req.data))
                return reply(code=204)
            return reply(db[k])
        if parts[2] == "children":
            return reply([v for v in db.values() if v["data"].get("parentItem") == k])
        if method == "GET":
            if k not in self.files:
                error(404)
            return reply(self.files[k].as_uri())
        assert parts[2] == "file" and h["if-none-match"] == "*" and k not in self.files
        data = dict(urllib.parse.parse_qsl(req.data.decode()))
        if "upload" not in data:
            self.meta = data
            return reply(
                {
                    "uploadKey": self.token,
                    "url": self.host + "local/uploads/" + self.token,
                    "prefix": "",
                    "suffix": "",
                }
            )
        assert data["upload"] == self.token
        path = self.storage / k / self.meta["filename"]
        path.parent.mkdir(parents=True)
        path.write_bytes(self.staged)
        self.files[k] = path
        db[k]["data"]["md5"] = self.meta["md5"]
        return reply(code=204)


class Supervision(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.pdf = self.root / "source.pdf"
        fixture(self.pdf)
        self.config = self.root / "test.json"
        self.cfg = {
            "translation_model": "local",
            "models": {"local": {"url": "http://localhost:8000/test"}},
        }
        write_json(self.config, self.cfg)
        self.batch = self.root / "batch"
        self.server = FakeServer(self.root)
        self.enterContext(patch("urllib.request.build_opener", return_value=self.server))
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.lib = LocalLibrary()

    def prepare(self, review=True):
        self.lib.authorize()
        state = wf.initialize(self.pdf, self.config, self.batch, "自动分类文献", False)
        state.update(server_id=self.lib.server, phase="needs_zotero_import")
        doc = state["documents"][0]
        self.doc = doc["id"]
        self.job = self.batch / "temp" / self.doc
        self.job.mkdir()
        shutil.copy2(self.pdf, self.job / "original.pdf")
        out = self.job / "bilingual.pdf"
        out.write_bytes(self.pdf.read_bytes() + b"\n% synthetic bilingual")
        pages = [2] if review else []
        (self.job / "review-pages").mkdir()
        self.img = self.job / "review-pages/page-0002.png"
        self.img.write_bytes(b"synthetic page")
        write_json(
            self.job / "qa-report.json",
            {
                "output_sha256": file_hash(out),
                "review_pages": pages,
                "blocking_pages": [],
                "status": "automatic_pass",
            },
        )
        doc.update(
            status="ready",
            language="en",
            pipeline={"review_pages": pages},
            product={"sha256": file_hash(out)},
            catalog={
                "title_en": "Title for a test paper",
                "title_zh": "测试题名",
                "filename": "测试题名.pdf",
                "doi": None,
                "collection_path": ["论文", "研究"],
            },
        )
        wf.save_state(self.batch, state)
        self.plan = wf.export_plan(self.batch, state)
        self.sha = state["plan_sha256"]

    def review(self):
        return sup.handoff(
            self.batch, agent="Antigravity", document=self.doc, pages=[2], next_action="verify"
        )

    def test_import_verify_and_cleanup(self):
        self.prepare()
        self.assertEqual(archive.plan_status(self.batch)["pending_review_by_id"], {self.doc: [2]})
        with self.assertRaisesRegex(ValueError, "待核对"):
            archive.import_batch(self.batch, self.sha, "agent")
        self.assertFalse(self.server.posts)
        self.review()
        result = archive.import_batch(self.batch, self.sha, "agent")
        self.assertEqual(result["status"], "needs_verification")
        self.assertEqual(len(self.server.files), 2)
        writes = self.server.posts
        archive.import_batch(self.batch, self.sha, "agent")
        self.assertEqual(self.server.posts, writes)
        finished = wf.finish(self.batch)
        self.assertTrue(finished["temp_deleted"])
        self.assertEqual(finished["verified_archives"], 1)
        self.assertTrue(self.pdf.exists())
        self.assertIn("Antigravity", Path(finished["report"]).read_text())
        self.assertEqual(len(list(self.batch.iterdir())), 1)

    def test_recover_interrupted_upload_without_duplicate_attachment(self):
        self.prepare(False)
        self.server.fail = True
        with self.assertRaises(LocalError):
            archive.import_batch(self.batch, self.sha, "a")
        self.assertEqual(wf.finish(self.batch)["phase"], "needs_codex_recovery")
        self.server.fail = False
        archive.import_batch(self.batch, self.sha, "b")
        self.assertEqual(len(self.server.data["items"]), 3)
        self.assertEqual(len(sup.handoff(self.batch)["import_attempts"][self.doc]), 2)
        self.assertEqual(wf.finish(self.batch)["status"], "complete")

    def test_changed_library_cannot_write_or_clean(self):
        self.prepare(False)
        self.server.server = "other"
        with self.assertRaises(LocalError):
            archive.import_batch(self.batch, self.sha, "a")
        with self.assertRaises(LocalError):
            wf.finish(self.batch, True)
        self.assertFalse(self.server.posts)
        self.assertTrue(self.job.exists())

    def test_untrusted_upload_url_never_receives_bytes(self):
        self.prepare(False)
        self.server.host = "https://example.invalid/"
        with self.assertRaisesRegex(LocalError, "上传地址"):
            archive.import_batch(self.batch, self.sha, "a")
        self.assertFalse(hasattr(self.server, "staged"))

    def test_single_use_not_persisted(self):
        self.server.remember = False
        self.assertFalse(self.lib.authorize()["saved"])
        self.assertFalse(self.lib.keyfile.exists())

    def test_handoff_evidence_invalidates(self):
        self.prepare()
        before = (self.batch / "temp/batch-state.json").read_bytes()
        self.assertFalse(self.review()["pending_review_by_id"])
        self.assertEqual(sup.handoff(self.batch)["supervisor"], "Antigravity")
        self.img.write_bytes(b"new")
        self.assertTrue(sup.handoff(self.batch)["pending_review_by_id"])
        self.review()
        (self.job / "bilingual.pdf").write_bytes(b"other")
        self.assertTrue(sup.handoff(self.batch)["pending_review_by_id"])
        self.assertEqual(before, (self.batch / "temp/batch-state.json").read_bytes())
        with self.assertRaises(ValueError):
            archive.plan_status(self.batch)

    def test_image_changed_before_first_review_blocks_import(self):
        self.prepare()
        qa = self.job / "qa-report.json"
        write_json(qa, {**json.loads(qa.read_text()), "review_sha256": {"2": file_hash(self.img)}})
        self.img.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "页图"):
            self.review()
        with self.assertRaisesRegex(ValueError, "质检"):
            archive.plan_status(self.batch)
        self.assertFalse(self.server.posts)

    def test_same_provider_checked_once(self):
        with patch("engine.supervision.api_key") as key:
            sup.diagnostic(self.config, True)
            key.assert_called_once()
        with (
            patch.object(automatic_run, "resolve_api_key") as key,
            patch.object(automatic_run, "inspect_pdf", side_effect=RuntimeError("stop")),
        ):
            automatic_run.run(self.pdf, self.config, self.root / "job")
            key.assert_called_once()

    def test_tampered_plan_script_or_export(self):
        self.prepare(False)
        for f in [
            self.batch / "temp/zotero-plan.json",
            self.batch / "temp/zotero-import.js",
            self.job / "export/测试题名.pdf",
        ]:
            content = f.read_bytes()
            f.write_bytes(content + b" ")
            with self.assertRaises(ValueError):
                archive.import_batch(self.batch, self.sha, "a")
            f.write_bytes(content)
        with self.assertRaises(ValueError):
            archive.import_batch(self.batch, "wrong", "a")
        self.assertFalse(self.server.posts)

    def test_initial_and_two_retries(self):
        self.prepare(False)
        self.server.fail = True
        for i in range(3):
            with self.assertRaises(LocalError):
                archive.import_batch(self.batch, self.sha, "a")
        count = self.server.posts
        self.assertEqual(archive.import_batch(self.batch, self.sha, "b")["failed"], 1)
        self.assertEqual(self.server.posts, count)

    def test_existing_parent_preserves_metadata(self):
        self.prepare(False)
        parent = {
            "itemType": "journalArticle",
            "key": "PARENT22",
            "version": 5,
            "title": "Title for a test paper",
            "tags": [{"tag": "keep"}],
            "collections": ["EXISTING"],
        }
        self.server.data["items"]["PARENT22"] = {"key": "PARENT22", "data": parent}
        archive.import_batch(self.batch, self.sha, "a")
        self.assertIn("EXISTING", parent["collections"])
        self.assertIn({"tag": "keep"}, parent["tags"])
        self.assertEqual(wf.finish(self.batch)["status"], "complete")

    def test_dry_run_never_initializes_batch(self):
        shutil.copy2(self.pdf, self.root / "dup.PDF")
        (self.root / "broken.pdf").write_bytes(b"not a pdf")
        before = set(self.root.iterdir())
        with patch("engine.model_client.ModelClient.call", side_effect=AssertionError):
            result = sup.preview(self.root, self.config, self.batch, False, "测试", self.lib)
        self.assertEqual(set(self.root.iterdir()), before)
        self.assertEqual((result["unique"], result["duplicates"]), (2, 1))
        self.assertEqual(result["counts"]["review"], 1)
        self.assertEqual(result["counts"]["translate"], 1)
        self.assertEqual(self.server.posts, 0)
        with self.assertRaisesRegex(ValueError, "已改变"):
            wf.advance(
                self.root,
                self.config,
                self.batch,
                "不同分类",
                check_library=True,
                library=self.lib,
                preview_id=result["preview_id"],
            )
        self.assertFalse((self.batch / "temp").exists())

    def test_dynamic_roles_preflight(self):
        for role, summary, quality, stops in [
            ("summary", True, True, True),
            ("summary", False, True, False),
            ("quality", True, False, False),
            ("quality", True, True, True),
        ]:
            cfg = {**self.cfg, "roles": {role: "absent"}, "workflow": {"semantic_quality": quality}}
            cfg["models"]["absent"] = {
                "url": "https://example.invalid",
                "api_key_env": "PAPER_TEST_MISSING",
            }
            write_json(self.config, cfg)
            with patch.object(automatic_run, "inspect_pdf", side_effect=RuntimeError("test stop")):
                ans = automatic_run.run(
                    self.pdf, self.config, self.root / "single", summary_required=summary
                )
            self.assertEqual(ans["stage"], "preflight" if stops else "inspect")

    def test_legacy_override_conflict(self):
        old = self.root / "catalog.codex.json"
        write_json(old, {"a": 1})
        self.assertEqual(override_path(self.root, "catalog"), old)
        write_json(self.root / "catalog.agent.json", {"a": 2})
        with self.assertRaises(ValueError):
            override_path(self.root, "catalog")

    def test_stale_preview_cannot_trigger_paid_work(self):
        sig = sup.preview(self.pdf, self.config, self.batch, False, "分类", self.lib)["preview_id"]
        self.pdf.write_bytes(self.pdf.read_bytes() + b"\n% changed")
        with patch.object(wf, "run") as run, self.assertRaisesRegex(ValueError, "已改变"):
            wf.advance(
                self.pdf,
                self.config,
                self.batch,
                "分类",
                library=self.lib,
                check_library=True,
                preview_id=sig,
            )
        run.assert_not_called()

    def test_diagnostics_do_not_print_credentials(self):
        self.cfg["models"]["local"]["api_key_env"] = "DUMMY_KEY"
        write_json(self.config, self.cfg)
        with patch.dict("os.environ", {"DUMMY_KEY": "test-password-do-not-print"}):
            result = sup.diagnostic(self.config, True)
        self.assertNotIn("test-password-do-not-print", json.dumps(result))
        self.assertTrue(result["roles"]["summary"]["credentials_available"])
        self.assertTrue(result["translation_and_quality_same_model"])
        self.assertEqual(self.server.posts, 0)

    def test_mismatched_receipt_server_retains_work(self):
        self.prepare(False)
        result = archive.import_batch(self.batch, self.sha, "a")
        receipt = Path(result["receipt"])
        write_json(receipt, {**json.loads(receipt.read_text()), "server_id": "wrong"})
        self.assertEqual(wf.finish(self.batch)["phase"], "needs_codex_recovery")
        self.assertTrue(self.job.is_dir())

    def test_chinese_only_preview_to_managed_archive(self):
        with (
            patch("engine.supervision.detect_language", return_value="zh"),
            patch("engine.batch_catalog.detect_language", return_value="zh"),
            patch.object(
                wf,
                "catalog",
                return_value={
                    "title_en": "中文论文测试标题",
                    "title_zh": "中文论文测试标题",
                    "collection_path": ["测试"],
                    "filename": "中文论文测试标题.pdf",
                    "doi": None,
                },
            ),
            patch.object(wf, "run", side_effect=AssertionError),
        ):
            sig = sup.preview(self.pdf, self.config, self.batch, False, "分类", self.lib)[
                "preview_id"
            ]
            result = wf.advance(
                self.pdf,
                self.config,
                self.batch,
                "分类",
                library=self.lib,
                check_library=True,
                preview_id=sig,
                refresh=True,
            )
        self.assertEqual(result["ready"], 1)
        self.lib.authorize()
        sha = archive.plan_status(self.batch)["plan_sha256"]
        self.assertEqual(archive.import_batch(self.batch, sha, "test")["imported"], 1)
        self.assertEqual(len(self.server.files), 1)
        self.assertEqual(wf.finish(self.batch)["status"], "complete")

    def test_only_verified_archives_allow_cleanup(self):
        self.prepare(False)
        archive.import_batch(self.batch, self.sha, "a")
        next(iter(self.server.files.values())).write_bytes(b"wrong")
        self.assertEqual(wf.finish(self.batch)["phase"], "needs_codex_recovery")
        self.assertTrue(self.job.exists())
        closed = wf.finish(self.batch, True)
        self.assertEqual(closed["status"], "partial")
        self.assertTrue((Path(closed["preserved"][0]) / "测试题名.pdf").exists())
