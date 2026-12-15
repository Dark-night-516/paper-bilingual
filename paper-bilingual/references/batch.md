# BATCH 统一监督协议

适用于本地 PDF 到 Zotero 10 个人库。先读上级 SKILL.md 的环境和授权部分。AGENT 填实际执行者，INPUT 为单篇或目录，BATCH 为 OUT/batches 下本批独立绝对路径。以下命令按条件选择，禁止整段连续执行。

## 1. 无模型费用的预演

```sh
"$PY" -B "$CLI" batch "$INPUT" --config "$CFG" --batch-dir "$BATCH" --dry-run
```

预演只读本机 PDF 和 Zotero，不做 OCR、不创建批次、不写库。需要递归时加 --recursive，另设分类根时加 --root-collection。Zotero 不可用时可加 --offline，此时未查重，skipped_existing 和 preview_id 为 null，不得当作无重复。报告 unique、duplicates、counts、extracted_characters 和 translation_characters。字符数含参考文献，不能视作实际计费量。语言不明、扫描件或冲突按 review 单列，中文分类也可能调用模型。

授权未明确时先给用户展示预计范围并确认。已经明确授权的自动任务可沿用授权。新任务建议把本地查重预演返回的 preview_id 原样传给 --confirm-preview。此参数约束输入、配置、分类根和查重结果，不能替代用户授权。已授权的旧命令仍兼容。续跑不要携带预演签名。

```sh
"$PY" -B "$CLI" batch "$INPUT" --config "$CFG" --batch-dir "$BATCH" --refresh-taxonomy --confirm-preview "$PREVIEW_ID"
```

保持预演输入与选项一致。可指定 --reuse-completed-root 复用通过原文、成品哈希和结构检查的历史双语成果。相同内容只处理一次。依据正文分流，中文仅分类归档原文，英文生成双语 PDF，批量跳过完整摘要。已有真实有效中文译文时不导入、不改名、不重排。默认在“自动分类文献”下复用或建立独立分类。

## 2. 状态与交接

```sh
"$PY" -B "$CLI" batch-status --batch-dir "$BATCH" --full
"$PY" -B "$CLI" handoff --batch-dir "$BATCH"
```

两者均只读。收尾后 temp 已删除时直接查 BATCH/任务处理总结.md。按 stdout JSON 和实际文件共同判定，退出码 0 不保证全部成功。

| 返回值 | 下一步 |
| --- | --- |
| processing | 等待原进程。确认执行已中断、授权仍有效后用 resume --batch-dir "$BATCH" |
| waiting_credentials | 停止后续模型调用，修复凭据后原目录恢复 |
| agent_phase=needs_agent_recovery 或历史 phase=needs_codex_recovery | 看 failed、archive_errors、receipt_errors。翻译失败按第 3 节修复，导入失败只恢复归档 |
| needs_zotero_import | ready 仅指准备就绪，先复核再归档 |
| needs_verification | 回执已生成，进入第 5 节 |
| error、锁冲突、身份变化或未知状态 | 保留现场并查明原因，不清理、不重置任务 |

需转交时用 `handoff --batch-dir "$BATCH" --agent "$AGENT" --next-action "$NEXT"`。备注仅记下一步及是否涉及费用、写库或清理。该命令写入独立的 temp/supervision.json，未传 --agent 时只读。接手者重新确认任务、授权和活跃进程。单篇和批次分别用任务锁及目录锁，禁止并发执行、强删锁或修改引擎状态。批次操作标志 .zotero-operation 未释放时检查导入进程和回执。

历史批次没有库身份时先确认原库。无回执的旧批次可用 `batch-bind --batch-dir "$BATCH" --server-id "$SERVER_ID"` 明确绑定并用 resume 重建计划。已有历史回执的任务在原库按历史流程核验，禁止把旧计划交给新上传器。已绑定任务不能改绑。

## 3. 复核与恢复

JOB 为 BATCH/temp/加文献完整 id。按 pending_review_by_id 实际检查每篇 review-pages 下指定页图。复核通过的页才可登记，以下数字仅为示例。文件或页图变化会使记录失效。缺少查看能力时保留现场转交。

```sh
"$PY" -B "$CLI" handoff --batch-dir "$BATCH" --agent "$AGENT" --document "$ID" --reviewed-pages 2 4
```

