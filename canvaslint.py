#!/usr/bin/env python3
"""canvaslint — declaration lint for image prompt / spec text.

canvaslint checks the *declaration itself* (prompt + reproduction
metadata + review record) before any image is generated. It does not
look at pixels and it cannot judge whether a generation model will
follow the declaration, or whether a weight / negative prompt will
have the intended effect. That is framecheck's layer (post-generation
pixel checks); the spec engine that produces these declarations is
stillframe. canvaslint is only the lint layer in between.

Input format: plain text, one ``label: value`` per line. Labels are
case-insensitive; leading ``-``/``*`` bullets and ``**bold**`` around
the label are tolerated. Canonical example::

    subject: a lighthouse keeper (weathered coat:1.2)
    action: raising a lantern
    setting: rocky shore at dusk
    style: woodcut print
    lighting: low warm lantern light
    negative: blurry, extra fingers
    model: example-model-v1
    seed: 42
    sampler: euler_a
    steps: 30
    guidance: 7.5
    width: 1024
    height: 1024
    condition_conflict: axes=pose, lighting
    trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1
    skill_packs: choreo@0123456789abcdef0123456789abcdef01234567

Aliases: ``negative_prompt`` -> ``negative``;
``guidance_scale`` / ``cfg_scale`` / ``cfg`` -> ``guidance``.

stillframe DSL input is also read: ``field subject: "..." count=1``
lines supply the five fields (quoted text), and
``frame(width=1024, height=1024)`` supplies width/height metadata.
Label-format lines may be mixed in for the remaining metadata
(model/seed/...); the metadata rules themselves are unchanged.

Result shape (library and ``--json`` CLI output alike) is the common
verdict/1 shape plus the legacy ``issues`` list::

    {"schema": "verdict/1", "tool": "canvaslint", "passed": bool,
     "lint": [{"rule": str, "ok": False,
               "severity": "error"|"warning"|"note"|"none",
               "detail": str, "line": int | None}, ...],
     "errors": [failed error lint], "warnings": [failed warning lint],
     "issues": [{"rule": str, "severity": "error"|"warning",
                  "line": int | None, "detail": str}, ...]}

Severity values follow SARIF 2.1.0 ``level``
(error|warning|note|none); "warn" is never emitted. ``issues`` is
kept for backward compatibility; ``lint`` is the canonical form.

trace/1 identity: the result also carries ``trace_id`` (the declared
``trace_id:`` chain, or None), ``content_hash`` (first 12 hex chars
of the sha256 of the whitespace-normalised declaration body) and
``skill_packs`` (``{repo: commit_sha}`` parsed from the
``skill_packs:`` line). ``trace_id`` + ``content_hash`` are the join
key across pipeline stages (beat -> shot -> DSL -> frame -> check);
an issue's ``line`` is only a human hint for locating the problem in
the current file — inserting a declaration shifts line numbers, so
``line`` must never be used as a cross-stage join key. Missing
``trace_id`` / ``skill_packs`` warn rather than error, so legacy
declarations without them still pass.

``passed`` is True when there are no ``error``-severity issues.
Warnings are reported but do not fail the lint. CLI exit code is
0 when passed, 1 when not (2 for usage / IO errors).

Vector layer declaration lint (2026-12-19, design
``vector-layer-design-20261219.md`` sections 5-6): optional ``vector_*``
lines carry JSON declarations on top of the ``label: value`` lines:

    vector_layers: {"layers": {...}, "couplings": [...], "dial": "cinematic"}
    vector_layer: {"name": "style", "anchor_radius": 0.35, "palette_shares": [0.6, 0.3, 0.1]}
    vector_coupling: {"from": "subject.velocity", "to": "camera.velocity", "gain": 0.65, "lag_frames": 4, "transfer": "spring"}
    vector_motion: {"layer": "subject", "mode": "absolute"}

Rules (all skipped when no ``vector_*`` line is present):

- ``vector_cycle_divergence`` (error)  coupling cycle whose sum |gain| > 1
  (dial gain_scale applied) — feedback divergence is blocked.
- ``vector_cycle`` (warning)           cycle with sum |gain| <= 1.
- ``vector_background_independent`` (error)  background declared independent,
  or a non-camera edge drives a parallax channel.
- ``vector_parallax_sign`` (error)     camera -> background.parallax edge with
  gain >= 0 (parallax sign must be -camera direction).
- ``vector_axis_side_conflict`` (error)  camera axis_side conflicting signs or
  not +-1; ``vector_axis_side_target`` (warning) edge targeting axis_side.
- ``vector_anchor_radius_exceeded`` (error)  style anchor_radius > 0.5 (an
  assumed ceiling) or negative; ``vector_style_anchor_missing`` (warning) when
  anchor_radius is null.
- ``vector_double_count`` (error)      subject absolute motion AND camera
  absolute motion declared/worded at the same time (design 5.3).
- ``vector_affect_reverse_inference`` (error)  style -> affect edge.
- ``vector_channel_unknown`` / ``vector_transfer_unknown`` / ``vector_format``
  / ``vector_layer_unknown`` / ``vector_frame`` (add framing/field checks).
- ``vector_fixed_anchor_missing`` (warning) every layer has an incoming edge.
- ``vector_palette_shares_invalid`` (error) / ``vector_palette_shares_sum``
  (warning) for style palette shares.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

__all__ = ["lint_text", "lint_file", "compare_ab", "parse_fields",
           "content_hash", "parse_trace_id", "parse_skill_packs",
           "FIVE_FIELDS", "METADATA_FIELDS", "MAX_WEIGHT",
           "TRACE_STAGES", "KNOWN_SKILL_PACKS",
           "MAX_STYLE_ANCHOR_RADIUS", "VECTOR_TRANSFERS", "VECTOR_DIALS"]

# The five prompt fields, in required order.
FIVE_FIELDS = ["subject", "action", "setting", "style", "lighting"]

# Reproduction metadata that must accompany a spec. A seed alone does
# not reproduce anything; the whole set is required.
METADATA_FIELDS = ["model", "seed", "sampler", "steps",
                   "guidance", "width", "height"]

# Assumption, stated explicitly: weights above this are flagged as
# excessive. This is a lint heuristic, not a measured effect limit —
# the right ceiling depends on the model/parser, which canvaslint
# cannot see. 1.5 is the assumed threshold.
MAX_WEIGHT = 1.5

# trace/1: pipeline stages in chain order. A trace_id is one or more
# ``<stage>:<slug>`` segments joined by ``>``, stages strictly
# increasing in this order, e.g. ``beat:duel>shot:wide-1>dsl:keeper``.
# The slug is the stable per-stage name; together with content_hash
# it joins beat -> shot -> DSL -> generated frame -> check result
# across repos, where line numbers cannot (insertions shift them).
TRACE_STAGES = ["beat", "shot", "dsl", "frame", "check"]

_TRACE_SEGMENT_RE = re.compile(r"([a-z]+):([a-z0-9_-]+)")

# Skill-pack repos whose commit hash belongs in the reproduction
# metadata: model/seed/steps alone do not reproduce a declaration
# whose meaning depends on the skill pack version that produced it.
KNOWN_SKILL_PACKS = [
    "worldskill", "scenarioskill", "characterskill", "affectskill",
    "directingskill", "choreo", "swordskill", "danceskill",
    "stillframe", "canvaslint", "framecheck", "stillgen",
]

_SKILL_PACK_ENTRY_RE = re.compile(r"([A-Za-z][A-Za-z0-9_-]*)@([0-9a-fA-F]{40})")

ALIASES = {
    "negative_prompt": "negative",
    "guidance_scale": "guidance",
    "cfg_scale": "guidance",
    "cfg": "guidance",
}

_LABEL_RE = re.compile(
    r"^\s*[-*]?\s*\*{0,2}([A-Za-z][A-Za-z0-9_-]*)\*{0,2}\s*:\s*(.*)$")

# stillframe DSL: field <name>: "<text>" [key=value ...]
_DSL_FIELD_RE = re.compile(
    r'^\s*field\s+([A-Za-z][A-Za-z0-9_-]*)\s*:\s*"([^"]*)"')
# stillframe DSL: frame(width=1024, height=1024)
_DSL_FRAME_RE = re.compile(r"^\s*frame\s*\((.*)\)\s*$")

# Parenthesised group containing a colon: candidate weight syntax
# ``(term:1.2)``. Groups without a colon are plain parentheses.
_PAREN_COLON_RE = re.compile(r"\(([^()]*)\)")

_TOTAL_SCORE_RE = re.compile(r"\btotal[_ -]score\b\s*[:=]", re.IGNORECASE)

_NUMERIC_METADATA = {"seed", "steps", "width", "height"}       # integers
_FLOAT_METADATA = {"guidance"}                                  # numbers

# --- vector layer declaration lint (2026-12-19) --------------------------
# Design: vector-layer-design-20261219.md.  All limits/dial scales are
# ASSUMED starting values shared with choreo/vector_layers.py.
VECTOR_LAYERS = ("style", "background", "camera", "affect", "subject")
# Channel names per layer (same table as choreo/vector_layers.py CHANNELS).
VECTOR_CHANNELS = {
    "style": (
        "intensity", "saturation", "line_width", "smear_length",
        "frame_hold", "grain", "palette_0", "palette_1", "palette_2",
        "palette_3", "contrast", "bloom", "chromatic_shift",
        "brush_jitter", "vignette", "temperature"),
    "background": (
        "parallax", "speed_near", "speed_mid", "speed_far", "horizon_y",
        "fog_density", "particle_flow_x", "particle_flow_y", "wind_x",
        "wind_y", "ambient_sway", "env_parallax"),
    "camera": (
        "pos_x", "pos_y", "pos_z", "velocity", "vel_y", "vel_z",
        "accel", "lens_mm", "axis_side"),
    "affect": (
        "arousal", "valence", "tension", "anger", "fear", "joy",
        "sadness", "dominance"),
    "subject": (
        "pos_x", "pos_y", "velocity", "accel", "impact_energy",
        "facing"),
}
VECTOR_TRANSFERS = ("linear", "saturating", "impulse_decay", "spring",
                    "hold_step")
VECTOR_DIALS = {
    "realistic": {"gain_scale": 1.0, "clamp_scale": 1.0, "hold_scale": 1.0},
    "cinematic": {"gain_scale": 1.35, "clamp_scale": 1.15, "hold_scale": 1.5},
    "cartoon": {"gain_scale": 2.0, "clamp_scale": 1.5, "hold_scale": 3.0},
}
MAX_STYLE_ANCHOR_RADIUS = 0.5
VECTOR_PARALLAX_TARGETS = ("background.parallax", "background.speed_near",
                           "background.speed_mid", "background.speed_far")
_VECTOR_MULTI_LABELS = {"vector_layer", "vector_coupling", "vector_motion"}
_VECTOR_LABEL_RE = re.compile(
    r"^\s*[-*]?\s*\*{0,2}(vector_layers|vector_layer|vector_coupling|"
    r"vector_motion)\*{0,2}\s*:\s*(.*)$", re.IGNORECASE)
_SUBJECT_ABS_MARKER = "피사체 절대 운동"
_CAMERA_ABS_MARKER = "카메라 절대 운동"


def _issue(rule, severity, line, detail):
    return {"rule": rule, "severity": severity, "line": line,
            "detail": detail}


def parse_fields(text):
    """Parse ``label: value`` lines.

    Returns ``(fields, duplicates)`` where ``fields`` maps canonical
    label -> ``(value, line_number)`` (first occurrence wins) and
    ``duplicates`` is a list of ``(label, line_number)`` for repeats.
    Line numbers are 1-based.
    """
    fields = {}
    duplicates = []

    def put(label, value, lineno):
        if label in fields:
            duplicates.append((label, lineno))
        else:
            fields[label] = (value, lineno)

    for lineno, raw in enumerate(text.splitlines(), start=1):
        m = _DSL_FIELD_RE.match(raw)
        if m:  # stillframe DSL field line -> one of the five fields
            put(m.group(1).lower().replace("-", "_"),
                m.group(2).strip(), lineno)
            continue
        m = _DSL_FRAME_RE.match(raw)
        if m:  # stillframe DSL frame(...) -> width/height metadata
            for key, value in re.findall(
                    r"(width|height)\s*=\s*([0-9]+)", m.group(1)):
                put(key, value, lineno)
            continue
        m = _LABEL_RE.match(raw)
        if not m:
            continue
        label = m.group(1).lower().replace("-", "_")
        label = ALIASES.get(label, label)
        put(label, m.group(2).strip(), lineno)
    return fields, duplicates


def content_hash(text):
    """First 12 hex chars of the sha256 of the normalised body.

    Normalisation: CRLF/CR -> LF, each line stripped with internal
    whitespace runs collapsed to one space, blank lines dropped.
    Reformatting or shifting lines therefore keeps the hash, while
    any content change (including an inserted declaration) changes
    it — the drift detector that pairs with the stable trace_id.
    """
    lines = [" ".join(line.split()) for line in
             text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    normalised = "\n".join(line for line in lines if line)
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()[:12]


def parse_trace_id(value):
    """Parse a trace/1 id into ``[(stage, slug), ...]``.

    Raises ValueError with a human-readable reason on any format
    problem: unknown stage, bad slug (``[a-z0-9_-]+``), empty
    segment, or stages out of pipeline order / repeated.
    """
    segments = []
    last_index = -1
    for raw in value.split(">"):
        segment = raw.strip()
        m = _TRACE_SEGMENT_RE.fullmatch(segment)
        if not m:
            raise ValueError(
                f"segment '{segment}' is not of the form "
                f"<stage>:<slug> with slug matching [a-z0-9_-]+")
        stage, slug = m.groups()
        if stage not in TRACE_STAGES:
            raise ValueError(
                f"unknown stage '{stage}' "
                f"(expected one of {'/'.join(TRACE_STAGES)})")
        index = TRACE_STAGES.index(stage)
        if index <= last_index:
            raise ValueError(
                f"stage '{stage}' is repeated or out of order; "
                f"stages must follow {' > '.join(TRACE_STAGES)}")
        last_index = index
        segments.append((stage, slug))
    if not segments:
        raise ValueError("trace_id is empty")
    return segments


def parse_skill_packs(value):
    """Parse ``name@<40-hex>[, name@<40-hex> ...]`` into a dict.

    Hashes are lowercased. Raises ValueError on a malformed entry
    (missing ``@``, hash not exactly 40 hex chars) or a repo listed
    twice. Unknown repo names are *not* an error here; the lint
    layer warns about them.
    """
    packs = {}
    for raw in value.split(","):
        entry = raw.strip()
        if not entry:
            raise ValueError("empty entry in skill_packs list")
        m = _SKILL_PACK_ENTRY_RE.fullmatch(entry)
        if not m:
            raise ValueError(
                f"entry '{entry}' is not of the form "
                f"<repo>@<40-hex commit sha>")
        name, sha = m.groups()
        if name in packs:
            raise ValueError(f"skill pack '{name}' is listed twice")
        packs[name] = sha.lower()
    if not packs:
        raise ValueError("skill_packs is empty")
    return packs


def _check_trace_id(fields, issues):
    """Return the declared trace_id string, or None."""
    if "trace_id" not in fields:
        issues.append(_issue(
            "trace_id_missing", "warning", None,
            "no trace_id declared ('trace_id:' line absent); without "
            "it this declaration cannot be joined to its beat/shot/"
            "frame/check records — line numbers shift on insertion "
            "and are not a join key"))
        return None
    value, line = fields["trace_id"]
    if not value:
        issues.append(_issue(
            "trace_id_format", "error", line,
            "'trace_id:' is present but empty"))
        return None
    try:
        parse_trace_id(value)
    except ValueError as exc:
        issues.append(_issue(
            "trace_id_format", "error", line,
            f"trace_id '{value}' is malformed: {exc}; recommended "
            "form is 'beat:<slug>>shot:<slug>>dsl:<slug>'"))
        return None
    # Normalised form (no spaces around '>') is the join key.
    return ">".join(segment.strip() for segment in value.split(">"))


def _check_skill_packs(fields, issues):
    """Return the parsed {repo: commit_sha} dict ({} if absent/bad)."""
    if "skill_packs" not in fields:
        issues.append(_issue(
            "skill_packs_missing", "warning", None,
            "no skill_packs declared ('skill_packs:' line absent); "
            "record the skill-pack commit hashes (e.g. "
            "'skill_packs: choreo@<40-hex>') or the declaration "
            "cannot be reproduced against the pack version that "
            "produced it"))
        return {}
    value, line = fields["skill_packs"]
    if not value:
        issues.append(_issue(
            "skill_packs_format", "error", line,
            "'skill_packs:' is present but empty"))
        return {}
    try:
        packs = parse_skill_packs(value)
    except ValueError as exc:
        issues.append(_issue(
            "skill_packs_format", "error", line,
            f"skill_packs '{value}' is malformed: {exc}"))
        return {}
    for name in packs:
        if name not in KNOWN_SKILL_PACKS:
            issues.append(_issue(
                "skill_packs_unknown", "warning", line,
                f"skill pack '{name}' is not a known repo "
                f"({', '.join(KNOWN_SKILL_PACKS)}); check for a typo"))
    return packs


def _check_five_fields(fields, issues):
    present = []
    for name in FIVE_FIELDS:
        if name not in fields:
            issues.append(_issue(
                "five_field_missing", "error", None,
                f"required prompt field '{name}' is missing"))
        else:
            value, line = fields[name]
            present.append((name, line))
            if not value:
                issues.append(_issue(
                    "five_field_empty", "error", line,
                    f"prompt field '{name}' is present but empty"))
    # Order: the fields that are present must appear in canonical
    # order. Report each adjacent inversion once.
    order_index = {name: i for i, name in enumerate(FIVE_FIELDS)}
    present.sort(key=lambda item: item[1])  # document order
    for (prev_name, _), (name, line) in zip(present, present[1:]):
        if order_index[name] < order_index[prev_name]:
            issues.append(_issue(
                "five_field_order", "error", line,
                f"prompt field '{name}' appears after '{prev_name}'; "
                f"required order is {'/'.join(FIVE_FIELDS)}"))


def _check_weights(text, issues):
    for lineno, raw in enumerate(text.splitlines(), start=1):
        for m in _PAREN_COLON_RE.finditer(raw):
            inner = m.group(1)
            if ":" not in inner:
                continue
            term, _, weight = inner.rpartition(":")
            term, weight = term.strip(), weight.strip()
            # A colon group is only treated as weight syntax when the
            # part after the last colon looks like a weight attempt:
            # numeric-ish, or the term side is a plain prompt term and
            # the weight side is a single token. Prose such as
            # "(note: see appendix)" has spaces after the colon value
            # and is left alone.
            if " " in weight:
                continue
            if not term:
                issues.append(_issue(
                    "weight_syntax", "error", lineno,
                    f"weight syntax '({inner})' has an empty term"))
                continue
            try:
                value = float(weight)
            except ValueError:
                issues.append(_issue(
                    "weight_syntax", "error", lineno,
                    f"weight syntax '({inner})' is not of the form "
                    f"(term:number)"))
                continue
            if value <= 0:
                issues.append(_issue(
                    "weight_syntax", "error", lineno,
                    f"weight {value:g} in '({inner})' is not positive"))
            elif value > MAX_WEIGHT:
                issues.append(_issue(
                    "weight_excessive", "warning", lineno,
                    f"weight {value:g} in '({inner})' exceeds the "
                    f"assumed ceiling of {MAX_WEIGHT:g} "
                    f"(heuristic assumption, not a measured limit)"))


def _check_negative(fields, issues):
    if "negative" not in fields:
        issues.append(_issue(
            "negative_missing", "warning", None,
            "no negative prompt declared ('negative:' line absent); "
            "declare one, or an explicit value, so the exclusion is "
            "part of the spec"))
    else:
        value, line = fields["negative"]
        if not value:
            issues.append(_issue(
                "negative_empty", "error", line,
                "'negative:' is present but empty"))


def _check_metadata(fields, issues):
    present = [name for name in METADATA_FIELDS if name in fields]
    for name in METADATA_FIELDS:
        if name not in fields:
            issues.append(_issue(
                "metadata_missing", "error", None,
                f"reproduction metadata field '{name}' is missing"))
            continue
        value, line = fields[name]
        if not value:
            issues.append(_issue(
                "metadata_empty", "error", line,
                f"reproduction metadata field '{name}' is empty"))
            continue
        if name in _NUMERIC_METADATA and not re.fullmatch(r"-?\d+", value):
            issues.append(_issue(
                "metadata_value", "error", line,
                f"metadata field '{name}' should be an integer, "
                f"got '{value}'"))
        elif name in _FLOAT_METADATA:
            try:
                float(value)
            except ValueError:
                issues.append(_issue(
                    "metadata_value", "error", line,
                    f"metadata field '{name}' should be a number, "
                    f"got '{value}'"))
    # Seed stored without the rest of the reproduction set: the seed
    # alone cannot reproduce the image, so flag the record shape
    # separately from the individual missing-field errors.
    if "seed" in fields and len(present) < len(METADATA_FIELDS):
        missing = [n for n in METADATA_FIELDS if n not in fields]
        issues.append(_issue(
            "seed_alone", "warning", fields["seed"][1],
            "seed is recorded without the full reproduction metadata "
            f"(missing: {', '.join(missing)}); a seed alone does not "
            "reproduce an image"))


def _check_condition_conflict(fields, issues):
    if "condition_conflict" not in fields:
        return
    value, line = fields["condition_conflict"]
    if value.lower() in ("none", "no", "없음"):
        return  # explicitly declared: no conflict
    m = re.search(r"axes\s*[:=]\s*(.+)$", value, re.IGNORECASE)
    axes = []
    if m:
        axes = [a.strip() for a in re.split(r"[,/]", m.group(1))
                if a.strip()]
    if not axes:
        issues.append(_issue(
            "condition_conflict_axes", "error", line,
            "condition_conflict record does not enumerate the "
            "conflict axes; write 'condition_conflict: "
            "axes=<axis>, <axis>' or 'condition_conflict: none'"))


def _check_total_score(text, issues):
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if _TOTAL_SCORE_RE.search(raw):
            issues.append(_issue(
                "total_score", "warning", lineno,
                "review record contains a total score; record "
                "fulfilment per instruction instead of collapsing "
                "it into one number"))


def _vissue(rule, severity, line, detail):
    return _issue(rule, severity, line, detail)


def _v_is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and value == value and value not in (float("inf"), float("-inf")))


def _v_parse_address(address):
    """'layer.channel' -> (layer, channel, ok). ok False on unknown layer/channel."""
    if not isinstance(address, str) or "." not in address:
        return None, None, False
    layer, _, channel = address.partition(".")
    if layer not in VECTOR_LAYERS or channel not in VECTOR_CHANNELS.get(layer, ()):
        return None, None, False
    return layer, channel, True


def _v_find_cycles(edges):
    """Enumerate simple cycles; edges are dicts with from/to. Edge indices."""
    adjacency = {}
    nodes = set()
    for i, edge in enumerate(edges):
        src, dst = edge.get("from"), edge.get("to")
        adjacency.setdefault(src, []).append((dst, i))
        nodes.add(src)
        nodes.add(dst)
    cycles = []
    for start in sorted(nodes, key=str):
        stack = [(start, [], {start})]
        while stack:
            node, edge_ids, seen = stack.pop()
            for nxt, eid in sorted(adjacency.get(node, []),
                                   key=lambda item: (str(item[0]), item[1])):
                if nxt == start and edge_ids:
                    cycles.append(edge_ids + [eid])
                elif nxt not in seen and str(nxt) >= str(start):
                    stack.append((nxt, edge_ids + [eid], seen | {nxt}))
    return cycles


def _scan_vector_declarations(text):
    """Collect vector_* declarations from raw lines.

    Returns dict: present, layers {name: [(cfg, line), ...]}, edges
    [(edge, line)], motions [(layer, mode, line)], dial, parse_issues.
    """
    out = {"present": False, "layers": {}, "edges": [], "motions": [],
           "dial": None, "parse_issues": [], "source_lines": []}

    def add_layer(name, cfg, line):
        if not isinstance(cfg, dict):
            out["parse_issues"].append(_vissue(
                "vector_format", "error", line,
                f"vector layer '{name}' must be an object"))
            return
        out["layers"].setdefault(name, []).append((cfg, line))

    for lineno, raw in enumerate(text.splitlines(), start=1):
        m = _VECTOR_LABEL_RE.match(raw)
        if not m:
            continue
        out["present"] = True
        label = m.group(1).lower()
        value = m.group(2).strip()
        out["source_lines"].append(lineno)
        try:
            data = json.loads(value)
        except (ValueError, TypeError) as exc:
            out["parse_issues"].append(_vissue(
                "vector_format", "error", lineno,
                f"'{label}' value must be JSON: {exc}"))
            continue
        if label == "vector_layers":
            if not isinstance(data, dict):
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_layers must be a JSON object"))
                continue
            if data.get("dial") is not None:
                out["dial"] = data.get("dial")
            layers = data.get("layers")
            if isinstance(layers, dict):
                for name, cfg in layers.items():
                    add_layer(str(name), cfg, lineno)
            elif layers is not None:
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_layers.layers must be an object"))
            couplings = data.get("couplings")
            if isinstance(couplings, list):
                for edge in couplings:
                    if isinstance(edge, dict):
                        out["edges"].append((edge, lineno))
                    else:
                        out["parse_issues"].append(_vissue(
                            "vector_format", "error", lineno,
                            "vector_layers.couplings entries must be objects"))
            elif couplings is not None:
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_layers.couplings must be a list"))
            motion = data.get("motion")
            if isinstance(motion, dict):
                for layer, mode in motion.items():
                    out["motions"].append((str(layer), str(mode), lineno))
            for key in ("subject_motion", "camera_motion"):
                if key in data and isinstance(data[key], str):
                    out["motions"].append((key.split("_")[0],
                                           data[key], lineno))
        elif label == "vector_layer":
            if not isinstance(data, dict):
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_layer must be a JSON object"))
                continue
            name = data.get("name", data.get("layer"))
            if not isinstance(name, str):
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_layer needs a 'name' (or 'layer') field"))
                continue
            cfg = {k: v for k, v in data.items() if k not in ("name", "layer")}
            add_layer(name, cfg, lineno)
        elif label == "vector_coupling":
            if not isinstance(data, dict):
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_coupling must be a JSON object"))
                continue
            out["edges"].append((data, lineno))
        elif label == "vector_motion":
            if not isinstance(data, dict):
                out["parse_issues"].append(_vissue(
                    "vector_format", "error", lineno,
                    "vector_motion must be a JSON object"))
                continue
            layer = data.get("layer", data.get("who"))
            mode = data.get("mode", data.get("frame"))
            out["motions"].append((str(layer), str(mode), lineno))
    return out


def _check_vector_layers(text, issues):
    """Vector layer declaration lint (see module docstring).

    Returns a small summary dict (declared, dial, edge_count, layer_count).
    """
    decl = _scan_vector_declarations(text)
    marker_subject_lines = []
    marker_camera_lines = []
    for lineno, raw in enumerate(text.splitlines(), start=1):
        if _SUBJECT_ABS_MARKER in raw:
            marker_subject_lines.append(lineno)
        if _CAMERA_ABS_MARKER in raw:
            marker_camera_lines.append(lineno)
    if not decl["present"]:
        if marker_subject_lines and marker_camera_lines:
            issues.append(_vissue(
                "vector_double_count", "error", marker_camera_lines[0],
                "subject absolute motion and camera absolute motion appear "
                "together in the text: the generator applies both and doubles "
                "the relative speed (fix one layer as the reference "
                "coordinate and express the other relative only)"))
            return {"declared": False, "double_count": True}
        return {"declared": False}
    issues.extend(decl["parse_issues"])
    layers = decl["layers"]
    edges = decl["edges"]
    motions = decl["motions"]
    dial = decl["dial"] or "realistic"
    if dial not in VECTOR_DIALS:
        issues.append(_vissue(
            "vector_format", "error", None,
            f"unknown vector dial {dial!r} (known: {', '.join(VECTOR_DIALS)})"))
        dial = "realistic"
    dial_scale = VECTOR_DIALS[dial]["gain_scale"]

    for name in layers:
        if name not in VECTOR_LAYERS:
            line = layers[name][0][1]
            issues.append(_vissue(
                "vector_layer_unknown", "error", line,
                f"unknown vector layer '{name}' (known: "
                f"{', '.join(VECTOR_LAYERS)})"))

    # ---- coupling structure
    valid_edges = []
    for edge, line in edges:
        ok = True
        src_layer, _, src_ok = _v_parse_address(edge.get("from"))
        dst_layer, _, dst_ok = _v_parse_address(edge.get("to"))
        if not src_ok:
            issues.append(_vissue(
                "vector_channel_unknown", "error", line,
                f"coupling.from {edge.get('from')!r} is not a 'layer.channel' "
                "address (layers: style/background/camera/affect/subject)"))
            ok = False
        if not dst_ok:
            issues.append(_vissue(
                "vector_channel_unknown", "error", line,
                f"coupling.to {edge.get('to')!r} is not a 'layer.channel' "
                "address (layers: style/background/camera/affect/subject)"))
            ok = False
        transfer = edge.get("transfer", "linear")
        if transfer not in VECTOR_TRANSFERS:
            issues.append(_vissue(
                "vector_transfer_unknown", "error", line,
                f"transfer {transfer!r} (known: {', '.join(VECTOR_TRANSFERS)})"))
            ok = False
        gain = edge.get("gain", 1.0)
        if not _v_is_number(gain):
            issues.append(_vissue(
                "vector_gain_invalid", "error", line,
                f"coupling gain must be a number, got {gain!r}"))
            ok = False
        lag = edge.get("lag_frames", 0)
        if not (isinstance(lag, int) and not isinstance(lag, bool) and lag >= 0):
            issues.append(_vissue(
                "vector_lag_invalid", "error", line,
                f"lag_frames must be an integer >= 0, got {lag!r}"))
            ok = False
        if not ok:
            continue
        valid_edges.append((edge, line))
        if dst_layer == "background" and edge.get("to") in VECTOR_PARALLAX_TARGETS:
            if src_layer != "camera":
                issues.append(_vissue(
                    "vector_background_independent", "error", line,
                    f"{edge.get('from')} drives {edge.get('to')}: background "
                    "parallax channels are camera-dependent only (use env "
                    "channels for the own environment term)"))
            elif edge.get("to") == "background.parallax" and float(gain) >= 0:
                issues.append(_vissue(
                    "vector_parallax_sign", "error", line,
                    f"camera -> background.parallax gain {gain} >= 0: parallax "
                    "sign must be -camera direction (negative gain)"))
        if edge.get("to") == "camera.axis_side":
            issues.append(_vissue(
                "vector_axis_side_target", "warning", line,
                "coupling targets camera.axis_side; the axis sign is a fixed "
                "anchor and projection resets it every frame"))
        if src_layer == "style" and dst_layer == "affect":
            issues.append(_vissue(
                "vector_affect_reverse_inference", "error", line,
                f"{edge.get('from')} -> {edge.get('to')}: style intensity is "
                "not emotion evidence; style -> affect edges are banned"))

    # ---- cycle / divergence (design 6.1)
    cycles = _v_find_cycles([edge for edge, _ in valid_edges])
    edge_lines = [line for _, line in valid_edges]
    edge_objs = [edge for edge, _ in valid_edges]
    for cyc in cycles:
        total = sum(abs(float(edge_objs[i].get("gain", 1.0))) for i in cyc) * dial_scale
        path = [edge_objs[i].get("from") for i in cyc] + [edge_objs[cyc[-1]].get("to")]
        line = edge_lines[cyc[0]]
        if total > 1.0 + 1e-9:
            issues.append(_vissue(
                "vector_cycle_divergence", "error", line,
                f"coupling cycle {' -> '.join(str(p) for p in path)} has sum|gain| "
                f"{total:.3f} > 1 (dial {dial} scale {dial_scale}): feedback "
                "divergence risk"))
        else:
            issues.append(_vissue(
                "vector_cycle", "warning", line,
                f"coupling cycle {' -> '.join(str(p) for p in path)} has "
                f"sum|gain| {total:.3f} <= 1; allowed, lag worsens oscillation"))

    # ---- layer declarations: background / camera / style
    bg_independent_lines = set()
    for cfg, line in layers.get("background", []):
        if cfg.get("independent") or str(cfg.get("parallax_source", "")).lower() in (
                "independent", "self", "none"):
            bg_independent_lines.add(line)
            issues.append(_vissue(
                "vector_background_independent", "error", line,
                "background declared independent; parallax must be a "
                "camera-dependent function (sign = -camera direction)"))

    axis_signs = set()
    axis_line = None
    for cfg, line in layers.get("camera", []):
        values = []
        if isinstance(cfg.get("anchor"), dict) and "axis_side" in cfg["anchor"]:
            values.append(cfg["anchor"]["axis_side"])
        if "axis_side" in cfg:
            values.append(cfg["axis_side"])
        for value in values:
            axis_line = axis_line or line
            if not _v_is_number(value) or float(value) == 0:
                issues.append(_vissue(
                    "vector_axis_side_conflict", "error", line,
                    f"camera.axis_side must be +1 or -1, got {value!r}"))
            else:
                axis_signs.add(1 if float(value) > 0 else -1)
    if len(axis_signs) > 1:
        issues.append(_vissue(
            "vector_axis_side_conflict", "error", axis_line,
            f"camera.axis_side declared with conflicting signs {sorted(axis_signs)}"))

    for cfg, line in layers.get("style", []):
        radius = cfg.get("anchor_radius", None)
        if "anchor_radius" in cfg:
            if radius is None:
                issues.append(_vissue(
                    "vector_style_anchor_missing", "warning", line,
                    "style.anchor_radius is null: no drift ceiling — long clips "
                    "will drift"))
            elif not _v_is_number(radius) or float(radius) < 0:
                issues.append(_vissue(
                    "vector_anchor_radius_exceeded", "error", line,
                    f"style.anchor_radius must be a number >= 0, got {radius!r}"))
            elif float(radius) > MAX_STYLE_ANCHOR_RADIUS + 1e-9:
                issues.append(_vissue(
                    "vector_anchor_radius_exceeded", "error", line,
                    f"style.anchor_radius {radius} exceeds the assumed ceiling "
                    f"{MAX_STYLE_ANCHOR_RADIUS}: identity drift is not "
                    "meaningfully bounded"))
        else:
            issues.append(_vissue(
                "vector_style_anchor_missing", "warning", line,
                "style layer declared without anchor_radius: no drift ceiling"))
        if "palette_shares" in cfg:
            shares = cfg.get("palette_shares")
            if (not isinstance(shares, list) or not shares or len(shares) > 4
                    or not all(_v_is_number(s) and float(s) >= 0 for s in shares)
                    or sum(float(s) for s in shares) <= 0):
                issues.append(_vissue(
                    "vector_palette_shares_invalid", "error", line,
                    f"style.palette_shares must be 1..4 non-negative numbers, "
                    f"got {shares!r}"))
            elif abs(sum(float(s) for s in shares) - 1.0) > 1e-6:
                issues.append(_vissue(
                    "vector_palette_shares_sum", "warning", line,
                    f"style.palette_shares sum to "
                    f"{sum(float(s) for s in shares):.4f}, not 1; projection "
                    "renormalises to sum = 1"))

    # ---- double counting: subject absolute + camera absolute together
    subject_abs_lines = []
    camera_abs_lines = []
    for layer, mode, line in motions:
        if str(mode).lower() in ("absolute", "abs", "절대", "월드"):
            if layer == "subject":
                subject_abs_lines.append(line)
            elif layer == "camera":
                camera_abs_lines.append(line)
    subject_abs_lines.extend(marker_subject_lines)
    camera_abs_lines.extend(marker_camera_lines)
    if subject_abs_lines and camera_abs_lines:
        issues.append(_vissue(
            "vector_double_count", "error", camera_abs_lines[0],
            "subject absolute motion and camera absolute motion are declared "
            "at the same time: the generator applies both and doubles the "
            "relative speed (fix one layer as the reference coordinate and "
            "express the other as a relative amount only)"))

    # ---- fixed anchor layer (design 5.5)
    incoming_layers = set()
    for edge, _ in valid_edges:
        _, dst_layer, ok = _v_parse_address(edge.get("to"))
        if ok:
            incoming_layers.add(dst_layer)
    if len(incoming_layers) >= len(VECTOR_LAYERS):
        issues.append(_vissue(
            "vector_fixed_anchor_missing", "warning", None,
            "every layer has an incoming edge; keep at least one fixed anchor "
            "layer (usually far background or horizon)"))

    return {"declared": True, "dial": dial,
            "layer_count": sum(len(v) for v in layers.values()),
            "edge_count": len(valid_edges),
            "cycle_count": len(cycles),
            "double_count": bool(subject_abs_lines and camera_abs_lines)}


def _verdict(issues, passed, extra=None):
    lint = [{"rule": i["rule"], "ok": False, "severity": i["severity"],
             "detail": i["detail"], "line": i["line"]} for i in issues]
    result = {"schema": "verdict/1", "tool": "canvaslint",
              "passed": passed, "lint": lint,
              "errors": [i for i in lint if i["severity"] == "error"],
              "warnings": [i for i in lint
                           if i["severity"] == "warning"],
              "issues": issues}
    if extra:
        result.update(extra)
    return result


def lint_text(text):
    """Lint one prompt/spec declaration. Returns the result dict."""
    fields, duplicates = parse_fields(text)
    issues = []
    for label, line in duplicates:
        if label in _VECTOR_MULTI_LABELS:
            continue  # repeated vector_* lines are one declaration each
        issues.append(_issue(
            "duplicate_field", "warning", line,
            f"field '{label}' is declared more than once; "
            "the first declaration wins"))
    _check_five_fields(fields, issues)
    _check_weights(text, issues)
    _check_negative(fields, issues)
    _check_metadata(fields, issues)
    _check_condition_conflict(fields, issues)
    _check_total_score(text, issues)
    trace_id = _check_trace_id(fields, issues)
    skill_packs = _check_skill_packs(fields, issues)
    vector_summary = _check_vector_layers(text, issues)
    passed = not any(i["severity"] == "error" for i in issues)
    return _verdict(issues, passed,
                    {"trace_id": trace_id,
                     "content_hash": content_hash(text),
                     "skill_packs": skill_packs,
                     "vector_layers": vector_summary})


def lint_file(path):
    return lint_text(Path(path).read_text(encoding="utf-8"))


def _normalise(value):
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def compare_ab(a, b):
    """A/B one-variable check over two metadata mappings.

    Exactly one field may differ between the two runs; two or more
    changed fields make the comparison uninterpretable and fail the
    lint. Zero changed fields is a warning (nothing was tested).
    Returns the verdict/1 shape plus ``changed_fields``.
    """
    keys = sorted(set(a) | set(b))
    changed = [k for k in keys
               if _normalise(a.get(k)) != _normalise(b.get(k))]
    issues = []
    if len(changed) >= 2:
        issues.append(_issue(
            "ab_single_variable", "error", None,
            "A/B comparison changes "
            f"{len(changed)} fields ({', '.join(changed)}); "
            "change exactly one variable per comparison"))
    elif not changed:
        issues.append(_issue(
            "ab_single_variable", "warning", None,
            "A/B comparison changes no field; nothing is being tested"))
    passed = not any(i["severity"] == "error" for i in issues)
    return _verdict(issues, passed, {"changed_fields": changed})


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="canvaslint",
        description="Declaration lint for image prompt / spec text.")
    parser.add_argument("file", help="prompt/spec text file to lint")
    parser.add_argument("--json", action="store_true",
                        help="emit the result as JSON")
    args = parser.parse_args(argv)

    try:
        result = lint_file(args.file)
    except OSError as exc:
        print(f"canvaslint: cannot read {args.file}: {exc}",
              file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        for issue in result["issues"]:
            where = (f"line {issue['line']}"
                     if issue["line"] is not None else "file")
            print(f"{where}: {issue['severity']}: "
                  f"[{issue['rule']}] {issue['detail']}")
        print("PASS" if result["passed"] else "FAIL")
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
