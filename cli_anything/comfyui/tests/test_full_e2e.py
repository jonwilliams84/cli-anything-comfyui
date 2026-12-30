"""E2E — against a REAL ComfyUI. No graceful degradation.

Per HARNESS.md the software is a hard dependency. If ComfyUI is not reachable
these tests FAIL; they do not skip. A harness whose tests go green with no
backend is a harness that proves nothing.

Written against ComfyUI Desktop 0.34.5 on Windows, RTX 3090, reached from WSL at
127.0.0.1:8188. Override with COMFYUI_URL.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys

import pytest

from cli_anything.comfyui import __version__ as CLI_VERSION
from cli_anything.comfyui.core import run as run_core
from cli_anything.comfyui.core import workflow as wf
from cli_anything.comfyui.utils.comfyui_backend import ComfyError, ComfyUI, outputs_of

#: Jon's saved canvases, archived during the 2026-09-05 WSL->Windows migration.
CORPUS = "/mnt/e/ai-video-archive/workbench/workflows/comfyui-saved"


def _resolve_cli(name):
    """Resolve the installed CLI; fall back to `python -m` for development."""
    force = os.environ.get("CLI_ANYTHING_FORCE_INSTALLED", "").strip() == "1"
    path = shutil.which(name)
    if path:
        print(f"[_resolve_cli] Using installed command: {path}")
        return [path]
    if force:
        raise RuntimeError(f"{name} not found in PATH. Install with: pip install -e .")
    module = "cli_anything.comfyui.comfyui_cli"
    print(f"[_resolve_cli] Falling back to: {sys.executable} -m {module}")
    return [sys.executable, "-m", module]


@pytest.fixture(scope="session")
def client():
    c = ComfyUI()
    if not c.is_up():
        pytest.fail(
            f"No ComfyUI at {c.url}. These tests drive the REAL software and do not "
            f"skip — start ComfyUI (Desktop, or python main.py --listen 0.0.0.0) or "
            f"set COMFYUI_URL."
        )
    return c


@pytest.fixture(scope="session")
def object_info(client):
    return client.object_info()


# ----------------------------------------------------------------- the server


def test_the_server_reports_a_version_and_a_device(client):
    s = client.system_stats()
    assert s["system"]["comfyui_version"]
    assert s["devices"], "no compute device — ComfyUI cannot render"
    print(
        f"\n  ComfyUI {s['system']['comfyui_version']} on {s['system']['os']}, "
        f"{len(s['devices'])} device(s)"
    )


def test_object_info_is_populated_and_ksampler_carries_the_flag(object_info):
    """The whole converter rests on control_after_generate being discoverable."""
    assert len(object_info) > 100, f"only {len(object_info)} node types — is this ComfyUI healthy?"
    assert "KSampler" in object_info
    seed = object_info["KSampler"]["input"]["required"]["seed"]
    assert wf._has_control_after_generate(seed), (
        "KSampler.seed no longer declares control_after_generate — the converter's core assumption"
    )
    print(f"\n  {len(object_info)} node types installed")


def test_free_vram_returns_cleanly(client):
    assert client.free()["unload_models"] is True


# ------------------------------------------------- the real 48-canvas corpus


@pytest.mark.skipif(not os.path.isdir(CORPUS), reason="archived canvas corpus not mounted")
def test_every_archived_canvas_converts_or_explains_itself(object_info):
    """None of 48 real workflows may raise an UNEXPECTED exception.

    Missing packs and subgraphs are legitimate, reported outcomes. A traceback
    is not.
    """
    files = sorted(glob.glob(os.path.join(CORPUS, "*.json")))
    assert files, "corpus is mounted but empty"
    outcomes = {"clean": 0, "needs_packs": 0, "subgraph": 0, "already_api": 0}
    for f in files:
        ui = wf.load(f)
        api, rep = wf.to_api(ui, object_info, strict=False)  # must not raise
        if rep["already_api"]:
            outcomes["already_api"] += 1
        elif rep["missing_node_types"]:
            outcomes["needs_packs"] += 1
        elif rep["subgraphs"]:
            outcomes["subgraph"] += 1
        else:
            outcomes["clean"] += 1
    print(f"\n  {len(files)} canvases: {outcomes}")
    assert sum(outcomes.values()) == len(files)
    assert outcomes["clean"] > 0, "not one real canvas converted cleanly"


# ------------------------------------------------------------- a real render


def _minimal_graph(object_info):
    """The smallest graph that writes a file using nodes this box actually has."""
    for req in ("EmptyImage", "SaveImage"):
        if req not in object_info:
            pytest.fail(f"{req} is not installed — cannot build a minimal render")
    return {
        "1": {
            "class_type": "EmptyImage",
            "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
        },
        "2": {
            "class_type": "SaveImage",
            "inputs": {"images": ["1", 0], "filename_prefix": "cli_anything_e2e"},
        },
    }


def test_a_real_render_produces_a_real_png(client, object_info, tmp_path):
    """Submit, wait, download, and check the MAGIC BYTES.

    "It exited 0" is not evidence that anything was produced.
    """
    graph = _minimal_graph(object_info)
    assert wf.validate(graph, object_info)["ok"]
    res = run_core.submit_and_wait(client, graph, timeout=300)
    assert res["output_count"] > 0, "the render produced no files"
    got = run_core.fetch(client, res["outputs"], str(tmp_path))
    assert got["empty"] == [], f"zero-byte outputs: {got['empty']}"
    first = got["files"][0]
    with open(first["path"], "rb") as fh:
        assert fh.read(8) == b"\x89PNG\r\n\x1a\n", "not a PNG"
    print(f"\n  PNG: {first['path']} ({first['bytes']:,} bytes) in {res['elapsed_s']}s")


def test_the_queue_is_readable_and_history_carries_the_prompt(client, object_info):
    graph = _minimal_graph(object_info)
    res = run_core.submit_and_wait(client, graph, timeout=300)
    q = client.queue()
    assert "queue_running" in q and "queue_pending" in q
    entry = (client.history(res["prompt_id"]) or {}).get(res["prompt_id"])
    assert entry, "the finished prompt is not in history"
    assert outputs_of(entry), "history has the prompt but no outputs"


def test_a_graph_with_no_output_node_is_identified_before_it_wastes_a_render(object_info):
    """The quietest failure in ComfyUI: it runs, succeeds, and writes nothing."""
    graph = {
        "1": {
            "class_type": "EmptyImage",
            "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
        }
    }
    assert wf.outputs(graph, object_info) == []


def test_upload_then_download_round_trips(client, object_info, tmp_path):
    graph = _minimal_graph(object_info)
    res = run_core.submit_and_wait(client, graph, timeout=300)
    got = run_core.fetch(client, res["outputs"], str(tmp_path))
    src = got["files"][0]["path"]
    up = client.upload_image(src, subfolder="cli_anything_e2e")
    assert up.get("name"), f"upload returned no name: {up}"
    print(f"\n  uploaded as {up.get('subfolder', '')}/{up['name']}")


# --------------------------------------------------------- the installed CLI


class TestCLISubprocess:
    """The command as a user or agent actually invokes it. No cwd is set."""

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def test_help(self):
        assert "ComfyUI" in self._run(["--help"]).stdout

    def test_version(self):
        assert CLI_VERSION in self._run(["--version"]).stdout

    def test_server_status_json(self):
        d = json.loads(self._run(["--json", "server", "status"]).stdout)
        assert d["up"] is True and d["comfyui_version"]
        assert d["devices"], "no devices reported"

    def test_nodes_schema_marks_widgets_and_the_flag(self):
        d = json.loads(self._run(["--json", "nodes", "schema", "KSampler"]).stdout)
        by = {i["name"]: i for i in d["inputs"]}
        assert by["seed"]["widget"] is True and by["seed"]["control_after_generate"] is True
        assert by["model"]["widget"] is False

    def test_nodes_search_finds_something(self):
        d = json.loads(self._run(["--json", "nodes", "search", "save"]).stdout)
        assert d["count"] > 0

    def test_traps_are_listed(self):
        d = json.loads(self._run(["--json", "traps"]).stdout)
        assert d["count"] >= 5
        assert any(t["id"] == "control-after-generate" for t in d["traps"])

    def test_models_lists_folders(self):
        d = json.loads(self._run(["--json", "models"]).stdout)
        assert d["count"] > 0

    def test_workflow_models_on_a_graph_with_no_loaders_is_ok(self, tmp_path):
        g = str(tmp_path / "g.json")
        with open(g, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "e2e_models"},
                    },
                },
                fh,
            )
        d = json.loads(self._run(["--json", "workflow", "models", g]).stdout)
        assert d["ok"] is True and d["count"] == 0 and d["folders_scanned"] == 0

    def test_workflow_models_verifies_a_model_that_is_really_there(self, tmp_path):
        """The third leg of pre-flight: deps (node TYPES) + validate (SHAPE) +
        models (FILES). A checkpoint the server lists must come back installed,
        with the folder that holds it named."""
        c = ComfyUI()
        files = c.models("checkpoints")
        if isinstance(files, dict):
            files = list(files)
        files = [f for f in (files or []) if isinstance(f, str)]
        if not files:
            pytest.skip("this server has no checkpoints to verify against")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {"4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": files[0]}}},
                fh,
            )
        d = json.loads(self._run(["--json", "workflow", "models", graph]).stdout)
        assert d["ok"] is True and d["count"] == 1 and d["missing_count"] == 0
        assert "checkpoints" in d["refs"][0]["installed_in"]

    def test_workflow_models_names_a_missing_model_and_exits_1(self, tmp_path):
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "4": {
                        "class_type": "CheckpointLoaderSimple",
                        "inputs": {"ckpt_name": "cli-anything-not-on-disk.safetensors"},
                    }
                },
                fh,
            )
        proc = self._run(["--json", "workflow", "models", graph], check=False)
        assert proc.returncode == 1
        d = json.loads(proc.stdout)
        assert d["ok"] is False and d["missing_count"] == 1
        assert d["missing"][0]["model"] == "cli-anything-not-on-disk.safetensors"

    @pytest.mark.skipif(not os.path.isdir(CORPUS), reason="canvas corpus not mounted")
    def test_convert_then_info_on_a_real_canvas(self, tmp_path):
        canvas = os.path.join(CORPUS, "Minimax H3 - Text to image.json")
        if not os.path.isfile(canvas):
            pytest.skip("that canvas is not in the corpus")
        sess = str(tmp_path / "s.json")
        out = str(tmp_path / "api.json")
        d = json.loads(
            self._run(
                ["--json", "--session", sess, "workflow", "convert", canvas, "-o", out]
            ).stdout
        )
        assert d["nodes"] > 0 and os.path.exists(out)
        info = json.loads(self._run(["--json", "--session", sess, "workflow", "info"]).stdout)
        assert info["output_nodes"], "a real canvas with no output node?"

    def test_full_workflow_convert_set_validate_run(self, tmp_path):
        """Scenario B end to end, through the installed command only."""
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "cli_e2e_sub"},
                    },
                },
                fh,
            )
        self._run(["--json", "--session", sess, "workflow", "convert", graph])
        self._run(["--json", "--session", sess, "workflow", "set", "1", "width", "96"])
        v = json.loads(self._run(["--json", "--session", sess, "workflow", "validate"]).stdout)
        assert v["ok"], v["problems"]
        dl = str(tmp_path / "out")
        r = json.loads(self._run(["--json", "--session", sess, "run", "--download", dl]).stdout)
        assert r["output_count"] > 0
        files = [f for f in r["download"]["files"] if f["ok"]]
        assert files, "run reported outputs but nothing downloaded"
        with open(files[0]["path"], "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
        print(f"\n  subprocess render: {files[0]['path']} ({files[0]['bytes']:,} bytes)")

    def test_history_show_reports_a_real_render_and_writes_its_graph(self, tmp_path):
        """`history show` on a prompt this very run produced: the status is
        there, the outputs are there, and `--graph` hands back the exact graph
        the server ran."""
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 32, "height": 32, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "cli_e2e_show"},
                    },
                },
                fh,
            )
        self._run(["--json", "--session", sess, "workflow", "convert", graph])
        r = json.loads(self._run(["--json", "--session", sess, "run"]).stdout)
        pid = r["prompt_id"]
        ran = str(tmp_path / "ran.json")
        d = json.loads(
            self._run(["--json", "--session", sess, "history", "show", pid, "--graph", ran]).stdout
        )
        assert d["prompt_id"] == pid and d["status"] == "success"
        assert d["completed"] is True
        assert d["output_count"] > 0 and d["outputs"][0]["filename"].endswith(".png")
        assert d["graph_nodes"] == 2 and d["graph"] == os.path.abspath(ran)
        with open(ran, encoding="utf-8") as fh:
            assert json.load(fh)["2"]["inputs"]["filename_prefix"] == "cli_e2e_show"

    def test_dry_run_does_not_write_the_session(self, tmp_path):
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                    }
                },
                fh,
            )
        self._run(["--json", "--dry-run", "--session", sess, "workflow", "convert", graph])
        assert not os.path.exists(sess), "--dry-run wrote the session anyway"

    def test_a_missing_node_type_fails_loudly(self, tmp_path):
        graph = str(tmp_path / "bad.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "nodes": [
                        {
                            "id": 1,
                            "type": "DefinitelyNotInstalled",
                            "widgets_values": [],
                            "inputs": [],
                        }
                    ],
                    "links": [],
                },
                fh,
            )
        proc = self._run(["workflow", "convert", graph], check=False)
        assert proc.returncode != 0
        assert "DefinitelyNotInstalled" in (proc.stdout + proc.stderr)


# ---------------------------------------------- refine round 2: iterate & repro


def test_internal_logs_are_readable(client):
    """Newer ComfyUI builds expose the server's own log lines."""
    res = client.logs(limit=20)
    entries = res.get("entries") if isinstance(res, dict) else res
    assert entries is not None, f"unexpected /internal/logs reply: {str(res)[:200]}"


