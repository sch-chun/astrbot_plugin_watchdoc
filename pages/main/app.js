import { MD_CSS, mdSourceHtml, renderMarkdown } from "./mdrender.js";

const bridge = window.AstrBotPluginPage;

const el = {
  url: document.getElementById("url"),
  fetch: document.getElementById("fetch"),
  pick: document.getElementById("pick"),
  status: document.getElementById("status"),
  preview: document.getElementById("preview"),
  hint: document.getElementById("hint"),
  candidates: document.getElementById("candidates"),
  pickEmpty: document.getElementById("pick-empty"),
  list: document.getElementById("list"),
  formTitle: document.getElementById("form-title"),
  name: document.getElementById("f-name"),
  selectorHint: document.getElementById("f-selector-hint"),
  matchText: document.getElementById("match-text"),
  matchMeta: document.getElementById("match-meta"),
  layout: document.getElementById("layout"),
  side: document.getElementById("side"),
  layoutHandle: document.getElementById("layout-handle"),
  matchHandle: document.getElementById("match-handle"),
  pickCollapse: document.getElementById("pick-collapse"),
  formCollapse: document.getElementById("form-collapse"),
  enabled: document.getElementById("f-enabled"),
  sessionSelect: document.getElementById("f-session-select"),
  sessionChips: document.getElementById("f-sessions"),
  sessionManual: document.getElementById("f-session-manual"),
  addSession: document.getElementById("add-session"),
  instruction: document.getElementById("f-instruction"),
  save: document.getElementById("save-item"),
  reset: document.getElementById("reset-item"),
  docList: document.getElementById("doc-list"),
  saveDoc: document.getElementById("save-doc"),
  addDoc: document.getElementById("add-doc"),
  previewLoading: document.getElementById("preview-loading"),
  listSpinner: document.getElementById("list-spinner"),
  listSlot: document.getElementById("list-slot"),
  confirmModal: document.getElementById("confirm-modal"),
  confirmText: document.getElementById("confirm-text"),
  confirmOk: document.getElementById("confirm-ok"),
  confirmCancel: document.getElementById("confirm-cancel"),
  matchCollapse: document.getElementById("match-collapse"),
  mdToggle: document.getElementById("md-view-toggle"),
  mdViewDoc: document.getElementById("md-view-doc"),
  mdViewSource: document.getElementById("md-view-source"),
  chTarget: document.getElementById("ch-target"),
  chRefresh: document.getElementById("ch-refresh"),
  chStatus: document.getElementById("ch-status"),
  chList: document.getElementById("ch-list"),
  chMore: document.getElementById("ch-more"),
};

let targets = [];
let shadow = null;
let selecting = false;
let hovered = null;
let editingId = null;
let selectedSessions = [];
let allSessions = []; // 已知会话原始列表（缓存，供排序重渲染复用）
let currentDocs = []; // 当前监控项已添加的文档（{url, selector}）
let editingDocIndex = null; // 正在编辑的文档下标；null 表示新增草稿
// 列表是独立加载项，框架不等它；到位前 renderList() 一律不画
let listLoaded = false;
// 拿不到列表时留个标记，让列表自己说失败，而不是画成「暂无监控项」跟顶栏打架
let listFailed = false;
// 后端下发，用于把默认指令预填进输入框；用户清空后由后端兜底
// 初始文案直接取自 HTML，避免同一句话在两处维护
const INITIAL = {
  matchText: el.matchText.textContent,
  selectorHint: el.selectorHint.textContent,
  hint: el.hint.textContent,
};

let defaultInstruction = "";
// 当前正在配置的地址：只在抓取成功或点选已有项时更新，
// 顶部输入框里手打但没抓取的内容不算数
let currentUrl = "";
// 当前已选选择器：只在点选候选时更新，不再走手动输入框
let currentSelector = "";
// 当前抓取页面的标题：加文档时随预览一并取回，落进文档的 name 字段，让文档列表更可读
let currentTitle = "";
// 当前抓取地址是否为 Markdown 源（后端 isMarkdown）：是则整篇监控、无需选择器
let currentIsMarkdown = false;
// 当前抓取的 Markdown 原文（isMarkdown 时非空）：渲染视图与原文视图共用，切换不重新抓取
let currentMarkdown = "";
// Markdown 源预览视图："doc"=技术文档渲染视图（默认），"source"=将被监控的原文
let mdView = "doc";

// 变更记录标签页状态：首次切到该 tab 才懒加载；刷新 / 改筛选则重置重拉
let changelogLoaded = false;
let changelogOffset = 0;
let changelogTotal = 0;
let changelogLoading = false;
const CHANGELOG_LIMIT = 20;

// 与后端 fetch.is_markdown_url 对齐：去掉片段/查询串、去末尾斜杠后看是否以 .md 结尾
function isMarkdownUrl(url) {
  if (!url) return false;
  const core = url.split("#")[0].split("?")[0].replace(/\/+$/, "");
  return core.toLowerCase().endsWith(".md");
}

/* ---------- 列表伸缩动画 ---------- */

// 列表内容增减（增删监控项、增删推送会话、切换点选候选）时，让容器高度平滑伸缩。
// 面板自身的「显隐」由 .collapse / .list-slot 的 grid 0fr↔1fr 负责，
// 这里只在面板已经展开（高度 > 0）时才接管内容高度变化，避免两套动画打架。
// 面板刚打开那一刻高度还约等于 0，直接走 grid 的显隐动画，本函数自动跳过。
function animateList(node, mutate) {
  // 取消上一次未播完的动画（含挂起的双 rAF 与 transitionend 监听），避免重入导致高度错乱。
  // 「展开更多 / 收起」是同一个按钮，连点会真触发重入，必须 cancel 掉上一次的 rAF
  if (node._resizeRAF) {
    cancelAnimationFrame(node._resizeRAF);
    node._resizeRAF = null;
  }
  if (node._resizeDone) {
    node.removeEventListener("transitionend", node._resizeDone);
    node._resizeDone = null;
  }
  // 最近的显隐容器：.list-slot（监控项列表）或 .collapse-inner（候选 / 会话面板）
  const slot = node.closest(".collapse-inner, .list-slot");
  const visible = !slot || Math.round(slot.getBoundingClientRect().height) > 0;
  const prev = node.getBoundingClientRect().height; // 渲染高度，含进行中的过渡
  mutate();
  if (!visible) return; // 面板收起中，交给 grid 显隐动画
  const next = node.scrollHeight; // 重渲染后的真实内容高度
  if (Math.abs(next - prev) < 1) return; // 高度没变，不必动
  node.style.transition = "none";
  node.style.height = `${prev}px`;
  node.style.overflow = "hidden";
  node._resizeRAF = requestAnimationFrame(() => {
    node._resizeRAF = requestAnimationFrame(() => {
      node._resizeRAF = null;
      node.style.transition = "height 0.28s ease";
      node.style.height = `${next}px`;
      const done = () => {
        node.style.height = "";
        node.style.overflow = "";
        node.style.transition = "";
        node.removeEventListener("transitionend", done);
        node._resizeDone = null;
      };
      node._resizeDone = done;
      node.addEventListener("transitionend", done);
    });
  });
}

/* ---------- 选择器生成 ---------- */

// 构建产物 hash 类/id：6+ 位十六进制且至少含一个数字，
// 否则 .facade / .decade / accede 这类纯字母（全为 hex 字符）类名会被误判成 hash
const HASH_RE = /(?=[0-9a-f]*[0-9])[0-9a-f]{6,}/;

// 与后端 _looks_stable 保持同一套规则
function isStable(sel) {
  if (/nth-child|nth-of-type/.test(sel)) return false;
  if (HASH_RE.test(sel)) return false;
  return (sel.match(/\./g) || []).length <= 2;
}

// 中间档：选择器以稳定钩子（id/class，无 nth-child/hash）开头，
// 但叶子用了 nth-child——锚定到稳定容器，比纯位置链更稳，仍会随容器内部结构变动失效
function isAnchored(sel) {
  if (!/nth-child|nth-of-type/.test(sel)) return false;
  const head = sel.split(/\s|>|~|\+/)[0];
  return isStable(head);
}

function pathOf(node, root) {
  const parts = [];
  let cur = node;
  while (cur && cur !== root && cur.nodeType === 1) {
    let part = cur.tagName.toLowerCase();
    const parent = cur.parentElement;
    if (parent) {
      const idx = Array.prototype.indexOf.call(parent.children, cur) + 1;
      part += `:nth-child(${idx})`;
    }
    parts.unshift(part);
    const joined = parts.join(" > ");
    try {
      if (root.querySelectorAll(joined).length === 1) return joined;
    } catch {
      /* 非法选择器继续向上 */
    }
    cur = parent;
  }
  return parts.join(" > ");
}

// 只数可见文本（排除 <script>/<style>/<template>），否则内联样式/脚本会虚增文本量，
// 让「整页壳层」的占比算不准、漏过拦截
function visibleTextLen(node) {
  let len = 0;
  const walker = document.createTreeWalker(node, NodeFilter.SHOW_TEXT);
  let n;
  while ((n = walker.nextNode())) {
    const p = n.parentElement;
    if (p && /^(?:script|style|template|noscript)$/i.test(p.tagName)) continue;
    len += n.nodeValue.length;
  }
  return len;
}

