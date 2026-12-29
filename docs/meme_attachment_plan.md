# Watchdoc 总结后发送表情包 — 设计文档

> **2026-12-24 更新**：MemeBridge 已改为调用 `anka/meme_manager:meme-send` 插件服务（需要 AstrBot ≥4.30.4、meme_manager ≥5.6.0），不再构造合成事件或访问私有方法；以下为初版私接方案的历史设计记录。

- 状态：**已废弃（历史设计记录）**，当前实现见顶部更新说明
- 日期：2026-11-12（v2：吸收评审修订，行号按当前工作树核实）
- 目标插件：`astrbot_plugin_watchdoc`（v1.0.0）
- 协作插件：`astrbot_plugin_meme_manager`（已克隆至 `data/plugins/astrbot_plugin_meme_manager`，commit `709a3ef`）
- 行号基准：本文件所有 `file:line` 均按**当前工作树**核实；meme_manager 以 commit `709a3ef` 为准，Watchdog 以 `main.py` 当前 HEAD 为准。

---

## 1. 背景与目标

Watchdog 周期性监控文档，发现变更后用 LLM 生成总结并推送到配置的会话（`_notify`）。
本功能希望：在推送总结之后，**按 meme_manager 自身的配置**自动发送一张表情包，让推送更有"人味"。

设计约束（来自用户决议）：

1. **"meme_manager 怎么配置的就怎么来"** —— 复用 meme_manager 自己的选图算法、粒度
   （语义 / 分类）与选图器（辅助模型 / 决策服务），而不是 Watchdog 自己另写一套。
2. **"不要用随机选图"** —— Watchdog 不能在顶层引入随机：具体选哪张图必须来自
   meme_manager 的选图器决策。
3. **分类模式（非语义）下的"分类内具体图片"：照搬 meme_manager 原生 `random.choice`**
   （用户拍板）。理由：顶层分类已由选图器智能选出，分类内随机是 meme_manager
   官方行为；忠实复刻即可。
4. **未配置选图器时 abstain（不发）** —— 若 meme_manager 既没开辅助模型、也没配决策服务，
   则 Watchdog 不发送任何表情包（"那还不如不做"），绝不随机兜底。
5. **遵循 meme_manager 的发送概率门控** —— 复用 `_meme_send_allowed`，概率未命中时不发
   （D6）。
6. **失败静默** —— 任何环节异常只 `logger.warning`，不阻断总结推送、不影响历史追加。

> 命名说明：方法 / 配置键统称 `send_meme`（而非 `attach_meme`）。它实际是**独立发送一条消息**，
> 不是把图片拼进总结同一个 `MessageChain`；旧名会误导后来人以为能合并进同一条链（评审建议）。

---

## 2. 已核实的关键事实（实现依据）

以下结论均来自对源码的实地核查，非推测。

### 2.1 选图核心是可复用的纯函数
`backend/selection.py::select_candidates`（L278）签名：

```python
async def select_candidates(
    task: SelectionTask,
    *,
    backend: str,                 # "chat" 或 "decision"
    generate: Callable[[str], Awaitable[Any]],   # chat 后端用的生成回调
    decision_client: DecisionClient | None,
) -> SelectionResult
```

- `SelectionTask(kind, reply, candidates, reference="", quantity_prompt="")`
  - `kind` ∈ `{"category", "semantic"}`
  - `candidates`：分类模式为 `[{"id": 分类名, "description": 描述}]`；
    语义模式为 `[{"id": 候选id, "caption": ..., "tags": [...]}]`
- 返回 `SelectionResult(status, selected_ids, ...)`；`status` ∈
  `selected` / `abstained` / `failed`。`selected_ids` 为选中 id 列表。
- **关键**：该函数只做"在已知候选里挑"，不负责最终图片文件落点：
  - 分类模式返回的是**分类名**（如 `"happy"`）
  - 语义模式返回的是**具体候选 id**（如 `"meme:xxxx"`）

