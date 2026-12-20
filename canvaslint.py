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

Action blocking prompt lint (2026-12-19, action-blocking rules): the
same 실사 액션 principles scan the prompt/action prose (ruled by pattern
hits; skipped when no trigger is present):

- ``blocking_prompt_weave`` (error)         unannounced crossing/weaving
  (weaving past each other / darts behind / steps over / slides between /
  vaults over) unless a ``blocking:`` declaration's movements hand it over.
- ``blocking_prompt_depth_plane`` (warning) 2D front/back plane split.
- ``blocking_prompt_melee_range`` (warning) melee wording without a
  declared contact distance (0.5-1.0 m arm-reach band).
- ``blocking_prompt_friendly_fire`` (warning) ally-facing / duel wording.
- ``blocking_prompt_exaggeration`` (warning) sparks · spinning brass casing ·
  bright muzzle flash · muzzle flash flooding · blast eruption.
- ``blocking_prompt_physics_causation`` (error) result-only knockdown/push
  (shove ... flat/back, hurled backward, drops low, ragdoll) without the
  3-beat triad [contact part → force direction → collapse/avoid pose].
- ``blocking_prompt_offhand`` (error) shooting sentence without an off-hand
  pin (two-handed pistol grip / off-hand tucked at chest/hip guard), or
  grapple and shooting mixed in one sentence without a declared contact
  target, or grabbing empty air.

Beat trim & I2V anchor declaration lint (2026-12-20, harness principles 1+3):
optional video-clip lines declare the effective beat window and the pinned
first frame / character references.  The rules are skipped when none of
these labels is present (legacy image specs stay clean); ``require_i2v=True``
turns missing anchors into errors.

    beat_window: [1.5, 3.5]              # [start_s, end_s] effective beat
    start_frame: frames/s01_start.png    # stillgen start frame (Flow Frames)
    character_refs: ["sheet-minsu.png", "sheet-taeho.png"]
    generation_mode: i2v                 # i2v | frames | ingredients; t2v blocked
    clip_duration: 8                     # optional clip length bound

- ``beat_window_format`` (error)          value is not [start_s, end_s]
  (JSON list, {"start_s", "end_s"} object, or "1.5-3.5" / "1.5~3.5").
- ``beat_window_range`` (error)           start < 0 or end <= start.
- ``beat_window_bounds`` (error)          window extends past clip_duration.
- ``beat_window_length`` (error <0.5 s or >8.0 s hard; warning outside the
  1.0-4.0 s recommended band; ideal 1.5-3.5 s assumed values).
- ``i2v_t2v_blocked`` (error)             generation_mode is T2V-only
  (t2v / text_to_video / text_only ...).  Pin start_frame + character_refs
  and render through Flow Frames/Ingredients (I2V) instead.
- ``i2v_start_frame_empty`` / ``i2v_start_frame_format`` (error)
  start_frame declared empty or malformed (JSON object without any of
  ref/image/path/url/prompt/id).
- ``i2v_character_refs_empty`` / ``i2v_character_refs_format`` (error)
  character_refs declared empty / malformed / zero usable references.
- ``i2v_start_frame_missing`` / ``i2v_character_refs_missing``
  (warning by default in an I2V context; error when require_i2v=True).
- ``beat_window_missing`` (warning)       I2V anchor declared without
  beat_window (post-edit trim has nothing to cut to).