// 祖先含站点导航/侧栏即视为布局壳层（选了等于把导航也监控进去），跳过。
// 只认 class 含 sidebar/nav/menu 的 nav/aside；纯 toc（目录）不算壳层，保留。
function containsSiteChrome(anc) {
  for (const el of anc.querySelectorAll("nav, aside")) {
    const cls = el.getAttribute("class") || "";
    if (/sidebar|nav|menu/i.test(cls)) return true;
  }
  return false;
}

function buildCandidates(node, root) {
  const seen = new Set();
  const raw = [];
  const push = (sel) => {
    if (sel && !seen.has(sel)) {
      seen.add(sel);
      raw.push(sel);
    }
  };

  if (node.id) push(`#${node.id}`);
  // watchdoc-match 是我们给命中节点打的高亮标记类，不属于页面本身，
  // 不能当成候选选择器——否则在已高亮区域上点选会把它塞进候选列表
  for (const cls of node.classList) {
    if (cls === "watchdoc-match") continue;
    push(`.${cls}`);
  }
  push(node.tagName.toLowerCase());

  // 上溯祖先，抛出稳定钩子（.vp-doc / #app 等），让用户能选容器而非脆弱的叶子路径。
  // 只取带 id / class 的祖先——无钩子的裸 div/section 写不出稳定选择器，跳过。
  const rootLen = visibleTextLen(root) || 1;
  let anc = node.parentElement;
  while (anc && anc !== root && anc.nodeType === 1) {
    // 整页级祖先（html/body/应用壳）选了等于监控整页，跳过
    if (/^(?:html|body)$/i.test(anc.tagName)) {
      anc = anc.parentElement;
      continue;
    }
    // 含站点导航/侧栏的布局壳层（.Layout/.has-aside/#app 等）跳过，避免监控整页+导航。
    // 祖先越往上越包含导航，单调性成立，直接 break（continue 只是白扫十几遍子树）
    if (containsSiteChrome(anc)) break;
    // 整页级祖先：文本占比随上溯只增不减，单调成立，直接 break。
    // 二者都单调——一旦成立更上面的祖先必然也成立，break 行为不变、纯省扫描
    if (visibleTextLen(anc) >= rootLen * 0.9) break;
    if (anc.id && !HASH_RE.test(anc.id)) {
      const hook = `#${anc.id}`;
      push(hook);
      push(`${hook} ${pathOf(node, anc)}`);
    }
    for (const cls of anc.classList) {
      if (cls === "watchdoc-match") continue;
      if (HASH_RE.test(cls)) continue; // 构建产物 hash 类（含数字才算），随构建变化、无意义
      const hook = `.${cls}`;
      push(hook);
      push(`${hook} ${pathOf(node, anc)}`);
    }
    anc = anc.parentElement;
  }

  push(pathOf(node, root));

  // 命中多个区域的优先级最低：它会把命中的块全部拼起来，
  // 实测中 section 命中 22 个，把整站页脚都吞进来了
  return raw
    .map((selector) => {
      let count = 0;
      let hasText = false;
      try {
        const nodes = root.querySelectorAll(selector);
        count = nodes.length;
        // 监控目标抓的是文本：命中元素全都没文字的选择器没用——
        // 典型是点到图标/图片/纯装饰容器，这种候选填进去也只是监控空内容
        hasText = [...nodes].some((n) => (n.textContent || "").trim().length > 0);
      } catch {
        count = 0;
      }
      return { selector, count, stable: isStable(selector), anchored: isAnchored(selector), hasText };
    })
    .filter((item) => item.count > 0 && item.hasText)
    .sort(
      (a, b) =>
        a.count - b.count ||
        (b.stable ? 2 : b.anchored ? 1 : 0) - (a.stable ? 2 : a.anchored ? 1 : 0) ||
        a.selector.length - b.selector.length,
    );
}

// 命中数优先于稳定性：只命中一个但脆弱，也好过命中一堆把噪音拼进来
function gradeOf(item) {
  if (item.count > 1) {
    return { label: `命中 ${item.count} 处`, cls: "weak" };
  }
  if (item.stable) {
    return { label: "精确", cls: "stable" };
  }
  if (item.anchored) {
    return { label: "锚定", cls: "anchored" };
  }
  return { label: "易失效", cls: "weak" };
}

/* ---------- 预览与选取 ---------- */

function renderPreview(html) {
  el.preview.innerHTML = "";
  const inner = document.createElement("div");
  // 目标页自己的样式表会原样进来，页面级的 position:fixed（导航、侧栏）
  // 在 shadow 里按视口定位、不被 overflow 裁剪，会盖到预览框外。
  // layout 包裹让本元素成为 fixed 后代的包含块，把它们收进预览区。
  inner.style.contain = "layout";
  el.preview.appendChild(inner);
  shadow = inner.attachShadow({ mode: "open" });
  const box = document.createElement("div");
  box.innerHTML = html;
  shadow.appendChild(box);
  // 命中高亮的样式：带 !important，否则会被页面自带的内联样式盖掉。
  // 用 var(--accent) 而非写死颜色——自定义属性可以穿透 shadow 边界继承进来，
  // 深浅色主题切换时高亮颜色会跟着变。
  // 底色那两行：只描边时，元素边界常被相邻元素盖住看不出来，加半透明蒙版才看得出范围。
  // 先给一个写死的 rgba 兜底，支持 color-mix 的浏览器再用主题色覆盖。
  const style = document.createElement("style");
  // MD_CSS 是 Markdown 文档视图样式：文档级样式表穿不进 shadow 边界，必须随预览一并注入
  style.textContent =
    MD_CSS +
    ".watchdoc-match{outline:2px solid var(--accent,#1d9e75)!important;" +
    "outline-offset:1px;" +
    "background:rgba(29,158,117,.18)!important;" +
    "background:color-mix(in srgb,var(--accent,#1d9e75) 22%,transparent)!important;}";
  shadow.appendChild(style);
  shadow.addEventListener("mouseover", onHover);
  shadow.addEventListener("click", onClick, true);
}

/* ---------- Markdown 源预览 ---------- */

// 技术文档渲染视图 / 原文视图切换：两份视图都由已抓到的 currentMarkdown 本地生成，
// 不重新请求后端。原文视图展示的是归一化前将被监控的文本，与后端快照一致。
function renderMdPreview() {
  renderPreview(
    mdView === "source" ? mdSourceHtml(currentMarkdown) : renderMarkdown(currentMarkdown),
  );
  syncMdToggle();
}

function syncMdToggle() {
  const on = currentIsMarkdown && !!currentMarkdown;
  el.mdToggle.hidden = !on;
  el.mdViewDoc.classList.toggle("on", mdView === "doc");
  el.mdViewSource.classList.toggle("on", mdView === "source");
}

// 把选择器命中的元素在预览里圈出来，让人一眼看出有没有点对。
// 选错的代价是「下次检查才发现抓错了东西」，远比多点一下严重。
function highlightMatches(selector) {
  if (!shadow) {
    el.selectorHint.textContent = "先抓取页面才能预览命中情况";
    return;
  }
  for (const node of shadow.querySelectorAll(".watchdoc-match")) {
    node.classList.remove("watchdoc-match");
  }
  if (!selector) {
    el.selectorHint.textContent = "尚未选择选择器，请点选一个候选区域";
    el.matchMeta.textContent = "";
    el.matchText.textContent = "抓取页面后，这里显示选择器实际会监控到的全文";
    el.matchCollapse.classList.remove("open");
    return;
  }

  let nodes;
  try {
    nodes = [...shadow.querySelectorAll(selector)];
  } catch {
    el.selectorHint.textContent = "选择器写法无效";
    el.matchMeta.textContent = "";
    el.matchText.textContent = "（选择器写法无效）";
    el.matchCollapse.classList.remove("open");
    return;
  }
  if (!nodes.length) {
    el.selectorHint.textContent = "没有命中任何元素";
    el.matchMeta.textContent = "";
    el.matchText.textContent = "";
    el.matchCollapse.classList.remove("open");
    return;
  }

  for (const node of nodes) node.classList.add("watchdoc-match");
  nodes[0].scrollIntoView({ block: "center" });
  // 后端是把所有命中元素的 HTML 拼在一起再转 Markdown，所以这里也全部拼起来，
  // 显示的才是真正会被监控的内容
  const full = nodes.map((node) => (node.textContent || "").trim()).join("\n\n");
  el.matchText.textContent = full || "（命中元素没有文本内容）";
  el.matchMeta.textContent = `命中 ${nodes.length} 处 · ${full.length} 字符`;
  el.selectorHint.textContent = `命中 ${nodes.length} 处，已在预览中高亮`;
  el.matchCollapse.classList.add("open");
}

function onHover(event) {
  if (!selecting) return;
  if (hovered) hovered.style.outline = "";
  hovered = event.target;
  if (hovered instanceof HTMLElement) {
    hovered.style.outline = "2px solid #1d9e75";
  }
}

