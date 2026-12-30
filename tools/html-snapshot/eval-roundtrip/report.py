#!/usr/bin/env python3
"""Render the round-trip triage page: collapsible raw HTML columns with diff marks.

Per case:
- compact tags (structure tier per transition + static/animation effect tags)
- H1..H4 raw exported HTML side by side in a height-limited scroll box
- line-level diff coloring between adjacent generations (red removed / green added)
- per-case column toggles to hide columns and compare two (or inspect one)
- first row header carries simple stats: line count, nesting depth, size KB
"""

from __future__ import annotations

import difflib
import html
import json
from pathlib import Path

TIER_CLASS = {"green": "good", "yellow": "mid", "red": "bad", "unknown": "na"}
STRUCT_LABEL = {"green": "好", "yellow": "中", "red": "差", "unknown": "未测"}
EFFECT_WORD = {
    "green": "一致",
    "yellow": "有些差异",
    "red": "差异明显",
    "unknown": "未测",
}


def esc(value):
    return html.escape(str(value), quote=True)


def effect_tags(report):
    effect = report.get("effect") or {}
    tags = []
    static = effect.get("static") or {}
    tags.append(
        (
            static.get("tier", "unknown"),
            static.get("label", "静态" + EFFECT_WORD.get(static.get("tier", "unknown"), "未测")),
        )
    )
    animation = effect.get("animation")
    if animation:
        tags.append(
            (
                animation.get("tier", "unknown"),
                animation.get(
                    "label", "动画" + EFFECT_WORD.get(animation.get("tier", "unknown"), "未测")
                ),
            )
        )
    return tags


def structure_tags(report):
    return [
        (
            transition.get("tier", "unknown"),
            f"H{transition['from_round']}→H{transition['to_round']} 结构"
            f"{STRUCT_LABEL.get(transition.get('tier', 'unknown'), '未测')}",
        )
        for transition in report["structure"]["transitions"]
    ]


def read_raw_lines(out_dir: Path, seed: str, round_index: int):
    path = out_dir / seed / f"H{round_index}.html"
    if not path.is_file():
        return None, []
    raw = path.read_bytes().decode("utf-8", errors="replace")
    return raw, raw.splitlines()


def diff_marks(columns_lines):
    """Line marks per column: del/red (gone next round), add/green (new this round), chg (both)."""
    added = [[False] * len(lines) for lines in columns_lines]
    removed = [[False] * len(lines) for lines in columns_lines]
    for index in range(len(columns_lines) - 1):
        matcher = difflib.SequenceMatcher(
            None, columns_lines[index], columns_lines[index + 1], autojunk=False
        )
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                continue
            for k in range(i1, i2):
                removed[index][k] = True
            for k in range(j1, j2):
                added[index + 1][k] = True
    marks = []
    for index, lines in enumerate(columns_lines):
        column = []
        for k in range(len(lines)):
            if added[index][k] and removed[index][k]:
                column.append("chg")
            elif added[index][k]:
                column.append("add")
            elif removed[index][k]:
                column.append("del")
            else:
                column.append(None)
        marks.append(column)
    return marks

def stats_text(generation, raw, raw_lines):
    html_metrics = generation.get("html") or {}
    size_bytes = len(raw.encode("utf-8")) if raw is not None else 0
    depth = html_metrics.get("max_depth", "?")
    return f"{len(raw_lines)} 行 · 深度 {depth} · {size_bytes / 1024.0:.1f} KB"


