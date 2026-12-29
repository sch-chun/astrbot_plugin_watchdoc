# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/lang/zh-CN/).

## [1.3.0] - 2026-12-29

### Added

- **Meme Manager 插件服务接入**：`send_meme` 改为调用 Meme Manager 5.6.0+ 提供的 `anka/meme_manager:meme-send` 插件服务（`send_meme` 方法），不再构造合成事件、导入 meme_manager 私有模块或读取其内部后端；选包、会话 / 人格解析、选图器、概率门控、数量上限和「仅通过工具发送表情」统一由 Meme Manager 处理。服务未安装、不可用、跳过或失败时降级跳过，不阻断推送；部分发送成功时按已发送处理，不重复发送。

### Changed

- **最低 AstrBot 版本提升至 4.30.4**：依赖插件间服务 `ctx.service`；CI、四语 README、配置 hint 同步更新，并注明 `send_meme` 需要 meme_manager ≥5.6.0。
- **`docs/meme_attachment_plan.md`** 标注为初版私接方案的历史设计记录。

### Fixed

- **短摘要仍显示展开按钮**：`.summary-toggle` 的 `display: inline-block` 覆盖了浏览器原生 `[hidden] { display: none }`，导致未超过 4 行的摘要也露出无用的「展开」按钮；补充 `.summary-toggle[hidden] { display: none; }`。

## [1.2.0] - 2026-12-16

### Added

- **推送决策（`decision_enabled`，默认关闭）**：检测到变更后先由决策 Agent 判断本次变更是否值得推送给用户，再决定是否生成总结并推送。单监控项每次检查只决策一次，输入为监控项任务指令（作为关注方向）与本次 diff，不读会话历史与长期记忆；可调用原文查阅工具（`watchdoc_read_document` / `watchdoc_search_document`）和全局已启用的只读工具（网页搜索、本地读取等）查证，最后通过新增的 `watchdoc_decide(push, reason)` 工具提交最终决策，其后的模型文本一律丢弃。被拦截时不读历史、不召回记忆、不生成总结；未产出决策或执行异常时 fail-open 按推送处理并标注兜底来源。决策通过时，模型给出的决策理由会作为总结重点的参考信息注入总结 prompt（限长 512 字符，以代码围栏包裹为不可信数据并放在 diff 之前，要求总结不得执行其中指令或复述原文；兜底理由不注入）。
- **决策配置项**：`decision_provider`（决策模型，留空用默认模型）与 `decision_max_steps`（决策 Agent 最大步数，默认 8），均通过 `condition: { decision_enabled: true }` 仅在开启决策时显示。
- **决策留痕**：被拦截的变更仍写入变更存档（`.md` 新增「## 推送决策」段落、索引新增 `decisions` 字段，记录会话、拦截或推送、理由与来源）；变更记录卡片为每条记录单独提供可展开的「推送决策」项：头栏显示已推送 / 已拦截，展开后列出会话、状态、理由与兜底来源标记。决策关闭时存档结构保持不变。

## [1.1.1] - 2026-12-10

### Added

- **推送节流阈值可配置**：新增 `push_idle_minutes` / `push_defer_minutes` / `push_force_minutes`（默认 5 / 30 / 60 分钟），配置页、四语 hint 与四语 README 同步；配置改动下一轮轮询即生效，无需重载插件。三者始终保持「静默窗口 ≤ 放宽等待 ≤ 强制发送」，填小值会按前一项处理。

### Fixed

- **推送会打断进行中的 Agent Loop**：AstrBot 4.30 的会话是事件表 + 乐观锁，Agent 请求开始时绑定当时的 `leaf_event_id`，之后每次提交上下文都校验它。Watchdoc 推送后会用 `update_conversation` 整段回写会话历史，这会生成 `context.rebased` 并推进 leaf，正在跑的 Loop 下一次提交即抛 `ConversationConflictError: Conversation changed; reload before committing`（用户侧表现为 `Error occurred while processing agent request: ...`），整轮对话失败；如果推送恰好在 Loop 读取 revision 与提交之间落库，还会把 Loop 刚写入的消息一并覆盖掉。
- **推送前判忙（主修复）**：新增 `src/pacing.py`，按会话事件表判断是否有未结束的 turn（最近 `turn.started` 比 `turn.finished` 新）；有就按会话排队，等 turn 结束再推送。另加默认 5 分钟的静默窗口（`push_idle_minutes`）避免打断用户正在进行的对话；发送后、写历史前再确认一次，避免发送耗时期间用户新开对话。
- **等待退让策略**：排队超过 `push_defer_minutes`（默认 30 分钟）仍凑不满静默窗口时，只要 turn 已结束就立即发送、跳过会话历史写入（用户一直在聊，不强行打断）；超过 `push_force_minutes`（默认 60 分钟）仍判断为忙（可能是崩溃残留的 `turn.started`）则只发消息、不写历史，避免推送被永久卡住。
- **会话历史改为 append-only**：写推送历史从整段回写改为 `conversation_manager.add_message_pair` 的事件追加，不再生成 rebase、不再覆盖并发写入的消息；它负责冲突时不静默吃掉对方消息，真正避免 Loop 失败仍靠上面的判忙。旧版 AstrBot 没有该 API 时回退原逻辑。

## [1.1.0] - 2026-12-08

### Added

- **四语 i18n**：补齐 `.astrbot-plugin/i18n/{zh-CN,en-US,ja-JP,ru-RU}.json`，覆盖插件描述、全部 15 个配置项的 description / hint、页面标题，以及配置页内部的 127 条 UI 文案（按钮、提示、空状态、候选/命中面板、变更记录时间线等）；面板切换语言时页面原地重绘，无需刷新。
- **四语 README**：新增 `docs/en`、`docs/ja`、`docs/ru` 三份译文，根 README 顶部加语言导航。
- **i18n 一致性测试**：`tests/test_i18n.py` 校验四语叶子键一致、配置键与 `_conf_schema.json` 对齐、页面名与 `pages/` 目录对齐，并校验前端 UI 兜底表与 `views.main.ui` 同步、占位符一一对应、前端引用的 key 无遗漏，防止后续新增文案漏翻。

### Fixed