function onClick(event) {
  // 预览内的链接不跳转：沙箱 iframe 被导航会把配置页本身换掉，原文视图可核对地址
  const anchor = event.target instanceof Element ? event.target.closest("a") : null;
  if (anchor) event.preventDefault();
  if (!selecting) return;
  event.preventDefault();
  event.stopPropagation();
  selecting = false;
  el.pick.textContent = "选取区域";
  const node = event.target;
  if (!(node instanceof HTMLElement)) return;

  const root = shadow;
  const list = buildCandidates(node, root);
  el.pickEmpty.style.display = "none";

  // 候选列表增减（点不同元素 / 候选被「无文本」过滤掉）时平滑伸缩
  const VISIBLE = 5;
  animateList(el.candidates, () => {
    el.candidates.innerHTML = "";
    el.candidates.classList.remove("expanded"); // 每次新选都回到折叠态

    list.forEach((item, i) => {
      const grade = gradeOf(item);
      const li = document.createElement("li");
      if (i >= VISIBLE) li.classList.add("cand-extra"); // 超出前 5 条的候选先藏起
      const tag = document.createElement("span");
      tag.className = `tag ${grade.cls}`;
      tag.textContent = grade.label;
      const code = document.createElement("code");
      code.textContent = item.selector;
      const meta = document.createElement("span");
      meta.className = "sel";
      meta.textContent = item.count === 1 ? "命中 1" : `共 ${item.count}`;
      li.append(tag, code, meta);
      li.addEventListener("click", () => {
        currentSelector = item.selector;
        // 选中区域即解锁「保存文档」：按钮变灰是为了引导先点选一个区域
        el.saveDoc.disabled = false;
        highlightMatches(item.selector);
        for (const other of el.candidates.children) other.style.borderColor = "";
        li.style.borderColor = "var(--accent)";
      });
      el.candidates.appendChild(li);
    });

    // 候选多时折叠，避免列表刷屏；展开/收起也走动画，不硬跳
    if (list.length > VISIBLE) {
      const more = document.createElement("button");
      more.type = "button";
      more.className = "more-btn";
      more.textContent = `展开更多（${list.length - VISIBLE}）`;
      more.addEventListener("click", () => {
        animateList(el.candidates, () => {
          const on = el.candidates.classList.toggle("expanded");
          more.textContent = on ? "收起" : `展开更多（${list.length - VISIBLE}）`;
        });
      });
      el.candidates.appendChild(more);
    }
  });

  if (list.length === 0) {
    // 候选全被「无文本」过滤掉（点到图标/图片/装饰容器等），给一句说明，
    // 否则列表空着却仍提示「挑一个精确候选」会误导
    el.hint.textContent = `已选中 <${node.tagName.toLowerCase()}>，该元素没有文本内容，无法作为监控目标；请点选带文字的区域。`;
  } else {
    const best = list[0];
    const advice =
      best && best.count > 1
        ? "所有候选都会命中多个区域，选中的话这些块会被拼在一起，容易混入导航或页脚。"
        : "挑一个标着「精确」的候选填入右侧的选择器。";
    el.hint.textContent = `已选中 <${node.tagName.toLowerCase()}>，${advice}`;
  }
}

/* ---------- 推送会话 ---------- */

function renderSessionChips() {
  // 增删推送会话时，会话面板里的 chip 列表平滑伸缩
  animateList(el.sessionChips, () => {
    el.sessionChips.innerHTML = "";
    if (!selectedSessions.length) {
      const empty = document.createElement("span");
      empty.className = "muted small";
      empty.textContent = "未配置推送会话";
      el.sessionChips.appendChild(empty);
      return;
    }
    selectedSessions.forEach((umo, index) => {
      const chip = document.createElement("span");
      chip.className = "chip";
      chip.textContent = umo;
      const close = document.createElement("button");
      close.className = "chip-close";
      close.textContent = "×";
      close.title = "移除";
      close.addEventListener("click", () => {
        selectedSessions.splice(index, 1);
        renderSessionChips();
      });
      chip.appendChild(close);
      el.sessionChips.appendChild(chip);
    });
  });
}

function addSession(umo) {
  const value = String(umo || "").trim();
  if (!value || selectedSessions.includes(value)) return;
  selectedSessions.push(value);
  renderSessionChips();
}

// 被其它监控项使用的会话置顶：从下拉里更快挑到共享会话
function usedByOtherItems() {
  const used = new Set();
  for (const t of targets) {
    if (t.id && t.id === editingId) continue; // 当前正在编辑的项自身会话不入「其它」
    for (const s of t.sessions || []) used.add(s);
  }
  return used;
}

// 渲染下拉：被其它项使用的排前面，组内稳定保持原顺序
function renderSessionOptions() {
  const select = el.sessionSelect;
  select.innerHTML = "";
  if (!allSessions.length) {
    const loading = document.createElement("option");
    loading.value = "";
    loading.textContent = "（会话列表加载中…）";
    select.appendChild(loading);
    return;
  }
  const used = usedByOtherItems();
  const placeholder = document.createElement("option");
  placeholder.value = "";
  placeholder.textContent = allSessions.length ? "选择会话…" : "暂无已知会话";
  select.appendChild(placeholder);
  const sorted = [...allSessions].sort((a, b) => {
    const ra = used.has(a.umo) ? 0 : 1;
    const rb = used.has(b.umo) ? 0 : 1;
    return ra - rb;
  });
  for (const item of sorted) {
    const option = document.createElement("option");
    option.value = item.umo;
    option.textContent = item.platform ? `${item.platform} · ${item.umo}` : item.umo;
    select.appendChild(option);
  }
}

async function loadSessions() {
  try {
    const data = await bridge.apiGet("sessions");
    allSessions = data.sessions || [];
    renderSessionOptions();
  } catch (error) {
    setStatus(`会话列表加载失败：${error.message}`, "error");
  }
}

/* ---------- 监控项 ---------- */

function renderList() {
  // 数据没到之前列表保持收起，别先渲染出「暂无监控项」再被真实数据顶掉
  if (!listLoaded) return;
  // 增删监控项、切换编辑高亮时，列表高度平滑伸缩；
  // 面板刚展开（loadTargets 里 .open 后立刻调用）那次高度还≈0，本函数会自动跳过，交给 grid 显隐动画
  animateList(el.list, () => {
    el.list.innerHTML = "";
    if (listFailed || !targets.length) {
      const empty = document.createElement("li");
      // 失败和真空是两回事：真空说「没有」，失败要说「没拿到」，否则和顶栏的报错对不上
      empty.className = listFailed ? "empty fail" : "empty";
      empty.textContent = listFailed ? "加载失败，请刷新页面重试" : "暂无监控项";
      el.list.appendChild(empty);
      return;
    }
    targets.forEach((item) => {
      const li = document.createElement("li");
      if (item.id && item.id === editingId) li.classList.add("current");

      const top = document.createElement("div");
      top.className = "top";

      const on = item.enabled !== false;
      const state = document.createElement("span");
      state.className = `tag ${on ? "stable" : "weak"}`;
      state.textContent = on ? "启用" : "停用";

      const name = document.createElement("span");
      name.className = "name";
      name.textContent = item.name || item.id;

      const del = document.createElement("button");
      del.className = "remove";
      del.textContent = "删除";
      del.addEventListener("click", (event) => {
        event.stopPropagation(); // 否则会冒泡到 li，把刚删掉的项又填回表单
        const name = item.name || item.id;
        openConfirm(`确认删除监控项「${name}」？删除后不可恢复。`, () => {
          const i = targets.findIndex((t) => t.id === item.id);
          if (i >= 0) targets.splice(i, 1);
          if (editingId === item.id) {
            editingId = null;
            setFormMode("");
          }
          persist({ successMsg: `已删除监控项「${name}」` });
        });
      });

      top.append(state, name, del);

      const sel = document.createElement("span");
      sel.className = "sel";
      const docCount = (item.documents || []).length || (item.url ? 1 : 0);
      const pushCount = (item.sessions || []).length;
      sel.textContent = `${docCount} 篇文档 · 推送 ${pushCount} 个会话`;

      li.addEventListener("click", () => {
        // 选中监控项只填表单与文档列表，不自动抓取；
        // 抓取留给点具体的文档行（进入编辑）时按需触发
        fillForm(item);
      });
      li.append(top, sel);
      el.list.appendChild(li);
    });
  });
}

// 标题和次按钮随状态切换，让「现在是在编辑还是新建」一眼可见。
// 两个状态的按钮文案都保持两个字，切换时按钮宽度不会跳动。
function setFormMode(label) {
  el.formTitle.textContent = label ? `编辑：${label}` : "新建监控项";
  el.reset.textContent = label ? "放弃" : "清空";
}

function fillForm(item) {
  editingId = item.id || null;
  // 兼容旧版单 url：没有 documents 时退化为单文档
  currentDocs = (item.documents || [])
    .map((d) => ({ url: String(d.url || ""), selector: String(d.selector || ""), name: String(d.name || "") }))
    .filter((d) => d.url);
  if (!currentDocs.length && item.url) {
    currentDocs = [{ url: item.url, selector: item.selector || "", name: "" }];
  }
  editingDocIndex = null; // 选中监控项不默认进入任何文档的编辑态，高亮留给点具体文档行时再出现
  el.name.value = item.name || "";
  el.instruction.value = item.instruction || defaultInstruction;
  el.enabled.checked = item.enabled !== false;
  selectedSessions = [...(item.sessions || [])];
  renderSessionChips();
  setFormMode(item.name || item.id || "");
  renderSessionOptions(); // 切换编辑项时，置顶集合随「当前项」变化
  renderDocList(); // 仅渲染文档列表（不默认高亮任何项），不自动抓取预览
  // 选中监控项即展开表单面板（不再依赖自动抓取触发 showForm）；
  // 预览/候选/命中面板保持未加载态，避免展示上一次抓取的残留内容误导
  el.preview.innerHTML = "";
  currentIsMarkdown = false;
  currentMarkdown = "";
  mdView = "doc";
  syncMdToggle();
  el.pickCollapse.classList.remove("open");
  el.matchCollapse.classList.remove("open");
  showForm();
  renderList();
  // 载入监控项后补抓缺标题文档的页面标题（历史/旧版迁移项没有 name，只能退化成网址）；
  // 不阻塞首屏，也不要求用户手动重存即可让列表可读
  backfillDocTitles();
}

