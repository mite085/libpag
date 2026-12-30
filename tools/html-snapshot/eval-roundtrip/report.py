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


def is_stable_mid_report(report):
    """True for cases filtered out of the triage page.

    The first transition grades "中" (yellow) and all later transitions are green with
    identical normalized HTML: the first-round normalization is acceptable and later rounds
    do not drift, so keeping the full raw HTML columns only bloats the report.
    """
    rounds = report.get("rounds", 0)
    transitions = report.get("structure", {}).get("transitions", [])
    if rounds < 2 or len(transitions) != rounds:
        return False
    for index, transition in enumerate(transitions, start=1):
        if (transition.get("from_round"), transition.get("to_round")) != (index, index + 1):
            return False
        if transition.get("tier") != ("yellow" if index == 1 else "green"):
            return False
    effect = report.get("effect", {})
    axes = [effect.get("static")]
    if effect.get("has_animation"):
        axes.append(effect.get("animation"))
    expected_rounds = {str(index) for index in range(2, rounds + 2)}
    for axis in axes:
        if not axis or axis.get("tier") != "green":
            return False
        measured = {str(key) for key in axis.get("by_round", {})}
        if measured != expected_rounds:
            return False
    if any(not check.get("passed") or check.get("partial") for check in report.get("checks", [])):
        return False
    gens = sorted(report.get("generations", []), key=lambda g: g.get("round", 0))
    if [gen.get("round") for gen in gens] != list(range(1, rounds + 2)):
        return False
    hashes = [(gen.get("html") or {}).get("content_hash") for gen in gens[1:]]
    return all(hashes) and len(set(hashes)) == 1


def resource_chapter(seed_file: str, fallback: str = ""):
    """Maps a resource path to (group_id, group_title, chapter_id, chapter_title)."""
    rel = (seed_file or "").replace("\\", "/")
    if rel.startswith("resources/"):
        rel = rel[len("resources/"):]
    parts = [part for part in rel.split("/") if part]
    root = parts[0] if parts else ""
    dirs = parts[1:-1] if len(parts) > 1 else []
    if root == "pagx_to_html":
        group = ("pagx", "PAGX 资源（resources/pagx_to_html）")
        if not dirs:
            return (*group, "pagx-root", "PAGX · 顶层静态")
        if dirs[0] == "unit":
            return (*group, "pagx-unit", "PAGX · unit")
        if dirs[0] == "animations":
            sub = dirs[1] if len(dirs) > 1 else "misc"
            return (*group, f"pagx-anim-{sub}", f"PAGX · animations/{sub}")
        return (*group, "pagx-" + "-".join(dirs), "PAGX · " + "/".join(dirs))
    if root == "html":
        group = ("html", "HTML 资源（resources/html）")
        if not dirs:
            return (*group, "html-root", "HTML · 顶层")
        if dirs[0] == "animations":
            sub = dirs[1] if len(dirs) > 1 else "misc"
            return (*group, f"html-anim-{sub}", f"HTML · animations/{sub}")
        if dirs[0] == "cases":
            sub = dirs[1] if len(dirs) > 1 else "misc"
            return (*group, f"html-cases-{sub}", f"HTML · cases/{sub}")
        if dirs[0] == "corpus":
            if len(dirs) == 1:
                return (*group, "html-corpus", "HTML · corpus")
            corpus = dirs[1]
            if corpus in ("cli", "generated"):
                sub = dirs[2] if len(dirs) > 2 else "root"
                prefix = "html-cli" if corpus == "cli" else "html-gen"
                return (*group, f"{prefix}-{sub}", f"HTML · corpus/{corpus}/{sub}")
            if corpus == "websites":
                return (*group, "html-websites", "HTML · corpus/websites")
            return (*group, f"html-corpus-{corpus}", f"HTML · corpus/{corpus}")
        return (*group, "html-" + "-".join(dirs), "HTML · " + "/".join(dirs))
    other = ("other", "其他资源")
    if fallback:
        return (*other, fallback, fallback)
    return (*other, "uncategorized", "未分类")


