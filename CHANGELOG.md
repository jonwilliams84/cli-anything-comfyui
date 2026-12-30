# Changelog

All notable changes to this project are documented here.

## [0.21.0] — 2026-12-30

**The settings surface** — `server settings list/get/set/unset` and
`server extensions`. The UI persists every checkbox of its settings dialog into
`comfy.settings.json` and serves it at `GET /settings` as a FREE-FORM dict — an
id a custom pack invented is as ordinary an entry as `Comfy.DevMode` — and no
command could read that map, write one id or remove one. An agent driving a
shared server could not read, flip or revert a single switch without
hand-editing the file. `GET /extensions`, the frontend-extensions registry
(the pack's OTHER half: a pack whose backend loaded can still be missing its
UI), was likewise unwrapped.

- **`server settings list [--query TEXT]`** — the whole merged map, sorted,
  with `--query` matching ids case-insensitively. An id the map does not carry
  is not an error: it is a value the UI has never written. A non-map answer is
  a loud refusal naming the suspicion, not a crash.
- **`server settings get ID`** — one value, `{id, value, via}`. The direct
  route (`GET /settings/{id}`) is tried first and the full map is the
  fallback, so the value is what the UI would load either way; an unset id
  exits 1 naming the `--query` way out instead of a bare HTTP 404.
- **`server settings set ID VALUE [--raw]`** — the write is VERIFYING. VALUE
  is JSON when it parses and a string otherwise (the rule `workflow set`
  already uses, so `42`, `1.5`, `true`, `[1, 2]` arrive typed); `--raw`
  insists on JSON for values like the string `"42"`. The previous value is
  read first, `POST /settings/{id}` writes the value JSON-encoded, and the map
  is read BACK: `stored: True` only when what came back equals what was sent —
  anything else exits 1 with the value that came back, so a proxy quietly
  swallowing POSTs can never report success.
- **`server settings unset ID`** — `POST /settings` has no delete route, so
  removal is the same move the frontend makes: the whole merged map saved back
  WITHOUT the key (the report says how many keys went back), then verified by
  a read-back. An unset id says so instead of writing.
- **`server extensions`** — `{count, extensions}`: which frontend extensions
  the loaded packs registered. An entry here that no longer resolves is a pack
  worth investigating — the frontend refuses to boot properly when one of
  these files 404s.
- New backend methods in `utils/comfyui_backend.py`: `settings`, `setting`
  (ids quoted with `safe=""` so punctuation cannot mutate the route shape),
  `set_setting`, `set_settings`, `extensions` — thin transport next to
  `features()`, no new core module; the converter is untouched.
- Why it matters: the settings dialog is the one remaining read/write surface
  of a running server whose only wrapper was the browser. Read a switch
  before touching it (`settings list --query`), flip it (`settings set`),
  revert it (`settings unset`) — each verified against what the server
  reports back.
- 19 new unit tests in `test_core.py` (308 total) and 6 new E2E tests in
  `test_full_e2e.py` (54 total); CI gate green (coverage 97.5%, ruff, bandit
  clean).

## [0.20.1] — 2026-12-24

- **`review frames` now guards a dash-prefixed video path.** A file named
  `-i.mp4` (or any path starting with `-`) was passed straight to ffmpeg/ffprobe
  and could be parsed as an option instead of an input; such a name is now
  passed as `./-name`, and the calls are argv lists with no shell. The refusal
  message for an unprobeable file is unchanged, but the underlying parse error
  now chains as its `__cause__` (`raise ... from`).
- **The two `SKILL.md` copies are merged and kept byte-identical** (one new
  test asserts it): the published copy and the packaged copy had each lost
  true information — `windows`, `review`, `history show`, `userdata` and the
  `queue wait` guidance in one, the sweep's session-safety note in the other —
  and both are back. The "Not implemented" section no longer claims subgraphs
  or `review` are unimplemented: subgraphs expand when their definition
  carries nodes, and `review` ships behind the optional Pillow extra.

