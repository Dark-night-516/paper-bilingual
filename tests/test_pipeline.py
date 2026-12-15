import importlib.util
import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]

import pymupdf as fitz
import _skill_path  # noqa: F401
from engine.model_client import ModelClient, ModelError, load_config, translation_messages
from engine.paperlib import compose, inspect_pdf, prepare, write_json
from engine.summary_pdf import make_summary


def fixture(path, two_columns=False):
    doc = fitz.open()
    p = doc.new_page(width=595, height=842)
    p.insert_text((48, 65), "A Synthetic Paper for Pipeline Testing", fontsize=17)
    p.insert_text((48, 100), "Abstract", fontsize=13)
    p.insert_text((48, 122), "We propose a simple method to test document processing.", fontsize=11)
    p.insert_text((48, 160), "Methods", fontsize=13)
    p.insert_text(
        (48, 182),
        "The method uses three synthetic observations and no real experiment.",
        fontsize=11,
    )
    p.draw_rect(fitz.Rect(50, 220, 260, 310), color=(0.1, 0.5, 0.6), fill=(0.9, 0.95, 0.98))
    p.insert_text((66, 260), "Figure 1: a retained vector diagram.", fontsize=10)
    p = doc.new_page(width=595, height=842)
    p.insert_text((48, 55), "Results", fontsize=13)
    p.insert_text((48, 78), "All three synthetic observations were processed.", fontsize=10)
    p.insert_text((48, 112), "Conclusion", fontsize=13)
    p.insert_text((48, 134), "This is a software fixture, with no scientific finding.", fontsize=10)
    p.insert_text((48, 360), "References", fontsize=13)
    for n in range(5):
        p.insert_text(
            (48, 387 + n * 20),
            f"[{n + 1}] REF_SENTINEL Author. Citation {n + 1}. 2020.",
            fontsize=9,
        )
    if two_columns:
        # Left-column references continue in the right column from its top.
        for n in range(8):
            p.insert_text((325, 55 + n * 24), f"[{n + 6}] REF_SENTINEL continued.", fontsize=9)
    p = doc.new_page(width=595, height=842)
    for n in range(8):
        p.insert_text((48, 55 + n * 24), f"[{n + 14}] REF_SENTINEL final reference.", fontsize=10)
    p = doc.new_page(width=595, height=842)
    p.insert_text((48, 55), "Appendix A", fontsize=14)
    p.insert_text(
        (48, 85), "APPENDIX_SENTINEL Additional checks belong to the paper body.", fontsize=11
    )
    doc.save(path)
    doc.close()


def confirmed_job(root, columns=False):
    source = root / "source.pdf"
    fixture(source, columns)
    job = root / "job"
    inspect_pdf(source, job)
    refs = json.loads((job / "references.json").read_text())
    refs["confirmed"] = True
    write_json(job / "references.json", refs)
    prepare(job)
    return source, job


class PDFTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_reference_exclusion_and_appendix_retention(self):
        source, job = confirmed_job(self.root)
        chunks = (job / "body.jsonl").read_text()
        self.assertNotIn("REF_SENTINEL", chunks)
        self.assertIn("APPENDIX_SENTINEL", chunks)
        state = json.loads((job / "prepared.json").read_text())
        self.assertEqual(state["body_pages"], [1, 2, 4])
        with fitz.open(job / "body.pdf") as body:
            self.assertNotIn("REF_SENTINEL", "".join(p.get_text() for p in body))
        self.assertNotIn("REF_SENTINEL", (job / "summary-context.json").read_text())

    def test_double_column_reference_continuation(self):
        _, job = confirmed_job(self.root, columns=True)
        self.assertNotIn("REF_SENTINEL", (job / "body.jsonl").read_text())
        with fitz.open(job / "body.pdf") as body:
            self.assertNotIn("REF_SENTINEL", "".join(p.get_text() for p in body))
            self.assertIn("Results", body[1].get_text())

    def test_unreviewed_reference_detection_stops(self):
        source = self.root / "source.pdf"
        fixture(source)
        inspect_pdf(source, self.root / "job")
        with self.assertRaisesRegex(ValueError, "confirmed"):
            prepare(self.root / "job")

    def test_missing_heading_requires_explicit_no_references(self):
        source = self.root / "source.pdf"
        doc = fitz.open()
        page = doc.new_page()
        page.insert_text((45, 70), "This short document has no bibliography section.")
        doc.save(source)
        doc.close()
        job = self.root / "job"
        inspect_pdf(source, job)
        refs = json.loads((job / "references.json").read_text())
        refs["confirmed"] = True
        write_json(job / "references.json", refs)
        with self.assertRaisesRegex(ValueError, "no_references"):
            prepare(job)
        refs["no_references"] = True
        write_json(job / "references.json", refs)
        self.assertEqual(prepare(job)["body_pages"], [1])

    def test_map_change_invalidates_prepared_translation(self):
        _, job = confirmed_job(self.root)
        refs = json.loads((job / "references.json").read_text())
        refs["review_note"] = "changed"
        write_json(job / "references.json", refs)
        with self.assertRaisesRegex(ValueError, "重新运行 prepare"):
            compose(job, job / "body.pdf", self.root / "out.pdf")

    def test_compose_retains_original_visuals_and_single_reference_page(self):
        source, job = confirmed_job(self.root)
        result = compose(job, job / "body.pdf", self.root / "out.pdf")
        self.assertEqual(result["pages"], 4)
        with fitz.open(source) as src, fitz.open(self.root / "out.pdf") as out:
            self.assertEqual(len(out), len(src))
            self.assertGreater(out[0].rect.width, src[0].rect.width * 2)
            self.assertEqual(out[2].rect, src[2].rect)
            self.assertEqual(out[2].get_pixmap().samples, src[2].get_pixmap().samples)
            self.assertEqual(
                out[0].get_pixmap(clip=fitz.Rect(0, 22, 595, 864)).samples,
                src[0].get_pixmap().samples,
            )
            # References restored on the translated side of the mixed page.
            right = out[1].get_text(clip=fitz.Rect(607, 22, 1202, 864))
            self.assertIn("REF_SENTINEL", right)

    def test_compose_rejects_wrong_page_count(self):
        _, job = confirmed_job(self.root)
        with self.assertRaisesRegex(ValueError, "页数"):
            compose(job, job / "original.pdf", self.root / "out.pdf")

    def test_summary_rejects_nonexistent_evidence(self):
        _, job = confirmed_job(self.root)
        summary = {
            "keywords": ["测试", "文档", "流程"],
            "one_sentence": "测试流程。",
            "claims": [{"text": "测试结论", "evidence": ["p9999-b0001"]}],
        }
        write_json(job / "summary.json", summary)
        with self.assertRaisesRegex(ValueError, "证据"):
            make_summary(job, job / "summary.json")

    @unittest.skipUnless(importlib.util.find_spec("Vision"), "macOS OCR bridge not installed")
    def test_scan_ocr_extracts_body_and_references(self):
        source = self.root / "scan.pdf"
        textdoc = fitz.open()
        page = textdoc.new_page(width=595, height=842)
        page.insert_text((50, 80), "A SCANNED SYNTHETIC PAPER", fontsize=20)
        page.insert_text((50, 135), "Abstract", fontsize=16)
        page.insert_text(
            (50, 170), "We test optical character recognition on this page.", fontsize=14
        )
        page.insert_text((50, 580), "References", fontsize=18)
        page.insert_text((50, 620), "[1] Example Author. A reference entry. 2020.", fontsize=13)
        image = page.get_pixmap(matrix=fitz.Matrix(2, 2)).tobytes("png")
        scan = fitz.open()
        scan.new_page(width=595, height=842).insert_image(fitz.Rect(0, 0, 595, 842), stream=image)
        scan.save(source)
        scan.close()
        textdoc.close()
        analysis = inspect_pdf(source, self.root / "scan-job")
        self.assertEqual(len(analysis["ocr_pages"]), 1)
        self.assertEqual(analysis["reference_candidates"][0]["page"], 1)
        with fitz.open(self.root / "scan-job" / "searchable.pdf") as doc:
            self.assertIn("optical", doc[0].get_text().lower())


