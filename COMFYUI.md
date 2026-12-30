# ComfyUI — codebase analysis and CLI SOP

Source analysed: `Comfy-Org/ComfyUI` @ `15eb748` (the repo `comfyanonymous/ComfyUI`
and `comfy-org/comfyui` both redirect here). Live instance used throughout:
ComfyUI Desktop **0.34.5** on Windows, reachable from WSL at `127.0.0.1:8188`.

## Phase 1 — what the software actually is

### The backend engine is the running server, not a library

ComfyUI has no headless "convert this file" mode. Everything a human does in the
canvas becomes an HTTP call to a server that holds the models in VRAM. So the
harness is an HTTP client to the REAL ComfyUI, exactly as the browser is:

    POST /prompt              queue a graph, returns {prompt_id, number, node_errors}
    GET  /history/{id}        what a finished prompt produced
    POST /history             clear history, or delete named entries from it
    GET  /queue               running + pending
    POST /queue               clear, or delete by id
    POST /interrupt           stop the current execution
    POST /free                unload models / free VRAM  ← the OOM lever
    GET  /object_info         EVERY node type and its input schema (1805 on this box)
    GET  /models/{folder}     installed models per folder
    POST /upload/image        put a file in the input dir
    POST /upload/mask         put an inpainting MASK in, tied to its original image
    GET  /view                fetch an output by filename/subfolder/type
    GET  /system_stats        versions, argv, devices, VRAM
    GET  /internal/logs       the server's own log lines (newer builds)
    GET  /settings            the merged settings the UI would load (a free dict)
    GET|POST /settings/{id}   one setting's value / write one (no delete route)
    POST /settings            save the WHOLE map — also how `unset` happens
    GET  /extensions          frontend extensions each loaded pack registered
    GET  /ws                  progress events while a prompt executes
    GET  /userdata?dir=...    list the server's user tree (saved canvases)
    GET|POST|DELETE /userdata/{path}   read / save / delete one file in it

`comfy-cli` exists but installs and manages ComfyUI; it does not drive a running
instance. There is no `melt`/`libreoffice --headless` equivalent — **the server is
the backend**, and it is a hard dependency.

### The data model is TWO workflow formats, and the gap between them is the work