## [0.20.0] — 2026-12-19

**`workflow prune`** — the action phase of the topology check. v0.19 gave the
harness eyes on the graph's weight (`workflow graph` reads the wiring in
execution order, `workflow orphans` names the dead branches the server will
execute for nothing, burning the VRAM the live render then loses to a CUDA
OOM). But the acting half was still done by hand: after `orphans` reported the
dead nodes, the agent had to edit the JSON itself, hoping no live wire pointed
at one. `workflow prune` closes that loop.

- **`workflow prune [--path FILE] [-o OUT] [--load/--no-load]`** — prunes a
  graph FILE (either format) or the session graph. The SAME backward walk from
  the output nodes decides what to keep; everything off the cone is dropped
  from a DEEP-COPIED result, never mutating the input — a pruned graph renders
  exactly what the original would, minus the redundant samplers, previews and
  checkpoint reads. `-o OUT` writes the pruned graph; `--load` (the default)
  also replaces the session graph so `run` picks it up (the session source
  becomes the written file when `--out` was given); `--no-load` leaves the
  session untouched, and the human output says so when nothing was persisted.
  With NO orphans the graph passes through unchanged, `pruned: False` —
  idempotent, safe to put before every `run`. With NO output node it REFUSES
  with exit 1 instead of deleting every node over what may be a typo'd output
  check; the error names the way out (`workflow outputs`). Every command
  output supports `--json`, shaped as `{source, out, nodes_before,
  nodes_after, removed_count, removed, output_count, pruned, session}`.
- New core function `prune()` in `core/workflow.py`, next to `dead_nodes`,
  returning `{graph, removed, nodes_before, nodes_after, output_nodes, live,
  pruned}` in the same `{"node", "class_type"}` row shapes the rest of the
  module uses.
- Why this matters: `workflow orphans && workflow prune && run` is now the
  whole pre-flight-and-act sequence a busy 24 GB card needs — triage the
  weight, cut it, render only what is live — with no hand-edited JSON in
  between.
- 9 new unit tests in `test_core.py` (287 total) and 3 new E2E tests in
  `test_full_e2e.py` (51 total); CI gate green (coverage 98%, ruff, bandit
  clean).

## [0.19.0] — 2026-12-10

**`workflow graph` + `workflow orphans`** — the graph's wiring and its weight,
the two things the harness could FIND and PATCH (…find, …set) but never SHOW.
Through v0.18 the harness could name nodes, patch their inputs, and list the
ones that write files — but nothing said how the nodes CONNECT. The wires hide
inside input values of the API graph (`[8, 0]` meaning "from node 8, slot 0"),
readable only by reconstructing it by hand. And there was a second, invisible
shape: dead branches — nodes NO output node depends on, which the server
executes anyway, spending the VRAM the live render then loses to a CUDA OOM.

- **`workflow graph [PATH]`** — the DAG as Kahn layers: layer 0 is every node
  with no wires in (the sources), each next layer consumes only the layers
  above it, which is the order the server's own executor walks the graph in.
  Every node is annotated with its incoming wires (`model:6.0` = input `model`
  from node 6, slot 0), marked `[OUTPUT]` when its class writes files, and
  marked `[DEAD]` when it feeds no output. `--json` carries the same thing as
  structured layers plus a flat edge list. Takes `--path FILE` (either
  format), else the session graph, like `info`/`find`/`outputs`. A dependency
  CYCLE is an error naming every node that ends up unlayerable — one that a
  member of the loop feeds as well — because the server would refuse such a
  graph, and finding that out at queue time is the expensive way.
- **`workflow orphans [PATH]`** — the fourth pre-flight check, next to deps
  (node TYPES), validate (graph SHAPE), and models (model FILES): this one is
  the graph's WEIGHT. Reachability is walked back from the output nodes over
  the graph's own wires, so a reported node provably cannot change any file
  `run` will download — yet the server will still execute it. It exits 0 WITH
  orphans (a finding, not a failure — `workflow orphans && run` composes),
  but a graph with no output node is answered with the standard "nothing
  writes files" warning plus the reason the analysis means nothing there:
  from no output, everything is dead.
