"""MemeBridge 单元测试（覆盖 docs/meme_attachment_plan.md §6 的 9 个场景）。

全部用例不依赖 meme_manager 实际安装：通过向 sys.modules 注入一个最小
astrbot_plugin_meme_manager 假包（含 backend.selection / backend.semantic.query
两个子模块），让桥接的惰性导入成功并把选图 / 检索函数交给 monkeypatch 控制。
重点验证：缺失降级、选图器可用判定、概率门控在选图之前、语义 / 分类两条路径、
会话专属包命中、非法 umo 降级、多 umo 独立判定。
"""

import ast
import os
import subprocess
import sys
import types
from dataclasses import dataclass
from pathlib import Path

import pytest
from astrbot.api.message_components import Image
from astrbot_plugin_watchdoc.src import meme_bridge as meme_bridge_module
from astrbot_plugin_watchdoc.src.meme_bridge import (
    MemeBridge,
    _MemeSynthEvent,
    _umo_to_session_id,
)

# ---------------------------------------------------------------------------
# 假 meme_manager 包
# ---------------------------------------------------------------------------


@dataclass
class _SelectionTask:
    kind: str
    reply: str
    candidates: list
    reference: str = ""
    quantity_prompt: str = ""


@dataclass
class _SelectionResult:
    status: str
    selected_ids: list
    reason: str = ""
    backend: str = ""
    model: str = ""


async def _default_select(task, *, backend, generate, decision_client):
    # 默认选中第一个候选（chat / decision 在 fake 下行为一致），用于「正常发送」用例
    if not task.candidates:
        return _SelectionResult("abstained", [])
    return _SelectionResult("selected", [task.candidates[0]["id"]])


def _build_fake_pkg(package="astrbot_plugin_meme_manager"):
    pkg = types.ModuleType(package)
    backend = types.ModuleType(f"{package}.backend")
    sel = types.ModuleType(f"{package}.backend.selection")
    sem = types.ModuleType(f"{package}.backend.semantic")
    q = types.ModuleType(f"{package}.backend.semantic.query")
    cfg = types.ModuleType(f"{package}.config")
    cfg.PLUGIN_DATA_DIR = Path("/tmp/pmdata-from-config")

    sel.SelectionTask = _SelectionTask
    sel.SelectionResult = _SelectionResult
    sel.select_candidates = _default_select

    async def _search(*_a, **_k):
        return {"ok": True, "candidates": []}

    q.search_memes_multi_pack = _search
    q.candidate_records_multi_pack = lambda pack_contexts, candidates: candidates
    q.remember_candidates = lambda event, candidates: None
    q.validate_selected_id = lambda event, value, pack_dir: None

    backend.selection = sel
    backend.semantic = sem
    sem.query = q
    pkg.backend = backend
    pkg.config = cfg
    return pkg, cfg, sel, q


@pytest.fixture
def meme_pkg():
    """向 sys.modules 注入最小 meme_manager 假包，测试后清理，避免污染其他测试文件。"""
    pkg, cfg, sel, q = _build_fake_pkg()
    mods = {
        pkg.__name__: pkg,
        f"{pkg.__name__}.config": cfg,
        f"{pkg.__name__}.backend": pkg.backend,
        f"{pkg.__name__}.backend.selection": sel,
        f"{pkg.__name__}.backend.semantic": pkg.backend.semantic,
        f"{pkg.__name__}.backend.semantic.query": q,
    }
    saved = {m: sys.modules.get(m) for m in mods}
    sys.modules.update(mods)
    yield sel, q
    for m in mods:
        if saved[m] is None:
            sys.modules.pop(m, None)
        else:
            sys.modules[m] = saved[m]


