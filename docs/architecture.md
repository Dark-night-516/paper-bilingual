# 处理流程与恢复边界

[技能指令](../paper-bilingual/SKILL.md)负责分流和授权，命令入口为 [paper.py](../paper-bilingual/scripts/paper.py)。引擎位于 `paper-bilingual/scripts/engine/`。单篇和批量共用翻译与排版，批量在外层增加查重、分类和归档。

```mermaid
flowchart TD
    A[本地 PDF] --> B{是否授权归档}
    B -->|仅本地| C[单篇任务]
    B -->|需要归档| D[批次预演与查重]
    D -->|英文且需要翻译| E[解析与 OCR]
    C --> E
    E --> F[确定参考文献区域并准备正文]
    F --> G[翻译、表格修补、语义抽查]
    G --> H[左右合成与结构质检]
    H -->|单篇| I[证据摘要与页图复核]
    H -->|批量| J[标题与内容分类]
    D -->|中文原文| J
    D -->|已验证译文| K[记录跳过并在结束前复核]
    J --> L[复核页图与计划]
    L --> M[授权导入与回执验证]
    M --> N[报告、保留失败产物、按条件清理]
    K --> N
```

## 关键检查

| 环节 | 主要模块 | 决策依据 |
| --- | --- | --- |
| 任务身份 | automatic_run、paperlib | 已有任务先比较原文。传错文件会拒绝执行，原任务记录保持不变。正文、配置、修正文件等参与指纹计算。 |
| 模型调用 | model_client、batch_translate、automated_tasks | 段落缓存与任务用量分开保存。请求上限跨角色共享，失败重试也计入。接口缺少用量时不能推算实际费用。 |
| 排版与抽查 | babel_engine、automatic_quality | 修正后可再次排版。参考文献页、共页区域、双栏尺寸与中文覆盖单独核对。 |
| 断点与复核 | evidence、supervision | 断点要求固定文件集合及匹配哈希。新结果记录质检报告哈希，报告记录页图哈希。复核记录另绑定 PDF 和页图，自动检查不会代签复核。 |
| 批次 | batch_workflow、zotero_duplicates、batch_catalog | 同内容按哈希合并。离线预演不提供查重结论。分类失败可在原目录复用合格的译文。 |
| 归档与清理 | archive、local_zotero、layout_cleanup | 核验库身份、归档计划、附件模式和文件哈希。单篇排版临时文件清理与整批清理相互独立。 |

单篇先查看 `status --job ... --full` 的顶层 `status`。原流水线记录在 `pipeline` 中。若顶层为 `integrity_error`，暂停交付，核对 `integrity`。在原授权范围内以相同输入、配置、目录及缓存恢复。缺少的质检报告只有在断点内容和哈希一致时才会恢复。已变更的质检报告保留待查。缺失或失配的页图可从已核验的双语 PDF 重绘，重绘结果仍须满足原哈希。旧任务没有生成时页图哈希，需结合 PDF 人工核对。配置或正文变动可能触发模型请求。

批量先用 `handoff --batch-dir ...` 查看待办。计划通过只说明导入文件一致，仍需单独检查待复核页和用户授权。不要手工删除任务目录或覆盖用量文件。已退出的监督会话不会在后台继续执行。

## 验证与维护

在完整仓库根目录执行以下命令。安装位置有变化时，请按 runtime.local.json 调整 Python 路径。Node.js 用于模拟导入测试。

```sh
PY="$HOME/.local/share/paper-bilingual/runtime/bin/python"
"$PY" -B -m unittest discover -s tests
node tests/smoke_zotero_import.mjs
"$PY" -B tools/package_skill.py
```

打包脚本只复制清单中的技能文件，文件名包含内容哈希。完整试排需要仓库中的 tests 目录。

- Python 单元测试使用临时目录、合成论文和模拟接口。macOS 的 Vision 用例需要安装桥接包及系统权限。Linux 持续集成仅覆盖通用逻辑。
- 在本机安装完整依赖和版面资产后，可运行 `"$PY" -B tests/smoke_automatic.py` 与 `"$PY" -B tests/smoke_batch.py`。两者调用 BabelDOC，使用本机回环端口模拟模型。批量测试止于待复核的导入计划，不写入真实文献库。
- `node tests/smoke_zotero_import.mjs` 在内存中验证备用导入脚本。真实服务的费用、翻译质量、授权及跨设备同步需另行验证。
- 变更发布内容时同步核对根目录的 `.gitignore` 和 [portable.py](../paper-bilingual/scripts/portable.py) 的 `FILES`。修改示例配置需确认无真实接口或凭据后更新模板摘要。该检查防止误打包，不能代替提交前检查 Git 差异。
- 保持现有任务指纹，只有会改变译文或排版语义的升级才考虑更新 `PIPELINE_VERSION`。后续若拆分批次模块，优先隔离报告生成和回执清理，保留现有入口、锁和状态格式的回归测试。