- New core functions in `core/workflow.py`, alongside `diff_graphs` and
  `model_refs`: `edge_map` (only real wires — a `[node_id, slot]` list whose
  node exists in the graph; a widget value like a sampler's two-name list is
  not a wire, and a link to a node not in the graph is not an edge of it),
  `topo_layers` (the layering, with cycle refusal), and `dead_nodes`
  (output-cone reachability, returning the same `{"node", "class_type"}` row
  shape `outputs()` uses).
- 17 new unit tests (278, all passing) and 4 new E2E tests — a live graph
  layered, a dead branch found, a cycle refused through the real
  `/object_info`, and a graph→orphans→run composition on one session.

## [0.18.2] — 2026-12-02

Patch release: no functional changes to the CLI. Fixes the red
"Security Scan / Tests + Coverage" job.

- **fix (tests):** a module-level `pytest.importorskip("PIL")` in `test_core.py`
  skipped the ENTIRE suite — all 261 unit tests — whenever Pillow (a declared
  optional extra, `cli-anything-comfyui[review]`) was not installed. CI installs
  only the base package, so the whole module collected as one skip and pytest
  exited 5 ("no tests collected"), failing the job. The skip is now scoped to
  the tests that genuinely consume Pillow (composing and opening real PNGs);
  the ffmpeg-sampled frame tests, refusals and pure helpers run with or without
  the extra, as the section comment always intended. 254 tests now execute on
  CI instead of 0.
- The `review contact` empty-directory failure-path test asserts the behaviour
  the environment produces: with Pillow present the refusal is
  "no readable image"; without it, the Pillow install message — exit 1 either
  way, the empty directory never produces an empty sheet.

## [0.18.1] — 2026-12-01

Patch release: no functional changes to the CLI.

- **fix (tests):** `--version` assertions in `test_core.py` and
  `test_full_e2e.py` pinned the literal string `0.18.0`, so every release
  bump broke CI ("Security Scan / Tests + Coverage"). They now assert the
  CLI's `--version` output against the package's own `__version__`
  (`cli_anything.comfyui.__version__`), which is the behaviour that matters:
  the reported version must match the installed package version. Future
  bumps no longer require editing tests.

## [0.18.0] — 2026-11-30

**`review`** — the last remaining item from the original "Not implemented"
list, now built. Until this release the harness could queue renders and NAME
what came back (`run --download`, `history outputs`), but judging a sweep of
twelve variants meant opening twelve files by hand. The archived driver
scripts contain 27 hand-rolled PIL contact-sheet composers and 45 ffmpeg
shells; that loop is now a command pair.

- **`review contact [PROMPT_ID] [--from DIR]`** — ONE thumbnail grid of the
  images a render produced. From a history entry (default: the session's last
  prompt): the image outputs are fetched from the server and verified, with
  the video bucket filtered out so a produced film is never megabytes of dead
  weight in the scratch dir — or from `--from DIR` over files already
  downloaded (the natural compose with `sweep --download`). `--cols` and
  `--thumb` shape the grid, `--download` keeps the fetched originals instead
  of a scratch directory, and the sheet is named after where it came from
  (`contact-<prompt_id>.png`, `contact-sheet.png`). Unreadable or missing
  files are reported per tile and skipped — losing tile 7 of 12 must not lose
  the sheet — but NOTHING readable is an error: a sheet of nothing is a lie,
  and a directory of nothing never prints as an empty one. Exits 1, so
  `review contact … && upload-it` chains stop.
