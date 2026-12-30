"""cli-anything-comfyui — drive a running ComfyUI from the shell.

Every command supports `--json`. With no subcommand this enters the REPL.
"""

from __future__ import annotations

import itertools
import json as _json
import os
import re
import sys
import tempfile

import click

from cli_anything.comfyui.core import review as review_core
from cli_anything.comfyui.core import run as run_core
from cli_anything.comfyui.core import session as session_core
from cli_anything.comfyui.core import workflow as wf
from cli_anything.comfyui.utils.comfyui_backend import (
    ComfyError,
    ComfyUI,
    DEFAULT_URL,
    graph_of,
    outputs_of,
)

__version__ = "0.21.0"
_DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


# --------------------------------------------------------------------- output


def emit(ctx, payload, human=None):
    """One printer. `--json` anywhere in the invocation wins."""
    if ctx.obj.get("json"):
        click.echo(_json.dumps(payload, indent=2, sort_keys=True, default=str))
        return
    if human is not None:
        click.echo(human if isinstance(human, str) else "\n".join(human))
        return
    click.echo(_json.dumps(payload, indent=2, sort_keys=True, default=str))


def die(msg, code=1):
    """Fail loudly. Agents self-correct from the message, not the exit code."""
    click.echo(f"error: {msg}", err=True)
    sys.exit(code)


json_option = click.option(
    "--json", "json_", is_flag=True, default=False, help="Machine-readable output."
)


def _merge_json(ctx, json_):
    if json_:
        ctx.obj["json"] = True


def client(ctx):
    return ComfyUI(url=ctx.obj.get("url") or DEFAULT_URL, timeout=ctx.obj.get("timeout") or 60)


def _object_info(ctx):
    """Cached per invocation — /object_info is ~1800 entries and several MB."""
    if "object_info" not in ctx.obj:
        ctx.obj["object_info"] = client(ctx).object_info()
    return ctx.obj["object_info"]


def _state(ctx):
    if "state" not in ctx.obj:
        ctx.obj["state"] = session_core.load(ctx.obj.get("session"), url=ctx.obj.get("url"))
    return ctx.obj["state"]


def _autosave(ctx, state):
    """Save after a mutation unless --dry-run. See HARNESS auto-save rule."""
    return session_core.save(state, dry_run=ctx.obj.get("dry_run", False))


# ------------------------------------------------------------------ root group


@click.group(invoke_without_command=True)
@click.option(
    "--url", default=None, help=f"ComfyUI base URL (default {DEFAULT_URL}, or $COMFYUI_URL)."
)
@click.option(
    "--session",
    default=None,
    help="Session file (default ~/.config/cli-anything-comfyui/session.json).",
)
@click.option("--timeout", default=60, type=int, show_default=True, help="HTTP timeout, seconds.")
@click.option("--dry-run", is_flag=True, default=False, help="Do not save session changes.")
@click.option("--json", "json_", is_flag=True, default=False, help="Machine-readable output.")
@click.version_option(__version__, prog_name="cli-anything-comfyui")
@click.pass_context
def cli(ctx, url, session, timeout, dry_run, json_):
    """Drive a running ComfyUI: workflows, nodes, queue, renders, outputs.

    This harness talks to a REAL ComfyUI over HTTP. It renders nothing itself.
    Start one first (the Desktop app, or `python main.py --listen 0.0.0.0`).
    """
    ctx.ensure_object(dict)
    ctx.obj.update(
        {"url": url, "session": session, "timeout": timeout, "dry_run": dry_run, "json": json_}
    )
    if ctx.invoked_subcommand is None:
        ctx.invoke(repl)


# ---------------------------------------------------------------------- server


@cli.group()
def server():
    """The ComfyUI instance itself: is it up, what is it, free its VRAM."""


@server.command("status")
@json_option
@click.pass_context
def server_status(ctx, json_):
    """Version, OS, devices and free VRAM."""
    _merge_json(ctx, json_)
    c = client(ctx)
    try:
        s = c.system_stats()
    except ComfyError as exc:
        die(str(exc))
    sysinfo = s.get("system") or {}
    devs = []
    for d in s.get("devices") or []:
        devs.append(
            {
                "name": d.get("name"),
                "type": d.get("type"),
                "vram_total_gb": round((d.get("vram_total") or 0) / 2**30, 1),
                "vram_free_gb": round((d.get("vram_free") or 0) / 2**30, 1),
            }
        )
    payload = {
        "url": c.url,
        "up": True,
        "comfyui_version": sysinfo.get("comfyui_version"),
        "os": sysinfo.get("os"),
        "python": sysinfo.get("python_version", "")[:12],
        "ram_free_gb": round((sysinfo.get("ram_free") or 0) / 2**30, 1),
        "devices": devs,
        "argv": sysinfo.get("argv") or [],
    }
    lines = [f"ComfyUI {payload['comfyui_version']} on {payload['os']}  ({c.url})"]
    for d in devs:
        lines.append(f"  {d['name']}  {d['vram_free_gb']}/{d['vram_total_gb']} GB VRAM free")
    lines.append(f"  host RAM free: {payload['ram_free_gb']} GB")
    emit(ctx, payload, lines)


@server.command("free")
@click.option(
    "--keep-models", is_flag=True, default=False, help="Free cache but keep models resident."
)
@json_option
@click.pass_context
def server_free(ctx, keep_models, json_):
    """Unload models and free VRAM.

    The lever for long renders. Models stay resident between prompts, and a
    windowed render that never calls this is how a card fills up mid-film.
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).free(unload_models=not keep_models, free_memory=True)
    except ComfyError as exc:
        die(str(exc))
    emit(ctx, res, "freed VRAM" + ("" if keep_models else " and unloaded models"))


@server.command("interrupt")
@json_option
@click.pass_context
def server_interrupt(ctx, json_):
    """Stop whatever is executing now."""
    _merge_json(ctx, json_)
    try:
        emit(ctx, client(ctx).interrupt(), "interrupted the running prompt")
    except ComfyError as exc:
        die(str(exc))


@server.command("features")
@json_option
@click.pass_context
def server_features(ctx, json_):
    """The server's feature flags (/features)."""
    _merge_json(ctx, json_)
    try:
        emit(ctx, client(ctx).features())
    except ComfyError as exc:
        die(str(exc))


@server.command("logs")
@click.option("--limit", default=100, show_default=True, type=int)
@json_option
@click.pass_context
def server_logs(ctx, limit, json_):
    """The server's own recent log lines.

    A rejected prompt says WHAT was refused; the log says what happened around
    it — the OOM warning, the missing pack, the failed checkpoint load.
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).logs(limit=limit)
    except ComfyError as exc:
        die(str(exc))
    entries = res.get("entries") or [] if isinstance(res, dict) else list(res or [])
    lines = [f"{len(entries)} log line(s)"]
    for e in entries[-limit:]:
        msg = e.get("m") if isinstance(e, dict) else e
        lines.append(f"  {msg}")
    emit(ctx, {"count": len(entries), "entries": entries[-limit:]}, lines)


@server.command("embeddings")
@json_option
@click.pass_context
def server_embeddings(ctx, json_):
    """The embeddings this server has."""
    _merge_json(ctx, json_)
    try:
        res = client(ctx).embeddings()
    except ComfyError as exc:
        die(str(exc))
    items = res if isinstance(res, list) else list(res or {})
    emit(
        ctx,
        {"count": len(items), "items": items},
        [f"{len(items)} embedding(s)"] + [f"  {i}" for i in items[:40]],
    )


@server.command("extensions")
@json_option
@click.pass_context
def server_extensions(ctx, json_):
    """The frontend extensions the loaded packs registered (/extensions).

    A separate registry from node TYPES: a pack whose backend half loaded
    shows up in `nodes list` while its UI half can still be missing. The
    frontend also refuses to boot properly when one of these files 404s,
    so an entry here that no longer resolves is a pack worth investigating.
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).extensions()
    except ComfyError as exc:
        die(str(exc))
    items = res if isinstance(res, list) else list(res or {})
    emit(
        ctx,
        {"count": len(items), "extensions": items},
        [f"{len(items)} extension(s)"] + [f"  {i}" for i in items[:20]],
    )


def _short(value, width=60):
    """One line per setting in human output: JSON-quoted, then clipped."""
    text = _json.dumps(value, default=str)
    return text if len(text) <= width else text[: width - 1] + "…"


# ------------------------------------------------------------------- settings


@server.group()
def settings():
    """The server's persisted settings: read one, flip one, remove one.

    The UI stores these in `comfy.settings.json` as a FREE-FORM dict — ids
    nothing in core knows are ordinary entries, so a custom pack's switch
    reads back through the same three commands. Set is VERIFYING: after a
    `POST /settings/{id}` the map is read back and the command exits 1 when
    the value did not land, so a proxy quietly swallowing PUT/POST can never
    report success.
    """


@settings.command("list")
@click.option("--query", default=None, help="Only ids containing this text, case-insensitive.")
@json_option
@click.pass_context
def settings_list(ctx, query, json_):
    """Every setting the server carries (/settings).

    The safe way to look BEFORE a set: an id the map does not carry is not
    an error, it is a value the UI has never written.
    """
    _merge_json(ctx, json_)
    try:
        values = client(ctx).settings()
    except ComfyError as exc:
        die(str(exc))
    if not isinstance(values, dict):
        die(f"/settings answered {type(values).__name__}, not a map — is this really ComfyUI?")
    if query:
        values = {k: v for k, v in values.items() if query.lower() in k.lower()}
    else:
        values = dict(values)
    items = {k: values[k] for k in sorted(values)}
    lines = [f"{len(items)} setting(s)"]
    for k, v in items.items():
        lines.append(f"  {k} = {_short(v)}")
    emit(ctx, {"count": len(items), "settings": items}, lines)


