#!/usr/bin/env python3
"""Normalized HTML structure analysis for round-trip stability evaluation.

The evaluator compares *exported* HTML files across generations, not bytes. It
parses the body into a small DOM tree, resolves simple stylesheet rules and
inline styles, normalizes formatting-only differences (whitespace, number and
path syntax, color syntax, generated animation keyframe names), and exposes
three grades for every transition:

    green  (好)  no nesting depth / node count / content change
    yellow (中)  same depth, but content or structure changed (split / merge / loss)
    red    (差)  maximum nesting depth changed between two generations
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

VOID_TAGS = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
NON_VISUAL_TAGS = {"head", "style", "script", "meta", "link", "title", "noscript"}
IGNORED_ATTRS = {"class", "style", "id", "name", "data-name"}
IGNORE_ATTR_PREFIX = "data-pagx-"

_COLOR_HEX = re.compile(r"#([0-9a-fA-F]{3,8})\b")
_COLOR_RGB = re.compile(r"rgba?\(([^()]*)\)", re.IGNORECASE)
_NUMBER = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_CSS_NUMBER = re.compile(r"(?<![\w-])([+-]?(?:\d+\.?\d*|\.\d+))")


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _collapse(text: str) -> str:
    return " ".join(text.split())


def _split_top_level(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote = ""
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            if c == quote and (i == 0 or text[i - 1] != "\\"):
                quote = ""
        elif c in "\"'":
            quote = c
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        elif c == separator and depth == 0:
            parts.append(text[start:i])
            start = i + 1
        i += 1
    parts.append(text[start:])
    return parts


def _normalize_color_text(value: str) -> str:
    def hex_repl(match: re.Match[str]) -> str:
        digits = match.group(1)
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) == 6:
            digits += "ff"
        if len(digits) != 8:
            return match.group(0)
        return "rgba(%d,%d,%d,%s)" % (
            int(digits[0:2], 16),
            int(digits[2:4], 16),
            int(digits[4:6], 16),
            _number_text(int(digits[6:8], 16) / 255.0),
        )

    def rgb_repl(match: re.Match[str]) -> str:
        raw = match.group(1).replace("/", " ").strip()
        tokens = [token for token in re.split(r"[\s,]+", raw) if token]
        if len(tokens) < 3:
            return match.group(0)
        try:
            rgb = []
            for token in tokens[:3]:
                if token.endswith("%"):
                    rgb.append(int(round(float(token[:-1]) * 2.55)))
                else:
                    rgb.append(int(round(float(token))))
            alpha = 1.0
            if len(tokens) >= 4:
                token = tokens[3]
                alpha = float(token[:-1]) / 100.0 if token.endswith("%") else float(token)
            return "rgba(%d,%d,%d,%s)" % (rgb[0], rgb[1], rgb[2], _number_text(alpha))
        except ValueError:
            return match.group(0)

    value = _COLOR_HEX.sub(hex_repl, value)
    return _COLOR_RGB.sub(rgb_repl, value)


def _number_text(value: float) -> str:
    if abs(value - round(value)) < 1e-9:
        return str(int(round(value)))
    return format(value, ".6g")


def _normalize_numbers(value: str) -> str:
    def repl(match: re.Match[str]) -> str:
        try:
            number = float(match.group(1))
        except ValueError:
            return match.group(1)
        return _number_text(number)

    return _CSS_NUMBER.sub(repl, value)


def _normalize_css_value(value: str, keyframe_names: set[str]) -> str:
    text = _collapse(value.strip())
    text = _normalize_color_text(text)
    text = _normalize_numbers(text)
    # Generated keyframe identifiers change with layer ids; compare timing
    # semantics, not the generated name.
    if keyframe_names:
        for name in sorted(keyframe_names, key=len, reverse=True):
            if name and name in text:
                text = text.replace(name, "<kf>")
    text = re.sub(r"\s*,\s*", ",", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def _normalize_path_data(value: str) -> str:
    tokens: list[str] = []
    i = 0
    while i < len(value):
        c = value[i]
        if c.isalpha():
            tokens.append(c)
            i += 1
            continue
        if c in " \t\r\n,":
            i += 1
            continue
        match = _NUMBER.match(value, i)
        if match:
            try:
                tokens.append(_number_text(float(match.group(0))))
            except ValueError:
                tokens.append(match.group(0))
            i = match.end()
            continue
        i += 1
    return " ".join(tokens)


@dataclass
class DomNode:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list["DomNode"] = field(default_factory=list)
    text_parts: list[str] = field(default_factory=list)

    @property
    def classes(self) -> list[str]:
        return self.attrs.get("class", "").split()

    def text(self) -> str:
        return _collapse("".join(self.text_parts))


class _BodyParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.roots: list[DomNode] = []
        self.stack: list[DomNode] = []
        self.style_blocks: list[str] = []
        self.capture_tag = ""
        self.capture_buf: list[str] = []
        self.in_body = False

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attr_map = {name.lower(): (value if value is not None else "") for name, value in attrs}
        if tag in ("style", "script"):
            self.capture_tag = tag
            self.capture_buf = []
            return
        if tag == "body":
            self.in_body = True
            self.stack = []
            return
        if not self.in_body or tag in NON_VISUAL_TAGS:
            return
        node = DomNode(tag, attr_map)
        if self.stack:
            self.stack[-1].children.append(node)
        else:
            self.roots.append(node)
        if tag not in VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if not self.in_body or tag in NON_VISUAL_TAGS:
            return
        attr_map = {name.lower(): (value if value is not None else "") for name, value in attrs}
        node = DomNode(tag, attr_map)
        if self.stack:
            self.stack[-1].children.append(node)
        else:
            self.roots.append(node)

    def handle_data(self, data):
        if self.capture_tag:
            self.capture_buf.append(data)
            return
        if self.in_body and self.stack:
            self.stack[-1].text_parts.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.capture_tag and tag == self.capture_tag:
            if self.capture_tag == "style":
                self.style_blocks.append("".join(self.capture_buf))
            self.capture_tag = ""
            self.capture_buf = []
            return
        if tag == "body":
            self.in_body = False
            self.stack = []
            return
        if not self.in_body or tag in NON_VISUAL_TAGS:
            return
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break


def _strip_css_comments(text: str) -> str:
    result = []
    i = 0
    while i < len(text):
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = len(text) if end < 0 else end + 2
            continue
        result.append(text[i])
        i += 1
    return "".join(result)


def _parse_declarations(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in _split_top_level(text, ";"):
        if ":" not in raw:
            continue
        prop, value = raw.split(":", 1)
        prop = prop.strip().lower()
        value = value.strip()
        if prop and value:
            result[prop] = value
    return result


def _skip_block(text: str, open_brace: int) -> int:
    depth = 0
    i = open_brace
    quote = ""
    while i < len(text):
        c = text[i]
        if quote:
            if c == quote and (i == 0 or text[i - 1] != "\\"):
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return len(text)


def _parse_css(style_blocks: list[str]):
    """Returns simple style rules and raw keyframe blocks."""
    text = _strip_css_comments("\n".join(style_blocks))
    rules: list[tuple[str, dict[str, str]]] = []
    keyframes: list[tuple[str, str]] = []
    i = 0
    while i < len(text):
        while i < len(text) and text[i].isspace():
            i += 1
        if i >= len(text):
            break
        if text[i] == "@":
            start = i
            name_end = i + 1
            while name_end < len(text) and (text[name_end].isalnum() or text[name_end] in "-_"):
                name_end += 1
            at_name = text[i + 1 : name_end].lower()
            open_brace = text.find("{", name_end)
            if open_brace < 0:
                break
            end = _skip_block(text, open_brace)
            if "keyframes" in at_name:
                keyframes.append((text[name_end:open_brace].strip(), text[open_brace:end]))
            i = end
            continue
        open_brace = text.find("{", i)
        if open_brace < 0:
            break
        end = _skip_block(text, open_brace)
        selector_text = text[i:open_brace].strip()
        decls = _parse_declarations(text[open_brace + 1 : max(open_brace + 1, end - 1)])
        for selector in _split_top_level(selector_text, ","):
            selector = selector.strip()
            if selector:
                rules.append((selector, decls))
        i = end
    return rules, keyframes


def _selector_specificity(selector: str):
    """Matches simple selectors only (tag / .class / #id); returns None for complex."""
    if not selector or any(ch in selector for ch in " >+~:[],()"):
        return None
    tag = ""
    classes: list[str] = []
    ident = ""
    token = ""
    parts: list[tuple[str, str]] = []
    for ch in selector:
        if ch in ".#":
            if token:
                parts.append(("tag", token))
                token = ""
            parts.append((ch, ""))
            token = ""
        else:
            if parts and parts[-1][0] in ".#":
                kind, _ = parts[-1]
                parts[-1] = (kind, token + ch)
            elif parts and parts[-1][0] == "tag":
                parts[-1] = ("tag", parts[-1][1] + ch)
            else:
                token += ch
                parts.append(("tag", ""))
    parts = [(kind, value) for kind, value in parts if value]
    for kind, value in parts:
        if kind == "tag":
            tag = value.lower()
        elif kind == ".":
            classes.append(value)
        elif kind == "#":
            ident = value
    return (tag, classes, ident)


def _matches(node: DomNode, selector: str) -> bool:
    parsed = _selector_specificity(selector)
    if parsed is None:
        return False
    tag, classes, ident = parsed
    if tag and node.tag != tag:
        return False
    node_classes = set(node.classes)
    if any(cls not in node_classes for cls in classes):
        return False
    if ident and node.attrs.get("id") != ident:
        return False
    return bool(tag or classes or ident)


def _selector_order(selector: str) -> tuple[int, int, int]:
    parsed = _selector_specificity(selector)
    if parsed is None:
        return (0, 0, 0)
    tag, classes, ident = parsed
    return (1 if ident else 0, len(classes), 1 if tag else 0)


def _normalize_keyframes(body: str, keyframe_names: set[str]) -> list[str]:
    stops: list[str] = []
    text = body.strip()
    if text.startswith("{"):
        text = text[1:]
    if text.endswith("}"):
        text = text[:-1]
    for raw in _split_top_level(text, "}"):
        if "{" not in raw:
            continue
        selector, decl_text = raw.split("{", 1)
        selector = _collapse(selector)
        decls = _parse_declarations(decl_text)
        normalized = ";".join(
            f"{prop}:{_normalize_css_value(value, keyframe_names)}"
            for prop, value in sorted(decls.items())
        )
        stops.append(f"{selector}{{{normalized}}}")
    return stops


def _effective_style(node: DomNode, rules, keyframe_names: set[str]) -> dict[str, str]:
    style: dict[str, str] = {}
    ordered = []
    for order, (selector, decls) in enumerate(rules):
        if _matches(node, selector):
            ordered.append((_selector_order(selector), order, decls))
    ordered.sort(key=lambda item: (item[0], item[1]))
    for _, _, decls in ordered:
        for prop, value in decls.items():
            style[prop] = value
    for prop, value in _parse_declarations(node.attrs.get("style", "")).items():
        style[prop] = value
    return {
        prop: _normalize_css_value(value, keyframe_names)
        for prop, value in sorted(style.items())
    }


def _normalize_attr(name: str, value: str, keyframe_names: set[str]) -> str:
    if name == "d":
        return _normalize_path_data(value)
    if name in ("fill", "stroke", "color", "stop-color"):
        return _normalize_css_value(value, keyframe_names)
    if name in ("points", "transform", "viewbox", "stroke-dasharray", "stroke-dashoffset"):
        return _normalize_css_value(value, keyframe_names)
    return _collapse(_normalize_numbers(value))


def analyze_html(path: Path) -> dict:
    raw = path.read_bytes()
    source = raw.decode("utf-8", errors="replace")
    parser = _BodyParser()
    parser.feed(source)
    parser.close()

    rules, keyframe_blocks = _parse_css(parser.style_blocks)
    keyframe_names = {name for name, _ in keyframe_blocks}
    normalized_kfs = sorted(
        "|".join(_normalize_keyframes(body, keyframe_names)) for _, body in keyframe_blocks
    )

    elements = 0
    max_depth = 0
    tag_counts: dict[str, int] = {}
    ids: list[str] = []
    data_names: list[str] = []
    content_parts: list[str] = []
    style_parts: list[str] = []
    text_parts: list[str] = []
    attr_parts: list[str] = []
    style_entries: list[str] = []

    def walk(node: DomNode, depth: int):
        nonlocal elements, max_depth
        elements += 1
        max_depth = max(max_depth, depth)
        tag_counts[node.tag] = tag_counts.get(node.tag, 0) + 1
        if node.attrs.get("id"):
            ids.append(node.attrs["id"])
        if node.attrs.get("data-name"):
            data_names.append(node.attrs["data-name"])
        if node.attrs.get("name"):
            data_names.append(node.attrs["name"])

        style = _effective_style(node, rules, keyframe_names)
        style_text = ";".join(f"{prop}:{value}" for prop, value in style.items())
        attrs_text = ";".join(
            f"{name}={_normalize_attr(name, value, keyframe_names)}"
            for name, value in sorted(node.attrs.items())
            if name not in IGNORED_ATTRS and not name.startswith(IGNORE_ATTR_PREFIX)
        )
        text = node.text()

        children_parts = [walk(child, depth + 1) for child in node.children]

        shape_str = f"{node.tag}[{','.join(children_parts)}]"
        content_str = (
            f"{node.tag}{{{style_text}}}{{{attrs_text}}}{{{text}}}[{','.join(children_parts)}]"
        )
        style_parts.append(f"{node.tag}:{style_text}")
        if style_text:
            style_entries.append(f"{node.tag}:{style_text}")
        if text:
            text_parts.append(f"{node.tag}:{text}")
        if attrs_text:
            attr_parts.append(f"{node.tag}:{attrs_text}")
        content_parts.append(content_str)
        return shape_str

    child_shapes = [walk(node, 1) for node in parser.roots]
    shape_text = "|".join(child_shapes)
    content_text = "||".join(content_parts)
    shape_hash = _hash(shape_text)
    content_hash = _hash(content_text)
    style_hash = _hash("\n".join(style_parts))
    text_hash = _hash("\n".join(text_parts))
    attr_hash = _hash("\n".join(attr_parts))
    kf_hash = _hash("\n###\n".join(normalized_kfs))

    return {
        "file": path.name,
        "bytes": len(raw),
        "elements": elements,
        "max_depth": max_depth,
        "tag_counts": dict(sorted(tag_counts.items())),
        "shape_hash": shape_hash,
        "content_hash": content_hash,
        "style_hash": style_hash,
        "text_hash": text_hash,
        "attr_hash": attr_hash,
        "kf_hash": kf_hash,
        "kf_rules": len(keyframe_blocks),
        "kf_names": sorted(keyframe_names),
        "ids": sorted(ids),
        "data_names": sorted(data_names),
        "text": " ".join(text_parts)[:300],
        "tag_summary": ", ".join(f"{tag}:{count}" for tag, count in sorted(tag_counts.items())),
        "style_entries": style_entries,
    }


def grade_transition(prev: dict, cur: dict) -> dict:
    reasons: list[str] = []
    depth_delta = cur["max_depth"] - prev["max_depth"]
    if depth_delta != 0:
        reasons.append(f"嵌套深度 {prev['max_depth']}→{cur['max_depth']} ({depth_delta:+d})")
    element_delta = cur["elements"] - prev["elements"]
    if element_delta != 0:
        reasons.append(f"元素数 {prev['elements']}→{cur['elements']} ({element_delta:+d})")

    shape_changed = prev["shape_hash"] != cur["shape_hash"]
    content_changed = prev["content_hash"] != cur["content_hash"]
    if shape_changed:
        reasons.append("结构骨架变化")
    style_deltas: list[str] = []
    if content_changed:
        sub = []
        if prev["text_hash"] != cur["text_hash"]:
            sub.append("文本")
        if prev["style_hash"] != cur["style_hash"]:
            sub.append("样式")
            prev_styles = set(prev.get("style_entries", []))
            cur_styles = set(cur.get("style_entries", []))
            removed = sorted(prev_styles - cur_styles)[:2]
            added = sorted(cur_styles - prev_styles)[:2]
            for item in removed:
                style_deltas.append("-" + item[:120])
            for item in added:
                style_deltas.append("+" + item[:120])
        if prev["attr_hash"] != cur["attr_hash"]:
            sub.append("属性")
        reasons.append("内容变化" + (f"（{ '/'.join(sub) }）" if sub else ""))

    ids_changed = prev["ids"] != cur["ids"]
    names_changed = prev["data_names"] != cur["data_names"]
    kf_changed = prev["kf_hash"] != cur["kf_hash"] or prev["kf_rules"] != cur["kf_rules"]
    kf_names_changed = prev["kf_names"] != cur["kf_names"]
    if ids_changed:
        lost = sorted(set(prev["ids"]) - set(cur["ids"]))[:3]
        added = sorted(set(cur["ids"]) - set(prev["ids"]))[:3]
        reasons.append(
            f"id 变化 ({len(set(prev['ids']) & set(cur['ids']))}/{len(prev['ids'])} 保留; "
            f"丢失 {', '.join(lost) or '无'}; 新增 {', '.join(added) or '无'})"
        )
    if names_changed:
        lost = sorted(set(prev["data_names"]) - set(cur["data_names"]))[:4]
        reasons.append(
            f"name 变化 ({len(set(prev['data_names']) & set(cur['data_names']))}/{len(prev['data_names'])} 保留; "
            f"丢失 {', '.join(lost) or '无'})"
        )
    if kf_changed:
        reasons.append(f"关键帧变化 ({prev['kf_rules']}→{cur['kf_rules']} 组)")
    elif kf_names_changed:
        reasons.append("关键帧名变化")

    tag_delta = []
    for tag in sorted(set(prev["tag_counts"]) | set(cur["tag_counts"])):
        delta = cur["tag_counts"].get(tag, 0) - prev["tag_counts"].get(tag, 0)
        if delta:
            tag_delta.append(f"{tag}{delta:+d}")
    if tag_delta:
        reasons.append("标签变化: " + ", ".join(tag_delta[:8]))

    if depth_delta != 0:
        tier = "red"
    elif (
        element_delta != 0
        or shape_changed
        or content_changed
        or ids_changed
        or names_changed
        or kf_changed
        or kf_names_changed
    ):
        tier = "yellow"
    else:
        tier = "green"

    split_kind = ""
    if depth_delta == 0 and element_delta > 0:
        split_kind = "节点拆分/新增"
    elif depth_delta == 0 and element_delta < 0:
        split_kind = "节点合并/丢失"

    return {
        "tier": tier,
        "reasons": reasons,
        "depth_delta": depth_delta,
        "element_delta": element_delta,
        "shape_changed": shape_changed,
        "content_changed": content_changed,
        "identity_changed": ids_changed or names_changed,
        "kf_changed": kf_changed,
        "split_kind": split_kind,
        "tag_delta": tag_delta,
        "style_deltas": style_deltas,
    }


def classify_effect(diff_pixels, max_delta, total_pixels, mean_delta=None):
    """Grades one rendered-frame comparison: green / yellow / red."""
    if diff_pixels is None:
        return "red"
    if diff_pixels == 0:
        return "green"
    ratio = diff_pixels / total_pixels if total_pixels else 0.0
    if max_delta is not None and max_delta <= 8:
        return "yellow"
    if max_delta is not None and ratio <= 0.01 and max_delta <= 32:
        return "yellow"
    # A high-contrast 1px antialiasing edge offsets only a handful of pixels but always trips the
    # max-delta caps above. Give that case a middle tier using the whole-image mean channel error:
    # a small affected area whose total error stays below one 8-bit level per pixel is a minor
    # visual difference, not an obvious one.
    if mean_delta is not None and ratio <= 0.02 and mean_delta <= 1.0:
        return "yellow"
    return "red"