- **英文 / 俄文侧边栏排版**：左侧 `Watchdoc` 标题和标签页不再用 `upright` 逐字竖排，改为 `sideways` 整词旋转 90°；中文 / 日文继续保持竖排。
- **Markdown 源提示**：状态栏不再拼接完整 URL，改为“说明 + 下划线动作”；点击动作会自动把 `.md` 地址填入输入框并立即抓取。状态栏长文案单行省略，完整文案保留在 `title` 里，悬停可查看。
- **顶栏横向溢出**：修复 `.tab-panel` / `.bar` 默认 `min-width:auto` 被状态文案、按钮和输入框的最小内容宽度撑开的问题；面板变窄时顶栏内部收缩，不再把整页横向顶长。

## [1.0.0] - 2026-12-07

### ⚠ BREAKING CHANGES

- **最低 AstrBot 版本提升至 4.30.0**：移除 `CronMessageEvent` 兼容层，后台总结事件统一用公开 API 合成；低于 4.30.0 的 AstrBot 不再支持（4.30.0 起 `astrbot.core.cron.events` 已随 cron 重构移除）。

### Added

- **独立日志摘要（`enable_log_summary`）**：开启后，每次文档变更额外调用一次 AI 生成一句话日志摘要，专门记录在变更存档里，便于在日志/外部系统快速定位要点。该调用仅传入**全文 diff**（`make_full_diff`，含未变动行的完整 diff），不带入格、会话历史与会话人格，因此不会污染任何会话上下文。
- **日志摘要模型选择（`log_summary_provider`）**：用 `select_provider` 指定更轻量的模型专门出日志摘要；留空则使用 AstrBot 默认对话模型。该项通过 `condition: { enable_log_summary: true }` 仅在开关开启时显示，提示文案已精简。
- **变更记录保留条数（`max_history`）**：int 配置（默认 50，范围 1–500），控制每个监控项保留的变更记录条数；超过后自动删除最旧记录。
- **变更记录摘要折叠**：摘要超出 4 行时出现「展开」按钮，点击在「展开 / 收起」间切换；**仅当摘要被截断时才显示展开按钮**，未截断的短摘要不显示。针对 `-webkit-line-clamp` 伪溢出在隐藏面板首轮测量为 0 高度的问题，增加 `ResizeObserver` 安全网。
- **摘要来源标签**：开启日志摘要时记录优先展示 `log_summary` 并标注「日志摘要」；未开启或无日志摘要时回退普通推送总结并标注「AI 总结」，两种摘要一眼可辨。
- **文档链接复制**：变更记录里的文档链接改为点击复制到剪贴板（`copyText` 先试 `navigator.clipboard.writeText` 并带 800ms 超时，失败回退 `execCommand`）；按钮内联反馈「已复制 ✓ / 复制失败，请手动复制」。**移除原右上角浮层 toast 弹窗**，不再新增任何弹窗（iframe 内不支持跳转，故改为复制）。
- **Diff 视图增强**：标注行号；hunk 之间存在间隔时显示「⋯ 中间省略 N 行 ⋯ / 开头省略 N 行 ⋯」分隔行；支持间断多行 diff 的正确显示。
- **插件页目录迁移**：从 `pages/designer/` 迁移至 `pages/main/`，与 AstrBot 面板页约定对齐。
- **总结后发送表情包（`send_meme`）**：开启后，每次推送文档变更总结时，按 meme_manager 自身的配置额外发一张表情包（需安装并启用 meme_manager 且开启其选图功能）。选图算法、粒度（语义 / 分类）与选图器（辅助模型 / 决策服务）完全复用 meme_manager，并遵循其发送概率门控；未配置选图器时不发送。配置新增同开关，默认关闭。

### Changed

- **配置项精简与合并**：
  - 移除 `agent_mode`（「总结使用 Agent 循环」布尔开关）；Agent 循环改由 `agent_max_steps` 控制——设为 `0` 即关闭（新默认值），`>0` 启用，原 `agent_max_steps` 默认值由 `16` 改为 `0`。
  - 若干配置项显示名简化：`检查周期`、`独立日志摘要`（去「生成」）、`带上会话人格`（去「总结时」）、`LivingMemory 召回记忆条数`、`参考会话对话历史轮数`、`变更记录保留条数`（压缩原长名）；`全局忽略规则` 的正则说明从名称括号移入 hint；`代理地址` 的 hint 精简。
- **测试与设计文档**：新增 `data.plugins` 真实包名回归、`meme_tool_only` 回归、`Image` 惰性导入断言与真实 meme_manager 契约冒烟（未安装 / 依赖缺失时 skip）；设计文档补 v5.5.3 基线与 `PLUGIN_DATA_DIR` 模块常量说明。

### Fixed

- **表情桥接按真实包名导入**：AstrBot 以 `data.plugins.<目录名>.main` 加载插件，顶层 `astrbot_plugin_meme_manager` 在真实部署不在 `sys.path`；桥接原先既用错顶层包名，又读取实例上不存在的 `mm.PLUGIN_DATA_DIR`，语义模式下表情 100% 发不出且只剩一条 warning。现改为按 `StarMetadata.module.__name__` 推导真实包名，惰性导入 `config` / `backend.selection` / `backend.semantic.query`，`PLUGIN_DATA_DIR` 取 `config` 模块级常量。
- **`meme_tool_only` 明确拦截**：meme_manager 开启「仅通过工具发送表情」时，桥接在概率门控前记录明确原因并跳过，不再误报「未命中概率」；`send_meme` 配置 hint / README 同步补该限制。
- **`Image` 惰性导入**：从模块级 import 移入投递前，AstrBot 消息组件导入失败不再拖垮整个 Watchdoc 插件。
- **LivingMemory 人格 ID 导入**：同步修复 `src/livingmemory_bridge.py` 的顶层包名硬编码，改按 `StarMetadata.module.__name__` 推导 `data.plugins.astrbot_plugin_livingmemory.core.utils`，避免人格过滤路径静默失效。

## [0.4.0] - 2026-11-08

### Fixed