// 默认文案只有从后端拿到之后才存在，所以抓取成功、新建两种时机都要补一次
function ensureInstructionDefault() {
  if (!el.instruction.value.trim()) el.instruction.value = defaultInstruction;
}

// 表单面板启动后是隐藏的，只有抓到页面才露出来。默认指令要等一次接口往返，
// 所以放在「露出来之前」补——用户第一眼看到指令框时它就已经有值，
// 不会先空着、过一会儿才被填上
function showForm() {
  ensureInstructionDefault();
  el.formCollapse.classList.add("open");
}

// 清空到「刚打开页面」的样子：地址栏、预览、命中内容、选择器候选一并清掉。
// 只在启动和「放弃 / 清空」时用——抓取成功后只补默认值，不碰这些
function resetPage() {
  editingId = null;
  currentUrl = "";
  currentDocs = [];
  editingDocIndex = null;
  selecting = false;
  hovered = null;
  shadow = null;
  el.preview.innerHTML = "";
  el.url.value = "";
  el.pick.disabled = true;
  el.pick.textContent = "选取区域";
  currentIsMarkdown = false;
  currentMarkdown = "";
  mdView = "doc";
  setStatus("");
  el.hint.textContent = INITIAL.hint;
  el.pickEmpty.style.display = "";
  el.candidates.innerHTML = "";
  el.matchText.textContent = INITIAL.matchText;
  el.matchMeta.textContent = "";
  el.selectorHint.textContent = INITIAL.selectorHint;
  el.pickCollapse.classList.remove("open");
  el.formCollapse.classList.remove("open");
  el.matchCollapse.classList.remove("open");
  el.name.value = "";
  // 地址也一起清掉：没有正在配置的页面时保存会被拦住，
  // 不会留下「同地址、空选择器」的重复条目
  currentSelector = "";
  el.saveDoc.disabled = true; // 回到初始态：没有选中区域，按钮变灰
  // 启动时这里 defaultInstruction 还是空的（要等一次接口往返），但表单面板此刻
  // 是隐藏的，露出之前 showForm() 会补上，用户看不到中间的空框
  el.instruction.value = defaultInstruction;
  el.enabled.checked = true;
  selectedSessions = [];
  renderSessionChips();
  setFormMode("");
  renderSessionOptions(); // 回到「新建」：无当前项，所有被用会话都置顶
  renderDocList();
  syncMdToggle();
  renderList();
}

// 把当前表单草稿并入 currentDocs；editingDocIndex 决定是更新还是追加
function commitDraft() {
  const url = el.url.value.trim();
  if (!url) return;
  const selector = currentSelector.trim();
  const entry = { url, selector, name: currentTitle };
  if (editingDocIndex !== null && currentDocs[editingDocIndex]) {
    currentDocs[editingDocIndex] = entry;
  } else if (selector && !currentDocs.some((d) => d.url === url)) {
    // 选择器为必填：未点选候选的新文档不入列表，避免留下空选择器条目
    currentDocs.push(entry);
  }
  renderDocList();
}

// 把 currentDocs[editingDocIndex]（或空草稿）填进表单字段，并抓取预览
function loadDraftDoc() {
  const doc = editingDocIndex !== null ? currentDocs[editingDocIndex] : null;
  const url = doc ? doc.url : "";
  el.url.value = url;
  currentSelector = doc ? doc.selector : "";
  currentTitle = doc ? (doc.name || "") : "";
  // 编辑已经有选择器的旧文档时保持按钮可用；空草稿（新增首篇）则变灰，引导先点选
  el.saveDoc.disabled = !doc || !doc.selector;
  currentUrl = url;
  if (url) {
    doFetch(url);
  } else {
    el.preview.innerHTML = "";
    currentIsMarkdown = false;
    currentMarkdown = "";
    mdView = "doc";
    syncMdToggle();
    el.pickCollapse.classList.remove("open");
  }
  renderDocList();
}

// 「新增文档」按钮：进入新增草稿态，清掉当前正在配置的地址 / 预览 / 候选 / 已选选择器，
// 聚焦顶部地址输入，让用户直接输入新网址抓取。只动文档草稿，不动名称、推送会话等表单其余字段
function startNewDoc() {
  editingDocIndex = null;
  currentUrl = "";
  currentSelector = "";
  currentTitle = "";
  el.saveDoc.disabled = true; // 未选区域前按钮保持灰
  el.url.value = "";
  el.preview.innerHTML = "";
  currentIsMarkdown = false;
  currentMarkdown = "";
  mdView = "doc";
  syncMdToggle();
  animateList(el.candidates, () => {
    el.candidates.innerHTML = "";
  });
  el.pickEmpty.style.display = "";
  el.hint.textContent = INITIAL.hint;
  el.selectorHint.textContent = INITIAL.selectorHint;
  el.pickCollapse.classList.remove("open");
  el.matchCollapse.classList.remove("open");
  el.url.focus();
  // 进入新增草稿态后重渲染文档列表，清掉刚才正在编辑条目的高亮
  renderDocList();
  setStatus("输入新文档地址并抓取，然后点选区域");
}

// 从「选择器候选」面板保存当前文档：把正在配置的地址 + 已选选择器并入子列表，
// 然后清空地址栏 / 预览 / 候选，回到「新增」草稿态，方便连续添加多篇
function saveCurrentDoc() {
  const url = currentUrl.trim();
  if (!url) return setStatus("先抓取并（可选）选取区域，再保存文档", "warn");
  const entry = { url, selector: currentSelector.trim(), name: currentTitle };
  if (editingDocIndex !== null && currentDocs[editingDocIndex]) {
    currentDocs[editingDocIndex] = entry;
  } else if (!currentDocs.some((d) => d.url === url)) {
    currentDocs.push(entry);
  }
  // 保存即退出编辑态：先把高亮索引清空再渲染，避免刚存好的条目还顶着「正在编辑」高亮
  editingDocIndex = null;
  renderDocList();
  // 清空：地址栏、预览、选择器候选、当前选择，回到「新增」草稿态
  el.url.value = "";
  currentUrl = "";
  currentSelector = "";
  currentTitle = "";
  el.saveDoc.disabled = true; // 已无选中区域，按钮重新变灰，引导先点选
  el.preview.innerHTML = "";
  currentMarkdown = "";
  mdView = "doc";
  syncMdToggle();
  animateList(el.candidates, () => {
    el.candidates.innerHTML = "";
  });
  el.pickEmpty.style.display = "";
  el.hint.textContent = INITIAL.hint;
  el.selectorHint.textContent = INITIAL.selectorHint;
  el.pickCollapse.classList.remove("open");
  // 保存文档后命中内容面板一并收起：刚存完当前区域，下一轮才是新文档的命中
  el.matchCollapse.classList.remove("open");
  setStatus("文档已保存", "success");
}