### 2.2 资源包解析（轻量、纯文件系统）
- `main.py::_resolve_runtime_pack_context(event=None)`（L826）返回
  `{"pack_id", "pack_ids", "pack_dirs": {pid: Path}, "memes_dir", "category_mapping": {分类: 描述}, ...}`。
  它读 `event.session_id` 与 `event.persona_id` 来解析会话 / 人格专属包（见 §2.7）。
- `backend/packs/resolver.py::load_pack_category_mapping(pack_id)`（L220）、
  `resolve_pack_ids`（L64）均为轻量纯 FS 逻辑，可安全复用。

### 2.3 选图器（picker）
- `main.py::__init__`：`self.decision_client = DecisionClient(...)`（L195）；
  `self.emotion_llm_enabled = ...("generation","emotion","llm","enabled")`；
  `self.selection_backend = str(self._read_path(("generation","emotion","llm","backend"), "chat"))`（L257）。
- `mixins/event_handlers.py::_emotion_llm_generate(event, prompt)`（**L657**，非 main.py）——
  ⚠️ 旧文档误写为 `main.py:657`，实际在 `event_handlers.py`。它经
  `_resolve_emotion_llm_provider_id(event)`（event_handlers.py:1874）解析 provider，
  再 `await self.context.llm_generate(chat_provider_id=..., prompt=..., model=...)`。
  **注意**：合成事件若无 `provider_request` / `selected_model` extra，只有在
  `emotion_llm_provider_id` 已**显式配置**时才能解析出 provider（否则回退为空 → 生成失败）。
  这就是 chat 后端要喂给 `select_candidates` 的 `generate` 回调本体。
- `main.py::_resolve_embedding_provider(pack_id="")`（L529）：语义模式 embedding 提供方解析。
- `_resolve_emotion_llm_model(event)`（event_handlers.py:630）负责模型回退。

### 2.4 最终图片落点
- **分类模式**：`mixins/event_handlers.py::_get_category_meme_files(event, emotion)`（**L858**）——
  ⚠️ 旧文档误写 L784，实际 L858。收集该分类下全部图片 `Path`；
  `_build_selected_meme_images`（**L901**，⚠️ 旧写 L827，实际 L901）对分类模式执行
  `random.choice(files)`（原生随机，**本方案忠实复刻**）。
- **语义模式**：`backend/semantic/query.py`：
  - `search_memes_multi_pack(pack_contexts, plugin_data_dir, query, resolve_embedding_provider, *, top_k, min_score)`（L22）
    跨包语义检索，返回候选（含 `id`、`score`）。
  - `candidate_records_multi_pack(pack_contexts, candidates)`（L229）补全 `entry_id` / `caption` / `tags`。
  - `remember_candidates(event, candidates)`（L278）把候选写入 `event` extra
    （`validate_selected_id` 依赖它）。
  - `validate_selected_id(event, value, pack_dir)`（L295）把选中候选 id 校验并解析为
    **图片 `Path`**。

### 2.5 投递组件
- AstrBot：`astrbot.core.message.components.Image.fromFileSystem(path)`
  （`components.py` L654）。Watchdog 现有 `_notify` 已用 `Plain` / `MessageChain`，
  新增 `Image` 即可。

### 2.6 数据目录取法的关键坑
- meme_manager 数据目录由 **metadata name `meme_manager`** 决定（非目录名）。
- `config.py:204` 的 `PLUGIN_DATA_DIR` 是**模块级常量**；`main.py` / mixins 通过
  `from .config import PLUGIN_DATA_DIR` 使用，**实例上没有该属性**（P0 实测）。
  桥接必须按 `StarMetadata.module.__name__` 推导真实包名后
  `importlib.import_module(f"{package}.config")` 取该常量；生产布局为
  `data.plugins.astrbot_plugin_meme_manager.config`，顶层包名仅开发态可用。
  **不要写 `mm.PLUGIN_DATA_DIR`**，也不要在桥接里自行猜测数据路径。

### 2.7 `umo` ↔ `session_id` 换算（评审新增，最大缺口）
- `umo` 形如 `platform_id:message_type:session_id`（`MessageSession.__str__`，
  `astrbot/core/platform/message_session.py:7`：`f"{platform_id}:{message_type.value}:{session_id}"`）。
