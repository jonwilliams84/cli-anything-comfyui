# Test plan — cli-anything-comfyui

## What makes this harness hard to test honestly

The backend is a **running ComfyUI holding models in VRAM**. There is no
headless convert-a-file mode to shell out to, so an E2E test either drives a
real server or proves nothing. Per HARNESS.md there is **no graceful
degradation**: if ComfyUI is not reachable the E2E tests FAIL, they do not skip.

The instance these were written against: ComfyUI Desktop 0.34.5 on Windows,
RTX 3090, reachable from WSL at `127.0.0.1:8188`, 1805 node types installed.

## Inventory plan

- `test_core.py` — 308 unit tests, synthetic graphs and a fake client, no server
- `test_full_e2e.py` — 54 tests against the real server, including subprocess

## Unit test plan (`test_core.py`)

### `core/workflow.py` — the converter, where the value is

- `detect_format` — UI, API, and neither
- **`control_after_generate`**: a KSampler-shaped node whose 7 `widgets_values`
  must land on 6 named inputs with the phantom companion swallowed. This is the
  off-by-one that four hand-rolled `wf2api` scripts got wrong; if this test
  passes and the others fail, the harness is still worth having.
- widget vs link classification: INT/FLOAT/STRING/BOOLEAN/COMBO are widgets,
  everything else arrives over a link
- link resolution: `[origin_id, origin_slot]` built from the positional link rows
- **bypassed (mode 4) nodes** are collapsed and their consumers rewired to the
  real source
- **Reroute** nodes collapsed the same way
- a **link cycle** raises rather than recursing for ever
- muted (mode 2) dropped by default, kept with `keep_muted`
- canvas-only nodes (Note, MarkdownNote) dropped and REPORTED
- missing node types collected into ONE error naming all of them, not the first
- subgraph instances (UUID class_type) named from `definitions.subgraphs`
- a dangling link to a dropped node is removed and warned about
- **report shape is identical** on the already-API path (the bug that made a
  caller KeyError depending on input format)
- `validate` finds: unknown class_type, missing required input, dangling wire
- `outputs` finds output nodes; empty means the graph writes nothing
- `set_input` on a missing node raises with the ids that DO exist
- `find_nodes` by class_type and by title
- `unset_input` removes an override and errors on a missing node OR input,
  naming what exists
- `diff_graphs` reports added/removed nodes and per-input changes (a rewire is
  just an input whose `[id, slot]` value changed); identical graphs are `same`;
  a changed `class_type` is reported as an `(class_type)` input change
- `load` names a missing file instead of raising a bare OSError

### refine round 3 — the converter's edge paths

The lines the first two rounds left dark, each of which is a real canvas shape:

- `link_map` reads the NEWER dict-shaped link rows (`{id, origin_id, ...}`),
  not just positional lists
- a link whose origin node no longer exists, an input whose link id the map
  never heard of, and a bypassed/reroute chain with nothing behind it are each
  dropped WITH a warning — never silently
- an input with `link: null` is canvas scaffolding and is skipped quietly
- `widgets_values` serialised BY NAME (`{seed: 5}`) skips the positional pass
- surplus widget values (frontend-only widget, pack drift) are ignored but
  reported with `extra_values` and a reason
- a node TITLE travels into `_meta`, which is what `workflow find --title`
  reads — and `find_nodes` sorts digit ids numerically (`2` before `10`)
- `validate` names an entry with no `class_type`

### refine round 3 — backend, session and CLI edges