@settings.command("get")
@click.argument("setting_id")
@json_option
@click.pass_context
def settings_get(ctx, setting_id, json_):
    """One setting's value. Unset is an error, naming the way out.

    Tries the single-value endpoint (`GET /settings/{id}`) first and falls
    back to the full map for a server whose single route answers oddly —
    either way the value is what the UI would load.
    """
    _merge_json(ctx, json_)
    c = client(ctx)
    try:
        value = c.setting(setting_id)
        via = "endpoint"
    except ComfyError:
        try:
            full = c.settings()
        except ComfyError as exc:
            die(str(exc))
        if not isinstance(full, dict) or setting_id not in full:
            die(
                f"setting {setting_id!r} is not set — `server settings list --query <text>` "
                "names what is."
            )
        value = full[setting_id]
        via = "map"
    emit(ctx, {"id": setting_id, "value": value, "via": via}, f"{setting_id} = {_short(value)}")


@settings.command("set")
@click.argument("setting_id")
@click.argument("value")
@click.option("--raw", is_flag=True, default=False, help="VALUE is JSON, used verbatim.")
@json_option
@click.pass_context
def settings_set(ctx, setting_id, value, raw, json_):
    """Set one setting and verify the server took it.

    VALUE is JSON when it parses (so 42, 1.5, true and [1, 2] arrive typed)
    and a string otherwise — the rule `workflow set` already uses. --raw
    insists on JSON, for values like the string "42". `--json` reports
    {id, value, previous, after, stored}; a set that did not stick exits 1
    carrying the value that came back instead.
    """
    _merge_json(ctx, json_)
    parsed = _strict_json(value) if raw else _coerce(value)
    c = client(ctx)
    try:
        before = c.settings()
        previous = before.get(setting_id) if isinstance(before, dict) else None
    except ComfyError as exc:
        die(str(exc))
    try:
        c.set_setting(setting_id, parsed)
    except ComfyError as exc:
        die(str(exc))
    try:
        after = c.settings().get(setting_id)
    except ComfyError as exc:
        die(str(exc))
    stored = after == parsed
    payload = {
        "id": setting_id,
        "value": parsed,
        "previous": previous,
        "after": after,
        "stored": stored,
    }
    if not stored:
        die(
            f"the server accepted the write but still reports {_short(after)} for "
            f"{setting_id!r} — check what sits between this shell and ComfyUI"
        )
    emit(ctx, payload, f"{setting_id}: {_short(previous)} -> {_short(after)}")


@settings.command("unset")
@click.argument("setting_id")
@json_option
@click.pass_context
def settings_unset(ctx, setting_id, json_):
    """Remove a setting: save the map back WITHOUT the key.

    `POST /settings` has no delete; this is the same move the frontend
    makes — it saves the whole merged map minus the one id, so the write is
    a full replacement and the report says how many keys went back.
    """
    _merge_json(ctx, json_)
    c = client(ctx)
    try:
        full = c.settings()
    except ComfyError as exc:
        die(str(exc))
    if not isinstance(full, dict):
        die(f"/settings answered {type(full).__name__}, not a map — is this really ComfyUI?")
    if setting_id not in full:
        die(f"setting {setting_id!r} is not set — nothing to unset.")
    remaining = {k: v for k, v in full.items() if k != setting_id}
    dropped = full[setting_id]
    try:
        c.set_settings(remaining)
    except ComfyError as exc:
        die(str(exc))
    try:
        gone = setting_id not in (c.settings() or {})
    except ComfyError as exc:
        die(str(exc))
    payload = {
        "id": setting_id,
        "previous": dropped,
        "keys_written": len(remaining),
        "removed": gone,
    }
    if not gone:
        die(f"the server accepted the write but still reports {setting_id!r} in the map")
    emit(ctx, payload, f"{setting_id}: removed ({len(remaining)} key(s) written back)")


# ----------------------------------------------------------------------- nodes


@cli.group()
def nodes():
    """The node types this ComfyUI has, and what their inputs are called."""


@nodes.command("list")
@click.option("--category", default=None, help="Filter by category prefix.")
@click.option("--limit", default=40, show_default=True, type=int)
@json_option
@click.pass_context
def nodes_list(ctx, category, limit, json_):
    """List installed node types."""
    _merge_json(ctx, json_)
    try:
        oi = _object_info(ctx)
    except ComfyError as exc:
        die(str(exc))
    rows = []
    for name, info in oi.items():
        cat = info.get("category") or ""
        if category and not cat.lower().startswith(category.lower()):
            continue
        rows.append({"name": name, "category": cat, "output_node": bool(info.get("output_node"))})
    rows.sort(key=lambda r: (r["category"], r["name"]))
    payload = {"count": len(rows), "shown": min(limit, len(rows)), "nodes": rows[:limit]}
    emit(
        ctx,
        payload,
        [f"{len(rows)} node types (showing {min(limit, len(rows))})"]
        + [f"  {r['name']:44s} {r['category']}" for r in rows[:limit]],
    )


@nodes.command("search")
@click.argument("text")
@click.option("--limit", default=25, show_default=True, type=int)
@json_option
@click.pass_context
def nodes_search(ctx, text, limit, json_):
    """Find a node type by name or category."""
    _merge_json(ctx, json_)
    try:
        oi = _object_info(ctx)
    except ComfyError as exc:
        die(str(exc))
    t = text.lower()
    hits = [
        {
            "name": n,
            "category": (i.get("category") or ""),
            "output_node": bool(i.get("output_node")),
        }
        for n, i in oi.items()
        if t in n.lower() or t in (i.get("category") or "").lower()
    ]
    hits.sort(key=lambda h: (len(h["name"]), h["name"]))
    emit(
        ctx,
        {"query": text, "count": len(hits), "matches": hits[:limit]},
        [f"{len(hits)} match(es) for {text!r}"]
        + [f"  {h['name']:44s} {h['category']}" for h in hits[:limit]],
    )


@nodes.command("schema")
@click.argument("class_type")
@json_option
@click.pass_context
def nodes_schema(ctx, class_type, json_):
    """A node's inputs: names, types, defaults, and which are WIDGETS.

    The widget/link distinction is what `workflow convert` depends on, so it is
    shown explicitly rather than left to be inferred.
    """
    _merge_json(ctx, json_)
    try:
        oi = _object_info(ctx)
    except ComfyError as exc:
        die(str(exc))
    if class_type not in oi:
        die(f"no node type {class_type!r} on this ComfyUI. Try: nodes search {class_type}")
    info = oi[class_type]
    rows = []
    for name, spec in wf.schema_inputs(oi, class_type):
        t = spec[0] if isinstance(spec, list) and spec else spec
        opts = spec[1] if isinstance(spec, list) and len(spec) > 1 else {}
        rows.append(
            {
                "name": name,
                "type": "COMBO" if isinstance(t, list) else t,
                "widget": wf._is_widget(spec),
                "control_after_generate": wf._has_control_after_generate(spec),
                "default": (opts or {}).get("default") if isinstance(opts, dict) else None,
                "choices": t[:8] if isinstance(t, list) else None,
            }
        )
    payload = {
        "class_type": class_type,
        "category": info.get("category"),
        "output_node": bool(info.get("output_node")),
        "outputs": info.get("output_name") or info.get("output") or [],
        "inputs": rows,
    }
    lines = [
        f"{class_type}  ({info.get('category')})",
        f"  outputs: {', '.join(str(o) for o in payload['outputs'])}",
    ]
    for r in rows:
        kind = "widget" if r["widget"] else "link"
        extra = " +control_after_generate" if r["control_after_generate"] else ""
        lines.append(f"  {r['name']:22s} {str(r['type'])[:22]:22s} {kind}{extra}")
    emit(ctx, payload, lines)


@nodes.command("categories")
@json_option
@click.pass_context
def nodes_categories(ctx, json_):
    """The category prefixes installed here, with node counts.

    `nodes list --category` filters, but filtering needs something to filter BY.
    This is the discovery half: what this server actually has, biggest first.
    """
    _merge_json(ctx, json_)
    try:
        oi = _object_info(ctx)
    except ComfyError as exc:
        die(str(exc))
    counts = {}
    for info in oi.values():
        cat = info.get("category") or "(none)"
        counts[cat] = counts.get(cat, 0) + 1
    rows = [
        {"category": cat, "nodes": n}
        for cat, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    ]
    emit(
        ctx,
        {"count": len(rows), "node_types": len(oi), "categories": rows},
        [f"{len(rows)} categor(y/ies) across {len(oi)} node types"]
        + [f"  {r['nodes']:>5d}  {r['category']}" for r in rows[:40]],
    )


# -------------------------------------------------------------------- workflow


@cli.group()
def workflow():
    """Workflows as code: convert a canvas, inspect it, patch it, check it."""


