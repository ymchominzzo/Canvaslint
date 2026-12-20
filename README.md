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
python3 canvaslint.py <file> --require-i2v   # missing I2V anchors -> error
```

Exit code: `0` when the lint passes (warnings allowed), `1` when it
fails (at least one error-severity issue), `2` for usage / IO errors.

Library:

```python
from canvaslint import lint_text, lint_file, compare_ab

result = lint_text(open("spec.txt").read())
# verdict/1: {"schema", "tool", "passed", "lint", "errors", "warnings",
#             "issues", "trace_id", "content_hash", "skill_packs"}
#             (issues = legacy list, kept for compatibility)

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
trace_id: beat:lighthouse>shot:wide-1>dsl:keeper-v1
skill_packs: choreo@0123456789abcdef0123456789abcdef01234567, swordskill@89abcdef0123456789abcdef0123456789abcdef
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
| `trace_id_missing` | warning | No `trace_id:` line declared. Warning, not error, so legacy declarations still pass — but without it the declaration cannot be joined across pipeline stages (see trace/1). |
| `trace_id_format` | error | `trace_id:` is present but malformed: a segment is not `<stage>:<slug>` (slug `[a-z0-9_-]+`), the stage is not one of `beat/shot/dsl/frame/check`, or stages are repeated / out of pipeline order. |
| `skill_packs_missing` | warning | No `skill_packs:` line declared. Warning, not error, for legacy declarations; reproduction metadata should always carry the skill-pack commit hashes (see trace/1). |
| `skill_packs_format` | error | A `skill_packs:` entry is not `<repo>@<40-hex commit sha>`, or a repo is listed twice. |
| `skill_packs_unknown` | warning | A `skill_packs:` repo name is not one of the known packs (`worldskill`, `scenarioskill`, `characterskill`, `affectskill`, `directingskill`, `choreo`, `swordskill`, `danceskill`, `stillframe`, `canvaslint`, `framecheck`, `stillgen`) — probably a typo. |

## Vector layer declaration lint (2026-12-19)

스타일·배경·카메라 벡터 층 설계(`vector-layer-design-20261219.md`) 5–6절의 선언 린트다.
`label: value` 줄 위에 JSON 값을 하는 `vector_*` 줄을 선택적으로 둔다(없으면 기존 린트만
그대로 동작):

```text
vector_layers: {"dial": "cinematic", "couplings": [{"from": "subject.velocity", "to": "camera.velocity", "gain": 0.65, "lag_frames": 4, "transfer": "spring"}]}
vector_layer: {"name": "style", "anchor_radius": 0.35, "palette_shares": [0.6, 0.3, 0.1]}
vector_coupling: {"from": "camera.velocity", "to": "background.parallax", "gain": -0.8, "transfer": "linear"}
vector_motion: {"layer": "subject", "mode": "absolute"}
```

채널 표(`VECTOR_CHANNELS`)는 choreo `vector_layers.py`의 51차원 표와 같다. 다이얼
스케일(`VECTOR_DIALS`: realistic/cinematic/cartoon gain_scale 1.0/1.35/2.0)은 choreo와
공유하는 가정값이며 순환 발산 판정에 반영된다. 반복되는 `vector_layer`/`vector_coupling`/
`vector_motion` 줄은 `duplicate_field` 경고를 내지 않는다.