def build_case_html(report, out_dir: Path) -> str:
    seed = report["seed"]
    tags = []
    for tier, label in structure_tags(report) + effect_tags(report):
        tags.append(f'<span class="tag {TIER_CLASS.get(tier, "na")}">{esc(label)}</span>')

    gens = sorted(report.get("generations", []), key=lambda g: g["round"])
    raw_texts = []
    lines_per_column = []
    for generation in gens:
        raw, lines = read_raw_lines(out_dir, seed, generation["round"])
        raw_texts.append(raw)
        lines_per_column.append(lines)
    marks = diff_marks(lines_per_column)

    html_links = " ".join(
        f'<a href="{esc(seed)}/H{g["round"]}.html">H{g["round"]}.html</a>' for g in gens
    )
    pagx_links = " ".join(
        f'<a href="{esc(seed)}/P{g["round"]}.pagx">P{g["round"]}.pagx</a>' for g in gens
    )
    has_struct_red = any(t.get("tier") == "red" for t in report["structure"]["transitions"])
    static_tier = (report.get("effect", {}).get("static") or {}).get("tier", "unknown")
    anim_tier = (report.get("effect", {}).get("animation") or {}).get("tier", "")

    parts = [
        f'<section class="case" id="case-{esc(seed)}" '
        f'data-struct-red="{"1" if has_struct_red else "0"}" '
        f'data-static="{esc(static_tier)}" data-anim="{esc(anim_tier)}">',
        '<div class="case-head">',
        f'<h2>{esc(seed)}</h2>',
        f'<div class="tags">{"".join(tags)}</div>',
        f'<div class="files">HTML：{html_links} · PAGX：{pagx_links} · '
        f'<a href="{esc(seed)}/frames/">frames/</a></div>',
    ]
    toggles = []
    for generation in gens:
        round_index = generation["round"]
        toggles.append(
            f'<button class="col-toggle active" data-round="{round_index}">H{round_index}</button>'
        )
    parts.append(
        f'<div class="col-controls" data-seed="{esc(seed)}">'
        f'<span class="muted">列：</span>{"".join(toggles)}'
        f'<span class="muted">（点击折叠/展开列）</span></div>'
    )
    parts.append("</div>")
    parts.append(f'<div class="columns" data-seed="{esc(seed)}">')
    for index, generation in enumerate(gens):
        round_index = generation["round"]
        raw = raw_texts[index]
        lines = lines_per_column[index]
        parts.append(
            f'<div class="col" data-round="{round_index}">'
            f'<div class="col-head">'
            f'<div class="col-title"><a href="{esc(seed)}/H{round_index}.html">'
            f'H{round_index}.html</a></div>'
            f'<div class="col-stats">{esc(stats_text(generation, raw, lines))}</div>'
            f"</div>"
            f'<div class="code-scroll"><pre class="raw">'
        )
        if raw is None:
            parts.append('<div class="line ctx">（缺少 H%d.html）</div>' % round_index)
        else:
            for k, line in enumerate(lines):
                mark = marks[index][k]
                cls = f"line {mark}" if mark else "line"
                parts.append(f'<div class="{cls}">{esc(line)}</div>')
            if raw.endswith("\n") is False and not lines:
                parts.append('<div class="line"></div>')
        parts.append("</pre></div></div>")
    parts.append("</div></section>")
    return "\n".join(parts)


DEFAULT_CHAPTER_TITLES = {
    "overall": "整体：文档壳 / 纯色背景 / 画布裁剪",
    "text": "文字",
    "stroke-mask-clip": "描边 / 遮罩 / 裁剪 / 渐变",
    "image-svg": "图片与 SVG",
    "group-repeater": "组合变换 / 实例 / Repeater",
    "filter-shadow": "滤镜与阴影",
    "layout-scroll": "布局 / 边框 / 滚动裁剪",
    "animation-3d": "动画与 3D",
    "uncategorized": "未分类",
}


def load_categories(meta):
    chapters = []
    seed_category = {}
    seed_order = {}
    manifest_path = meta.get("manifest") if isinstance(meta, dict) else None
    if manifest_path:
        path = Path(manifest_path)
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            chapters = data.get("chapters", [])
            for index, entry in enumerate(data.get("seeds", [])):
                seed = entry.get("id")
                if not seed:
                    continue
                seed_category[seed] = entry.get("category") or entry.get("family") or "uncategorized"
                seed_order[seed] = index
    return chapters, seed_category, seed_order


def group_reports(reports, chapters, seed_category, seed_order):
    titles = {chapter["id"]: chapter["title"] for chapter in chapters if chapter.get("id")}
    for chapter_id, title in DEFAULT_CHAPTER_TITLES.items():
        titles.setdefault(chapter_id, title)
    order = [chapter["id"] for chapter in chapters if chapter.get("id")]
    for chapter_id in DEFAULT_CHAPTER_TITLES:
        if chapter_id not in order:
            order.append(chapter_id)
    groups = {}
    for report in reports:
        seed = report["seed"]
        category = seed_category.get(seed) or report.get("category") or report.get("family") or "uncategorized"
        if category not in order:
            order.append(category)
            titles.setdefault(category, category)
        groups.setdefault(category, []).append(report)
    ordered = []
    for chapter_id in order:
        items = groups.get(chapter_id)
        if not items:
            continue
        items.sort(key=lambda r: (seed_order.get(r["seed"], 10 ** 9), r["seed"]))
        ordered.append((chapter_id, titles.get(chapter_id, chapter_id), items))
    return ordered