- **兼容已移除 `cron.events` 的 AstrBot（定时任务后台不再 import error）**：旧版 AstrBot 提供 `astrbot.core.cron.events.CronMessageEvent` 作为后台合成 message event 的便利类，插件用它构造事件喂给 `context.tool_loop_agent` 做文档变更总结；本地最新未发布 master 已将该类随 cron 重构（改为 `basic` / `active_agent` 任务）一并移除，导致插件在该 AstrBot 上加载即 `ModuleNotFoundError`。现改为 try/except 双路径：`CronMessageEvent` 存在时走原逻辑（生产正式版行为不变），缺失时用公开 API 合成等价 `AstrMessageEvent`。合成路径对齐生产版的构造细节：`context.get_platform_inst(session.platform_name).meta()` 取 `PlatformMetadata`；构造后显式 `event.session = session` 保住原始 umo（避免 `AstrMessageEvent.__init__` 用 `platform_meta.id` 重建 session、把会话标识改写成平台 id）；`context` 挂在 `event.context_obj` 上（对齐生产版字段名，而非 `event.context`）；并补齐 `sender` / `message` / `message_id` / `raw_message`，使 `get_sender_id()` 等返回有效值。`astrbot_version` 仍声明 `>=4.24.0`，因双路径对新旧 AstrBot 均兼容。

## [0.3.0] - 2026-10-31

### Added

- **代理地址配置项 `proxy_url`**：新增全局代理设置，页面抓取优先走该代理；代理连接失败或超时（连接层错误）时自动回退直连，避免代理不可用导致监控整体失效。留空则沿既有行为直连（或沿用系统环境变量代理）。目标站点返回的 4xx/5xx 不触发回退（直连同理会失败）。

### Fixed

- **代理地址漏写 scheme 不再废掉目标监控**：`proxy_url` 漏写 `http://`（如 `127.0.0.1:7890`）会自动补全为 `http://127.0.0.1:7890` 再走代理，而不再抛 `aiohttp.InvalidURL` 让该目标监控直接失效（`InvalidURL` 不在 `ClientConnectionError` 的 MRO 中，原本会直接冒泡；单目标失败虽被 `_check_one` 的 `except` 兜住不波及其它目标，但该目标确实不工作）。同时把 `aiohttp.InvalidURL` 纳入回退兜底层（仍会触发回退直连）。

## [0.2.4] - 2026-10-30

### Fixed

- **mdrender 媒体标签兼容更多官方 `.md` 源写法**：原 `renderMediaLine` 仅匹配自闭合 `<video ... />`，同行闭合 `<video ...></video>` 与 `<source>` 子标签多格式回退会静默回退成转义文本（修复形同虚设）。现统一三种写法均可渲染，且**支持多个 `<source>`**（如 `a.mp4` + `b.webm` 双格式回退，浏览器自动选首个可播放者）；`<video>` / `<audio>` 的 `src` 仍仅放行 http(s) 白名单，`javascript:` 等非法 src 回落转义（XSS 不变量不变）。
- **围栏代码块匹配与赋值分离**：原围栏正则把语言直接写进字符类（`[A-Za-z0-9_+#.-]+`），导致 ` ```{=html} ` 整行匹配失败、退化成「段落转义 + 空 `<pre>` 壳」，` ``` python `（CommonMark 允许的 info string 前导空格）同样整体坏掉。现放宽正则捕获 info string 首个非空词、忽略其后附加属性（如 Mintlify 的 ` ```python theme={null} `），赋值处再用白名单收紧——仅合法语言标识生成 `lang-*` 类名，`{=html}` 仍被正确渲染为代码块（只是无语言类）。

### Added

- **mdrender 单元测试**：新增 `tests/mdrender.test.mjs`，用 Node 内置 `node --test`（零新依赖）覆盖围栏属性容忍、媒体标签三种写法与非法 src 回落；CI 新增 `js-test` job 自动运行。
- **Python 测试纳入 CI**：新增 `pytest` job，在 Python 3.12 + AstrBot 4.29.3 环境下自动运行 `tests/` 下 222 项用例——此前这批用例从未被任何 CI 自动执行过，回归只能靠本地手跑。`pytest.ini` 的 `pythonpath = ..` 让独立 checkout 布局下的 `import astrbot_plugin_watchdoc` 可用，无需额外改造测试代码。

## [0.2.3] - 2026-10-30

### Fixed

- **Markdown 源预览渲染两类官方 `.md` 源构造失败**：① 围栏语言后带附加属性时整段退化成纯文本——部分官方文档站（如 Mintlify 产出的 ` ```python theme={null} `）会在语言标识后追加 `theme={null}` 等属性，原 `FENCE_RE` 因多余 token 匹配失败、代码块被当普通段落转义。现仅取首个空白前片段作语言、忽略其后附加属性。② 内联 `<video>` / `<audio>` 媒体标签被安全模型整段转义成文字——新增独立媒体标签渲染：仅当 `src` 命中 http(s) 白名单时输出 `<video controls src="…">` / `<audio controls src="…">`（丢弃 `autoplay` / `loop` 等），`javascript:` 等非法 src 回落到转义文本，远程 Markdown 不可信的信任模型不变。MiniMax 等官方 `.md` 源现可正常预览代码块与试听音频。

## [0.2.2] - 2026-10-25

### Added

- **Markdown 源「技术文档」渲染视图**：配置页抓取 `.md` 地址后，预览区默认以排版好的技术文档样式渲染——标题层级、有序 / 无序列表（含嵌套）、围栏代码块（带语言标注）、GFM 表格（含对齐）、引用、分割线，以及行内代码 / 粗体 / 斜体 / 删除线 / 链接 / 图片 / 自动链接——不再只是带 `#`、`*` 符号的原文。预览右上角新增「渲染 / 原文」切换开关：「原文」视图展示归一化前将被监控的文本，与后端快照一致；两份视图都从已抓到的原文本地生成，切换不重新请求。渲染在 Page 本地完成：新增无第三方依赖的渲染模块 `pages/designer/mdrender.js`，原文一律转义、链接与图片地址走白名单（http(s) / mailto / 站内相对地址 / 锚点 / base64 图片，挡住 `javascript:` 等可执行 scheme），远程 Markdown 按不可信来源处理；后端预览接口对 `.md` 源新增返回 `markdown` 原文字段（既有 `html` 转义兜底字段保留）。预览区内点击链接不再跳转（避免沙箱 iframe 被导航），地址可在「原文」视图中核对。

