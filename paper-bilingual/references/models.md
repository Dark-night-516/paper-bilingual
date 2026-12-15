# 模型配置

首次安装后可双击 `~/.local/share/paper-bilingual/Configure.command`。例如服务商文档给出的请求地址为 `https://api.example.org/v1/chat/completions`，示例请求体为 `{"model":"example-model","messages":[]}`，第一项填完整地址，第二项填 `example-model`。这是格式示意，需换成实际值。不要填聊天网页、带令牌的链接或仅到 /v1 的根地址。核对目标主机后输入 yes。密钥只在系统提示中输入，不会出现在命令参数中。配置过程不试译。

向导只修改原始空白副本。已配置的远程模型如需更换密钥，请在本机“钥匙串访问”中按模型项 `api_key_keychain_service` 所示的确切名称找到对应项目。更换服务商时请使用新的钥匙串项目，不要把原服务商密钥发给新地址。

手动安装时用[安装指南](install.md)中的 init-config 创建私有配置，保留仓库中的公开模板不变。默认填写 models.custom 下的 url 和 model，api_key_env 只填环境变量名，不能填密钥。`translation_model` 指向 `models` 中的一个名称，可增加多个模型并切换默认项。默认所有自动任务使用该模型。可用 `roles` 为不同任务选模型：

```json
"roles": {"translation":"cheap", "analysis":"strong", "summary":"strong", "quality":"strong"}
```

这些名称须在 `models` 中定义。未指定的角色回退到 `translation_model`。`analysis` 分类边界，并在批次模式中提取英文题名、翻译中文题名和确定内容分类；`summary` 写证据摘要，`quality` 做一次有限语义抽查；翻译失败项修复使用翻译模型。配置同一模型也可运行。模型需支持遵循 JSON 格式指令，不依赖服务端 JSON 模式。

## OpenAI 兼容接口

`protocol: "openai"` 表示向 `url` 指定的完整 URL 发送非流式 Chat Completions JSON，使用 `model`、`messages`、`stream:false` 和输出上限参数。不要只填 `/v1` 根地址。预期响应路径为 `/choices/0/message/content`。

- `api_key_env` 是密钥环境变量名称；无认证的内网/本机服务可留空。
- `auth_header` 默认 `Authorization`，`auth_prefix` 默认 `Bearer `，可按单位接口文档改为其他值。
- `headers_env` 可将其他头部映射到本机环境变量，如 `{"X-API-Key":"COMPANY_KEY"}`。
- `extra_body` 仅添加已确认支持的参数，如服务特定的关闭思考开关。默认不猜测 `enable_thinking` 等字段，也不发送 `temperature`。
- `max_tokens_field` 默认 `max_tokens`，服务要求其他字段时按文档配置。
- 远程明文 HTTP 需明确配置 `allow_http:true`；不要关闭 TLS 证书校验。

桌面 Agent 启动的进程不一定继承 Terminal 中新设置的变量。密钥不可达时，说明变量缺失并让用户通过本机受信配置注入，或使用单位无认证内网端点；不要让用户把密钥粘贴进对话。

macOS 长期保存可以使用钥匙串。用户在自己的终端执行以下命令，按随后出现的提示输入密钥，密钥不作为命令参数或聊天内容：

```bash
security add-generic-password -U -a "$USER" -s "paper-bilingual.custom" -w
```

`-w` 必须位于最后。模型项填写 `"api_key_keychain_service":"paper-bilingual.custom"`，默认账号为当前系统用户，也可指定 `api_key_keychain_account`。程序优先读环境变量，缺失时从这个明确配置的钥匙串项目读取。重启后仍可读，但服务端撤销的密钥仍需更换。首次访问或钥匙串锁定时由用户完成系统授权；不关闭钥匙串保护，不设置允许任意应用访问。诊断只报告可否读取，不能打印密钥或命令返回内容。

## 自定义 JSON HTTP

非兼容接口可使用 `protocol: "json_http"`，通过 `request_template` 映射 JSON 请求与 `response_pointer` 提取结果。不执行任意适配代码。

`request_template` 中的 `${prompt}` 是系统提示与待译文本组合，`${text}` 仅是最后一条待译文本，`${model}` 是配置模型名。翻译规则需要传给模型，通常选 `${prompt}`。`response_pointer` 使用 JSON Pointer，如 `/result/text`，支持数组下标与 `~0`/`~1` 转义。

自定义接口的输出上限必须按其协议写在模板中，例如 `max_new_tokens:4096`；通用配置无法替未知协议强制设置服务端 token 上限。OAuth、签名、流式专有协议或特殊二进制接口需先取得文档，再扩展适配，不能声称通用模板支持所有接口。

## 探测与上限

```bash
"$PY" "$SKILL/scripts/paper.py" probe --config "/absolute/config.local.json" --work "/absolute/probe"
```

这只发送内置温度测试句，结果用于诊断连通性和翻译方向。已验证配置不必每篇重测。它不验证整篇论文质量，也不会自动选择新的外部供应商。

请求上限和发送字符上限包含失败重试，保存在每篇任务的 `usage.json` 中；续跑不会重置。自动流程不会中途请求提高上限，达到上限时一次性返回停止报告并保留缓存。需要增加时按用户明确选择调整。模型返回截断或公式占位符损坏时停止并且不缓存坏结果。超时重试可能在服务端重复计费，次数有限。

接口返回 `usage.prompt_tokens` 和 `usage.completion_tokens` 时累计实际报告值；缺失时增加 `usage_missing_calls`。未返回的失败请求用量和监督 Agent 对话用量均无法精确统计，不宣称费用完整。定价未知时不估算金额。

缓存按完整非密钥模型配置、提示和文本隔离。模型参数、服务地址或术语表改变时新请求使用新键；同名模型在服务端被替换而配置不变时，需更换模型配置中的版本标识字段以使缓存失效。

## 批量与复查配置

`workflow.batch_items` 默认 12，`batch_characters` 默认 6000，按页分组。`repair_rounds` 默认 1，最多 2；整批结构错误最多拆分一次，仅修复失败项。`table_cells`、`semantic_quality` 默认开启，语义检查至多 10 项、输入原译文合计 10000 字符，修正后最多重新排版一次。`ocr` 默认 `auto`。

单篇上限由所有角色共享；token 统计按角色记录，服务返回的上游缓存命中 token 另计。逐项旧翻译缓存可复用，批次变化不会使它失效。批量传输会减少重复请求与提示，但具体节省需以真实用量衡量。

已完成阶段按输入、配置与产物哈希保存到 `checkpoints.json`。后续摘要或导出失败时，续跑不会重复完成的翻译和语义检查。摘要只要求模型返回证据句段编号，英文原句由脚本本地回填，减少输出和引用校验重试。

批次模式将所有中间文件和响应缓存放在本批次 temp 内，费用按篇跨角色累计。核验归档并结束后删除这些临时缓存；跨已结束批次不会继续复用已删除的文本响应缓存。Zotero 中的源文件标记和附件内容校验用于避免重复归档。批次恢复不能通过改写费用统计、提高请求上限或静默更换模型完成。

## 交通工程术语

默认只为当前片段命中的内置交通工程术语添加提示，覆盖接管准备度、接管时间、车头时距、间隙接受、共享控制等。自定义 glossary 同名键优先。workflow.traffic_terms 设为 false 可关闭内置提示。术语不一致会提高语义抽查优先级，常见数值与单位、明确标注的接管时间、车头时距和间隙另做规则校验。复杂单位换算、跨句指标和多组实验结果仍需抽查。改变配置会改变任务指纹，请勿在运行中的批次直接修改。