def test_a_mask_upload_is_accepted_for_a_rendered_image(client, object_info, tmp_path):
    """The inpainting path: render, fetch the png, upload it back as a mask."""
    res = run_core.submit_and_wait(client, _minimal_graph(object_info), timeout=300)
    got = run_core.fetch(client, res["outputs"], str(tmp_path))
    src = got["files"][0]
    up = client.upload_mask(src["path"], src["filename"])
    assert up.get("name"), f"mask upload returned no name: {up}"
    print(f"\n  mask filed as {up.get('subfolder', '')}/{up['name']} for {src['filename']}")


class TestCLIRefineSubprocess:
    """The round-2 commands, through the installed CLI only."""

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def _seed_graph(self, tmp_path):
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "cli_e2e_orig"},
                    },
                },
                fh,
            )
        self._run(["--json", "--session", sess, "workflow", "convert", graph])
        return sess, graph

    def test_server_logs(self):
        d = json.loads(self._run(["--json", "server", "logs"]).stdout)
        assert "entries" in d

    def test_set_export_diff_unset_roundtrip(self, tmp_path):
        """set -> export -> diff -> unset.

        NOT "ending where it started": `unset` removes the override, it does
        not restore the value `set` overwrote. The original version of this
        test asserted the graph came back identical and failed against a real
        server on 2026-09-06 — the implementation and the test were written in
        the same pass and contradicted each other.
        """
        sess, graph = self._seed_graph(tmp_path)
        self._run(
            [
                "--json",
                "--session",
                sess,
                "workflow",
                "set",
                "2",
                "filename_prefix",
                "cli_e2e_patched",
            ]
        )
        exported = str(tmp_path / "patched.json")
        d = json.loads(
            self._run(["--json", "--session", sess, "workflow", "export", "-o", exported]).stdout
        )
        assert d["nodes"] == 2 and os.path.exists(exported)
        diff = json.loads(
            self._run(["--json", "--session", sess, "workflow", "diff", graph]).stdout
        )
        assert diff["changed"][0]["changes"] == [
            {"input": "filename_prefix", "from": "cli_e2e_orig", "to": "cli_e2e_patched"}
        ]
        self._run(["--json", "--session", sess, "workflow", "unset", "2", "filename_prefix"])
        diff2 = json.loads(
            self._run(["--json", "--session", sess, "workflow", "diff", graph]).stdout
        )
        # NOT a round trip. `unset` REMOVES the override; it does not put back the
        # value `set` overwrote, and workflow.unset_input says so. The graph
        # therefore still differs from the original — by the ABSENCE of the
        # input rather than by its new value.
        assert diff2["same"] is False, "unset must not silently restore a prior value"
        after = json.loads(
            self._run(
                [
                    "--json",
                    "--session",
                    sess,
                    "workflow",
                    "export",
                    "-o",
                    str(tmp_path / "unset.json"),
                ]
            ).stdout
        )
        assert after["nodes"] == 2

    def test_unset_on_an_unknown_input_fails_loudly(self, tmp_path):
        sess, _ = self._seed_graph(tmp_path)
        proc = self._run(
            ["--json", "--session", sess, "workflow", "unset", "1", "nope"], check=False
        )
        assert proc.returncode != 0 and "no input 'nope'" in (proc.stdout + proc.stderr)