## [0.2.1] - 2026-10-21

### Added

- **Markdown 源支持**：监控地址以 `.md` 结尾时，抓到的已是 Markdown 原文，插件整篇监控、不再经 MarkItDown 转换（避免把 `# 标题` 等当 HTML 误转、丢失原始结构）；配置面板自动识别并提示「整篇监控，无需选取区域」，保存时放行此类文档的空选择器。
- **官方 `.md` 源静默探测**：在配置页输入网址抓取后，后端对非 Markdown 地址静默请求 `<url>.md`，命中官方 Markdown 源则在配置页右上角状态栏（`#status`）以琥珀色提示「检测到官方 Markdown 源，建议改成它以获得更稳定的监控」。源站 HTML 结构不稳定时，改用官方 Markdown 源可显著提升监控稳定性。
- **Markdown 标题适配**：Markdown 源文档名取自首个 frontmatter `title:` 或首个 ATX 标题（`# 标题`），都没有时退化为 URL 末段，使文档列表与通知可读。

## [0.2.0] - 2026-10-20

### Added

- **总结时可选召回 LivingMemory 长期记忆**：新增配置 `livingmemory_top_k`（默认 0，0=关闭；大于 0 时取最近 N 条记忆，N 即该值）。Watchdoc 在总结文档变更时调用 LivingMemory 的长期记忆作为上下文，受其作用域与白名单配置约束。新增薄桥接模块 `src/livingmemory_bridge.py`：经 AstrBot 公共 API（`Context.get_registered_star`）按插件目录名 `astrbot_plugin_livingmemory` 拿到 LivingMemory 实例、取其 `initializer.memory_engine` 检索；仅惰性 import 其 `core.utils.get_persona_id`（人格解析）以保持解耦，作用域 / 白名单 / 身份归并逻辑按 LivingMemory `core/memory_scope.py` 的语义复刻在桥接模块内（行为一致为目标）。模式无关逻辑：对话历史关（`history_rounds=0`）时仅当 LivingMemory 作用域为 global 才启用记忆、否则告警并禁用本组；对话历史开时按 LivingMemory 实际作用域配置与推送会话检索。白名单（`access_control.whitelist_enabled`）开启时，历史关要求本组全部推送会话均在白名单内、历史开仅对白名单内会话检索。人格：Watchdoc 关闭会话人格（`use_session_persona`）时不按人格过滤；开启且 LivingMemory 开启按人格过滤（`use_persona_filtering`）时取人格 ID 过滤。global 模式在每次检测周期内按 (查询, 作用域, 人格) 缓存检索结果，避免同目标多会话重复召回。需已安装并启用 LivingMemory 插件。

### Fixed

- **插件名匹配致命错误（P0）**：`_get_engine` 原按显示名 `LivingMemory` 匹配插件，与 `get_registered_star` 的 `star.name`（= `metadata.yaml` 的 `name` = `astrbot_plugin_livingmemory`）不符，导致功能 100% 静默失效。改为按 `astrbot_plugin_livingmemory` 精确匹配，并加 `display_name` 兜底与「未找到 LivingMemory」调试日志；补 `initializer` 缺失兜底。
- **异常隔离（P1）**：`_check_one` 两处 `recall_into_history` 调用现包 try/except，单会话记忆召回失败不再拖垮整轮检测与变更推送；新增回归测试 `test_lm_recall_failure_does_not_block_notify` 锁定。
- **人格解析 fail closed（P1）**：要求按人格过滤却解析不到人格 ID 时跳过本次召回，而非以 `persona_id=None` 调用 `search_memories`（会被 LivingMemory 解释为「不过滤人格」、把其他人格的记忆混进来）。
- **作用域 / 白名单复刻对齐（P2）**：`resolve_memory_scope` / `is_event_memory_allowed` / 身份归并 `_resolve_event_identity` 复刻 LivingMemory 真实语义——补齐 `identity_aliases` 归并、`identity` 候选集、群聊按群 ID 命中白名单、`isolated_sessions` 单向一致比对；`_format_results` 兼容 dict 与对象两种返回形态；模块文档与实现对齐（确实惰性 import 了 `core.utils`）。
- **补测试（P1-1）**：新增 `tests/test_livingmemory_bridge.py`，覆盖插件名匹配、作用域 / 白名单 / 身份三套闸门、`_format_results` 双形态、人格 fail closed 与正常召回路径。

### Fixed（第二轮小修）
- **`_as_dict` 对非 dict 配置对象恒返 `{}`**：原 `callable(getter)` 判定恒为 False（`__dict__` 是 dict 非 callable），导致上游一旦把 `get()` 返回值从 dict 换成对象就静默变成空配置。改为取 `__dict__` 并校验 `isinstance(d, dict)`。
- **白名单闸门空 `group_umos` 误放行**：`group_umos` 为空时 `all([])` 为 True 会绕过白名单放行。新增 `if not group_umos: return ""` 直接跳过召回，并补回归测试 `test_recall_empty_group_umos_skips`。
- **测试文件 Ruff 清理**：修掉新测试里的 `RUF059`（未使用的拆包变量）与 `C408`（`dict()` 调用改字面量）。

## [0.1.13] - 2026-10-18

### Changed

- **背景图接口支持条件请求（ETag 304）**：`GET /astrbot_plugin_watchdoc/page-background` 现按**图片字节与显示参数（opacity / blur）共同**计算 ETag（SHA-256 前 16 位 hex、引号包裹的强验证器），并附加 `Cache-Control: private, no-cache`。浏览器再次进入配置页时自动携带 `If-None-Match`，响应表示未变则服务端返回 304（无 body），已下载的 base64 Data URL 由浏览器 HTTP 缓存透明交给 XHR——大背景图不再每次进入页面全量重传，而 iframe 沙箱禁用 Web Storage/Cache API 的老问题不动一行前端代码即被绕开。更换背景图或调整透明度/模糊度后 ETag 随之变化，不会把旧参数通过 304 继续发给前端。未配置背景图或文件读取失败时不附加缓存头（空响应体积极小，无缓存意义）。纯函数 `_build_page_background_response` 同步改为返回 `(响应 dict, ETag 或 None)` 二元组。

