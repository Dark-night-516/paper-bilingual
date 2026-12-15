#!/usr/bin/env python3
"""Commands emit small JSON manifests, without loading whole papers into agent context."""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import subprocess
import sys
from pathlib import Path


def emit(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def runtime_paths():
    skill = Path(__file__).resolve().parents[1]
    path = skill / "runtime.local.json"
    data = json.loads(path.read_text()) if path.is_file() else {}

    def locate(value):
        return os.path.abspath(skill / Path(value).expanduser()) if value else None

    return {
        "python": locate(data.get("python", sys.executable)),
        "config": locate(data.get("config")),
        "output_root": locate(data.get("output_root")),
        "skill": str(skill),
    }


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="本地论文双语处理、跨 Agent 监督和 Zotero 托管归档"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("runtime", help="只读解析运行路径，不输出凭据")
    p = sub.add_parser("init-config", help="在技能目录外创建私有模型配置，不覆盖已有文件")
    p.add_argument("--config", required=True)
    p = sub.add_parser("doctor", help="检查运行环境，--full 校验版面资产并读取 Zotero 身份")
    p.add_argument("--full", action="store_true")
    p.add_argument(
        "--share", action="store_true", help="仅输出适合反馈的本机状态，不查询 Zotero 或读取密钥"
    )
    p.add_argument("--config")
    p.add_argument(
        "--check-credentials", action="store_true", help="可能触发钥匙串授权，仅报告是否可用"
    )
    p = sub.add_parser("zotero-authorize", help="申请独立的本地授权，不导入文件")
    p.add_argument("--server-id", required=True)
    p = sub.add_parser(
        "handoff", help="默认只读。--agent 写入交接，--reviewed-pages 仅限实际已检查的页面"
    )
    dest = p.add_mutually_exclusive_group(required=True)
    dest.add_argument("--job")
    dest.add_argument("--batch-dir")
    p.add_argument("--agent")
    p.add_argument("--document")
    p.add_argument("--reviewed-pages", nargs="+", type=int)
    p.add_argument("--next-action")
    p.add_argument("--manual-import", metavar="PLAN_SHA256")
    for command, description in {
        "batch-verify-plan": "只读核验批次、脚本和成品",
        "batch-import": "写入 Zotero 个人库，要求核对计划和视觉复核记录",
        "batch-bind": "为无回执的历史批次绑定已核对的数据库",
        "resume": "继续原批次翻译，可能产生模型费用",
    }.items():
        p = sub.add_parser(command, help=description, description=description)
        p.add_argument("--batch-dir", required=True)
        if command == "batch-import":
            p.add_argument("--confirm-plan", required=True)
            p.add_argument("--agent", required=True)
        if command == "batch-bind":
            p.add_argument("--server-id", required=True)
        if command == "resume":
            p.add_argument("--retry-failed", action="store_true")
    p = sub.add_parser("batch", help="批量翻译和准备归档计划，支持 --dry-run")
    p.add_argument("input", help="单篇 PDF 或包含 PDF 的文件夹")
    p.add_argument("--config", required=True)
    p.add_argument(
        "--batch-dir", required=True, help="本批次独立输出目录，工作文件仅放在其 temp 内"
    )
    p.add_argument("--dry-run", action="store_true", help="只读预演，不发送模型请求")
    p.add_argument("--offline", action="store_true", help="仅预演，不查询 Zotero")
    p.add_argument("--confirm-preview", help="要求新批次匹配预演签名")
    p.add_argument("--root-collection", default="自动分类文献")
    p.add_argument("--recursive", action="store_true")
    p.add_argument(
        "--retry-failed", action="store_true", help="监督 Agent 诊断后重试失败篇目，每篇最多两轮"
    )
    p.add_argument(
        "--refresh-taxonomy",
        action="store_true",
        help="先读取 Zotero 独立分类，避免跨批次产生近义分类",
    )
    p.add_argument(
        "--reuse-completed-root", help="按原文和成果哈希核验后，复用此目录下的已完成双语文献"
    )
    p = sub.add_parser("batch-status", help="读取批次小型进度")
    p.add_argument("--batch-dir", required=True)
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("batch-check-existing", help="只读查询 Zotero 并更新本批次跳过标记")
    p.add_argument("--batch-dir", required=True)
    p = sub.add_parser("batch-reconfigure", help="按用户明确指示修正接口配置，保留累计用量")
    p.add_argument("--batch-dir", required=True)
    p.add_argument("--config", required=True)
    p = sub.add_parser("batch-finish", help="核验 Zotero 托管附件并删除本批次 temp")
    p.add_argument("--batch-dir", required=True)
    p.add_argument(
        "--close-failures",
        action="store_true",
        help="有限恢复后结束；未归档的最终 PDF 转存待归档目录",
    )
    p = sub.add_parser("run", help="自动完成整篇任务；只返回最终报告")
    p.add_argument("pdf")
    p.add_argument("--job", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--cache")
    p = sub.add_parser("status", help="只读取小型进度清单")
    p.add_argument("--job", required=True)
    p.add_argument("--full", action="store_true")
    p = sub.add_parser("inspect")
    p.add_argument("pdf")
    p.add_argument("--job", required=True)
    p.add_argument("--ocr", choices=["auto", "always", "never"], default="auto")
    p = sub.add_parser("prepare")
    p.add_argument("--job", required=True)
    p = sub.add_parser("translate")
    p.add_argument("--job", required=True)
    p.add_argument("--config", required=True)
    p.add_argument("--cache")
    p = sub.add_parser("probe")
    p.add_argument("--config", required=True)
    p.add_argument("--work", required=True)
    p = sub.add_parser("repair")
    p.add_argument("--job", required=True)
    p.add_argument("--config", required=True)
    p.add_argument(
        "--repairs", required=True, help="监督 Agent 写好的 source/translation 对照 JSON 数组"
    )
    p.add_argument("--cache")
    p = sub.add_parser("read")
    p.add_argument("--job", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--ids", nargs="+")
    group.add_argument("--search")
    p.add_argument("--limit", type=int, default=6)
    p = sub.add_parser("compose")
    p.add_argument("--job", required=True)
    p.add_argument("--mono")
    p.add_argument("--output", required=True)
    p.add_argument("--reviewed", action="store_true", help="监督 Agent 已核对异常段落和译文页图")
    p = sub.add_parser("render")
    p.add_argument("pdf")
    p.add_argument("--output", required=True)
    p.add_argument("--pages", type=int, nargs="+", required=True)
    p = sub.add_parser("summary-pdf")
    p.add_argument("--job", required=True)
    p.add_argument("--summary", required=True, help="监督 Agent 写好的 summary.json")
    args = parser.parse_args()
    if args.command == "init-config":
        from portable import create_config

        dest = create_config(Path(__file__).resolve().parents[1], args.config)
        emit(
            {
                "config": str(dest),
                "next": "在本机填写 models.custom 的 url 与 model。api_key_env 只填环境变量名。",
                "model_requests": 0,
            }
        )
        return
    if args.command == "runtime":
        emit(runtime_paths())
        return
    if args.command == "zotero-authorize":
        from engine.local_zotero import LocalLibrary

        emit(LocalLibrary(args.server_id).authorize())
        return
    if args.command == "handoff":
        from engine.supervision import handoff

        emit(
            handoff(
                args.job or args.batch_dir,
                single=bool(args.job),
                agent=args.agent,
                document=args.document,
                pages=args.reviewed_pages,
                next_action=args.next_action,
                manual_import=args.manual_import,
            )
        )
        return
    if args.command.startswith("batch") or args.command == "resume":
        from contextlib import redirect_stdout

        from engine.archive import bind, import_batch, plan_status
        from engine.batch_workflow import (
            advance,
            finish,
            load_state,
            small_report,
        )
        from engine.local_zotero import LocalLibrary
        from engine.supervision import handoff, preview

        with redirect_stdout(sys.stderr):
            if args.command == "batch-verify-plan":
                result = plan_status(args.batch_dir)
            elif args.command == "batch-bind":
                result = bind(args.batch_dir, args.server_id)
            elif args.command == "batch-import":
                result = import_batch(args.batch_dir, args.confirm_plan, args.agent)
            elif args.command == "resume":
                state = load_state(args.batch_dir)
                if state["phase"] not in (
                    "processing",
                    "needs_codex_recovery",
                    "waiting_credentials",
                ):
                    raise ValueError("当前无需继续翻译，请检查待复核页、计划和回执。")
                result = advance(
                    state["input"],
                    state["config"],
                    args.batch_dir,
                    state["root_collection"],
                    state.get("recursive", False),
                    args.retry_failed,
                    state.get("reuse_root"),
                    check_library=True,
                    refresh=True,
                    library=LocalLibrary(state.get("server_id")),
                )
            elif args.command == "batch" and args.dry_run:
                result = preview(
                    args.input,
                    args.config,
                    args.batch_dir,
                    args.recursive,
                    args.root_collection,
                    None if args.offline else LocalLibrary(),
                )
            elif args.command == "batch":
                if args.offline:
                    raise ValueError("--offline 仅用于 --dry-run。")
                result = advance(
                    args.input,
                    args.config,
                    args.batch_dir,
                    args.root_collection,
                    args.recursive,
                    args.retry_failed,
                    args.reuse_completed_root,
                    check_library=True,
                    refresh=args.refresh_taxonomy,
                    library=LocalLibrary(),
                    preview_id=args.confirm_preview,
                )
            elif args.command == "batch-check-existing":
                from engine.zotero_duplicates import check_existing

                state = load_state(args.batch_dir)
                if not state.get("server_id"):
                    raise ValueError("历史批次需先核对并绑定数据库。")
                lib = LocalLibrary(state["server_id"])
                result = check_existing(Path(args.batch_dir).resolve(), lib.get, lib.all("items"))
            elif args.command == "batch-reconfigure":
                from engine.batch_workflow import reconfigure

                result = reconfigure(args.batch_dir, args.config)
            elif args.command == "batch-finish":
                result = finish(args.batch_dir, args.close_failures)
            else:
                result = (
                    handoff(args.batch_dir)
                    if args.full
                    else small_report(Path(args.batch_dir).resolve(), load_state(args.batch_dir))
                )
        emit(result)
        return
    if args.command == "run":
        from contextlib import redirect_stdout

        from engine.automatic_run import run

        with redirect_stdout(sys.stderr):
            result = run(args.pdf, args.config, args.job, args.cache)
        emit(result)
        if result["status"] not in {"complete", "completed_with_warnings", "already_running"}:
            raise SystemExit(2)
        return
    if args.command == "status":
        from engine.supervision import single_status

        emit(single_status(Path(args.job).resolve(), args.full))
        return
    if args.command == "doctor":
        from engine import VERSION

        report = {
            "engine_version": VERSION,
            "platform": platform.system(),
            "python": sys.version.split()[0],
            "dependencies": {
                m: importlib.util.find_spec(m) is not None
                for m in ("pymupdf", "babeldoc", "Vision", "bitstring")
            },
        }
        if args.share:
            if args.full or args.check_credentials:
                parser.error("--share 请单独使用，不能同时检查凭据或查询 Zotero。")
            # Only allowlisted booleans leave this path, including on malformed local input.
            try:
                from engine.model_client import load_config

                config = args.config or runtime_paths()["config"]
                for role in ("translation", "analysis", "summary", "quality"):
                    load_config(config, role)
                ready = True
            except (
                ImportError,
                ValueError,
                RuntimeError,
                KeyError,
                TypeError,
                OSError,
                AttributeError,
            ):
                ready = False
            emit(
                {
                    **report,
                    "model_config_valid": ready,
                    "model_requests": 0,
                    "note": "仅检查依赖是否存在和配置格式，未检查密钥、连通性、排版资产或 Zotero。",
                }
            )
            return
        details = {}
        if args.full or args.check_credentials:
            from engine.supervision import diagnostic

            config = args.config or runtime_paths()["config"]
            if not config:
                raise ValueError("请指定 --config 或提供 runtime.local.json。")
            details = diagnostic(config, args.check_credentials)
        emit(
            {
                **report,
                "executable": sys.executable,
                "note": "基础检查只检测 Python 包。可用 --full --config 检查本地运行条件。",
                **details,
            }
        )
        return
    if args.command == "probe":
        from engine.model_client import ModelClient

        work = Path(args.work).resolve()
        work.mkdir(parents=True, exist_ok=True)
        client = ModelClient(args.config, work / "probe.sqlite3", work / "probe-usage.json")
        result = client.call(
            [
                {
                    "role": "system",
                    "content": "Translate into Simplified Chinese. Output translation only.",
                },
                {"role": "user", "content": "The sample temperature is 25 degrees Celsius."},
            ]
        )
        client.stats["status"] = "success"
        client.save()
        emit(
            {
                "response": result,
                "usage": client.stats,
                "note": "接口通路探测，不能替代论文翻译质量评估。",
            }
        )
        return
    from engine.paperlib import (
        compose,
        ensure_prepared,
        file_hash,
        inspect_pdf,
        prepare,
        render_pages,
        write_json,
    )

    if args.command == "inspect":
        emit(inspect_pdf(args.pdf, args.job, args.ocr))
    elif args.command == "prepare":
        emit(prepare(args.job))
    elif args.command == "read":
        job = Path(args.job)
        ensure_prepared(job)
        chunks = [json.loads(line) for line in (job / "body.jsonl").read_text().splitlines()]
        selected = [
            c
            for c in chunks
            if (c["id"] in args.ids if args.ids else args.search.casefold() in c["text"].casefold())
        ]
        emit({"matches": len(selected), "chunks": selected[: max(1, min(args.limit, 20))]})
    elif args.command == "translate":
        from engine.model_client import load_config

        job, config = Path(args.job).resolve(), Path(args.config).resolve()
        ensure_prepared(job)
        load_config(config)  # validate before initializing/downloading engine assets
        cache = Path(args.cache).resolve() if args.cache else job.parent / ".paper-cache"
        cache.mkdir(parents=True, exist_ok=True)
        if (job / "translation.json").exists():
            (job / "translation.json").replace(job / "translation.previous.json")
        with (job / "engine.log").open("w") as log:
            process = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "engine.babel_engine",
                    "--job",
                    str(job),
                    "--config",
                    str(config),
                    "--cache",
                    str(cache),
                ],
                env=dict(
                    os.environ,
                    PYTHONPATH=os.pathsep.join(
                        [str(Path(__file__).resolve().parent), os.environ.get("PYTHONPATH", "")]
                    ),
                ),
                stdout=log,
                stderr=subprocess.STDOUT,
                check=False,
            )
        if process.returncode:
            emit(
                {
                    "status": "failed",
                    "engine_log": str(job / "engine.log"),
                    "note": "日志可能包含论文原文，按需读取最后少量行诊断；不要将全文加入对话。缓存已保留。",
                }
            )
            raise SystemExit(process.returncode)
        emit(json.loads((job / "translation.json").read_text()))
    elif args.command == "repair":
        from engine.model_client import ModelClient

        job = Path(args.job).resolve()
        ensure_prepared(job)
        cache = Path(args.cache).resolve() if args.cache else job.parent / ".paper-cache"
        import fcntl
        from contextlib import nullcontext

        from engine.batch_workflow import OWNER, batch_lock, load_state

        repairs = json.loads(Path(args.repairs).read_text())
        if not isinstance(repairs, list) or not repairs:
            raise ValueError("repairs 必须为非空 source/translation 对象数组。")
        in_batch = (job.parent / OWNER).is_file()
        guard = batch_lock(job.parent.parent) if in_batch else nullcontext()
        with guard, (job / ".run.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if in_batch:
                state = load_state(job.parent.parent)
                if file_hash(args.config) != state["config_sha256"]:
                    raise ValueError("修正配置与批次不符。")
            client = ModelClient(args.config, cache / "translations.sqlite3", job / "usage.json")
            client.repair_many(repairs)
            if in_batch:
                # Prevent execution of stale generated plans until batch is run again.
                write_json(job.parent / "zotero-plan.json", {"status": "needs_regeneration"})
        emit(
            {
                "repairs_cached": len(repairs),
                "note": "由当前 监督 Agent 修正，未调用外部模型；重新运行原 run 或 batch 命令应用修正。",
            }
        )
    elif args.command == "compose":
        job = Path(args.job).resolve()
        if not args.reviewed:
            raise ValueError("需先由 监督 Agent 核对 review.json 和译文页图，再使用 --reviewed。")
        if not args.mono:
            state = json.loads((job / "translation.json").read_text())
            if state["body_sha256"] != file_hash(job / "body.pdf"):
                raise ValueError("正文已改变，译文失效，请重新翻译。")
        emit(compose(job, args.mono or job / "translated.pdf", args.output))
    elif args.command == "render":
        emit({"images": render_pages(args.pdf, args.output, args.pages)})
    elif args.command == "summary-pdf":
        from engine.summary_pdf import make_summary

        emit(make_summary(args.job, args.summary))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, ImportError, KeyError) as error:
        emit({"status": "error", "message": str(error)})
        raise SystemExit(2)