- an HTTP error with a NON-JSON body (a proxy's HTML 502) still surfaces its text
- an empty reply is `{}`, not a crash; `features()`/`embeddings()` hit their
  endpoints
- `wait` without an `on_tick` still polls, sleeps and times out cleanly
- `session.load(url=...)` overrides the stored URL — `--url` beats last time
- `server status` renders version/OS/VRAM in both JSON and human form
- `workflow convert` end-to-end over a fake `/object_info`: canvas → API file
  on disk AND loaded into the session, title included
- `run` with a rejected graph exits 1 on stderr and records NO prompt id
- `workflow validate` on an invalid graph exits 1, naming the problems

### refine round 13 — the last dark branches

Eleven partial branches were the only coverage left in the harness (99.4% line,
100% statement). Each is a real behaviour, now pinned:

- `workflow convert` with **neither `-o` nor a load**: no file written, the
  human output says nothing about writing, and `--no-load` leaves the session
  file uncreated
- `workflow set --raw` keeps `"true"` a string instead of coercing a boolean
- `workflow validate` on a **complete** graph exits 0 and says "valid" (only
  the failing path was tested before)
- `link_map` skips junk link rows — a short positional row, a dict without
  `id`, a bare string, a `None` — without wedging
- a bypassed/reroute node passes its **first wired** input through, skipping
  inputs whose link id is dangling or null on the way
- a schema widget **also wired over a link**: the wire wins, and the positional
  cursor still advances past it AND its `control_after_generate` companion, so
  later widgets do not land one slot off
- `upload_mask` accepts an `original_ref` already given as the dict the server
  wants, and omits the `type` form field when `kind` is None
- `userdata_put` sends raw bytes to the wire exactly as given, un-JSON-ed

### `core/session.py`

- round-trip save/load; `_path` survives
- `--dry-run` does not write
- a corrupt session file recovers rather than wedging every command
- concurrent saves do not interleave (locked write)

### `utils/comfyui_backend.py` (no server)

- `ComfyUnavailable` names the URL and how to start one
- `ComfyPromptRejected` flattens nested `node_errors` into readable lines
- `outputs_of` reads **every** bucket — images, gifs, videos, audio — not just
  images, which is the bug that makes video workflows look empty
- queue row helpers tolerate short/garbage rows
- `_http_only` pins the scheme to http/https — `file://` and `ftp://` refused
  at the one place a URL enters the object
- the HTTP error paths, with `urlopen` faked: an HTTP error surfaces the body,
  a 400 on `POST /prompt` becomes `ComfyPromptRejected`, a dead server becomes
  `ComfyUnavailable`, and a non-JSON reply is an error, not a crash
- `submit` also raises `ComfyPromptRejected` when the 200 reply carries
  `node_errors`
- `wait` times out with a message that says so, and reports the live queue
  position through `on_tick`
- `upload_mask` builds the multipart body with `original_ref` (a mask without
  it masks nothing) and refuses a missing file
- `logs` builds `/internal/logs` with and without a limit

### `core/run.py` (fake client, no server)

- `submit_and_wait` flattens outputs from every bucket; a reply with no
  `prompt_id` raises rather than silently "succeeding"
- `fetch` re-stats every file on THIS disk: a zero-byte download lands in
  `empty`, not in the downloaded count
- `run_windows` keeps going when a window fails, frees VRAM between windows
  (even after a failure), honours `free_between=False`, and reports each window
  through `on_window`

### the CLI (`CliRunner`, no server)

- `--version`; `traps` list, one in full, and an unknown id naming the known ones
- `status` reports session state with the server down, without dying
- `workflow set` patches the session and `workflow find` sees it; with no
  workflow loaded it says so and exits 1
- `workflow convert` with no server fails loudly, naming the URL
- `run` queues the session graph, downloads, and records the `prompt_id`
- `windows` runs every graph, frees between windows, downloads the outputs,
  and exits non-zero when a window failed
- `server features` / `server embeddings` reach the server; with no server they
  name the problem
- `workflow export -o` writes the PATCHED session graph to disk; without a
  workflow loaded it says so and exits 1
- `workflow diff FILE` compares the file (baseline) against the patched session
  graph; two paths diff file A against file B; with nothing to compare, or no
  loaded graph, it says so
- `workflow unset` removes the override from the session and errors name what
  exists
- `assets mask` uploads with the original ref recorded
- `server logs` reports the recent log lines

## E2E plan (`test_full_e2e.py`) — real server required

1. `server status` reports a version and at least one device
2. `/object_info` returns >100 node types; KSampler's schema has the
   `control_after_generate` flag this harness depends on
3. **The 48-canvas corpus**: every saved workflow in the archive either converts,
   or reports missing packs/subgraphs — none may raise an unexpected exception
4. A converted graph **validates against the live schema**
5. **A real render**: build a minimal graph from installed nodes, submit it,
   wait, and verify the produced file — non-zero bytes and PNG magic `\x89PNG`
6. The queue is visible during and empty after
7. `server free` returns cleanly
8. Upload a generated PNG and get the server's stored name back
9. Download a produced file and verify bytes on disk
10. `/internal/logs` answers (newer builds)
11. Render, fetch the PNG, upload it back as a MASK for itself — the inpainting
    path is exercised against the real endpoint

### Subprocess tests (the installed command)

`_resolve_cli("cli-anything-comfyui")`, no `cwd` set, so the installed command
must work from anywhere:

- `--help`, `--version`
- `--json server status` parses and carries `comfyui_version`
- `--json nodes schema KSampler` shows the control_after_generate flag
- `--json workflow convert <real canvas>` then `workflow info` finds the output node
- `--json traps` lists the recorded failure modes
- full workflow: convert -> set an input -> validate -> run -> outputs exist
- round trip: set -> export -> diff -> unset, ending identical to the source
- `server logs` parses
- `workflow unset` on an unknown input fails loudly, naming what exists

## Realistic workflow scenarios

**Scenario A — "make this canvas runnable"**
Simulates: the migration this harness was written during. Convert a saved canvas,
discover which node packs are missing, convert the rest, validate.
Verified: the missing-pack list matches what the archive corpus reports.

**Scenario B — "render and check it"**
Simulates: an agent producing an image and confirming it exists.
Chained: convert -> set seed -> run -> history outputs -> download.
Verified: PNG magic bytes, non-zero size, path printed for inspection.

**Scenario C — "the graph that writes nothing"**
Simulates: the quietest failure in ComfyUI.
Chained: strip the output node -> `workflow info`.
Verified: reports zero output nodes and warns.

---

# Test results

Run: `CLI_ANYTHING_FORCE_INSTALLED=1 python -m pytest cli_anything/comfyui/tests/ -v --tb=no`
Against: ComfyUI Desktop 0.34.5 on Windows (RTX 3090), 1805 node types, from WSL.
Date: 2026-09-06.

```
============================= test session starts ==============================
platform linux -- Python 3.12.3, pytest-9.1.1, pluggy-1.6.0 -- /home/jon/.venvs/ccu/bin/python
cachedir: .pytest_cache
rootdir: /home/jon/projects/github/jonwilliams84/cli-anything-comfyui
collecting ... collected 50 items

cli_anything/comfyui/tests/test_core.py::test_detect_format[data0-ui] PASSED [  2%]
cli_anything/comfyui/tests/test_core.py::test_detect_format[data1-api] PASSED [  4%]
cli_anything/comfyui/tests/test_core.py::test_detect_format[data2-unknown] PASSED [  6%]
cli_anything/comfyui/tests/test_core.py::test_detect_format[data3-unknown] PASSED [  8%]
cli_anything/comfyui/tests/test_core.py::test_control_after_generate_does_not_shift_every_later_widget PASSED [ 10%]
cli_anything/comfyui/tests/test_core.py::test_widgets_and_links_are_classified_from_the_schema PASSED [ 12%]
cli_anything/comfyui/tests/test_core.py::test_a_link_becomes_an_origin_pair PASSED [ 14%]
cli_anything/comfyui/tests/test_core.py::test_a_bypassed_node_is_collapsed_and_its_consumer_rewired PASSED [ 16%]
cli_anything/comfyui/tests/test_core.py::test_a_reroute_is_collapsed_into_its_consumer PASSED [ 18%]
cli_anything/comfyui/tests/test_core.py::test_a_link_cycle_raises_instead_of_recursing_for_ever PASSED [ 20%]
cli_anything/comfyui/tests/test_core.py::test_muted_nodes_are_dropped_by_default_and_kept_on_request PASSED [ 22%]
cli_anything/comfyui/tests/test_core.py::test_canvas_only_nodes_are_dropped_and_reported PASSED [ 24%]
cli_anything/comfyui/tests/test_core.py::test_every_missing_node_type_is_named_at_once PASSED [ 26%]
cli_anything/comfyui/tests/test_core.py::test_a_subgraph_is_named_not_called_a_missing_pack PASSED [ 28%]
cli_anything/comfyui/tests/test_core.py::test_a_wire_to_a_dropped_node_is_removed_and_warned_about PASSED [ 30%]
cli_anything/comfyui/tests/test_core.py::test_the_already_api_path_returns_the_same_report_shape PASSED [ 32%]
cli_anything/comfyui/tests/test_core.py::test_a_workflow_that_is_neither_format_says_so PASSED [ 34%]
cli_anything/comfyui/tests/test_core.py::test_validate_finds_unknown_types_missing_inputs_and_dangling_wires PASSED [ 36%]
cli_anything/comfyui/tests/test_core.py::test_validate_passes_a_complete_graph PASSED [ 38%]
cli_anything/comfyui/tests/test_core.py::test_outputs_finds_the_nodes_that_write_files PASSED [ 40%]
cli_anything/comfyui/tests/test_core.py::test_set_input_on_a_missing_node_names_the_ones_that_exist PASSED [ 42%]
cli_anything/comfyui/tests/test_core.py::test_find_nodes_by_type_and_title PASSED [ 44%]
cli_anything/comfyui/tests/test_core.py::test_session_round_trips PASSED [ 46%]
cli_anything/comfyui/tests/test_core.py::test_dry_run_writes_nothing PASSED [ 48%]
cli_anything/comfyui/tests/test_core.py::test_a_corrupt_session_recovers_rather_than_wedging_every_command PASSED [ 50%]
cli_anything/comfyui/tests/test_core.py::test_concurrent_saves_do_not_interleave PASSED [ 52%]
cli_anything/comfyui/tests/test_core.py::test_unavailable_names_the_url_and_how_to_start_one PASSED [ 54%]
cli_anything/comfyui/tests/test_core.py::test_a_rejected_prompt_is_flattened_into_readable_lines PASSED [ 56%]
cli_anything/comfyui/tests/test_core.py::test_outputs_of_reads_every_bucket_not_just_images PASSED [ 58%]
cli_anything/comfyui/tests/test_core.py::test_outputs_of_survives_an_empty_or_odd_entry PASSED [ 60%]
cli_anything/comfyui/tests/test_core.py::test_queue_row_helpers_tolerate_short_rows PASSED [ 62%]
cli_anything/comfyui/tests/test_full_e2e.py::test_the_server_reports_a_version_and_a_device PASSED [ 64%]
cli_anything/comfyui/tests/test_full_e2e.py::test_object_info_is_populated_and_ksampler_carries_the_flag PASSED [ 66%]
cli_anything/comfyui/tests/test_full_e2e.py::test_free_vram_returns_cleanly PASSED [ 68%]
cli_anything/comfyui/tests/test_full_e2e.py::test_every_archived_canvas_converts_or_explains_itself PASSED [ 70%]
cli_anything/comfyui/tests/test_full_e2e.py::test_a_real_render_produces_a_real_png PASSED [ 72%]
cli_anything/comfyui/tests/test_full_e2e.py::test_the_queue_is_readable_and_history_carries_the_prompt PASSED [ 74%]
cli_anything/comfyui/tests/test_full_e2e.py::test_a_graph_with_no_output_node_is_identified_before_it_wastes_a_render PASSED [ 76%]
cli_anything/comfyui/tests/test_full_e2e.py::test_upload_then_download_round_trips PASSED [ 78%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_help PASSED [ 80%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_version PASSED [ 82%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_server_status_json PASSED [ 84%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_nodes_schema_marks_widgets_and_the_flag PASSED [ 86%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_nodes_search_finds_something PASSED [ 88%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_traps_are_listed PASSED [ 90%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_models_lists_folders PASSED [ 92%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_convert_then_info_on_a_real_canvas PASSED [ 94%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_full_workflow_convert_set_validate_run PASSED [ 96%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_dry_run_does_not_write_the_session PASSED [ 98%]
cli_anything/comfyui/tests/test_full_e2e.py::TestCLISubprocess::test_a_missing_node_type_fails_loudly PASSED [100%]

============================== 50 passed in 8.94s ==============================
```

## Summary

- **50 tests, 100% pass** — 31 unit, 19 E2E (of which 11 drive the installed command)
- Two of them perform a **real render** and verify PNG magic bytes on the
  downloaded file, not just a zero exit code
- The 48-canvas corpus converts as: **15 clean, 25 need node packs, 5 use
  subgraphs, 3 were already API format** — every one an explained outcome, none
  an unhandled exception

## Coverage notes

Covered: the converter in depth (control_after_generate, bypass/reroute
collapsing, cycles, muting, missing packs, subgraphs, dangling wires, report
shape), validation, session persistence including locking and corruption
recovery, the backend's error surfaces, and the full convert → set → validate →
run → download path through the installed command.

Not covered, and honestly so:

- **Subgraph expansion** is not implemented. Five archived canvases use
  subgraphs; the harness names them and refuses rather than converting them
  wrongly.
- **`review`** (contact sheets / frame sampling of produced video) is designed
  in COMFYUI.md but not built. 45 of the 116 archived scripts shell out to
  ffmpeg, so this is the largest remaining gap.
- **Windowed rendering** (`windows`) is exposed as a command and covered by
  unit tests against a fake client (failure isolation, VRAM freeing between
  windows, download), but has no E2E test — a truthful one needs a
  multi-minute video model load.
- No test asserts behaviour when ComfyUI dies *mid-render*.

---

# Refine pass — 2026-09-06

Ran the CI gate exactly as the pipeline does:

```
python -m pytest cli_anything/comfyui/tests/test_core.py --cov=cli_anything
  --cov-fail-under=30 -q --durations=10
ruff check cli_anything/ --output-format=github
ruff format --check --diff cli_anything/
bandit -r cli_anything/ -ll -x '*/tests/*,*/test_*.py,*/conftest.py'
```

Result: **exit 0** — 60 unit tests pass, coverage **69.98%** (was 34.00%),
lint clean, format clean, bandit clean.

New since the 0.1.0 build: unit coverage of `core/run.py` (96%), the backend's
HTTP transport (79%), and the CLI command layer (52%); the `windows`,
`server features` and `server embeddings` commands.

## Refine pass — 2026-09-06

Same gate, after the refine pass:

```
75 passed, coverage 85.52% total
```

- `comfyui_cli.py` 52% → 77%: every command group's handlers are now exercised
  — `queue list/cancel/clear`, `history list/outputs` (including the session
  fallback and the unknown-prompt error), `assets upload/download`, `models`
  (folders and one folder), `nodes list/search/schema`, `server free
  (--keep-models)/interrupt`, `workflow validate/info/deps`.
- `comfyui_backend.py` 79% → 97%: the hand-built multipart body in
  `upload_image` (fields, filename, boundary, the skipped empty-subfolder
  field), `submit`'s `front`/`extra_data`, the exact verb/path/body of
  `free`/`clear_queue`/`cancel`/`interrupt`, and the query paths built by
  `history`/`models`/`object_info(node_class)`.
- `core/run.py` 96% → 100%: a failed `free()` between windows is reported as a
  warning on the window result instead of killing the run.
- Two new commands, unit-tested: `nodes categories` (discovery half of
  `nodes list --category`) and `workflow outputs` (the file-writing nodes of
  the loaded graph or a `--path`, composes with `run --download`).

## 2026-09-06 — userdata refinement

The gap found this pass: the server's `/userdata` API — CRUD over the
`user/default/workflows/` tree the canvas `Save` button writes to — was not
wrapped anywhere, even though the 48-canvas archive lives there.

- `comfyui_backend.py`: `userdata_list` (GET /userdata?dir=&recurse=&full_info=),
  `userdata_get` (raw bytes), `userdata_put` (bytes or dict, `?overwrite=`),
  `userdata_delete`.
- New `userdata` command group in the CLI: `list [DIR] --no-recurse
  --full-info`, `get PATH [--out FILE]`, `put PATH [FILE] | --text
  [--no-overwrite]`, `delete PATH`.
- 12 new unit tests (backend wire format + CLI behaviour, including 404/409
  surfacing) and one live-server E2E round trip. 123 unit tests, all passing;
  total coverage 93.5%.

## 2026-09-06 — failure-path and REPL refinement

The gap found this pass: the CLI layer was 86% covered, and what was missing
was not features but usage patterns — what every command does when the server
dies underneath it, and the REPL (0% covered) that agents fall into when they
run the harness with no subcommand.

- One dead-server fixture (`Dead`, every method raises) driven through 25
  command invocations: each must exit 1 and name the failure, never traceback.
- Missing-baseline `workflow diff`, `run`/`workflow export` with an empty
  session, `--dry-run` (patches in memory, session file untouched, says so),
  `--url`/`--timeout` propagation to the client, and `--json` placed AFTER the
  subcommand (the `_merge_json` path).
- The REPL, through a fake skin: banner + `help` + command dispatch + `exit`;
  a crashing command reported through the skin with the REPL surviving; EOF
  and KeyboardInterrupt leaving cleanly; and no-subcommand entering the REPL.
  Plus `main()`'s delegation.
- `comfyui_cli.py` 86% → 95%; total coverage 92% → 97%. 142 unit tests, all
  passing. The live-server E2E suite is unchanged (it needs a real ComfyUI and
  is not part of the CI gate).

## 2026-09-06 — error-path and human-output refinement

The gap found this pass: 15 statements in `comfyui_cli.py` had never been
executed by any test — almost entirely the `die` paths (what a command says
when the server errors mid-call) and the human-readable branches of
otherwise-JSON-tested commands.

- Error paths, each asserted to exit 1 *and* name the cause: `server status`
  and `server embeddings` on a ComfyError, `assets upload` refused by the
  server, `userdata list` refused, `userdata copy` blocked by HTTP 409 on the
  destination, `windows` when the window loop itself raises, `workflow set` on
  a node that does not exist.
- Human-output branches: `workflow convert` listing dropped (muted) nodes and
  dangling-link warnings and the `wrote <out>` line; `workflow deps` naming a
  subgraph instead of a phantom node pack; `workflow info`/`workflow outputs`
  warning when the graph has no output node; `workflow diff` printing
  `+ node`/`- node` lines; `run` warning that nothing was produced.
- Functional paths never run end to end: a **UI-format** canvas given directly
  to `workflow info --path` (converted via `_graph` before analysis),
  `userdata get` printing the bytes to stdout without `--out`, and
  `userdata put FILE` reading a real file from disk.
- `comfyui_cli.py` 95% (28 missed statements) → **100%** (0 missed); total
  coverage 96.7% → 99.3%. 158 unit tests, all passing. The live-server E2E
  suite is unchanged (it needs a real ComfyUI and is not part of the CI gate).

## 2026-09-06 — queue-wait refinement

The gap found this pass: `wait()` in the backend was only reachable through
`run`, which submits. A prompt queued from the canvas, another agent or an
earlier shell could be seen (`queue list`) and cancelled (`queue cancel`) but
never awaited or collected from the shell — the caller had to poll `/history`
by hand, which is exactly what the harness exists to stop.

- **`queue wait PROMPT_ID [--timeout S] [--poll S] [--download DIR]`** — waits
  for an ALREADY-QUEUED prompt and reports its outputs from every bucket. New
  core function `run_core.wait_and_collect` (the wait half of
  `submit_and_wait`, no submission), composed with `run_core.fetch` for
  `--download`, verified per file like everywhere else.
- **`__main__.py`**, the one statement no test had ever executed, now runs via
  `runpy` with `--help` and is asserted to reach the same CLI.
- 5 new unit tests: the core function flattening a prompt it did not submit,
  the command against a fake client (asserting nothing was submitted), the
  download path, the timeout exit 1, and the module entry point. 163 unit
  tests, all passing. The live-server E2E suite is unchanged (it needs a real
  ComfyUI and is not part of the CI gate).

## 2026-09-06 — history lifecycle, upload fidelity, prompt metadata

The gap found this pass, against the real server surface: the harness could
read history but never prune it (`POST /history` accepts `{"clear": true}` and
`{"delete": [ids]}` — the canvas's Clear-history button), `assets upload`
hid two parameters the backend already supported (`kind`, `overwrite=False`),
and `run` never exposed the submit path's `extra_data` (how the frontend
attaches a filename that lands in the PNG metadata).

- **`history clear [--id PROMPT_ID]`** — prune one finished prompt, or wipe
  all. New backend function `ComfyUI.history_delete` (`{"clear": true}` when no
  ids, `{"delete": [...]}` otherwise; the server answers plain 200).
- **`assets upload --kind input|temp|output --no-overwrite`** — the backend's
  `upload_image(kind=..., overwrite=...)` now reachable from the shell;
  `--no-overwrite` makes the server answer HTTP 409 instead of silently
  replacing a file a graph may already reference.
- **`run --extra-data 'JSON'`** — a JSON object forwarded through
  `submit_and_wait` to the prompt body's `extra_data`; malformed JSON or a
  non-object fails loudly before anything is submitted.
- 7 new unit tests: the backend verb/path/body of `history_delete` and the
  `type`/`overwrite=false` multipart fields; `submit_and_wait` forwarding
  `front`/`extra_data` (and sending neither by default); `history clear`
  wiping, pruning and its no-server error; the upload flags reaching the
  server; `run --extra-data` forwarding, rejecting non-JSON and non-objects.
- 2 new live-server E2E tests (not part of the CI gate): history prune-then-
  wipe against a real render, and an overwrite-refused upload.
- 170 unit tests, all passing. The live-server E2E suite is unchanged in kind.

## 2026-09-06 — the last dark branches

No new commands, no CLI behaviour change. The gap found this pass was coverage
honesty: 11 partially-covered branches — paths the code guards against that no
test had ever walked.

- `workflow convert` without `-o`/without loading, `workflow set --raw`,
  `workflow validate` on a graph that PASSES (the happy path previously only
  tested via the core function, never through the CLI exit code), junk link
  rows in `link_map`, a bypassed node whose first inputs are unwired, a widget
  that is also wired (wire wins, cursor still advances past the phantom
  control companion), `upload_mask` with a dict `original_ref` and a None
  `kind`, and `userdata_put` with raw bytes.
- 8 new unit tests in `test_core.py`; 178 total, all passing.
- Coverage: 100% statements, 100% branches, 0 partial — up from 99.36%.

## 2026-09-06 — refine round 14: `history show`

One new command, aimed at the question every failed render asks and no existing
command could answer: WHY did it fail.

- **`history show [PROMPT_ID] [--graph PATH]`** — one history entry in full:
  its status, the server's execution messages (the execution_error rows with
  node id, node type, exception type and message — the same text the canvas GUI
  would pop up), and the files it produced. `history list` gives counts and
  `history outputs` gives files; neither surfaces the failure detail, which the
  server records ONLY in the entry's status.messages. Defaults to the session's
  `last_prompt_id` like `history outputs` does; exits 1 when the entry reports
  an error, so `history show && next-step` chains stop at the failure.
