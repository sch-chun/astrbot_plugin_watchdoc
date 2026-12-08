"""i18n 一致性测试。

四语 locale 文件必须与当前 _conf_schema.json、pages/ 页面结构保持同步：
新增或删除配置项、改页面目录名时，这里会立刻变红。
"""

import json
import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
I18N_DIR = PLUGIN_ROOT / ".astrbot-plugin" / "i18n"
SCHEMA_PATH = PLUGIN_ROOT / "_conf_schema.json"
APP_PATH = PLUGIN_ROOT / "pages" / "main" / "app.js"
INDEX_PATH = PLUGIN_ROOT / "pages" / "main" / "index.html"
LOCALES = ("zh-CN", "en-US", "ja-JP", "ru-RU")
BASE_LOCALE = "zh-CN"


def _load_json(path: Path) -> dict:
    with path.open(encoding="utf-8-sig") as f:
        return json.load(f)


def _leaf_keys(node, prefix="") -> set[str]:
    keys = set()
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            keys |= _leaf_keys(value, path)
        else:
            keys.add(path)
    return keys


def _flatten(node, prefix="") -> dict[str, str]:
    flat = {}
    for key, value in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(value, dict):
            flat.update(_flatten(value, path))
        else:
            flat[path] = value
    return flat


@pytest.fixture(scope="module")
def locales() -> dict[str, dict]:
    return {locale: _load_json(I18N_DIR / f"{locale}.json") for locale in LOCALES}


@pytest.fixture(scope="module")
def schema() -> dict:
    return _load_json(SCHEMA_PATH)


def test_all_locale_files_exist_and_parse(locales):
    assert set(locales) == set(LOCALES)


def test_leaf_keys_match_base(locales):
    # bridge.t() 的回退链是 [locale, zh-CN, en-US]：日/俄缺键会落到中文而非英文，
    # 因此四语必须保持同一组叶子键，不能只补单一语言。
    base = _leaf_keys(locales[BASE_LOCALE])
    assert base, "zh-CN 不应为空"
    for locale in LOCALES:
        assert _leaf_keys(locales[locale]) == base, (
            f"{locale} 的键集合与 {BASE_LOCALE} 不一致"
        )


def test_config_covers_schema(locales, schema):
    for locale in LOCALES:
        assert set(locales[locale]["config"]) == set(schema), (
            f"{locale} 的配置键与 _conf_schema.json 不一致"
        )
        for key, item in schema.items():
            for attr in ("description", "hint"):
                if attr in item:
                    value = locales[locale]["config"][key].get(attr)
                    assert isinstance(value, str) and value.strip(), (
                        f"{locale} 缺少 {key}.{attr}"
                    )


def test_base_config_matches_schema_wording(locales, schema):
    base_config = locales[BASE_LOCALE]["config"]
    for key, item in schema.items():
        for attr in ("description", "hint"):
            if attr in item:
                assert base_config[key][attr] == item[attr], (
                    f"{BASE_LOCALE} 的 {key}.{attr} 与 schema 原文不一致"
                )


def test_metadata_and_page_labels(locales):
    page_dirs = sorted(p.name for p in (PLUGIN_ROOT / "pages").iterdir() if p.is_dir())
    assert page_dirs, "未找到 pages/<name>/ 页面目录"
    for locale in LOCALES:
        data = locales[locale]
        for key in ("display_name", "short_desc", "desc"):
            assert data["metadata"][key].strip(), f"{locale} 缺少 metadata.{key}"
        for page in page_dirs:
            for section in ("views", "pages"):
                entry = data.get(section, {}).get(page)
                assert entry, f"{locale} 缺少 {section}.{page}"
                assert entry["title"].strip()
                assert entry["description"].strip()