A saved canvas (`user/default/workflows/*.json`, 48 of them in Jon's archive) is
the **UI format**:

    {id, revision, last_node_id, last_link_id, nodes[], links[], groups, extra, version}

with each node carrying `widgets_values` — a **POSITIONAL** list — plus `inputs`
holding link references.

`POST /prompt` accepts none of that. It wants the **API format**:

    {"<node_id>": {"class_type": "KSampler",
                   "inputs": {"seed": 1, "model": ["4", 0], ...},
                   "_meta": {"title": "..."}}}

Converting one to the other means mapping each node's positional
`widgets_values` onto NAMED inputs, and the names and their order come from
`/object_info` — which depends on the exact node-pack versions installed on that
machine. **Nothing on the server does this conversion**; the frontend does it in
TypeScript. That is why four separate scripts in `~/ai-video` had their own
`wf2api`, and why this harness does it against the LIVE `/object_info` rather
than a hardcoded table.

### There is no undo system

The queue is the mutation log. `/queue` and `/history` are the introspection
surface, and `/interrupt` is the only "stop".

## Phase 2 — CLI architecture

### Why this harness and not the three MCP servers

comfy-mcp, comfyui-mcp and comfy-pilot already cover queue/poll/fetch, node
install, model download and live-canvas editing. This harness deliberately does
NOT re-wrap those. It covers what they do not, chosen from evidence: the 116
driver scripts archived at `E:\ai-video-archive\workbench\scripts` are 18,930
lines in which **66 re-implement `queue_prompt`, 62 re-implement history polling,
45 shell out to ffmpeg and 27 hand-roll PIL**.

### Command groups

    server     status / features / embeddings / free / interrupt / logs,
               settings list/get/set/unset (the verified settings surface),
               extensions (the frontend registry behind /extensions)
    nodes      list, search, schema, categories — the 1805 types and what each
               input is called, discoverable by category prefix
    workflow   convert (UI→API, with subgraph expansion), validate, info,
               outputs, deps, subgraphs (what each subgraph definition
               contains), models (the model FILES a graph names, checked
               against the server's own /models listings), get/set/unset a
               node input, export the patched graph, diff it against a file,
               graph (the DAG as execution layers), orphans (dead branches),
               prune (remove them, keeping exactly what renders)
    run        submit a graph and wait, with progress
    sweep      run ONE graph many times, varying named inputs (--param
               NODE.INPUT=v1,v2 zipped, --cross for the cartesian product,
               --plan variants.json for explicit variants): the parameter
               sweep that used to mean a shell loop of `workflow set` + `run`.
               Each variant is patched onto a deep copy — the session graph is
               untouched — VRAM is freed between variants, a failed variant
               does not abort the rest, and a patch naming an unknown node
               fails THAT variant before submission, costing no queue slot
    windows    the OOM-guarded window loop: several graphs, VRAM freed between,
               a failed window does not abort the rest
    queue      list / wait <id> / cancel / clear
    history    list / show <id> / outputs / clear (the canvas's Clear-history
               button, as an API call: POST /history with {"clear": true} or
               {"delete": [ids]}; `show` reads the entry's status.messages —
               the execution_error rows listing WHICH node failed and why —
               and can write the graph that ran out with --graph)
    assets     upload an input (--kind input/temp/output, --no-overwrite makes
               the server answer 409 instead of silently replacing),
               upload an inpainting mask, download an output
    userdata   list / get / put / move / copy / delete the server's user tree
               (move is the server's POST /userdata/{path}/move/{to}; copy is a
               GET and a PUT, because the API has no copy route)
    models     what is installed, per folder
    review     contact / frames — ONE thumbnail grid of the images a render
               (or sweep, or download directory) produced, and evenly spaced
               frame samples of a produced video, composed the same way.
               Pillow ships as the optional `review` extra (refused with the
               exact install command when absent); frame extraction shells
               out to ffmpeg/ffprobe, which must be on PATH
    traps      the recorded failure catalogue for this software

### State model

A session JSON holds: server URL, the loaded workflow (API format) and its
source path, the last `prompt_id`, and the output directory. One-shot mutations
auto-save; `--dry-run` suppresses the save. Saves take an exclusive lock.

### Rendering

There is no rendering gap to bridge here: the server IS the renderer. The
harness's job is to hand it a valid API graph and verify what came back — file
exists, non-zero, correct magic bytes, expected frame count/duration.

### Pre-flight: the three checks, and why there are three

`POST /prompt` validates a graph in two halves and neither asks whether the
model files exist. `workflow deps` answers "which node TYPES must I reinstall"
(from /object_info), `workflow validate` answers "what SHAPE would the server
reject" (required inputs, dangling wires) — and both pass a graph whose
CheckpointLoaderSimple names a checkpoint that is not on disk. That graph
queues clean and dies seconds into execution, on the loader node, after the
queue slot was already spent. `workflow models` is the third half: every
widget input whose name ends in `_name` (the way every core loader and the
packs that matter spell a filename) is checked against the server's OWN
`GET /models` listings, across ALL folders — the folder a node pack expects
is not guessable (`loras`? `Lora`? `diffusion_models`?), so the check is
membership anywhere, not membership in a predicted folder. A graph with no
model inputs never polls /models at all, so a folder outage cannot fail an
irrelevant check. Exits 1 when something is missing.

### Topology: `workflow graph`, and `workflow orphans` — the graph's wiring and weight

`workflow find` names nodes and `workflow set` patches them, but through v0.18
nothing said how the nodes CONNECT. The API graph is a `node -> class_type,
inputs` mapping and the wires hide inside its input values (`[8, 0]` means
"from node 8, slot 0"), which is unreadable without reconstructing it by
hand. Two commands now read it back:

- **`workflow graph [PATH]`** — the DAG as KAHN LAYERS: layer 0 is every node
  with no wires in (sources), each next layer consumes only the layers above
  it — which is the order the server's own executor walks the graph in. Every
  node is annotated with its incoming wires (`model:6.0` = input `model` from
  node 6, slot 0), marked `[OUTPUT]` when the schema says its class writes
  files, and marked `[DEAD]` when it feeds no output. `--json` carries the
  same thing as structured layers plus a flat edge list. A dependency cycle
  is an ERROR naming every node that ends up unlayerable — one that a member
  of the loop feeds as well — because the server would refuse this graph and
  "found out at queue time" is the expensive way to learn it.
- **`workflow orphans [PATH]`** — the fourth pre-flight check, next to deps
  (node TYPES), validate (SHAPE) and models (model FILES): this one is the
  graph's WEIGHT. Reachability is walked BACK from the output nodes over the
  graph's own wires, so a node not on that cone provably cannot change any
  file `run` will download — yet the server executes it anyway, and the VRAM
  it burns is VRAM the live render then loses. The everyday shape is the
  preview chain a final edit made redundant, or the SaveImage muted in the
  canvas that convert still kept. It exits 0 WITH orphans — a finding, not a
  failure — so it composes (`workflow orphans && run --download ./out`), but
  a graph with no output node is answered with the standard "nothing writes
  files" warning, since from no output everything is dead and the analysis
  says nothing useful.

Both accept `--path FILE` (either format), defaulting to the session graph,
like `info`/`find`/`outputs`. The functions live in `core/workflow.py`
(`edge_map`, `topo_layers`, `dead_nodes`) next to `diff_graphs` and
`model_refs`, and treat the same `[id, slot]` list convention as a wire.

### Pruning: `workflow prune` — the step `workflow orphans` stops short of

`orphans` is a triage report: it names the dead branches, and the agent decides.
That leaves the acting half done by hand — editing JSON to delete the nodes,
and hoping no live link pointed at one. `workflow prune [PATH]` is the
counterpart: the SAME backward walk from the output nodes decides what to keep,
and everything off the cone is dropped from the result — deep-copied, never
mutating the input, so a caller may keep the original `orphans` report while
acting on the pruned graph. The pruned graph renders exactly what the original
would, minus the redundant samplers, previews and checkpoint reads that were
burning the VRAM the live render loses to a CUDA OOM. `--path FILE` prunes a
file (either format), else the session graph; `-o OUT` writes the pruned graph;
`--load` (the default) also replaces the session graph so `run` picks it up —
with `--out` the session source points at the written file — and `--no-load`
leaves the session untouched (the report is still true, but nothing is
persisted, and the human output says so). With NO orphans the graph is passed
through unchanged, `pruned: False` — idempotent, safe to put before every
`run`. With NO output node it REFUSES with exit 1 instead of deleting
everything: from no root every node is an orphan, and pruning would wipe the
whole graph over what may be a typo'd output check; the error names the way
out (`workflow outputs`). The core function `prune()` lives in
`core/workflow.py` next to `dead_nodes` and returns
`{graph, removed, nodes_before, nodes_after, output_nodes, live, pruned}`.


### Batch variation: `sweep`, and why it is not `windows`

The most-scripted loop over this server is varying one input of one graph — a
seed, a width, a prompt — across N renders. The API has no batch endpoint for
it: every variation is its own `POST /prompt`, and the honest way to drive it
is to patch the graph per variant and queue once per variant. `windows` is the
wrong tool: it takes whole FILES (different graphs), not variations of one, and
before v0.16 the sweep was assembled by hand from `workflow set` + `run`, which
mutates the session graph, leaves the last override baked in, and loses the
mapping between variant and prompt id.

`sweep` does it in one command. Variants are built three ways, in order of
explicitness: `--param NODE.INPUT=v1,v2,…` (repeatable; the value lists are
ZIPPED — uneven lengths are an error, not a silent truncation — and `--cross`
takes the cartesian product), or `--plan variants.json`, a JSON array of
`{"label", "set": {node: {input: value}}}` for arbitrary combinations and for
values a comma would shred. A value is parsed as JSON when it parses, else kept
as a string — the same rule as `workflow set`, so `1.batch_size=2,1` queues
integers. Each variant is patched onto a DEEP COPY with the same `wf.set_input`
the CLI patch loop uses: a patch naming an unknown node or input fails THAT
variant before submission (no queue slot spent), and the caller's graph — the
session's — is never modified. The failure conventions are `run_windows`'s: a
failed variant does not abort the rest, VRAM is freed between variants
(`--keep-vram` opts out), and the summary reports `succeeded`/`failed` with
exit 1 if anything failed, so `sweep … && merge-the-outputs` chains stop.

### Subgraphs: the format that used to be refused

The canvas format grew subgraphs: a node whose `type` is a bare UUID is an
INSTANCE, and its body lives in the same file under `definitions.subgraphs[]`
with two boundary markers — an `inputNode` whose `inputs[]` are the slots the
instance exposes, and an `outputNode` whose `outputs[]` name what each exposed
output IS. Nothing on the server knows these names; until v0.17 the harness
named the instance and refused to convert it, which made every saved canvas
that uses subgraphs a dead end for `convert`, `deps` and `models` alike.

Expansion happens inside `to_api`, in place, so every downstream surface sees
through the boundary with no new code paths:

- The body is converted by the same recursive `to_api` — bypasses, reroutes,
  the `control_after_generate` off-by-one and further nesting all just apply.
- Inner ids are prefixed `"<instance>:<inner>"` (`2:e`, `2:b`, …), so two
  instances of one definition cannot collide, and the server accepts the
  opaque string ids verbatim (pinned by an E2E render).
- The instance's exposed inputs are fed BY NAME: a parent wire (resolved
  through bypasses/reroutes like any other link) or a promoted widget's value
  from the instance's `widgets_values` (positional against the definition's
  `widgets` list, or a name-keyed dict). Boundary rows whose consumer is
  itself a nested instance inject the value through the recursion, and node
  ids that legally live outside the inner graph are exempted from the
  dangling-wire cleanup for exactly that hop.