// 渲染「已添加文档」列表，支持编辑 / 移除
// 只剥冗余的 http(s):// 协议头、保留域名，短网址也能一眼看出来自哪个站；
// 路径过长时由 .doc-url 的 CSS 在开头加省略号（保留末尾更具区分度）
function shortUrl(url) {
  if (!url) return "—";
  return url.replace(/^https?:\/\//i, "") || url;
}

function renderDocList() {
  // 没有已添加文档时，保存监控项按钮一并变灰（与「保存文档需先选区域」同源引导）；
  // 必须放在空列表提前 return 之前，否则删掉唯一文档后按钮状态不刷新
  el.save.disabled = currentDocs.length === 0;
  el.docList.innerHTML = "";
  if (!currentDocs.length) {
    const empty = document.createElement("li");
    empty.className = "muted small";
    empty.textContent = "尚未添加文档";
    el.docList.appendChild(empty);
    return;
  }
  currentDocs.forEach((doc, idx) => {
    const li = document.createElement("li");
    li.className = "doc-item" + (idx === editingDocIndex ? " current" : "");
    // 序号单独成 span（非 rtl），避免路径溢出时把序号也裁掉
    const idxLabel = document.createElement("span");
    idxLabel.className = "doc-index";
    idxLabel.textContent = `${idx + 1}.`;
    // 第一行：标题（主标识）+ 选择器；第二行：完整 URL（悬浮看全称）。
    // 标题优先用抓回的页面标题（文档 name），没有时退化为短网址，保证列表始终可读
    const titleSpan = document.createElement("span");
    titleSpan.className = "doc-title";
    titleSpan.textContent = doc.name ? doc.name : shortUrl(doc.url);
    titleSpan.title = doc.name || "";
    const selSpan = document.createElement("span");
    selSpan.className = "doc-selector";
    selSpan.textContent = doc.selector
      ? doc.selector
      : isMarkdownUrl(doc.url)
        ? "整篇（Markdown）"
        : "（未选区域）";
    selSpan.title = doc.selector || (isMarkdownUrl(doc.url) ? "整篇监控" : "");
    const urlSpan = document.createElement("span");
    urlSpan.className = "doc-url";
    urlSpan.textContent = shortUrl(doc.url);
    urlSpan.title = doc.url; // 悬浮显示完整链接
    // 点整行即进入该文档的编辑（抓取预览 + 填候选），不再单列「编辑」按钮
    li.addEventListener("click", () => {
      editingDocIndex = idx;
      loadDraftDoc();
    });
    const del = document.createElement("button");
    del.className = "doc-del";
    del.type = "button";
    del.textContent = "移除";
    del.addEventListener("click", (e) => {
      e.stopPropagation();
      removeDoc(idx, li);
    });
    li.appendChild(idxLabel);
    li.appendChild(titleSpan);
    li.appendChild(selSpan);
    li.appendChild(urlSpan);
    li.appendChild(del);
    el.docList.appendChild(li);
  });
}

// 文档缺标题（旧版单文档迁移项、或早于「自动抓标题」功能保存的项）时，列表只能退化成网址。
// 载入监控项后异步补抓每篇文档的页面标题回填：不阻塞首屏渲染，也让历史项无需用户手动重存
// 即可显示可读标题。只补「没有 name」的文档，已有标题的不动；回填后同步回全局 targets 并静默保存，
// 使标题落盘、下次加载直接读缓存。editingId 在抓取期间若被切走则放弃同步，避免污染其它项。
async function backfillDocTitles() {
  if (!editingId) return;
  const myId = editingId;
  const pending = currentDocs.filter((d) => d && d.url && !d.name);
  if (!pending.length) return;
  let changed = false;
  try {
    await Promise.all(
      pending.map(async (doc) => {
        try {
          const data = await bridge.apiGet("preview", { url: doc.url });
          if (data && data.title) {
            doc.name = data.title;
            changed = true;
          }
        } catch (_) {
          /* 单篇失败不影响其余 */
        }
      }),
    );
    // 没有任何标题回填成功时直接返回：抓不回标题的站（需 JS 渲染 / 抓取失败）
    // 若照常写盘，下次载入该项仍无 name、会继续重抓重写，等于每次白抓白写
    if (!changed) return;
    if (editingId === myId) renderDocList();
    // 同步回全局 targets 对应项，再静默保存，让标题落盘
    const idx = targets.findIndex((t) => t.id === myId);
    if (idx >= 0) {
      targets[idx].documents = currentDocs.map((d) => ({
        url: d.url,
        selector: d.selector,
        name: d.name || "",
      }));
    }
    if (editingId === myId) await persist({ silent: true });
  } catch (_) {
    /* 回填失败不阻塞使用 */
  }
}

// 移除一篇文档：先弹确认框（与监控项删除同一套模态），确认后再把该行收缩到 0 高度、
// 淡出，动画结束才真正从 currentDocs 删除并重渲染，避免「啪」一下硬消失
function removeDoc(idx, li) {
  const url = currentDocs[idx] ? currentDocs[idx].url : "";
  openConfirm(`确认移除文档「${shortUrl(url)}」？`, () => {
    const finish = () => {
      currentDocs.splice(idx, 1);
      if (editingDocIndex === idx) editingDocIndex = null;
      else if (editingDocIndex > idx) editingDocIndex--;
      loadDraftDoc();
    };
    if (!li) return finish();
    const h = li.getBoundingClientRect().height;
    li.style.transition = "none";
    li.style.height = `${h}px`;
    li.style.overflow = "hidden";
    requestAnimationFrame(() => {
      li.style.transition =
        "height 0.2s ease, opacity 0.2s ease, margin 0.2s ease, padding 0.2s ease";
      li.style.height = "0";
      li.style.opacity = "0";
      li.style.marginTop = "0";
      li.style.marginBottom = "0";
      li.style.paddingTop = "0";
      li.style.paddingBottom = "0";
      const done = () => {
        li.removeEventListener("transitionend", done);
        finish();
      };
      li.addEventListener("transitionend", done);
    });
  });
}

function slugify(url) {
  try {
    const u = new URL(url);
    return (u.hostname + u.pathname)
      .replace(/[^a-zA-Z0-9]+/g, "-")
      .replace(/^-|-$/g, "")
      .toLowerCase()
      .slice(0, 80);
  } catch {
    return "target";
  }
}

// 标识不再让用户填，只能从网址推导。同一站点下的长路径很可能撞名
// （同目录的文档前缀一大段都一样），撞了就加序号，否则后建的那条会
// 静默覆盖前一条——两者共用同一个快照文件，其中一条相当于白配了。
function nextId(url) {
  const base = slugify(url);
  let candidate = base;
  let suffix = 2;
  while (targets.some((item) => item.id === candidate)) {
    candidate = `${base}-${suffix++}`;
  }
  return candidate;
}

async function persist(opts = {}) {
  // 兼容旧版单 url 配置：保存（含删除监控项）时把 url 一次性收成 documents 结构。
  // 否则列表里残留的旧格式项会因缺 documents 被后端拒，导致连「删除」都存不下来。
  // 这正对应「由面板保存时转成 documents 结构」的迁移约定，且只在保存时机发生、不碰存储层。
  const payload = {
    targets: targets.map((t) => {
      if (Array.isArray(t.documents) && t.documents.length) return t;
      const { url, selector, ...rest } = t;
      const trimmedUrl = String(url || "").trim();
      if (!trimmedUrl) return t;
      return { ...rest, documents: [{ url: trimmedUrl, selector: String(selector || "").trim() }] };
    }),
  };
  try {
    await bridge.apiPost("targets", payload);
    // 删除操作传 successMsg 覆盖通用「配置已保存」，让右上角状态区分保存与删除；
    // 二者都在同一 #status（页头右上角），不另造通知组件。
    // silent（后台回填）时跳过整表重建与任何状态提示：用户没点按钮却看到报错会很莫名其妙，
    // 而且回填自身会重试，不需要用成功 / 失败文案打扰
    if (!opts.silent) {
      renderList();
      setStatus(opts.successMsg || "配置已保存", "success");
    }
  } catch (error) {
    if (!opts.silent) setStatus(`保存失败：${error.message}`, "error");
  }
}

function setStatus(text, type) {
  el.status.textContent = text;
  // type: "error" | "warn" | "success"（省略则为中性灰）；失败与校验不通过用提醒色，
  // 让右上角状态一眼可辨，不必到表单里找问题
  el.status.className = type ? `status ${type}` : "status";
}

// 复制到剪贴板：iframe 内 navigator.clipboard 可能受限或挂起（页面未聚焦时
// writeText 的 promise 既不 resolve 也不 reject），故加超时，超时就走 execCommand 回退，
// 保证 copyText 一定能返回结果、不会被卡住。
async function copyText(text) {
  const withTimeout = (p, ms) =>
    Promise.race([
      p,
      new Promise((_, reject) => setTimeout(() => reject(new Error("clipboard timeout")), ms)),
    ]);
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await withTimeout(navigator.clipboard.writeText(text), 800);
      return true;
    }
  } catch (e) {
    // 落到下面的回退路径
  }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.position = "fixed";
    ta.style.top = "-9999px";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    ta.setSelectionRange(0, ta.value.length);
    const ok = document.execCommand("copy");
    document.body.removeChild(ta);
    return ok;
  } catch (e) {
    return false;
  }
}

// 注：复制反馈不再使用浮层弹窗（showToast 已移除），改为按钮内联反馈，见下方 copy 处理器。

// 删除确认模态框：页面内自建 UI，不依赖原生 confirm（沙箱 iframe 无 allow-modals，会被拦截）。
// 每次打开时绑定确定/取消/背景点击/ESC 监听，关闭时一并解绑，避免监听器泄漏
function openConfirm(message, onConfirm) {
  el.confirmText.textContent = message;
  el.confirmModal.classList.add("open");
  el.confirmCancel.focus();

  const close = () => {
    el.confirmModal.classList.remove("open");
    el.confirmOk.removeEventListener("click", onOk);
    el.confirmCancel.removeEventListener("click", onCancel);
    el.confirmModal.removeEventListener("click", onBackdrop);
    document.removeEventListener("keydown", onKey);
  };
  const onOk = () => {
    close();
    onConfirm();
  };
  const onCancel = () => close();
  const onBackdrop = (event) => {
    if (event.target === el.confirmModal) onCancel();
  };
  const onKey = (event) => {
    if (event.key === "Escape") onCancel();
  };

  el.confirmOk.addEventListener("click", onOk);
  el.confirmCancel.addEventListener("click", onCancel);
  el.confirmModal.addEventListener("click", onBackdrop);
  document.addEventListener("keydown", onKey);
}

// 抓取是真实网络请求，后端超时上限 30s，光靠顶栏一行字撑不住。
// 遮罩盖住旧预览，抓取完再淡出，新内容就是淡入而不是硬弹出来
function setPreviewLoading(on) {
  el.previewLoading.classList.toggle("on", on);
  el.fetch.disabled = on;
  el.pick.disabled = on || !shadow;
}

/* ---------- 事件绑定 ---------- */

// 预览里目标页常带外部 <link rel=stylesheet>，shadow DOM 中它们是异步加载的，
// 首帧往往还没套上样式就被画出来，于是出现「先一帧裸布局、再闪到终态」的闪动。
// 等这些样式表（及字体）真正就绪再淡入，才能消掉这帧。
function whenLinkReady(link) {
  if (link.sheet) return Promise.resolve();
  return new Promise((resolve) => {
    link.addEventListener("load", resolve, { once: true });
    link.addEventListener("error", resolve, { once: true });
  });
}

async function whenPreviewStyled(root) {
  // 用 ~= 而非 =：很多站点（如 VitePress）主样式表写成 rel="preload stylesheet"，
  // 精确匹配 rel="stylesheet" 会漏掉它，导致关键布局 CSS 没被等待、提前淡入就闪裸布局
  const links = [...root.querySelectorAll('link[rel~="stylesheet"]')];
  await Promise.all(links.map(whenLinkReady));
  if (document.fonts?.ready) {
    try {
      await document.fonts.ready;
    } catch {
      // 字体就绪失败不影响淡入，忽略
    }
  }
}