def test_userdata_round_trip_against_the_live_server(client):
    """The /userdata API: save, read back, list, delete a converted graph."""
    p = f"cli-anything-e2e/userdata-roundtrip-{os.getpid()}.json"
    try:
        res = client.userdata_put(p, {"ok": True, "from": "e2e"})
        assert res is not None
        blob = client.userdata_get(p)
        assert json.loads(blob)["ok"] is True, "the bytes round-trip verbatim"
        listed = client.userdata_list("cli-anything-e2e")
        assert any("userdata-roundtrip" in str(x) for x in listed)
    finally:
        client.userdata_delete(p)
    with pytest.raises(Exception):
        client.userdata_get(p), "deleted means deleted"


def test_history_clear_prunes_the_finished_prompts(client, object_info):
    """POST /history: run once, prune that id, then wipe — and history empties."""
    graph = _minimal_graph(object_info)
    res = run_core.submit_and_wait(client, graph, timeout=300)
    assert (client.history(res["prompt_id"]) or {}).get(res["prompt_id"])
    client.history_delete([res["prompt_id"]])
    assert not (client.history(res["prompt_id"]) or {}).get(res["prompt_id"]), (
        "the pruned prompt is gone from history"
    )
    client.history_delete()
    assert client.history() in ({}, None), "a full clear leaves no entries"