- `--graph PATH` writes the exact API-format graph the server ran — the entry's
  `prompt` field, unreachable before — re-runnable with `run --path` and
  diffable with `workflow diff`. Written even when the entry failed (that is
  when it is needed); refused loudly when the entry carries no graph.
- 5 new unit tests in `test_core.py`: the failed-entry payload and exit code,
  the session-id default, `--graph` writing and refusing, the no-id/no-entry
  errors, and malformed status.messages rows (non-pairs, bare events, string
  data, >10 rows truncated). 184 total, all passing.
- Coverage: 100% statements, 100% branches.

## 2026-09-06 — refine round 15: `workflow models`

One new command, closing the third leg of pre-flight. `workflow deps` checks
node TYPES and `workflow validate` checks graph SHAPE; both pass a graph whose
CheckpointLoaderSimple names a checkpoint that is not on disk, and that graph
queues clean and dies seconds into execution — after the queue slot was spent.
Nothing exposed whether the model FILES exist.

- **`workflow models [PATH]`** — every widget input ending in `_name` (the way
  core loaders and the relevant packs spell a filename: `ckpt_name`, `lora_name`,
  `vae_name`, `clip_name`, `unet_name`, `control_net_name`, `model_name`) is
  checked against the server's own `GET /models` listings across ALL folders.
  Membership anywhere, not in a predicted folder: the folder a node pack files
  its models under is not guessable. Reports each ref with `installed_in` and
  exits 1 when something is missing, so `workflow models g.json && run` stops
  before a wasted queue slot. A graph with no model refs never polls /models
  at all, so a folder outage cannot fail an irrelevant check.