function withTimeout(promise, ms) {
  return Promise.race([promise, new Promise((resolve) => setTimeout(resolve, ms))]);
}

async function doFetch(url) {
  if (!url) return setStatus("请先填写网址", "warn");
  setStatus("抓取中…");
  setPreviewLoading(true);
  // 渲染期间先把预览隐掉：大文档同步建 shadow DOM 会整块重绘，直接显示会闪一下
  el.preview.style.opacity = "0";
  try {
    const data = await bridge.apiGet("preview", { url });
    currentIsMarkdown = !!(data && data.isMarkdown);
    currentMarkdown = currentIsMarkdown ? String((data && data.markdown) || "") : "";
    if (currentIsMarkdown && currentMarkdown) {
      // Markdown 源：默认以「技术文档」版式渲染，可切「原文」核对将被监控的文本
      mdView = "doc";
      renderMdPreview();
    } else {
      renderPreview(data.html);
    }
    syncMdToggle();
    // 新抓的页面与上一页无关：清掉上一轮点选区留下的候选、空提示复位、提示语回初始，
    // 否则换链接再抓，旧候选仍挂在列表、空提示被永久隐藏，误导用户以为还能用
    // 候选面板此刻可能正开着（上一轮点选过），裸清会「啪」地空掉——包进 animateList 收起过渡
    animateList(el.candidates, () => {
      el.candidates.innerHTML = "";
    });
    el.pickEmpty.style.display = "";
    el.hint.textContent = INITIAL.hint;
    el.url.value = url;
    currentUrl = url;
    currentTitle = (data && data.title) || "";
    // 抓取了与「正在编辑的文档」不同的网址，说明要新增一篇而非覆盖原文档：
    // 退出编辑态，saveCurrentDoc 才会走追加分支，否则编辑监控项时无法新增文档
    if (editingDocIndex !== null && currentDocs[editingDocIndex] && currentDocs[editingDocIndex].url !== url) {
      editingDocIndex = null;
    }
    if (currentIsMarkdown) {
      // Markdown 源：整篇监控，无需选区域，直接解锁保存
      currentSelector = "";
      el.pick.disabled = true;
      el.selectorHint.textContent = "Markdown 源：已自动整篇监控，无需选取区域";
      el.matchMeta.textContent = "";
      el.matchText.textContent = "Markdown 原文即监控内容（点预览右上角「原文」可查看）";
      el.matchCollapse.classList.remove("open");
      // 保存文档按钮位於「选择器候选」面板内：Markdown 虽无需选区，仍需它把当前
      // 文档加入列表，故保持该面板展开；同时隐藏与选区无关的空提示与候选，避免误导
      el.pickCollapse.classList.add("open");
      el.pickEmpty.style.display = "none";
      el.candidates.innerHTML = "";
      el.saveDoc.disabled = false;
      el.saveDoc.title = "整篇 Markdown 源，无需选区，点击保存文档";
      el.hint.textContent =
        "Markdown 源已按技术文档渲染；监控的是整篇原文，点预览右上角可切到「原文」核对。";
      setStatus("已加载 Markdown 源（整篇监控，无需选区）", "success");
    } else {
      highlightMatches(currentSelector.trim());
      el.pick.disabled = false;
      // 复位 Markdown 分支改过的提示文案，避免切回 HTML 源后残留「整篇 Markdown」措辞
      el.saveDoc.title = "先选取一个区域（点选候选）再保存文档";
      // 没抓到页面就无从选区域、也无从判断监控什么，这两块先不露出来
      el.pickCollapse.classList.add("open");
      if (!data.textLength || data.textLength < 500) {
        setStatus("抓到的正文很少，该页面可能需要 JS 渲染，无法可视化选取", "warn");
      } else {
        setStatus(`已加载（正文 ${data.textLength} 字符）`);
      }
      // 后端静默探到官方 .md 源：直接在右上角状态栏提示改用 .md
      // （不向会话发消息、不开额外横幅）——抓取即提示，用户手动改地址即可
      if (data && data.mdSource && data.mdSource.url) {
        setStatus(
          `检测到官方 Markdown 源：${data.mdSource.url}，建议改成它以获得更稳定的监控`,
          "warn"
        );
      }
    }
    showForm();
    // 等外部样式表/字体真正就绪再淡入（超时兜底，避免样式卡死时一直转圈）；
    // 等待期间 spinner 仍盖着隐掉的预览，用户看到的是正常的加载态
    await withTimeout(whenPreviewStyled(shadow), 2000);
    setPreviewLoading(false);
    // setPreviewLoading(false) 会按 !shadow 重新启用「选取区域」；Markdown 源无需选区，置回禁用
    if (currentIsMarkdown) el.pick.disabled = true;
    // 双 rAF：先保证有一次 opacity:0 的绘制，否则浏览器可能把「置 0/置 1」合并成一次提交而看不到过渡
    await new Promise((resolve) =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)),
    );
    el.preview.style.opacity = "1";
  } catch (error) {
    setPreviewLoading(false);
    el.preview.style.opacity = "1";
    setStatus(`抓取失败：${error.message}`, "error");
  }
}

el.fetch.addEventListener("click", () => doFetch(el.url.value.trim()));
// 地址栏回车即抓取，省去鼠标点按钮
el.url.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    const url = el.url.value.trim();
    if (url) doFetch(url);
  }
});

el.saveDoc.addEventListener("click", saveCurrentDoc);
el.addDoc.addEventListener("click", startNewDoc);

// Markdown 源视图切换：渲染 / 原文，两份视图都从已抓到的原文本地生成，不重新请求
el.mdViewDoc.addEventListener("click", () => {
  if (currentIsMarkdown && currentMarkdown && mdView !== "doc") {
    mdView = "doc";
    renderMdPreview();
  }
});

el.mdViewSource.addEventListener("click", () => {
  if (currentIsMarkdown && currentMarkdown && mdView !== "source") {
    mdView = "source";
    renderMdPreview();
  }
});

el.pick.addEventListener("click", () => {
  selecting = !selecting;
  el.pick.textContent = selecting ? "点页面选区" : "选取区域";
  if (!selecting && hovered) hovered.style.outline = "";
});

el.save.addEventListener("click", async () => {
  commitDraft();
  if (!currentDocs.length) return setStatus("请先抓取至少一个文档", "warn");
  // 选择器为必填：任一篇没选区域就拦下，确保落盘的每条文档都有明确监控范围
  // 选择器为必填：任一篇非 Markdown 文档没选区域就拦下，确保落盘的每条文档都有明确监控范围。
  // Markdown 源（地址以 .md 结尾）整篇监控，无需选择器，放行。
  if (currentDocs.some((d) => !d.selector && !isMarkdownUrl(d.url))) {
    return setStatus("每篇非 Markdown 文档都必须选择一个选择器：点选候选后点「保存文档」", "warn");
  }
  const name = el.name.value.trim();
  // 编辑已有项时沿用原标识：换了网址也还是同一条记录，否则会分裂成两条；
  // 标识只在新建时按首篇文档地址推导一次，之后经 editingId 保留，避免增删文档导致快照孤儿
  const firstUrl = currentDocs[0].url;
  const id = editingId || nextId(firstUrl);
  // 重名检测：非空名称不能与其它监控项重复（按 id 排除自身改名），避免列表里出现两个同名项分不清
  if (name && targets.some((t) => t.id !== id && (t.name || "") === name)) {
    return setStatus(`名称「${name}」已存在，请换一个`, "warn");
  }
  const record = {
    id,
    name: name || id,
    // 保留每篇文档的 name（自动抓回的页面标题）：漏带会丢失标题，列表退化成网址
    documents: currentDocs.map((d) => ({ url: d.url, selector: d.selector, name: d.name || "" })),
    instruction: el.instruction.value.trim(),
    enabled: el.enabled.checked,
    sessions: [...selectedSessions],
  };
  const index = targets.findIndex((item) => item.id === id);
  if (index >= 0) targets[index] = record;
  else targets.push(record);
  editingId = id;
  // 保存后回到初始态：清空预览与地址、收起面板（行为同「放弃」）；
  // 先 resetPage 再 persist，persist 内的「已保存」提示才不会被 resetPage 清掉
  resetPage();
  await persist();
});

// 选择器不再走手动输入框：仅通过点选候选设置 currentSelector

el.sessionSelect.addEventListener("change", () => {
  addSession(el.sessionSelect.value);
  el.sessionSelect.selectedIndex = 0;
});

el.addSession.addEventListener("click", () => {
  addSession(el.sessionManual.value);
  el.sessionManual.value = "";
});

el.sessionManual.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  event.preventDefault();
  addSession(el.sessionManual.value);
  el.sessionManual.value = "";
});

/* ---------- 拖拽调整栏宽 ---------- */

// 沙箱 iframe 没有 allow-same-origin，读 localStorage 会抛 SecurityError，
// 所以尺寸不持久化，刷新即恢复默认
function makeDraggable(handle, apply, onStart) {
  handle.addEventListener("pointerdown", (event) => {
    event.preventDefault();
    handle.setPointerCapture(event.pointerId);
    document.body.classList.add("resizing");
    const startX = event.clientX;
    const startY = event.clientY;
    // 按下即取基准（如起始高度），后续按增量算，避免每帧用绝对坐标重算导致的跳变
    if (onStart) onStart();
    const onMove = (moveEvent) => {
      const dx = moveEvent.clientX - startX;
      const dy = moveEvent.clientY - startY;
      apply(dx, dy, moveEvent.clientX, moveEvent.clientY);
    };
    const onUp = () => {
      handle.removeEventListener("pointermove", onMove);
      handle.removeEventListener("pointerup", onUp);
      document.body.classList.remove("resizing");
    };
    handle.addEventListener("pointermove", onMove);
    handle.addEventListener("pointerup", onUp);
  });
}