def chapter_sort_key(group_id: str, chapter_id: str):
    if group_id == "pagx":
        if chapter_id == "pagx-root":
            return (0, "")
        if chapter_id == "pagx-unit":
            return (1, "")
        if chapter_id.startswith("pagx-anim-"):
            return (2, chapter_id[len("pagx-anim-"):])
        return (3, chapter_id)
    if group_id == "html":
        if chapter_id == "html-root":
            return (0, "")
        if chapter_id.startswith("html-anim-"):
            return (1, chapter_id[len("html-anim-"):])
        if chapter_id.startswith("html-cases-"):
            return (2, chapter_id[len("html-cases-"):])
        if chapter_id.startswith("html-cli-"):
            return (3, chapter_id[len("html-cli-"):])
        if chapter_id.startswith("html-gen-"):
            return (4, chapter_id[len("html-gen-"):])
        if chapter_id == "html-websites":
            return (5, "")
        return (6, chapter_id)
    return (0, chapter_id)


def case_filter_data(report, raw_texts, lines_per_column):
    transitions = report.get("structure", {}).get("transitions", [])
    gens = sorted(report.get("generations", []), key=lambda g: g.get("round", 0))
    struct_red = any(t.get("tier") == "red" for t in transitions)
    depth_changed = any((t.get("depth_delta") or 0) != 0 for t in transitions)
    late_changed = False
    for transition in transitions:
        if (transition.get("from_round") or 0) < 2:
            continue
        if (
            transition.get("tier") != "green"
            or transition.get("depth_delta")
            or transition.get("element_delta")
            or transition.get("shape_changed")
            or transition.get("content_changed")
            or transition.get("identity_changed")
            or transition.get("kf_changed")
            or transition.get("tag_delta")
            or transition.get("style_deltas")
            or transition.get("split_kind")
        ):
            late_changed = True
            break
    if not late_changed:
        late_hashes = []
        for generation in gens:
            if generation.get("round", 0) < 2:
                continue
            hash_value = (generation.get("html") or {}).get("content_hash")
            if hash_value:
                late_hashes.append(hash_value)
        if len(set(late_hashes)) > 1:
            late_changed = True
    present_lines = [
        len(lines)
        for raw, lines in zip(raw_texts, lines_per_column)
        if raw is not None
    ]
    lines_changed = any(
        present_lines[i] != present_lines[i - 1] for i in range(1, len(present_lines))
    )
    late_sizes = []
    for generation, raw in zip(gens, raw_texts):
        if generation.get("round", 0) >= 2 and raw is not None:
            late_sizes.append(len(raw.encode("utf-8")))
    if len(late_sizes) < 2:
        late_sizes = [len(raw.encode("utf-8")) for raw in raw_texts if raw is not None]
    size_growth = 0.0
    if len(late_sizes) >= 2 and late_sizes[0] > 0:
        size_growth = max(0.0, max(late_sizes[1:]) / late_sizes[0] - 1.0)
    static_tier = (report.get("effect", {}).get("static") or {}).get("tier", "unknown")
    anim_tier = (report.get("effect", {}).get("animation") or {}).get("tier", "")
    return {
        "struct_red": struct_red,
        "late_changed": late_changed,
        "depth_changed": depth_changed,
        "lines_changed": lines_changed,
        "size_growth": size_growth,
        "static_tier": static_tier,
        "anim_tier": anim_tier,
    }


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

DIFF_CONTEXT_LINES = 3