- New core functions in `core/workflow.py`: `model_refs` (the filename-naming
  widget inputs, link-wired and undeclared-schema inputs excluded),
  `index_models` (filename -> folders, a folder that refuses to list is skipped
  not fatal), `check_models` (the join, with the no-refs fast path).
- 9 new unit tests in `test_core.py` (refs vs links/scalars/unknown types,
  the index build including a multi-folder file and a refusing folder, hits and
  misses joined, the no-refs no-server-call fast path, and the CLI pass/exit-1/
  zero-refs paths). 202 total, all passing. Coverage: 100% statements, 100%
  branches.
- 3 new E2E subprocess tests in `test_full_e2e.py`: a loader-free graph is ok
  with zero refs, a REAL checkpoint from the server's `checkpoints` folder comes
  back installed with that folder named, and a fabricated filename exits 1
  naming the missing file.

## 2026-09-10 — v0.16.0: `sweep`

The gap this pass: the parameter sweep. Varying one input (a seed, a width, a
prompt) across N renders of the SAME graph is the most-scripted loop over
ComfyUI, and before this it was assembled by hand from `workflow set` + `run` —
which mutates the session graph and leaves the last override baked in — or by
duplicating whole files for `windows`, which runs different GRAPHS, not
variations of one.

- **`sweep`** — run one graph many times, varying named inputs. Values are
  parsed as JSON when they parse (so `1.batch_size=2,1` queues ints, not
  strings), else kept as strings. `--param` value lists are ZIPPED by default
  (uneven lengths die loudly) and `--cross` takes the cartesian product;
  `--plan variants.json` takes explicit variants for arbitrary combinations or
  comma-containing strings. VRAM is freed between variants like `windows`; a
  failed variant does not abort the rest; a patch naming an unknown node or
  input fails THAT variant only, before submission, so a typo costs no queue
  slot. Each variant is patched onto a deep copy — the loaded graph is
  untouched, and the session records only the last finished prompt id.