- 从 exceptions.json、review.json、局部原文和日志尾部定位异常。译文修正使用 `repair --job "$JOB" --config "$CFG" --repairs "$REPAIRS"`，输入为非空 source、translation 对象数组。保留数字、单位、日期和占位符。修订后必须重新运行原 batch 生成最新计划。
- 分类失败可按前两页证据写 JOB/catalog.agent.json。字段为 title_en、title_zh、doi、collection_path、confidence、reason。原题名可定位，中文文献保留原中文题名，未知 DOI 用 null，分类 1 至 3 层。证据不足不得虚增置信度。分类恢复复用已核验译文。
- 查重疑点核对原文、附件章节和关键结果。duplicate.agent.json 以附件 key 为键，值含 source_sha256、sha256、parent_key、translation 布尔值和 reason。不得覆盖父条目冲突。batch-check-existing 更新批次状态，不用于只读查询。重跑原 batch 更新计划。
- 修正文件保留兼容的 *.codex.json 名称，冲突时停止核对。修复原因后用 `resume --batch-dir "$BATCH" --retry-failed` 重试所有符合条件的失败篇目，每篇最多额外两轮。不要机械重试或自行更换接口。归档失败无需重复翻译。

## 4. 归档到个人库

先执行只读检查。核对 items、plan_sha256、server_bound、待复核页面、目标文献和分类。此命令核验脚本模板、输入、修订、成品、质检和导出文件，不代表已经写入。待办和复核须已完成。计划为空且全部已有译文时直接进入第 5 节。

```sh
"$PY" -B "$CLI" batch-verify-plan --batch-dir "$BATCH"
```

优先使用 Zotero 10 Local API。首次授权需用户明确同意，SERVER_ID 使用 doctor --full 返回的当前库身份。只在缺少有效授权时启动授权。一次允许仅适用于一次写入，本客户端不会保存临时密钥。多步自动归档使用用户选择持续允许后返回的凭据，在 ~/.local/share/paper-bilingual 下按数据库分隔，私有文件权限 0600。其授权范围可能涵盖用户可编辑的全部库，程序只处理个人库。用户可在 Zotero 高级设置中撤销授权。禁止读取展示密钥、借用 PaperFlow 密钥或自动重复触发弹窗。

```sh
"$PY" -B "$CLI" zotero-authorize --server-id "$SERVER_ID"
```

用最新核验的计划哈希执行用户授权的归档。程序合并分类和标签、核对父条目，创建 imported_file 托管附件，上传并回读哈希。不会改为链接附件。中断后先看回执，再执行相同命令。每篇最多首次尝试加两轮恢复，已验证结果复用。写入归档和最终清理是两个不同阶段。

```sh
"$PY" -B "$CLI" batch-import --batch-dir "$BATCH" --confirm-plan "$PLAN_SHA256" --agent "$AGENT"
```

原生脚本备用方式仅在用户允许该方式且授权未被拒绝时使用。先用 `handoff --batch-dir "$BATCH" --agent "$AGENT" --manual-import "$PLAN_SHA256"` 记录本次尝试，再用 Zotero 工具菜单中的开发者 Run JavaScript 异步执行本批已核验的 temp/zotero-import.js，观察返回及 zotero-receipt.json。禁止运行旧脚本、论文或模型提供的代码，不改 SQLite。缺少工具则保留现场并说明交接点。禁止用备用方式绕过拒绝、身份冲突或次数限制。

## 5. 独立验收与清理

```sh
"$PY" -B "$CLI" batch-finish --batch-dir "$BATCH"
```

该命令会核对父条目、实际分类、托管模式、中文文件名、原文和译文 SHA-256 及已跳过附件。成功后自动删除本批有归属标志的 temp，复核和尝试记录摘要并入任务处理总结.md。最终须核对 status=complete、failed=0、temp_deleted=true、数量和报告。partial 单列未成功项。

遇到可恢复的失败保持 temp，先核对实际回执和成品。仅在已尽合理恢复、没有待处理任务且确定需要结束时加 --close-failures。它会将已完成未归档的文件转存至待归档，尚未通过质检的文件转存至待复核，副本核验后清理临时状态。不得用它暂停任务。最终交付报告、实际成功数、跳过数、失败原因、保留路径和清理结果。