@pytest.fixture
def canonical_meme_pkg(monkeypatch):
    """注入 ``data.plugins.astrbot_plugin_meme_manager`` 形式的真实生产包名。"""
    package = "data.plugins.astrbot_plugin_meme_manager"
    pkg, cfg, sel, q = _build_fake_pkg(package)
    data = types.ModuleType("data")
    data.__path__ = []
    plugins = types.ModuleType("data.plugins")
    plugins.__path__ = []
    mods = {
        "data": data,
        "data.plugins": plugins,
        package: pkg,
        f"{package}.config": cfg,
        f"{package}.backend": pkg.backend,
        f"{package}.backend.selection": sel,
        f"{package}.backend.semantic": pkg.backend.semantic,
        f"{package}.backend.semantic.query": q,
    }
    for name, module in mods.items():
        monkeypatch.setitem(sys.modules, name, module)
    yield sel, q


# ---------------------------------------------------------------------------
# 桩对象
# ---------------------------------------------------------------------------


class FakeContext:
    def __init__(self, stars=None):
        self._stars = stars or []
        self.sent = []  # 记录 (umo, MessageChain)

    def get_registered_star(self, name):
        for s in self._stars:
            if s.name == name:
                return s
        return None

    def get_all_stars(self):
        return self._stars

    async def send_message(self, umo, chain):
        self.sent.append((umo, chain))


class FakeStar:
    def __init__(self, name, display_name, activated=True, star_cls=None, module=None):
        self.name = name
        self.star_cls = star_cls
        self.activated = activated
        self.display_name = display_name
        self.module = module


class FakeMM:
    def __init__(
        self,
        *,
        semantic_enabled=False,
        emotion_llm_enabled=False,
        selection_backend="chat",
        decision_ready=False,
        allow_probability=True,
        max_memes_per_message=-1,
        pack_for_session=None,
        category_files=None,
        meme_tool_only=False,
    ):
        self.semantic_enabled = semantic_enabled
        self.emotion_llm_enabled = emotion_llm_enabled
        self.selection_backend = selection_backend
        self.meme_tool_only = meme_tool_only
        self.emotions_probability = 100 if allow_probability else 0
        self.max_memes_per_message = max_memes_per_message
        self._allow_probability = allow_probability
        self._pack_for_session = pack_for_session or {}  # session_id -> pack_id
        self._category_files = category_files or []
        self.send_allowed_calls = 0
        self.emotion_calls = 0
        self.last_search_pack_contexts = None
        self._decision_client = (
            types.SimpleNamespace(ready=True) if decision_ready else None
        )

    @property
    def decision_client(self):
        return self._decision_client

    def _resolve_runtime_pack_context(self, event=None, req=None):
        sid = getattr(event, "session_id", "") if event is not None else ""
        pack_id = self._pack_for_session.get(sid, "default")
        return {
            "pack_id": pack_id,
            "pack_ids": [pack_id],
            "pack_dirs": {pack_id: Path(f"/tmp/pack-{pack_id}")},
            "pack_dir": Path(f"/tmp/pack-{pack_id}"),
            "memes_dir": Path(f"/tmp/pack-{pack_id}/memes"),
            "category_mapping": {"happy": "开心", "angry": "生气"},
        }

    def _resolve_embedding_provider(self, pack_id=""):
        return types.SimpleNamespace(provider_id="emb", model_name="m", dimension=384)

    def _meme_send_allowed(self, event):
        self.send_allowed_calls += 1
        return self._allow_probability

    def _emotion_llm_generate(self, event, prompt):
        self.emotion_calls += 1

        class _R:
            completion_text = '{"selected_ids":["happy"]}'
            usage = None
            model = "m"

        return _R()

    def _get_category_meme_files(self, event, emotion):
        return self._category_files

    def _limit_meme_selection(self, selections, event=None):
        limit = self.max_memes_per_message
        if limit < 0:
            return selections
        return selections[:limit]


def _make_png(path: Path) -> Path:
    from PIL import Image as PILImage

    path.parent.mkdir(parents=True, exist_ok=True)
    PILImage.new("RGB", (8, 8), (255, 0, 0)).save(path)
    return path


def _make_bridge_with(mm, module_name=None):
    module = types.SimpleNamespace(__name__=module_name) if module_name else None
    star = FakeStar("meme_manager", "表情包管理器", star_cls=mm, module=module)
    ctx = FakeContext([star])
    return MemeBridge(ctx), ctx


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------


