# canvaslint

Declaration lint for image prompt / spec text. canvaslint checks the
*declaration itself* — the prompt, its reproduction metadata, and the
review record — before any image is generated. It never looks at
pixels.

## Where it sits

Three layers, three jobs:

| Layer | Job |
|---|---|
| **stillframe** | The spec engine. Produces the declaration: prompt fields, conditions, metadata. |
| **canvaslint** (this repo) | Declaration lint. Checks that the declaration is complete and well-formed: fields present and in order, weight syntax valid, reproduction metadata complete, A/B comparisons change one variable, conflicts enumerated, no total score. |
| **framecheck** | Post-generation pixel checks. Measures the resulting image against the declaration. |

canvaslint answers "is this spec complete and unambiguous enough to
run and to reproduce?" It does not answer "will the model follow it?"
or "does the result look right?" — those belong to the generation
model and to framecheck respectively.

## Usage

CLI:

```sh
python3 canvaslint.py <file>          # human-readable issues + PASS/FAIL
python3 canvaslint.py <file> --json   # verdict/1 object (see Common schema)
```

Exit code: `0` when the lint passes (warnings allowed), `1` when it
fails (at least one error-severity issue), `2` for usage / IO errors.

Library:

```python
from canvaslint import lint_text, lint_file, compare_ab

result = lint_text(open("spec.txt").read())
# verdict/1: {"schema", "tool", "passed", "lint", "errors", "warnings",
#             "issues"}  (issues = legacy list, kept for compatibility)

ab = compare_ab({"seed": 42, "steps": 30},
                {"seed": 43, "steps": 40})
# verdict/1 + {"changed_fields": ["seed", "steps"]}
```

## Input format

Plain text, one `label: value` per line. stillframe DSL input is also
read: `field subject: "..." count=1` lines supply the five fields and
`frame(width=1024, height=1024)` supplies width/height; label lines may
be mixed in for the remaining reproduction metadata (the metadata rules
themselves are unchanged, so a bare DSL still reports missing
model/seed/...). Labels are case-insensitive;
leading `-`/`*` bullets and `**bold**` around the label are tolerated.
Aliases: `negative_prompt` → `negative`;
`guidance_scale` / `cfg_scale` / `cfg` → `guidance`.

```text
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
```

## Rules

`passed` is true when there are no error-severity issues. Warnings are
reported but do not fail the lint.

| Rule | Severity | Check |
|---|---|---|
| `five_field_missing` / `five_field_empty` | error | Each of `subject`, `action`, `setting`, `style`, `lighting` is present and non-empty. |
| `five_field_order` | error | The five fields appear in that order. |
| `weight_syntax` | error | Parenthesised weight syntax is `(term:number)` with a non-empty term and a positive number. |
| `weight_excessive` | warning | Weight above **1.5**. This ceiling is an explicit assumption — a lint heuristic, not a measured effect limit; the right ceiling depends on the model/parser. |
| `negative_missing` | warning | No `negative:` line declared. |
| `negative_empty` | error | `negative:` present but empty. |
| `metadata_missing` / `metadata_empty` | error | Each reproduction field — `model`, `seed`, `sampler`, `steps`, `guidance`, `width`, `height` — is present and non-empty. |
| `metadata_value` | error | `seed`/`steps`/`width`/`height` are integers, `guidance` is a number. |
| `seed_alone` | warning | A seed is recorded without the full reproduction metadata set. A seed alone does not reproduce an image. |
| `ab_single_variable` | error / warning | `compare_ab(a, b)`: two or more changed fields fail the lint (the comparison is uninterpretable); zero changed fields warn (nothing is being tested); exactly one passes. Added/removed fields count as changes. |
| `condition_conflict_axes` | error | A `condition_conflict:` record must enumerate the conflict axes (`condition_conflict: axes=pose, lighting`) or explicitly declare `condition_conflict: none`. Free-text conflict notes without enumerated axes fail. |
| `total_score` | warning | The review record contains a `total_score`. Record fulfilment per instruction instead of collapsing it into one number. |
| `duplicate_field` | warning | A label is declared more than once; the first declaration wins. |

## Limits

- **Declaration only.** canvaslint checks that the spec is complete
  and well-formed. It cannot judge effect: whether a weight, a
  negative prompt, or a condition will actually do what the author
  intends depends on the generation model, and no lint of the text
  can settle that.