@workflow.command("convert")
@click.argument("path", type=click.Path())
@click.option("-o", "--out", default=None, help="Write the API graph here.")
@click.option("--load/--no-load", "do_load", default=True, help="Also load it into the session.")
@click.option("--strict/--no-strict", default=True, help="Fail on missing node types.")
@click.option("--keep-muted", is_flag=True, default=False, help="Include muted (mode 2) nodes.")
@json_option
@click.pass_context
def workflow_convert(ctx, path, out, do_load, strict, keep_muted, json_):
    """Canvas (UI) workflow -> API graph the server accepts.

    Converted against this machine's live /object_info, because widget names and
    their ORDER come from the installed node packs.
    """
    _merge_json(ctx, json_)
    try:
        ui = wf.load(path)
        oi = _object_info(ctx)
        api, report = wf.to_api(ui, oi, keep_muted=keep_muted, strict=strict)
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    if out:
        out = os.path.abspath(os.path.expanduser(out))
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            _json.dump(api, fh, indent=2, sort_keys=True)
    saved = None
    if do_load:
        st = _state(ctx)
        st["workflow"] = api
        st["workflow_source"] = os.path.abspath(os.path.expanduser(path))
        saved = _autosave(ctx, st)
    payload = {"source": path, "out": out, "nodes": len(api), **report, "session": saved}
    lines = [f"converted {report.get('nodes_in', '?')} canvas nodes -> {len(api)} API nodes"]
    for s in report.get("subgraphs_expanded", [])[:8]:
        lines.append(
            f"  expanded subgraph {s['name']} (node {s['node']}) -> {s['nodes_out']} nodes"
        )
    for d in report.get("dropped", [])[:8]:
        lines.append(f"  dropped node {d['node']} ({d['class_type']}): {d['why']}")
    for w in report.get("warnings", [])[:8]:
        lines.append(f"  warning: node {w.get('node')} {w.get('input', '')} — {w['why']}")
    if out:
        lines.append(f"  wrote {out}")
    emit(ctx, payload, lines)


@workflow.command("deps")
@click.argument("path", type=click.Path())
@json_option
@click.pass_context
def workflow_deps(ctx, path, json_):
    """What this workflow needs that this ComfyUI does not have.

    Run it before a migration: it answers "which node packs must I reinstall"
    from the workflows themselves rather than from memory.
    """
    _merge_json(ctx, json_)
    try:
        ui = wf.load(path)
        api, report = wf.to_api(ui, _object_info(ctx), strict=False)
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    payload = {
        "source": path,
        "missing_node_types": report["missing_node_types"],
        "subgraphs": report["subgraphs"],
        "subgraphs_expanded": report.get("subgraphs_expanded", []),
        "nodes": len(api),
        "satisfied": not report["missing_node_types"],
    }
    if payload["satisfied"] and not payload["subgraphs"]:
        lines = ["every node type in this workflow is installed"]
    else:
        lines = []
        if payload["missing_node_types"]:
            lines.append("missing node types:")
            lines += [f"  {t}" for t in payload["missing_node_types"]]
        for s in payload["subgraphs"]:
            lines.append(f"  subgraph (not expanded): {s['name']}")
    for s in report.get("subgraphs_expanded", []):
        lines.append(f"  subgraph (expanded): {s['name']} -> {s['nodes_out']} node(s)")
    emit(ctx, payload, lines)


@workflow.command("info")
@click.option(
    "--path", "path", default=None, type=click.Path(), help="Inspect a file instead of the session."
)
@json_option
@click.pass_context
def workflow_info(ctx, path, json_):
    """What the loaded graph is: node counts, and which nodes produce files."""
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        oi = _object_info(ctx)
    except ComfyError as exc:
        die(str(exc))
    outs = wf.outputs(api, oi)
    by_type = {}
    for e in api.values():
        by_type[e.get("class_type")] = by_type.get(e.get("class_type"), 0) + 1
    payload = {
        "nodes": len(api),
        "output_nodes": outs,
        "by_class_type": dict(sorted(by_type.items(), key=lambda kv: -kv[1])),
    }
    lines = [f"{len(api)} nodes, {len(outs)} output node(s)"]
    if not outs:
        lines.append("  WARNING: no output node — this graph will run and write nothing")
    for o in outs:
        lines.append(f"  output: node {o['node']} ({o['class_type']})")
    emit(ctx, payload, lines)


@workflow.command("find")
@click.option("--type", "class_type", default=None, help="Match class_type.")
@click.option("--title", default=None, help="Match the node's title.")
@json_option
@click.pass_context
def workflow_find(ctx, class_type, title, json_):
    """Locate nodes by type or title, so you need not know numeric ids."""
    _merge_json(ctx, json_)
    api = _graph(ctx, None)
    hits = wf.find_nodes(api, class_type=class_type, title=title)
    emit(
        ctx,
        {"count": len(hits), "matches": hits},
        [f"{len(hits)} match(es)"]
        + [
            f"  node {h['node']:>5s}  {h['class_type']}"
            + (f"  “{h['title']}”" if h["title"] else "")
            for h in hits
        ],
    )


@workflow.command("outputs")
@click.option(
    "--path", "path", default=None, type=click.Path(), help="Inspect a file instead of the session."
)
@json_option
@click.pass_context
def workflow_outputs(ctx, path, json_):
    """Which nodes in the graph actually write files.

    A graph with none of these runs, reports success and saves nothing — the
    quietest way to waste a render. Composes with `run --download`: every node
    listed here is one whose files that download will carry.
    """
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        outs = wf.outputs(api, _object_info(ctx))
    except ComfyError as exc:
        die(str(exc))
    lines = [f"{len(api)} nodes, {len(outs)} output node(s)"]
    if not outs:
        lines.append("  WARNING: no output node — this graph will run and write nothing")
    for o in outs:
        lines.append(f"  output: node {o['node']} ({o['class_type']})")
    emit(ctx, {"nodes": len(api), "output_count": len(outs), "outputs": outs}, lines)


@workflow.command("set")
@click.argument("node_id")
@click.argument("name")
@click.argument("value")
@click.option("--raw", is_flag=True, default=False, help="Keep the value as a string.")
@json_option
@click.pass_context
def workflow_set(ctx, node_id, name, value, raw, json_):
    """Patch one input on the loaded graph. Auto-saves unless --dry-run."""
    _merge_json(ctx, json_)
    st = _state(ctx)
    api = st.get("workflow")
    if not api:
        die("no workflow loaded. Run: workflow convert <canvas.json>")
    val = value
    if not raw:
        try:
            val = _json.loads(value)  # numbers, booleans, and [id, slot] links
        except _json.JSONDecodeError:
            val = value
    try:
        wf.set_input(api, node_id, name, val)
    except wf.WorkflowError as exc:
        die(str(exc))
    saved = _autosave(ctx, st)
    emit(
        ctx,
        {"node": str(node_id), "input": name, "value": val, "session": saved},
        f"node {node_id}.{name} = {val!r}"
        + ("  (dry run — not saved)" if saved.get("dry_run") else ""),
    )


@workflow.command("validate")
@click.option("--path", "path", default=None, type=click.Path())
@json_option
@click.pass_context
def workflow_validate(ctx, path, json_):
    """Everything the server would reject, found before submitting."""
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        res = wf.validate(api, _object_info(ctx))
    except ComfyError as exc:
        die(str(exc))
    lines = [
        f"{res['nodes']} nodes: " + ("valid" if res["ok"] else f"{len(res['problems'])} problem(s)")
    ]
    for p in res["problems"][:15]:
        lines.append(f"  node {p['node']} {p.get('input', '')}: {p['problem']}")
    emit(ctx, res, lines)
    if not res["ok"]:
        sys.exit(1)


@workflow.command("unset")
@click.argument("node_id")
@click.argument("name")
@json_option
@click.pass_context
def workflow_unset(ctx, node_id, name, json_):
    """Remove one input override from the loaded graph. Auto-saves unless --dry-run.

    The inverse of `workflow set`: the node falls back to its schema default or
    its link, rather than to whatever wrong guess overwrote it.
    """
    _merge_json(ctx, json_)
    st = _state(ctx)
    api = st.get("workflow")
    if not api:
        die("no workflow loaded. Run: workflow convert <canvas.json>")
    try:
        wf.unset_input(api, node_id, name)
    except wf.WorkflowError as exc:
        die(str(exc))
    saved = _autosave(ctx, st)
    emit(
        ctx,
        {"node": str(node_id), "input": name, "session": saved},
        f"node {node_id}.{name} removed"
        + ("  (dry run — not saved)" if saved.get("dry_run") else ""),
    )


@workflow.command("export")
@click.option("-o", "--out", required=True, type=click.Path(), help="Write the API graph here.")
@json_option
@click.pass_context
def workflow_export(ctx, out, json_):
    """Write the CURRENT session graph (patches included) to a file.

    `workflow convert -o` writes the freshly converted canvas; this writes what
    the graph has BECOME — every `workflow set` applied — so a patched graph can
    be handed to someone else, or diffed against its source.
    """
    _merge_json(ctx, json_)
    api = _state(ctx).get("workflow")
    if not api:
        die("no workflow loaded. Run: workflow convert <canvas.json>")
    out = os.path.abspath(os.path.expanduser(out))
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as fh:
        _json.dump(api, fh, indent=2, sort_keys=True)
    emit(ctx, {"out": out, "nodes": len(api)}, f"wrote {len(api)} nodes to {out}")