- ``generation_mode_unknown`` (warning)   generation_mode not a known value.
"""


from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

__all__ = ["lint_text", "lint_file", "compare_ab", "parse_fields",
           "content_hash", "parse_trace_id", "parse_skill_packs",
           "FIVE_FIELDS", "METADATA_FIELDS", "MAX_WEIGHT",
           "TRACE_STAGES", "KNOWN_SKILL_PACKS",
           "MAX_STYLE_ANCHOR_RADIUS", "VECTOR_TRANSFERS", "VECTOR_DIALS",
           "BEAT_WINDOW_RECOMMENDED_LEN", "BEAT_WINDOW_WARN_LEN",
           "BEAT_WINDOW_HARD_LEN", "I2V_GENERATION_MODES",
           "T2V_GENERATION_MODES"]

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
        dst_layer, _, ok = _v_parse_address(edge.get("to"))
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


# --- action blocking prompt lint (2026-12-19) ---------------------------
# Same rules as choreo/action_blocking.py PROMPT_RULES (repos do not import
# each other; patterns are duplicated here on purpose).  Optional
# ``blocking: {json}`` line hands over movements / cast off-hand pins so a
# declared movement is allowed and an undeclared one is blocked.
_BLOCKING_LABEL_RE = re.compile(
    r"^\s*[-*]?\s*\*{0,2}blocking\*{0,2}\s*:\s*(.*)$", re.IGNORECASE)
_AB_WEAVE_PATTERNS = (
    ("weave", re.compile(r"weav(?:e|es|ing)\s+past", re.I), "weaving past each other"),
    ("weave", re.compile(r"weav(?:e|es|ing)\s+(?:through|between)", re.I), "weaving through/between"),
    ("dart_behind", re.compile(r"\bdarts?\s+(?:past|behind)\b", re.I), "darts past/behind"),
    ("dart_behind", re.compile(r"\bdarting\s+(?:past|behind)\b", re.I), "darting past/behind"),
    ("step_over", re.compile(r"\bsteps?\s+over\b", re.I), "steps over"),
    ("step_over", re.compile(r"\bstepping\s+over\b", re.I), "stepping over"),
    ("cross_behind", re.compile(r"\bcross(?:es|ing)?\s+behind\b", re.I), "crosses behind"),
    ("pass_each_other", re.compile(r"\bpass(?:es|ing)?\s+each\s+other\b", re.I), "passing each other"),
    ("slide_between", re.compile(r"\bslid(?:e|es|ing)\s+(?:low\s+)?between\b", re.I), "slides between"),
    ("vault_over", re.compile(r"\bvaults?\s+over\b", re.I), "vaults over"),
    ("weave", re.compile(r"서로\s*교차|엇갈려\s*지나|스쳐\s*지나"), "서로 교차"),
    ("dart_behind", re.compile(r"등\s*뒤를\s*스(?:쳐|치)|등\s*뒤로\s*파고"), "등 뒤를 스침"),
    ("step_over", re.compile(r"위로\s*올라서"), "위로 올라서기"),
    ("slide_between", re.compile(r"다리\s*사이로|사이로\s*(?:파고들|미끄러)"), "사이로 파고들기"),
)
_AB_MOVE_KIND_ALIASES = {
    "weave": {"weave", "cross", "lane_change"},
    "cross": {"cross", "lane_change", "cross_behind"},
    "cross_behind": {"cross_behind", "cross", "lane_change"},
    "dart_behind": {"dart_behind", "lane_change", "cross"},
    "step_over": {"step_over", "cross"},
    "slide_between": {"slide_between", "cross"},
    "vault_over": {"vault_over", "cross"},
    "pass_each_other": {"pass_each_other", "pass_by", "lane_change", "cross"},
}
_AB_DEPTH_PLANE_PATTERNS = (
    re.compile(r"\bfront\s*=\s*[^,;]+[,;]\s*back\s*=", re.I),
    re.compile(r"\bfront\s*/\s*back\s+(?:split|layer|rows?|planes?)\b", re.I),
    re.compile(r"\bfront\s+(?:row|layer)\b[^.;]{0,60}\bback\s+(?:row|layer)\b", re.I),
    re.compile(r"앞줄[^.]{0,40}뒷줄"),
    re.compile(r"앞\s*=\s*[^,]+,\s*뒤\s*="),
)
_AB_MELEE_CUE = re.compile(
    r"\bkrav[\s-]*maga\b|\bwrist\s*twist\b|\btwists?\s+(?:\w+\s+){0,3}wrist\b|"
    r"\belbows?\b|\belbowed\b|\bknee\s+strike\b|\bkicks?\b|\bkicked\b|"
    r"\bkicking\b|\bpunches?\b|\bpunched\b|\bgrapples?\b|\bgrabbed\b|"
    r"\bstabs?\b|\bstabbed\b|\bthrusts?\b|\bslashes?\b|\bslashed\b|"
    r"\bcleaves?\b|\bshoves?\b|\bshoved\b|\bheadbutts?\b|"
    r"크라브\s*마가|손목\s*비틀|팔꿈치|무릎\s*타격|발차기|주먹|베기|찌르기|밀치",
    re.I)
_AB_CONTACT_DECL_CUE = re.compile(
    r"(?:contact|distance|reach)\s*(?:distance)?\s*[:=]?\s*(?:0?\.[5-9]|1(?:\.0)?)|"
    r"\b(?:0?\.[5-9]|1(?:\.0)?)\s*m(?:etre|eter)?s?\b[^.;]{0,30}"
    r"\b(?:contact|touch|reach|apart|away)\b|"
    r"\bwithin\s+arm'?s\s+reach\b|\bat\s+arm'?s\s+length\b|"
    r"\bcontact\s+distance\b|접촉\s*거리|(?:0\.5|1(?:\.0)?)\s*m[^.]{0,20}접촉",
    re.I)
_AB_SHOOT_CUE = re.compile(
    r"\b(?:fires?|firing|fired|shoots?|shooting|gunshots?|pistol\s+shot|"
    r"pistol\s+fire|point-blank\s+shot|covering\s+shot)\b|"
    r"사격|총을\s*쏘|총성|권총을?\s*발사", re.I)
_AB_PIN_CUE = re.compile(
    r"two[\s-]*handed(?:\s+pistol)?\s+grip|\btwo[\s-]*handed\b|"
    r"off[\s-]*hand\s+(?:tucked|at|rests?|braced|pinned)|"
    r"off[\s-]*hand\s+(?:at|against)\s+(?:chest|hip|waist)|"
    r"support[\s-]*hand(?:\s+grip)?|weak[\s-]*hand|양손\s*그립|보조수|비무장\s*손",
    re.I)
_AB_GRAPPLE_CUE = re.compile(
    r"krav[\s-]*maga|\bwrist\s*twist\b|\btwists?\s+(?:\w+\s+){0,3}wrist\b|"
    r"\bgrapples?\b|\bgrabs?\b|\bgrabbed\b|"
    r"\bcatches?\s+(?:\w+\s+){0,4}(?:wrist|arm|throat|neck)\b|"
    r"\bclinch(?:es|ed)?\b|크라브\s*마가|손목\s*비틀|멱살", re.I)
_AB_FRIENDLY_FIRE_PATTERNS = (
    re.compile(r"\bfacing\s+each\s+other\b|\bface\s+each\s+other\b", re.I),
    re.compile(r"\b(?:sword|blade|knife|fist)\s+duel\b|\bblade\s+against\s+blade\b", re.I),
    re.compile(r"\bshoots?\s+(?:at\s+)?(?:his|her|their)\s+(?:own\s+)?"
               r"(?:ally|allies|teammate|partner|friend)s?\b", re.I),
    re.compile(r"\b(?:back|behind)\s+(?:his|her|own)\s+back\s+(?:shot|fire)\b", re.I),
    re.compile(r"마주\s*보(?:고|며)|칼을\s*맞부딪|결투", re.I),
)
_AB_EXAGGERATION_TRIGGERS = (
    (re.compile(r"\borange\s+sparks?\b", re.I), "orange sparks", "black liquid splash"),
    (re.compile(r"\bspin(?:ning|s)?\s+brass\s+casings?\b", re.I),
     "spinning brass casing", "remove the casing emphasis"),
    (re.compile(r"\bbrass\s+casings?\b", re.I), "brass casing", "remove the casing emphasis"),
    (re.compile(r"\bbright\s+muzzle\s+flash\b", re.I), "bright muzzle flash", "brief crisp muzzle pop"),
    (re.compile(r"\bmuzzle\s+flash\s+floods?\b", re.I), "muzzle flash floods the frame", "brief crisp muzzle pop"),
    (re.compile(r"\bmuzzle\s+flash\b", re.I), "muzzle flash", "brief crisp muzzle pop"),
    (re.compile(r"\bsparks?\b", re.I), "sparks", "black liquid splash"),
    (re.compile(r"\brolling\s+blast\b|\berupts?\s+(?:a|an)\s+(?:rolling\s+)?blast\b", re.I),
     "blast eruption", "black liquid splash"),
    (re.compile(r"\bcolossal\s+(?:diagonal\s+)?arc\b", re.I), "colossal arc", "keep weapon scale physical"),
    (re.compile(r"불꽃|스파크|회전하는\s*탄피|머즐\s*플래시|화염\s*폭발", re.I),
     "과장 이펙트", "black liquid splash / brief crisp muzzle pop"),
)
_AB_RESULT_ONLY_PATTERNS = (
    re.compile(r"\bshov(?:e|es|ed|ing)\b[^.;!?]{0,40}\b(?:flat|back(?:ward)?|down|away)\b", re.I),
    re.compile(r"\bhurl(?:ed|s|ing)?\b[^.;!?]{0,25}\bback(?:ward)?\b", re.I),
    re.compile(r"\bflung\b[^.;!?]{0,25}\bback(?:ward)?\b", re.I),
    re.compile(r"\bragdoll(?:s|ed|ing)?\b", re.I),
    re.compile(r"\b(?:sends?|sent|sending)\b[^.;!?]{0,30}\b(?:flat|flying|sprawling|sliding\s+across)\b", re.I),
    re.compile(r"\bdrops?\s+low\b|\bdropping\s+low\b|\bdropped\s+low\b", re.I),
    re.compile(r"\bknock(?:s|ed|ing)?\s+(?:flat|back(?:ward)?|down|off\s+\w+\s+feet)\b", re.I),
    re.compile(r"밀쳐\s*쓰러|뒤로\s*날려|낮게\s*숙여|엎어|튕겨\s*나가|주저앉"),
)
_AB_CONTACT_PART_CUE = re.compile(
    r"\b(?:sole|boot|palm|fist|shoulder|heel|forearm|elbow|knee|wrist|chest|"
    r"ankle|hip|blade|guard|cross-?guard|knuckles?)\b|"
    r"발바닥|가슴|발목|손바닥|어깨|팔꿈치|무릎|칼날", re.I)
_AB_FORCE_DIR_CUE = re.compile(
    r"(?:->|→)|\b(?:into|against|toward|towards|backward|backwards|downward|"
    r"forward|sideways|away|down)\b|뒤로|앞으로|아래로|쪽으로|향해", re.I)
_AB_COLLAPSE_CUE = re.compile(
    r"\b(?:flat|sprawl|sprawling|collapse|collapsing|collapsed|prone|stumble|"
    r"stumbling|stagger|staggering|roll|rolling|fell|fall|falling|crouch|"
    r"crouching|crouched|duck|ducking|kneel|kneeling|slump\w*)\b|"
    r"엎어|쓰러|무너|주저앉|웅크|피하|숙하", re.I)
_AB_SENTENCE_SPLIT = re.compile(r"(?<=[.!?;])\s+|\n+")


def _ab_line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def _ab_scan_declaration(text, issues):
    """Optional ``blocking: {json}`` line -> (decl_or_None, masked_text)."""
    lines = text.split("\n")
    masked = list(lines)
    decl = None
    for i, raw in enumerate(lines):
        m = _BLOCKING_LABEL_RE.match(raw)
        if not m:
            continue
        value = m.group(1).strip()
        masked[i] = " " * len(raw)
        if not value:
            continue
        try:
            data = json.loads(value)
        except (ValueError, TypeError) as exc:
            issues.append(_issue(
                "blocking_format", "error", i + 1,
                f"'blocking' value must be JSON: {exc}"))
            continue
        if not isinstance(data, dict):
            issues.append(_issue(
                "blocking_format", "error", i + 1,
                "blocking must be a JSON object declaration"))
            continue
        decl = data
        break
    return decl, "\n".join(masked)


def _ab_pinned_decl(decl):
    if not isinstance(decl, dict):
        return False
    pin_re = re.compile(
        r"two[\s-]*handed(?:\s+pistol)?\s+grip|^two[\s-]*handed$|"
        r"tucked\s+(?:at|against)?\s*(?:chest|hip|waist)", re.I)
    for c in decl.get("cast") or []:
        if not isinstance(c, dict):
            continue
        fac = str(c.get("faction", "ally")).strip().lower()
        if fac not in ("ally", "아군", "hero", "protagonist", ""):
            continue
        for key in ("off_hand", "grip"):
            val = str(c.get(key, "")).replace("_", " ").strip()
            if val and pin_re.search(val):
                return True
    return False


def _check_action_blocking(text, issues):
    """Action blocking prompt lint (see module docstring)."""
    decl, prose = _ab_scan_declaration(text, issues)
    declared_kinds = set()
    if isinstance(decl, dict):
        for mv in decl.get("movements") or []:
            if isinstance(mv, dict) and mv.get("kind"):
                declared_kinds.add(re.sub(r"[\s_]+", "_", str(mv["kind"]).strip().lower()))
    pinned = _ab_pinned_decl(decl)

    # ---- 1. weave / unannounced crossing
    seen = {}
    for kind, rx, label in _AB_WEAVE_PATTERNS:
        for m in rx.finditer(prose):
            seen.setdefault(kind, (label, m.group(0), m.start()))
    for kind, (label, hit, pos) in seen.items():
        allowed = _AB_MOVE_KIND_ALIASES.get(kind, {kind})
        if declared_kinds & allowed:
            continue
        issues.append(_issue(
            "blocking_prompt_weave", "error", _ab_line_of(prose, pos),
            f"unannounced crossing/movement '{hit.strip()}' ({label}): declare "
            "the movement (kind, path, t_start/t_end) in blocking.movements, "
            "or keep each figure in its own lane — the tool did not hand over "
            "this movement"))

    # ---- 2. 2D front/back plane split
    for rx in _AB_DEPTH_PLANE_PATTERNS:
        m = rx.search(prose)
        if m:
            issues.append(_issue(
                "blocking_prompt_depth_plane", "warning",
                _ab_line_of(prose, m.start()),
                f"2D front/back plane split wording '{m.group(0).strip()}': use "
                "three-quarter diagonal depth — enemies press in from "
                "foreground/midground left·right and pour in from the background"))
            break

    # ---- 3. melee range
    if not _AB_CONTACT_DECL_CUE.search(prose):
        m = _AB_MELEE_CUE.search(prose)
        if m:
            issues.append(_issue(
                "blocking_prompt_melee_range", "warning",
                _ab_line_of(prose, m.start()),
                f"melee action '{m.group(0).strip()}' without a declared contact "
                "distance: krav-maga / blade / kick only exist while the enemy "
                "is within arm's reach (0.5-1.0 m) — declare contact distance"))

    # ---- 4. friendly fire
    for rx in _AB_FRIENDLY_FIRE_PATTERNS:
        m = rx.search(prose)
        if m:
            issues.append(_issue(
                "blocking_prompt_friendly_fire", "warning",
                _ab_line_of(prose, m.start()),
                f"ally-facing / duel wording '{m.group(0).strip()}': heroes face "
                "outward only; no hero points a weapon at another hero "
                "(faction ally→ally)"))
            break

    # ---- 5. exaggeration triggers
    taken = []
    for rx, label, repl in _AB_EXAGGERATION_TRIGGERS:
        for m in rx.finditer(prose):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            issues.append(_issue(
                "blocking_prompt_exaggeration", "warning",
                _ab_line_of(prose, m.start()),
                f"exaggeration trigger '{label}': scale-breaking effect — "
                f"replace with '{repl}' (brief crisp muzzle pop / black liquid "
                "splash)"))

    # ---- 6. physics causation 3-beat (sentence level)
    missing = []
    pos = 0
    for sent in _AB_SENTENCE_SPLIT.split(prose):
        start = prose.find(sent, pos) if sent else pos
        if start < 0:
            start = pos
        pos = start + len(sent)
        if not sent.strip():
            continue
        hit = None
        for rx in _AB_RESULT_ONLY_PATTERNS:
            m = rx.search(sent)
            if m:
                hit = m.group(0).strip()
                break
        if not hit:
            continue
        lacking = []
        if not _AB_CONTACT_PART_CUE.search(sent):
            lacking.append("contact part")
        if not _AB_FORCE_DIR_CUE.search(sent):
            lacking.append("force direction")
        if not _AB_COLLAPSE_CUE.search(sent):
            lacking.append("collapse/avoid pose")
        if lacking:
            missing.append((hit, lacking, start))
    for hit, lacking, start in missing:
        issues.append(_issue(
            "blocking_prompt_physics_causation", "error",
            _ab_line_of(prose, start),
            f"result-only action '{hit}' lacks {', '.join(lacking)}: write "
            "[contact part → force direction → collapse/avoid pose] so nobody "
            "falls without a cause"))

    # ---- 7. off-hand pin / grapple+shoot mix / empty-hand grab
    pin_in_text = bool(_AB_PIN_CUE.search(prose))
    pos = 0
    for sent in _AB_SENTENCE_SPLIT.split(prose):
        start = prose.find(sent, pos) if sent else pos
        if start < 0:
            start = pos
        pos = start + len(sent)
        if not sent.strip():
            continue
        shoot = _AB_SHOOT_CUE.search(sent)
        grapple = _AB_GRAPPLE_CUE.search(sent)
        if shoot and not (pinned or pin_in_text):
            issues.append(_issue(
                "blocking_prompt_offhand", "error",
                _ab_line_of(prose, start + shoot.start()),
                "shooting sentence without an off-hand pin: name 'two-handed "
                "pistol grip' or 'off-hand tucked at chest/hip guard' — the "
                "free hand must not reach into empty air"))
        if shoot and grapple:
            target_contact = re.search(
                r"\b(?:contact|within\s+arm|0?\.[5-9]\s*m|1(?:\.0)?\s*m|"
                r"its\s+(?:wrist|arm|throat|neck)|the\s+zombie'?s?\s+"
                r"(?:wrist|arm|throat|neck))\b", sent, re.I)
            if not target_contact:
                issues.append(_issue(
                    "blocking_prompt_offhand", "error",
                    _ab_line_of(prose, start + shoot.start()),
                    "grapple and shooting mixed in one sentence without a "
                    "declared contact target: split them — grapple only with a "
                    "named target at 0.5-1.0 m, then a separate shooting "
                    "sentence with the off-hand pinned"))
        if grapple:
            m = re.search(r"\b(?:catches?|grabs?|grapples?|twists?)\s+"
                          r"(?:at\s+|on\s+|toward\s+)?"
                          r"(?:a|an|the|his|her|its)?\s*(\w+)", sent, re.I)
            if m and m.group(1).strip().lower() in {
                    "air", "nothing", "empty", "space", "hand", "fist"}:
                issues.append(_issue(
                    "blocking_prompt_offhand", "error",
                    _ab_line_of(prose, start + grapple.start()),
                    "grapple against empty air: a grab needs a named contact "
                    "target within 0.5-1.0 m"))


# --- beat trim & I2V anchor declaration lint (2026-12-20) ----------------
# Harness principles 1 (Beat Trim & Post-Cut) and 3 (Mandatory I2V Anchor).
# Lengths are ASSUMED starting values from the 4-reference-video analysis
# (2026-12-20): an effective beat is 1.5-3.5 s; outside 1.0-4.0 s warns.
BEAT_WINDOW_RECOMMENDED_LEN = (1.5, 3.5)
BEAT_WINDOW_WARN_LEN = (1.0, 4.0)
BEAT_WINDOW_HARD_LEN = (0.5, 8.0)
I2V_GENERATION_MODES = ("i2v", "frames", "ingredients", "image_to_video",
                        "frames_ingredients", "f_i")
T2V_GENERATION_MODES = ("t2v", "text_to_video", "text2video", "text_only",
                        "text-only", "t2v_only", "text_only_t2v")
_I2V_TRIGGER_LABELS = ("start_frame", "character_refs", "beat_window",
                       "generation_mode", "i2v_mode")
_START_FRAME_KEYS = ("ref", "image", "path", "url", "prompt", "id", "file")


def _bw_number(value):
    """Finite int/float (bools are not numbers here)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def parse_beat_window(value):
    """Parse ``beat_window`` -> ``((start_s, end_s), None)`` or ``(None, error)``.

    Accepted forms: JSON list ``[start_s, end_s]``, JSON object
    ``{"start_s": a, "end_s": b}`` (or ``start``/``end``), and plain
    ``"1.5-3.5"`` / ``"1.5~3.5"`` / ``"1.5, 3.5"`` text.
    """
    text = str(value).strip()
    if not text:
        return None, "beat_window is empty; give [start_s, end_s]"
    data = None
    parsed_json = True
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        parsed_json = False
    if parsed_json:
        if isinstance(data, list) and len(data) == 2:
            start, end = _bw_number(data[0]), _bw_number(data[1])
        elif isinstance(data, dict):
            s_raw = data.get("start_s", data.get("start"))
            e_raw = data.get("end_s", data.get("end"))
            start, end = _bw_number(s_raw), _bw_number(e_raw)
        else:
            return None, ("beat_window must be [start_s, end_s] or "
                          "{\"start_s\": a, \"end_s\": b}")
        if start is None or end is None:
            return None, "beat_window start_s/end_s must be finite numbers"
        return (start, end), None
    m = re.fullmatch(
        r"\s*([0-9]+(?:\.[0-9]+)?)\s*(?:-|~|–|,|to)\s*"
        r"([0-9]+(?:\.[0-9]+)?)\s*(?:s|sec|secs|seconds)?\s*", text, re.I)
    if m:
        return (float(m.group(1)), float(m.group(2))), None
    return None, ("beat_window must be JSON [start_s, end_s] (e.g. "
                  "[1.5, 3.5]) or 'start-end' seconds")


