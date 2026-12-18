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

``passed`` is True when there are no ``error``-severity issues.
Warnings are reported but do not fail the lint. CLI exit code is
0 when passed, 1 when not (2 for usage / IO errors).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

__all__ = ["lint_text", "lint_file", "compare_ab", "parse_fields",
           "FIVE_FIELDS", "METADATA_FIELDS", "MAX_WEIGHT"]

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


def _verdict(issues, passed, extra=None):
    """Merge issues into the common verdict/1 shape (issues kept)."""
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
    passed = not any(i["severity"] == "error" for i in issues)
    return _verdict(issues, passed)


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