def build_line_items(lines, marks, context=DIFF_CONTEXT_LINES):
    """Returns render items: ('line', index, mark) or ('gap', start, skipped_count).

    Lines without a mark are kept as normal lines; those within `context` lines of a marked
    line get class "ctx", the rest get class "same" and are hidden in diff-only mode. Gap
    markers are only visible in diff-only mode, where the run of hidden "same" lines would
    otherwise leave no indication that content was skipped.
    """
    count = len(lines)
    if count == 0:
        return []
    keep = [False] * count
    for index, mark in enumerate(marks):
        if mark:
            keep[index] = True
            for near in range(max(0, index - context), min(count, index + context + 1)):
                keep[near] = True
    items = []
    index = 0
    while index < count:
        if keep[index]:
            mark = marks[index]
            items.append(("line", index, mark if mark else "ctx"))
            index += 1
            continue
        start = index
        while index < count and not keep[index]:
            index += 1
        items.append(("gap", start, index - start))
        for line_index in range(start, index):
            items.append(("line", line_index, "same"))
    return items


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
    metrics = case_filter_data(report, raw_texts, lines_per_column)
    seed_file = report.get("seed_file", "")

    parts = [
        f'<section class="case" id="case-{esc(seed)}" '
        f'data-struct-red="{"1" if metrics["struct_red"] else "0"}" '
        f'data-late-changed="{"1" if metrics["late_changed"] else "0"}" '
        f'data-depth-changed="{"1" if metrics["depth_changed"] else "0"}" '
        f'data-lines-changed="{"1" if metrics["lines_changed"] else "0"}" '
        f'data-size-growth="{metrics["size_growth"]:.6f}" '
        f'data-static="{esc(metrics["static_tier"])}" data-anim="{esc(metrics["anim_tier"])}" '
        f'data-seed-file="{esc(seed_file)}">',
        '<div class="case-head">',
        f'<h2>{esc(seed)}</h2>',
        f'<div class="tags">{"".join(tags)}</div>',
        f'<div class="files">HTML：{html_links} · PAGX：{pagx_links} · '
        f'<a href="{esc(seed)}/frames/">frames/</a></div>',
        f'<div class="case-path">{esc(seed_file)}</div>',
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
        f'<span class="muted">（点击折叠/展开列）</span>'
        f'<button class="diff-toggle" title="隐藏完全一致的行，仅显示差异行及上下文">'
        f'仅看差异</button></div>'
    )
    parts.append("</div>")
    parts.append(f'<div class="columns" data-seed="{esc(seed)}">')
    for index, generation in enumerate(gens):
        round_index = generation["round"]
        raw = raw_texts[index]
        lines = lines_per_column[index]
        col_open = (
            f'<div class="col" data-round="{round_index}">'
            f'<div class="col-head">'
            f'<div class="col-title"><a href="{esc(seed)}/H{round_index}.html">'
            f'H{round_index}.html</a></div>'
            f'<div class="col-stats">{esc(stats_text(generation, raw, lines))}</div>'
            f"</div>"
            f'<div class="code-scroll"><pre class="raw">'
        )
        pre_parts = []
        if raw is None:
            pre_parts.append(
                '<div class="line ctx"><span class="ln"></span>'
                '<span class="lt">（缺少 H%d.html）</span></div>' % round_index
            )
        else:
            for item in build_line_items(lines, marks[index]):
                if item[0] == "gap":
                    pre_parts.append(
                        f'<div class="line gap"><span class="ln"></span>'
                        f'<span class="lt">⋯ 省略 {item[2]} 行 ⋯</span></div>'
                    )
                    continue
                _, k, kind = item
                cls = "line" if kind is None else f"line {kind}"
                pre_parts.append(
                    f'<div class="{cls}"><span class="ln">{k + 1}</span>'
                    f'<span class="lt">{esc(lines[k])}</span></div>'
                )
            if raw.endswith("\n") is False and not lines:
                pre_parts.append(
                    '<div class="line"><span class="ln">1</span><span class="lt"></span></div>'
                )
        parts.append(col_open + "".join(pre_parts) + "</pre></div></div>")
    parts.append("</div></section>")
    return "\n".join(parts)


def load_seed_order(meta):
    seed_order = {}
    manifest_path = meta.get("manifest") if isinstance(meta, dict) else None
    if manifest_path:
        path = Path(manifest_path)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            for index, entry in enumerate(data.get("seeds", [])):
                seed = entry.get("id")
                if seed and seed not in seed_order:
                    seed_order[seed] = index
    return seed_order


def group_reports_by_resource(reports, seed_order):
    """Groups kept reports by their resource directory (new resources-based framework)."""
    groups = {}
    for report in reports:
        seed = report["seed"]
        fallback = report.get("category") or report.get("family") or "uncategorized"
        group_id, group_title, chapter_id, chapter_title = resource_chapter(
            report.get("seed_file", ""), fallback
        )
        group = groups.setdefault(
            group_id, {"title": group_title, "chapters": {}}
        )
        chapter = group["chapters"].setdefault(
            chapter_id, {"title": chapter_title, "items": []}
        )
        chapter["items"].append(report)
    group_order = {"pagx": 0, "html": 1, "other": 2}
    ordered = []
    for group_id, group in sorted(
        groups.items(), key=lambda item: (group_order.get(item[0], 9), item[0])
    ):
        chapters = []
        for chapter_id, chapter in sorted(
            group["chapters"].items(),
            key=lambda item: (chapter_sort_key(group_id, item[0]), item[0]),
        ):
            items = chapter["items"]
            items.sort(
                key=lambda r: (seed_order.get(r["seed"], 10 ** 9), r["seed"])
            )
            chapters.append((chapter_id, chapter["title"], items))
        ordered.append((group_id, group["title"], chapters))
    return ordered