@workflow.command("diff")
@click.argument("path_a", required=False, type=click.Path())
@click.argument("path_b", required=False, type=click.Path())
@json_option
@click.pass_context
def workflow_diff(ctx, path_a, path_b, json_):
    """What changed between two graphs: `diff OTHER.json` or `diff A.json B.json`.

    With one path, the file is the BASELINE and the loaded session graph is the
    current state — "what did I change since the render that worked". With two,
    A is the baseline and B the current.
    """
    _merge_json(ctx, json_)
    if not path_a and not path_b:
        die("give a file to compare against the session graph, or two files.")
    if path_b:
        before = _graph(ctx, path_a)
        after = _graph(ctx, path_b)
        before_label, after_label = path_a, path_b
    else:
        after = _state(ctx).get("workflow")
        if not after:
            die("no workflow loaded. Run: workflow convert <canvas.json>")
        before = _graph(ctx, path_a)
        before_label, after_label = path_a, "(session)"
    d = wf.diff_graphs(before, after)
    payload = {"baseline": before_label, **d}
    lines = [
        f"{before_label} -> {after_label}: "
        + (
            "identical"
            if d["same"]
            else f"{len(d['added'])} added, "
            f"{len(d['removed'])} removed, {len(d['changed'])} changed"
        )
    ]
    for nid in d["added"]:
        lines.append(f"  + node {nid}")
    for nid in d["removed"]:
        lines.append(f"  - node {nid}")
    for c in d["changed"]:
        for ch in c["changes"]:
            lines.append(f"  ~ node {c['node']} {ch['input']}: {ch['from']!r} -> {ch['to']!r}")
    emit(ctx, payload, lines)


@workflow.command("models")
@click.argument("path", required=False, type=click.Path())
@json_option
@click.pass_context
def workflow_models(ctx, path, json_):
    """Whether the model FILES this graph names are on this server.

    With PATH, check that file; without, the session's loaded graph.

    `workflow validate` checks the graph's SHAPE against /object_info and
    `workflow deps` checks the node TYPES; both pass a graph whose
    CheckpointLoaderSimple names a checkpoint that is not on disk, and that
    graph queues clean and dies seconds into execution. This is the third,
    server-side half: every widget input ending in `_name` — the way loaders
    spell a filename — is checked against the server's own /models listings,
    across ALL folders, so a pack that files its models somewhere unexpected
    still passes. Exits 1 when something is missing.
    """
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        oi = _object_info(ctx)
        res = wf.check_models(client(ctx), api, oi)
    except ComfyError as exc:
        die(str(exc))
    payload = {"source": path or "(session)", **res}
    lines = [
        f"{res['count']} model file(s) referenced across {res['folders_scanned']} folder(s): "
        + ("all installed" if res["ok"] else f"{res['missing_count']} MISSING")
    ]
    for r in res["refs"]:
        where = ", ".join(r["installed_in"]) or "NOT INSTALLED"
        lines.append(f"  node {r['node']} {r['input']}: {r['model']}  [{where}]")
    emit(ctx, payload, lines)
    if not res["ok"]:
        sys.exit(1)


@workflow.command("subgraphs")
@click.argument("path", type=click.Path())
@json_option
@click.pass_context
def workflow_subgraphs(ctx, path, json_):
    """The subgraph definitions a canvas carries, readable before conversion.

    A subgraph instance node's class_type is a bare UUID — nothing about it is
    inspectable without opening `definitions.subgraphs[]`. This names the body
    of each definition: inner nodes, the inputs and outputs it exposes, the
    widgets it promotes, which canvas nodes instantiate it, and whether
    `workflow convert` can expand it here.
    """
    _merge_json(ctx, json_)
    try:
        ui = wf.load(path)
        inv = wf.subgraph_inventory(ui)
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    payload = {"source": path, "count": len(inv), "subgraphs": inv}
    lines = [f"{len(inv)} subgraph definition(s) in {path}"]
    for s in inv:
        used = f", used by node(s) {', '.join(s['instances'])}" if s["instances"] else ""
        lines.append(f"  {s['name']}  ({s['id'][:8]}…){used}")
        lines.append(
            f"    nodes: {s['nodes']}  links: {s['links']}" + ("  (nested)" if s["nested"] else "")
        )
        if s["inputs"]:
            lines.append(
                "    inputs: " + ", ".join(f"{i['name']} ({i['type']})" for i in s["inputs"])
            )
        if s["outputs"]:
            lines.append(
                "    outputs: " + ", ".join(f"{o['name']} ({o['type']})" for o in s["outputs"])
            )
        if s["widgets"]:
            lines.append("    widgets: " + ", ".join(w["name"] for w in s["widgets"]))
        lines.append(
            "    expandable: yes" if s["expandable"] else f"    expandable: NO — {s['why_not']}"
        )
    emit(ctx, payload, lines)


@workflow.command("graph")
@click.option(
    "--path", "path", default=None, type=click.Path(), help="Inspect a file instead of the session."
)
@json_option
@click.pass_context
def workflow_graph(ctx, path, json_):
    """The wiring, as dependency layers: what feeds what, in execution order.

    `workflow find` names nodes and `workflow set` patches them, but nothing
    said how the nodes CONNECT. This renders the graph back: layer 0 is the
    sources (no wires in), each next layer consumes the layers above it —
    which is the order the server executes in — and every node is annotated
    with its wires (`model:6.0` means input `model` from node 6, slot 0),
    whether it is an OUTPUT node, and whether it is DEAD (feeds no output —
    `workflow orphans` explains). A cycle is an error: the server would refuse
    this graph, and now you know before queueing it.
    """
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        oi = _object_info(ctx)
        outs = wf.outputs(api, oi)
        layers = wf.topo_layers(api)
        dead = wf.dead_nodes(api, oi)
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    out_ids = {o["node"] for o in outs}
    orphan_ids = {o["node"] for o in dead["orphans"]}
    wires = wf.edge_map(api)
    layer_rows = []
    for i, ids in enumerate(layers):
        rows = []
        for nid in ids:
            entry = api[nid]
            wired = [f"{name}:{src}.{slot}" for name, src, slot in wires.get(nid, ())]
            rows.append(
                {
                    "node": nid,
                    "class_type": entry.get("class_type"),
                    "wires": wired,
                    "output": nid in out_ids,
                    "dead": nid in orphan_ids,
                }
            )
        layer_rows.append({"index": i, "nodes": rows})
    edges = [
        {"from": src, "slot": slot, "to": nid, "input": name}
        for nid in sorted(api, key=wf._node_sort_key)
        for name, src, slot in wires.get(nid, ())
    ]
    payload = {
        "nodes": len(api),
        "layer_count": len(layer_rows),
        "layers": layer_rows,
        "edges": edges,
        "output_count": len(outs),
        "output_nodes": dead["output_nodes"],
        "orphan_count": len(dead["orphans"]),
        "orphans": dead["orphans"],
    }
    lines = [
        f"{len(api)} nodes in {len(layer_rows)} layer(s), "
        f"{len(outs)} output node(s), {len(dead['orphans'])} dead node(s)"
    ]
    if not outs:
        lines.append("  WARNING: no output node — this graph will run and write nothing")
    for row in layer_rows:
        lines.append(f"  layer {row['index']}")
        for n in row["nodes"]:
            marks = ""
            if n["output"]:
                marks += "  [OUTPUT]"
            if n["dead"]:
                marks += "  [DEAD — feeds no output]"
            if n["wires"]:
                lines.append(
                    f"    {n['node']:>8s}  {n['class_type']}  ← {' '.join(n['wires'])}{marks}"
                )
            else:
                lines.append(f"    {n['node']:>8s}  {n['class_type']}{marks}")
    emit(ctx, payload, lines)


@workflow.command("orphans")
@click.option(
    "--path", "path", default=None, type=click.Path(), help="Inspect a file instead of the session."
)
@json_option
@click.pass_context
def workflow_orphans(ctx, path, json_):
    """Nodes that feed no output node — dead branches the server will still run.

    The fourth pre-flight check, next to `deps` (node TYPES), `validate` (graph
    SHAPE) and `models` (model FILES): this one is the graph's WEIGHT. A dead
    branch — the preview chain a final edit made redundant, the SaveImage muted
    in the canvas that convert still kept — executes anyway, and on a 24 GB card
    that is VRAM the live render then loses to a CUDA OOM. Reachability is
    walked back from the output nodes over the graph's own wires, so a node
    listed here provably cannot change any file `run` will download. It exits 0
    even with orphans — they are a finding, not a failure — but never lets a
    graph with no output node pose as fully live.
    """
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        dead = wf.dead_nodes(api, _object_info(ctx))
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    orphans = dead["orphans"]
    payload = {
        "nodes": len(api),
        "output_count": len(dead["output_nodes"]),
        "output_nodes": dead["output_nodes"],
        "orphan_count": len(orphans),
        "orphans": orphans,
        "live": dead["live"],
    }
    lines = [
        f"{len(api)} nodes, {len(dead['output_nodes'])} output node(s), "
        f"{len(orphans)} feeding no output"
    ]
    if not dead["output_nodes"]:
        lines.append("  WARNING: no output node — every node is unreachable from nothing")
        lines.append(
            "  add a SaveImage/VDSave/etc., then re-run: the analysis is meaningless without one"
        )
    for o in orphans:
        lines.append(f"  dead: node {o['node']} ({o['class_type']})")
    emit(ctx, payload, lines)