- New core function `run_sweep` in `core/run.py`, reusing `submit_and_wait` and
  the `run_windows` failure/freedom conventions.
- 21 new unit tests in `test_core.py` (copies-not-originals, keep-going on
  failure, free between / keep-vram, no queue slot for a bad patch, zip vs
  cross, JSON coercion, uneven-length refusal, argument errors, plan shapes,
  exit code on failure, download, session update). 225 total, all passing.
  Coverage: 99% statements.
- 4 new E2E tests in `test_full_e2e.py`: a core-level 2-variant sweep that
  verifies both renders' PNG magic bytes, and subprocess tests of the CLI with
  `--param`, a `--plan` file, and the unknown-node exit-1 path.

## 2026-09-17 — v0.17.0: subgraph expansion

The flagship "not built yet" item from 0.1.0, now built: a node whose
`class_type` is a bare UUID (a subgraph instance) is EXPANDED in place during
conversion instead of refused.

- `workflow convert` expands instances recursively: inner ids prefixed
  `<instance>:<inner>`, exposed inputs fed by name (parent wire, resolved
  through bypasses, or promoted widget value — positional against the
  definition's `widgets` list or a name-keyed dict), exposed outputs rewired
  to the inner origin by a fixpoint pass that also settles
  instance-feeds-instance chains, boundary rows targeting nested instances
  injected through the recursion with parent-level node ids exempt from the
  dangling-wire cleanup for that hop. `report["subgraphs_expanded"]` names
  each expansion; inner warnings/drops/missing types carry the prefixed id so
  `workflow deps` sees through subgraphs. A body-less definition (or nesting
  past depth 10) stays unexpanded WITH its reason.
- **`workflow subgraphs PATH`** — the definitions before conversion: name, id,
  inner nodes/links, exposed inputs/outputs, promoted widgets, instantiating
  canvas nodes, expandable + why not.
- 19 new unit tests in `test_core.py` (244 total, all passing): full expansion
  wiring both directions, two instances without collision, widget value by
  position / by name / definition-default fallback, feed resolved through a
  bypass, instance→instance settling, recursive nesting with the OUTER
  instance's widget value landing inside, prefixed missing types (strict
  raise), prefixed inner warnings/drops, depth cap on a self-referential
  definition, `subgraph_inventory`, the already-API report key, and CLI tests
  for convert/deps/subgraphs including the unexpandable-subgraph path.