- Consumers of the instance's outputs are rewired to the inner origin by a
  fixpoint pass, which is also what settles instance-feeds-instance chains.
- The report gains `subgraphs_expanded` (which instances became how many
  nodes); inner warnings, drops and missing types carry the prefixed node id,
  so `workflow deps` names the packs a subgraph's BODY needs. A definition
  with no body, or nesting deeper than `MAX_SUBGRAPH_DEPTH` (10), stays
  unexpanded with the reason in `report["subgraphs"]`.

`workflow subgraphs PATH` reads the definitions before any conversion:
name, id, inner node/link counts, exposed inputs/outputs, promoted widgets,
which canvas nodes instantiate it, and whether it can be expanded here.

### Review: judging the renders without opening every file

The last item from the original "not implemented" list. The 116 archived
driver scripts contain 27 hand-rolled PIL contact-sheet composers and 45 ffmpeg
shells; v0.18 makes that loop a command pair, because a sweep of twelve
variants that can only be judged by opening twelve files is a sweep nobody
re-runs.

- **`review contact`** — ONE thumbnail grid of the images a render produced.
  Sources: a PROMPT_ID (default: the session's last prompt) whose image
  outputs are fetched from the server — filtered to the image buckets itself,
  because a video would be megabytes of dead weight in the scratch dir — or
  `--from DIR` over files already downloaded. The sheet is named after where
  it came from (`contact-<prompt_id>.png`, `contact-sheet.png`), `--cols` and
  `--thumb` control the grid, unreadable files are reported per tile and
  skipped (the windows rule again), and a directory of nothing is an ERROR,
  never an empty sheet.
- **`review frames VIDEO`** — evenly spaced (`--count`, default 8, mid-slice
  timestamps) frame samples of a produced video, one seek-then-grab ffmpeg
  invocation per frame so the container is not decoded N times, then composed
  by the same composer `review contact` uses. A frame that fails to extract
  is reported with its timestamp and the rest kept; ffprobe reading no
  duration, or every frame failing, is a refusal with the reasons.
- **Why Pillow is an extra, not a dependency**: the harness deliberately
  ships only what every command needs (click, prompt-toolkit). Review is a
  post-production nicety, so its composer lives behind
  `pip install 'cli-anything-comfyui[review]'` — and the refusal MESSAGE
  spells that out, so the failure mode is the install command, not an
  ImportError. Frame sampling needs ffmpeg/ffprobe on PATH by the same rule.
  Tests skip the composition cases when Pillow is absent and fake the
  ffmpeg/ffprobe binaries at the subprocess seam, so the unit suite runs
  green on a box with neither installed.

### The settings surface: reading and flipping the server's own switches (v0.21.0)

The UI persists every checkbox of its settings dialog into
`comfy.settings.json` and serves it at `GET /settings` — a FREE-FORM dict, so
an id nothing in core pre-declares (e.g. one a custom pack invented, or the
harness's own marker) is as ordinary an entry as `Comfy.DevMode`. That file
was unreachable until now: an agent driving a shared server could not read,
flip or revert a single one of them without hand-writing to the user tree —
and the settings file is NOT in the user tree, it is its own bucket.

- **`server settings list [--query TEXT]`** — the whole map, sorted, with
  `--query` substring-matching ids case-insensitively. The safe way to look
  BEFORE a set: an id the map does not carry is not an error, it is a value
  the UI has never written.
- **`server settings get ID`** — one value. The direct route
  (`GET /settings/{id}`) is tried first and the full map is the fallback, so
  the value is what the UI would load either way; an unset id exits 1 naming
  the `--query` way out, not a bare HTTP 404.
- **`server settings set ID VALUE [--raw]`** — the write is VERIFYING. VALUE
  is JSON when it parses (the `workflow set` rule: `42`, `1.5`, `true`,
  `[1, 2]` arrive typed) and a string otherwise; `--raw` insists on JSON.
  The previous value is read first, `POST /settings/{id}` writes the value
  JSON-encoded, and the map is read BACK — `stored: True` only when what
  comes back equals what was sent; anything else exits 1 with the value that
  came back, so a proxy quietly swallowing POSTs can never report success.
- **`server settings unset ID`** — `POST /settings` has no delete route, so
  removal is the same move the frontend makes: the whole merged map is saved
  back WITHOUT the key (`POST /settings` is the one bulk write; the report
  states how many keys went back). The read-back verifies the id is gone.
- **`server extensions`** — the sibling registry (`GET /extensions`): the
  frontend extensions each loaded pack registered. Separate from node TYPES:
  a pack whose backend half loaded shows up in `nodes list` while its UI half
  is missing here — and an entry that no longer resolves is a pack worth
  investigating, because the frontend refuses to boot properly when one of
  these files 404s.

Every command supports `--json`; the JSON shapes are
`{count, settings}` (list), `{id, value, via}` (get),
`{id, value, previous, after, stored}` (set),
`{id, previous, keys_written, removed}` (unset) and
`{count, extensions}` (extensions).