@workflow.command("prune")
@click.option(
    "--path", "path", default=None, type=click.Path(), help="Prune a file instead of the session."
)
@click.option("-o", "--out", default=None, type=click.Path(), help="Write the pruned graph here.")
@click.option(
    "--load/--no-load",
    "do_load",
    default=True,
    help="Replace the session graph with the pruned one.",
)
@json_option
@click.pass_context
def workflow_prune(ctx, path, out, do_load, json_):
    """Drop every node that feeds no output, and keep what renders.

    The action `workflow orphans` stops short of: orphans REPORTS the dead
    branches, this one removes them. The server runs the same live cone — a
    pruned graph cannot render anything the original would not — but without
    executing the redundant samplers and previews that were spending the VRAM
    the live render loses to a CUDA OOM. With no orphans the graph is passed
    through unchanged and `pruned` is False; with NO output node it refuses
    (pruning would delete every node). `-o` writes the pruned graph to a file;
    `--load` (the default) also replaces the session graph so `run` picks it
    up, `--no-load` leaves the session alone.
    """
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    try:
        result = wf.prune(api, _object_info(ctx))
    except (wf.WorkflowError, ComfyError) as exc:
        die(str(exc))
    pruned = result["graph"]
    out_path = None
    if out:
        out_path = os.path.abspath(os.path.expanduser(out))
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as fh:
            _json.dump(pruned, fh, indent=2, sort_keys=True)
    saved = None
    if do_load:
        st = _state(ctx)
        st["workflow"] = pruned
        if out_path:
            st["workflow_source"] = out_path
        saved = _autosave(ctx, st)
    payload = {
        "source": path or "session",
        "out": out_path,
        "nodes_before": result["nodes_before"],
        "nodes_after": result["nodes_after"],
        "removed_count": len(result["removed"]),
        "removed": result["removed"],
        "output_count": len(result["output_nodes"]),
        "pruned": result["pruned"],
        "session": saved,
    }
    lines = [
        (
            f"pruned {payload['removed_count']} of {result['nodes_before']} node(s) — "
            f"{result['nodes_after']} left, "
            f"{len(result['output_nodes'])} output node(s) kept"
        )
        if result["pruned"]
        else f"nothing to prune — all {result['nodes_before']} node(s) feed an output"
    ]
    for o in result["removed"][:8]:
        lines.append(f"  removed: node {o['node']} ({o['class_type']})")
    if out_path:
        lines.append(f"  wrote {out_path}")
    if not out_path and not do_load:
        lines.append("  NOTE: not saved — pass -o to write a file or --load to keep it")
    emit(ctx, payload, lines)


def _graph(ctx, path):
    """The graph to act on: an explicit file, else the session's."""
    if path:
        try:
            data = wf.load(path)
            if wf.detect_format(data) == "ui":
                api, _ = wf.to_api(data, _object_info(ctx), strict=False)
                return api
            return data
        except (wf.WorkflowError, ComfyError) as exc:
            die(str(exc))
    api = _state(ctx).get("workflow")
    if not api:
        die("no workflow loaded. Run: workflow convert <canvas.json>  (or pass --path)")
    return api


# ------------------------------------------------------------------------- run


@cli.command("run")
@click.option(
    "--path",
    "path",
    default=None,
    type=click.Path(),
    help="Run this file instead of the session graph.",
)
@click.option("--timeout", default=1800, show_default=True, type=int)
@click.option("--front", is_flag=True, default=False, help="Jump the queue.")
@click.option(
    "--extra-data",
    default=None,
    help="JSON object sent as the prompt's extra_data (e.g. a filename the "
    "server embeds in the PNG metadata).",
)
@click.option("--download", "dest", default=None, help="Download the outputs into this directory.")
@json_option
@click.pass_context
def run_cmd(ctx, path, timeout, front, dest, extra_data, json_):
    """Queue the graph, wait for it, and report what it produced."""
    _merge_json(ctx, json_)
    api = _graph(ctx, path)
    if extra_data is not None:
        try:
            extra_data = _json.loads(extra_data)
        except ValueError as exc:
            die(f"--extra-data must be a JSON object: {exc}")
        if not isinstance(extra_data, dict):
            die('--extra-data must be a JSON object, e.g. \'{"filename": "job1"}\'')
    c = client(ctx)
    try:
        res = run_core.submit_and_wait(c, api, timeout=timeout, front=front, extra_data=extra_data)
    except ComfyError as exc:
        die(str(exc))
    st = _state(ctx)
    st["last_prompt_id"] = res["prompt_id"]
    _autosave(ctx, st)
    if dest and res["outputs"]:
        res["download"] = run_core.fetch(c, res["outputs"], dest)
    lines = [
        f"prompt {res['prompt_id']} finished in {res['elapsed_s']}s — "
        f"{res['output_count']} output file(s)"
    ]
    for f in res["outputs"][:10]:
        lines.append(f"  [{f['bucket']}] {f['filename']}")
    if res["output_count"] == 0:
        lines.append("  WARNING: nothing was produced — does the graph have an output node?")
    if res.get("download"):
        lines.append(
            f"  downloaded {res['download']['downloaded']} file(s) to {res['download']['dir']}"
        )
    emit(ctx, res, lines)


@cli.command("windows")
@click.argument("paths", nargs=-1, required=True, type=click.Path())
@click.option("--timeout", default=1800, show_default=True, type=int)
@click.option("--keep-vram", is_flag=True, default=False, help="Do NOT free VRAM between windows.")
@click.option(
    "--download", "dest", default=None, help="Download every produced file into this directory."
)
@json_option
@click.pass_context
def windows_cmd(ctx, paths, timeout, keep_vram, dest, json_):
    """Run several graphs as ONE windowed render, freeing VRAM between them.

    The loop every long film on this estate is made with. A window that fails
    does not abort the rest — losing window 7 of 12 should still hand back the
    other eleven. Each PATH is a workflow file (canvas or API format).
    """
    _merge_json(ctx, json_)
    graphs = [_graph(ctx, p) for p in paths]
    c = client(ctx)
    try:
        res = run_core.run_windows(c, graphs, timeout=timeout, free_between=not keep_vram)
    except ComfyError as exc:
        die(str(exc))
    if dest and res["outputs"]:
        res["download"] = run_core.fetch(c, res["outputs"], dest)
    lines = [f"{res['succeeded']}/{res['windows']} window(s) finished"]
    for r in res["results"]:
        if r.get("ok"):
            lines.append(f"  window {r['window']}: {r['output_count']} file(s)")
        else:
            lines.append(f"  window {r['window']}: FAILED — {r['error']}")
    if res.get("download"):
        lines.append(
            f"  downloaded {res['download']['downloaded']} file(s) to {res['download']['dir']}"
        )
    emit(ctx, res, lines)
    if res["failed"]:
        sys.exit(1)


@cli.command("sweep")
@click.option(
    "--path",
    "path",
    default=None,
    type=click.Path(),
    help="Sweep this file instead of the session graph.",
)
@click.option(
    "--param",
    "params",
    multiple=True,
    metavar="NODE.INPUT=V1,V2,…",
    help="An input to vary; one render per value. Repeatable — without --cross "
    "the value lists are ZIPPED (all must be the same length), with --cross "
    "they take the cartesian product.",
)
@click.option(
    "--cross",
    is_flag=True,
    default=False,
    help="Take the cartesian product of the --param values instead of zipping them.",
)
@click.option(
    "--plan",
    "plan_path",
    default=None,
    type=click.Path(exists=True),
    help='A JSON file of explicit variants: [{"label": "c", "set": {"3": {"seed": 1}}}, …].',
)
@click.option("--timeout", default=1800, show_default=True, type=int)
@click.option("--keep-vram", is_flag=True, default=False, help="Do NOT free VRAM between variants.")
@click.option(
    "--download", "dest", default=None, help="Download every produced file into this directory."
)
@json_option
@click.pass_context
def sweep_cmd(ctx, path, params, cross, plan_path, timeout, keep_vram, dest, json_):
    """Run ONE graph many times, varying named inputs.

    The parameter sweep that until now meant a shell loop of
    `workflow set` + `run`, mutating the session graph and leaving the last
    override baked in. Each variant is patched onto a copy; the loaded graph is
    untouched. A value is parsed as JSON (numbers, booleans), else kept as a
    string; for values containing a comma, or arbitrary combinations, use
    --plan.

      cli-anything-comfyui sweep --param 3.seed=1,2,3 --download ./out
      cli-anything-comfyui sweep --cross --param 3.seed=1,2 --param 3.cfg=5,9
    """
    _merge_json(ctx, json_)
    variants = _build_variants(params, cross, plan_path)
    api = _graph(ctx, path)
    c = client(ctx)
    try:
        res = run_core.run_sweep(c, api, variants, timeout=timeout, free_between=not keep_vram)
    except ComfyError as exc:
        die(str(exc))
    ok = [r for r in res["results"] if r.get("ok")]
    if ok:
        st = _state(ctx)
        st["last_prompt_id"] = ok[-1]["prompt_id"]
        _autosave(ctx, st)
    if dest and res["outputs"]:
        res["download"] = run_core.fetch(c, res["outputs"], dest)
    lines = [f"{res['succeeded']}/{res['variants']} variant(s) finished"]
    for r in res["results"]:
        if r.get("ok"):
            lines.append(f"  {r['label']}: {r['output_count']} file(s)")
        else:
            lines.append(f"  {r['label']}: FAILED — {r['error']}")
    if res.get("download"):
        lines.append(
            f"  downloaded {res['download']['downloaded']} file(s) to {res['download']['dir']}"
        )
    emit(ctx, res, lines)
    if res["failed"]:
        sys.exit(1)


def _coerce(text):
    """A sweep value is JSON when it parses, else a string — same rule as `workflow set`."""
    try:
        return _json.loads(text)
    except ValueError:
        return text


def _strict_json(text):
    """`--raw` values MUST parse as JSON — `"42"` is the string, `42` is not."""
    try:
        return _json.loads(text)
    except ValueError as exc:
        die(f"--raw value is not JSON ({text[:40]!r}): {exc}")