def build_index_html(reports, meta, out_dir: Path) -> str:
    total_count = len(reports)
    kept_reports = [report for report in reports if not is_stable_mid_report(report)]
    filtered_count = total_count - len(kept_reports)
    seed_order = load_seed_order(meta)
    grouped = group_reports_by_resource(kept_reports, seed_order)

    toc_groups = []
    chapter_sections = []
    for group_id, group_title, chapters in grouped:
        group_total = sum(len(items) for _, _, items in chapters)
        toc_items = "\n".join(
            f'<li data-chapter="{esc(chapter_id)}" data-total="{len(items)}">'
            f'<a href="#chapter-{esc(chapter_id)}">{esc(chapter_title)}</a> '
            f'<span class="muted toc-count">（{len(items)}）</span></li>'
            for chapter_id, chapter_title, items in chapters
        )
        toc_groups.append(
            f'<div class="toc-group" data-group="{esc(group_id)}">'
            f'<div class="toc-group-title">{esc(group_title)} '
            f'<span class="muted">（{group_total}）</span></div>'
            f'<ol class="toc-list">{toc_items}</ol></div>'
        )
        for chapter_id, chapter_title, items in chapters:
            cases_html = "\n".join(build_case_html(report, out_dir) for report in items)
            chapter_sections.append(
                f'<section class="chapter" id="chapter-{esc(chapter_id)}" '
                f'data-chapter="{esc(chapter_id)}" data-total="{len(items)}">'
                f'<h2 class="chapter-title">{esc(chapter_title)} '
                f'<span class="muted"><span class="chapter-visible">{len(items)}</span>/'
                f'<span class="chapter-total">{len(items)}</span> 用例</span></h2>'
                f'\n{cases_html}</section>'
            )
    toc_html = "\n".join(toc_groups) or '<div class="muted">（无保留用例）</div>'
    cases_html = "\n".join(chapter_sections)
    if not cases_html:
        cases_html = '<div class="empty">过滤后没有需要展示的用例。</div>'
    failures = meta.get("failures", [])
    failures_html = ""
    if failures:
        entries = "".join(
            f'<details><summary>{esc(item["seed"])}</summary><pre>{esc(item["error"])}</pre></details>'
            for item in failures
        )
        failures_html = f'<section><h2>执行失败（{len(failures)}）</h2>{entries}</section>'
    rounds = meta.get("rounds", 0)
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
  .toolbar button .count {{ color: #64748b; font-size: 11px; margin-left: 3px; }}
  .toolbar button.active .count {{ color: #cbd5e1; }}
  .legend {{ font-size: 11px; color: #64748b; margin-left: 8px; }}
  .legend .k {{ display: inline-block; padding: 0 5px; border-radius: 3px; }}
  .legend .k.add {{ background: #d1fae5; color: #065f46; }}
  .legend .k.del {{ background: #fee2e2; color: #991b1b; }}
  .legend .k.chg {{ background: #fef3c7; color: #92400e; }}
  .toc {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 6px; padding: 8px 12px; margin: 6px 0 4px; }}
  .toc-title {{ font-size: 12px; font-weight: 600; color: #334155; margin-bottom: 2px; }}
  .toc-group {{ margin-top: 6px; }}
  .toc-group-title {{ font-size: 12px; font-weight: 600; color: #0f172a; margin-bottom: 2px; }}
  .toc-list {{ columns: 2 340px; column-gap: 24px; margin: 0; padding-left: 20px; font-size: 12px; line-height: 1.65; }}
  .toc-list li {{ break-inside: avoid; }}
  .toc-list li.hidden {{ display: none; }}
  .toc a {{ color: #2563eb; text-decoration: none; }}
  .toc a:hover {{ text-decoration: underline; }}
  .toc .muted {{ color: #64748b; }}
  .chapter {{ margin-top: 18px; }}
  .chapter-title {{ font-size: 16px; margin: 0 0 2px; padding: 6px 8px; background: #e2e8f0; color: #0f172a; border-radius: 4px; }}
  .chapter-title .muted {{ font-size: 12px; font-weight: 400; margin-left: 6px; }}
  .case {{ border-top: 2px solid #cbd5e1; padding: 10px 0 14px; margin-top: 12px; }}
  .case-head {{ display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }}
  .case-head h2 {{ margin: 0; font-size: 15px; font-family: ui-monospace, Menlo, monospace; }}
  .case-path {{ width: 100%; font-size: 11px; color: #94a3b8; margin-top: 1px; font-family: ui-monospace, Menlo, monospace; }}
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
  .diff-toggle {{ font-size: 11px; padding: 1px 7px; border: 1px solid #cbd5e1; border-radius: 4px; background: #fff; cursor: pointer; margin-left: 6px; }}
  .diff-toggle.active {{ background: #2563eb; color: #fff; border-color: #2563eb; }}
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
  .line {{ display: block; padding: 0; min-height: 1.42em; white-space: pre; }}
  .line .ln {{ display: inline-block; box-sizing: border-box; width: 30px; padding: 0 3px 0 0; text-align: right; color: #94a3b8; font-size: 10px; user-select: none; position: sticky; left: 0; background: #fff; border-right: 1px solid #e2e8f0; }}
  .line .lt {{ padding: 0 6px 0 8px; white-space: pre; }}
  .line.add {{ background: #d1fae5; color: #065f46; }}
  .line.add .ln {{ background: #d1fae5; color: #065f46; }}
  .line.del {{ background: #fee2e2; color: #991b1b; }}
  .line.del .ln {{ background: #fee2e2; color: #991b1b; }}
  .line.chg {{ background: #fef3c7; color: #92400e; }}
  .line.chg .ln {{ background: #fef3c7; color: #92400e; }}
  .line.gap {{ display: none; background: #f8fafc; color: #94a3b8; }}
  .line.gap .ln {{ background: #f8fafc; }}
  .case.diff-only .line.same {{ display: none; }}
  .case.diff-only .line.gap {{ display: block; }}
  .case.diff-only.diff-collapsed .columns {{ display: none; }}
  .case.diff-only.diff-collapsed .col-controls > :not(.diff-toggle) {{ display: none; }}
  .hidden {{ display: none !important; }}
  .empty {{ padding: 18px; color: #64748b; }}
</style>
</head>
<body>
<h1>HTML 往返原始对比</h1>
<div class="meta">保留 <span id="visible-count">{len(kept_reports)}</span> / 原始 {total_count} 用例（已过滤稳定中档 {filtered_count} 个）· {rounds} 轮（H1..H{rounds + 1}）· 生成 {esc(meta.get("generated_at", ""))}</div>
{failures_html}
<nav class="toc">
  <div class="toc-title">目录（按资源目录组织）</div>
{toc_html}
</nav>
<div class="toolbar" id="toolbar">
  <button data-filter="all" class="active">全部<span class="count"></span></button>
  <button data-filter="struct-red" title="任意一轮结构档位为差（嵌套深度变化）">结构出现差<span class="count"></span></button>
  <button data-filter="late-changed" title="H2→H3 或 H3→H4 出现结构、内容、样式或关键帧变化">H2 后内容变化<span class="count"></span></button>
  <button data-filter="depth-changed" title="H1 到 H4 任一轮嵌套深度发生变化">嵌套深度变化<span class="count"></span></button>
  <button data-filter="lines-changed" title="H1 到 H4 相邻两代 HTML 行数发生变化">行数变化<span class="count"></span></button>
  <button data-filter="size-growth" title="H2 起最大 HTML 体积相对 H2 增长超过 3%">体积膨胀 &gt;3%<span class="count"></span></button>
  <button data-filter="static-red">静态差异明显<span class="count"></span></button>
  <button data-filter="anim-red">动画差异明显<span class="count"></span></button>
  <button id="diff-toggle-all" title="切换所有用例的普通对比 / 仅看差异">全局仅看差异</button>
  <span class="legend"><span class="k del">红</span> 下一轮被移除/替换 <span class="k add">绿</span> 相对上一轮新增/替换 <span class="k chg">黄</span> 本轮新增且下一轮又被移除</span>
</div>
{cases_html}
<script>
(function () {{
  var buttons = Array.prototype.slice.call(document.querySelectorAll('#toolbar button'));
  var cases = Array.prototype.slice.call(document.querySelectorAll('section.case'));
  var chapters = Array.prototype.slice.call(document.querySelectorAll('section.chapter'));
  var tocItems = Array.prototype.slice.call(document.querySelectorAll('.toc li[data-chapter]'));
  function matches(el, filter) {{
    if (filter === 'all') return true;
    if (filter === 'struct-red') return el.dataset.structRed === '1';
    if (filter === 'late-changed') return el.dataset.lateChanged === '1';
    if (filter === 'depth-changed') return el.dataset.depthChanged === '1';
    if (filter === 'lines-changed') return el.dataset.linesChanged === '1';
    if (filter === 'size-growth') return parseFloat(el.dataset.sizeGrowth || '0') > 0.03;
    if (filter === 'static-red') return el.dataset.static === 'red';
    if (filter === 'anim-red') return el.dataset.anim === 'red';
    return true;
  }}
  function refreshToc() {{
    var visibleCases = cases.filter(function (el) {{ return !el.classList.contains('hidden'); }}).length;
    var visibleEl = document.getElementById('visible-count');
    if (visibleEl) visibleEl.textContent = visibleCases;
    chapters.forEach(function (chapter) {{
      var chapterCases = Array.prototype.slice.call(chapter.querySelectorAll('section.case'));
      var shown = chapterCases.filter(function (el) {{ return !el.classList.contains('hidden'); }}).length;
      var total = chapterCases.length;
      chapter.classList.toggle('hidden', shown === 0);
      var v = chapter.querySelector('.chapter-visible');
      var t = chapter.querySelector('.chapter-total');
      if (v) v.textContent = shown;
      if (t) t.textContent = total;
      var cid = chapter.dataset.chapter;
      var toc = null;
      tocItems.forEach(function (li) {{ if (li.dataset.chapter === cid) toc = li; }});
      if (toc) {{
        toc.classList.toggle('hidden', shown === 0);
        var count = toc.querySelector('.toc-count');
        if (count) count.textContent = '（' + (shown === total ? total : shown + '/' + total) + '）';
      }}
    }});
    document.querySelectorAll('.toc-group').forEach(function (group) {{
      var visible = group.querySelectorAll('li:not(.hidden)').length;
      group.classList.toggle('hidden', visible === 0);
    }});
  }}
  function apply(filter) {{
    cases.forEach(function (el) {{
      el.classList.toggle('hidden', !matches(el, filter));
    }});
    refreshToc();
  }}
  buttons.forEach(function (button) {{
    var filter = button.dataset.filter;
    var count = cases.filter(function (el) {{ return matches(el, filter); }}).length;
    var countEl = button.querySelector('.count');
    if (countEl) countEl.textContent = '(' + count + ')';
    button.addEventListener('click', function () {{
      buttons.forEach(function (b) {{ b.classList.remove('active'); }});
      button.classList.add('active');
      apply(filter);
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
  var globalDiffToggle = document.getElementById('diff-toggle-all');
  function updateDiffCollapse(caseEl) {{
    var changed = caseEl.querySelectorAll('.line.add, .line.del, .line.chg').length;
    var collapsed = caseEl.classList.contains('diff-only') && changed <= 4;
    caseEl.classList.toggle('diff-collapsed', collapsed);
  }}
  function setCaseDiff(caseEl, on) {{
    caseEl.classList.toggle('diff-only', on);
    var toggle = caseEl.querySelector('.diff-toggle');
    if (toggle) toggle.classList.toggle('active', on);
    updateDiffCollapse(caseEl);
  }}
  function syncGlobalDiffToggle() {{
    if (!globalDiffToggle) return;
    var allOn = cases.length > 0 && cases.every(function (el) {{
      return el.classList.contains('diff-only');
    }});
    globalDiffToggle.classList.toggle('active', allOn);
  }}
  document.querySelectorAll('.diff-toggle').forEach(function (toggle) {{
    toggle.addEventListener('click', function () {{
      var caseEl = toggle.closest('section.case');
      if (!caseEl) return;
      setCaseDiff(caseEl, !caseEl.classList.contains('diff-only'));
      syncGlobalDiffToggle();
    }});
  }});
  if (globalDiffToggle) {{
    globalDiffToggle.addEventListener('click', function () {{
      var allOn = cases.length > 0 && cases.every(function (el) {{
        return el.classList.contains('diff-only');
      }});
      cases.forEach(function (el) {{ setCaseDiff(el, !allOn); }});
      syncGlobalDiffToggle();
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