def test_upload_without_overwrite_renames_rather_than_refusing(client, tmp_path):
    """`overwrite=false` does NOT error — ComfyUI de-duplicates the NAME.

    The server walks `name (1).png`, `name (2).png` until the path is free, and
    before each step compares the image HASH: identical bytes are treated as a
    duplicate, so it keeps the existing name and writes nothing at all
    (server.py, the `compare_image_hash` branch added for issue #3465).

    An earlier version of this test asserted HTTP 409. ComfyUI has no such
    response, and asserting it made the harness look like it had a behaviour the
    software does not — caught against the real server on 2026-09-06.
    """
    f = tmp_path / "cli-anything-e2e.png"
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)
    first = client.upload_image(str(f), subfolder="cli-anything-e2e")
    assert first.get("name")
    again = client.upload_image(str(f), subfolder="cli-anything-e2e", overwrite=False)
    assert again.get("name"), "the second upload must still answer with a name"
    # Same bytes -> the hash check short-circuits and the original name stands.
    assert again["name"] == first["name"], (
        "identical bytes should hit the duplicate check, not create a copy"
    )

    # Different bytes under the same name DO get renamed rather than refused.
    f.write_bytes(b"\x89PNG\r\n\x1a\n" + b"1" * 64)
    third = client.upload_image(str(f), subfolder="cli-anything-e2e", overwrite=False)
    assert third.get("name") != first["name"], "different bytes must not overwrite"
    print(
        f"\n  no-overwrite: {first['name']} -> same for identical bytes, "
        f"{third['name']} for different"
    )


