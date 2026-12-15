import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz
from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine.batch_workflow import advance, finish, initialize, load_state
from engine.paperlib import file_hash, write_json
from engine.zotero_duplicates import check_existing, find_existing, verify_existing


class DuplicateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        fixture(self.source)
        self.translated = self.root / "translated.pdf"
        doc = fitz.open()
        for _ in range(3):
            page = doc.new_page()
            page.insert_textbox(
                fitz.Rect(40, 50, 550, 780),
                "这是用于验证已经完成中文翻译的合成文献内容。" * 30,
                fontname="china-s",
                fontsize=10,
            )
        doc.save(self.translated)
        doc.close()
        self.document = {"source": str(self.source), "source_sha256": file_hash(self.source)}
        self.parent = {
            "key": "PARENT",
            "data": {"title": "A Synthetic Paper for Pipeline Testing", "itemType": "document"},
        }
        self.pair = (
            "paper-bilingual:pair:"
            + self.document["source_sha256"]
            + ":"
            + file_hash(self.translated)
        )
        self.rows = [
            self.parent,
            {
                "key": "ORIGINAL",
                "data": {
                    "itemType": "attachment",
                    "contentType": "application/pdf",
                    "parentItem": "PARENT",
                },
            },
            {
                "key": "CHINESE",
                "data": {
                    "tags": [{"tag": self.pair}],
                    "itemType": "attachment",
                    "contentType": "application/pdf",
                    "parentItem": "PARENT",
                },
            },
        ]

    def tearDown(self):
        self.temp.cleanup()

    def getter(self, route):
        if route == "items/ORIGINAL/file/view/url":
            return self.source.as_uri()
        if route == "items/CHINESE/file/view/url":
            return self.translated.as_uri()
        if route == "items/PARENT":
            return self.parent
        if route == "items/CHINESE":
            return self.rows[2]
        raise AssertionError(route)

    def test_existing_monolingual_chinese_translation_is_skipped(self):
        result = find_existing(self.document, self.rows, self.getter)
        self.assertEqual(result["translation_key"], "CHINESE")
        self.assertEqual(result["identity"], "原文 SHA-256 一致")

    def test_chinese_notes_without_correspondence_require_review(self):
        self.rows[2]["data"].pop("tags")
        self.assertIsNone(find_existing(self.document, self.rows, self.getter))
        self.assertIn("需核对", self.document["duplicate_review"])
        match = find_existing(
            self.document,
            self.rows,
            self.getter,
            decisions={
                "CHINESE": {
                    "source_sha256": self.document["source_sha256"],
                    "parent_key": "PARENT",
                    "sha256": file_hash(self.translated),
                    "translation": True,
                    "reason": "逐页核实",
                }
            },
        )
        self.assertEqual(match["translation_key"], "CHINESE")

    def test_only_original_or_missing_translation_does_not_skip(self):
        self.translated.unlink()
        self.assertIsNone(find_existing(self.document, self.rows, self.getter))

    def test_english_file_named_translation_is_not_a_translation(self):
        self.translated.write_bytes(self.source.read_bytes())
        self.assertIsNone(find_existing(self.document, self.rows, self.getter))

    def test_ambiguous_parent_title_does_not_skip(self):
        self.rows.append({"key": "OTHER", "data": self.parent["data"].copy()})
        self.assertIsNone(find_existing(self.document, self.rows, self.getter))

    def test_title_without_source_identity_does_not_skip(self):
        rows = [self.rows[0], self.rows[2]]
        self.assertIsNone(find_existing(self.document, rows, self.getter))

    def test_changed_translation_fails_final_recheck(self):
        existing = find_existing(self.document, self.rows, self.getter)
        self.document["existing_translation"] = existing
        self.translated.write_bytes(b"corrupt")
        with self.assertRaises(ValueError):
            verify_existing(self.document, self.getter)

    def test_skipped_batch_never_translates_or_imports_and_cleans_temp(self):
        config = self.root / "config.json"
        write_json(
            config,
            {
                "translation_model": "stub",
                "models": {"stub": {"url": "http://localhost:8000/test"}},
            },
        )
        batch = self.root / "batch"
        initialize(self.source, config, batch, "独立分类", False)
        self.assertEqual(check_existing(batch, self.getter, self.rows)["skipped_existing"], 1)
        with (
            patch("engine.batch_workflow.run") as translator,
            patch("engine.batch_workflow.catalog") as model,
        ):
            result = advance(self.source, config, batch)
        translator.assert_not_called()
        model.assert_not_called()
        self.assertEqual(result["skipped_existing"], 1)
        self.assertEqual(load_state(batch)["documents"][0]["status"], "skipped_existing")
        with patch("engine.batch_workflow.api_get", side_effect=self.getter):
            finished = finish(batch)
        self.assertEqual(finished["status"], "complete")
        self.assertEqual(finished["skipped_existing"], 1)
        self.assertFalse((batch / "temp").exists())