- **`review frames VIDEO [--count N]`** — evenly spaced frame samples of a
  produced video composed into the same kind of strip: N seeks at mid-slice
  timestamps (8 by default; frame 0 is a slice's middle, not the poster frame),
  one seek-then-grab ffmpeg invocation per frame so the container is not
  decoded N times, then composed by `review contact`'s composer. A frame that
  fails to extract is reported with its timestamp and the rest kept — the
  windows rule — while ffprobe reading no duration, or every frame failing,
  refuses with the reasons instead of a bare subprocess error.
- New core module `core/review.py`: `make_sheet` (the composer — grid
  geometry, per-tile failure report), `sample_frames` (the ffprobe + ffmpeg
  seam), `fetch_images` (image-bucket-only fetch, verified like
  `run_core.fetch`), `images_in_dir`, `is_image`/`is_video` — gifs ride in
  both, because some packs write animated previews and other flat stills.
- **Dependencies stay honest.** The sheet needs Pillow, which ships as an
  optional extra — `pip install 'cli-anything-comfyui[review]'` — and the
  refusal MESSAGE is that exact command, so the first thing you see on a
  bare install is the fix, not an ImportError traceback. Frame sampling
  further needs ffmpeg/ffprobe on PATH and refuses by name when they are
  missing. The core install (click, prompt-toolkit) is unchanged.
- 17 new unit tests in `test_core.py` (261 total, all passing; coverage 98%):
  grid geometry, per-tile failure survival, the all-fail and empty refusals,
  the no-Pillow refusal naming the extra, image-bucket-only fetch, even seek
  spacing with a faked ffprobe, frame-level keep-going, ffmpeg-absent,
  unprobeable-file, and the CLI paths for both commands including every
  exit-1 branch. 2 new E2E tests: a sheet over a real two-variant sweep and
  frame sampling of a real ffmpeg-generated clip.
- REPL help, README.md, COMFYUI.md (a new SOP section) and TEST.md updated;
  "Not built yet" loses its last command entry. Version pins 0.17.0 → 0.18.0.

## [0.17.0] — 2026-09-17

Subgraph expansion — the first "not built yet" item from 0.1.0, finally built.
A node whose `class_type` is a bare UUID is a **subgraph instance**: its body
lives in the canvas under `definitions.subgraphs[]`, no server knows its name,
and until now the harness named it and refused to convert. Every saved canvas
that uses subgraphs was a dead end for `convert`, `deps` and `models` alike.

- **`workflow convert` expands subgraphs in place.** The instance's body is
  converted by the same recursive converter — bypasses, reroutes, the
  `control_after_generate` off-by-one and further nesting all just apply —
  then its nodes enter the API graph with ids `"<instance>:<inner>"` (`2:e`,
  `2:b`, …), so two instances of one definition cannot collide and the server
  accepts the opaque string ids verbatim (pinned by an E2E render). The
  instance's exposed inputs are fed BY NAME: from the parent graph's wires
  (resolved through bypasses/reroutes like any link) or from the instance's
  promoted widget values (`widgets_values` positional against the definition's
  `widgets` list, or a name-keyed dict, with the definition's own value as the
  fallback). Consumers of the instance's outputs are rewired to the inner node
  that produces the value by a fixpoint pass, which also settles
  instance-feeds-instance chains. Boundary rows whose consumer is itself a
  nested instance inject the value through the recursion, and node ids that
  legally live one level up are exempt from the dangling-wire cleanup for
  exactly that hop.
- **Every pre-flight check now sees through subgraphs.** `workflow deps` names
  the node TYPES a subgraph's body needs (missing types carry the prefixed id,
  e.g. `2:x`, so you know WHICH instance is the hole); `workflow models` checks
  the model FILES the body names; `workflow validate` checks its shape. The
  conversion report gains `subgraphs_expanded` (which instances became how many
  nodes); inner warnings and drops carry the instance prefix too.
- **`workflow subgraphs PATH`** — read the definitions BEFORE conversion: name,
  id, inner node/link counts, exposed inputs and outputs, promoted widgets,
  which canvas nodes instantiate each definition, and whether it can be
  expanded here (`expandable: NO — the definition carries no nodes`).
- Still honest about the limits: a definition with no body, or nesting deeper
  than 10 levels, stays unexpanded and is reported with the REASON instead of
  being silently skipped or faked. Strict mode still refuses to produce an
  incomplete graph.