## [0.1.12] - 2026-10-16

### Added

- **配置页背景图**：照搬 TTS Enhancer 的方案，给 Watchdoc 配置页加可配置背景图，未抓取文档时界面不再空荡。`_conf_schema.json` 新增三项（`page_background` 类型为 `file`、dashboard 自带上传控件；`page_background_opacity` 0~1 滑杆、默认 0.2；`page_background_blur` 0~30 滑杆）。后端新增 `GET /astrbot_plugin_watchdoc/page-background`（纯函数 `_build_page_background_response` 读图并以 base64 Data URL 内联返回，路径锁定在插件数据目录内防穿越）；前端 `pages/designer` 加全屏 `#page-bg` 层（`#page-bg-img` 默认透明、0.6s 淡入），`body` 与文档预览区（`.preview-host`）透明以透出背景图；顶栏、底栏、右栏容器与选择器命中内容区为半透明（不磨砂），表单卡片与网址输入框为毛玻璃（半透明底色 + 模糊）；`app.js` 新增 `applyPageBackground()` 并在初始化时调用。未配置背景图时返回空 `data_url`，前端不渲染背景、保持默认主题底色。

## [0.1.11] - 2026-10-16

### Fixed

- **推送开头罗列监控项全部链接（P2）**：`_notify` 原遍历 `target["documents"]`（整组链接）拼到推送文本开头，导致一个监控项下十几篇文档只变了 1-2 篇，推送开头也被塞一堆无关 URL，既喧宾夺主又掩盖真正变化的文档。`_notify` 现改为只遍历 `change["docs"]`（本次真正变化的文档）、去重后列出变化 URL；`_check_one` 在 `change["docs"]` 为空时早已提前返回、不会走到推送环节，故此处必有变化文档。新增回归测试 `test_notify_lists_only_changed_doc_urls` 锁定该行为（多文档监控项仅部分变化时，推送文本只含变化 URL、不含未变化 URL）。

### Changed

- **定时检查任务描述更明确**：插件自动注册的 cron 任务描述由「由插件托管，改动将在重载后按配置重置」改为「由插件托管，请勿手动修改。若被改动将在插件重载后按配置重置」，明确提示用户不要手动改这个托管任务。

## [0.1.10] - 2026-10-16

### Fixed

- **前 64 字符相同的 URL 循环误报「有变化」**：`safe_name` 原按 `[:64]` 从头截断，同站点 URL 差异几乎都在路径末尾，导致多页被切成同一快照文件名、共用一个基线槽位——每轮检测按顺序逐篇抓比写，A 页内容覆盖 B 页基线、下轮又被覆盖回去，表现成「两页内容整体对调」且每次都判变化、每 6 小时白烧一次 AI 总结 token，diff 还会错位挂在另一页名下。`safe_name` 改为**从末尾截断**（保留最具区分度的路径后缀），并新增 `build_doc_slug_map`：同一监控项内按整组 URL 统一去重，撞名时给每个追加 `_` + URL 短哈希，仍冲突（理论不可能）则抛 `ValueError` 而非静默覆盖；`_check_one` 与 `drop_snapshots` 共用同一映射，避免清理裁错文件。旧基线文件因文件名变更会静默重建一次（缺失基线不报变化、不烧 token），开发阶段可接受。
- **`/watchdoc reset` 指令静默失效（P2）**：`reset` 仍在平铺目录找 `safe_name(token).md`，而文档基线实际落在 `snapshot_dir / safe_name(tid) / {slug}.md`——不仅路径差一层目录，传入的 `args[2]`（URL）还被当成 `tid` 用了，于是 `/watchdoc reset <url>` 恒返回「未找到基线快照」、等于坏指令。改为 `reset` 同时接受**监控项 id**（重置该项下全部文档基线）与**文档 URL**（只重置那一篇）：URL 场景用 `build_doc_slug_map` 正确解析 slug，删的是 `target` 子目录里对应那篇；id 场景删掉整个 `target` 子目录。未知 URL 明确报「未找到」，不再走旧平铺路径永远 miss（与 P0-1「链路断死还不报错」同类毛病）。
- **`build_doc_slug_map` 报错信息难看（P3）**：撞名去重残余冲突时 `raise ValueError` 的 `", ".join(result)` 把 **完整 URL（dict 的 key）** 拼成一长串，既难看也没用；改为 `join(result.values())`（拼 slug），直接暴露冲突的快照名。
- **注释版本号写反（P3）**：`build_doc_slug_map` 与撞名回归测试的注释写成「见 v0.1.9 此修复」，但该修复属 v0.1.10；统一更正为 v0.1.10。

## [0.1.9] - 2026-10-15

### Added

- **总结时参考推送会话的对话历史**：新增配置 `history_rounds`（int，默认 `0`）。`0`=关闭（按人格分组共用一份总结）；`-1`=不限制轮数（取全部对话）；`>0`=取最近 N 轮（每轮约含一条用户与一条助手消息，即取最近 2N 条消息）。开启（非 0）后，总结会把该推送会话的对话历史（转成「用户 / 助手」文本）附在 user 轮**末尾**，让模型理解上下文、产出更贴合的总结；历史放在 prompt 末尾是为让稳定的文档 diff + 任务指令前缀多命中提示缓存（跨会话共享）。
- **逐会话单独总结**：开启历史参考（非 0）后，历史是会话私有的、无法跨会话共享，因此即使人格相同的会话也不再共用一份总结，而是逐会话生成——代价是 Token 消耗可能翻倍（配置项 hint 已注明）。关闭（`0`）时行为不变：仍按人格分组、相同人格共用一份。

## [0.1.8] - 2026-10-14

### Added

- **自动抓取文档标题并在列表展示**：预览接口（`_api_preview`）回传页面标题，`extract_title` 按 `<title>` → `og:title` → 首 `<h1>` 回退；文档保存时把标题存入 `documents[].name`。「已添加文档」列表第一行显示标题（无标题时退化短网址）+ 选择器，第二行显示完整 URL（悬浮显示全称），长链接用 `direction:rtl` 在开头补省略号、保留末尾更具区分度。
- **删除监控项提示区分保存**：右上角 `#status` 复用同一元素，删除成功显示「已删除监控项「X」」、保存成功显示「配置已保存」，靠文案而非新增组件区分（KISS）。