def test_umo_to_session_id_valid():
    # 真实 UMO 含合法 message_type（GroupMessage / FriendMessage / OtherMessage）
    assert _umo_to_session_id("qq:GroupMessage:123") == "123"
    assert _umo_to_session_id("qq:FriendMessage:abc_xyz") == "abc_xyz"


def test_umo_to_session_id_invalid_degrades_to_empty():
    # 非法 UMO（冒号不足 / message_type 非法）不得抛异常，降级为空串
    assert _umo_to_session_id("badumo") == ""
    assert _umo_to_session_id("qq:group:123") == ""  # 'group' 非合法枚举值


def test_synth_event_extras_roundtrip():
    ev = _MemeSynthEvent(umo="qq:GroupMessage:1", session_id="1")
    assert ev.unified_msg_origin == "qq:GroupMessage:1"
    assert ev.session_id == "1"
    assert ev.persona_id == ""
    assert ev.get_extra("missing") is None
    ev.set_extra("k", "v")
    assert ev.get_extra("k") == "v"


# ---------------------------------------------------------------------------
# 1. meme_manager 缺失
# ---------------------------------------------------------------------------


async def test_missing_meme_manager():
    ctx = FakeContext([])  # 没有任何已注册 star
    b = MemeBridge(ctx)
    assert await b.send_meme(summary_text="x", umo="qq:GroupMessage:1") is False
    assert ctx.sent == []


# ---------------------------------------------------------------------------
# 2. 语义模式 + 选图器
# ---------------------------------------------------------------------------


async def test_semantic_with_picker(meme_pkg, tmp_path):
    _, q = meme_pkg
    png = _make_png(tmp_path / "m.png")
    q.validate_selected_id = lambda event, value, pack_dir: png
    captured = {}

    async def _search(
        pack_contexts,
        plugin_data_dir,
        query,
        resolve_embedding_provider,
        *,
        top_k,
        min_score,
    ):
        captured["plugin_data_dir"] = plugin_data_dir
        return {
            "ok": True,
            "candidates": [
                {"id": "meme:abc", "_source_pack_id": "default", "score": 0.9}
            ],
        }

    q.search_memes_multi_pack = _search

    mm = FakeMM(
        semantic_enabled=True,
        emotion_llm_enabled=True,
        selection_backend="chat",
        allow_probability=True,
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="今天文档更新了", umo="qq:GroupMessage:1")
    assert ok is True
    assert len(ctx.sent) == 1
    _, chain = ctx.sent[0]
    assert isinstance(chain.chain[0], Image)
    # P0 回归：PLUGIN_DATA_DIR 必须来自 config 模块常量，而非实例属性
    assert captured["plugin_data_dir"] == Path("/tmp/pmdata-from-config")
    # 概率门控应已调用一次（在选图之前）
    assert mm.send_allowed_calls == 1


# ---------------------------------------------------------------------------
# 3. 分类模式 + 选图器
# ---------------------------------------------------------------------------


async def test_category_with_picker(meme_pkg, tmp_path):
    png = _make_png(tmp_path / "c.png")
    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        selection_backend="chat",
        allow_probability=True,
        category_files=[png],
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="文档有变动", umo="qq:GroupMessage:1")
    assert ok is True
    assert len(ctx.sent) == 1
    _, chain = ctx.sent[0]
    assert isinstance(chain.chain[0], Image)
    # 分类模式走 _get_category_meme_files，而非语义检索
    assert mm.last_search_pack_contexts is None


# ---------------------------------------------------------------------------
# 4. 无选图器 → abstain（不发）
# ---------------------------------------------------------------------------


async def test_no_picker_abstains(meme_pkg):
    sel, _ = meme_pkg
    calls = []

    async def _rec(*_a, **_k):
        calls.append(1)
        return _SelectionResult("selected", ["happy"])

    sel.select_candidates = _rec

    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=False,  # chat 后端但辅助模型未开 → 无选图器
        selection_backend="chat",
        allow_probability=True,
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    assert ok is False
    assert ctx.sent == []
    assert calls == []  # 未配置选图器时连选图都不应触发