# ----------------------------------------------------------------------- sweep


def test_a_sweep_varies_an_input_and_every_variant_renders(client, object_info, tmp_path):
    """The parameter sweep against the real renderer: ONE graph, patched per
    variant onto a copy, queued once per variant, outputs from every variant.

    The variant copies must not leak into each other: a sweep of widths renders
    two DIFFERENT images, not the first width twice.
    """
    graph = _minimal_graph(object_info)
    widths = [32, 48]
    variants = [{"label": f"w{w}", "set": {"1": {"width": w}}} for w in widths]
    res = run_core.run_sweep(client, graph, variants, timeout=300)
    assert res["succeeded"] == 2, f"both variants must render: {res['results']}"
    assert res["failed"] == 0
    assert len(res["outputs"]) >= 2, "each variant produced at least one file"
    got = run_core.fetch(client, res["outputs"], str(tmp_path))
    assert got["empty"] == [], f"zero-byte outputs in the sweep: {got['empty']}"
    for f in got["files"]:
        with open(f["path"], "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n", "a sweep output is not a PNG"
    print(
        f"\n  sweep: {res['succeeded']}/{res['variants']} rendered, {got['downloaded']} downloaded"
    )


class TestCLISweep:
    """The sweep command, through the installed CLI, against the real server."""

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def _seed_graph(self, tmp_path):
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "cli_e2e_sweep"},
                    },
                },
                fh,
            )
        self._run(["--json", "--session", sess, "workflow", "convert", graph])
        return sess, graph

    def test_sweep_params_render_each_variant(self, tmp_path):
        sess, _ = self._seed_graph(tmp_path)
        dest = tmp_path / "out"
        d = json.loads(
            self._run(
                [
                    "--json",
                    "--session",
                    sess,
                    "sweep",
                    "--param",
                    "1.width=32,48",
                    "--download",
                    str(dest),
                ]
            ).stdout
        )
        assert d["succeeded"] == 2 and d["failed"] == 0
        assert d["download"]["downloaded"] >= 2 and dest.is_dir()
        assert d["results"][0]["label"] == "1.width=32"

    def test_sweep_plan_file_variants(self, tmp_path):
        sess, _ = self._seed_graph(tmp_path)
        plan = tmp_path / "plan.json"
        plan.write_text(
            json.dumps(
                [
                    {"label": "tall", "set": {"1": {"width": 32, "height": 96}}},
                    {"set": {"1": {"width": 48}}},
                ]
            ),
            encoding="utf-8",
        )
        d = json.loads(
            self._run(["--json", "--session", sess, "sweep", "--plan", str(plan)]).stdout
        )
        assert d["succeeded"] == 2
        assert d["results"][0]["label"] == "tall"
        assert d["results"][1]["label"] == "variant 2/2"

    def test_sweep_with_an_unknown_node_fails_loudly_without_rendering(self, tmp_path):
        """The typo case: exit 1, the error names the node, and NOTHING is
        queued — a failed patch must not spend a queue slot."""
        sess, _ = self._seed_graph(tmp_path)
        proc = self._run(
            ["--json", "--session", sess, "sweep", "--param", "99.width=32,48"], check=False
        )
        assert proc.returncode == 1
        d = json.loads(proc.stdout)
        assert d["failed"] == 2 and "no node 99" in d["results"][0]["error"]


