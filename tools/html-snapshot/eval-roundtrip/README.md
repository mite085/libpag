# HTML ↔ PAGX 往返演化评测

这套评测衡量的是 **同一个 PAGX/HTML 在反复“导出 HTML → snapshot → 导入 → resolve → 再导出 HTML”** 中的稳定性，不是单次跨格式保真，也不是“AI 是否还能编辑”。

一次测量跑 `rounds+1` 代（默认 `rounds=3`，即 `P1/H1` … `P4/H4`）：

```text
P<n>.pagx --export--> H<n>.html --snapshot--> H<n>.subset.html
          --import --no-resolve--> P<n+1>.before-resolve.pagx
          --resolve--> P<n+1>.pagx
```

## 两个评价轴

### 1. 效果标签（同后端，只标注不渲染对比）

对每代 `P<n>.pagx` 输出两种同后端渲染帧并与 `P1` 比较（不跨浏览器比较，不在报告里贴图）：

- **静态**：不带 `--time` 的 `pagx render`，比较静态画面。
  - 标签：`静态一致` / `静态有些差异` / `静态差异明显`
- **动画**（仅当 `P1` 含动画时追加）：按 `P1` 时间轴固定时刻采样，比较各轮帧。
  - 标签：`动画一致` / `动画有些差异` / `动画差异明显`
- 判定：所有帧逐像素差为 0 = 一致；`maxΔ ≤ 8`（抗锯齿/合成舍入）或差异像素 ≤ 1% 且 `maxΔ ≤ 32` = 有些差异；其余 = 差异明显。

拿到 tag 后可自行查看该用例 `frames/` 下的渲染帧复核。

### 2. HTML 结构演化（三档）

每次测量解析导出的 `H1..H4`（不比较字节），对 `H<n> → H<n+1>` 逐次评级：

- **好（绿）**：规范化后无差异。允许空白、属性顺序、数字/颜色/`path d` 写法、生成 class 名、生成关键帧名不同；只要求嵌套深度、元素数、结构骨架、文本、归一化后的样式/属性、标识符与关键帧语义一致。
- **中（黄）**：嵌套深度不变，但出现元素数变化（一个节点拆成多个/多个合并为一个）、结构骨架变化、内容/样式/文本变化、`id`/`name` 丢失或关键帧定义变化。
- **差（红）**：最大嵌套深度发生变化（如 3 层变 5 层）。

每次往返单独给出档位与原因；报告汇总时区分：

- **首次回导 H1→H2**：第一次经过了 `snapshot + import` 的归一化，允许和种子不同，但也会如实展示。
- **后续稳定 H2→H4**：取 H2→H3、H3→H4 中最差档位，对应「反复导出不变内容」的核心目标。

种子本身的 `P1` 是基准；`H1` 是种子第一次导出，`H4` 是三轮导入导出后再次导出。

## 报告

运行后生成：

- `index.html` — 主报告：每个用例平铺 H1..H4 四列**原始导出 HTML** 源码（原始文件内容，仅做 HTML 转义），顶部只有定位用 tag（结构 `Hn→Hn+1 好/中/差`、`静态一致/有些差异/差异明显`、有动效时 `动画一致/有些差异/差异明显`）和简单筛选按钮；不含渲染帧、汇总表格或文字解读。表格第一行列头显示每代 HTML 的行数、嵌套深度、体积 KB；四列占满宽度，每列固定高度、框内各自支持上下/左右滚动，滑动任意一列时其余可见列同步横向与纵向滚动；相邻代行级 diff 用红/绿/黄底色标注；每用例可点击列控制按钮 `H1..H4` 折叠/展开列，便于对比两列或只看一列。
- `<seed>/` — 全部中间产物：`P<n>.pagx`、`H<n>.html`、`H<n>.subset.html`、`frames/`、`logs/`、`report.json`。

## 章节与目录、过滤与筛选