### Fixed

- **文档标题保存后丢失**：保存监控项时文档被映射成 `{url, selector}` 漏带 `name`，导致自动抓到的标题落盘时丢失、列表退化成网址（含新加文档）。改为保留 `name`；载入监控项时异步补抓缺标题文档的页面标题回填（历史 / 旧版单文档迁移项无 `name` 也能显示可读标题），回填后静默保存落盘。
- **缺标题文档每次载入白抓白写**：`backfillDocTitles` 之前无论是否真补到标题都会重写全盘并静默保存，导致抓不回标题的站（需 JS 渲染 / 抓取失败）每次打开该项都重发 preview 请求再写一次盘、`name` 始终为空、下轮继续。改为只在至少一个标题回填成功（`changed`）时才同步 `targets` 并保存。
- **静默回填却弹报错**：后台补标题走 `persist({silent:true})`，此前 `silent` 只挡了成功文案，`renderList()` 仍整表重建、失败仍弹「保存失败：…」，用户没点任何按钮却看到报错。改为 `silent` 时跳过整表重建与任何状态提示。
- **`extract_title` 取标题方式不一致**：`<title>` 用 `.string`、`<h1>` 用 `get_text`，极端 RCDATA 写法会返回字面标签。统一为 `get_text(" ", strip=True)`（前端以 `textContent` 渲染，无注入风险，仅显示层面一致）。
- **前端三文件缺末尾换行**：`pages/designer/{app.js,style.css,index.html}` 末尾未按 `.editorconfig` 的 `insert_final_newline` 补换行（上轮承诺顺手带，本次落实）。
- **旧版单 `url` 退化分支漏 `name`**：`fillForm` 兼容旧版单文档时退化成 `{url, selector}`，与同处已带 `name` 的写法不一致；补 `name: ""`（实际由回填兜住，无功能影响）。

### Chore

- **行宽与版本一致性机制化（P1 / P3-2）**：新增 `ruff.toml` 钉死 `line-length = 88`，避免编辑器按显示宽度自行折行产生无意义 diff；新增 `.github/workflows/ci.yml`，在 `push(main)` 与 PR 上跑 `ruff format --check` + `ruff check` + `scripts/check_version.py`，卡住 README 徽标 / `metadata.yaml` / `CHANGELOG` 三处版本号不一致（连续两次发版漏改 README 徽标，改为靠 CI 而非记性）。README 版本徽标补到 `v0.1.8`。

## [0.1.7] - 2026-10-13

### Fixed

- **删除监控项时保存失败**：列表里残留的旧版单 `url` 监控项没有 `documents` 字段，`normalize_targets` 不会补，导致「删除监控项」整体保存被后端以「每个监控项都必须含 documents 数组」拒收、连删除都存不下来。改为在面板保存时机把 `url` 一次性收成 `documents` 结构（与「由面板保存时转成 documents 结构」的迁移约定一致），只发生在保存边界、不碰存储层；新格式项原样透传；既无 `documents` 也无 `url` 的残缺项（正常流程造不出）保持原样——但仅当它在本次保存中被删除、不进载荷时才避开后端校验；若只是被某次「保存全部」顺带带上，后端仍会因缺 `documents` 拒绝（400）。

## [0.1.6] - 2026-10-12

### Added

- **文档监控组（多文档）**：一个监控项可配置多个「文档 + 选择器」，新建 / 编辑界面用「+ 新增文档」追加（清空草稿再抓一篇）。一次检测逐文档比对独立基线（快照归入 `snapshots/{id}/` 分组目录），仅真正变化的文档进入总结；同组同时变化的文档会被合并成一份总结（agent 模式的原文查阅工具新增 `doc` 参数，按 `#1` 序号或地址子串指定查阅哪篇）。文档集为监控项级属性，同一监控项的所有推送会话共享同一组文档；同一会话若属于多个监控项（文档集不同）则各自独立检测、各自出总结。旧版单 `url` 监控项不在存储层自动包裹，由面板打开 / 保存时转成 `documents` 结构（检测路径保留一次性兜底；旧基线文件 `snapshots/{id}.md` 在首次检测时搬迁进分组目录）。
- **Agent 原文查阅工具的 `doc` 参数按文档数智能省略**：单文档监控项可省略 `doc`（默认取唯一一篇），多文档监控项必须指定（省略则提示可用文档列表 `#1`/`#2` 让你选）；`doc` 从两个工具的 `required` 移除，避免单文档场景被强制填写。
- **监控项编辑交互重做**：选中监控项即展开表单、但不再自动抓取；点「已添加文档」里某行才进入该文档编辑并抓取预览；去掉每篇文档的「编辑」按钮（整行即入口），且选中项不再默认高亮第一篇。
- **「已添加文档」管理**：列表下方「+ 新增文档」按钮追加一篇；移除单篇弹确认框（与监控项删除同款模态）并带收缩动画；删掉唯一文档时「保存监控项」按钮一并变灰。
- **保存引导更明确**：未选区域时「保存文档」置灰；每篇文档必须选一个选择器（否则拦截并提示「每篇文档都必须选择一个选择器」）；「已添加文档」为空时「保存监控项」置灰。
- **地址显示保留域名**：文档地址只剥 `https://` 协议头、保留域名（短网址也看得出源站），长网址仍由前端省略号截断、保留路径末尾。
- **右上角状态通知配提醒色**：失败 = 红、校验警告 = 琥珀、成功 = 绿，中性提示保持灰；保存文档提示精简为「文档已保存」，保存成功统一为「配置已保存」（去掉无意义的条数）。
- **监控项重名检测**：保存时非空名称与已有监控项重名则拦截并提示「名称已存在，请换一个」。
- **视觉细节**：「已添加文档」标题与表单字段标签同款字体（12px / 500）；「+ 新增文档」按钮上方间距与文档项间距一致。
- **推送会话下拉置顶共享会话**：下拉里的「被其它监控项使用的推送会话」排到最前（组内保持原顺序），从一长串会话里更快挑到复用率高的；当前正在编辑项自身的会话不计入「其它」，避免已选中的重复置顶。