class TestCLISubgraphSubprocess:
    """Subgraph expansion, through the installed CLI against the live server.

    The prefixed ids ("2:e") go to POST /prompt verbatim — this is also where
    the assumption that the server accepts opaque string node ids is pinned.
    """

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def _subgraph_canvas(self, tmp_path):
        """A canvas whose image source is a subgraph instance."""
        uuid = "e2e00000-2222-4333-8444-555555555555"
        canvas = str(tmp_path / "sg.json")
        with open(canvas, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "nodes": [
                        {
                            "id": 2,
                            "type": uuid,
                            "mode": 0,
                            "inputs": [],
                            "outputs": [{"name": "IMAGE", "type": "IMAGE", "links": [8]}],
                            "widgets_values": [],
                        },
                        {
                            "id": 5,
                            "type": "SaveImage",
                            "mode": 0,
                            "inputs": [{"name": "images", "link": 8}],
                            "widgets_values": ["cli_e2e_subgraph"],
                        },
                    ],
                    "links": [[8, 2, 0, 5, 0, "IMAGE"]],
                    "definitions": {
                        "subgraphs": [
                            {
                                "id": uuid,
                                "name": "E2E Image Source",
                                "inputNode": {"id": "in", "name": "Input", "inputs": []},
                                "outputNode": {
                                    "id": "out",
                                    "name": "Output",
                                    "outputs": [{"id": "o1", "name": "IMAGE", "type": "IMAGE"}],
                                },
                                "nodes": [
                                    {
                                        "id": "e",
                                        "type": "EmptyImage",
                                        "mode": 0,
                                        "inputs": [],
                                        "widgets_values": [64, 64, 1, 0],
                                    }
                                ],
                                "links": [[100, "e", 0, "out", 0, "IMAGE"]],
                            }
                        ]
                    },
                },
                fh,
            )
        return canvas

    def test_workflow_subgraphs_lists_the_definitions(self, tmp_path):
        canvas = self._subgraph_canvas(tmp_path)
        d = json.loads(self._run(["--json", "workflow", "subgraphs", canvas]).stdout)
        assert d["count"] == 1
        s = d["subgraphs"][0]
        assert s["name"] == "E2E Image Source" and s["nodes"] == 1
        assert s["expandable"] is True
        human = self._run(["workflow", "subgraphs", canvas])
        assert "E2E Image Source" in human.stdout and "expandable: yes" in human.stdout

    def test_convert_expands_and_the_server_accepts_the_graph(self, tmp_path):
        canvas = self._subgraph_canvas(tmp_path)
        out = str(tmp_path / "api.json")
        d = json.loads(self._run(["--json", "workflow", "convert", canvas, "-o", out]).stdout)
        assert [s["name"] for s in d["subgraphs_expanded"]] == ["E2E Image Source"]
        with open(out, encoding="utf-8") as fh:
            api = json.load(fh)
        assert "2:e" in api, "the instance is gone, its body is in"
        assert api["5"]["inputs"]["images"] == ["2:e", 0]

    def test_deps_reports_the_expansion(self, tmp_path):
        canvas = self._subgraph_canvas(tmp_path)
        d = json.loads(self._run(["--json", "workflow", "deps", canvas]).stdout)
        assert d["satisfied"] is True
        assert [s["name"] for s in d["subgraphs_expanded"]] == ["E2E Image Source"]

    def test_a_render_from_an_expanded_subgraph_produces_a_png(self, tmp_path):
        canvas = self._subgraph_canvas(tmp_path)
        out = str(tmp_path / "api.json")
        self._run(["--json", "workflow", "convert", canvas, "-o", out])
        dl = str(tmp_path / "out")
        r = json.loads(self._run(["--json", "run", "--path", out, "--download", dl]).stdout)
        assert r["output_count"] > 0
        files = [f for f in r["download"]["files"] if f["ok"]]
        assert files, "the expanded graph queued, ran and produced nothing"
        with open(files[0]["path"], "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
        print(f"\n  subprocess subgraph render: {files[0]['path']} ({files[0]['bytes']:,} bytes)")

    def test_review_contact_makes_a_sheet_of_a_real_render(self, tmp_path):
        """The judging loop, whole: render two variants, then judge the lot with
        ONE sheet built by the installed command — real PNG out."""
        sess = str(tmp_path / "s.json")
        graph = str(tmp_path / "g.json")
        with open(graph, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "1": {
                        "class_type": "EmptyImage",
                        "inputs": {"width": 32, "height": 32, "batch_size": 1, "color": 0},
                    },
                    "2": {
                        "class_type": "SaveImage",
                        "inputs": {"images": ["1", 0], "filename_prefix": "cli_e2e_review"},
                    },
                },
                fh,
            )
        self._run(["--json", "--session", sess, "workflow", "convert", graph])
        dl = str(tmp_path / "out")
        r = json.loads(
            self._run(
                [
                    "--json",
                    "--session",
                    sess,
                    "sweep",
                    "--param",
                    "1.color=0,255",
                    "--download",
                    dl,
                ]
            ).stdout
        )
        assert r["succeeded"] == 2 and r["download"]["downloaded"] == 2
        sheet = str(tmp_path / "sheet.png")
        d = json.loads(self._run(["--json", "review", "contact", "--from", dl, "-o", sheet]).stdout)
        assert d["tiles"] == 2 and d["failed"] == [], d
        assert d["width"] >= 64 and d["height"] >= 64
        with open(sheet, "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
        from PIL import Image  # noqa: PLC0415 — optional extra, probed lazily

        assert Image.open(sheet).size == (d["width"], d["height"])
        print(f"\n  contact sheet: {d['out']} ({d['bytes']:,} bytes)")

    def test_review_frames_samples_frames_of_a_real_video(self, tmp_path):
        """Frame sampling against a REAL ffmpeg. The clip is generated in place
        with the same ffmpeg that does the sampling, so neither a video node
        pack nor a pre-made file is needed — only the server for the rest."""
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            pytest.fail("ffmpeg is not on PATH — install it to sample frames")
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            pytest.fail("ffprobe is not on PATH — comes with ffmpeg, but was not found")
        clip = str(tmp_path / "clip.mp4")
        gen = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:size=64x64:duration=1:rate=10",
                "-frames:v",
                "10",
                "-y",
                clip,
            ],
            capture_output=True,
            text=True,
        )
        assert gen.returncode == 0, f"clip generation failed: {gen.stderr[-500:]}"
        out = str(tmp_path / "strip.png")
        d = json.loads(
            self._run(["--json", "review", "frames", clip, "--count", "4", "-o", out]).stdout
        )
        assert d["tiles"] == 4 and d["duration_s"] > 0.5, d
        assert d["frame_failures"] == []
        with open(out, "rb") as fh:
            assert fh.read(8) == b"\x89PNG\r\n\x1a\n"
        from PIL import Image  # noqa: PLC0415 — optional extra, probed lazily

        assert Image.open(out).size == (d["width"], d["height"])
        print(f"\n  frame strip: {d['out']} ({d['bytes']:,} bytes from {d['duration_s']:.2f}s)")