报告生成时会**过滤掉**「H1→H2 结构为中，且 H2→H3、H3→H4 结构均为好且 H2..H4 内容哈希一致」且所有往返的静态、动画（如有）效果均已验证为一致、没有失败或缺项的稳定用例，页头会显示保留数与已过滤数。

顶部目录按 **资源目录框架** 组织，而不是旧的手写 seed 章节：顶层分为 `resources/pagx_to_html` 与 `resources/html`，其下再按 `unit` / `animations/<类别>` / `cases/<主题>` / `corpus/cli/<子类>` / `corpus/generated/<模型>` / `corpus/websites` 分组；每个分组显示保留用例数，并支持筛选后动态更新计数与隐藏空分组。

筛选按钮除原有的「结构出现差 / 静态差异明显 / 动画差异明显」外，还提供：

- **H2 后内容变化**：H2→H3 或 H3→H4 出现结构、内容、样式或关键帧变化（含 H2..H4 内容哈希不一致）。
- **嵌套深度变化**：H1..H4 任一轮 `depth_delta != 0`。
- **行数变化**：H1..H4 相邻两代 HTML 行数出现变化。
- **体积膨胀 >3%**：H2 起最大 HTML 体积相对 H2 增长超过 3%。

### 正文对比模式

每列 HTML 带行号，差异行继续用红/绿/黄底色标注；每个用例头部有「仅看差异」开关，工具栏有「全局仅看差异」开关：

- 普通对比：显示全部行。
- 仅看差异：隐藏与前后轮完全一致的行，仅保留差异行及其上下各 3 行上下文；被隐藏的连续区间以「⋯ 省略 N 行 ⋯」占位提示。若某用例的差异行总计不超过 4 行（含 0 行），整个 HTML 对比块会自动折叠，只保留用例头部的开关，关闭「仅看差异」即可恢复。

## 用例

`manifest.json` 直接引用现有资源目录中的用例（外壳/背景、文字、图片/SVG、遮罩/描边/裁剪/渐变、Group/Composition/Repeater、阴影/滤镜/scrollRect/flex、3D 与动画），不再在评测目录下维护独立的种子副本：

- `resources/pagx_to_html/*.pagx` 与 `resources/pagx_to_html/unit/*.pagx`：静态 PAGX 机制用例；未覆盖的聚焦用例集中在 `unit/`（`solid_card`、`four_cards`、`two_solid_layers`、`two_fills`、`full_size_panel`、`clip_rounded_overflow`、`flex_bordered`、`shared_defs_gradient`）。
- `resources/pagx_to_html/animations/...`：边界循环/重复关键帧/once 延迟/长时轴短缓动/matrix anchor、`x` / `matrix3D` / Repeater copies 动画等。
- `resources/html/...`：既有 HTML 样例（先 snapshot+import 得 `P1`）。
- 通过 `--only <substr>` 或直接传 id 可以只跑一个子集。

## 运行

依赖：构建好的 `cmake-build-debug/pagx`、Node（`tools/html-snapshot` 依赖已装）、Python Pillow/NumPy。

```bash
tools/html-snapshot/eval-roundtrip/run.sh --concurrency 4
tools/html-snapshot/eval-roundtrip/run.sh solid-card res-anim-boundary-loop
tools/html-snapshot/eval-roundtrip/run.sh --only text --no-render
tools/html-snapshot/eval-roundtrip/run.sh --rounds 3 --times 0,0.5,1.0,1.5
```

输出默认在 `tools/html-snapshot/eval-roundtrip/out/current/`，打开其中的 `index.html` 即可对比演化过程。

## 口径说明

- 只关心反复导入导出带来的不变内容；AI/人工改稿造成的差异不属于本评测范围。
- 主报告以原始 HTML 源码为准；规范化 DOM 指标仅用于生成结构档位标签，不替代原始内容判断。
- 效果标签使用同后端 `pagx render`，不比较 Chromium 与 PAGX 的跨渲染器差异；报告不嵌入效果图。