- 反向解析用 `MessageSession.from_str(session_str)`（同文件 L25）：
  `platform_id, message_type, session_id = session_str.split(":", 2)`。
  **该函数无异常保护**——`umo` 不合规（冒号不足 2 个）会抛 `ValueError`。
- meme_manager 的会话 / 人格选包规则比较的是**纯 `session_id`**：
  - `_resolve_runtime_pack_context`（L826）取 `event.session_id`；
  - `resolver.resolve_pack_ids` 里 `target == session_id` 精确相等（且对群聊是群号、私聊是发送者 ID）。
- 因此 Watchdog 只有 `umo`，必须 `MessageSession.from_str(umo).session_id` 换算，并 `try/except`
  兜底（见 §8 风险）。**不要自行 `umo.split(":")`**——`session_id` 本身可能含冒号（如某些平台
  的复合 ID），复用 AstrBot 公共 API 才能正确切分（D7）。

### 2.8 发送概率门控（评审新增）
- `mixins/event_handlers.py::_meme_send_allowed(event)`（**L233**，⚠️ 旧写 L179，实际 L233）
  是 meme_manager **所有自动配图的统一门控**，内部走 `probability_hit(self.emotions_probability)`
  （`utils.py:55`）。
- 配置路径 `generation.emotion.probability`（默认 100；**0 表示完全不自动附图**）。
  meme_manager 官方 hint 明确「所有自动配图模式共用的独立发送门控」。
- `_meme_send_allowed` 会把判定结果缓存进 `event` extra `meme_manager_send_probability_hit`，
  **复用同一事件会让多个会话共用同一次 roll**（见 §3.1 第 3 步）。
- **Watchdog 不要自己调 `probability_hit`**，直接调 `mm._meme_send_allowed(synth_event)`，
  这样 meme_manager 以后调整门控逻辑时 Watchdog 自动跟随（D1 原则）。
- **工具模式**：`_meme_send_allowed` 在 `meme_tool_only` 开启时直接拒绝主动推送
  （除非事件带 `meme_manager_tool_only_fallback` extra）。Watchdoc 的合成事件不设该 extra，
  因此必须在调门控前显式检查并记录「仅通过工具发送表情」，不能把拒绝误报成概率未命中。

---

## 3. 架构：`src/meme_bridge.py`

仿照现有 `src/livingmemory_bridge.py`（LivingMemoryBridge）的模式：薄封装，对外只暴露一个方法，
内部惰性拿到协作插件实例、读其配置、调用其方法，失败静默。

```python
class MemeBridge:
    def __init__(self, context: Context) -> None:
        self._context = context

    async def _get_mm(self):
        """按 metadata name 拿到 meme_manager 的 Star 实例与入口模块名。"""
        # 注册键取 metadata name（meme_manager）；并做多重兜底
        candidates = [
            self._context.get_registered_star("meme_manager"),
            self._context.get_registered_star("astrbot_plugin_meme_manager"),
        ]
        meta = next((m for m in candidates if m is not None), None)
        if meta is None:
            meta = next(
                (
                    s
                    for s in self._context.get_all_stars()
                    if (getattr(s, "name", "") or "").casefold()
                    in {"meme_manager", "astrbot_plugin_meme_manager"}
                    or (getattr(s, "display_name", "") or "").casefold()
                    in {"mememanager", "表情包管理器"}
                ),
                None,
            )
        if meta is None:
            return None, None
        star_cls = getattr(meta, "star_cls", None)
        if star_cls is None or not getattr(meta, "activated", False):
            return None, None
        module_name = getattr(getattr(meta, "module", None), "__name__", None)
        if not module_name:
            module_name = str(getattr(type(star_cls), "__module__", "") or "")
        return star_cls, module_name

    async def send_meme(self, *, summary_text: str, umo: str) -> bool:
        """按 meme_manager 自身配置，给一条总结独立发送一张表情包。成功发送返回 True。"""
        ...
```

### 3.1 `send_meme` 流程（v2 修订）

