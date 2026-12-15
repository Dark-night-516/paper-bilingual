"""Offline macOS Vision OCR. Only pages with suspect text are processed."""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import pymupdf as fitz


def recognize_page(page):
    if sys.platform != "darwin":
        raise RuntimeError("本技能的本地 OCR 目前仅支持 macOS。")
    if not importlib.util.find_spec("Vision"):
        raise RuntimeError(
            "OCR 缺少依赖，请运行 setup.py --ocr 安装 macOS Vision Python 桥接。"
        ) from None
    image = page.get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False).tobytes("png")
    with tempfile.TemporaryDirectory(prefix="paper-ocr-") as temporary:
        source = Path(temporary) / "page.png"
        source.write_bytes(image)
        try:
            result = subprocess.run(
                [sys.executable, str(Path(__file__).resolve()), str(source)],
                check=False,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "macOS OCR 超时，可能受运行环境权限或 Vision 服务影响，需检查后重试。"
            ) from None
        if result.returncode:
            raise RuntimeError("macOS Vision OCR 执行失败，请检查运行权限和 OCR 依赖。")
        observations = json.loads(result.stdout)
        for item in observations:
            x0, y0, x1, y1 = item["bbox"]
            item["bbox"] = [
                x0 * page.rect.width,
                y0 * page.rect.height,
                x1 * page.rect.width,
                y1 * page.rect.height,
            ]
        return observations


def recognize_image(image_path):
    import objc
    import Quartz
    import Vision
    from Foundation import NSURL

    with objc.autorelease_pool():
        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
        request.setRecognitionLanguages_(["zh-Hans", "en-US"])
        request.setUsesLanguageCorrection_(True)
        request.setMinimumTextHeight_(0.004)
        source = Quartz.CGImageSourceCreateWithURL(NSURL.fileURLWithPath_(str(image_path)), None)
        image = Quartz.CGImageSourceCreateImageAtIndex(source, 0, None)
        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(image, None)
        success, error = handler.performRequests_error_([request], None)
        if not success:
            raise RuntimeError(f"macOS Vision OCR 失败：{error}")
        results = []
        for observation in request.results() or []:
            candidates = observation.topCandidates_(1)
            if not candidates:
                continue
            candidate = candidates[0]
            box = observation.boundingBox()
            results.append(
                {
                    "text": str(candidate.string()),
                    "confidence": float(candidate.confidence()),
                    "bbox": [
                        box.origin.x,
                        1 - box.origin.y - box.size.height,
                        box.origin.x + box.size.width,
                        1 - box.origin.y,
                    ],
                }
            )
        return results


def add_searchable_text(page, observations):
    # Make the visual scan into a clean background and add fresh hidden OCR text.
    # Existing broken/partial text is removed so it cannot duplicate the new layer.
    image = page.get_pixmap(matrix=fitz.Matrix(3, 3), alpha=False).tobytes("png")
    page.add_redact_annot(page.rect, fill=(1, 1, 1))
    page.apply_redactions(images=2, graphics=1, text=0)
    page.insert_image(page.rect, stream=image)
    for item in observations:
        rect = fitz.Rect(item["bbox"])
        text = item["text"]
        size = max(2, min(rect.height * 0.75, 14))
        font = "china-s" if re.search(r"[\u3400-\u9fff]", text) else "helv"
        expected = fitz.get_text_length(text, fontname=font, fontsize=size)
        if expected > rect.width:
            size *= rect.width / max(1, expected)
        page.insert_text(
            (rect.x0, rect.y1 - rect.height * 0.18),
            text,
            fontsize=size,
            fontname=font,
            render_mode=3,
        )


if __name__ == "__main__":
    print(json.dumps(recognize_image(Path(sys.argv[1]).resolve()), ensure_ascii=False))