- 19 new unit tests in `test_core.py` (244 total, all passing; coverage 98%):
  expansion wiring both directions, two instances without collision, widget
  values by position/name/default, feeds resolved through a bypass,
  instance→instance settling, recursive nesting, prefixed missing types and
  warnings, the depth cap on a self-referential definition, the new command,
  and the convert/deps CLI paths.
- 4 new E2E tests in `test_full_e2e.py`: `workflow subgraphs` against a real
  canvas, convert expansion the server ACCEPTS, `deps` reporting the
  expansion, and a full render from an expanded subgraph whose download is
  checked for PNG magic bytes.
- Docs: README.md, cli_anything/comfyui/README.md, COMFYUI.md (a new SOP
  subsection), TEST.md, and the REPL help. "Not built yet" loses its oldest
  entry; `review` remains the last one.

## [0.16.0] — 2026-09-10

The parameter sweep. Varying one input of one graph — a seed, a width, a
prompt — across N renders is the most-scripted loop over ComfyUI, and until now
it had no command: the only way was a shell chain of `workflow set` + `run`,
which mutates the session graph, leaves the last override baked in, and loses
the mapping between variant and prompt id. `windows` runs different FILES, not
variations of one graph.

- **`sweep`** — run ONE graph many times, varying named inputs. Each variant is
  patched onto a deep copy with `wf.set_input`, queued, waited on, and its
  outputs collected from every bucket; the loaded graph is never modified and
  the session records only the last finished prompt id. Values are parsed as
  JSON when they parse (`1.batch_size=2,1` queues integers, not strings), else
  kept as strings. VRAM is freed between variants; a failed variant does not
  abort the rest; a patch naming an unknown node or input fails THAT variant
  before submission, so a typo costs no queue slot. Exits 1 if any variant
  failed, so `sweep … && next-step` chains stop at the failure.
  - `--param NODE.INPUT=v1,v2,…` (repeatable) — value lists are ZIPPED; uneven
    lengths die loudly instead of truncating silently.
  - `--cross` — the cartesian product of the `--param` value lists.
  - `--plan variants.json` — explicit variants
    (`[{"label": "tall", "set": {"1": {"width": 32, "height": 96}}}, …]`) for
    arbitrary combinations and comma-containing values.
  - `--download DIR`, `--timeout`, `--keep-vram`, `--path`, `--json` — the same
    options and conventions as `run` and `windows`.
- New core function `run_sweep` in `core/run.py`, reusing `submit_and_wait` and
  the `run_windows` failure/freedom conventions.
- 21 new unit tests in `test_core.py` (225 total, all passing; coverage 99%):
  copies-not-originals, keep-going on failure, free between / keep-vram, no
  queue slot for a bad patch, zip vs cross, JSON coercion, uneven-length
  refusal, argument errors, plan shapes, exit codes, download, session update.
- 4 new E2E tests in `test_full_e2e.py`: a real 2-variant sweep verifying both
  PNGs' magic bytes, and subprocess tests of the CLI with `--param`, `--plan`,
  and the unknown-node exit-1 path. `--version` pins updated 0.1.0 → 0.16.0.
- Docs: `sweep` added to the README usage block and a batch-variation section,
  to the SOP's command groups and a new "why it is not `windows`" section, and
  to the REPL help.

## [0.15.0] — 2026-09-06

One new command, closing the third leg of pre-flight before a render.

- **`workflow models [PATH]`** — whether the model FILES a graph names are on
  this server. `workflow deps` checks node TYPES and `workflow validate` checks
  graph SHAPE; both pass a graph whose CheckpointLoaderSimple names a checkpoint
  that is not on disk, and that graph queues clean and dies seconds into
  execution. Every widget input ending in `_name` (ckpt_name, lora_name,
  vae_name, clip_name, unet_name, control_net_name, model_name, …) is checked
  against the server's own `GET /models` listings across ALL folders —
  membership anywhere, not in a predicted folder, because the folder a node
  pack files its models under is not guessable. Exits 1 when something is
  missing. A graph with no model inputs never polls /models at all.