- **No pixels.** Whether the generated image matches the declaration
  is framecheck's job, after generation.
- **No taste.** Mood, aesthetics, and symbolism are not lintable;
  canvaslint only forces them to be declared and recorded separately,
  never scored.
- The 1.5 weight ceiling is an assumption (see rule table), and the
  parenthesised-colon form `(term:...)` is reserved for weights —
  prose like `(note: see)` in a prompt line will be read as malformed
  weight syntax.
- `compare_ab` compares metadata mappings as given; it does not know
  which fields a particular model actually treats as independent.

## Tests

```sh
python3 test_canvaslint.py
```

Measured on 2026-12-18: **36 tests, ALL PASS** (exit 0). Coverage:
a pass and a fail case for every rule above, the A/B one-variable
check (one change / two changes / added field / identical /
numeric-string equality), and CLI behaviour (exit 0 on pass, exit 1
on fail, `--json` output shape on both).

Example measured CLI run — a complete spec whose only problem is an
over-ceiling weight passes with a warning:

```text
$ python3 canvaslint.py sample.txt
line 1: warning: [weight_excessive] weight 1.9 in '(weathered coat:1.9)' exceeds the assumed ceiling of 1.5 (heuristic assumption, not a measured limit)
PASS
$ echo $?
0
```

## Common schema (verdict/1)

stillframe, canvaslint, framecheck and choreo share one verdict schema:

```json
{"schema": "verdict/1", "tool": "canvaslint", "passed": false,
 "lint": [{"rule": "five_field_missing", "ok": false, "severity": "error",
           "detail": "...", "line": null}],
 "errors": [{"rule": "five_field_missing", "ok": false, "severity": "error",
             "detail": "...", "line": null}],
 "warnings": [],
 "issues": [{"rule": "five_field_missing", "severity": "error",
             "line": null, "detail": "..."}]}
```

- `lint[]` items are `{rule, ok, severity, detail, line?}`; canvaslint
  issues always have `ok: false` and keep their `line`. `severity` uses
  only the SARIF 2.1.0 `level` vocabulary (`error|warning|note|none`);
  `warn` is never emitted. `errors`/`warnings` are the failed lint items
  split by severity. The legacy `issues` list is kept unchanged.
- Tool-specific extra fields are allowed; the object is plain JSON,
  shaped to ride in MCP `structuredContent` under an `outputSchema`.
- Canonical palette (stillframe → framecheck):
  `[{name?, hex: "#RRGGBB", share, colorspace}]`, CSS Color 4 hex
  (sRGB). A name-only declaration is preserved without `hex`, with a
  lint warning that hex is required to hand it to framecheck.
  `colorspace` is a declared name string, default `srgb`; unknown stays
  explicit `unknown`, never guessed.

Sources:

- Severity vocabulary: SARIF 2.1.0 `level` (`error|warning|note|none`) — https://docs.oasis-open.org/sarif/sarif/v2.1.0/sarif-v2.1.0.html
- Verdict object shape: MCP `outputSchema` (JSON Schema 2020-12) + `structuredContent` object — https://modelcontextprotocol.io/specification/2025-06-18/server/tools , https://json-schema.org/draft/2020-12/schema
- Palette hex: CSS Color 4 hex notation (sRGB) — https://www.w3.org/TR/css-color-4/#hex-notation
- Colour space is declared by name string, never guessed; unknown stays explicit `unknown` (ASWF Color Interop ID, ACES AMF sidecar) — https://www.openworkflowgraph.org/color
- Pin the OCIO config version; one identical config across tools is the single source of truth — https://divfx.tashitrieu.com/wiki/color-management/
- Developer practice: ESLint JSON (ruleId/severity/line/message) alongside a SARIF formatter; the CI gate is the exit code — https://www.rushis.com/sarif-the-universal-translator-for-code-scanners/

## License

PolyForm Noncommercial License 1.0.0 — see [LICENSE](LICENSE).

Commercial use is permitted only with a K-Prompt purchase receipt and prior written permission from the copyright holder.
상업 이용은 k-prompt 구매 영수증이 있고 저작권자 서면 허가를 받은 경우에만 가능하다.