def build_index_html(reports, meta, out_dir: Path) -> str:
    chapters, seed_category, seed_order = load_categories(meta)
    grouped = group_reports(reports, chapters, seed_category, seed_order)
    toc_items = "\n".join(
        f'<li><a href="#chapter-{esc(chapter_id)}">{esc(title)}</a> '
        f'<span class="muted">（{len(items)}）</span></li>'
        for chapter_id, title, items in grouped
    )
    cases = "\n".join(
        f'<section class="chapter" id="chapter-{esc(chapter_id)}">'
        f'<h2 class="chapter-title">{index}. {esc(title)} '
        f'<span class="muted">{len(items)} 用例</span></h2>'
        + "\n".join(build_case_html(report, out_dir) for report in items)
        + "</section>"
        for index, (chapter_id, title, items) in enumerate(grouped, 1)
    )
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8"/>
<title>HTML 往返原始对比</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif; margin: 14px; color: #1e293b; }}
  h1 {{ margin: 0 0 4px; font-size: 18px; }}
  .meta {{ color: #64748b; font-size: 12px; margin-bottom: 6px; }}
  .toolbar {{ display: flex; align-items: center; gap: 8px; margin: 8px 0 2px; flex-wrap: wrap; }}
  .toolbar button {{ font-size: 12px; padding: 4px 10px; border: 1px solid #cbd5e1; border-radius: 5px; background: #fff; cursor: pointer; }}
  .toolbar button:hover {{ background: #f1f5f9; }}
  .toolbar button.active {{ background: #1e293b; color: #fff; border-color: #1e293b; }}
  .legend {{ font-size: 11px; color: #64748b; margin-left: 8px; }}
  .legend .k {{ display: inline-block; padding: 0 5px; border-radius: 3px; }}
  .legend .k.add {{ background: #d1fae5; color: #065f46; }}
  .legend .k.del {{ background: #fee2e2; color: #991b1b; }}
  .legend .k.chg {{ background: #fef3c7; color: #92400e; }}
  .toc {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 12px; margin: 6px 0 4px; }}
  .toc-title {{ font-size: 12px; font-weight: 600; color: #334155; margin-bottom: 2px; }}
  .toc ol {{ margin: 0; padding-left: 22px; font-size: 12px; line-height: 1.7; }}
  .toc a {{ color: #2563eb; text-decoration: none; }}
  .toc a:hover {{ text-decoration: underline; }}
  .chapter {{ margin-top: 18px; }}
  .chapter-title {{ font-size: 16px; margin: 0 0 2px; padding: 6px 8px; background: #e2e8f0; color: #0f172a; border-radius: 4px; }}
  .chapter-title .muted {{ font-size: 12px; font-weight: 400; margin-left: 6px; }}
  .case {{ border-top: 2px solid #cbd5e1; padding: 10px 0 14px; margin-top: 12px; }}
  .case-head {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .case-head h2 {{ margin: 0; font-size: 15px; font-family: ui-monospace, Menlo, monospace; }}
  .tags {{ display: flex; gap: 5px; flex-wrap: wrap; }}
  .tag {{ font-size: 11px; font-weight: 600; padding: 2px 7px; border-radius: 999px; white-space: nowrap; }}
  .tag.good {{ background: #dcfce7; color: #166534; }}
  .tag.mid {{ background: #fef9c3; color: #854d0e; }}
  .tag.bad {{ background: #fee2e2; color: #991b1b; }}
  .tag.na {{ background: #e5e7eb; color: #475569; }}
  .files {{ width: 100%; font-size: 12px; color: #64748b; margin-top: 1px; }}
  .files a {{ color: #2563eb; text-decoration: none; }}
  .files a:hover {{ text-decoration: underline; }}
  .col-controls {{ display: flex; align-items: center; gap: 4px; width: 100%; margin-top: 2px; }}
  .col-controls .muted {{ font-size: 11px; color: #64748b; }}
  .col-toggle {{ font-size: 11px; padding: 1px 7px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; cursor: pointer; }}
  .col-toggle.active {{ background: #1e293b; color: #fff; border-color: #1e293b; }}
  .columns {{ display: flex; align-items: stretch; width: 100%; margin-top: 6px; border: 1px solid #e2e8f0; border-radius: 4px; overflow: hidden; background: #fff; }}
  .col {{ flex: 1 1 0; min-width: 0; height: 460px; display: flex; flex-direction: column; border-right: 1px solid #e2e8f0; overflow: hidden; }}
  .col:last-child {{ border-right: none; }}
  .col.hidden {{ display: none; }}
  .col-head {{ flex: none; background: #f8fafc; border-bottom: 1px solid #cbd5e1; padding: 4px 6px; }}
  .col-title {{ font-size: 12px; font-family: ui-monospace, Menlo, monospace; }}
  .col-title a {{ color: #2563eb; text-decoration: none; }}
  .col-stats {{ font-size: 11px; color: #64748b; margin-top: 1px; font-variant-numeric: tabular-nums; }}
  .code-scroll {{ flex: 1 1 auto; min-height: 0; overflow: auto; }}
  pre.raw {{ margin: 0; padding: 5px 0; font-family: ui-monospace, Menlo, monospace; font-size: 11px; line-height: 1.42; white-space: pre; color: #0f172a; width: max-content; min-width: 100%; }}
  .line {{ display: block; padding: 0 6px; min-height: 1.42em; white-space: pre; }}
  .line.add {{ background: #d1fae5; color: #065f46; }}
  .line.del {{ background: #fee2e2; color: #991b1b; }}
  .line.chg {{ background: #fef3c7; color: #92400e; }}
  .hidden {{ display: none !important; }}
</style>
</head>
<body>
<h1>HTML 往返原始对比</h1>
<div class="meta">{meta.get("case_count", 0)} 用例 · {meta.get("rounds", 0)} 轮（H1..H{meta.get("rounds", 0) + 1}）· 生成 {esc(meta.get("generated_at", ""))}</div>
<nav class="toc">
  <div class="toc-title">目录</div>
  <ol>
{toc_items}
  </ol>
</nav>
<div class="toolbar" id="toolbar">
  <button data-filter="all" class="active">全部</button>
  <button data-filter="struct-red">结构出现差</button>
  <button data-filter="static-red">静态差异明显</button>
  <button data-filter="anim-red">动画差异明显</button>
  <span class="legend"><span class="k del">红</span> 下一轮被移除/替换 <span class="k add">绿</span> 相对上一轮新增/替换 <span class="k chg">黄</span> 本轮新增且下一轮又被移除</span>
</div>
{cases}
<script>
(function () {{
  var buttons = Array.prototype.slice.call(document.querySelectorAll('#toolbar button'));
  var cases = Array.prototype.slice.call(document.querySelectorAll('section.case'));
  function apply(filter) {{
    cases.forEach(function (el) {{
      var show = true;
      if (filter === 'struct-red') show = el.dataset.structRed === '1';
      else if (filter === 'static-red') show = el.dataset.static === 'red';
      else if (filter === 'anim-red') show = el.dataset.anim === 'red';
      el.classList.toggle('hidden', !show);
    }});
  }}
  buttons.forEach(function (button) {{
    button.addEventListener('click', function () {{
      buttons.forEach(function (b) {{ b.classList.remove('active'); }});
      button.classList.add('active');
      apply(button.dataset.filter);
    }});
  }});
  function bindColumns(columns) {{
    var boxes = Array.prototype.slice.call(columns.querySelectorAll('.code-scroll'));
    var syncing = false;
    boxes.forEach(function (box) {{
      box.addEventListener('scroll', function () {{
        if (syncing) return;
        syncing = true;
        boxes.forEach(function (other) {{
          if (other !== box && box.closest('.col').classList.contains('hidden') === false &&
              other.closest('.col').classList.contains('hidden') === false) {{
            other.scrollLeft = box.scrollLeft;
            other.scrollTop = box.scrollTop;
          }}
        }});
        requestAnimationFrame(function () {{ syncing = false; }});
      }});
    }});
  }}
  document.querySelectorAll('.columns').forEach(bindColumns);
  document.querySelectorAll('.col-controls').forEach(function (controls) {{
    var seed = controls.dataset.seed;
    var columns = document.querySelector('.columns[data-seed="' + seed + '"]');
    var toggles = Array.prototype.slice.call(controls.querySelectorAll('.col-toggle'));
    toggles.forEach(function (toggle) {{
      toggle.addEventListener('click', function () {{
        var round = toggle.dataset.round;
        var col = columns.querySelector('.col[data-round="' + round + '"]');
        if (!col) return;
        col.classList.toggle('hidden');
        toggle.classList.toggle('active');
        var leader = columns.querySelector('.col:not(.hidden) .code-scroll');
        if (leader) {{
          columns.querySelectorAll('.col:not(.hidden) .code-scroll').forEach(function (box) {{
            box.scrollLeft = leader.scrollLeft;
            box.scrollTop = leader.scrollTop;
          }});
        }}
      }});
    }});
  }});
}})();
</script>
</body>
</html>
"""


def write_reports(out_dir: Path, reports, meta):
    for stale in ("report.md", "report.csv", "summary.json"):
        stale_path = out_dir / stale
        if stale_path.exists():
            stale_path.unlink()
    (out_dir / "index.html").write_text(
        build_index_html(reports, meta, out_dir), encoding="utf-8"
    )
