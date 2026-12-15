---
name: paper-bilingual-supervisor
description: 在 Antigravity 或其他 Agent 中监督本地 PDF 双语翻译、无模型费用预演、Zotero 托管归档、任务接管与恢复。Zotero 队列初筛及按批次选译另用 paperflow。
---

# 本地论文监督入口

从本文件所在的 .agents/skills/paper-bilingual-supervisor 向上三级定位项目根。以项目内 [paper-bilingual/SKILL.md](../../../paper-bilingual/SKILL.md) 为唯一主流程，批量、归档或交接再读 [references/batch.md](../../../paper-bilingual/references/batch.md)。无需启动其他 Agent。不得从历史状态名称推断实际执行者。

在项目根执行以下只读命令。项目 Python 不存在时先检查 paper-bilingual/runtime.local.json。只取 python、config、output_root 和 skill 字段，不打印凭据。

```sh
.venv/bin/python -B paper-bilingual/scripts/paper.py runtime
.venv/bin/python -B paper-bilingual/scripts/paper.py doctor --full
```

SELF_CHECK 到此停止。分别报告本地依赖、配置、版面模型、字体、Zotero 可达性以及尚未验证的页图查看和写库能力。OBSERVE 只读用 handoff，不加 --agent。RESUME 先核对原进程、任务状态和用户授权，再按主协议继续。不得把用户要求自检或阅读协议理解为授权翻译、写库或清理。遇到信息缺口每次只问一个必要问题。无常驻监督进程，退出前按协议交接。
