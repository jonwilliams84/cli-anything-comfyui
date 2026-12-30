# cli-anything-comfyui

A command-line interface to a **running ComfyUI**. It converts saved canvases
into runnable graphs, tells you which node packs a workflow needs, queues
renders, and verifies what came back.

It renders nothing itself. ComfyUI is a hard dependency.

## Install the software first

ComfyUI must be running and reachable. Either the Desktop app, or:

```bash
python main.py --listen 0.0.0.0 --port 8188
```

The harness defaults to `http://127.0.0.1:8188`. Point it elsewhere with
`--url` or `COMFYUI_URL`. A WSL shell reaches a Windows ComfyUI on
`127.0.0.1:8188` when WSL2 mirrored networking is on.

## Install the CLI

```bash
pip install -e .
cli-anything-comfyui --version
```

## Use it

```bash
cli-anything-comfyui server status              # version, devices, free VRAM
cli-anything-comfyui server features            # the server's feature flags
cli-anything-comfyui server settings list       # the settings the UI would load
cli-anything-comfyui server settings set Comfy.PreviewFormat webp  # flip one, verified
cli-anything-comfyui server extensions          # frontend extensions the packs registered
cli-anything-comfyui nodes schema KSampler      # inputs: which are widgets, which are links
cli-anything-comfyui nodes categories           # category prefixes installed here, with counts
cli-anything-comfyui workflow deps my.json      # which node packs this canvas needs
cli-anything-comfyui workflow models my-api.json  # are the model FILES it names on the server
cli-anything-comfyui workflow subgraphs my.json # what each subgraph definition contains
cli-anything-comfyui workflow convert my.json   # canvas -> runnable API graph (subgraphs expand)
cli-anything-comfyui workflow outputs my-api.json  # which nodes in a graph write files
cli-anything-comfyui workflow graph my-api.json  # layers + wiring: what feeds what, in execution order
cli-anything-comfyui workflow orphans my-api.json  # dead branches the server would still run
cli-anything-comfyui workflow prune my-api.json -o live.json  # remove them, keep what renders
cli-anything-comfyui workflow set 3 seed 42     # patch one input
cli-anything-comfyui run --download ./out       # queue, wait, fetch what it made
cli-anything-comfyui run --extra-data '{"filename": "job1"}'   # metadata with the prompt
cli-anything-comfyui sweep --param 3.seed=1,2,3 --download ./out  # one graph, N renders
cli-anything-comfyui sweep --cross --param 3.seed=1,2 --param 3.cfg=5,9  # 4 renders
cli-anything-comfyui sweep --plan variants.json                # explicit variants
cli-anything-comfyui queue wait canvas-pid --download ./out   # await a prompt queued elsewhere
cli-anything-comfyui history show canvas-pid                   # why a render failed: the server's execution messages
cli-anything-comfyui history clear --id canvas-pid             # prune one finished prompt
cli-anything-comfyui assets upload mask.png --kind temp --no-overwrite
cli-anything-comfyui windows w1.json w2.json    # a windowed render: VRAM freed between
cli-anything-comfyui review contact ./out       # ONE thumbnail grid of everything ./out made
cli-anything-comfyui review contact canvas-pid  # ...or straight off a history entry
cli-anything-comfyui review frames ./out/film.mp4  # 8 evenly spaced frames as one strip
cli-anything-comfyui userdata list user/default/workflows      # the server's saved-workflow tree
cli-anything-comfyui userdata put user/default/workflows/r.json r.json  # push a graph into it
cli-anything-comfyui userdata move user/default/workflows/r.json user/default/workflows/r2.json
cli-anything-comfyui userdata copy user/default/workflows/r.json user/default/workflows/r-v2.json
cli-anything-comfyui traps                      # the recorded ways this goes wrong
```

Run with no arguments for the REPL. Every command takes `--json`.

## What it is for

ComfyUI has three MCP servers already, and this harness deliberately does not
re-wrap them. It covers what they do not:

**Converting a saved canvas into something you can run.** A canvas stores widget
values POSITIONALLY; `POST /prompt` wants them under their real names, and the
names come from the node packs installed on the machine that will run it. The
harness converts against the live `/object_info` for that reason.

The conversion has a trap that four hand-rolled converters in this estate got
wrong: a widget with `control_after_generate` occupies **two** slots, so a real
KSampler stores seven values for six inputs. Consume one slot each and the graph
runs with `steps="randomize"`.

**Telling you what a workflow needs.** `workflow deps` reads the requirement off
the workflow instead of off your memory. Run across 48 archived canvases it
reported: 22 want rgthree, 5 want KJNodes' Get/SetNode, 2 want GGUF.

**Checking the graph will not die mid-render.** Three pre-flight checks, each
covering what the others cannot: `workflow deps` (node TYPES), `workflow
validate` (graph SHAPE), and `workflow models` (model FILES — every widget input
ending in `_name`, checked against the server's own `/models` listings, all
folders). Both of the first two pass a graph whose CheckpointLoaderSimple names
a checkpoint that is not on disk; that graph queues clean and dies seconds into
execution. `workflow models` exits 1 when something is missing.