- New core functions in `core/workflow.py`: `model_refs`, `index_models`,
  `check_models`.
- 9 new unit tests in `test_core.py` (202 total, all passing; 100% statements
  and branches), 3 new E2E subprocess tests in `test_full_e2e.py`.
- Docs: README.md, cli_anything/comfyui/README.md, COMFYUI.md, TEST.md.

## [0.14.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py` and 2 more. (9 files changed, 314 insertions(+), 4 deletions(-))

## [0.13.0] — 2026-09-06

- Updated `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (3 files changed, 211 insertions(+))

## [Unreleased] — refine round 14

One new command, aimed at the question every failed render asks and no existing
command could answer: WHY did it fail.

- **`history show [PROMPT_ID] [--graph PATH]`** — one history entry in full:
  status, the server's execution messages (the `execution_error` rows with node
  id, node type, exception type and message — recorded ONLY in the entry's
  status.messages, which `history list` and `history outputs` both hide), and
  its output files. Defaults to the session's `last_prompt_id`; exits 1 when
  the entry reports an error so `history show && …` chains stop at the failure.
- `--graph PATH` writes the exact API-format graph the server ran — re-runnable
  with `run --path`, diffable with `workflow diff` — even for a failed entry.
- 5 new unit tests in `test_core.py` (failed-entry payload + exit code, the
  session-id default, `--graph` write/refuse, no-id/no-entry errors, malformed
  and overflowing status.messages rows). 184 total, all passing. Coverage:
  100% statements, 100% branches. No existing test weakened, skipped or deleted.

## [Unreleased] — refine round 13

Coverage-honesty pass — no new commands, no CLI behaviour change.

- **8 new unit tests in `test_core.py`** pinning the 11 partially-covered
  branches that were the only dark paths left (99.36% → 100% statement AND
  branch coverage, 178 tests, all passing): `workflow convert` without `-o`
  and with `--no-load`; `workflow set --raw`; `workflow validate` on a graph
  that passes (CLI exit code 0); junk link rows in `link_map`; a bypassed node
  passing its first WIRED input through past unwired/unknown-link inputs; a
  widget that is also wired (the wire wins and the positional cursor still
  advances past the `control_after_generate` companion); `upload_mask` with a
  dict `original_ref` and a None `kind`; `userdata_put` with raw bytes.
- No existing test or check was weakened, skipped or deleted.

## [0.12.0] — 2026-09-06

Maintenance release — no new commands, no CLI behaviour change.

- **E2E test fix: `assets upload --overwrite false`** — the v0.11.0 test
  asserted that a second upload of the same filename raises (a 409-style
  refusal). ComfyUI has no such response: it renames the new file
  (`name (1).png`, `name (2).png`, …) — except when the bytes are identical to
  what is already on disk, in which case it keeps the existing name and writes
  nothing. The test now pins that real contract against a live server: same
  bytes keep the original name, different bytes come back as
  `cli-anything-e2e (1).png`. Found by the post-merge E2E check.
- Version bumped to 0.12.0 (`cli_anything/comfyui/__init__.py`, `setup.py`).

## [0.11.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/core/run.py`, `cli_anything/comfyui/skills/skill.md` and 5 more. (11 files changed, 264 insertions(+), 17 deletions(-))

## [0.10.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/core/run.py`, `cli_anything/comfyui/skills/skill.md`, `cli_anything/comfyui/tests/test.md` and 1 more. (8 files changed, 156 insertions(+), 2 deletions(-))

## [0.9.0] — 2026-09-06

- Updated `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (2 files changed, 268 insertions(+))

## [0.8.0] — 2026-09-06

- Updated `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (2 files changed, 233 insertions(+))

## [0.7.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/tests/test_core.py`, `cli_anything/comfyui/utils/comfyui_backend.py`. (5 files changed, 203 insertions(+), 4 deletions(-))