| Rule | Severity | Check |
|---|---|---|
| `vector_cycle_divergence` | error | 결합 간선 그래프의 단순 순환에 대해 sum\|gain\| > 1 (다이얼 gain_scale 적용). 피드백 발산 위험 차단(설계 5.2·6.1). |
| `vector_cycle` | warning | sum\|gain\| ≤ 1인 순환. 허용하나 지연이 있으면 진동 위험이 커진다. |
| `vector_background_independent` | error | `background` 독립 층 선언(`independent: true` 또는 `parallax_source: independent`) 또는 비카메라 층이 시차 채널(`background.parallax`/`speed_*`)을 구동. |
| `vector_parallax_sign` | error | `camera.* -> background.parallax` 간선 gain ≥ 0 — 시차 부호는 −카메라 방향이어야 한다. |
| `vector_axis_side_conflict` | error | `camera.axis_side` 부호 충돌 또는 ±1 아닌 값. |
| `vector_axis_side_target` | warning | `camera.axis_side`를 향하는 간선(고정 앵커라 투영이 매 프레임 복원). |
| `vector_anchor_radius_exceeded` | error | `style.anchor_radius` > 0.5(가정 상한) 또는 음수. |
| `vector_style_anchor_missing` | warning | `anchor_radius: null` 또는 `anchor_radius` 없는 style 층 선언 — 표류 상한 없음. |
| `vector_palette_shares_invalid` / `vector_palette_shares_sum` | error / warning | 팔레트 비중 1–4개 비음수 숫자 아님 / 합 ≠ 1(투영이 합 1로 정규화). |
| `vector_double_count` | error | 피사체 절대 운동과 카메라 절대 운동의 동시 선언(`vector_motion`, `vector_layers`의 `subject_motion`/`camera_motion`) 또는 텍스트에 `피사체 절대 운동`·`카메라 절대 운동` 문구가 동시에 존재(설계 5.3). |
| `vector_affect_reverse_inference` | error | `style.* -> affect.*` 간선 — 스타일 강도를 감정 증거로 읽는 역추론 금지(설계 2·5.7). |
| `vector_channel_unknown` / `vector_transfer_unknown` / `vector_gain_invalid` / `vector_lag_invalid` / `vector_layer_unknown` / `vector_format` | error | 주소(`layer.channel`)·채널명·transfer 5종(`linear`/`saturating`/`impulse_decay`/`spring`/`hold_step`)·gain·lag·층 이름·JSON 형식 검사. |
| `vector_fixed_anchor_missing` | warning | 5개 층 모두 들어오는 간선이 있어 고정 앵커 층이 남지 않음(설계 5.5). |

결과의 `vector_layers` 요약 필드: `{declared, dial, layer_count, edge_count, cycle_count, double_count}`.

## Action blocking prompt lint (2026-12-19)

〈좀비 대량 학살전〉 실사 포스트모템의 인물 고정·임의 이동 차단·근접 거리·
물리 인과 3박자·사격 off-hand 고정·진영 분리 규칙을 프롬프트 산문에 적용하는
린트다. 패턴에 걸릴 때만 발화해 기존 선언은 그대로 통과한다. 선택 `blocking: {json}`
줄이 movements(이동 종류)나 cast off-hand 고정을 넘겨주면 그 교차·사격은 통과한다.

```text
blocking: {"movements": [{"actor": "sujin", "kind": "weave", "path": "front arc", "t_start": 1, "t_end": 2}], "cast": [{"id": "minsu", "faction": "ally", "off_hand": "off-hand tucked at chest"}]}
```

| Rule | Severity | Check |
|---|---|---|
| `blocking_prompt_weave` | error | 선언 없는 인물 교차·돌발 이동(`weaving past each other`, `darts behind`, `steps over`, `slides between`, `vaults over`, `crosses behind`) — `blocking.movements`에 같은 종류가 있으면 통과 |
| `blocking_prompt_depth_plane` | warning | 2D 앞·뒤 평면 분할(`front=…, back=…`, `front row … back row`) — 3/4 사선 깊이 권장 |
| `blocking_prompt_melee_range` | warning | 근접 동작(`krav maga`, `wrist twist`, `kick`, `slash` 등)에 접촉 거리 0.5~1.0m 선언이 없음 |
| `blocking_prompt_friendly_fire` | warning | 아군 대면·결투 구도(`facing each other`, `duel`, `blade against blade`, 동료를 향한 사격) |
| `blocking_prompt_exaggeration` | warning | 과장 트리거 단어(`orange sparks`, `sparks`, `spinning brass casing`, `bright muzzle flash`, `muzzle flash floods`, `erupts a blast`) — `black liquid splash`/`brief crisp muzzle pop`로 교체 |
| `blocking_prompt_physics_causation` | error | 결과만 쓰는 넘어짐·밀림(`shove … flat/back`, `hurled backward`, `flung backward`, `drops low`, `ragdoll`, `knocked flat`)에 [접촉 부위 → 힘 방향 → 붕괴/회피 자세] 3박자가 없음 |
| `blocking_prompt_offhand` | error | 사격 문장에 off-hand 고정(`two-handed pistol grip`, `off-hand tucked at chest/hip guard`)이 없음 / 잡기와 사격을 접촉 대상 없이 한 문장에 섞음 / 허공 잡기 |
| `blocking_format` | error | `blocking:` 값이 JSON 객체가 아님 |