makeDraggable(el.layoutHandle, (_dx, _dy, x) => {
  const right = el.layout.getBoundingClientRect().right;
  el.side.style.width = `${Math.min(720, Math.max(280, right - x))}px`;
});

// 拖拽条在表头顶部、整块吸附在预览区底部：以按下时的高度为基准，按指针纵向增量调高。
// 向上拖（dy<0）变高，故用 基准 - dy；不再用 bottom - y 绝对算，否则会把表头+拖拽条高度
// 算进 matchText、一抓起就跳高约 25px、拖拽条脱离光标。
let matchBaseHeight = 0;
makeDraggable(
  el.matchHandle,
  (_x, dy) => {
    const height = Math.min(600, Math.max(56, matchBaseHeight - dy));
    // height 和 max-height 都得写成内联样式：CSS 里的 max-height 会把更大的值削回去
    el.matchText.style.height = `${height}px`;
    el.matchText.style.maxHeight = `${height}px`;
  },
  () => {
    matchBaseHeight = el.matchText.offsetHeight;
  },
);

el.reset.addEventListener("click", resetPage);

/* ---------- 启动 ---------- */

// 列表自己跑，不与框架互相等待：拿到就展开，拿不到也标失败态由顶栏说明
async function loadTargets() {
  try {
    const loaded = await bridge.apiGet("targets");
    targets = loaded.targets || [];
    defaultInstruction = loaded.default_instruction || "";
    // 监控项到齐后再排一次会话下拉，置顶集合才准确
    renderSessionOptions();
  } catch (error) {
    listFailed = true;
    setStatus(`监控项加载失败：${error.message}`, "error");
  }
  listLoaded = true;
  el.listSpinner.remove();
  el.listSlot.classList.add("open");
  renderList();
}

/* ---------- 变更记录标签页 ---------- */

function setChStatus(text, kind) {
  el.chStatus.textContent = text || "";
  el.chStatus.className = "status" + (kind ? " " + kind : "");
}

function renderChangelogEmpty() {
  const p = document.createElement("p");
  p.className = "ch-empty";
  p.textContent = "暂无变更记录。Watchdoc 检测到文档变化并推送后，这里会按时间线展示。";
  el.chList.replaceChildren(p);
}

function renderChangelogFail() {
  const p = document.createElement("p");
  p.className = "ch-fail";
  p.textContent = "加载失败，请刷新重试。";
  el.chList.replaceChildren(p);
}

// diff 逐行着色：新增行浅绿、删除行浅红，上下文行原样；用 textContent 防 XSS
function renderDiff(text) {
  const pre = document.createElement("pre");
  pre.className = "diff";
  pre.hidden = true; // 默认收起，点文档名再展开
  let oldNo = 0;
  let newNo = 0;
  let prevOldEnd = null; // 上一个 hunk 结束时的旧行号，用于算出省略行数
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (line === "") continue; // 末尾空行等
    if (line.startsWith("--- ") || line.startsWith("+++ ")) continue; // 文件头不显示

    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
    if (hunk) {
      const os = parseInt(hunk[1], 10);
      const oc = hunk[2] ? parseInt(hunk[2], 10) : 1;
      const ns = parseInt(hunk[3], 10);
      const nc = hunk[4] ? parseInt(hunk[4], 10) : 1;
      // hunk 之间有未展示的未变更行 → 用分隔行提示，替代原始 @@ 头
      if (prevOldEnd !== null && os > prevOldEnd + 1) {
        const sep = document.createElement("span");
        sep.className = "diff-sep";
        sep.textContent = `⋯ 中间省略 ${os - prevOldEnd - 1} 行 ⋯`;
        pre.appendChild(sep);
      } else if (prevOldEnd === null && os > 1) {
        const sep = document.createElement("span");
        sep.className = "diff-sep";
        sep.textContent = `⋯ 开头省略 ${os - 1} 行 ⋯`;
        pre.appendChild(sep);
      }
      oldNo = os;
      newNo = ns;
      prevOldEnd = os + oc - 1;
      continue;
    }

    const p = line.charAt(0);
    let cls = "ctx";
    let o = "";
    let n = "";
    if (p === " ") {
      cls = "ctx";
      o = oldNo;
      n = newNo;
      oldNo++;
      newNo++;
    } else if (p === "-") {
      cls = "del";
      o = oldNo;
      n = "";
      oldNo++;
    } else if (p === "+") {
      cls = "add";
      o = "";
      n = newNo;
      newNo++;
    } else {
      cls = "ctx";
      o = oldNo;
      n = newNo;
      oldNo++;
      newNo++;
    }
    const row = document.createElement("span");
    row.className = `diff-line ${cls}`;
    const g = document.createElement("span");
    g.className = "diff-gutter";
    g.textContent = `${String(o).padStart(6)} ${String(n).padStart(6)}  `;
    const c = document.createElement("span");
    c.className = "diff-content";
    c.textContent = line;
    row.append(g, c);
    pre.appendChild(row);
  }
  return pre;
}

// 从 unified diff 反推「变更前 / 变更后」文本（仅变更片段，含上下文行）。
// diff 由 difflib.unified_diff(n=2) 生成：空格=上下文、- =删除、+ =新增，
// 其余（@@ hunk 头、--- / +++ 文件头）是元信息，不参与复原。
// 后端只存档 diff、不存全文，因此这里从 diff 直接复原，对所有历史记录都生效。
function splitBeforeAfter(diff) {
  if (!diff) return { before: "", after: "" };
  const before = [];
  const after = [];
  for (const raw of diff.split("\n")) {
    if (raw === "") continue; // 末尾空行
    if (raw.startsWith("--- ") || raw.startsWith("+++ ")) continue; // 文件头（非变更内容）
    const p = raw.charAt(0);
    if (p !== " " && p !== "-" && p !== "+") continue; // 跳过 @@ hunk 头
    const body = raw.slice(1);
    if (p === " " || p === "-") before.push(body);
    if (p === " " || p === "+") after.push(body);
  }
  return { before: before.join("\n"), after: after.join("\n") };
}

function makeOrigBlock(label, text) {
  const block = document.createElement("div");
  block.className = "orig-block";
  const l = document.createElement("div");
  l.className = "orig-label";
  l.textContent = label;
  const pre = document.createElement("pre");
  pre.className = "orig-text";
  pre.textContent = text || "（无内容）";
  block.append(l, pre);
  return block;
}

function renderDoc(d) {
  const wrap = document.createElement("div");
  wrap.className = "record-doc";
  const name = document.createElement("div");
  name.className = "record-doc-name";
  name.textContent = d.name || d.url || "(未命名文档)";
  name.style.cursor = "pointer";
  name.title = "点击展开 / 收起";
  name.setAttribute("role", "button");
  name.setAttribute("tabindex", "0");
  name.setAttribute("aria-expanded", "false");
  // 可展开提示：文档名前的箭头，展开时旋转；纯 CSS，无额外图标依赖
  const caret = document.createElement("span");
  caret.className = "doc-caret";
  caret.setAttribute("aria-hidden", "true");
  name.prepend(caret);
  wrap.appendChild(name);

  if (d.url) {
    // iframe 内 <a target="_blank"> 无法跳转，改为点击复制链接 + 右上角通知
    const url = document.createElement("button");
    url.type = "button";
    url.className = "record-doc-url";
    url.textContent = d.url;
    url.title = "点击复制链接";
    url.addEventListener("click", async (e) => {
      e.stopPropagation();
      const ok = await copyText(d.url);
      // 不新增浮层弹窗：直接在按钮上做内联反馈，1.5s 后还原为链接地址。
      // 顶栏右侧的通知能力插件页 bridge 无法调用，故用页内轻量提示替代。
      url.textContent = ok ? "已复制 ✓" : "复制失败，请手动复制";
      url.classList.toggle("copied", ok);
      url.classList.toggle("copy-fail", !ok);
      setTimeout(() => {
        url.textContent = d.url;
        url.classList.remove("copied", "copy-fail");
      }, 1500);
    });
    wrap.appendChild(url);
  }

  if (d.diff) {
    const detail = document.createElement("div");
    detail.className = "record-doc-detail";
    const inner = document.createElement("div");
    inner.className = "record-doc-detail-inner";
    detail.appendChild(inner);

    // Diff / 前后原文 视图切换
    const toggle = document.createElement("div");
    toggle.className = "doc-view-toggle";
    const btnDiff = document.createElement("button");
    btnDiff.type = "button";
    btnDiff.className = "doc-view-btn active";
    btnDiff.textContent = "Diff";
    btnDiff.dataset.view = "diff";
    const btnOrig = document.createElement("button");
    btnOrig.type = "button";
    btnOrig.className = "doc-view-btn";
    btnOrig.textContent = "前后原文";
    btnOrig.dataset.view = "orig";
    toggle.append(btnDiff, btnOrig);

    const diffView = renderDiff(d.diff);
    diffView.classList.add("doc-view");
    diffView.dataset.view = "diff";
    diffView.hidden = false; // 默认激活 Diff 视图

    const origView = document.createElement("div");
    origView.className = "doc-view orig-view";
    origView.dataset.view = "orig";
    origView.hidden = true;
    const { before, after } = splitBeforeAfter(d.diff);
    origView.appendChild(makeOrigBlock("变更前", before));
    origView.appendChild(makeOrigBlock("变更后", after));

    function switchView(v) {
      toggle
        .querySelectorAll(".doc-view-btn")
        .forEach((b) => b.classList.toggle("active", b.dataset.view === v));
      diffView.hidden = v !== "diff";
      origView.hidden = v !== "orig";
    }
    toggle.addEventListener("click", (e) => {
      const b = e.target.closest(".doc-view-btn");
      if (b) switchView(b.dataset.view);
    });

    inner.append(toggle, diffView, origView);

    let expanded = false;
    const setExpanded = (v) => {
      expanded = v;
      wrap.classList.toggle("open", v);
      name.setAttribute("aria-expanded", String(v));
    };
    name.addEventListener("click", () => setExpanded(!expanded));
    name.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        setExpanded(!expanded);
      }
    });

    wrap.appendChild(detail);
  }
  return wrap;
}

