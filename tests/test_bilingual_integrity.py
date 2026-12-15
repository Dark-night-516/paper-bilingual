"""Offline integration checks for the skill's failure boundaries."""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz
from test_automation import response
from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine import batch_workflow as workflow
from engine.batch_catalog import catalog
from engine.batch_translate import validate_translation
from engine.model_client import ModelClient, ModelError, terms_for, translation_messages
from engine.paperlib import file_hash, write_json
from engine.zotero_duplicates import check_existing


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "source.pdf"
        fixture(self.source)
        self.batch = self.root / "batch"
        self.config = self.root / "cfg.json"
        write_json(
            self.config,
            {
                "translation_model": "stub",
                "models": {"stub": {"url": "http://localhost:8000/test"}},
                "limits": {"max_input_characters_per_call": 4800, "min_interval_seconds": 0},
            },
        )
        self.sha = file_hash(self.source)
        self.job = self.batch / "temp" / self.sha

    def fail_catalog(self):
        def translated(source, config, job, cache, *, summary_required):
            self.assertFalse(summary_required)
            shutil.copy2(source, job / "original.pdf")
            (job / "bilingual.pdf").write_bytes(b"unique synthetic translation")
            return {"status": "complete"}

        with (
            patch.object(workflow, "run", side_effect=translated),
            patch.object(workflow, "detect_language", return_value="en"),
            patch.object(workflow, "catalog", side_effect=ModelError("bad catalog")),
        ):
            status = workflow.advance(self.source, self.config, self.batch)
            self.assertEqual(status["phase"], "needs_codex_recovery")
        self.assertEqual(
            json.loads((self.batch / "temp/zotero-plan.json").read_text())["items"], []
        )

    def test_catalog_retry_does_not_rerun_translation(self):
        self.fail_catalog()
        data = {
            "title_en": "A Synthetic Paper for Pipeline Testing",
            "title_zh": "测试论文",
            "doi": None,
            "filename": "测试论文.pdf",
            "collection_path": ["测试"],
        }
        with (
            patch.object(workflow, "run") as translate,
            patch.object(workflow, "catalog", return_value=data),
        ):
            result = workflow.advance(self.source, self.config, self.batch, retry_failed=True)
            translate.assert_not_called()
            self.assertEqual(result["ready"], 1)

    def test_unplanned_product_survives_close(self):
        self.fail_catalog()
        self.assertEqual(workflow.finish(self.batch)["phase"], "needs_codex_recovery")
        self.assertTrue((self.job / "bilingual.pdf").is_file())
        result = workflow.finish(self.batch, True)
        self.assertTrue(result["temp_deleted"])
        copies = self.batch / "待归档" / self.sha
        self.assertEqual(file_hash(copies / "原文.pdf"), self.sha)
        self.assertEqual(
            next(copies.glob("双语*.pdf")).read_bytes(), b"unique synthetic translation"
        )

    def test_corrupt_product_and_unrelated_files_block_cleanup(self):
        self.fail_catalog()
        (self.job / "bilingual.pdf").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            workflow.finish(self.batch, True)
        self.assertTrue(self.job.exists())

    def test_tampered_plan_blocks_cleanup(self):
        self.fail_catalog()
        plan = self.batch / "temp/zotero-plan.json"
        plan.write_text(plan.read_text() + " ")
        with self.assertRaisesRegex(ValueError, "计划"):
            workflow.finish(self.batch, True)
        self.assertTrue(self.job.exists())

    def test_failed_copy_keeps_only_product(self):
        self.fail_catalog()
        with (
            patch.object(shutil, "copy2", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            workflow.finish(self.batch, True)
        self.assertTrue((self.job / "bilingual.pdf").is_file())
        self.assertEqual(workflow.finish(self.batch, True)["status"], "partial")

    def test_concurrent_check_cannot_mutate_state(self):
        self.fail_catalog()
        with workflow.batch_lock(self.batch), self.assertRaises(ValueError):
            check_existing(self.batch, rows=[])
        marker = self.batch / ".zotero-operation"
        marker.mkdir()
        with self.assertRaises(ValueError):
            workflow.finish(self.batch, True)
        self.assertTrue(marker.is_dir())

    def test_unknown_chinese_attachment_is_neither_translated_nor_skipped(self):
        note = self.root / "note.pdf"
        with fitz.open() as doc:
            for _ in range(3):
                doc.new_page().insert_textbox(
                    (30, 40, 540, 790), "这是一篇无关的文献阅读笔记。" * 40, fontname="china-s"
                )
            doc.save(note)
        rows = [
            {
                "key": "p",
                "data": {"title": "A Synthetic Paper for Pipeline Testing", "itemType": "document"},
            }
        ]
        for key in ("o", "n"):
            rows.append(
                {
                    "key": key,
                    "data": {
                        "parentItem": "p",
                        "contentType": "application/pdf",
                        "itemType": "attachment",
                    },
                }
            )

        def library(route):
            if route.startswith("items?"):
                return rows
            return (note if route.startswith("items/n/") else self.source).as_uri()

        with (
            patch.object(workflow, "api_get", side_effect=library),
            patch.object(workflow, "run") as runner,
        ):
            result = workflow.advance(
                self.source, self.config, self.batch, check_library=True, retry_failed=True
            )
            self.assertEqual(result["phase"], "needs_codex_recovery")
            self.assertEqual(result["skipped_existing"], 0)
            runner.assert_not_called()

    def test_repair_is_atomic_and_local_to_job(self):
        key = "The speed was 60 km/h."
        for job in ("a", "b"):
            (self.root / job).mkdir()
        a = ModelClient(self.config, self.root / "db", self.root / "a/usage.json")
        messages = translation_messages(a.config, key)
        with self.assertRaises(ModelError):
            a.repair_many(
                [
                    {"source": key, "translation": "速度为60公里/小时。"},
                    {"source": "2 s", "translation": "7秒"},
                ]
            )
        self.assertIsNone(a.cached(messages))
        a.repair(key, "速度为60公里/小时。")
        self.assertEqual(a.cached(messages), "速度为60公里/小时。")
        self.assertIsNone(
            ModelClient(self.config, self.root / "db", self.root / "b/usage.json").cached(messages)
        )

    def test_units_and_metrics(self):
        validate_translation("Speed is 60 km/h.", "速度为60公里/小时。")
        with self.assertRaisesRegex(ModelError, "单位"):
            validate_translation("Speed is 60 km/h.", "速度为60 m/s。")
        with self.assertRaisesRegex(ModelError, "指标"):
            validate_translation(
                "The takeover time was 2 s and the gap was 5 s.", "接管时间为5秒，间隙为2秒。"
            )
        self.assertEqual(terms_for({}, "Takeover readiness"), {"takeover readiness": "接管准备度"})
        self.assertEqual(terms_for({"workflow": {"traffic_terms": False}}, "takeover time"), {})

    @patch("urllib.request.build_opener")
    def test_chinese_catalog_bounds_serialized_messages(self, opener):
        title = "模拟交通工程长篇论文"
        with fitz.open() as doc:
            for n in range(10):
                doc.new_page().insert_textbox(
                    (30, 30, 550, 800),
                    title + "\n" + ("这是中文论文的正文内容。" * 130),
                    fontname="china-s",
                    fontsize=9,
                )
            doc.save(self.root / "searchable.pdf")

        def stub(request, **kwargs):
            msg = json.loads(request.data)["messages"]
            self.assertLessEqual(sum(len(m["content"]) for m in msg), 4800)
            self.assertIn(title, msg[1]["content"])
            return response(
                {
                    "title_en": title,
                    "title_zh": title,
                    "doi": None,
                    "confidence": 0.99,
                    "collection_path": ["交通工程"],
                }
            )

        opener.return_value.open.side_effect = stub
        result = catalog(
            self.root,
            self.config,
            self.root / "cache",
            [[f"分类{i}"] for i in range(2000)],
            language="zh",
        )
        self.assertEqual(result["filename"], title + ".pdf")
        self.assertEqual(opener.return_value.open.call_count, 1)

    def test_scan_recognition_precedes_language_and_is_reused(self):
        src = self.root / "image.pdf"
        with fitz.open(self.source) as paper, fitz.open() as doc:
            doc.new_page().insert_image(paper[0].rect, stream=paper[0].get_pixmap().tobytes("png"))
            doc.save(src)
        sample = [
            {
                "text": "这是模拟的中文交通工程文章。" * 2,
                "bbox": [20, 50 + 20 * i, 500, 68 + 20 * i],
                "confidence": 0.99,
            }
            for i in range(10)
        ]
        with patch("engine.native_ocr.recognize_page", return_value=sample) as vision:
            d = {"source": str(src), "source_sha256": file_hash(src)}
            for _ in range(2):
                self.assertEqual(workflow.language_for_job(d, self.job, self.config), "zh")
            vision.assert_called_once()
