"""BabelDOC bridge: local layout; bounded third-party text translation only."""

from __future__ import annotations

import argparse
import json
import logging
import re
import shutil
from pathlib import Path

from .model_client import ModelClient, ModelError, translation_messages, validate_placeholders
from .batch_translate import BatchTranslator, translate_babel_document
from .paperlib import ensure_prepared, file_hash, write_json
from .font_compat import install_font_compatibility
from .layout_compat import safe_typesetter
from .layout_cleanup import generated_files, snapshot


def run(job, config, cache, client_factory=ModelClient, layout_factory=None):
    # BabelDOC 0.6.4 keeps layout/font assets in ~/.cache/babeldoc.
    # Do not invent a cache environment override or change the user's HOME.
    from babeldoc.docvision.doclayout import DocLayoutModel
    from babeldoc.format.pdf import high_level
    from babeldoc.format.pdf.document_il.midend.il_translator import ILTranslator
    from babeldoc.format.pdf.translation_config import TranslationConfig, WatermarkOutputMode
    from babeldoc.translator.translator import BaseTranslator, set_translate_rate_limiter

    job = Path(job).resolve()
    ensure_prepared(job)
    client = client_factory(config, Path(cache) / "translations.sqlite3", job / "usage.json")
    issues = []

    def progress(**details):
        write_json(job / "engine-progress.json", details)

    batch = BatchTranslator(client, progress)
    batching = client.config.get("workflow", {}).get("batch_translation", True)

    class CaptureEngineErrors(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.ERROR:
                issues.append({"kind": "engine_error", "message": record.getMessage()})

    capture = CaptureEngineErrors()
    logging.getLogger("babeldoc").addHandler(capture)

    class TextBridge(BaseTranslator):
        name = "paper-bilingual"

        def __init__(self):
            # Use our endpoint-scoped cache, not BaseTranslator's cross-endpoint cache.
            self.lang_in, self.lang_out = "en", "zh"
            self.model = client.provider.get("model", client.name)
            self.translate_call_count = 0
            self.translate_cache_call_count = 0

        def get_formular_placeholder(self, placeholder_id):
            return "{v" + str(placeholder_id) + "}", rf"\{{\s*v\s*{placeholder_id}\s*\}}"

        def get_rich_text_left_placeholder(self, placeholder_id):
            return f"<b{placeholder_id}>", rf"<\s*b{placeholder_id}\s*>"

        def get_rich_text_right_placeholder(self, placeholder_id):
            return f"</b{placeholder_id}>", rf"<\s*/\s*b{placeholder_id}\s*>"

        def translate(self, text, ignore_cache=False, rate_limit_params=None):
            return self.do_translate(text)

        def do_translate(self, text, rate_limit_params=None):
            self.translate_call_count += 1

            def validate(result):
                try:
                    validate_placeholders(text, result)
                except ModelError:
                    issues.append(
                        {"kind": "placeholder_mismatch", "source": text, "translation": result}
                    )
                    raise

            if batching:
                if text not in batch.results:
                    raise ModelError("排版回调出现未收集的文本，拒绝额外逐段请求。")
                result = batch.results[text]
            else:
                result = client.call(translation_messages(client.config, text), validator=validate)
            if (
                result.strip() == text.strip()
                and len(re.findall(r"[A-Za-z]", text)) > 30
                and not re.fullmatch(r"\s*(?:\{v\d+\}\s*)?https?://\S+\s*", text)
            ):
                issues.append({"kind": "unchanged_english", "source": text, "translation": result})
            return result

        def do_llm_translate(self, text, rate_limit_params=None):
            # Select BabelDOC's plain translation path: avoid per-paragraph long LLM prompts.
            raise NotImplementedError

    analysis = json.loads((job / "analysis.json").read_text())

    class BatchedILTranslator(ILTranslator):
        def translate(self, docs):
            translate_babel_document(self, docs, batch)
            write_json(job / "translation-items.json", batch.records)
            super().translate(docs)

    set_translate_rate_limiter(2)
    output_dir = job / "engine-output"
    output_dir.mkdir(exist_ok=True)
    progress(stage="layout_analysis")
    model = (layout_factory or DocLayoutModel.load_onnx)()
    translation_config = TranslationConfig(
        translator=TextBridge(),
        input_file=job / "body.pdf",
        lang_in="en",
        lang_out="zh",
        doc_layout_model=model,
        output_dir=output_dir,
        working_dir=job / "engine-work",
        no_dual=True,
        no_mono=False,
        auto_extract_glossary=False,
        save_auto_extracted_glossary=False,
        disable_rich_text_translate=True,
        skip_scanned_detection=True,
        ocr_workaround=bool(analysis["ocr_pages"]),
        watermark_output_mode=WatermarkOutputMode.NoWatermark,
        pool_max_workers=1,
        qps=2,
        disable_same_text_fallback=True,
        min_text_length=1,
    )
    font_events = []
    layout_events = []
    restore_fonts = install_font_compatibility(font_events)
    original_typesetter = high_level.Typesetting
    high_level.Typesetting = safe_typesetter(original_typesetter, layout_events)
    try:
        if batching:
            high_level.ILTranslator = BatchedILTranslator
        prior_scratch = snapshot(job)
        result = high_level.translate(translation_config)
        for tracking_path in (job / "engine-work").rglob("translate_tracking.json"):
            tracking = json.loads(tracking_path.read_text())

            def find_errors(value):
                if isinstance(value, dict):
                    if value.get("has_error") or value.get("error_message"):
                        issues.append({"kind": "engine_paragraph_error", "details": value})
                    for child in value.values():
                        find_errors(child)
                elif isinstance(value, list):
                    for child in value:
                        find_errors(child)

            find_errors(tracking)
        if client.failed:
            raise ModelError("部分段落请求失败，未生成可交付的对照文献。修复配置后可利用缓存继续。")
        if not result.mono_pdf_path or not Path(result.mono_pdf_path).is_file():
            raise ModelError("翻译引擎没有生成译文 PDF。")
        shutil.copy2(result.mono_pdf_path, job / "translated.pdf")
        client.stats["status"] = "needs_review" if issues else "translated"
        client.save()
        write_json(
            job / "translation.json",
            {
                "status": client.stats["status"],
                "issues": len(issues),
                "body_sha256": file_hash(job / "body.pdf"),
                "layout_scratch": generated_files(job, prior_scratch),
            },
        )
    except Exception as error:
        write_json(
            job / "translation-failure.json", {"type": type(error).__name__, "message": str(error)}
        )
        raise
    finally:
        restore_fonts()
        high_level.Typesetting = original_typesetter
        write_json(job / "font-compatibility.json", {"repairs": font_events})
        write_json(job / "layout-compatibility.json", {"repairs": layout_events})
        high_level.ILTranslator = ILTranslator
        issues.extend({"kind": "unresolved_translation", **item} for item in batch.issues)
        logging.getLogger("babeldoc").removeHandler(capture)
        write_json(job / "review.json", {"issues": issues})
        client.save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--job", required=True)
    parser.add_argument("--config", required=True)
    parser.add_argument("--cache", required=True)
    args = parser.parse_args()
    run(args.job, args.config, args.cache)