1. `mm, mm_module_name = await self._get_mm()`；`mm is None` → `logger.debug` 跳过，返回 `False`。
2. 读配置（复用 meme_manager 内部属性，与 LivingMemoryBridge 探活方式一致）：
   - `semantic_enabled = mm._read_path(("semantic", "enabled"), False)`
   - `emotion_llm_enabled = mm.emotion_llm_enabled`
   - `selection_backend = mm.selection_backend`（"chat" / "decision"）
   - `decision_client = mm.decision_client`
3. **为每个 `umo` 新建一个 `synth_event`**（⚠️ 不可复用同一个事件实例）：
   - 原因：`_meme_send_allowed` 会把判定结果缓存进 `extra("meme_manager_send_probability_hit")`；
     复用同一事件会让多个会话共用同一次概率 roll（评审修订）。
   - `synth_event` 需具备的属性 / 方法：
     - `get_extra(key)` / `set_extra(key, value)`：默认返回 `None` / no-op；
     - `session_id`：由 `umo` 经 `MessageSession.from_str(umo).session_id` 换算（见 §2.7，需 try/except）；
       解析失败则置 `""`，降级为不传会话级选包（回退 default 包），仍照常推送；
     - `unified_msg_origin`：直接给 `umo`（`_meme_send_allowed` 里 `getattr(event, "unified_msg_origin", "")` 会取它）；
     - `persona_id = ""`（`_resolve_runtime_pack_context` 经 `_resolve_persona_id` 取它）；
     - （可选）`get_platform_name()` 返回 `""` 或平台名，视 `_resolve_runtime_pack_context` 内部需要。
4. **工具模式 + 概率门控（在选图之前）**：
   ```python
   if getattr(mm, "meme_tool_only", False):
       logger.info(
           "[watchdoc] meme_manager 已开启「仅通过工具发送表情」，主动推送被禁用，跳过"
       )
       return False
   if not mm._meme_send_allowed(synth_event):
       logger.info("[watchdoc] 未命中表情发送概率，跳过")
       return False
   ```
   工具模式必须先于概率门控判断，否则日志会把「模式拦截」误报成「概率未命中」。
   放在构造 `task` 之前，概率未命中就不调辅助模型 / 决策服务（省一次调用）。
5. **惰性导入 + 资源包解析**：`_import_mm_backend(mm_module_name)` 按
   `StarMetadata.module.__name__` 推导真实包名并导入 `config` / `backend.selection` /
   `backend.semantic.query`，返回 `(plugin_data_dir, selection, query)`；生产布局为
   `data.plugins.astrbot_plugin_meme_manager.{config,backend.*}`，顶层包名仅开发态可用。
   随后 `ctx = mm._resolve_runtime_pack_context(synth_event)` → `pack_ids` / `pack_dirs` / `category_mapping`。
6. 构造 `task` + `candidates`：
   - **语义模式**（`semantic_enabled`）：
     ```python
     pack_contexts = [{"pack_id": pid, "pack_dir": str(d)}
                      for pid, d in ctx["pack_dirs"].items()]
        raw = await search_memes_multi_pack(
            pack_contexts, plugin_data_dir, summary_text,
            mm._resolve_embedding_provider,
            top_k=getattr(mm, "semantic_top_k", 5),
            min_score=getattr(mm, "semantic_min_score", 0.25),
        )
     records = candidate_records_multi_pack(pack_contexts, raw.get("candidates", []))
     remember_candidates(synth_event, records)   # validate_selected_id 依赖
     task = SelectionTask(
         kind="semantic", reply=summary_text,
         candidates=[{"id": r["id"], "caption": r.get("caption", ""),
                      "tags": r.get("tags", [])} for r in records],
     )
     ```
     > 语义索引是否就绪由 `search_memes_multi_pack` 内部 `index_is_ready` 判定，无需 `_semantic_mode_active`
     > （后者只反映真实聊天事件的已验证状态，对合成事件恒为 `False`，**不可用于门控**）。`search_memes_multi_pack`
     > 返回空候选时自然 abstain。
   - **分类模式**（非语义）：
     ```python
     mapping = ctx["category_mapping"]
     task = SelectionTask(
         kind="category",
         reply=summary_text,
         candidates=[{"id": c, "description": d} for c, d in mapping.items()],
     )
     ```