class TestCLITopologySubprocess:
    """`workflow graph` and `workflow orphans` against a REAL server.

    The layering itself is pure unit-tested logic; here the commands only have
    to survive the real /object_info — real output-node detection, real node
    ids — and stay usable as the pre-flight check an agent runs before `run`.
    """

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def _seed(self, tmp_path, graph):
        sess = str(tmp_path / "s.json")
        g = str(tmp_path / "g.json")
        with open(g, "w", encoding="utf-8") as fh:
            json.dump(graph, fh)
        self._run(["--json", "--session", sess, "workflow", "convert", g])
        return sess

    def test_workflow_graph_layers_a_live_graph(self, tmp_path):
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_topo"},
                },
            },
        )
        d = json.loads(self._run(["--json", "--session", sess, "workflow", "graph"]).stdout)
        assert d["nodes"] == 2 and d["layer_count"] == 2
        assert d["output_count"] == 1 and d["orphan_count"] == 0
        assert d["layers"][0]["nodes"][0]["node"] == "1"
        assert d["layers"][1]["nodes"][0]["output"] is True
        assert {"from": "1", "slot": 0, "to": "2", "input": "images"} in d["edges"]
        human = self._run(["--session", sess, "workflow", "graph"])
        assert "[OUTPUT]" in human.stdout and "layer 1" in human.stdout

    def test_workflow_orphans_finds_a_dead_branch_in_a_live_graph(self, tmp_path):
        """Node 3 renders pixels nothing saves. The server WOULD run it."""
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_dead"},
                },
                "3": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 256, "height": 256, "batch_size": 1, "color": 255},
                },
            },
        )
        d = json.loads(self._run(["--json", "--session", sess, "workflow", "orphans"]).stdout)
        assert d["orphan_count"] == 1 and d["orphans"][0]["node"] == "3"
        assert d["orphans"][0]["class_type"] == "EmptyImage"
        assert {o["node"] for o in d["live"]} == {"1", "2"}

    def test_workflow_graph_refuses_a_cycle_with_the_real_schema(self, tmp_path):
        """No /object_info trick can rescue a loop: the command must exit 1."""
        sess = self._seed(
            tmp_path,
            {
                "1": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
                "2": {"class_type": "EmptyImage", "inputs": {"width": ["1", 0]}},
            },
        )
        proc = self._run(["--json", "--session", sess, "workflow", "graph"], check=False)
        assert proc.returncode == 1
        assert "cycle" in proc.stderr + proc.stdout

    def test_graph_then_orphans_then_run_compose_on_one_session(self, tmp_path):
        """The point of the pair: triage a graph, THEN render only what is live."""
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_compose"},
                },
                "3": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 256, "height": 256, "batch_size": 1, "color": 255},
                },
            },
        )
        g = json.loads(self._run(["--json", "--session", sess, "workflow", "graph"]).stdout)
        assert g["orphan_count"] == 1
        # Orphans are a REPORT, not a mutation: the triage names the dead node,
        # the agent decides, and the render of the live chain still works.
        o = json.loads(self._run(["--json", "--session", sess, "workflow", "orphans"]).stdout)
        assert o["orphan_count"] == 1 and o["orphans"][0]["node"] == "3"
        dl = str(tmp_path / "out")
        r = json.loads(self._run(["--json", "--session", sess, "run", "--download", dl]).stdout)
        assert r["output_count"] > 0