## [0.6.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`, `cli_anything/comfyui/tests/test_full_e2e.py` and 1 more. (7 files changed, 338 insertions(+), 2 deletions(-))

## [0.5.0] — 2026-09-06

- Updated `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (3 files changed, 390 insertions(+), 2 deletions(-))

## [0.4.0] — 2026-09-06

- Updated `comfyui.md`, `cli_anything/comfyui/readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/core/workflow.py`, `cli_anything/comfyui/skills/skill.md`, `cli_anything/comfyui/tests/test.md` and 4 more. (11 files changed, 656 insertions(+), 14 deletions(-))

## [0.3.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (7 files changed, 396 insertions(+), 2 deletions(-))

## [0.2.0] — 2026-09-06

- Updated `comfyui.md`, `readme.md`, `cli_anything/comfyui/readme.md`, `cli_anything/comfyui/comfyui_cli.py`, `cli_anything/comfyui/tests/test.md`, `cli_anything/comfyui/tests/test_core.py`. (7 files changed, 556 insertions(+), 8 deletions(-))

## [Unreleased]

Fifth refine pass — the wait half of the render loop, standalone:

- **`queue wait PROMPT_ID [--timeout S] [--poll S] [--download DIR]`** — await a
  prompt that is ALREADY on the queue (queued from the canvas, another agent or
  an earlier shell) and report its outputs from every bucket. `run` only waits
  for prompts it submitted itself; this closes that gap with new core function
  `run_core.wait_and_collect`, composed with `fetch` for `--download`.
- `__main__.py` — the last dark statement in the repo — now covered.
- Unit suite expanded from 158 to 163 tests.

Third refine pass — the patch loop and the two missing server surfaces:

- **`workflow unset`** — the honest inverse of `workflow set`: removes an input
  override so the node falls back to its schema default or its link, instead of
  baking a guessed replacement value in. Auto-saves unless `--dry-run`.
- **`workflow export -o FILE`** — writes the CURRENT session graph (every
  `workflow set` included) to disk. `workflow convert -o` only wrote the freshly
  converted canvas; patches used to be trapped in the session.
- **`workflow diff [A] [B]`** — what changed between two graphs, node by node
  and input by input (a rewire is just an input whose `[id, slot]` value
  changed). One path diffs that file, as baseline, against the patched session
  graph: "what did I change since the render that worked".
- **`assets mask FILE ORIGINAL_REF`** — `POST /upload/mask`, the inpainting
  path. Without `original_ref` the server files the mask as a loose picture and
  the inpaint graph masks nothing.
- **`server logs`** — `GET /internal/logs` (newer ComfyUI builds): a rejected
  prompt says WHAT was refused; the log says what happened around it.
- Unit suite expanded from 75 to 92 tests; total coverage 85.52% → 86.64% with
  ~120 new statements. E2E suite gained the `/internal/logs` read, a real mask
  upload against a rendered image, and a set → export → diff → unset
  subprocess round trip that must end identical to its source.

Fourth refine pass — no new commands; the converter's edge paths went from
dark lines to pinned behaviour:

- **Dict-shaped link rows** (`{id, origin_id, ...}`, the newer canvas
  serialisation) are read by `link_map`; previously such a workflow converted
  with every input silently unwired.
- **Dangling and dead links are warned, never silent**: a link whose origin
  node no longer exists, an input whose link id the map never heard of, and a
  bypassed/reroute chain with nothing behind it each drop the input WITH a
  reason. An input with `link: null` is skipped quietly.
- **`widgets_values` by name** (`{seed: 5}`, some packs) skips the positional
  pass; **surplus widget values** (frontend-only widget, pack drift) are
  ignored but reported with `extra_values` and the likely cause.
- **Node titles** travel into `_meta` (what `workflow find --title` reads), and
  `find_nodes` sorts digit ids numerically (`2` before `10`).
- Backend edges: a NON-JSON HTTP error body (a proxy's HTML 502) still surfaces
  its text; an empty reply is `{}`; `wait` without `on_tick` still polls and
  times out; `session.load(url=...)` lets `--url` beat the stored URL.
- CLI edges pinned: `server status` in both renderers, `workflow convert`
  end-to-end over a fake `/object_info`, a rejected `run` exits 1 and records
  no prompt id, and `workflow validate` exits 1 on an invalid graph.
- Unit suite expanded from 92 to 114 tests; total coverage 86.64% → 92.24%,
  with `core/workflow.py` at 99%, `core/session.py` and `core/run.py` at 100%.

Second refine pass — CLI surface completeness and coverage of what already shipped:

- **`nodes categories`** — the discovery half of `nodes list --category`: the
  category prefixes installed on the server, with node counts, biggest first.
- **`workflow outputs`** — the nodes in the loaded graph (or a `--path` file)
  that actually write files; a graph with none runs, succeeds and saves
  nothing. Composes with `run --download`.
- Unit suite expanded from 60 to 75 tests; total coverage 69.98% → 85.52%
  (`comfyui_cli.py` 52% → 77%, `comfyui_backend.py` 79% → 97%, `core/run.py`
  to 100%). Previously untested handlers now exercised: `queue`, `history`,
  `assets`, `models`, `nodes`, `server free/interrupt`, `workflow
  validate/info/deps`; backend multipart upload, mutating endpoints, and
  request-path construction.

Refine pass — coverage driven from the archived driver scripts' needs:

- **`windows`** — the OOM-guarded windowed render loop is now a command, not
  just a library function: several workflow files run in order, VRAM is freed
  between windows (`--keep-vram` to suppress), a failed window does not abort
  the rest, and `--download` collects every produced file. Fails with a
  non-zero exit if any window failed.
- **`server features` / `server embeddings`** — the backend's `features()` and
  `embeddings()` calls, which had no CLI surface, are now exposed.
- Unit suite expanded from 31 to 60 tests: `core/run.py` (`submit_and_wait`,
  `fetch` byte verification, `run_windows` failure/free semantics) and the
  backend's HTTP transport (`_http_only` scheme pinning, HTTP-error bodies,
  dead-server `ComfyUnavailable`, non-JSON replies, submit rejection,
  `wait` timeout and queue-position ticks, download) are now covered without a
  server, as are the CLI commands themselves via `CliRunner`.
  Overall coverage: 34% → 70%.

## [0.1.0] — 2026-09-06

First release. A CLI to a running ComfyUI, built with the cli-anything harness
methodology against ComfyUI Desktop 0.34.5 (Windows, RTX 3090, 1805 node types).

- **`workflow convert`** — a saved canvas becomes a runnable API graph, converted
  against the LIVE `/object_info` so widget names and order match the node packs
  actually installed. Handles the `control_after_generate` off-by-one that gives
  a KSampler seven `widgets_values` for six inputs, collapses bypassed (mode 4)
  and Reroute nodes and rewires their consumers, drops muted and canvas-only
  nodes with a report, and guards against link cycles.
- **`workflow deps`** — which node packs a workflow needs that this ComfyUI does
  not have. Names every missing type in one run, and distinguishes a subgraph
  (bare-UUID `class_type`) from a missing pack.
- **`workflow info` / `validate` / `find` / `set`** — output-node detection
  (a graph with none writes nothing), pre-flight validation, node lookup by type
  or title, and single-input patching with auto-save.
- **`run`** — queue, wait, and report outputs from every bucket: images, gifs,
  videos and audio.
- **`server`, `nodes`, `queue`, `history`, `assets`, `models`, `traps`, `status`**
- REPL by default; `--json` on every command; session with locked writes,
  auto-save and `--dry-run`.
- 50 tests, all passing: 31 unit and 19 E2E against a real ComfyUI, two of which
  render an image and verify PNG magic bytes on the downloaded file.

### Not implemented

Subgraph expansion, `review` (contact sheets from produced video), and a CLI
surface for windowed rendering. Stated in the README and TEST.md rather than
implied.