def parse_character_refs(value):
    """Parse ``character_refs`` -> ``(refs, None)`` or ``(None, error)``.

    One or more references: JSON list (strings or objects) or a comma /
    semicolon separated list of non-empty strings.
    """
    text = str(value).strip()
    if not text:
        return None, "character_refs is empty; list at least one reference"
    refs = None
    if text.startswith("[") or text.startswith("{"):
        try:
            data = json.loads(text)
        except (ValueError, TypeError) as exc:
            return None, f"character_refs is not valid JSON: {exc}"
        if isinstance(data, dict):
            data = [data]
        if not isinstance(data, list):
            return None, "character_refs must be a list of references"
        refs = data
    else:
        refs = [p.strip() for p in re.split(r"[,;]", text) if p.strip()]
    if not refs:
        return None, "character_refs is empty; list at least one reference"
    clean = []
    for i, ref in enumerate(refs):
        if isinstance(ref, str):
            if not ref.strip():
                return None, f"character_refs[{i}] is empty"
            clean.append(ref.strip())
        elif isinstance(ref, dict):
            usable = any(isinstance(v, str) and v.strip()
                         for k, v in ref.items()
                         if k in _START_FRAME_KEYS)
            if not usable:
                return None, (f"character_refs[{i}] object has no non-empty "
                              f"one of {', '.join(_START_FRAME_KEYS)}")
            clean.append(ref)
        else:
            return None, f"character_refs[{i}] must be a string or object"
    return clean, None