def _build_variants(params, cross, plan_path):
    """Turn --param / --plan / --cross into the list run_sweep consumes."""
    if plan_path and params:
        die("give --plan OR --param, not both")
    if not plan_path and not params:
        die("nothing to vary. Pass --param NODE.INPUT=v1,v2 or --plan variants.json")
    if plan_path:
        try:
            with open(plan_path, encoding="utf-8") as fh:
                plan = _json.load(fh)
        except ValueError as exc:
            die(f"--plan is not valid JSON: {exc}")
        if not isinstance(plan, list) or not plan:
            die("--plan must be a non-empty JSON array of variants")
        for i, v in enumerate(plan):
            if not isinstance(v, dict) or not isinstance(v.get("set"), dict) or not v["set"]:
                die(f"--plan variant {i} must be an object with a non-empty 'set' object")
        return plan
    specs = []
    for p in params:
        if "=" not in p:
            die(f"--param must be NODE.INPUT=VALUES — got {p!r}")
        target, values = p.split("=", 1)
        if "." not in target:
            die(f"--param target must be NODE.INPUT — got {target!r}")
        node_id, name = target.split(".", 1)
        vals = [v.strip() for v in values.split(",")]
        if not vals or any(v == "" for v in vals):
            die(f"--param {target} has an empty value in {values!r}")
        specs.append((node_id, name, vals))
    if cross:
        combos = itertools.product(*[s[2] for s in specs])
    else:
        lengths = {len(s[2]) for s in specs}
        if len(lengths) > 1:
            die(
                "--param value lists must be the same length to zip them (got "
                + ", ".join(str(len(s[2])) for s in specs)
                + ") — or pass --cross"
            )
        combos = zip(*[s[2] for s in specs], strict=True)
    variants = []
    for combo in combos:
        set_: dict = {}
        labels = []
        for (node_id, name, _), value in zip(specs, combo, strict=True):
            set_.setdefault(node_id, {})[name] = _coerce(value)
            labels.append(f"{node_id}.{name}={value}")
        variants.append({"label": " ".join(labels), "set": set_})
    return variants


# ----------------------------------------------------------------- queue/history


@cli.group()
def queue():
    """The execution queue."""


@queue.command("list")
@json_option
@click.pass_context
def queue_list(ctx, json_):
    """What is running and what is waiting."""
    _merge_json(ctx, json_)
    try:
        q = client(ctx).queue()
    except ComfyError as exc:
        die(str(exc))
    running = [{"prompt_id": r[1]} for r in (q.get("queue_running") or []) if len(r) > 1]
    pending = [
        {"prompt_id": r[1], "position": i + 1}
        for i, r in enumerate(q.get("queue_pending") or [])
        if len(r) > 1
    ]
    emit(
        ctx,
        {
            "running": running,
            "pending": pending,
            "running_count": len(running),
            "pending_count": len(pending),
        },
        [f"{len(running)} running, {len(pending)} pending"]
        + [f"  running  {r['prompt_id']}" for r in running]
        + [f"  #{p['position']:<3d}     {p['prompt_id']}" for p in pending[:10]],
    )


@queue.command("cancel")
@click.argument("prompt_id")
@json_option
@click.pass_context
def queue_cancel(ctx, prompt_id, json_):
    """Remove one queued prompt."""
    _merge_json(ctx, json_)
    try:
        emit(ctx, client(ctx).cancel(prompt_id), f"cancelled {prompt_id}")
    except ComfyError as exc:
        die(str(exc))


@queue.command("wait")
@click.argument("prompt_id")
@click.option("--timeout", default=1800, show_default=True, type=int)
@click.option("--poll", default=1.0, show_default=True, type=float, help="Seconds between polls.")
@click.option("--download", "dest", default=None, help="Download the outputs into this directory.")
@json_option
@click.pass_context
def queue_wait(ctx, prompt_id, timeout, poll, dest, json_):
    """Wait for an ALREADY-QUEUED prompt and report its outputs.

    For prompts queued from the canvas, another agent or an earlier shell —
    anything `run` did not submit itself. Reads every output bucket, not just
    images. `queue list` names the ids.
    """
    _merge_json(ctx, json_)
    c = client(ctx)
    try:
        payload = run_core.wait_and_collect(c, prompt_id, timeout=timeout, poll=poll)
    except ComfyError as exc:
        die(str(exc))
    if dest and payload["outputs"]:
        payload["download"] = run_core.fetch(c, payload["outputs"], dest)
    lines = [f"prompt {prompt_id}: {payload['status'] or 'finished'}"] + [
        f"  [{f['bucket']}] {f['filename']}" for f in payload["outputs"][:20]
    ]
    if payload.get("download"):
        lines.append(
            f"  downloaded {payload['download']['downloaded']} to {payload['download']['dir']}"
        )
    emit(ctx, payload, lines)


@queue.command("clear")
@json_option
@click.pass_context
def queue_clear(ctx, json_):
    """Drop everything pending."""
    _merge_json(ctx, json_)
    try:
        emit(ctx, client(ctx).clear_queue(), "queue cleared")
    except ComfyError as exc:
        die(str(exc))


@cli.group()
def history():
    """Finished prompts and the files they produced."""


@history.command("list")
@click.option("--limit", default=10, show_default=True, type=int)
@json_option
@click.pass_context
def history_list(ctx, limit, json_):
    """Recent prompts, newest last, with their output counts."""
    _merge_json(ctx, json_)
    try:
        h = client(ctx).history(max_items=limit)
    except ComfyError as exc:
        die(str(exc))
    rows = [
        {
            "prompt_id": pid,
            "outputs": len(outputs_of(entry)),
            "status": ((entry.get("status") or {}).get("status_str") or ""),
        }
        for pid, entry in (h or {}).items()
    ]
    emit(
        ctx,
        {"count": len(rows), "prompts": rows},
        [f"{len(rows)} prompt(s)"]
        + [f"  {r['prompt_id']}  {r['outputs']:>3d} file(s)  {r['status']}" for r in rows],
    )


@history.command("show")
@click.argument("prompt_id", required=False)
@click.option(
    "--graph",
    "graph_out",
    default=None,
    type=click.Path(),
    help="Write the exact graph that ran here (API format — re-runnable, diffable).",
)
@json_option
@click.pass_context
def history_show(ctx, prompt_id, graph_out, json_):
    """One entry in full: status, the server's execution messages, outputs.

    `history list` gives counts and `history outputs` gives files; neither says
    WHY a render failed. That detail lives in the entry's status messages — the
    execution_error rows with the node id and exception the canvas GUI would
    have popped up. Exits 1 when the entry reports an error, so a
    `history show && …` chain stops at the failure.
    """
    _merge_json(ctx, json_)
    pid = prompt_id or _state(ctx).get("last_prompt_id")
    if not pid:
        die("no prompt id given and none in the session. Try: history list")
    try:
        entry = (client(ctx).history(pid) or {}).get(pid)
    except ComfyError as exc:
        die(str(exc))
    if not entry:
        die(f"no history for prompt {pid} — it may still be queued (queue list)")
    status = entry.get("status") or {}
    messages = []
    for m in status.get("messages") or []:
        if not isinstance(m, (list, tuple)) or not m:
            continue  # a row that is not an [event, data] pair — skip, don't crash
        data = m[1] if len(m) > 1 else None
        row = {"event": m[0]}
        if isinstance(data, dict):
            row.update(data)
        elif data is not None:
            row["detail"] = data
        messages.append(row)
    ran = graph_of(entry)  # positional row: the graph is index 2
    files = outputs_of(entry)
    payload = {
        "prompt_id": pid,
        "status": status.get("status_str") or "",
        "completed": bool(status.get("completed", True)),
        "messages": messages,
        "graph_nodes": len(ran) if isinstance(ran, dict) else None,
        "output_count": len(files),
        "outputs": files,
    }
    lines = [f"prompt {pid}: {payload['status'] or 'no status recorded'}"]
    for m in messages[:10]:
        if m["event"] == "execution_error":
            lines.append(
                f"  error on node {m.get('node_id')} ({m.get('node_type')}): "
                f"{m.get('exception_type')}: {m.get('exception_message')}"
            )
        else:
            lines.append(f"  {m['event']}")
    if len(messages) > 10:
        lines.append(f"  … and {len(messages) - 10} more message(s)")
    for f in files[:10]:
        lines.append(f"  [{f['bucket']}] {f['filename']}")
    if graph_out:
        if not isinstance(ran, dict):
            die("this history entry carries no graph to write")
        out = os.path.abspath(os.path.expanduser(graph_out))
        os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            _json.dump(ran, fh, indent=2, sort_keys=True)
        payload["graph"] = out
        lines.append(f"  wrote the graph that ran to {out}")
    emit(ctx, payload, lines)
    if (status.get("status_str") or "").strip().lower() == "error":
        sys.exit(1)


@history.command("clear")
@click.option(
    "--id", "prompt_id", default=None, help="Delete just this prompt's entry instead of all."
)
@json_option
@click.pass_context
def history_clear(ctx, prompt_id, json_):
    """Prune finished prompts from history. Wipes all, or one entry with --id.

    History grows without bound on a busy server, and every `queue wait` poll
    and `history list` reads all of it. The canvas has a Clear-history button;
    this is its API counterpart. The outputs themselves stay on disk — only the
    record goes.
    """
    _merge_json(ctx, json_)
    try:
        client(ctx).history_delete([prompt_id] if prompt_id else None)
    except ComfyError as exc:
        die(str(exc))
    if prompt_id:
        emit(ctx, {"deleted": [prompt_id]}, f"deleted history for {prompt_id}")
    else:
        emit(ctx, {"cleared": True}, "history cleared")