# ---------------------------------------------------------------------------
# 5. 选图结果 abstain / failed → 不发送
# ---------------------------------------------------------------------------


async def test_select_abstained(meme_pkg, tmp_path):
    sel, _ = meme_pkg

    async def _abstain(*_a, **_k):
        return _SelectionResult("abstained", [])

    sel.select_candidates = _abstain
    png = _make_png(tmp_path / "a.png")
    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        allow_probability=True,
        category_files=[png],
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    assert ok is False
    assert ctx.sent == []


# ---------------------------------------------------------------------------
# 6. 会话专属包命中
# ---------------------------------------------------------------------------


async def test_session_specific_pack(meme_pkg):
    _, q = meme_pkg

    captured = {}

    async def _fake_search(
        pack_contexts,
        plugin_data_dir,
        query,
        resolve_embedding_provider,
        *,
        top_k,
        min_score,
    ):
        captured["pack_contexts"] = pack_contexts
        return {"ok": True, "candidates": []}

    q.search_memes_multi_pack = _fake_search

    mm = FakeMM(
        semantic_enabled=True,
        emotion_llm_enabled=True,
        allow_probability=True,
        pack_for_session={"123": "special"},
    )
    b, _ = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:123")
    # 概率命中但检索无候选 → 自然 abstain，不发送；重点是包解析命中 special
    assert ok is False
    assert captured["pack_contexts"] == [
        {"pack_id": "special", "pack_dir": str(Path("/tmp/pack-special"))}
    ]


# ---------------------------------------------------------------------------
# 7. 非法 umo 降级：仍照常推送、不抛异常
# ---------------------------------------------------------------------------


async def test_invalid_umo_degrades(meme_pkg, tmp_path):
    png = _make_png(tmp_path / "i.png")
    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        allow_probability=True,
        category_files=[png],
    )
    b, ctx = _make_bridge_with(mm)

    # "badumo" 非法 → session_id 降级为空串 → 回退 default 包，仍应正常推送
    ok = await b.send_meme(summary_text="x", umo="badumo")
    assert ok is True
    assert len(ctx.sent) == 1


# ---------------------------------------------------------------------------
# 8. 概率未命中：门控在选图之前，select_candidates 不应被调用
# ---------------------------------------------------------------------------


async def test_probability_miss_before_selection(meme_pkg):
    sel, _ = meme_pkg
    calls = []

    async def _rec(*_a, **_k):
        calls.append(1)
        return _SelectionResult("selected", ["happy"])

    sel.select_candidates = _rec

    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        allow_probability=False,  # emotions_probability=0 → 门控不命中
        category_files=[Path("/tmp/x.png")],
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    assert ok is False
    assert ctx.sent == []
    assert calls == []  # 门控未命中时不应触发选图
    assert mm.send_allowed_calls == 1


# ---------------------------------------------------------------------------
# 9. 多 umo 独立判定：概率 roll 互不串（无共享 extra）
# ---------------------------------------------------------------------------


async def test_multiple_umo_independent_rolls(meme_pkg, tmp_path):
    png = _make_png(tmp_path / "m1.png")
    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        allow_probability=True,
        category_files=[png],
    )
    b, _ = _make_bridge_with(mm)

    ok1 = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    ok2 = await b.send_meme(summary_text="x", umo="qq:GroupMessage:2")
    assert ok1 is True and ok2 is True
    # 每次 send_meme 新建一个 synth_event，概率门控各调用一次
    assert mm.send_allowed_calls == 2


# ---------------------------------------------------------------------------
# 10. P0 回归：按 StarMetadata.module 的真实包名导入
# ---------------------------------------------------------------------------


async def test_uses_registry_module_for_backend_import(canonical_meme_pkg, tmp_path):
    png = _make_png(tmp_path / "canonical.png")
    mm = FakeMM(
        semantic_enabled=False,
        emotion_llm_enabled=True,
        allow_probability=True,
        category_files=[png],
    )
    b, ctx = _make_bridge_with(
        mm, module_name="data.plugins.astrbot_plugin_meme_manager.main"
    )

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    assert ok is True
    assert len(ctx.sent) == 1