## [0.1.5] - 2026-10-10

### Added

- **候选生成上溯祖先稳定钩子**：点选元素后，除自身 `id`/`class`/`tagName` 与叶子 `nth-child` 路径外，额外向上遍历带 `id`/`class` 的祖先，生成「稳定钩子」候选（如 `.vp-doc`/`#VPContent`）与「钩子 + 锚定子路径」组合（如 `.vp-doc > …`）。在 VitePress 等文档站可直接选内容容器，而非脆弱的叶子层级 `nth-child` 链；无钩子的裸 `div`/`section` 写不出稳定选择器，自动跳过。
- **候选列表限长折叠**：候选超过 5 条时折叠，以「展开更多（N）」按钮揭示其余，展开/收起复用 `animateList` 平滑过渡，避免列表刷屏、硬跳。
- **候选评级新增「锚定」中间档**：选择器以稳定容器（id/class 钩子）开头、叶子仍用 `nth-child` 时（如 `.vp-doc div:nth-child(2) > p`）标「锚定」——锚在稳定容器上、比纯位置链 `div > div:nth-child(3) > span` 更稳，但仍会随容器内部结构变动失效，介于「精确」与「易失效」之间。

### Fixed

- **祖先文本占比虚增导致壳层漏拦截**：祖先文本占比原用 `textContent` 统计，会把内联 `<style>`/`<script>` 也算进去、虚增整页文本量，使应用壳层（`#app`/`.Layout`，内部仅含真实内容 + 侧栏）占比算不到 0.9 阈值而漏过拦截；改为 `visibleTextLen`（TreeWalker 跳过 `script`/`style`/`template`/`noscript` 的可见文本长度）后，壳层正确识别并跳过，内容级容器（`.VPDoc`/`#VPContent`）稳定浮现。
- **祖先上溯循环改用 `break` 终止**：`containsSiteChrome` 与 `visibleTextLen(anc) >= 90%` 都随祖先上溯单调（越往上越成立），原 `continue` 只是把已成立的跳过重扫十几遍子树；改 `break` 行为不变、help.aliyun 几万节点页点一下省几百 ms。
- **hash 类误判修正**：`/[0-9a-f]{6,}/` 把 `.facade`/`.decade`/`accede` 这类纯字母（全为 hex 字符）类名当构建 hash 跳过；改为要求至少含一个数字，稳定钩子不再漏。
- **`animateList` 重入**：「展开更多 / 收起」是同一按钮，连点会真触发双 `requestAnimationFrame` 重入、高度错乱；存下 rAF 句柄，`cancelAnimationFrame` 取消上一次未播完的动画。

## [0.1.4] - 2026-10-09

### Added

- **右侧列表伸缩动画**：候选选择器 / 推送会话 / 已配置三个列表在内容增减时平滑伸缩，不再硬跳；复用通用 `animateList` 助手，仅面板已展开时接管高度，未展开时交给面板自身的展开动画。

### Fixed

- **命中内容表头视觉居中**：CJK 字形落在基线、行盒下方留整段 descent + 1px 下边框，原对称 padding 压不住偏置，看起来上窄下宽；改为标题行高收敛到 1.2、上方比下方多 1px 的不对称 padding（3/2），并清零表头内元信息误用的 `.small` 10px 下边距（它会在 flex 表头里把容器往下撑、标题下方留一大截空白）。
- **命中内容底栏拖拽跳变**：拖拽条在表头顶部，原用 `matchText 底缘 − 指针 Y` 绝对算高度，把表头 + 拖拽条约 25px 算进 `matchText`，一抓起就跳高、拖拽条脱离光标、观感像以底部为基准；改为以按下时刻的高度为基准、按指针纵向增量调高，跳变消失。
- **换链接再抓取时候选未清空**：换页再抓，上一轮点选区留下的候选仍挂在列表、空提示被永久隐藏；现每次抓取先以动画收起候选列表、复位空提示、提示语回初始，避免候选面板开着时列表硬跳空掉（与本轮列表伸缩动画同一套 `animateList`）。
- **候选误含无文本元素**：点到图标 / 图片 / 装饰容器时其选择器命中内容为空，仍会作为候选；现过滤掉全文为空的元素，避免填进去监控空内容。

## [0.1.3] - 2026-10-09

### Added

- **配置页面板展开动画**：抓取后「选择器候选」「新建/编辑监控项」面板带展开动画出现，并把「已配置」列表平滑挤到下方（复用 `grid-template-rows` 行高过渡，纯 CSS）。
- **命中内容底栏默认隐藏、有命中才弹出**：选择器命中内容后从底部淡入，可拖拽顶栏调整高度（56–600px）。
- **删除确认模态框**：删除监控项前弹出自建模态框确认，避免误删；面板 iframe 沙箱无 `allow-modals`，原生 `confirm()` 会被静默拦截，故用页面内实现。
- **抓取渲染淡入**：渲染完成后等外部样式表与字体就绪再整体淡入，消除同步重绘与未套样式首帧的闪动。

### Fixed

- **候选选择器误把内部高亮类当候选**：在已高亮区域点选时，不再把 `.watchdoc-match`（预览命中标记）塞进候选。
- **命中内容底栏拖拽失效**：修正包裹层破坏 flex 上下文导致拖拽把手高度为 0、无法抓取的问题。
- **命中内容标题栏与正文区分度低**：标题栏加底色与底部分隔线。
- **慢页面抓取仍闪一下**：等待选择器原用 `rel="stylesheet"` 精确匹配，漏掉 VitePress 等写成 `rel="preload stylesheet"` 的主样式表；改为 `rel~="stylesheet"`，主样式表就绪后才淡入。
- **无障碍动画未全覆盖**：`prefers-reduced-motion` 原只停 `.loading`/`.spinner`，本轮回弹/展开/淡入等新动画漏覆盖；改为 `* , *::before, *::after` 通用规则一次管住全部过渡与动画。
- **保存提示重复写入**：原保存路径 `persist()` 写入「已保存」后被 `resetPage()` 清掉、handler 又重设一次；改为先 `resetPage()` 再 `persist()`，提示只写一次（删除路径仍复用 `persist()` 内的提示）。

