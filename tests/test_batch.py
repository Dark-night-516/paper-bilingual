import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine.batch_catalog import pdf_filename
from engine.batch_workflow import (
    advance,
    export_plan,
    finish,
    initialize,
    load_state,
    save_state,
    verify_import,
)
from engine.model_client import ModelError
from engine.paperlib import file_hash, write_json


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "inputs"
        self.source.mkdir()
        self.pdf = self.source / "paper.pdf"
        fixture(self.pdf)
        self.config = self.root / "config.json"
        write_json(
            self.config,
            {
                "translation_model": "stub",
                "models": {"stub": {"url": "http://localhost:8000/test"}},
            },
        )
        self.batch = self.root / "batch"

    def tearDown(self):
        self.temp.cleanup()

    def initialize(self):
        return initialize(self.source, self.config, self.batch, "独立测试分类", False)

    def ready(self):
        state = self.initialize()
        doc = state["documents"][0]
        job = self.batch / "temp" / doc["id"]
        job.mkdir()
        shutil.copy2(self.pdf, job / "original.pdf")
        shutil.copy2(self.pdf, job / "bilingual.pdf")
        doc.update(
            status="ready",
            catalog={
                "title_en": "A Synthetic Paper for Pipeline Testing",
                "title_zh": "流程测试用合成论文",
                "doi": None,
                "collection_path": ["软件验证", "文档处理"],
                "filename": "流程测试用合成论文.pdf",
            },
        )
        save_state(self.batch, state)
        plan = export_plan(self.batch, state)
        return state, plan

    def receipt(self, plan):
        entry = plan["items"][0]
        stored = self.root / "storage"
        stored.mkdir()
        attachments, children, urls = [], [], {}
        for i, file in enumerate(entry["files"]):
            name = "original.pdf" if file["kind"] == "original" else entry["filename"]
            dest = stored / name
            shutil.copy2(file["path"], dest)
            key = "ATTACH" + str(i)
            attachments.append(
                {"kind": file["kind"], "key": key, "path": str(dest), "sha256": file["sha256"]}
            )
            children.append(
                {"key": key, "data": {"parentItem": "PARENT", "linkMode": "imported_file"}}
            )
            urls["items/" + key + "/file/view/url"] = dest.as_uri()
        row = {
            "status": "imported",
            "source_sha256": entry["source_sha256"],
            "parent_key": "PARENT",
            "collection_key": "LEAF",
            "attachments": attachments,
        }
        responses = {
            **urls,
            "items/PARENT": {
                "data": {
                    "title": entry["title_en"],
                    "itemType": "document",
                    "collections": ["LEAF"],
                }
            },
            "items/PARENT/children": children,
            "collections/LEAF": {"data": {"name": "文档处理", "parentCollection": "MID"}},
            "collections/MID": {"data": {"name": "软件验证", "parentCollection": "ROOT"}},
            "collections/ROOT": {"data": {"name": "独立测试分类", "parentCollection": False}},
        }
        write_json(
            self.batch / "temp/zotero-receipt.json", {"batch_id": plan["batch_id"], "items": [row]}
        )
        return row, responses

    def test_source_duplicates_are_deduplicated(self):
        shutil.copy2(self.pdf, self.source / "copy.PDF")
        state = self.initialize()
        self.assertEqual(state["input_count"], 2)
        self.assertEqual(len(state["documents"]), 1)
        self.assertEqual(len(state["documents"][0]["duplicate_inputs"]), 1)

    def test_unowned_output_is_not_reused_or_deleted(self):
        self.batch.mkdir()
        sentinel = self.batch / "important.txt"
        sentinel.write_text("keep")
        with self.assertRaisesRegex(ValueError, "非空"):
            self.initialize()
        self.assertEqual(sentinel.read_text(), "keep")

    def test_source_within_batch_rejected(self):
        with self.assertRaises(ValueError):
            initialize(self.pdf, self.config, self.source, "分类", False)

    def test_failed_document_does_not_stop_other_documents_and_retry_is_bounded(self):
        other = self.source / "other.pdf"
        other.write_bytes(b"invalid PDF")

        def fake_run(source, config, job, cache, *, summary_required):
            self.assertFalse(summary_required)
            job.mkdir(parents=True, exist_ok=True)
            if Path(source) == other.resolve():
                return {"status": "failed", "message": "bad PDF"}
            shutil.copy2(source, job / "original.pdf")
            shutil.copy2(source, job / "bilingual.pdf")
            return {"status": "complete"}

        data = {
            "title_en": "Synthetic",
            "title_zh": "合成测试",
            "doi": None,
            "collection_path": ["软件"],
            "filename": "合成测试.pdf",
        }
        with (
            patch("engine.batch_workflow.detect_language", return_value="en"),
            patch("engine.batch_workflow.run", side_effect=fake_run) as runner,
            patch("engine.batch_workflow.catalog", return_value=data),
        ):
            first = advance(self.source, self.config, self.batch)
            self.assertEqual(first["ready"], 1)
            self.assertEqual(len(first["failed"]), 1)
            for _ in range(4):
                advance(self.source, self.config, self.batch, retry_failed=True)
            self.assertEqual(
                runner.call_count, 4
            )  # two initial papers, two failed-paper recoveries
        self.assertTrue(self.pdf.exists())

    def test_verified_import_deletes_only_owned_temp_and_retains_report(self):
        _state, plan = self.ready()
        row, responses = self.receipt(plan)

        # Bind the real verifier to a fake read-only API while retaining hash/file checks.
        def verified(entry, receipt, root):
            return verify_import(entry, receipt, root, getter=responses.__getitem__)

        original_hash = file_hash(self.pdf)
        with patch("engine.batch_workflow.verify_import", side_effect=verified):
            result = finish(self.batch)
        self.assertEqual(result["status"], "complete")
        self.assertFalse((self.batch / "temp").exists())
        self.assertEqual([p.name for p in self.batch.iterdir()], ["任务处理总结.md"])
        self.assertEqual(file_hash(self.pdf), original_hash)
        self.assertTrue(all(Path(a["path"]).is_file() for a in row["attachments"]))

    def test_linked_attachment_or_corrupt_file_blocks_cleanup(self):
        state, plan = self.ready()
        row, responses = self.receipt(plan)
        responses["items/PARENT/children"][0]["data"]["linkMode"] = "linked_file"
        with self.assertRaisesRegex(ValueError, "托管"):
            verify_import(plan["items"][0], row, state["root_collection"], responses.__getitem__)
        responses["items/PARENT/children"][0]["data"]["linkMode"] = "imported_file"
        Path(row["attachments"][1]["path"]).write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify_import(plan["items"][0], row, state["root_collection"], responses.__getitem__)
        with patch("engine.batch_workflow.verify_import", side_effect=ValueError("bad hash")):
            result = finish(self.batch)
        self.assertEqual(result["phase"], "needs_codex_recovery")
        self.assertTrue((self.batch / "temp").exists())

    def test_unresolved_archive_retains_final_pdfs_before_cleanup(self):
        self.ready()
        result = finish(self.batch, close_failures=True)
        self.assertEqual(result["status"], "partial")
        files = list((self.batch / "待归档").rglob("*.pdf"))
        self.assertEqual(len(files), 2)
        self.assertFalse((self.batch / "temp").exists())

    def test_wrong_collection_parent_is_rejected(self):
        state, plan = self.ready()
        row, responses = self.receipt(plan)
        responses["collections/ROOT"]["data"]["parentCollection"] = "OLD_ROOT"
        with self.assertRaisesRegex(ValueError, "根节点"):
            verify_import(plan["items"][0], row, state["root_collection"], responses.__getitem__)

    def test_config_change_or_owner_change_blocks_cleanup(self):
        self.initialize()
        write_json(self.batch / "temp/.paper-bilingual-owner.json", {"batch_id": "wrong"})
        with self.assertRaises(ValueError):
            load_state(self.batch)
        self.assertTrue(self.pdf.exists())

    def test_filename_is_chinese_and_byte_bounded(self):
        name = pdf_filename("中文/标题:" + "测试" * 100)
        self.assertNotIn("/", name)
        self.assertLessEqual(len(name.encode()), 224)
        with self.assertRaises(ModelError):
            pdf_filename("English only")

    def test_chinese_paper_skips_translation_and_exports_one_original(self):
        data = {
            "title_en": "中文论文",
            "title_zh": "中文论文",
            "doi": None,
            "collection_path": ["中文研究"],
            "filename": "中文论文.pdf",
        }
        with (
            patch("engine.batch_workflow.detect_language", return_value="zh"),
            patch("engine.batch_workflow.run") as translator,
            patch("engine.batch_workflow.catalog", return_value=data),
        ):
            result = advance(self.source, self.config, self.batch)
        translator.assert_not_called()
        self.assertEqual(result["ready"], 1)
        plan = json.loads((self.batch / "temp/zotero-plan.json").read_text())
        self.assertEqual(plan["items"][0]["language"], "zh")
        self.assertEqual([f["kind"] for f in plan["items"][0]["files"]], ["original"])

    def test_english_plan_cannot_omit_bilingual_attachment(self):
        state, plan = self.ready()
        row, responses = self.receipt(plan)
        plan["items"][0]["files"] = plan["items"][0]["files"][:1]
        row["attachments"] = row["attachments"][:1]
        with self.assertRaisesRegex(ValueError, "种类"):
            verify_import(plan["items"][0], row, state["root_collection"], responses.__getitem__)

    def test_shared_authentication_failure_stops_remaining_model_calls(self):
        other = self.source / "other.pdf"
        other.write_bytes(self.pdf.read_bytes() + b"\n")
        with (
            patch("engine.batch_workflow.detect_language", return_value="en"),
            patch(
                "engine.batch_workflow.run",
                return_value={"status": "failed", "message": "模型接口 HTTP 401，停止调用。"},
            ) as runner,
        ):
            result = advance(self.source, self.config, self.batch)
        self.assertEqual(runner.call_count, 1)
        self.assertEqual(result["phase"], "waiting_credentials")
        state = load_state(self.batch)
        self.assertEqual(sum(d["status"] == "pending" for d in state["documents"]), 1)

    def test_explicit_provider_correction_preserves_usage_and_limits(self):
        from engine.batch_workflow import reconfigure

        state = self.initialize()
        job = self.batch / "temp" / state["documents"][0]["id"]
        job.mkdir()
        write_json(job / "usage.json", {"network_attempts": 5, "prompt_tokens_reported": 100})
        before = (job / "usage.json").read_bytes()
        config = self.root / "school.json"
        write_json(
            config,
            {
                "translation_model": "school",
                "models": {"school": {"url": "https://school.example/v1/chat/completions"}},
            },
        )
        result = reconfigure(self.batch, config)
        self.assertTrue(result["budgets_preserved"])
        self.assertEqual((job / "usage.json").read_bytes(), before)
        self.assertEqual(load_state(self.batch)["config"], str(config.resolve()))
        raised = self.root / "raised.json"
        write_json(
            raised,
            {
                "translation_model": "school",
                "models": {"school": {"url": "https://school.example/v1/chat/completions"}},
                "limits": {"max_requests_per_document": 999},
            },
        )
        with self.assertRaisesRegex(ValueError, "上限"):
            reconfigure(self.batch, raised)


if __name__ == "__main__":
    unittest.main()