7. 构造 picker：
   - `generate = (lambda p: mm._emotion_llm_generate(synth_event, p)) if emotion_llm_enabled else None`
   - `decision_client` 仅在 `selection_backend == "decision"` 时传入。
8. `result = await select_candidates(
       task, backend=selection_backend, generate=generate,
       decision_client=decision_client if selection_backend == "decision" else None)`
9. `if result.status != "selected" or not result.selected_ids:` → 返回 `False`（含 abstain / failed）。
10. **限量 + 落点**：
    ```python
    limited = mm._limit_meme_selection(
        result.selected_ids, synth_event
    )  # 尊重 max_memes_per_message
    for sid in limited:
        if semantic_enabled:
            path = mm.validate_selected_id(synth_event, sid, ctx)  # 已 remember_candidates
        else:
            files = mm._get_category_meme_files(synth_event, sid)
            path = random.choice(files) if files else None  # 忠实复刻原生随机（D3）
        if path is None:
            continue
        await self.context.send_message(umo, MessageChain([Image.fromFileSystem(path)]))
    ```
    > `Image` 在投递前惰性导入（`from astrbot.api.message_components import Image`）；模块级 import 失败不会拖垮整个插件。
11. 整个方法包在 `try/except Exception` 内；异常 `logger.warning` 后返回 `False`。

> 实现提示：第 10 步也可统一委托 `mm._build_selected_meme_images(synth_event, limited, semantic=semantic_enabled)`
> 拿到 `Image` 组件再发；但该法对**语义模式**会被 `_semantic_mode_active`（合成事件恒 `False`）挡掉，
> 故采用上面的显式分解（`validate_selected_id` 不检查该标志）。保留显式分解更清晰、且与 §6 测试需求一致。

---

## 4. 接入点（Watchdog `main.py`）

- `Star.__init__`（约 L188 附近，紧挨 `self._lm_bridge = LivingMemoryBridge(self.context)`）
  新增：
  ```python
  self._meme_bridge = MemeBridge(self.context)
  ```
- `_notify`（**L1088**，⚠️ 旧写 L1001 已订正）内层 `for umo in umos:` 循环中，在发送总结文本
  （**L1118**，⚠️ 旧写 L1031）之后、追加历史（**L1124**，⚠️ 旧写 L1037）之前或之后，新增：
  ```python
  if self.config.get("send_meme"):
      try:
          await self._meme_bridge.send_meme(summary_text=text, umo=umo)
      except Exception as exc:  # noqa: BLE001
          logger.error(f"[watchdoc] 发送表情包失败: {exc}")
  ```
  单会话失败不影响其余会话与历史追加（与现有 `send_message` 容错风格一致）。

> 表情包作为**独立的一条消息**跟在总结文本之后发送（不拼进同一 `MessageChain`），
> 避免干扰总结文本的纯文本展示与历史落盘。

---

## 5. 配置（`_conf_schema.json`）

新增一项，置于 `page_background_blur` 之后（键名 `send_meme`，与 §4 方法一致）：

```json
"send_meme": {
  "description": "总结后发送表情包",
  "type": "bool",
  "default": false,
  "hint": "开启后，Watchdoc 每次推送文档变更总结时，会按 meme_manager 的配置额外发一张表情包（需已安装并启用 meme_manager，且其已开启表情包选图功能）。注意：表情包不一定每次都发——是否实际发送还取决于 meme_manager 的发送概率与选图结果；若 meme_manager 开启「仅通过工具发送表情」，此开关不会生效。"
}
```

不引入独立的 `meme_category` 之类键——选图完全跟随 meme_manager 配置。

> UI hint 刻意保持简短、面向使用者：只讲「开了会怎样 / 需要什么前提 / 为何有时不发」。
> 「按会话 / 人格用不同表情包需在 meme_manager 选包规则里填纯群号 / 发送者 ID（非 umo 全格式）」
> 这一跨插件脚坑属于 meme_manager 侧配置细节，多数用户用不到，故只记于 §8 风险，不塞进 UI hint
> （若日后要在使用者侧提示，应加在 meme_manager 自己的选包规则 hint，而非 Watchdog 越俎代庖）。