// 变更记录里的摘要：开启「生成独立日志摘要」时优先展示 log_summary，
// 否则回退到任意一个会话的推送总结（r.summary）。两者都做超长折叠，
// 折叠态用 -webkit-line-clamp，点「展开/收起」切换；仅在内容溢出时才显示按钮。
// tag 标出摘要来源（日志摘要 / AI 总结），让两种摘要一眼可辨。
function renderSummary(text, label) {
  const wrap = document.createElement("div");
  wrap.className = "record-summary";

  if (label) {
    const tag = document.createElement("span");
    tag.className = "summary-tag";
    tag.textContent = label;
    wrap.appendChild(tag);
  }

  const p = document.createElement("p");
  p.className = "record-summary-text collapsed";
  p.textContent = text;
  wrap.appendChild(p);

  const toggle = document.createElement("button");
  toggle.type = "button";
  toggle.className = "summary-toggle";
  toggle.textContent = "展开";
  toggle.hidden = true; // 默认隐藏，测量到溢出再显示
  wrap.appendChild(toggle);

  // -webkit-line-clamp 的溢出是「伪溢出」：被裁切后 scrollHeight 仍等于 clientHeight，
  // 因此不能直接用 scrollHeight-clientHeight 判断是否超长。改为：临时摘掉 .collapsed
  // 量出完整内容高度，再重新 clamp 量出折叠后高度，二者之差即为被裁掉的部分。
  // 两次改 class 在同一帧同步完成、中间不重绘，用户看不到展开又收起的闪动。
  const measure = () => {
    p.classList.remove("collapsed");
    const full = p.scrollHeight;
    p.classList.add("collapsed");
    const clamped = p.clientHeight;
    if (full - clamped > 1) toggle.hidden = false;
  };
  requestAnimationFrame(() => requestAnimationFrame(measure));
  // 安全网：若卡片先在隐藏面板里渲染、面板显示后才真正 layout，首轮测量可能拿到 0 高度，
  // 导致长摘要误判为「不溢出」而不显示展开按钮。用 ResizeObserver 在元素有真实尺寸时再测一次。
  if (typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      if (p.clientHeight > 0) {
        measure();
        ro.disconnect();
      }
    });
    ro.observe(p);
  }

  toggle.addEventListener("click", () => {
    const collapsed = p.classList.toggle("collapsed");
    toggle.textContent = collapsed ? "展开" : "收起";
    toggle.setAttribute("aria-expanded", String(!collapsed));
  });
  toggle.setAttribute("aria-expanded", "false");

  return wrap;
}

function renderRecord(r) {
  const card = document.createElement("article");
  card.className = "record-card";

  const head = document.createElement("div");
  head.className = "record-head";
  const target = document.createElement("span");
  target.className = "record-target";
  target.textContent = r.target_name || r.target_id || "未命名监控项";
  const time = document.createElement("span");
  time.className = "record-time";
  time.textContent = r.time || "";
  head.append(target, time);
  card.appendChild(head);

  // 优先日志摘要；无则回退普通推送总结。没有任一项则不渲染摘要块。
  const logText = r.log_summary || r.summary || "";
  if (logText) {
    const label = r.log_summary ? "日志摘要" : r.summary ? "AI 总结" : "";
    card.appendChild(renderSummary(logText, label));
  }
  if (r.docs && r.docs.length) {
    const docs = document.createElement("div");
    docs.className = "record-docs";
    r.docs.forEach((d) => docs.appendChild(renderDoc(d)));
    card.appendChild(docs);
  }
  return card;
}

async function fillChangelogTargetFilter() {
  try {
    const raw = await bridge.apiGet("targets");
    const payload = raw?.targets ? raw : raw?.data || raw;
    const items = payload?.targets || [];
    const current = el.chTarget.value;
    el.chTarget.replaceChildren();
    const all = document.createElement("option");
    all.value = "";
    all.textContent = "全部监控项";
    el.chTarget.appendChild(all);
    items.forEach((t) => {
      const opt = document.createElement("option");
      opt.value = t.id != null ? String(t.id) : "";
      opt.textContent = t.name || t.id || "(未命名)";
      el.chTarget.appendChild(opt);
    });
    if (current) el.chTarget.value = current;
  } catch (e) {
    console.warn("加载监控项筛选失败:", e);
  }
}

async function loadChangelog(reset) {
  if (changelogLoading) return;
  if (reset) {
    changelogOffset = 0;
    el.chList.replaceChildren();
    el.chMore.hidden = true;
  }
  changelogLoading = true;
  setChStatus("加载中…", "");
  try {
    const target = el.chTarget.value || "";
    if (reset) await fillChangelogTargetFilter();
    const raw = await bridge.apiGet("history", {
      target,
      limit: CHANGELOG_LIMIT,
      offset: changelogOffset,
    });
    const payload = raw?.records ? raw : raw?.data || raw;
    const records = payload?.records || [];
    changelogTotal = payload?.total ?? records.length;
    if (changelogOffset === 0 && records.length === 0) {
      renderChangelogEmpty();
    } else {
      records.forEach((r) => el.chList.appendChild(renderRecord(r)));
    }
    changelogOffset += records.length;
    el.chMore.hidden = changelogOffset >= changelogTotal;
    setChStatus(
      records.length === 0 && changelogOffset === 0
        ? ""
        : `共 ${changelogTotal} 条`,
      records.length === 0 && changelogOffset === 0 ? "" : "success",
    );
    changelogLoaded = true;
  } catch (e) {
    setChStatus(`加载失败：${e.message}`, "error");
    if (changelogOffset === 0) renderChangelogFail();
  } finally {
    changelogLoading = false;
  }
}

function switchTab(name) {
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.dataset.tab === name);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.hidden = p.dataset.panel !== name;
  });
  // 首次切到变更记录才拉数据，避免进入页面就打接口
  if (name === "changelog" && !changelogLoaded) {
    loadChangelog(true);
  }
}

function initTabs() {
  document.querySelectorAll(".tab").forEach((t) => {
    t.addEventListener("click", () => switchTab(t.dataset.tab));
  });
  el.chRefresh.addEventListener("click", () => loadChangelog(true));
  el.chTarget.addEventListener("change", () => loadChangelog(true));
  el.chMore.addEventListener("click", () => loadChangelog(false));
}

// 配置页背景图：仅当配置了背景图时才注入并淡入；未配置则保持默认主题底色。
// 与 TTS Enhancer 同款实现：预加载图片、解码完成后再提升透明度，避免半图闪烁。
async function applyPageBackground() {
  try {
    const result = await bridge.apiGet("page-background");
    const data = result?.data || result;
    if (!data || !data.data_url) return;
    const img = document.getElementById("page-bg-img");
    if (!img) return;
    const opacity = String(data.opacity ?? 0.2);
    const blur = Number(data.blur ?? 0);
    const preload = new Image();
    preload.onload = () => {
      img.style.backgroundImage = `url("${data.data_url}")`;
      img.style.filter = blur > 0 ? `blur(${blur}px)` : "none";
      img.style.opacity = opacity;
    };
    preload.src = data.data_url;
  } catch (e) {
    console.warn("加载背景图失败:", e);
  }
}

// data-booting 让整页 opacity:0，摘不掉就什么都看不见——比看到未加载状态更糟。
// bridge.ready() 若既不 resolve 也不 reject，try/catch 两个分支都不会走到，
// 所以单独挂一个超时，保证页面一定露出来
const BOOT_TIMEOUT_MS = 5000;
let bootTimedOut = false;
const bootTimer = setTimeout(() => {
  bootTimedOut = true;
  document.documentElement.removeAttribute("data-booting");
  setStatus("初始化超时：插件接口没有响应，请刷新页面重试", "error");
}, BOOT_TIMEOUT_MS);

try {
  // bridge.ready() 只是等上下文注入，几乎瞬时，框架随即淡入
  await bridge.ready();
  clearTimeout(bootTimer);
  resetPage();
  // 兜底已经把页面露出来了，就别再用空状态盖掉那行超时提示
  if (!bootTimedOut) document.documentElement.removeAttribute("data-booting");
  applyPageBackground();
  initTabs();
  await Promise.all([loadTargets(), loadSessions()]);
} catch (error) {
  clearTimeout(bootTimer);
  document.documentElement.removeAttribute("data-booting");
  if (!bootTimedOut) setStatus(`初始化失败：${error.message}`, "error");
}