def _check_i2v_anchor(fields, issues, require_i2v=False):
    """Beat window validity + I2V anchor (start_frame/character_refs).

    Returns a summary dict for the verdict's ``i2v_anchor`` block.
    Rules only fire when an I2V / beat-window label is present, or when
    ``require_i2v`` is set, so legacy image declarations stay issue-free.
    """
    summary = {"required": bool(require_i2v), "in_scope": False,
               "start_frame": None, "character_refs": None,
               "beat_window": None, "generation_mode": None,
               "complete": False}
    mode = None
    if "generation_mode" in fields:
        raw_mode, mode_line = fields["generation_mode"]
        mode = raw_mode.strip().lower() or None
        summary["generation_mode"] = mode
        if mode in T2V_GENERATION_MODES:
            issues.append(_issue(
                "i2v_t2v_blocked", "error", mode_line,
                f"generation_mode '{mode}' is text-to-video only: T2V-only "
                "generation is blocked — pin a stillgen start_frame and "
                "character_refs, then render through Flow Frames/Ingredients "
                "(I2V)"))
        elif mode not in I2V_GENERATION_MODES:
            issues.append(_issue(
                "generation_mode_unknown", "warning", mode_line,
                f"generation_mode '{mode}' is not a known value "
                f"({', '.join(I2V_GENERATION_MODES)} | "
                f"{', '.join(T2V_GENERATION_MODES)})"))

    # ---- beat_window
    if "beat_window" in fields:
        raw_bw, bw_line = fields["beat_window"]
        window, err = parse_beat_window(raw_bw)
        if err:
            issues.append(_issue("beat_window_format", "error", bw_line, err))
        else:
            start, end = window
            if start < 0 or end <= start:
                issues.append(_issue(
                    "beat_window_range", "error", bw_line,
                    f"beat_window [{start:g}, {end:g}] needs 0 <= start_s < "
                    "end_s"))
            else:
                dur = end - start
                summary["beat_window"] = {
                    "start_s": start, "end_s": end,
                    "duration_s": round(dur, 3),
                    "in_recommended_band": (
                        BEAT_WINDOW_RECOMMENDED_LEN[0] <= dur
                        <= BEAT_WINDOW_RECOMMENDED_LEN[1]),
                }
                if dur < BEAT_WINDOW_HARD_LEN[0] or dur > BEAT_WINDOW_HARD_LEN[1]:
                    issues.append(_issue(
                        "beat_window_length", "error", bw_line,
                        f"beat_window length {dur:.2f}s is outside the hard "
                        f"trim range {BEAT_WINDOW_HARD_LEN[0]:g}-{BEAT_WINDOW_HARD_LEN[1]:g}s"
                        f" (recommended effective beat "
                        f"{BEAT_WINDOW_RECOMMENDED_LEN[0]:g}-{BEAT_WINDOW_RECOMMENDED_LEN[1]:g}s)"))
                elif dur < BEAT_WINDOW_WARN_LEN[0] or dur > BEAT_WINDOW_WARN_LEN[1]:
                    issues.append(_issue(
                        "beat_window_length", "warning", bw_line,
                        f"beat_window length {dur:.2f}s is outside the "
                        f"{BEAT_WINDOW_WARN_LEN[0]:g}-{BEAT_WINDOW_WARN_LEN[1]:g}s "
                        "recommended band: trim to the effective beat "
                        f"{BEAT_WINDOW_RECOMMENDED_LEN[0]:g}-{BEAT_WINDOW_RECOMMENDED_LEN[1]:g}s"))
                clip_dur = None
                for key in ("clip_duration", "duration"):
                    if key in fields:
                        try:
                            clip_dur = float(str(fields[key][0]).strip())
                        except ValueError:
                            clip_dur = None
                        if clip_dur is not None and math.isfinite(clip_dur):
                            break
                        clip_dur = None
                if clip_dur is not None and (end > clip_dur or start >= clip_dur):
                    issues.append(_issue(
                        "beat_window_bounds", "error", bw_line,
                        f"beat_window [{start:g}, {end:g}] extends past the "
                        f"clip_duration {clip_dur:g}s"))

    # ---- start_frame / character_refs
    start_ok = False
    refs_ok = False
    if "start_frame" in fields:
        raw_sf, sf_line = fields["start_frame"]
        sf_text = raw_sf.strip()
        if not sf_text:
            issues.append(_issue(
                "i2v_start_frame_empty", "error", sf_line,
                "start_frame is declared empty: give the stillgen start "
                "frame path/URL (or a JSON object with ref/image/path/url/prompt)"))
        elif sf_text.startswith("{"):
            try:
                data = json.loads(sf_text)
            except (ValueError, TypeError) as exc:
                issues.append(_issue(
                    "i2v_start_frame_format", "error", sf_line,
                    f"start_frame is not valid JSON: {exc}"))
                data = None
            if data is not None:
                usable = isinstance(data, dict) and any(
                    isinstance(v, str) and v.strip()
                    for k, v in data.items() if k in _START_FRAME_KEYS)
                if usable:
                    start_ok = True
                    summary["start_frame"] = sf_text
                else:
                    issues.append(_issue(
                        "i2v_start_frame_format", "error", sf_line,
                        "start_frame object needs a non-empty one of "
                        f"{', '.join(_START_FRAME_KEYS)}"))
        elif sf_text.startswith("["):
            issues.append(_issue(
                "i2v_start_frame_format", "error", sf_line,
                "start_frame must be one frame reference (string or object), "
                "not a list"))
        else:
            start_ok = True
            summary["start_frame"] = sf_text
    if "character_refs" in fields:
        raw_cr, cr_line = fields["character_refs"]
        if not raw_cr.strip():
            issues.append(_issue(
                "i2v_character_refs_empty", "error", cr_line,
                "character_refs is declared empty: list at least one "
                "character reference (character sheet / identity reference)"))
        else:
            refs, err = parse_character_refs(raw_cr)
            if err:
                rule = ("i2v_character_refs_empty"
                        if err.startswith("character_refs is empty")
                        else "i2v_character_refs_format")
                issues.append(_issue(rule, "error", cr_line, err))
            else:
                refs_ok = True
                summary["character_refs"] = refs
    summary["complete"] = bool(start_ok and refs_ok)

    # ---- scope: any I2V / beat-window label present, or require_i2v
    in_scope = bool(require_i2v) or any(lbl in fields
                                        for lbl in _I2V_TRIGGER_LABELS)
    summary["in_scope"] = in_scope
    if in_scope:
        sev = "error" if require_i2v else "warning"
        if "start_frame" not in fields:
            issues.append(_issue(
                "i2v_start_frame_missing", sev, None,
                "no start_frame: text-only (T2V) generation is not the "
                "default — render a stillgen start frame image first and pin "
                "it through Flow Frames/Ingredients (I2V)"))
        if "character_refs" not in fields:
            issues.append(_issue(
                "i2v_character_refs_missing", sev, None,
                "no character_refs: pin the character sheet / identity "
                "references (character_refs) so outfits and weapons do not "
                "drift between cuts"))
        if "beat_window" not in fields:
            issues.append(_issue(
                "beat_window_missing", "warning", None,
                "no beat_window: an 8 s Flow clip is raw material — declare "
                "[start_s, end_s] of the effective beat "
                f"({BEAT_WINDOW_RECOMMENDED_LEN[0]:g}-{BEAT_WINDOW_RECOMMENDED_LEN[1]:g}s) "
                "for post-edit trim"))
    return summary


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


def lint_text(text, require_i2v=False):
    """Lint one prompt/spec declaration. Returns the result dict.

    ``require_i2v=True`` makes missing start_frame / character_refs I2V
    anchors errors instead of warnings (default keeps legacy tolerance).
    """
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
    _check_action_blocking(text, issues)
    i2v_summary = _check_i2v_anchor(fields, issues, require_i2v=require_i2v)
    passed = not any(i["severity"] == "error" for i in issues)
    return _verdict(issues, passed,
                    {"trace_id": trace_id,
                     "content_hash": content_hash(text),
                     "skill_packs": skill_packs,
                     "vector_layers": vector_summary,
                     "i2v_anchor": i2v_summary})


def lint_file(path, require_i2v=False):
    return lint_text(Path(path).read_text(encoding="utf-8"),
                     require_i2v=require_i2v)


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
    parser.add_argument("--require-i2v", action="store_true",
                        help="treat missing start_frame/character_refs I2V "
                             "anchors as errors (default: warning)")
    args = parser.parse_args(argv)

    try:
        result = lint_file(args.file, require_i2v=args.require_i2v)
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