---

## 6. 测试（`tests/test_meme_bridge.py`）

用 fake meme_manager 实例 + fake `context` + 临时图片目录，断言以下场景
（用 `monkeypatch` 替换 `select_candidates` 与 `search_memes_*` / `candidate_records_multi_pack`，
避免真实模型与 embedding 调用）：

fake mm 需暴露的属性 / 方法：`emotion_llm_enabled`、`selection_backend`、
`decision_client`、`_resolve_runtime_pack_context`、`_emotion_llm_generate`、
`_resolve_embedding_provider`、`_get_category_meme_files`、`validate_selected_id`、
`_meme_send_allowed`、`emotions_probability`、`max_memes_per_message`、
`_limit_meme_selection`、`_semantic_mode_active`；**不要**再给 fake 实例补
`PLUGIN_DATA_DIR`——它应来自 config 模块常量。

用例：
1. **meme_manager 缺失** → `send_meme` 返回 `False`，`context.send_message` 未被调用。
2. **语义模式 + 选图器** → 选中 id 经 `validate_selected_id` 解析为图片，`send_message` 被调用且参数为 `Image`。
3. **分类模式 + 选图器** → `select_candidates` 返回分类名，桥接调用 `_get_category_meme_files` +
   `random.choice`，`send_message` 被调用。
4. **无选图器**（`emotion_llm_enabled=False` 且 `backend!="decision"`）→ 返回 `False`，
   `send_message` 未被调用，`warning` 被记录。
5. **`select_candidates` 返回 abstain / failed** → 返回 `False`，不发送。
6. **会话专属包命中**：构造 umo 使其换算出的 `session_id` 与 fake mm 的选包规则 `target` 相等，
   `synth_event.session_id` 据此传入，`_resolve_runtime_pack_context` 拿到对应包。
7. **umo 格式非法**：`MessageSession.from_str` 抛 `ValueError` → 降级为不传 `session_id`、回退 default 包，
   仍正常推送、不抛异常。
8. **概率未命中**：配置 `emotions_probability=0`（或 `_meme_send_allowed` 返回 `False`）→
   `send_message` 未被调用，**且 `select_candidates` 也未被调用**（验证门控在选图之前）。
9. **多 umo 独立判定**：两个不同会话各自新建 `synth_event`，概率 roll 互不串（无共享 extra）。
10. **P0：数据目录来源**：语义模式捕获 `search_memes_multi_pack` 的第二参，断言等于
    fake `config.PLUGIN_DATA_DIR`，且 fake 实例本身没有该属性。
11. **P1：工具模式**：`meme_tool_only=True` 时在概率门控前返回 `False`，日志明确写
    「仅通过工具发送表情」，`_meme_send_allowed` 不应被调用。
12. **P0：真实包名导入**：注入 `data.plugins.astrbot_plugin_meme_manager.*` 形式的
    模块，断言桥接按 `StarMetadata.module` 的 canonical 包名导入成功。
13. **真实契约冒烟**：本机存在真实 meme_manager 仓库时，AST 校验私有方法存在，并用
    子进程导入 `config.PLUGIN_DATA_DIR` / `backend.selection` / `semantic.query` 的公开符号；
    未安装或依赖缺失时 skip（CI 不会失败）。

---

## 7. 决策记录（Decisions）

| # | 决策 | 依据 |
|---|------|------|
| D1 | 复用 meme_manager 的 `select_candidates` 与资源包解析，而非重写选图 | 用户："meme_manager 怎么配置的就怎么来" |
| D2 | 顶层选图绝不随机；无选图器时 abstain | 用户："不要用随机选图，那还不如不做" |
| D3 | 分类模式内"具体图片"照搬 meme_manager 原生 `random.choice` | 用户拍板："照搬原生随机" |
| D4 | 表情包作为独立消息追加，不并入总结文本 | 避免破坏纯文本展示与历史落盘 |
| D5 | 数据目录取自 `mm.PLUGIN_DATA_DIR`，不自行猜测 | config 以 metadata name 决定路径 |
| D6 | 遵循 meme_manager 的发送概率门控（`_meme_send_allowed`），0% 时不发送 | 用户 2026-11-12 拍板；meme_manager 官方 hint「所有自动配图模式共用」 |
| D7 | `session_id` 经 `MessageSession.from_str(umo)` 换算，不自行拆分字符串 | 复用 AstrBot 公共 API，避免 umo 含冒号时切错（用户 2026-11-12） |
| D8 | 方法 / 配置键命名 `send_meme`（非 `attach_meme`） | 它独立发一条，旧名会误导以为能拼进同一 `MessageChain`（评审建议） |