## [0.1.2] - 2026-10-08

### Added

- **插件图标**：仓库根目录新增 `logo.png`，AstrBot 会在插件加载时自动识别并展示，无需额外配置。

### Changed

- **配置页分区加载**：右栏「已配置」改为独立加载项，不再阻塞整体框架——框架先淡入，列表独自加载完成后再展开。
  - 加载态放在「已配置」标题旁，是一个 13px 的局部 spinner；展开走 `grid-template-rows` 高度过渡，纯 CSS，不依赖测高。
  - 列表在 0 条时显示「暂无监控项」，不再是一片空白。
- **抓取过程有加载态**：预览区盖一层 spinner 与「正在抓取…」，期间禁用「抓取」和「选取区域」。抓取是真实网络请求（后端超时上限 30 秒），原先只有顶栏一行状态字，整页 HTML 会在毫无提示的情况下一次性替换进来。

### Fixed

- **预览区元素不再溢出预览框**：抓取的页面会连带加载它自己的样式表，其中页面级的 `position: fixed`（导航栏、侧栏等）在 Shadow DOM 里按视口定位，且不被祖先 `overflow` 裁剪，会盖到配置页自己的界面上。改为给 Shadow host 加 `contain: layout`，使其成为 fixed 后代的包含块，把它们收进预览区。
- **列表加载失败会自己说失败**：监控项接口取不到时，列表此前仍画成「暂无监控项」，等于和顶栏的「监控项加载失败」说的是两回事。现在列表改为显示红字的「加载失败，请刷新页面重试」。
- **初始化挂住时不再整页白屏**：页面框架要等父窗口的就绪信号才显示，该信号若迟迟不来（既不成功也不失败），此前会一直停在空白状态。现在 5 秒后兜底显示框架，并在顶栏提示「初始化超时：插件接口没有响应，请刷新页面重试」。

## [0.1.1] - 2026-10-08

### Fixed

- **抓取加响应体上限**（20 MB）：`fetch_html` 原先把整个响应读进内存，一个失控的
  故障页会连带拖死整轮串行检查。改为先校验 `Content-Length`、再按块流式读取并累计
  校验，两处都能卡住上限；超限抛 `PageTooLargeError`，由 `_check_all` 按单个监控项
  失败记录日志，不影响其余项。
- **归一化移出事件循环**：`_normalize` 跑的是用户填的 `ignore_patterns` 正则，长文本上
  灾难性回溯会卡死事件循环。上一行的 Markdown 转换已经在线程里，这行漏了，补上。
- **删除监控项时清掉基线快照**：从配置页移除监控项后 `snapshots/<id>.md` 曾残留，
  同 ID 的新监控项会拿旧快照当基线，第一次检查就误报变更。变更存档是有意保留的
  记录，不在清理范围内。

### Changed

- **探测兜底扫描改为线性**：原先对每个 `div` 都取一次全文，嵌套结构被反复遍历。
  父节点文本必然包含子节点，因此文本量最大的一定在最外层，改为只称顶层 div。
  推荐结果不变，仅消除大页面上的平方级开销。

## [0.1.0] - 2026-10-07

首个版本。

### Added

- **定时文档监控**：按 cron 周期抓取目标页面，按 CSS 选择器裁剪正文后转 Markdown，归一化并与上次快照比对哈希；无变化时直接返回，不走 LLM。
  - 首次检查只建立基线快照，不调用模型、不推送。
  - 命中变更时生成 unified diff，行号基于 `splitlines()`，与查阅工具的取行方式一致。
- **配置页（Page）可视化配置**：输入地址抓取后在 Shadow DOM 里渲染净化后的页面，点选正文块即得到选择器候选；候选按「语义化稳定性优先、其次文本量」排序，构建产物型类名标注为「易失效」。
  - 监控项字段：名称、选择器、推送会话（可多选或手填 UMO）、启用开关、自定义任务指令。
  - 地址在右栏只读，由顶部抓取或点选已有项决定；抓取成功前不显示表单，避免填了才发现抓不到。
- **AI 总结与推送**：按推送会话的人格分组生成总结，人格相同的会话共用一份；人格不同时各生成一份并分别推送。
  - 任务指令可在监控项上单独配置，留空回落到内置默认指令（「变化 / 对调用方的影响 / 需做的调整」）。
  - 有人格时 system prompt 只放人格小节，与主 Agent 的注入结果逐字一致以命中提示缓存；任务约束一律放 user 轮。
  - 推送成功后把正文按 user / assistant 成对追加进会话历史，从未说过话的会话会先建对话。
- **Agent 循环模式**（`agent_mode`，默认关闭）：改用 `tool_loop_agent` 做总结，模型可自行调用人格允许的工具，并用 `watchdoc_read_document` / `watchdoc_search_document` 按行区间或关键词查阅变更前后原文。
  - 工具返回带行号并受字符预算约束；工具只在 agent 循环内可见，不注册进全局工具集。
  - 模型来源统一为默认对话模型（可由 `summary_provider` 指定）；`agent_max_steps` 默认 16，以启用 AstrBot 在步数预算 80% / 90% / 95% 处的收尾提醒。
  - agent 失败时退化为单次调用，保证变更仍有一份总结。
- **托管定时任务**：`initialize()`（插件加载与重载均触发）与保存监控项后同步 `watchdoc:check`——有监控项则创建，清空则撤掉；重新注册时继承既有任务的启用状态。
- **存储分层**：监控项走插件 KV 存储；基线快照与变更存档落 `data/plugin_data/astrbot_plugin_watchdoc/`，每个监控项存档上限 50 份。
- **指令**：`/watchdoc`（立即检查）、`/watchdoc list`、`/watchdoc reset <id>`、`/watchdoc probe <url>`。
- **归一化与忽略规则**：默认只压缩空白，刻意不做日期替换；`ignore_patterns` 可配置全局正则，监控项也可覆盖。
- 文档：`README.md` 与 `CHANGELOG.md`；85 条离线单元测试。
