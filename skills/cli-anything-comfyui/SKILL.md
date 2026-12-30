---
name: "cli-anything-comfyui"
description: "Drive a running ComfyUI from the shell: convert a saved canvas into a runnable API graph (handling the control_after_generate off-by-one), find which node packs a workflow needs, patch inputs, queue renders, poll, and fetch outputs from every bucket — images, gifs, videos and audio. Use when an agent must operate ComfyUI without the browser canvas."
---

# cli-anything-comfyui

A command-line interface **to** a running ComfyUI. It renders nothing itself:
ComfyUI is a hard dependency and must be reachable.

## Before anything else

```bash
cli-anything-comfyui --json server status
```

`up: false` or a non-zero exit means there is no server. Start ComfyUI (the
Desktop app, or `python main.py --listen 0.0.0.0 --port 8188`) or set
`COMFYUI_URL`. Do not proceed — nothing else in this CLI can work.

## Command groups

- `server` — `status`, `free` (unload models / free VRAM), `interrupt`, `logs`,
  `extensions` (the frontend registry behind /extensions), `settings` —
  `list [--query TEXT]`, `get <id>`, `set <id> <value> [--raw]` (VERIFIED: the
  map is read back and a set that did not stick exits 1), `unset <id>` (the
  whole map is saved back without the key — POST /settings has no delete)
- `nodes` — `list`, `search <text>`, `schema <ClassType>`
- `workflow` — `convert`, `deps`, `info`, `find`, `set`, `unset`, `validate`,
  `export`, `diff`, `graph`, `orphans`, `prune` (`orphans` names the dead
  branches; `prune` removes them, keeping exactly what renders)
- `run` — queue the loaded graph, wait, report outputs; `--extra-data 'JSON'`
  rides along with the prompt (e.g. a filename the server embeds in PNG metadata)
- `sweep` — run ONE graph many times varying named inputs: `--param
  NODE.INPUT=v1,v2` (zipped; `--cross` for the product) or `--plan
  variants.json`; each variant is patched onto a copy, so the session graph is
  untouched; a failed variant does not abort the rest
- `windows FILE1 FILE2 …` — several graphs in sequence, VRAM freed between
- `review` — `contact [prompt_id] [--from DIR]` (one thumbnail grid of the
  images a render produced; needs the `review` Pillow extra) and
  `frames VIDEO [--count N]` (evenly spaced frame samples; needs ffmpeg on PATH)
- `queue` — `list`, `wait <prompt_id> [--download DIR]`, `cancel <prompt_id>`, `clear`
- `history` — `list`, `show [prompt_id] [--graph PATH]`, `outputs [prompt_id]`,
  `clear [--id PROMPT_ID]` (`show` reports a failure's execution_error rows
  and can write the graph that ran; it exits 1 on an error entry)
- `assets` — `upload <file> [--kind input|temp|output] [--no-overwrite]`,
  `mask <file> <original_ref>`, `download <filename> <dest>`
- `userdata` — `list`, `get`, `put`, `move`, `copy`, `delete` the server's
  saved-workflow tree (`user/default/workflows/*.json` in the default install)
- `models` — model folders and their contents
- `traps` — recorded failure modes for this software
- `status` — session + server state

Every command accepts `--json`. Run with no subcommand for a REPL.

## The workflow that matters

```bash
cli-anything-comfyui --json workflow deps canvas.json      # can this even run here?
cli-anything-comfyui --json workflow convert canvas.json   # UI -> API, loads into session
cli-anything-comfyui --json workflow info                  # does it have an output node?
cli-anything-comfyui --json workflow set 3 seed 42
cli-anything-comfyui --json run --download ./out
```

`workflow convert` reads a saved canvas (`user/default/workflows/*.json`) and
produces the API graph `POST /prompt` accepts. It converts against the LIVE
`/object_info`, because widget names and their order come from the node packs
installed on the machine that will run the graph.

## Guidance for agents

**Check `output_nodes` before running.** `workflow info` reports them. A graph
with none executes, reports success, and writes no file — the quietest way to
waste a render.

**Read every output bucket.** `run` and `history outputs` return `outputs[]`
where each entry has a `bucket` of `images`, `gifs`, `videos` or `audio`. Code
that looks only at images finds nothing for video workflows.

**`workflow deps` before a migration.** It answers "which node packs must I
install" from the workflow itself. Missing types come back in
`missing_node_types`; a bare-UUID `class_type` is a SUBGRAPH, reported under
`subgraphs`, not a missing pack.

**`server free` between long renders.** Models stay resident between prompts. A
windowed render that never frees VRAM fills the card and dies partway.

**Errors are the useful output.** A rejected prompt names the node, the input
and the reason. Read it rather than retrying blind.

**`--dry-run`** suppresses the session save for any mutation.

**`run` only waits for prompts it submitted itself.** A prompt queued from the
canvas, another agent or an earlier shell is awaited with
`queue wait PROMPT_ID --download DIR` — same wait, outputs read from every
bucket. `queue list` names the ids.

**`workflow diff FILE`** answers "what did I change since the render that
worked" — the file is the baseline, the patched session graph is the current
state. `workflow unset NODE INPUT` removes an override instead of guessing a
replacement; `workflow export -o out.json` writes the patched graph to disk.

**`assets mask FILE ORIGINAL_REF`** uploads an inpainting mask tied to the
image it belongs to. Without ORIGINAL_REF the server files the mask as a loose
picture and the inpaint graph masks nothing.

**`traps`** lists what has actually gone wrong on this estate, with the fix for
each. Read it before debugging from first principles.

## JSON shapes worth knowing

- `server status` → `{up, comfyui_version, os, devices[{name, vram_free_gb}], argv}`
- `workflow convert` → `{nodes, dropped[], warnings[], missing_node_types[], subgraphs[]}`
- `workflow info` → `{nodes, output_nodes[], by_class_type{}}`
- `workflow diff` → `{baseline, same, added[], removed[], changed[{node, class_type, changes[{input, from, to}]}]}`
- `run` → `{prompt_id, elapsed_s, output_count, outputs[{bucket, filename, subfolder, type}]}`
- `settings list` → `{count, settings{}}` · `settings get` → `{id, value, via}` ·
  `settings set` → `{id, value, previous, after, stored}` ·
  `settings unset` → `{id, previous, keys_written, removed}`
- `nodes schema X` → `inputs[{name, type, widget, control_after_generate, default, choices}]`

## Not implemented

Subgraphs are expanded when their definition carries nodes, and reported
unexpanded otherwise — never converted wrongly. `review` needs the optional
`review` Pillow extra (`pip install 'cli-anything-comfyui[review]'`), and
`review frames` needs ffmpeg/ffprobe on PATH — both refuse with the exact
thing to install. No preview bundle support.
