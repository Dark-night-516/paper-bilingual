"""Real BabelDOC, synthetic paper, localhost model stub. No paid model calls."""

import http.server
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
import pymupdf as fitz
import _skill_path  # noqa: F401
from engine.paperlib import inspect_pdf, prepare, write_json

PAIRS = {
    "A Synthetic Paper for Pipeline Testing": "论文处理流程的合成测试样例",
    "Abstract": "摘要",
    "We propose a simple method to test document processing.": "我们提出一种用于测试文档处理的简单方法。",
    "Methods": "方法",
    "The method uses three synthetic observations and no real experiment.": "该方法使用三条合成观察记录，没有开展真实实验。",
    "Results": "结果",
    "All three synthetic observations were processed.": "三条合成观察记录均已处理。",
    "Conclusion": "结论",
    "This is a software fixture, with no scientific finding.": "这是一份软件测试样例，不包含科学发现。",
    "Figure 1: a retained vector diagram.": "图 1：保留的矢量示意图。",
}


def translate_fixture(text):
    if text in PAIRS:
        return PAIRS[text]
    if text == "Appendix A":
        return "附录 A"
    match = re.fullmatch(
        r"APPENDIX(_|\{v\d+\})SENTINEL Additional checks belong to the paper body\.", text
    )
    if match:
        return f"附录{match[1]}标记 额外检查属于正文。"
    if text.startswith("Figure ") and text.endswith("a retained vector diagram."):
        return text.replace("Figure", "图").replace(
            "a retained vector diagram.", "保留的矢量示意图。"
        )
    raise ValueError(f"Unknown synthetic fixture: {text!r}")


def check_appendix(doc):
    right = fitz.Rect(doc[3].rect.width / 2, 0, doc[3].rect.width, doc[3].rect.height)
    text = "".join(doc[3].get_text(clip=right).split())
    assert "额外检查属于正文" in text, text
    assert "合成测试文本" not in text, text


def main():
    base = ROOT / "output" / "engine-smoke"
    base.mkdir(parents=True, exist_ok=True)
    source = base / "synthetic-paper.pdf"
    job = base / "job"
    if not source.exists():
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        for text, y, size in [
            (list(PAIRS)[0], 65, 18),
            ("Abstract", 110, 14),
            (list(PAIRS)[2], 140, 11),
            ("Methods", 180, 14),
            (list(PAIRS)[4], 210, 11),
            ("Results", 250, 14),
            (list(PAIRS)[6], 280, 11),
            ("Conclusion", 330, 14),
            (list(PAIRS)[8], 360, 11),
        ]:
            page.insert_text((45, y), text, fontsize=size)
        page.draw_rect(
            fitz.Rect(48, 405, 265, 490), color=(0.14, 0.48, 0.6), fill=(0.88, 0.95, 0.97)
        )
        page.insert_text((58, 450), list(PAIRS)[9], fontsize=10)
        page.insert_text((45, 570), "References", fontsize=14)
        page.insert_text(
            (45, 600), "[1] REF_SENTINEL Example Author. Synthetic reference. 2020.", fontsize=10
        )
        page = doc.new_page(width=595, height=842)
        page.insert_text((45, 60), "[2] REF_SENTINEL Further citation. 2021.", fontsize=10)
        doc.save(source)
        doc.close()
    if not (job / "prepared.json").exists():
        inspect_pdf(source, job)
        refs = json.loads((job / "references.json").read_text())
        refs["confirmed"] = True
        write_json(job / "references.json", refs)
        prepare(job)
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            text = body["messages"][-1]["content"]
            seen.append(text)
            translated = text
            for en, zh in PAIRS.items():
                translated = translated.replace(en, zh)
            data = json.dumps(
                {"choices": [{"message": {"content": translated}, "finish_reason": "stop"}]}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 18743), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    config = {
        "translation_model": "synthetic-stub",
        "models": {
            "synthetic-stub": {
                "protocol": "openai",
                "url": "http://127.0.0.1:18743/v1/chat/completions",
                "model": "synthetic-dictionary",
                "api_key_env": "",
            }
        },
        "limits": {
            "min_interval_seconds": 0,
            "max_requests_per_document": 50,
            "timeout_seconds": 10,
        },
        "workflow": {"batch_translation": False},
    }
    write_json(base / "stub-config.json", config)
    command = [
        sys.executable,
        str(ROOT / "paper-bilingual" / "scripts" / "paper.py"),
        "translate",
        "--job",
        str(job),
        "--config",
        str(base / "stub-config.json"),
    ]
    try:
        result = subprocess.run(command, timeout=600)
        if result.returncode:
            raise RuntimeError(f"Engine smoke failed: {job / 'engine.log'}")
        assert all("REF_SENTINEL" not in text for text in seen), (
            "References leaked into text requests"
        )
        with fitz.open(job / "translated.pdf") as doc:
            assert len(doc) == 1
            assert "合成" in doc[0].get_text(), "No Chinese in output"
        write_json(
            base / "smoke-result.json",
            {
                "real_engine": "BabelDOC 0.6.4",
                "model": "localhost synthetic dictionary stub",
                "network_calls": len(seen),
                "references_not_sent": True,
                "translation_quality_validated": False,
            },
        )
        print(
            json.dumps(
                {"status": "passed", "job": str(job), "stub_requests": len(seen)},
                ensure_ascii=False,
            )
        )
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
