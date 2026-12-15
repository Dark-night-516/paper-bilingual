import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

from types import SimpleNamespace

import pymupdf as fitz
from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine.automated_tasks import automatic_references, automatic_summary
from engine.automatic_run import run
from engine.batch_translate import (
    BatchTranslator,
    group_items,
    protect_numbers,
    restore_numbers,
    validate_translation,
)
from engine.font_compat import nameless_macroman_boxes
from engine.layout_compat import safe_typesetter
from engine.model_client import (
    BudgetExceeded,
    ModelClient,
    ModelError,
    translation_messages,
)
from engine.paperlib import (
    compose,
    inspect_pdf,
    lines_of,
    prepare,
    range_regions,
    write_json,
)


def response(content):
    if isinstance(content, dict):
        content = json.dumps(content, ensure_ascii=False)
    return io.BytesIO(
        json.dumps(
            {
                "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": 10,
                    "completion_tokens": 4,
                    "prompt_cache_hit_tokens": 6,
                    "prompt_cache_miss_tokens": 4,
                },
            }
        ).encode()
    )


class AutomationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.config_path = self.root / "config.json"
        self.config = {
            "translation_model": "local",
            "models": {
                "local": {
                    "url": "http://localhost:8000/v1/chat/completions",
                    "model": "stub",
                    "api_key_env": "",
                }
            },
            "limits": {"min_interval_seconds": 0, "max_requests_per_document": 100},
            "workflow": {"batch_items": 12, "repair_rounds": 1},
        }
        write_json(self.config_path, self.config)
        self.job = self.root / "job"
        self.job.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def client(self, role="translation"):
        return ModelClient(
            self.config_path, self.root / "cache.sqlite3", self.job / "usage.json", role=role
        )

    def make_pdf(self):
        source = self.root / "source.pdf"
        fixture(source)
        inspect_pdf(source, self.job, resume=True)
        return source

    def test_number_guards_preserve_decimal_next_to_formula(self):
        source = "The parameter is {v1}.3 and the value is 25 mm/h."
        protected, mapping = protect_numbers(source)
        self.assertIn("{v1}", protected)
        target = restore_numbers(
            protected.replace("The parameter is", "参数为").replace("and the value is", "，数值为"),
            mapping,
        )
        validate_translation(source, target)
        with self.assertRaises(ModelError):
            validate_translation(source, target.replace(".3", "3"))

    def test_level_labels_and_numeric_ranges_are_not_negative_values(self):
        validate_translation("Level-3 automated vehicles", "3级自动驾驶车辆")
        validate_translation("The range is 10-20 mm/h.", "范围为10至20 mm/h。")
        validate_translation("ISBN: 979-8-3315-3804-0", "ISBN：979-8-3315-3804-0")
        protected, guards = protect_numbers("Level-3")
        translated = restore_numbers(protected.replace("Level-", "") + "级", guards)
        self.assertEqual(translated, "3级")
        validate_translation("Level-3", translated)

    def test_real_negative_value_must_not_lose_its_sign(self):
        validate_translation("Temperature is -3 C.", "温度为-3 C。")
        with self.assertRaises(ModelError):
            validate_translation("Temperature is -3 C.", "温度为3 C。")

    @patch("urllib.request.build_opener")
    def test_acknowledgements_after_references_remain_body(self, opener):
        source = self.root / "after-references.pdf"
        doc = fitz.open()
        p = doc.new_page()
        p.insert_text((45, 60), "A paper with post-reference content")
        p.insert_text((45, 100), "Main text about software validation.")
        p.insert_text((45, 180), "References")
        p.insert_text((45, 205), "[1] REF_SENTINEL Example Author. 2020.")
        p.insert_text((45, 280), "Acknowledgements")
        p.insert_text(
            (45, 305), "POST_REFERENCE_SENTINEL Funding and contributions belong to the paper."
        )
        doc.save(source)
        doc.close()
        inspect_pdf(source, self.job, resume=True)

        def answer(request, **kwargs):
            packet = json.loads(json.loads(request.data)["messages"][1]["content"])
            end = next(line["id"] for line in packet["lines"] if line["text"] == "Acknowledgements")
            return response(
                {
                    "start_id": packet["heading_ids"][0],
                    "end_id": end,
                    "confidence": 0.99,
                    "no_references": False,
                }
            )

        opener.return_value.open.side_effect = answer
        automatic_references(self.job, self.config_path, self.root / "cache")
        prepare(self.job)
        text = (self.job / "body.jsonl").read_text()
        self.assertIn("POST_REFERENCE_SENTINEL", text)
        self.assertNotIn("REF_SENTINEL", text)

    @patch("urllib.request.build_opener")
    def test_summary_sentence_ids_fit_the_actual_request_limit(self, opener):
        write_json(
            self.job / "summary-context.json",
            {
                "complete_body_included": True,
                "chunks": [{"id": "p0001-b0001", "page": 1, "text": "A. " * 1000}],
            },
        )

        def answer(request, **kwargs):
            messages = json.loads(request.data)["messages"]
            self.assertLessEqual(sum(len(m["content"]) for m in messages), 24000)
            packet = json.loads(messages[1]["content"])
            self.assertFalse(packet["complete_body_included"])
            chunk = packet["chunks"][0]
            return response(
                {
                    "keywords": ["合成", "请求", "测试"],
                    "one_sentence": "这是合成证据测试。",
                    "claims": [
                        {
                            "text": "测试",
                            "evidence": [chunk["id"]],
                            "quote_id": chunk["segments"][0]["id"],
                        }
                    ],
                }
            )

        opener.return_value.open.side_effect = answer
        automatic_summary(self.job, self.config_path, self.root / "cache")
        data = json.loads((self.job / "summary.json").read_text())
        self.assertEqual(data["evidence_scope"], "selected_body_evidence")
        self.assertEqual(data["claims"][0]["quote"], "A.")

    @patch("urllib.request.build_opener")
    def test_semantic_sample_fits_output_budget_without_raising_it(self, opener):
        from engine.automatic_quality import semantic_quality

        records = [
            {
                "id": str(i),
                "source": "The model uses observations to estimate readiness. " * 8,
                "translation": "模型使用观测值估计准备度。" * 20,
            }
            for i in range(15)
        ]
        write_json(self.job / "translation-items.json", records)

        def answer(request, **kwargs):
            body = json.loads(request.data)
            packet = json.loads(body["messages"][1]["content"])
            self.assertLessEqual(
                sum(len(x["source"]) + len(x["translation"]) for x in packet["items"]), 4096
            )
            self.assertEqual(body["max_tokens"], 4096)
            return response({"checked_ids": [x["id"] for x in packet["items"]], "issues": []})

        opener.return_value.open.side_effect = answer
        report = semantic_quality(self.job, self.config_path, self.root / "cache")
        self.assertGreater(report["checked_items"], 0)
        self.assertLessEqual(report["checked_items"], 4)

    def test_codex_semantic_takeover_is_hash_bound_and_validated(self):
        from engine.automatic_quality import semantic_quality
        from engine.paperlib import file_hash

        records = [
            {
                "id": "sample",
                "source": "The experiment contains 46 participants and measures readiness before takeover.",
                "translation": "实验包含46名参与者，并在接管前测量准备度。",
            }
        ]
        write_json(self.job / "translation-items.json", records)
        override = {
            "translation_items_sha256": file_hash(self.job / "translation-items.json"),
            "checked_ids": ["sample"],
            "issues": [
                {
                    "id": "sample",
                    "reason": "经核对的术语修正",
                    "corrected": "实验包含46名参与者，并在接管前测量接管准备度。",
                }
            ],
        }
        write_json(self.job / "semantic-qa.codex.json", override)
        with patch("engine.automatic_quality.ask_json") as external:
            report = semantic_quality(self.job, self.config_path, self.root / "cache")
        external.assert_not_called()
        self.assertEqual(report["corrections"], 1)
        self.assertIn("监督 Agent", report["model"])
        override["translation_items_sha256"] = "wrong"
        write_json(self.job / "semantic-qa.codex.json", override)
        with self.assertRaisesRegex(ModelError, "当前译文"):
            semantic_quality(self.job, self.config_path, self.root / "cache")

    def test_codex_semantic_takeover_cannot_change_numeric_values(self):
        from engine.automatic_quality import semantic_quality
        from engine.paperlib import file_hash

        records = [
            {
                "id": "sample",
                "source": "The experiment contains 46 participants and measures readiness before takeover.",
                "translation": "实验包含46名参与者。",
            }
        ]
        write_json(self.job / "translation-items.json", records)
        write_json(
            self.job / "semantic-qa.codex.json",
            {
                "translation_items_sha256": file_hash(self.job / "translation-items.json"),
                "checked_ids": ["sample"],
                "issues": [{"id": "sample", "reason": "bad", "corrected": "实验包含64名参与者。"}],
            },
        )
        with self.assertRaisesRegex(ModelError, "数值"):
            semantic_quality(self.job, self.config_path, self.root / "cache")

    def test_reference_masks_do_not_duplicate_full_width_footers(self):
        from engine.automatic_quality import final_quality

        source = self.root / "footer.pdf"
        fixture(source)
        with fitz.open(source) as doc:
            doc[1].insert_text(
                (35, 810),
                "Authorized licensed use limited to: TEST UNIVERSITY. Downloaded on a test date. Restrictions apply.",
                fontsize=6,
            )
            doc[1].insert_text(
                (170, 814),
                "IEEE Intelligent transportation systems magazine 22 Winter 2017",
                fontsize=6,
            )
            doc.save(self.root / "with-footer.pdf")
        inspect_pdf(self.root / "with-footer.pdf", self.job, resume=True)
        mapping = json.loads((self.job / "references.json").read_text())
        mapping.update(
            confirmed=True,
            regions=[
                {"page": 2, "rect": [0, 359, 297.5, 842]},
                {"page": 2, "rect": [297.5, 0, 595, 842]},
                {"page": 3, "rect": [0, 0, 595, 842]},
            ],
        )
        write_json(self.job / "references.json", mapping)
        prepare(self.job)
        compose(self.job, self.job / "body.pdf", self.job / "bilingual.pdf")
        report = final_quality(self.job, self.job / "bilingual.pdf")
        self.assertEqual(report["status"], "needs_review")
        self.assertIn(1, report["blocking_pages"])
        self.assertEqual(report["reference_pages_pixel_identical"], [3])
        with fitz.open(self.job / "bilingual.pdf") as doc:
            right = doc[1].get_text(clip=fitz.Rect(607, 22, 1202, 864))
        self.assertEqual(right.count("TEST UNIVERSITY"), 1)

    def test_unknown_or_repeated_number_marker_rejected(self):
        _, mapping = protect_numbers("25 mm/h")
        with self.assertRaises(ModelError):
            restore_numbers("__NUM_0__ __NUM_0__", mapping)

    def test_numeric_checks_handle_glued_pdf_text_and_dates(self):
        validate_translation("up to30% at the1550 nm wavelength", "最高30%，波长1550 nm")
        validate_translation("vis{v1}.1 km", "能见度{v1}.1公里")
        validate_translation("9 January 2023; November 1987", "2023年1月9日；1987年11月")
        validate_translation("Way Vision, 2021)", "Way Vision，2021）")
        with self.assertRaises(ModelError):
            validate_translation("up to30%", "最高300%")

    def test_glued_dates_are_protected_as_complete_calendar_values(self):
        source = "Received: 26 January 2023 Revised: 3 March 2023 Accepted: 7 March 2023 Published: 9March 2023"
        text, guards = protect_numbers(source)
        self.assertEqual(len(guards), 4)
        self.assertTrue(all(key.startswith("__DATE_") for key in guards))
        target = restore_numbers(
            text.replace("Received:", "收稿：")
            .replace("Revised:", "修回：")
            .replace("Accepted:", "接受：")
            .replace("Published:", "出版："),
            guards,
        )
        validate_translation(source, target)
        self.assertIn("2023年3月9日", target)
        with self.assertRaises(ModelError):
            validate_translation(source, target.replace("2023年1月26日", "26年1月2023日"))

    def test_month_first_and_abbreviated_dates_preserve_calendar_values(self):
        for source in ["January 26, 2023", "26Jan2023", "26 JANUARY 2023"]:
            text, guards = protect_numbers(source)
            self.assertEqual(restore_numbers(text, guards), "2023年1月26日")
            validate_translation(source, "2023年1月26日")

    def test_date_protection_does_not_allow_duplicate_markers(self):
        text, guards = protect_numbers("9March2023")
        with self.assertRaises(ModelError):
            restore_numbers(text + text, guards)

    def test_month_and_shared_year_keep_other_numbers_and_formulas(self):
        validate_translation("Approved in April 2019", "于2019年四月获得批准")
        source = "May and April 2019, 20 people, M {v1}.2, SD {v2}.69, temperature -3.5"
        target = "2019年五月和四月，20人，M {v1}.2，SD {v2}.69，气温-3.5"
        protected, guards = protect_numbers(source)
        self.assertEqual(guards["__DATE_0__"], "2019年5月和4月")
        self.assertEqual(protected.count("{v1}"), 1)
        validate_translation(source, target)
        for old, changed in [
            ("四月", "六月"),
            ("20人", "21人"),
            ("{v1}", ""),
            (".69", ".68"),
            ("-3.5", "3.5"),
        ]:
            with self.subTest(changed=changed), self.assertRaises(ModelError):
                validate_translation(source, target.replace(old, changed))
        with self.assertRaises(ModelError):
            validate_translation("May 2018 and April 2019", "2019年五月及2018年四月")

    def test_font_workaround_leaves_other_encodings_and_differences_to_engine(self):
        self.assertIsNone(nameless_macroman_boxes(b"not a font", ("WinAnsiEncoding", []), []))
        self.assertIsNone(
            nameless_macroman_boxes(b"not a font", ("MacRomanEncoding", []), [(65, "B")])
        )

    def test_table_above_full_width_references_is_not_two_columns(self):
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for index in range(6):
            page.insert_text((45, 90 + index * 18), "Left table label", fontsize=10)
            page.insert_text((335, 90 + index * 18), "Right table definition", fontsize=10)
        page.insert_text((45, 350), "References", fontsize=12)
        for index in range(8):
            page.insert_text(
                (45, 380 + index * 24),
                f"{index + 1}. Example Author. A sufficiently long full width citation title for reading order detection.",
                fontsize=10,
            )
        lines, columns = lines_of(page)
        self.assertFalse(columns)
        heading = next(i for i, line in enumerate(lines) if line["text"] == "References")
        self.assertTrue(all("table" not in line["text"] for line in lines[heading:]))
        doc.close()

    def test_typesetter_recovers_only_severely_collapsed_paragraphs(self):
        class Base:
            def render_page(self, page):
                for paragraph in page.pdf_paragraph:
                    paragraph.box.y = paragraph.box.y2 - paragraph.target_height
                    self.render_paragraph(paragraph, page, {})

            def render_paragraph(self, paragraph, page, fonts):
                paragraph.rendered_height = paragraph.box.y2 - paragraph.box.y

        for height, expected in [(1, 100), (50, 50)]:
            paragraph = SimpleNamespace(
                box=SimpleNamespace(x=0, y=0, x2=300, y2=100),
                pdf_style=SimpleNamespace(font_size=10),
                target_height=height,
            )
            events = []
            safe_typesetter(Base, events)().render_page(
                SimpleNamespace(page_number=0, pdf_paragraph=[paragraph])
            )
            self.assertEqual(paragraph.rendered_height, expected)
            self.assertEqual(len(events), 1 if height == 1 else 0)

    def test_batches_do_not_cross_pages(self):
        items = [{"id": str(i), "page": i // 4, "source": "Example text."} for i in range(10)]
        groups = group_items(items, max_items=3)
        self.assertEqual([len(group) for group in groups], [3, 1, 3, 1, 2])

    def test_reference_end_leaves_gap_before_post_reference_body(self):
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((45, 100), "References")
        page.insert_text((45, 130), "[1] Example citation. 2020.")
        page.insert_text((45, 220), "Appendix A")
        lines, columns = lines_of(page)
        regions = range_regions(page, lines, 0, 2, columns)
        self.assertLess(regions[0][3], 150)
        doc.close()

    @patch("urllib.request.build_opener")
    def test_batch_uses_one_request_and_item_cache_survives_regrouping(self, opener):
        def answer(request, **kwargs):
            body = json.loads(request.data)
            payload = json.loads(body["messages"][1]["content"])
            return response(
                {
                    "items": [
                        {"id": item["id"], "text": "译文 " + item["text"].split()[-1]}
                        for item in payload["items"]
                    ]
                }
            )

        opener.return_value.open.side_effect = answer
        items = [{"id": str(i), "page": 1, "source": f"Example value {i}"} for i in range(8)]
        first = BatchTranslator(self.client())
        self.assertEqual(len(first.translate(items)), 8)
        self.assertEqual(opener.return_value.open.call_count, 1)
        second = BatchTranslator(self.client())
        regrouped = [
            {**item, "page": index + 1, "id": "new" + item["id"]}
            for index, item in enumerate(items)
        ]
        second.translate(regrouped)
        self.assertEqual(opener.return_value.open.call_count, 1)

    @patch("urllib.request.build_opener")
    def test_legacy_cache_is_used_without_network(self, opener):
        client = self.client()
        client.remember(translation_messages(client.config, "A paper title"), "论文标题")
        result = BatchTranslator(client).translate(
            [{"id": "a", "page": 1, "source": "A paper title"}]
        )
        self.assertEqual(result["A paper title"], "论文标题")
        opener.assert_not_called()

    @patch("urllib.request.build_opener")
    def test_partial_bad_result_only_repairs_failed_item(self, opener):
        def answer(request, **kwargs):
            messages = json.loads(request.data)["messages"]
            payload = json.loads(messages[1]["content"])
            if "items" in payload:
                items = payload["items"]
                return response(
                    {
                        "items": [
                            {"id": items[0]["id"], "text": "坏译文"},
                            {
                                "id": items[1]["id"],
                                "text": "正确译文 " + items[1]["text"].split()[-1],
                            },
                        ]
                    }
                )
            self.assertEqual(payload["source"], "Value 25")
            return response("数值 25")

        opener.return_value.open.side_effect = answer
        batch = BatchTranslator(self.client())
        results = batch.translate(
            [
                {"id": "a", "page": 1, "source": "Value 25"},
                {"id": "b", "page": 1, "source": "Value 30"},
            ]
        )
        self.assertEqual(results["Value 25"], "数值 25")
        self.assertEqual(opener.return_value.open.call_count, 2)
        self.assertEqual(batch.issues, [])

    @patch("urllib.request.build_opener")
    def test_preflight_budget_stops_before_network(self, opener):
        self.config["limits"]["max_requests_per_document"] = 1
        write_json(self.config_path, self.config)
        with self.assertRaises(BudgetExceeded):
            BatchTranslator(self.client()).translate(
                [
                    {"id": "a", "page": 1, "source": "Some words"},
                    {"id": "b", "page": 2, "source": "Other words"},
                ]
            )
        opener.assert_not_called()

    @patch("urllib.request.build_opener")
    def test_structured_failure_splits_only_once_and_stops(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: response("invalid json")
        batch = BatchTranslator(self.client())
        batch.translate(
            [
                {"id": "a", "page": 1, "source": "Some words"},
                {"id": "b", "page": 1, "source": "Other words"},
            ]
        )
        self.assertEqual(opener.return_value.open.call_count, 5)
        self.assertEqual(len(batch.issues), 2)

    @patch("urllib.request.build_opener")
    def test_automatic_references_preserves_appendix_without_human_confirmation(self, opener):
        self.make_pdf()

        def answer(request, **kwargs):
            packet = json.loads(json.loads(request.data)["messages"][1]["content"])
            end = next(line["id"] for line in packet["lines"] if line["text"] == "Appendix A")
            return response(
                {
                    "start_id": packet["heading_ids"][0],
                    "end_id": end,
                    "confidence": 0.99,
                    "no_references": False,
                }
            )

        opener.return_value.open.side_effect = answer
        automatic_references(self.job, self.config_path, self.root / "cache")
        prepare(self.job)
        self.assertNotIn("REF_SENTINEL", (self.job / "body.jsonl").read_text())
        self.assertIn("APPENDIX_SENTINEL", (self.job / "body.jsonl").read_text())

    @patch("urllib.request.build_opener")
    def test_low_confidence_boundary_stops_in_bounded_calls(self, opener):
        self.make_pdf()
        opener.return_value.open.side_effect = lambda *a, **k: response(
            {"confidence": 0.4, "no_references": True}
        )
        with self.assertRaises(ModelError):
            automatic_references(self.job, self.config_path, self.root / "cache")
        self.assertEqual(opener.return_value.open.call_count, 2)
        self.assertFalse(json.loads((self.job / "references.json").read_text())["confirmed"])

    @patch("urllib.request.build_opener")
    def test_summary_requires_known_evidence_segment(self, opener):
        self.make_pdf()
        refs = json.loads((self.job / "references.json").read_text())
        refs["confirmed"] = True
        write_json(self.job / "references.json", refs)
        prepare(self.job)
        opener.return_value.open.side_effect = lambda *a, **k: response(
            {
                "keywords": ["文献", "方法", "结果"],
                "one_sentence": "概括。",
                "claims": [
                    {"text": "结论", "evidence": ["p0001-b0001"], "quote_id": "invented evidence"}
                ],
            }
        )
        with self.assertRaises(ModelError):
            automatic_summary(self.job, self.config_path, self.root / "cache")
        self.assertFalse((self.job / "summary.json").exists())

    @patch("urllib.request.build_opener")
    def test_summary_attaches_exact_source_quote_from_selected_segment(self, opener):
        self.make_pdf()
        refs = json.loads((self.job / "references.json").read_text())
        refs["confirmed"] = True
        write_json(self.job / "references.json", refs)
        prepare(self.job)
        chosen = {}

        def answer(request, **kwargs):
            packet = json.loads(json.loads(request.data)["messages"][1]["content"])
            chunk = packet["chunks"][0]
            chosen.update(chunk["segments"][0])
            return response(
                {
                    "keywords": ["文献", "方法", "结果"],
                    "one_sentence": "概括。",
                    "claims": [
                        {"text": "结论", "evidence": [chunk["id"]], "quote_id": chosen["id"]}
                    ],
                }
            )

        opener.return_value.open.side_effect = answer
        automatic_summary(self.job, self.config_path, self.root / "cache")
        summary = json.loads((self.job / "summary.json").read_text())
        self.assertEqual(summary["claims"][0]["quote"], chosen["text"])
        self.assertNotIn("REF_SENTINEL", summary["claims"][0]["quote"])

    @patch("urllib.request.build_opener")
    def test_cache_accounting_and_separate_role_budget(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: response("译文")
        translation = self.client()
        translation.call([{"role": "user", "content": "one"}])
        summary = self.client("summary")
        summary.call([{"role": "user", "content": "two"}])
        self.assertEqual(summary.stats["network_attempts"], 2)
        self.assertEqual(summary.stats["prompt_cache_hit_tokens_reported"], 12)
        self.assertEqual(summary.stats["role_usage"]["translation"]["attempts"], 1)
        self.assertEqual(summary.stats["role_usage"]["summary"]["attempts"], 1)

    def test_pipeline_missing_credentials_returns_one_final_failure(self):
        self.config["models"]["local"]["api_key_env"] = "NONEXISTENT_TEST_KEY"
        write_json(self.config_path, self.config)
        result = run(self.root / "missing.pdf", self.config_path, self.job)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["stage"], "preflight")
        self.assertFalse(result["human_review_required"])

    def test_install_update_preserves_runtime_and_backs_up_managed_files(self):
        target = self.root / "installed"
        target.mkdir()
        (target / "SKILL.md").write_text("old skill")
        (target / "runtime.local.json").write_text('{"python":"/custom/python"}')
        (target / "my-config.json").write_text("private setting")
        subprocess.run(
            [
                sys.executable,
                str(ROOT / "paper-bilingual/scripts/install_skill.py"),
                "--destination",
                str(target),
                "--update",
            ],
            check=True,
            capture_output=True,
        )
        self.assertEqual((target / "runtime.local.json").read_text(), '{"python":"/custom/python"}')
        self.assertEqual((target / "my-config.json").read_text(), "private setting")
        backups = list((self.root / "skill-backups").glob("installed-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / "SKILL.md").read_text(), "old skill")
        self.assertTrue((target / "scripts/engine/automatic_run.py").exists())

    def test_resume_after_summary_failure_reuses_completed_translation_and_qa(self):
        source = self.make_pdf()
        refs = json.loads((self.job / "references.json").read_text())
        refs["confirmed"] = True
        write_json(self.job / "references.json", refs)
        prepare(self.job)

        def engine(*args):
            with fitz.open(self.job / "body.pdf") as doc:
                for page in doc:
                    page.insert_text(
                        (40, 250),
                        "这是经过翻译的合成文档，包含研究方法与结果。",
                        fontname="china-s",
                    )
                doc.save(self.job / "translated.pdf")
            write_json(self.job / "translation-items.json", [])

        def quality(*args):
            result = {"checked_items": 1, "corrections": 0}
            write_json(self.job / "semantic-qa.json", result)
            return result

        def summary(*args):
            packet = json.loads((self.job / "summary-context.json").read_text())
            chunk = packet["chunks"][0]
            write_json(
                self.job / "summary.json",
                {
                    "keywords": ["合成", "文档", "测试"],
                    "one_sentence": "软件测试。",
                    "claims": [{"text": "测试资料。", "evidence": [chunk["id"]]}],
                },
            )
            return {"model": "stub"}

        with (
            patch("engine.automatic_run.launch_engine", side_effect=engine) as translation,
            patch("engine.automatic_run.patch_tables", return_value={"patched_cells": 0}) as tables,
            patch("engine.automatic_run.semantic_quality", side_effect=quality) as qa,
            patch(
                "engine.automatic_run.automatic_summary",
                side_effect=ModelError("temporary failure"),
            ) as summ,
        ):
            with patch("engine.automatic_run.cleanup_layout") as clean:
                first = run(source, self.config_path, self.job)
                clean.assert_not_called()
            self.assertEqual(first["stage"], "summary")
            self.assertTrue(Path(first["outputs"]["bilingual.pdf"]).is_file())
            summ.side_effect = summary
            second = run(source, self.config_path, self.job)
            self.assertEqual(second["status"], "complete", second)
            self.assertEqual(second["layout_cleanup"]["status"], "empty")
            self.assertFalse((self.job / "exceptions.json").exists())
            self.assertEqual(
                json.loads((self.job / "exceptions.previous.json").read_text())["stage"], "summary"
            )
            self.assertEqual(translation.call_count, 1)
            self.assertEqual(tables.call_count, 1)
            self.assertEqual(qa.call_count, 1)
            self.client().repair("The equation is {v1}.", "该方程为 {v1}。")
            third = run(source, self.config_path, self.job)
            self.assertEqual(third["status"], "complete")
            self.assertEqual(translation.call_count, 2)
            self.assertNotEqual(second["fingerprint"], third["fingerprint"])

    def test_mixed_reference_page_number_is_restored_as_a_whole(self):
        self.make_pdf()
        # Centered page number straddles both halves of a two-column reference mask.
        path = self.job / "searchable.pdf"
        with fitz.open(path) as doc:
            doc[1].insert_text((292, 814), "176", fontsize=11)
            temporary = self.job / "numbered.pdf"
            doc.save(temporary)
        temporary.replace(path)
        refs = json.loads((self.job / "references.json").read_text())
        refs["confirmed"] = True
        refs["regions"].append({"page": 2, "rect": [0, 350, 297.5, 842]})
        write_json(self.job / "references.json", refs)
        prepare(self.job)
        compose(self.job, self.job / "body.pdf", self.job / "bilingual.pdf")
        with fitz.open(self.job / "bilingual.pdf") as result:
            self.assertEqual(
                "".join(result[1].get_text(clip=fitz.Rect(880, 820, 940, 850)).split()), "176"
            )


if __name__ == "__main__":
    unittest.main()