- 4 new E2E subprocess tests in `test_full_e2e.py`: `workflow subgraphs`
  against a real canvas, convert expansion where the server ACCEPTS the
  prefixed ids, `deps` reporting the expansion, and a full render from the
  expanded graph whose downloaded file is checked for PNG magic bytes.
- Version pins updated 0.16.0 → 0.17.0 in both test files.

## 2026-11-30 — v0.18.0: `review`

The last "not implemented" item from 0.1.0, now built: judging what came back.
A sweep of twelve variants could only be judged by opening twelve files.

- **`review contact`** — ONE thumbnail grid of the images a render produced.
  From a PROMPT_ID (default: the session's last prompt) — whose image outputs
  are fetched from the server, filtered to the image buckets so the video is
  never dead weight in the scratch dir — or `--from DIR` over downloaded
  files. `--cols`/`--thumb` shape the grid; the sheet is named after its
  origin (`contact-<pid>.png`, `contact-sheet.png`); unreadable files are
  reported per tile and skipped, and NOTHING readable is an error.
- **`review frames VIDEO`** — evenly spaced (`--count`, default 8, mid-slice
  timestamps) frame samples of a produced video via ffmpeg/ffprobe
  (seek-then-grab, one invocation per frame), composed by the same composer.
  A failed frame is reported with its timestamp and the rest kept; a probe
  that reads no duration, or every frame failing, refuses with the reasons.
- New core module `core/review.py`: `is_image`/`is_video`,
  `images_in_dir`, `fetch_images` (image buckets only, verified by the same
  `run_core.fetch` re-stat), `make_sheet` (Pillow; per-tile failure report),
  `sample_frames` (ffmpeg/ffprobe on PATH, per-frame keep-going).
  Pillow is an OPTIONAL extra (`pip install 'cli-anything-comfyui[review]'`)
  and the refusal message IS the install command; frame sampling refuses by
  name when ffmpeg/ffprobe are not on PATH.
- 17 new unit tests in `test_core.py` (261 total, all passing): extension
  truth (gif rides in both buckets), directory walk sorted with non-images
  ignored, grid geometry (2x2 grid of 64px tiles, padding included), unreadable
  + missing tiles reported while good ones survive, all-failing and empty
  inputs refused, cols/thumb bounds, the no-Pillow refusal naming the extra,
  image-bucket-only fetch (video never downloaded), evenly spaced seeks with
  an ffprobe fake, frame 5 of 8 failing and the other seven surviving,
  all-frames-failing refused, ffmpeg-absent refused by name, zero/missing
  count and file refused, unprobeable file refused with ffprobe's stderr, the
  CLI contact path against a fake server with REAL pngs (video bucket never
  fetched), `--from` + `-o`, every failure path exiting 1, and the frames CLI
  path with the default `frames-<name>` output.
- 2 new E2E tests in `test_full_e2e.py` (not part of the CI gate): a contact
  sheet of a real two-variant sweep (PIL verifies the composed PNG) and frame
  sampling of a real ffmpeg-generated clip through the installed command.
  Both fail, per policy, when the server (or ffmpeg) is missing.
- Version pins updated 0.17.0 → 0.18.0 in both test files.

## 2026-12-10 — v0.19.0: `workflow graph` + `workflow orphans` (topology)

**Gap:** through v0.18 the harness could FIND nodes (`workflow find`), PATCH
them (`workflow set`), and name the ones that write files (`workflow
outputs`) — but nothing said how the nodes CONNECT. The wires hide inside
input values (`[8, 0]` = "from node 8, slot 0") of the API graph, readable
only by hand. And there was a second, invisible shape: the dead branches.
`outputs()` names the nodes that write files; nothing names the nodes NO
output node depends on, which the server executes anyway and which burn the
VRAM the live render then loses to a CUDA OOM.

- **`workflow graph [--path FILE]`** — the DAG as Kahn layers (layer 0 =
  sources, each next layer consumes only the layers above it, which is the
  server's own execution order), every node annotated with its incoming
  wires (`model:6.0`), its `[OUTPUT]` state, and its `[DEAD]` state. `--json`
  carries the layers, a flat edge list, and the orphan report. A cyclic graph
  is an ERROR naming EVERY node that ends up unlayerable — including nodes a
  member of the cycle feeds — because all of them can never execute.
- **`workflow orphans [--path FILE]`** — reachability walked BACK from the
  output nodes over the graph's own wires; everything off that cone is
  reported as dead. Exits 0 with orphans (a finding, not a failure) so it
  composes with `run`; a graph with no output node gets the standard warning
  plus "the analysis says nothing useful" instead of pretending to be clean.
- New core functions in `core/workflow.py`: `edge_map` (only REAL wires —
  a `[node-id, slot]` list whose node exists in the graph; a widget value
  like a sampler's `["euler", "dpmpp_2m"]` is not a wire, and a link to a
  node not in the graph is not an edge of it), `topo_layers` (layering with
  cycle refusal), `dead_nodes` (output-cone reachability; returns the same
  `{"node", "class_type"}` rows shape `outputs()` uses).
- 17 new unit tests in `test_core.py` (278 total, all passing): the wire/
  widget distinction, integer node ids in links, source-before-consumer
  ordering, independent sources sharing layer 0, numeric (not lexical) id
  sort, the empty graph, every-member-of-a-cycle (and what it feeds) named,
  self-loop flagged, the dead branch of the canonical chain, the trim graph
  clean, no-output-means-all-dead, and the CLI paths — human layer/wire/
  OUTPUT/DEAD marks, the JSON shape (layers, edges, orphans), a cyclic
  session graph exiting 1, `--path` on a file, the no-graph-loaded error
  naming `workflow convert`, orphans human + JSON, and the no-output warning.
- 4 new E2E tests in `test_full_e2e.py` (not part of the CI gate, real
  server as always): `workflow graph` layering a live graph (JSON + human),
  a dead branch found in a live graph, a cycle refused through the REAL
  /object_info, and a graph→orphans→run composition on one session.
- Unit suite: 278 passed; CI gate green (coverage 98%, ruff, bandit clean).

## 2026-12-19 — v0.20.0: `workflow prune` (the step `orphans` stops short of)

**Gap:** v0.19 could NAME the dead branches (`workflow orphans`) but could not
REMOVE them. The agent's next step — "delete the nodes the report listed" —
was hand-editing JSON, hoping no live wire pointed at one. Pruning is the
action phase of the topology check: the same backward reachability walk
decides what to KEEP, and everything off the output cone is dropped, so the
server stops executing the redundant samplers and previews that were burning
the VRAM the live render loses to a CUDA OOM.

- **`workflow prune [--path FILE] [-o OUT] [--[no-]load]`** — prunes a file
  (either format) or the session graph. `-o OUT` writes the pruned graph;
  `--load` (the default) also replaces the session graph so `run` picks it up
  (the session source becomes the written file when `--out` was given);
  `--no-load` leaves the session untouched — the report is still true, but
  nothing persists, and the human output says so. `--json` carries
  `{source, out, nodes_before, nodes_after, removed_count, removed,
  output_count, pruned, session}`. With no orphans: pass-through, `pruned:
  False` (idempotent, safe to put before every `run`). With NO output node:
  exit 1, refusing to delete every node over a possibly typo'd output check.
- New core function `prune()` in `core/workflow.py`, next to `dead_nodes`:
  the result graph is a DEEP COPY and the input is provably never mutated;
  raises `WorkflowError` naming the escape hatch (`workflow outputs`) when
  there is no output node.
- 5 new unit tests in `test_core.py` (287 total, all passing): only the
  unable-to-reach cone removed on the canonical chain (5 and 11 gone, 3/6/8/9
  byte-identical), input-untouched PLUS result-is-a-copy (mutating the result
  cannot leak back), an already-live graph passes through with `pruned: False`,
  no-output-node raises, `_meta`/title/overrides/dangling-widget-values
  survive, and the CLI paths — human report + `--out` file + default `--load`
  replacing the session, `--path` + `--no-load` leaving the session `workflow`
  None, the no-output-node refusal exiting 1, and the no-graph-loaded error.
- 3 new E2E tests in `test_full_e2e.py` (not part of the CI gate, real
  server as always): a dead branch pruned off a live graph with the session
  then rendering (`orphans → prune → orphans → run`), `--out` writing a file
  the same harness's `validate` accepts, and an all-live graph changing
  nothing.
- Unit suite: 287 passed; CI gate green (coverage, ruff, bandit clean).

## 2026-12-30 — v0.21.0: the settings surface (`server settings`, `server extensions`)

**Gap:** the UI persists every checkbox of its settings dialog into
`comfy.settings.json` and serves it at `GET /settings` — a FREE-FORM dict where
an id nothing in core pre-declares is an ordinary entry. No command read that
map, wrote one id (`POST /settings/{id}`) or removed one (there is no delete
route; the frontend saves the whole map minus the key), and `GET /extensions` —
the frontend-extensions registry, a separate half of a pack from its node
TYPES — was likewise unwrapped. An agent driving a shared server could not
read, flip or revert a single switch.

- **`server settings list [--query TEXT]`** — the whole merged map, sorted,
  `--query` matching ids case-insensitively. A non-map answer (an old build or
  a proxy) is a loud refusal, not a crash.
- **`server settings get ID`** — the single-value endpoint first, the full map
  as fallback (`via: endpoint|map`); an unset id exits 1 naming `--query`.
- **`server settings set ID VALUE [--raw]`** — the `workflow set` coercion rule
  (JSON when it parses, else a string; `--raw` insists on JSON), the previous
  value read first, the write then verified by READING THE MAP BACK:
  `stored: True` only when what came back equals what was sent. A set that did
  not stick exits 1 — a proxy swallowing POSTs can never report success.
- **`server settings unset ID`** — the one bulk `POST /settings` (the map
  saved back without the key), verified; an unset id says so instead of
  writing.
- **`server extensions`** — `{count, extensions}`.
- New backend methods in `utils/comfyui_backend.py`: `settings`, `setting`
  (the id is quoted with `safe=""` so punctuation cannot mutate the route),
  `set_setting`, `set_settings`, `extensions`. No new core module — the
  converter is untouched; all five are thin transport, like `features`.
- 19 new unit tests in `test_core.py` (308 total, all passing): the GET routes
  and their shapes, id-quoting, the JSON-encoded POST bodies (typed values,
  `--raw` strings, the bulk map), the map fallback on a broken single-value
  endpoint, the unset-refusal paths, the verifying-set failure path, the
  non-map refusal, and the server-down exit carrying the URL.
- 6 new E2E tests in `test_full_e2e.py` (not part of the CI gate, real server
  as always): the map and the extensions registry read off the live server, a
  marker setting written and restored (any pre-existing value respected, the
  unset verified), and the installed CLI listing, getting, refusing an unset
  id and listing extensions through a subprocess.
- Unit suite: 308 passed; CI gate green (coverage 97.5%, ruff, bandit clean).
