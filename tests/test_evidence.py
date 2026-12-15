"""Use a synthetic job to exercise real composition, review pages and recovery."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz
import _skill_path  # noqa: F401
from engine import automatic_run as runner
from engine.paperlib import file_hash, inspect_pdf, write_json
from engine.supervision import handoff, single_status
from test_pipeline import fixture


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.src, self.job = self.root / "source.pdf", self.root / "job"
        self.config = self.root / "config.json"
        fixture(self.src)
        write_json(
            self.config,
            {
                "translation_model": "stub",
                "models": {"stub": {"url": "http://localhost/"}},
                "workflow": {"semantic_quality": False},
            },
        )
        inspect_pdf(self.src, self.job)
        refs = self.read("references.json")
        refs["confirmed"] = True
        write_json(self.job / "references.json", refs)
        self.enterContext(patch("urllib.request.build_opener", side_effect=AssertionError))
        self.launch = self.enterContext(
            patch.object(runner, "launch_engine", side_effect=self.translate)
        )
        self.enterContext(patch.object(runner, "patch_tables", return_value={"patched_cells": 0}))
        self.result = self.resume()
        self.assertEqual(self.result["status"], "complete", self.result)
        self.page = self.result["review_pages"][0]
        self.image = self.job / "review-pages" / f"page-{self.page:04d}.png"
        self.report = self.job / "qa-report.json"

    def translate(self, *_):
        with fitz.open(self.job / "body.pdf") as doc:
            for page in doc:
                page.insert_text(
                    (40, 250), "这是合成测试内容，涵盖研究方法及结论。", fontname="china-s"
                )
            doc.save(self.job / "translated.pdf")
        write_json(self.job / "translation-items.json", [])

    def read(self, name):
        return json.loads((self.job / name).read_text())

    def resume(self):
        return runner.run(self.src, self.config, self.job, summary_required=False)

    def test_missing_report_and_image_restore_without_requests(self):
        sha = file_hash(self.image)
        self.report.unlink()
        self.image.unlink()
        self.assertEqual(single_status(self.job, True)["status"], "integrity_error")
        self.assertTrue(self.resume()["reused_completed_job"])
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(file_hash(self.report), self.result["qa_sha256"])
        self.assertEqual(file_hash(self.image), sha)
        self.assertEqual(handoff(self.job, single=True)["suggested_action"], "review_pages")

    def test_changed_report_is_never_overwritten_or_reused(self):
        write_json(self.report, {**self.read("qa-report.json"), "blocking_pages": [1]})
        self.assertEqual(self.resume()["status"], "integrity_error")
        self.assertEqual(self.read("qa-report.json")["blocking_pages"], [1])
        self.assertEqual(self.launch.call_count, 1)
        self.assertEqual(handoff(self.job, single=True)["suggested_action"], "verify_outputs")

    def test_missing_report_rejects_inconsistent_checkpoint(self):
        self.report.unlink()
        cp = self.read("checkpoints.json")
        cp["bilingual"]["data"]["review_pages"] = []
        write_json(self.job / "checkpoints.json", cp)
        self.assertEqual(self.resume()["status"], "integrity_error")
        self.assertFalse(self.report.exists())

    def test_modification_before_review_is_detected(self):
        self.image.write_bytes(b"unrelated")
        with self.assertRaises(ValueError):
            handoff(self.job, single=True, agent="test", pages=[self.page])
        self.assertEqual(
            single_status(self.job, True)["integrity"]["invalid_review_pages"], [self.page]
        )
        self.assertTrue(self.resume()["reused_completed_job"])
        self.assertEqual(
            handoff(self.job, single=True, agent="test", pages=self.result["review_pages"])[
                "suggested_action"
            ],
            "verify_delivery",
        )

    def test_image_symlink_is_never_followed_for_restore(self):
        self.image.unlink()
        self.image.symlink_to(self.src)
        before = file_hash(self.src)
        self.assertEqual(self.resume()["status"], "integrity_error")
        self.assertEqual(file_hash(self.src), before)

    def test_wrong_source_or_bad_config_preserves_completed_state(self):
        before = [self.read(n) for n in ("result.json", "run-state.json")]
        other = self.root / "other.pdf"
        other.write_bytes(b"unrelated")
        self.assertEqual(runner.run(other, self.config, self.job)["status"], "failed")
        self.assertEqual(runner.run(self.src, other, self.job)["status"], "failed")
        self.assertEqual([self.read(n) for n in ("result.json", "run-state.json")], before)
        self.assertTrue(self.resume()["reused_completed_job"])

    def test_legacy_report_without_generation_hashes(self):
        qa = self.read("qa-report.json")
        qa.pop("review_sha256")
        write_json(self.report, qa)
        self.result.pop("qa_sha256")
        write_json(self.job / "result.json", self.result)
        self.assertTrue(self.resume()["reused_completed_job"])
        self.assertEqual(self.launch.call_count, 1)
