#!/usr/bin/env python3
"""Measure PAGX <-> HTML round-trip stability across repeated generations.

For every seed the harness replays the real conversion chain while keeping
intermediates:

    P<n>.pagx --export--> H<n>.html --snapshot--> H<n>.subset.html
              --import --no-resolve--> P<n+1>.before-resolve.pagx
              --resolve--> P<n+1>.pagx

It produces two axes of information:

1. HTML structure evolution: normalized DOM metrics and a three-tier grade for
   every Hn -> Hn+1 transition (depth changed / content changed / unchanged).
   The report displays the raw exported HTML side by side for manual inspection.
2. Effect tags only: same-backend `pagx render` static frames (no animation
   clock) and, when the document has animations, frames sampled on the timeline.
   Effect differences are summarized as tags, not rendered in the report.

Usage:
    python3 tools/html-snapshot/eval-roundtrip/roundtrip.py
    python3 tools/html-snapshot/eval-roundtrip/roundtrip.py solid-card res-anim-boundary-loop
    python3 tools/html-snapshot/eval-roundtrip/roundtrip.py --rounds 3 --concurrency 4
    python3 tools/html-snapshot/eval-roundtrip/roundtrip.py --only text --no-render
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent
DEFAULT_OUT = HERE / "out" / "current"
DEFAULT_MANIFEST = HERE / "manifest.json"
DEFAULT_FRAME_FRACTIONS = (0.0, 0.25, 0.5, 0.75, 0.999)

sys.path.insert(0, str(HERE))
from html_structure import (  # noqa: E402
    analyze_html,
    classify_effect as classify_effect_frame,
    grade_transition,
)
from report import write_reports  # noqa: E402

TIER_ORDER = {"green": 0, "yellow": 1, "red": 2}


def run_command(cmd, log_path: Path, env=None, timeout=300):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(part) for part in cmd],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
    )
    log_path.write_text(
        "$ " + " ".join(str(part) for part in cmd) + "\n" + proc.stdout, encoding="utf-8"
    )
    if proc.returncode != 0:
        tail = "\n".join(proc.stdout.splitlines()[-12:])
        raise RuntimeError(
            f"command failed ({proc.returncode}): {' '.join(str(part) for part in cmd)}\n"
            f"{tail}\nlog: {log_path}"
        )


def load_pagx(path: Path):
    root = ET.parse(path).getroot()
    parents = {}
    for parent in root.iter():
        for child in parent:
            parents[child] = parent
    return root, parents


def layer_depth(node, parents) -> int:
    depth = 0
    current = node
    while current is not None:
        if current.tag == "Layer":
            depth += 1
        current = parents.get(current)
    return depth


def structure_hash(node) -> str:
    digest = hashlib.sha256()

    def walk(element):
        digest.update(element.tag.encode("utf-8"))
        digest.update(b"(")
        for child in element:
            walk(child)
        digest.update(b")")

    walk(node)
    return digest.hexdigest()[:16]


def pagx_metrics(path: Path, root, parents):
    layers = root.findall(".//Layer")
    max_depth = max((layer_depth(layer, parents) for layer in layers), default=0)
    names = {layer.get("name") for layer in layers if layer.get("name")}
    ids = {layer.get("id") for layer in layers if layer.get("id")}
    targets = {obj.get("target") for obj in root.findall(".//Object") if obj.get("target")}
    public = {
        "file": path.name,
        "layers": len(layers),
        "max_depth": max_depth,
        "structure_hash": structure_hash(root),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "names": len(names),
        "ids": len(ids),
        "animations": len(root.findall(".//Animation")),
        "animation_objects": len(root.findall(".//Object")),
        "animation_targets": len(targets),
        "keys": len(root.findall(".//Channel/Key")),
    }
    return public, {"names": names, "ids": ids, "targets": targets}


def anchor_metrics(root, parents, anchors):
    result = {}
    for label, xpath in anchors.items():
        if not xpath.startswith("//") and not xpath.startswith(".//"):
            raise ValueError(f"anchor '{label}' xpath must start with '//' or './/': {xpath}")
        query = "." + xpath if xpath.startswith("//") else xpath
        matches = root.findall(query)
        result[label] = {
            "matches": len(matches),
            "layer_depths": [layer_depth(node, parents) for node in matches],
        }
    return result


def sample_times(root, entry, override):
    if override is not None:
        return [float(value) for value in override.split(",") if value.strip()]
    if "times" in entry:
        return [float(value) for value in entry["times"]]
    duration = 0.0
    for animation in root.findall(".//Animation"):
        raw_duration = animation.get("duration")
        if raw_duration is None:
            continue
        try:
            frames = float(raw_duration)
        except ValueError:
            continue
        fps = 60.0
        raw_fps = animation.get("frameRate")
        if raw_fps:
            try:
                value = float(raw_fps)
                if value > 0:
                    fps = value
            except ValueError:
                pass
        if frames > 0:
            duration = max(duration, frames / fps)
    if duration <= 0:
        return [0.0]
    return [duration * fraction for fraction in DEFAULT_FRAME_FRACTIONS]


def viewport_size(root, entry):
    if "viewport" in entry:
        return [int(entry["viewport"][0]), int(entry["viewport"][1])]
    width, height = root.get("width"), root.get("height")
    if width is None or height is None:
        raise ValueError("root <pagx> needs width/height or a manifest viewport")
    return [int(round(float(width))), int(round(float(height)))]


def compare_frames(first: Path, second: Path):
    from PIL import Image
    import numpy as np

    image_a = np.asarray(Image.open(first).convert("RGB"), dtype=np.int16)
    image_b = np.asarray(Image.open(second).convert("RGB"), dtype=np.int16)
    if image_a.shape != image_b.shape:
        return {
            "shape_mismatch": [list(image_a.shape), list(image_b.shape)],
            "diff_pixels": None,
            "max_channel_delta": None,
            "total_pixels": int(image_a.shape[0] * image_a.shape[1]),
            "diff_ratio": None,
            "mean_delta": None,
        }
    delta = np.abs(image_a - image_b)
    differing = delta.max(axis=2) > 0
    diff_pixels = int(differing.sum())
    max_delta = int(delta.max())
    total = int(image_a.shape[0] * image_a.shape[1])
    return {
        "diff_pixels": diff_pixels,
        "max_channel_delta": max_delta,
        "total_pixels": total,
        "diff_ratio": diff_pixels / total if total else 0.0,
        "mean_delta": float(delta.sum()) / total if total else 0.0,
    }


def classify_effect(item):
    if item is None:
        return "red"
    return classify_effect_frame(
        item.get("diff_pixels"),
        item.get("max_channel_delta"),
        item.get("total_pixels") or 1,
        item.get("mean_delta"),
    )


def summarize_axis(items, animated, rendered):
    labels = (
        {"green": "动画一致", "yellow": "动画有些差异", "red": "动画差异明显"}
        if animated
        else {"green": "静态一致", "yellow": "静态有些差异", "red": "静态差异明显"}
    )
    if not rendered:
        return {"tier": "unknown", "label": "未测", "by_round": {}}
    by_round = {}
    for item in items:
        round_index = item["round"]
        entry = by_round.setdefault(round_index, {"frames": []})
        entry["frames"].append(item)
    tiers = []
    for round_index, entry in sorted(by_round.items()):
        frame_tiers = [classify_effect(item) for item in entry["frames"]]
        worst = max(frame_tiers, key=lambda tier: TIER_ORDER.get(tier, 0))
        tiers.append(worst)
        entry["tier"] = worst
        entry["max_delta"] = max(
            (item.get("max_channel_delta") or 0) for item in entry["frames"]
        )
        entry["diff_pixels"] = max((item.get("diff_pixels") or 0) for item in entry["frames"])
        entry["max_ratio"] = max((item.get("diff_ratio") or 0.0) for item in entry["frames"])
        entry["mean_delta"] = max((item.get("mean_delta") or 0.0) for item in entry["frames"])
        entry.pop("frames", None)
    if not tiers:
        return {"tier": "unknown", "label": "未测", "by_round": {}}
    overall = max(tiers, key=lambda tier: TIER_ORDER.get(tier, 0))
    return {
        "tier": overall,
        "label": labels[overall],
        "by_round": {str(key): value for key, value in sorted(by_round.items())},
    }


def resolve_seed_path(entry):
    candidate = ROOT / entry["file"]
    if candidate.is_file():
        return candidate
    candidate = HERE / entry["file"]
    if candidate.is_file():
        return candidate
    raise FileNotFoundError(f"seed file not found: {entry['file']}")


def measure_seed(entry, args):
    seed_id = entry["id"]
    seed_path = resolve_seed_path(entry)
    seed_dir = args.out / seed_id
    if seed_dir.exists():
        shutil.rmtree(seed_dir)
    frames_dir = seed_dir / "frames"
    logs_dir = seed_dir / "logs"
    frames_dir.mkdir(parents=True)
    logs_dir.mkdir(parents=True)

    is_html_seed = seed_path.suffix.lower() in (".html", ".htm")
    first_pagx = seed_dir / "P1.pagx"

    if is_html_seed:
        html0 = seed_dir / "H0.html"
        shutil.copyfile(seed_path, html0)
        subset0 = seed_dir / "H0.subset.html"
        run_command(
            [
                "node",
                args.snapshot_js,
                html0,
                "-o",
                subset0,
                "--browser-engine",
                args.browser_engine,
                "--capture-animations",
                "--no-reduced-motion",
            ],
            logs_dir / "snapshot-H0.log",
        )
        before_resolve = seed_dir / "P1.before-resolve.pagx"
        run_command(
            [
                args.pagx_bin,
                "import",
                "--input",
                subset0,
                "--output",
                before_resolve,
                "--format",
                "html",
                "--no-resolve",
            ],
            logs_dir / "import-H0.log",
            env={**os.environ, "PAGX_HTML_SNAPSHOT": "0"},
        )
        shutil.copyfile(before_resolve, first_pagx)
        run_command([args.pagx_bin, "resolve", first_pagx], logs_dir / "resolve-H0.log")
    else:
        shutil.copyfile(seed_path, first_pagx)

    first_root, _ = load_pagx(first_pagx)
    times = sample_times(first_root, entry, args.times)
    viewport = viewport_size(first_root, entry)
    anchors = entry.get("anchors", {})
    has_animation = bool(first_root.findall(".//Animation"))

    generations = []
    identity_sets = []
    resolve_records = []

    for round_index in range(1, args.rounds + 2):
        pagx_path = seed_dir / f"P{round_index}.pagx"
        root, parents = load_pagx(pagx_path)
        pagx_public, identity = pagx_metrics(pagx_path, root, parents)
        identity_sets.append(identity)
        generation = {
            "round": round_index,
            "pagx": pagx_public,
            "anchors": anchor_metrics(root, parents, anchors),
        }
        if not args.no_render:
            static_path = frames_dir / f"P{round_index}-static.png"
            run_command(
                [
                    args.pagx_bin,
                    "render",
                    pagx_path,
                    "--background",
                    "#FFFFFF",
                    "-o",
                    static_path,
                ],
                logs_dir / f"render-P{round_index}-static.log",
            )
            generation["static_frame"] = f"frames/P{round_index}-static.png"
            if has_animation:
                frames = []
                for index, seconds in enumerate(times):
                    frame_path = frames_dir / f"P{round_index}-{index}.png"
                    run_command(
                        [
                            args.pagx_bin,
                            "render",
                            pagx_path,
                            "--background",
                            "#FFFFFF",
                            "--time",
                            f"{seconds:.6f}",
                            "-o",
                            frame_path,
                        ],
                        logs_dir / f"render-P{round_index}-{index}.log",
                    )
                    frames.append({"time": seconds, "file": f"frames/P{round_index}-{index}.png"})
                generation["frames"] = frames
        generations.append(generation)

        html_path = seed_dir / f"H{round_index}.html"
        run_command(
            [
                args.pagx_bin,
                "export",
                "--input",
                pagx_path,
                "--output",
                html_path,
                "--format",
                "html",
                "--html-animations",
            ],
            logs_dir / f"export-H{round_index}.log",
        )
        generation["html"] = analyze_html(html_path)
        generation["html"]["file"] = f"H{round_index}.html"

        if round_index > args.rounds:
            break

        subset_path = seed_dir / f"H{round_index}.subset.html"
        run_command(
            [
                "node",
                args.snapshot_js,
                html_path,
                "-o",
                subset_path,
                "--browser-engine",
                args.browser_engine,
                "--viewport-width",
                viewport[0],
                "--viewport-height",
                viewport[1],
                "--capture-animations",
                "--no-reduced-motion",
            ],
            logs_dir / f"snapshot-H{round_index}.log",
        )
        before_resolve = seed_dir / f"P{round_index + 1}.before-resolve.pagx"
        run_command(
            [
                args.pagx_bin,
                "import",
                "--input",
                subset_path,
                "--output",
                before_resolve,
                "--format",
                "html",
                "--no-resolve",
            ],
            logs_dir / f"import-H{round_index}.log",
            env={**os.environ, "PAGX_HTML_SNAPSHOT": "0"},
        )
        after_resolve = seed_dir / f"P{round_index + 1}.pagx"
        shutil.copyfile(before_resolve, after_resolve)
        run_command([args.pagx_bin, "resolve", after_resolve], logs_dir / f"resolve-H{round_index}.log")
        before_root, _ = load_pagx(before_resolve)
        after_root, _ = load_pagx(after_resolve)
        resolve_records.append(
            {
                "round": round_index + 1,
                "before_layers": len(before_root.findall(".//Layer")),
                "after_layers": len(after_root.findall(".//Layer")),
            }
        )

    base_identity = identity_sets[0]
    for generation, identity in zip(generations, identity_sets):
        generation["pagx"]["names_preserved"] = len(identity["names"] & base_identity["names"])
        generation["pagx"]["ids_preserved"] = len(identity["ids"] & base_identity["ids"])
        generation["pagx"]["targets_preserved"] = len(
            identity["targets"] & base_identity["targets"]
        )

    html_gens = [gen["html"] for gen in generations]
    first_html = html_gens[0]
    for html in html_gens:
        html["ids_preserved"] = len(set(html["ids"]) & set(first_html["ids"]))
        html["names_preserved"] = len(set(html["data_names"]) & set(first_html["data_names"]))
        html["kf_names_preserved"] = len(set(html["kf_names"]) & set(first_html["kf_names"]))
        html["ids_vs_first"] = f"{html['ids_preserved']}/{len(first_html['ids'])}"
        html["names_vs_first"] = f"{html['names_preserved']}/{len(first_html['data_names'])}"
        html["kf_names_vs_first"] = (
            f"{html['kf_names_preserved']}/{len(first_html['kf_names'])}"
        )
    transitions = []
    for index in range(1, len(html_gens)):
        grade = grade_transition(html_gens[index - 1], html_gens[index])
        grade["from_round"] = index
        grade["to_round"] = index + 1
        transitions.append(grade)
    for html in html_gens:
        html.pop("style_entries", None)

    first_tier = transitions[0]["tier"] if transitions else "green"
    late_tiers = [tr["tier"] for tr in transitions[1:]] or [first_tier]
    late_tier = max(late_tiers, key=lambda tier: TIER_ORDER[tier])
    overall_tier = max((tr["tier"] for tr in transitions), key=lambda tier: TIER_ORDER[tier], default="green")
    structure = {
        "transitions": transitions,
        "first_tier": first_tier,
        "late_tier": late_tier,
        "overall_tier": overall_tier,
        "html_depth": [gen["max_depth"] for gen in html_gens],
        "html_elements": [gen["elements"] for gen in html_gens],
        "pagx_layers": [gen["pagx"]["layers"] for gen in generations],
        "pagx_depth": [gen["pagx"]["max_depth"] for gen in generations],
        "pagx_keys": [gen["pagx"]["keys"] for gen in generations],
        "pagx_targets": [gen["pagx"]["animation_targets"] for gen in generations],
    }

    static_fidelity = []
    animation_fidelity = []
    if not args.no_render:
        base_static = seed_dir / generations[0]["static_frame"]
        for generation in generations[1:]:
            static_fidelity.append(
                {
                    "round": generation["round"],
                    **compare_frames(base_static, seed_dir / generation["static_frame"]),
                }
            )
        if has_animation:
            base_anim = {
                frame["time"]: seed_dir / frame["file"] for frame in generations[0].get("frames", [])
            }
            for generation in generations[1:]:
                for frame in generation.get("frames", []):
                    animation_fidelity.append(
                        {
                            "round": generation["round"],
                            "time": frame["time"],
                            **compare_frames(base_anim[frame["time"]], seed_dir / frame["file"]),
                        }
                    )

    effect = {
        "has_animation": has_animation,
        "static": summarize_axis(static_fidelity, animated=False, rendered=not args.no_render),
        "animation": summarize_axis(
            animation_fidelity, animated=True, rendered=(not args.no_render and has_animation)
        )
        if has_animation
        else None,
    }
    if args.no_render:
        effect["static"] = summarize_axis([], animated=False, rendered=False)

    checks = evaluate_expectations(entry, generations)
    report = {
        "seed": seed_id,
        "description": entry.get("description", ""),
        "family": entry.get("family", ""),
        "source": entry.get("source", "seed"),
        "seed_file": entry["file"],
        "rounds": args.rounds,
        "times": times,
        "viewport": viewport,
        "generations": generations,
        "resolve": resolve_records,
        "static_fidelity": static_fidelity,
        "animation_fidelity": animation_fidelity,
        "structure": structure,
        "effect": effect,
        "checks": checks,
        "metrics_notes": {
            "identity": "Preserved counts compare identifier strings with P1; equal labels do not prove the same node.",
            "structure_hash": "Ordered tag tree only; HTML content hash additionally compares normalized text/styles/attrs and keyframes.",
            "effect": "Same-backend pagx render; static frame has no --time; animation frames sample P1's timeline window.",
        },
    }
    (seed_dir / "report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return report


def compare_expectation(expected, actual):
    checked = min(len(expected), len(actual))
    matches = actual[:checked] == expected[:checked]
    return {
        "expected": expected,
        "actual": actual,
        "partial": len(actual) < len(expected),
        "passed": matches,
    }


def evaluate_expectations(entry, generations):
    expectations = entry.get("expect", {})
    checks = []
    if "layers" in expectations:
        got = [gen["pagx"]["layers"] for gen in generations]
        checks.append({"name": "layers", **compare_expectation(expectations["layers"], got)})
    if "max_depth" in expectations:
        got = [gen["pagx"]["max_depth"] for gen in generations]
        checks.append({"name": "max_depth", **compare_expectation(expectations["max_depth"], got)})
    for label, expected in expectations.get("anchors", {}).items():
        got = []
        for gen in generations:
            depths = gen["anchors"].get(label, {}).get("layer_depths", [])
            got.append(depths[0] if len(depths) == 1 else depths)
        checks.append({"name": f"anchor:{label}", **compare_expectation(expected, got)})
    return checks


def print_progress(done, total, entry):
    name = entry.get("file") or entry.get("id", "?")
    print(f"[{done}/{total}] {name}", flush=True)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Measure HTML <-> PAGX round-trip evolution.")
    parser.add_argument("seeds", nargs="*", help="seed ids from the manifest (default: all)")
    parser.add_argument("--rounds", type=int, default=3, help="number of round-trips (default: 3)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="output directory")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument(
        "--pagx-bin", default=os.environ.get("PAGX_BIN", str(ROOT / "cmake-build-debug/pagx"))
    )
    parser.add_argument("--snapshot-js", default=str(ROOT / "tools/html-snapshot/snapshot.js"))
    parser.add_argument("--browser-engine", default="playwright")
    parser.add_argument("--times", default=None, help="comma separated sample times in seconds")
    parser.add_argument("--no-render", action="store_true", help="skip rendering and effect tags")
    parser.add_argument("--only", action="append", default=[], help="only run seeds matching substring")
    parser.add_argument("--concurrency", type=int, default=3)
    parser.add_argument("--check", action="store_true", help="exit nonzero when expectations fail")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    args.out = args.out.resolve()
    pagx_bin = Path(args.pagx_bin)
    if not pagx_bin.is_file() or not os.access(pagx_bin, os.X_OK):
        print(f"roundtrip: pagx binary not executable: {pagx_bin}", file=sys.stderr)
        return 2
    args.pagx_bin = str(pagx_bin)
    if not Path(args.snapshot_js).is_file():
        print(f"roundtrip: snapshot.js not found: {args.snapshot_js}", file=sys.stderr)
        return 2
    if not args.no_render:
        try:
            import numpy  # noqa: F401
            import PIL  # noqa: F401
        except ImportError as error:
            print(f"roundtrip: rendering needs Pillow and NumPy: {error}", file=sys.stderr)
            return 2
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    entries = manifest.get("seeds", [])
    if args.seeds:
        wanted = set(args.seeds)
        known = {entry["id"] for entry in entries}
        unknown = wanted - known
        if unknown:
            print(f"roundtrip: unknown seed ids: {sorted(unknown)}", file=sys.stderr)
            return 2
        entries = [entry for entry in entries if entry["id"] in wanted]
    if args.only:
        entries = [
            entry for entry in entries if any(needle in entry["id"] for needle in args.only)
        ]
    if not entries:
        print("roundtrip: no seeds matched", file=sys.stderr)
        return 2

    args.out.mkdir(parents=True, exist_ok=True)
    reports = []
    failures = []
    started = time.time()
    total = len(entries)
    done = 0
    if args.concurrency <= 1:
        for entry in entries:
            try:
                report = measure_seed(entry, args)
                reports.append(report)
                done += 1
                print_progress(done, total, entry)
            except Exception as error:  # noqa: BLE001
                done += 1
                print(
                    f"[{done}/{total}] FAILED: {entry['id']}: {error}",
                    file=sys.stderr,
                    flush=True,
                )
                failures.append({"seed": entry["id"], "error": str(error)})
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
            futures = {pool.submit(measure_seed, entry, args): entry for entry in entries}
            for future in concurrent.futures.as_completed(futures):
                entry = futures[future]
                try:
                    report = future.result()
                    reports.append(report)
                    done += 1
                    print_progress(done, total, entry)
                except Exception as error:  # noqa: BLE001
                    done += 1
                    print(
                        f"[{done}/{total}] FAILED: {entry['id']}: {error}",
                        file=sys.stderr,
                        flush=True,
                    )
                    failures.append({"seed": entry["id"], "error": str(error)})
    print(f"all cases processed: {len(reports)} ok, {len(failures)} failed; writing report...", flush=True)
    reports.sort(key=lambda r: r["seed"])
    meta = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "rounds": args.rounds,
        "case_count": len(reports),
        "failures": failures,
        "elapsed_seconds": round(time.time() - started, 1),
        "manifest": str(args.manifest),
    }
    write_reports(args.out, reports, meta)
    print(f"artifacts: {args.out}")
    print(f"report: {args.out / 'index.html'}")
    if failures:
        print(f"failed seeds: {[item['seed'] for item in failures]}", file=sys.stderr)
        return 1
    mismatched = [
        report["seed"]
        for report in reports
        if any(not check["passed"] for check in report["checks"])
    ]
    if args.check and mismatched:
        print(f"expectation mismatches: {mismatched}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