**Seeing the wiring, and the weight.** `workflow graph` reads the graph back
as the execution order it actually runs in — Kahn layers, with every node's
wires annotated (`model:6.0` = input `model` from node 6, slot 0), output
nodes marked, and a cyclic graph refused with every node stuck in it, before
a queue slot is spent. `workflow orphans` names the branches NO output node
depends on — the preview chain a final edit made redundant, the SaveImage
muted in the canvas that convert still kept — which the server executes
anyway, burning the VRAM the live render then loses to a CUDA OOM. A
finding, not a failure: it exits 0, so `workflow orphans && run` composes.
`workflow prune` is the step `orphans` stops short of: it removes what the
report lists, keeping exactly the cone that renders — `-o live.json` writes it,
and `--load` (the default) also replaces the session graph so `run` picks it
up. With no output node it refuses rather than deleting every node.

**Flipping the server's own switches.** The UI stores its settings in
`comfy.settings.json` as a FREE-FORM dict — ids nothing in core pre-declares —
and `POST /settings` is the surface behind every checkbox in the UI's settings
dialog. `server settings list --query` reads that map (`server settings get`
falls back to it when a server's single-value route answers oddly), and
`server settings set ID VALUE` writes one id and then READS IT BACK, exiting 1
when the value did not land — a proxy that swallows the POST can never report
success. VALUES are JSON when they parse (so `42`, `1.5`, `true` arrive typed)
and strings otherwise, the rule `workflow set` already uses; `--raw` insists on
JSON. Removing a setting is `server settings unset` — the API has no delete, so
it saves the whole merged map WITHOUT the key, exactly what the frontend does.
`server extensions` is the sibling registry: which frontend extensions the
loaded packs registered — a pack whose UI half failed to load shows up in
`nodes list` but not here.

**Not lying about what happened.** Outputs are read from every bucket — images,
gifs, videos, audio — because code that reads only `images` finds nothing for
every video workflow. A graph with no output node is flagged before it wastes a
render.

**Batch variation of ONE graph.** `sweep` runs the same graph once per variant
of a named input — the seed/width/prompt loop that used to mean a shell chain
of `workflow set` + `run`, mutating the session graph and leaving the last
override baked in. Each variant is patched onto a copy (`--param
NODE.INPUT=v1,v2` zipped, `--cross` for the product, `--plan variants.json`
for arbitrary combinations), VRAM is freed between variants, a failed variant
does not abort the rest, and a patch naming an unknown node costs no queue slot.

**Subgraphs, expanded instead of refused.** A node whose `class_type` is a bare
UUID is a subgraph instance: its body lives in the canvas under
`definitions.subgraphs[]` and no server knows its name. `workflow convert` now
expands them in place — the body's nodes enter the API graph with ids
`"<instance>:<inner>"` (`2:e`, `2:b`, …), the instance's exposed inputs are fed
by name from the parent graph's wires or the instance's promoted widget values,
consumers of the instance's outputs are rewired to the inner node that produces
the value, and nesting expands recursively. That makes every downstream check
see through the boundary: `workflow deps` names the node TYPES a subgraph's
body needs, `workflow models` checks the FILES it names, `workflow validate`
checks its shape. `workflow subgraphs my.json` lists what each definition
contains — inner nodes, exposed inputs/outputs, promoted widgets, which canvas
nodes instantiate it, and whether it can be expanded here — before conversion.
A definition with no body (or nesting past 10 deep) stays unexpanded and is
reported with the reason rather than faked.

## Session

State lives in `~/.config/cli-anything-comfyui/session.json`: the server URL, the
loaded graph, the last prompt id. One-shot mutations auto-save; `--dry-run`
suppresses it. Saves take an exclusive lock.

## Tests

```bash
CLI_ANYTHING_FORCE_INSTALLED=1 python -m pytest cli_anything/comfyui/tests/ -v -s
```

E2E tests drive a real ComfyUI and **fail** rather than skip when one is absent.
Two of them render an image and check the PNG magic bytes on the downloaded
file. See `tests/TEST.md`.

**Judging what came back.** `review contact` composes the images a render (or a
`sweep`, or a directory of downloads) produced into ONE thumbnail grid, and
`review frames` samples evenly spaced frames out of a produced video — the loop
27 hand-rolled PIL composers and 45 ffmpeg shells in the archive each did their
own way. It reads history entries the same place `history outputs` does, filters
to the image bucket itself, and verifies every tile landed. The sheet needs
Pillow, which ships as an optional extra
(`pip install 'cli-anything-comfyui[review]'`) — refusing with that exact
command instead of an ImportError when it is absent; frame sampling additionally
shells out to `ffmpeg`/`ffprobe`, which must be on PATH, and refuses by name
when they are not.

## Not built yet

- **Userdata copy is client-side.** `userdata move` wraps the server's
  `POST /userdata/{path}/move/{to}`; `userdata copy` composes a GET and a PUT
  because the API has no copy route.