@history.command("outputs")
@click.argument("prompt_id", required=False)
@click.option("--download", "dest", default=None, help="Download them into this directory.")
@json_option
@click.pass_context
def history_outputs(ctx, prompt_id, dest, json_):
    """What one prompt produced. Defaults to the session's last prompt."""
    _merge_json(ctx, json_)
    pid = prompt_id or _state(ctx).get("last_prompt_id")
    if not pid:
        die("no prompt id given and none in the session. Try: history list")
    c = client(ctx)
    try:
        entry = (c.history(pid) or {}).get(pid)
    except ComfyError as exc:
        die(str(exc))
    if not entry:
        die(f"no history for prompt {pid} — it may still be queued (queue list)")
    files = outputs_of(entry)
    payload = {"prompt_id": pid, "output_count": len(files), "outputs": files}
    if dest and files:
        payload["download"] = run_core.fetch(c, files, dest)
    lines = [f"prompt {pid}: {len(files)} file(s)"] + [
        f"  [{f['bucket']}] {f['filename']}" for f in files[:20]
    ]
    if payload.get("download"):
        lines.append(
            f"  downloaded {payload['download']['downloaded']} to {payload['download']['dir']}"
        )
    emit(ctx, payload, lines)


# ---------------------------------------------------------------------- assets


@cli.group()
def assets():
    """Files in and out of the server."""


@assets.command("upload")
@click.argument("path", type=click.Path(exists=True))
@click.option("--subfolder", default="", help="Subfolder inside the input directory.")
@click.option(
    "--kind",
    default="input",
    type=click.Choice(["input", "temp", "output"]),
    show_default=True,
    help="Which server directory the file lands in.",
)
@click.option(
    "--no-overwrite",
    is_flag=True,
    default=False,
    help="Refuse if the name already exists (the server answers HTTP 409).",
)
@json_option
@click.pass_context
def assets_upload(ctx, path, subfolder, kind, no_overwrite, json_):
    """Put a local file in the server's input directory.

    Uploads default to `--kind input` and overwriting — re-uploading a tweaked
    file under the same name is the everyday case. `--no-overwrite` makes the
    server reject a collision instead of silently replacing a file a graph may
    already reference.
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).upload_image(
            path, subfolder=subfolder, kind=kind, overwrite=not no_overwrite
        )
    except ComfyError as exc:
        die(str(exc))
    emit(
        ctx,
        res,
        f"uploaded as {res.get('name')}"
        + (f" in {res.get('subfolder')}" if res.get("subfolder") else ""),
    )


@assets.command("mask")
@click.argument("path", type=click.Path(exists=True))
@click.argument("original_ref")
@click.option("--kind", default="temp", type=click.Choice(["temp", "output"]), show_default=True)
@json_option
@click.pass_context
def assets_mask(ctx, path, original_ref, kind, json_):
    """Upload an inpainting MASK for an image already on the server.

    ORIGINAL_REF is the filename the mask lines up with, exactly as the
    LoadImage node names it. Without it the server files the mask as a loose
    picture and the inpaint graph masks nothing.
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).upload_mask(path, original_ref, kind=kind)
    except ComfyError as exc:
        die(str(exc))
    emit(
        ctx,
        res,
        f"mask uploaded for {original_ref}" + (f" as {res.get('name')}" if res.get("name") else ""),
    )


@assets.command("download")
@click.argument("filename")
@click.argument("dest", type=click.Path())
@click.option("--subfolder", default="")
@click.option("--type", "kind", default="output", type=click.Choice(["output", "input", "temp"]))
@json_option
@click.pass_context
def assets_download(ctx, filename, dest, subfolder, kind, json_):
    """Fetch one produced file."""
    _merge_json(ctx, json_)
    try:
        res = client(ctx).download(filename, dest, subfolder, kind)
    except ComfyError as exc:
        die(str(exc))
    emit(ctx, res, f"wrote {res['path']} ({res['bytes']:,} bytes)")


# ------------------------------------------------------------------- user data


@cli.group()
def userdata():
    """Files the server keeps for a user — the saved-workflow tree.

    The UI's `Save` button writes here (user/default/workflows/*.json). The
    API-format graph you converted and ran can be pushed back into that tree,
    so it opens in the canvas like any other saved workflow.
    """


@userdata.command("list")
@click.argument("directory", default="user")
@click.option("--no-recurse", is_flag=True, help="Do not descend into subfolders.")
@click.option("--full-info", is_flag=True, help="Size and modified time per file.")
@json_option
@click.pass_context
def userdata_list_cmd(ctx, directory, no_recurse, full_info, json_):
    """List files in the server's user data tree."""
    _merge_json(ctx, json_)
    try:
        items = client(ctx).userdata_list(directory, recurse=not no_recurse, full_info=full_info)
    except ComfyError as exc:
        die(str(exc))
    items = items if isinstance(items, list) else list(items)
    emit(
        ctx,
        {"dir": directory, "count": len(items), "items": items},
        [f"{len(items)} file(s) under {directory}"] + [f"  {i}" for i in items],
    )


@userdata.command("get")
@click.argument("path")
@click.option("--out", type=click.Path(), help="Write the raw bytes here instead of stdout.")
@json_option
@click.pass_context
def userdata_get_cmd(ctx, path, out, json_):
    """Fetch one file from the server's user data tree."""
    _merge_json(ctx, json_)
    try:
        blob = client(ctx).userdata_get(path)
    except ComfyError as exc:
        die(str(exc))
    if out:
        out = os.path.abspath(os.path.expanduser(out))
        with open(out, "wb") as fh:
            fh.write(blob)
        emit(
            ctx,
            {"path": path, "out": out, "bytes": len(blob)},
            f"wrote {out} ({len(blob):,} bytes)",
        )
        return
    emit(ctx, {"path": path, "bytes": len(blob)}, blob.decode("utf-8", "replace"))


@userdata.command("put")
@click.argument("path")
@click.argument("file", type=click.Path(exists=True), required=False)
@click.option("--text", default=None, help="Save this text as the file's contents instead.")
@click.option("--no-overwrite", is_flag=True, help="Refuse if the file already exists.")
@json_option
@click.pass_context
def userdata_put_cmd(ctx, path, file, text, no_overwrite, json_):
    """Save a local file (or --text) into the server's user data tree.

    Example: push a converted graph back into the server's workflow library,
    so it opens in the canvas:

      cli-anything-comfyui userdata put user/default/workflows/rerun.json rerun.json
    """
    _merge_json(ctx, json_)
    if (file is None) == (text is None):
        die("give exactly one of FILE or --text")
    if file:
        file = os.path.abspath(os.path.expanduser(file))
        with open(file, "rb") as fh:
            data = fh.read()
    else:
        data = text.encode()
    try:
        res = client(ctx).userdata_put(path, data, overwrite=not no_overwrite)
    except ComfyError as exc:
        die(str(exc))
    emit(
        ctx,
        res or {"path": path},
        f"saved {path} ({len(data):,} bytes)" + ("" if not no_overwrite else " (no overwrite)"),
    )


@userdata.command("delete")
@click.argument("path")
@json_option
@click.pass_context
def userdata_delete_cmd(ctx, path, json_):
    """Delete one file from the server's user data tree."""
    _merge_json(ctx, json_)
    try:
        client(ctx).userdata_delete(path)
    except ComfyError as exc:
        die(str(exc))
    emit(ctx, {"deleted": path}, f"deleted {path}")


@userdata.command("move")
@click.argument("path")
@click.argument("to")
@click.option("--no-overwrite", is_flag=True, help="Refuse if TO already exists (HTTP 409).")
@json_option
@click.pass_context
def userdata_move_cmd(ctx, path, to, no_overwrite, json_):
    """Move or rename one file in the server's user data tree.

    Server-side (POST /userdata/{path}/move/{to}), so it is atomic even for a
    file the canvas currently has open.

    Example: file a renamed canvas in the server's workflow library:

      cli-anything-comfyui userdata move user/default/workflows/r.json \\
          user/default/workflows/rerun.json
    """
    _merge_json(ctx, json_)
    try:
        res = client(ctx).userdata_move(path, to, overwrite=not no_overwrite)
    except ComfyError as exc:
        die(str(exc))
    emit(ctx, res or {"moved": path, "to": to}, f"moved {path} -> {to}")


@userdata.command("copy")
@click.argument("path")
@click.argument("to")
@click.option("--no-overwrite", is_flag=True, help="Refuse if TO already exists (HTTP 409).")
@json_option
@click.pass_context
def userdata_copy_cmd(ctx, path, to, no_overwrite, json_):
    """Copy one file within the server's user data tree.

    The API has no copy route, so this composes the two it has: the bytes are
    fetched with GET and written with POST — the same thing the canvas does.

    Example: branch a saved canvas without touching the original:

      cli-anything-comfyui userdata copy user/default/workflows/r.json \\
          user/default/workflows/r-v2.json
    """
    _merge_json(ctx, json_)
    c = client(ctx)
    try:
        blob = c.userdata_get(path)
    except ComfyError as exc:
        die(str(exc))
    try:
        c.userdata_put(to, blob, overwrite=not no_overwrite)
    except ComfyError as exc:
        die(str(exc))
    emit(ctx, {"copied": path, "to": to, "bytes": len(blob)}, f"copied {path} -> {to}")


# ---------------------------------------------------------------------- review


@cli.group()
def review():
    """Contact sheets and frame sampling of what the server produced."""