class Response(io.BytesIO):
    def __init__(self, text="译文", usage=True, reason="stop", custom=False):
        data = (
            {"result": {"text": text}}
            if custom
            else {"choices": [{"message": {"content": text}, "finish_reason": reason}]}
        )
        if usage:
            data["usage"] = {"prompt_tokens": 12, "completion_tokens": 3}
        super().__init__(json.dumps(data).encode())


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "config.json"
        self.config = {
            "translation_model": "test",
            "models": {
                "test": {
                    "url": "http://localhost:8000/v1/chat/completions",
                    "model": "small",
                    "api_key_env": "",
                }
            },
            "limits": {"min_interval_seconds": 0, "attempts_per_call": 2},
        }
        self.messages = [{"role": "user", "content": "Test input."}]

    def tearDown(self):
        self.temp.cleanup()

    def client(self):
        write_json(self.path, self.config)
        return ModelClient(self.path, self.root / "cache.sqlite", self.root / "usage.json")

    @patch("urllib.request.build_opener")
    def test_cache_resume_avoids_network(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        first = self.client()
        self.assertEqual(first.call(self.messages), "译文")
        second = self.client()
        self.assertEqual(second.call(self.messages), "译文")
        self.assertEqual(opener.return_value.open.call_count, 1)
        self.assertEqual(second.stats["cache_hits"], 1)
        self.assertEqual(second.stats["prompt_tokens_reported"], 12)

    @patch("urllib.request.build_opener")
    def test_cache_isolates_model_and_endpoint(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        self.client().call(self.messages)
        self.config["models"]["test"]["model"] = "other"
        self.client().call(self.messages)
        self.config["models"]["test"]["url"] = "http://localhost:8001/v1/chat/completions"
        self.client().call(self.messages)
        self.assertEqual(opener.return_value.open.call_count, 3)

    @patch("urllib.request.build_opener")
    def test_document_budget_survives_resume(self, opener):
        self.config["limits"]["max_requests_per_document"] = 1
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        self.client().call(self.messages)
        with self.assertRaisesRegex(ModelError, "上限"):
            self.client().call([{"role": "user", "content": "Another paragraph."}])
        self.assertEqual(opener.return_value.open.call_count, 1)

    @patch("time.sleep")
    @patch("urllib.request.build_opener")
    def test_retries_are_bounded_and_later_calls_stop(self, opener, sleep):
        opener.return_value.open.side_effect = urllib.error.HTTPError(
            "http://localhost", 429, "Limited", {}, None
        )
        client = self.client()
        with self.assertRaisesRegex(ModelError, "429"):
            client.call(self.messages)
        with self.assertRaises(ModelError):
            client.call(self.messages)
        self.assertEqual(opener.return_value.open.call_count, 2)

    @patch("urllib.request.build_opener")
    def test_truncated_result_is_not_cached(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: Response(reason="length")
        client = self.client()
        with self.assertRaisesRegex(ModelError, "截断"):
            client.call(self.messages)
        with client.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM translations").fetchone()[0], 0)

    @patch("urllib.request.build_opener")
    def test_validator_rejects_bad_result_without_caching(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        client = self.client()

        def invalid(result):
            raise ModelError("bad placeholder")

        with self.assertRaises(ModelError):
            client.call(self.messages, validator=invalid)
        with client.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM translations").fetchone()[0], 0)

    @patch("urllib.request.build_opener")
    def test_custom_protocol_maps_request_and_response(self, opener):
        self.config["models"]["test"].update(
            protocol="json_http",
            request_template={"input": "${prompt}"},
            response_pointer="/result/text",
        )
        opener.return_value.open.side_effect = lambda *a, **k: Response(custom=True)
        self.assertEqual(self.client().call(self.messages), "译文")
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(json.loads(request.data)["input"], "Test input.")

    @patch("urllib.request.build_opener")
    def test_missing_usage_is_unknown_not_zero_tokens(self, opener):
        opener.return_value.open.side_effect = lambda *a, **k: Response(usage=False)
        client = self.client()
        client.call(self.messages)
        self.assertEqual(client.stats["usage_missing_calls"], 1)

    @patch("urllib.request.build_opener")
    def test_secret_only_sent_in_header(self, opener):
        self.config["models"]["test"]["api_key_env"] = "TEST_TRANSLATOR_KEY"
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        with patch.dict(os.environ, {"TEST_TRANSLATOR_KEY": "private-test-secret"}):
            client = self.client()
            client.call(self.messages)
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer private-test-secret")
        self.assertNotIn("private-test-secret", (self.root / "usage.json").read_text())
        self.assertNotIn(b"private-test-secret", request.data)

    def test_unknown_protocol_is_not_assumed_compatible(self):
        self.config["models"]["test"]["protocol"] = "unknown"
        write_json(self.path, self.config)
        with self.assertRaises(ModelError):
            load_config(self.path)

    @patch("urllib.request.build_opener")
    def test_codex_repair_resumes_without_external_request(self, opener):
        client = self.client()
        client.repair("The equation is {v1}.", "该方程为 {v1}。")
        repaired = client.call(translation_messages(client.config, "The equation is {v1}."))
        self.assertEqual(repaired, "该方程为 {v1}。")
        self.assertEqual(client.stats["network_attempts"], 0)
        opener.assert_not_called()

    def test_codex_repair_must_preserve_formula_placeholders(self):
        client = self.client()
        with self.assertRaisesRegex(ModelError, "占位符"):
            client.repair("The equation is {v1}.", "该方程为 1。")

    @patch("urllib.request.build_opener")
    def test_changing_model_does_not_reset_document_request_budget(self, opener):
        self.config["limits"]["max_requests_per_document"] = 1
        opener.return_value.open.side_effect = lambda *a, **k: Response()
        self.client().call(self.messages)
        self.config["models"]["test"]["model"] = "new-model"
        with self.assertRaisesRegex(ModelError, "上限"):
            self.client().call(self.messages)
        self.assertEqual(opener.return_value.open.call_count, 1)


if __name__ == "__main__":
    unittest.main()