def test_readme_language_navigation():
    readme = (PLUGIN_ROOT / "README.md").read_text(encoding="utf-8")
    for target in ("docs/en/README.md", "docs/ja/README.md", "docs/ru/README.md"):
        assert target in readme, f"根 README 缺少 {target} 导航"
    for folder in ("en", "ja", "ru"):
        text = (PLUGIN_ROOT / "docs" / folder / "README.md").read_text(encoding="utf-8")
        assert "../../README.md" in text
        assert text.count("README.md") >= 3


def _ui_table() -> dict[str, str]:
    """前端 app.js 里的中文兜底表，必须与四语 JSON 的 views.main.ui 同步。"""
    app = APP_PATH.read_text(encoding="utf-8")
    block = app.split("const UI = {", 1)[1].split("\n};", 1)[0]
    return dict(re.findall(r'^\s*"([^"]+)"\s*:\s*"([^"]*)",?\s*$', block, re.MULTILINE))


def test_md_source_status_does_not_embed_url():
    """Markdown 源提示只给动作，不拼完整 URL：长链接会把顶栏撑爆。"""
    ui = _ui_table()
    assert "{url}" not in ui["status.mdSource"]
    assert "status.mdSourceAction" in ui
    app = APP_PATH.read_text(encoding="utf-8")
    assert 'key: "status.mdSourceAction"' in app
    assert "url: data.mdSource.url" in app


def test_frontend_ui_table_matches_locales(locales):
    ui = _ui_table()
    assert ui, "app.js 未找到 UI 文案表"
    for locale in LOCALES:
        section = _flatten(locales[locale]["views"]["main"].get("ui", {}))
        assert section, f"{locale} 缺少 views.main.ui"
        assert set(section) == set(ui), f"{locale} 的前端文案键与 app.js UI 表不一致"
        for key, value in section.items():
            assert value.strip(), f"{locale} 的 {key} 为空"
    assert _flatten(locales[BASE_LOCALE]["views"]["main"]["ui"]) == ui


def test_frontend_placeholders_match(locales):
    """{name}/{count}/{n} 这类占位符在四语里必须一一对应，缺一个就会漏值。"""
    ui = _ui_table()
    pattern = re.compile(r"\{([A-Za-z0-9_]+)\}")
    for key, base in ui.items():
        expected = set(pattern.findall(base))
        for locale in LOCALES:
            section = _flatten(locales[locale]["views"]["main"]["ui"])
            actual = set(pattern.findall(section[key]))
            assert actual == expected, (
                f"{locale} 的 {key} 占位符不一致：{sorted(actual)} != {sorted(expected)}"
            )


def test_frontend_references_covered(locales):
    """app.js 里的 t()/setXxx() 引用和 index.html 的 data-i18n 键都必须有译文。"""
    ui_keys = set(_ui_table())
    app = APP_PATH.read_text(encoding="utf-8")
    html = INDEX_PATH.read_text(encoding="utf-8")
    refs = set(re.findall(r'\bt\("([^"]+)"', app))
    refs |= set(
        re.findall(r'\bset(?:Status|Hint|SelectorHint|ChStatus)\("([^"]+)"', app)
    )
    refs |= set(re.findall(r'successKey:\s*"([^"]+)"', app))
    # setMatch 的三个参数都可能是字面量 key（meta、text、raw 三选一）
    for match in re.finditer(
        r'setMatch\(\s*(?:"([^"]+)"|null)\s*,\s*[^,]*\s*,\s*(?:"([^"]+)"|null)',
        app,
    ):
        refs |= {value for value in match.groups() if value}
    for attr in (
        "data-i18n",
        "data-i18n-placeholder",
        "data-i18n-title",
        "data-i18n-aria",
    ):
        refs |= set(re.findall(rf'{attr}="([^"]+)"', html))
    assert refs - ui_keys == set(), (
        f"前端引用了未定义的文案键: {sorted(refs - ui_keys)}"
    )
    for locale in LOCALES:
        assert set(_flatten(locales[locale]["views"]["main"]["ui"])) == ui_keys