구조화 선언(cast 레인·facing·faction, movements 경로·시각, contact 0.5~1.0m,
causation 3박자, 진영 실루엣/색 대비)의 정밀 검사는 choreo `action_blocking.py`의
`validate_blocking`이 맡는다. 어휘·가이드는 directingskill `action-blocking` 스킬.

## Beat trim & I2V anchor declaration lint (2026-12-20)

레퍼런스 영상 4편 분석에서 나온 하네스 원칙 2가지를 영상 클립 선언에 적용하는
린트다. 아래 라벨이 하나도 없으면 규칙이 발화하지 않아 기존 이미지 선언은 그대로
통과한다. `lint_text(text, require_i2v=True)` 또는 CLI `--require-i2v`는 앵커 누락을
경고가 아니라 오류로 올린다. 길이 기준(1.5~3.5초 유효 비트, 1.0~4.0초 권장 구간,
0.5~8.0초 하드 범위)은 분석에서 나온 **가정값**이다.

```text
beat_window: [1.5, 3.5]              # [start_s, end_s] 유효 비트(후편집 트림 구간)
start_frame: frames/s01_start.png    # stillgen 시작 프레임 (Flow Frames/Ingredients)
character_refs: ["sheet-minsu.png", "sheet-taeho.png"]
generation_mode: i2v                 # i2v|frames|ingredients ... t2v는 차단
clip_duration: 8                     # 선택: 클립 길이 상한
```

| Rule | Severity | Check |
|---|---|---|
| `beat_window_format` | error | `beat_window`가 `[start_s, end_s]` JSON 목록·`{"start_s","end_s"}` 객체·`1.5-3.5`/`1.5~3.5` 텍스트가 아님 |
| `beat_window_range` | error | `start < 0` 또는 `end <= start` |
| `beat_window_bounds` | error | `clip_duration`(또는 `duration`) 선언 밖으로 창이 넘침 |
| `beat_window_length` | error(0.5초 미만·8.0초 초과) / warning(1.0~4.0초 권장 밴드 밖) | 유효 비트 길이 — 이상 구간 1.5~3.5초 |
| `i2v_t2v_blocked` | error | `generation_mode`가 T2V 단독(`t2v`, `text_to_video`, `text_only` 등) — `stillgen` `start_frame` + `character_refs`를 고정해 Flow Frames/Ingredients(I2V)로 렌더 |
| `i2v_start_frame_empty` / `i2v_start_frame_format` | error | `start_frame`가 빈 값이거나 JSON 객체에 `ref`/`image`/`path`/`url`/`prompt`/`id`/`file` 중 비어 있지 않은 값이 없음 |
| `i2v_character_refs_empty` / `i2v_character_refs_format` | error | `character_refs`가 빈 목록/빈 값이거나 형식 오류(사용 가능한 참조 0개) |
| `i2v_start_frame_missing` / `i2v_character_refs_missing` | warning (기본) / error (`require_i2v=True`) | I2V 문맥(`start_frame`·`character_refs`·`beat_window`·`generation_mode` 중 하나라도 있거나 `require_i2v`)에서 앵커 누락 |
| `beat_window_missing` | warning | I2V 앵커는 있는데 `beat_window`가 없어 후편집 트림 구간이 없음 |
| `generation_mode_unknown` | warning | `generation_mode`가 알려진 값이 아님 |

