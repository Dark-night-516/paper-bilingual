"""Real BabelDOC batch with synthetic papers and a local deterministic text model.

Leaves the native Zotero import handoff for Codex; no external model is called.
"""

import http.server
import json
import shutil
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import pymupdf as fitz
from smoke_engine import check_appendix, translate_fixture
from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine.archive import plan_status
from engine.batch_workflow import advance
from engine.paperlib import write_json


def main():
    base = Path(tempfile.mkdtemp(prefix="batch-validation-"))
    inputs = base / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    source = inputs / "synthetic.pdf"
    if not source.exists():
        fixture(source)
        shutil.copy2(source, inputs / "duplicate.PDF")
    calls = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            system = body["messages"][0]["content"]
            packet = json.loads(body["messages"][1]["content"])
            calls.append(system[:80])
            if "Catalog an academic" in system:
                content = {
                    "title_en": "A Synthetic Paper for Pipeline Testing",
                    "title_zh": "流程测试用合成论文",
                    "doi": None,
                    "collection_path": ["软件验证", "文档处理"],
                    "confidence": 0.99,
                    "reason": "合成文档，仅验证处理功能。",
                }
            elif "references interval" in system:
                end = next(x["id"] for x in packet["lines"] if x["text"] == "Appendix A")
                content = {
                    "start_id": packet["heading_ids"][0],
                    "end_id": end,
                    "confidence": 0.99,
                    "no_references": False,
                }
            elif "paper summary" in system:
                chunk = packet["chunks"][0]
                content = {
                    "keywords": ["合成文档", "处理流程", "软件测试"],
                    "one_sentence": "本文档用于验证软件处理流程。",
                    "claims": [
                        {
                            "label": "用途",
                            "text": "这是合成文档的处理测试。",
                            "evidence": [chunk["id"]],
                            "quote_id": chunk["segments"][0]["id"],
                        }
                    ],
                    "uncertainties": ["无真实研究结论。"],
                }
            elif "Check English-to-Chinese" in system:
                content = {"checked_ids": [x["id"] for x in packet["items"]], "issues": []}
            else:
                content = {
                    "items": [
                        {"id": item["id"], "text": translate_fixture(item["text"])}
                        for item in packet["items"]
                    ]
                }
            raw = json.dumps(
                {
                    "choices": [
                        {
                            "message": {"content": json.dumps(content, ensure_ascii=False)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = base / "stub.json"
    write_json(
        config,
        {
            "translation_model": "stub",
            "models": {
                "stub": {
                    "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                    "model": "synthetic-dictionary",
                }
            },
            "limits": {
                "min_interval_seconds": 0,
                "max_requests_per_document": 40,
                "timeout_seconds": 10,
            },
        },
    )
    try:
        result = advance(inputs, config, base / "batch", "自动分类文献_功能验证_20261029")
        assert result["ready"] == 1 and not result["failed"], result
        assert result["layout_cleanup_bytes"] > 0
        verified = plan_status(base / "batch")
        assert (
            verified["status"] == "verified"
            and verified["items"] == 1
            and verified["pending_review_by_id"]
        )
        assert not list((base / "batch/temp").glob("*/engine-work/body/*.pdf"))
        with fitz.open(next((base / "batch/temp").glob("*/bilingual.pdf"))) as doc:
            check_appendix(doc)
        assert (base / "batch/temp/.paper-cache/translations.sqlite3").is_file()
        assert not any("paper summary" in call for call in calls)
        assert not list((base / "batch/temp").glob("*/summary.pdf"))
        print(
            json.dumps(
                {**result, "stub_calls": len(calls), "external_calls": 0}, ensure_ascii=False
            )
        )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