class TestCLIPruneSubprocess:
    """`workflow prune` against a REAL server.

    The reachability logic is pure logic (unit-tested in test_core.py); here
    the command has to survive the real /object_info, real output-node
    detection, and still leave a session the server ACCEPTS and RENDERS — the
    difference between pruning a graph and mangling it.
    """

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def _seed(self, tmp_path, graph):
        sess = str(tmp_path / "s.json")
        g = str(tmp_path / "g.json")
        with open(g, "w", encoding="utf-8") as fh:
            json.dump(graph, fh)
        self._run(["--json", "--session", sess, "workflow", "convert", g])
        return sess

    def test_workflow_prune_removes_a_dead_branch_and_the_session_renders(self, tmp_path):
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_prune"},
                },
                "3": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 256, "height": 256, "batch_size": 1, "color": 255},
                },
            },
        )
        o = json.loads(self._run(["--json", "--session", sess, "workflow", "orphans"]).stdout)
        assert o["orphan_count"] == 1 and o["orphans"][0]["node"] == "3"
        d = json.loads(self._run(["--json", "--session", sess, "workflow", "prune"]).stdout)
        assert d["pruned"] is True
        assert d["removed_count"] == 1 and d["removed"][0]["node"] == "3"
        assert d["nodes_after"] == 2 and d["output_count"] == 1
        # the session now holds ONLY the live cone — and the server accepts it
        d = json.loads(self._run(["--json", "--session", sess, "workflow", "orphans"]).stdout)
        assert d["orphan_count"] == 0
        r = json.loads(self._run(["--json", "--session", sess, "run"]).stdout)
        assert r["output_count"] > 0

    def test_workflow_prune_writes_a_file_the_server_would_accept(self, tmp_path):
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_prune_o"},
                },
                "3": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 256, "height": 256, "batch_size": 1, "color": 255},
                },
            },
        )
        out = str(tmp_path / "pruned.json")
        d = json.loads(
            self._run(
                ["--json", "--session", sess, "workflow", "prune", "-o", out, "--no-load"]
            ).stdout
        )
        assert d["pruned"] is True and d["session"] is None
        v = json.loads(
            self._run(["--json", "--session", sess, "workflow", "validate", "--path", out]).stdout
        )
        assert v["ok"] is True and v["nodes"] == 2

    def test_workflow_prune_of_an_all_live_graph_changes_nothing(self, tmp_path):
        sess = self._seed(
            tmp_path,
            {
                "1": {
                    "class_type": "EmptyImage",
                    "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0},
                },
                "2": {
                    "class_type": "SaveImage",
                    "inputs": {"images": ["1", 0], "filename_prefix": "e2e_prune_live"},
                },
            },
        )
        d = json.loads(self._run(["--json", "--session", sess, "workflow", "prune"]).stdout)
        assert d["pruned"] is False and d["removed_count"] == 0 and d["nodes_after"] == 2


# ------------------------------------------- refine v0.21.0: server settings


def test_settings_surface_is_a_map(client):
    """GET /settings — the free-form dict the UI loads, ids nothing in core
    pre-declares included."""
    settings = client.settings()
    assert isinstance(settings, dict), f"unexpected /settings reply: {str(settings)[:200]}"
    print(f"\n  {len(settings)} setting(s) stored")


def test_extensions_is_a_list_loaded_from_packs(client):
    extensions = client.extensions()
    assert isinstance(extensions, list), f"unexpected /extensions reply: {str(extensions)[:200]}"
    assert all(isinstance(e, str) for e in extensions)
    print(f"\n  {len(extensions)} frontend extension(s) registered")


def test_a_setting_round_trips_and_is_removed(client):
    """POST /settings/{id} must land; removal is a full-map save WITHOUT the
    key, the same move the frontend makes — there is no delete route. Any
    pre-existing value is restored by the end of the test."""
    key = "cli_anything.test.marker"
    before = client.settings()
    assert isinstance(before, dict), f"unexpected /settings reply: {str(before)[:200]}"
    previous = before.get(key)
    marker = {"set_by": "cli-anything-comfyui e2e", "previous": previous}
    try:
        client.set_setting(key, marker)
        after = client.settings()
        assert after.get(key) == marker, f"POST /settings/{key} did not land"
        try:
            via_endpoint = client.setting(key)
        except ComfyError:
            print("\n  single-value endpoint unusable here; the full map answers")
        else:
            assert via_endpoint == marker
    finally:
        if previous is not None:
            client.set_setting(key, previous)
        else:
            client.set_settings({k: v for k, v in client.settings().items() if k != key})
    final = client.settings()
    if previous is None:
        assert key not in final, "the marker must be gone after the map save"
    else:
        assert final[key] == previous


class TestCLISettingsSubprocess:
    """The settings surface through the installed CLI, like an agent uses it."""

    CLI_BASE = _resolve_cli("cli-anything-comfyui")

    def _run(self, args, check=True):
        proc = subprocess.run(
            self.CLI_BASE + args, capture_output=True, text=True, timeout=600, check=False
        )
        if check:
            assert proc.returncode == 0, f"{args} -> {proc.returncode}\n{proc.stderr[-2000:]}"
        return proc

    def test_settings_list_and_query_and_get(self):
        d = json.loads(self._run(["--json", "server", "settings", "list"]).stdout)
        assert d["count"] >= 0 and isinstance(d["settings"], dict)
        if not d["count"]:
            return
        any_id = next(iter(d["settings"]))
        expected = d["settings"][any_id]
        d = json.loads(self._run(["--json", "server", "settings", "get", any_id]).stdout)
        assert d["id"] == any_id
        assert d["value"] == expected, "the single get must read what list showed"

    def test_settings_get_unset_exits_1(self):
        proc = self._run(
            ["--json", "server", "settings", "get", "cli_anything.e2e.definitely.unset"],
            check=False,
        )
        assert proc.returncode != 0 and "not set" in (proc.stdout + proc.stderr)

    def test_extensions_json(self):
        d = json.loads(self._run(["--json", "server", "extensions"]).stdout)
        assert d["count"] >= 0 and isinstance(d["extensions"], list)