결과에는 `i2v_anchor` 요약(`start_frame`, `character_refs`, `beat_window`,
`generation_mode`, `complete`, `in_scope`, `required`)이 실린다.

## trace/1 — identity across the pipeline

A declaration travels beat → shot → DSL → generated frame → check
result, across repos. Line numbers cannot join those stages:
inserting one declaration shifts every line below it. trace/1 gives
the declaration a stable identity instead:

- **`trace_id:`** — one or more `<stage>:<slug>` segments joined by
  `>`, stages in pipeline order (`beat`, `shot`, `dsl`, `frame`,
  `check`), slug `[a-z0-9_-]+`. Recommended form:
  `trace_id: beat:<slug>>shot:<slug>>dsl:<slug>`. Each stage appends
  its own segment (`>frame:<slug>`, then `>check:<slug>`) and keeps
  the earlier ones, so any stage's record joins back to the beat.
  A malformed id is an error; a missing one only warns, so existing
  declarations without a `trace_id:` keep passing.
- **`content_hash`** — computed by canvaslint, not declared: the
  first 12 hex chars of the sha256 of the declaration body after
  whitespace normalisation (CRLF→LF, lines stripped, internal
  whitespace runs collapsed, blank lines dropped). Reformatting or
  shifting lines keeps the hash; any content change — including an
  inserted declaration — changes it. `trace_id` says *which*
  declaration this is; `content_hash` says *whether the body drifted*
  since it was recorded.
- **`skill_packs:`** — reproduction metadata must include the
  skill-pack versions, not just model/seed/steps: the same seed
  under a different choreo/swordskill commit is a different
  declaration. Record full 40-hex commit SHAs, comma-separated:
  `skill_packs: choreo@<40-hex>, swordskill@<40-hex>`. Treat this as
  required for any new declaration; the lint only warns when it is
  absent so legacy declarations still pass. A malformed hash is an
  error, an unknown repo name warns (typo check).

The verdict/1 result carries all three — `trace_id` (normalised
string, or `null`), `content_hash`, and `skill_packs`
(`{repo: commit_sha}`) — so downstream stages can store and join on
them directly. An issue's `line` is **only a hint** for finding the
problem in the current file; it is not a join key and must never be
used to connect records across stages or files.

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

Measured on 2026-12-20: **99 tests, ALL PASS** (exit 0; the 87 pre-existing
(59 base + 14 vector layer lint + 14 action blocking prompt lint) + 12 beat
trim & I2V anchor tests). Coverage:
a pass and a fail case for every rule above, the A/B one-variable
check (one change / two changes / added field / identical /
numeric-string equality), trace/1 (valid chain, missing-id warning,
malformed ids, content-hash stability under whitespace/line shifts
and drift on insertion, skill-pack parsing / bad hash / unknown
repo), vector layer lint (cycle divergence blocked, dial-scaled
cycle, background independent/parallax sign, axis_side conflict,
anchor radius ceiling, palette shares, double count, affect reverse
inference, unknown transfer/channel/layer/format, fixed anchor
warning, dst_layer unpacking regression), action blocking prompt lint
(weave blocked / allowed by declared movement, depth plane, melee range,
friendly fire, exaggeration triggers, causation triad, off-hand pin /
grapple+shoot mix / empty grab, blocking JSON format, full zombie text),
beat trim & I2V anchor lint (legacy spec out of scope and clean, valid
anchor passes, missing anchors warning by default and error with
`require_i2v`, beat_window_missing, T2V blocked / unknown mode, accepted
and malformed beat_window formats, range/bounds/length bands, start_frame
empty/format, character_refs empty/format, CLI `--require-i2v`),
and CLI behaviour (exit 0 on pass, exit 1 on fail, `--json`
output shape on both).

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
  canvaslint adds `trace_id`, `content_hash` and `skill_packs`
  (see trace/1 above); `lint[].line` is a locating hint only, never
  a cross-stage join key.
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
