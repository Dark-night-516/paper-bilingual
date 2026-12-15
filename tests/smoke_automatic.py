"""Real PDF engine and automatic runner, deterministic local HTTP model stub."""

import http.server
import json
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import pymupdf as fitz
from smoke_engine import check_appendix, translate_fixture
from test_pipeline import fixture

import _skill_path  # noqa: F401
from engine.paperlib import write_json


def main():
    base = Path(tempfile.mkdtemp(prefix="bilingual-run-check-"))
    source, job = base / "source.pdf", base / "job"
    fixture(source)
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            system = body["messages"][0]["content"]
            packet = json.loads(body["messages"][1]["content"])
            seen.append((system, packet))
            if "references interval" in system:
                end = next(line["id"] for line in packet["lines"] if line["text"] == "Appendix A")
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
                    "uncertainties": ["此样例不包含真实科学结论。"],
                }
            elif "Check English-to-Chinese" in system:
                content = {"checked_ids": [item["id"] for item in packet["items"]], "issues": []}
            else:
                content = {
                    "items": [
                        {"id": item["id"], "text": translate_fixture(item["text"])}
                        for item in packet["items"]
                    ]
                }
            data = json.dumps(
                {
                    "choices": [
                        {
                            "message": {"content": json.dumps(content, ensure_ascii=False)},
                            "finish_reason": "stop",
                        }
                    ]
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    config = {
        "translation_model": "stub",
        "models": {
            "stub": {
                "protocol": "openai",
                "url": f"http://127.0.0.1:{server.server_port}/v1/chat/completions",
                "model": "dictionary",
                "api_key_env": "",
            }
        },
        "limits": {
            "min_interval_seconds": 0,
            "max_requests_per_document": 30,
            "timeout_seconds": 10,
        },
    }
    write_json(base / "config.json", config)
    command = [
        sys.executable,
        str(
            Path(sys.argv[1]).resolve()
            if len(sys.argv) > 1
            else ROOT / "paper-bilingual/scripts/paper.py"
        ),
        "run",
        str(source),
        "--job",
        str(job),
        "--config",
        str(base / "config.json"),
        "--cache",
        str(base / "cache"),
    ]
    try:
        process = subprocess.run(command, capture_output=True, text=True, timeout=600)
        if process.returncode:
            raise RuntimeError(process.stdout[-4000:] + process.stderr[-2000:])
        report = json.loads(process.stdout)
        assert report["status"] == "complete", report
        cleanup = report["layout_cleanup"]
        assert cleanup["status"] == "cleaned" and len(cleanup["removed"]) == 3, cleanup
        assert not list((job / "engine-work/body").glob("*.pdf"))
        assert (job / "engine-work/body/translate_tracking.json").exists()
        assert all(
            "REF_SENTINEL" not in json.dumps(packet)
            for system, packet in seen
            if "references interval" not in system
        )
        with fitz.open(job / "bilingual.pdf") as result, fitz.open(source) as original:
            assert len(result) == 4 and result[0].rect.width > original[0].rect.width * 2
            assert result[2].get_pixmap().samples == original[2].get_pixmap().samples
            check_appendix(result)
            assert "合成" in result[0].get_text() and "附录" in result[3].get_text()
        count = len(seen)
        reused = subprocess.run(command, capture_output=True, text=True, timeout=30)
        assert reused.returncode == 0 and json.loads(reused.stdout)["reused_completed_job"]
        assert len(seen) == count
        edits = base / "updates.json"
        write_json(edits, [{"source": "Abstract", "translation": "内容提要"}])
        repair = [*command[:2], "repair", "--repairs", str(edits), *command[4:]]
        updated = subprocess.run(repair, capture_output=True, text=True, timeout=30)
        assert updated.returncode == 0, updated.stdout + updated.stderr
        regenerated = subprocess.run(command, capture_output=True, text=True, timeout=600)
        assert regenerated.returncode == 0, regenerated.stdout + regenerated.stderr
        assert json.loads(regenerated.stdout)["layout_cleanup"]["status"] == "cleaned"
        with fitz.open(job / "bilingual.pdf") as result:
            assert "内容提要" in result[0].get_text()
        assert len(seen) == count, "unrelated translation was requested again"
        write_json(
            base / "smoke-result.json",
            {
                "status": "passed",
                "requests": count,
                "reference_exclusion": True,
                "original_reference_pixels": True,
                "completed_resume_no_network": True,
                "human_judgments": 0,
                "engine": "BabelDOC 0.6.4",
                "model": "local deterministic stub; linguistic quality not assessed",
            },
        )
        print(
            json.dumps(
                {"status": "passed", "job": str(job), "stub_requests": count, "cleanup": cleanup}
            )
        )
    finally:
        write_json(base / "stub-requests.json", seen)
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