@review.command("contact")
@click.argument("prompt_id", required=False)
@click.option(
    "--from",
    "from_dir",
    type=click.Path(file_okay=False),
    default=None,
    help="Build the sheet from the image files in this local directory instead "
    "of a history entry — usually a `run --download` target.",
)
@click.option(
    "--download",
    "dest",
    default=None,
    help="Keep the fetched originals in this directory (default: a scratch "
    "directory the payload names).",
)
@click.option("--cols", default=4, show_default=True, type=int, help="Tiles per row.")
@click.option("--thumb", default=256, show_default=True, type=int, help="Tile edge, pixels.")
@click.option("-o", "--out", default=None, help="Write the sheet here.")
@json_option
@click.pass_context
def review_contact(ctx, prompt_id, from_dir, dest, cols, thumb, out, json_):
    """One thumbnail grid of the images a render produced.

    Judging a sweep's twelve variants used to mean opening twelve files. The
    sheet is named after where it came from: `contact-<prompt_id>.png` from a
    history entry, `contact-sheet.png` from --from.

    Sources: PROMPT_ID (default: the session's last prompt) — its image
    outputs are fetched from every bucket — or --from DIR over files already
    on disk. Video and audio outputs are not fetched; a sheet is images.
    """
    _merge_json(ctx, json_)
    if from_dir:
        origin = from_dir
        try:
            paths = review_core.images_in_dir(from_dir)
        except ComfyError as exc:
            die(str(exc))
        payload = {"origin": origin, "image_count": len(paths), "images": paths}
    else:
        pid = prompt_id or _state(ctx).get("last_prompt_id")
        if not pid:
            die("give a prompt id (history list) or --from DIR")
        try:
            entry = (client(ctx).history(pid) or {}).get(pid)
        except ComfyError as exc:
            die(str(exc))
        if not entry:
            die(f"no history for prompt {pid} — it may still be queued (queue list)")
        files = outputs_of(entry)
        dest = dest or tempfile.mkdtemp(prefix="comfy-review-")
        try:
            fetched = review_core.fetch_images(client(ctx), files, dest)
        except ComfyError as exc:
            die(str(exc))
        paths = [g["path"] for g in fetched["files"] if g.get("ok")]
        origin = pid
        payload = {
            "origin": pid,
            "output_count": len(files),
            "image_count": len(paths),
            "scratch": fetched["dir"],
            "downloaded": fetched["downloaded"],
        }
    out = out or f"contact-{re.sub(r'[^A-Za-z0-9._-]+', '_', str(origin))}.png"
    try:
        res = review_core.make_sheet(paths, out, cols=cols, thumb=thumb)
    except ComfyError as exc:
        die(str(exc))
    payload = {**payload, **res}
    lines = [
        f"{res['tiles']} image(s) from {origin} -> {res['out']} "
        f"({res['width']}x{res['height']}, {res['bytes']:,} bytes)"
    ]
    if payload.get("downloaded") is not None:
        lines.append(f"  fetched {payload['downloaded']} image(s) to {payload['scratch']}")
    for f in res["failed"][:10]:
        lines.append(f"  unreadable: {f['path']}")
    emit(ctx, payload, lines)


@review.command("frames")
@click.argument("video", type=click.Path())
@click.option(
    "--count", default=8, show_default=True, type=int, help="Evenly spaced frames to sample."
)
@click.option("--cols", default=4, show_default=True, type=int, help="Tiles per row.")
@click.option("--thumb", default=256, show_default=True, type=int, help="Tile edge, pixels.")
@click.option("-o", "--out", default=None, help="Write the sheet here (default frames-<name>.png).")
@json_option
@click.pass_context
def review_frames(ctx, video, count, cols, thumb, out, json_):
    """Sample frames from a produced video into ONE contact sheet.

    VIDEO is a local file — usually a `run --download` output. Extraction
    shells out to ffmpeg/ffprobe (both on PATH) at evenly spaced timestamps;
    the frames are then composed by the same composer `review contact` uses.
    A frame that fails to extract is reported and the rest kept.
    """
    _merge_json(ctx, json_)
    try:
        sampled = review_core.sample_frames(video, count=count)
        out = out or "frames-" + os.path.splitext(os.path.basename(video))[0] + ".png"
        res = review_core.make_sheet(sampled["frames"], out, cols=cols, thumb=thumb)
    except ComfyError as exc:
        die(str(exc))
    payload = {
        "video": sampled["video"],
        "duration_s": sampled["duration_s"],
        "count": sampled["count"],
        "frames_dir": sampled["dir"],
        "frame_failures": sampled["failed"],
        **res,
    }
    lines = [
        f"{res['tiles']} frame(s) of {sampled['video']} "
        f"({sampled['duration_s']:.2f}s) -> {res['out']} ({res['bytes']:,} bytes)"
    ]
    for f in sampled["failed"][:10]:
        lines.append(f"  frame at {f['at_s']}s: {f['error']}")
    emit(ctx, payload, lines)


# ---------------------------------------------------------------------- models


@cli.command("models")
@click.argument("folder", required=False)
@click.option("--limit", default=30, show_default=True, type=int)
@json_option
@click.pass_context
def models_cmd(ctx, folder, limit, json_):
    """Model folders, or what is installed in one."""
    _merge_json(ctx, json_)
    try:
        data = client(ctx).models(folder)
    except ComfyError as exc:
        die(str(exc))
    items = data if isinstance(data, list) else list(data)
    emit(
        ctx,
        {"folder": folder, "count": len(items), "items": items[:limit]},
        [f"{len(items)} item(s)" + (f" in {folder}" if folder else " (folders)")]
        + [f"  {i}" for i in items[:limit]],
    )


# ----------------------------------------------------------------------- traps


@cli.command("traps")
@click.option("--id", "trap_id", default=None, help="Show one trap in full.")
@json_option
@click.pass_context
def traps_cmd(ctx, trap_id, json_):
    """The recorded ways ComfyUI work goes wrong on this estate.

    Every entry is something that actually happened, not general advice.
    """
    _merge_json(ctx, json_)
    with open(os.path.join(_DATA, "traps.json"), encoding="utf-8") as fh:
        traps = _json.load(fh)
    if trap_id:
        hit = [t for t in traps if t["id"] == trap_id]
        if not hit:
            die(f"no trap {trap_id!r}. Known: {', '.join(t['id'] for t in traps)}")
        t = hit[0]
        emit(
            ctx,
            t,
            [
                f"{t['id']}  [{t['severity']}]",
                f"  what: {t['what']}",
                f"  why:  {t['why']}",
                f"  fix:  {t['fix']}",
            ],
        )
        return
    emit(
        ctx,
        {"count": len(traps), "traps": traps},
        [f"{len(traps)} recorded traps"]
        + [f"  {t['id']:28s} [{t['severity']:7s}] {t['what'][:70]}" for t in traps],
    )


# ---------------------------------------------------------------------- session


@cli.command("status")
@json_option
@click.pass_context
def status_cmd(ctx, json_):
    """Session state: server, loaded workflow, last prompt."""
    _merge_json(ctx, json_)
    st = _state(ctx)
    s = session_core.summary(st)
    c = client(ctx)
    s["url"] = s["url"] or c.url
    s["server_up"] = c.is_up()
    emit(
        ctx,
        s,
        [
            f"server:   {s['url']}  ({'up' if s['server_up'] else 'DOWN'})",
            f"workflow: {s['workflow_source'] or '(none)'}  [{s['nodes']} nodes]",
            f"last run: {s['last_prompt_id'] or '(none)'}",
            f"session:  {s['path']}",
        ],
    )


# ------------------------------------------------------------------------- repl


@cli.command("repl")
@click.pass_context
def repl(ctx):
    """Interactive shell (the default when no subcommand is given)."""
    from cli_anything.comfyui.utils.repl_skin import ReplSkin

    skin = ReplSkin("comfyui", version=__version__)
    skin.print_banner()
    pt = skin.create_prompt_session()
    commands = {
        "status": "session + server state",
        "server": "status / features / embeddings / free / interrupt / logs",
        "nodes": "list / search / schema",
        "workflow": "convert / deps / models / info / find / set / unset / validate / export / diff / subgraphs / graph / orphans / prune",
        "run": "queue the loaded graph and wait",
        "sweep": "run ONE graph many times, varying named inputs",
        "windows": "run several graphs, freeing VRAM between them",
        "queue": "list / cancel / clear",
        "history": "list / outputs / clear",
        "assets": "upload / mask / download",
        "userdata": "list / get / put / move / copy / delete",
        "models": "installed models",
        "review": "contact / frames — sheets of produced images and video frame samples",
        "traps": "recorded failure modes",
        "help": "this list",
        "exit": "leave",
    }
    while True:
        try:
            line = skin.get_input(
                pt,
                project_name=os.path.basename(_state(ctx).get("workflow_source") or "no-workflow"),
                modified=False,
            )
        except (EOFError, KeyboardInterrupt):
            break
        line = (line or "").strip()
        if not line:
            continue
        if line in ("exit", "quit"):
            break
        if line == "help":
            skin.help(commands)
            continue
        try:
            cli.main(
                args=line.split(),
                prog_name="cli-anything-comfyui",
                standalone_mode=False,
                obj=dict(ctx.obj),
            )
        except SystemExit:
            pass
        except Exception as exc:  # noqa: BLE001 — REPL must survive
            skin.error(str(exc))
    skin.print_goodbye()


def main():
    cli(obj={})


if __name__ == "__main__":
    main()