---

## 8. 风险与验证

- **meme_manager 版本基线**：本桥接按 **v5.5.3**（2026-12-07 最新 `main`）核对；
  v5.5.1→v5.5.3 在桥接接口面只改了 `backend/selection.py`（候选值格式化与更严格校验），
  `SelectionTask` / `SelectionResult` 字段与 `select_candidates` 签名不变。后续升级需回归。
- **私有 API 依赖**：桥接调用了 meme_manager 的若干 `_` 私有方法（`_resolve_runtime_pack_context`、
  `_emotion_llm_generate`、`_get_category_meme_files`、`validate_selected_id`、`_meme_send_allowed`、
  `_limit_meme_selection` 等），并依赖 `config.PLUGIN_DATA_DIR` 这一**模块级常量**。
  这与现有 `LivingMemoryBridge` 探活 LivingMemory 内部（如 `initializer.memory_engine`、
  `config_manager`）的做法一致，可接受；上游改名 / 改签名 / 迁移常量位置可能静默失效，
  需随 meme_manager 升级回归。
- **`MessageSession.from_str` 无异常保护**（§2.7）：Watchdog 的 `umo` 来自用户配置，必须 `try/except`；
  解析失败降级为「不传 `session_id`、回退 default 包」，仍要照常推送，不得因此中断通知。
- **会话选包依赖用户在 meme_manager 里手动填写正确的 session_id**（纯 QQ 号 / 群号）。填 `umo`
  全格式会永远匹配不上、且**不报错**，只是静默使用默认包——已在 §5 配置 hint 里提示。
- **合成事件兼容性**：`_resolve_runtime_pack_context` / `_emotion_llm_generate` 会读
  `event.get_extra` / `session_id` / `persona_id` / `unified_msg_origin`。合成事件按 §3.1 第 3 步
  补齐这些属性后，provider 解析会回退到 meme_manager 配置的 `emotion_llm_provider_id`（期望行为）。
  实现时实测确认无遗漏属性。
- **`_semantic_mode_active` 不可用于合成事件门控**（§2.4 / §3.1 备注）：它读事件 extra，恒为 `False`；
  语义可用性改由 `semantic_enabled` 配置 + `search_memes_multi_pack` 内部 `index_is_ready` 判定。
- **验证流程**（实现后，按既定习惯）：本地起 AstrBot → 配置 meme_manager（语义+辅助模型 与
  分类+辅助模型 两种，并测 `generation.emotion.probability` 不同值）→ Watchdoc 开 `send_meme` →
  触发一次变更推送 → 用 CDP / 截图确认表情包出现在总结之后 → `ruff format . && ruff check .` →
  跑 `pytest` → 经用户验证后再提交。

### 8.1 实现与方案的小幅校正（以代码为准）

- **插件注册键**：`get_registered_star` 按 `star.name`（= metadata `name`）匹配；meme_manager 的
  metadata `name` 是 `meme_manager`（非目录名 `astrbot_plugin_meme_manager`）。`_get_mm` 以
  `meme_manager` 为主键，并保留目录名与 `display_name`（表情包管理器 / mememanager）兜底。
- **语义 top_k / min_score**：meme_manager 把它们存为实例属性 `semantic_top_k` / `semantic_min_score`
  （非 `_read_path`），桥接改用 `getattr(mm, "semantic_top_k", 5)` 等读取。
- **单测**：`tests/test_meme_bridge.py` 通过向 `sys.modules` 注入最小假包覆盖 §6 全部 9 场景；
  meme_manager 的 `select_candidates` / `search_memes_multi_pack` 为 `async def`，假实现须同步为协程。