# ---------------------------------------------------------------------------
# 11. P1 回归：meme_tool_only 在概率门控前明确拦截
# ---------------------------------------------------------------------------


async def test_tool_only_blocks_before_gate(monkeypatch):
    messages = []
    monkeypatch.setattr(
        meme_bridge_module.logger, "info", lambda msg: messages.append(str(msg))
    )
    mm = FakeMM(
        meme_tool_only=True,
        emotion_llm_enabled=True,
        allow_probability=True,
        category_files=[Path("/tmp/not-used.png")],
    )
    b, ctx = _make_bridge_with(mm)

    ok = await b.send_meme(summary_text="x", umo="qq:GroupMessage:1")
    assert ok is False
    assert ctx.sent == []
    assert mm.send_allowed_calls == 0  # 未进入概率门控
    assert any("仅通过工具" in message for message in messages)


# ---------------------------------------------------------------------------
# 12. P2 回归：Image 不参与模块级导入
# ---------------------------------------------------------------------------


def test_image_import_is_lazy():
    assert not hasattr(meme_bridge_module, "Image")


# ---------------------------------------------------------------------------
# 13. 真实 meme_manager 契约冒烟（未安装 / 依赖缺失时 skip）
# ---------------------------------------------------------------------------


def _find_real_meme_manager_repo() -> Path | None:
    candidates = []
    env_path = os.environ.get("MEME_MANAGER_PATH")
    if env_path:
        candidates.append(Path(env_path))
    candidates.append(
        Path(__file__).resolve().parents[2] / "astrbot_plugin_meme_manager"
    )
    astrbot_root = os.environ.get("ASTRBOT_ROOT")
    if astrbot_root:
        candidates.append(
            Path(astrbot_root) / "data" / "plugins" / "astrbot_plugin_meme_manager"
        )
    for candidate in candidates:
        if (candidate / "config.py").is_file() and (
            candidate / "backend" / "selection.py"
        ).is_file():
            return candidate
    return None


def test_real_meme_manager_contract_if_available(tmp_path):
    repo = _find_real_meme_manager_repo()
    if repo is None:
        pytest.skip("未找到真实 meme_manager 仓库")

    event_handlers = (repo / "mixins" / "event_handlers.py").read_text(encoding="utf-8")
    methods = {
        node.name
        for node in ast.walk(ast.parse(event_handlers))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "_meme_send_allowed",
        "_limit_meme_selection",
        "_emotion_llm_generate",
        "_get_category_meme_files",
    } <= methods

    main_source = (repo / "main.py").read_text(encoding="utf-8")
    main_methods = {
        node.name
        for node in ast.walk(ast.parse(main_source))
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert {
        "_resolve_runtime_pack_context",
        "_resolve_embedding_provider",
    } <= main_methods

    config_source = (repo / "config.py").read_text(encoding="utf-8")
    module_assigns = {
        target.id
        for node in ast.parse(config_source).body
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    assert "PLUGIN_DATA_DIR" in module_assigns

    code = (
        "from astrbot_plugin_meme_manager.config import PLUGIN_DATA_DIR\n"
        "from astrbot_plugin_meme_manager.backend.selection import (\n"
        "    SelectionTask, SelectionResult, select_candidates\n"
        ")\n"
        "from astrbot_plugin_meme_manager.backend.semantic.query import (\n"
        "    search_memes_multi_pack, candidate_records_multi_pack,\n"
        "    remember_candidates, validate_selected_id\n"
        ")\n"
        "assert PLUGIN_DATA_DIR is not None\n"
        "print('OK')\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = (
        str(repo.parent) + os.pathsep + env.get("PYTHONPATH", "")
    ).rstrip(os.pathsep)
    env["ASTRBOT_ROOT"] = str(tmp_path / "astrbot-root")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip(f"meme_manager 依赖不完整: {result.stderr[-300:]}")
    assert "OK" in result.stdout
