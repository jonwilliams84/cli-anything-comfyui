"""Unit tests — synthetic graphs, no server.

The centre of gravity is `to_api`. Everything else in this harness is a thin
wrapper over an HTTP call; the converter is the part that encodes knowledge, and
it is the part four hand-rolled `wf2api` scripts in `~/ai-video` got wrong.
"""

from __future__ import annotations

import io
import json
import os
import runpy
import sys
import threading
import urllib.error
from pathlib import Path

import pytest
from click.testing import CliRunner

import click

from cli_anything.comfyui import __version__ as CLI_VERSION
from cli_anything.comfyui import comfyui_cli as cl
from cli_anything.comfyui.core import run as run_core
from cli_anything.comfyui.core import session as sess
from cli_anything.comfyui.core import workflow as wf
from cli_anything.comfyui.utils import comfyui_backend as be


# A KSampler-shaped schema, matching the real one on this box: `seed` carries
# control_after_generate, and model/positive/negative/latent_image are links.
OI = {
    "KSampler": {
        "category": "sampling",
        "input": {
            "required": {
                "model": ["MODEL"],
                "seed": ["INT", {"default": 0, "control_after_generate": True}],
                "steps": ["INT", {"default": 20}],
                "cfg": ["FLOAT", {"default": 8.0}],
                "sampler_name": [["euler", "dpmpp_2m"]],
                "scheduler": [["normal", "simple"]],
                "positive": ["CONDITIONING"],
                "negative": ["CONDITIONING"],
                "latent_image": ["LATENT"],
                "denoise": ["FLOAT", {"default": 1.0}],
            }
        },
    },
    "CheckpointLoaderSimple": {
        "input": {"required": {"ckpt_name": [["a.safetensors", "b.safetensors"]]}},
    },
    "SaveImage": {
        "output_node": True,
        "input": {
            "required": {"images": ["IMAGE"], "filename_prefix": ["STRING", {"default": "ComfyUI"}]}
        },
    },
    "Reroute": {"input": {"required": {"": ["*"]}}},
    "VAEDecode": {"input": {"required": {"samples": ["LATENT"], "vae": ["VAE"]}}},
}


def ui(nodes, links=(), **extra):
    return {"nodes": list(nodes), "links": [list(x) for x in links], **extra}


def node(nid, ntype, widgets=None, inputs=(), mode=0, title=None):
    n = {
        "id": nid,
        "type": ntype,
        "mode": mode,
        "widgets_values": list(widgets) if widgets is not None else [],
        "inputs": [dict(i) for i in inputs],
    }
    if title:
        n["title"] = title
    return n


# ------------------------------------------------------------- format detection


@pytest.mark.parametrize(
    "data,expected",
    [
        ({"nodes": [], "links": []}, "ui"),
        ({"1": {"class_type": "KSampler", "inputs": {}}}, "api"),
        ({"hello": "world"}, "unknown"),
        ({}, "unknown"),
    ],
)
def test_detect_format(data, expected):
    assert wf.detect_format(data) == expected


# ------------------------------------------------------- THE off-by-one


def test_control_after_generate_does_not_shift_every_later_widget():
    """The bug this harness exists to stop.

    A real KSampler stores SEVEN values for SIX widget inputs, because `seed`
    is followed by an invisible "randomize"/"fixed" companion. Consume one slot
    per widget and `steps` becomes "randomize".
    """
    g = ui([node(1, "KSampler", [71177, "randomize", 4, 1.0, "euler", "simple", 0.9])])
    api, _ = wf.to_api(g, OI, strict=False)
    got = api["1"]["inputs"]
    assert got["seed"] == 71177
    assert got["steps"] == 4, "the companion slot was not swallowed"
    assert got["cfg"] == 1.0
    assert got["sampler_name"] == "euler"
    assert got["scheduler"] == "simple"
    assert got["denoise"] == 0.9
    assert "randomize" not in got.values()


def test_widgets_and_links_are_classified_from_the_schema():
    spec = OI["KSampler"]["input"]["required"]
    assert wf._is_widget(spec["seed"]) and wf._is_widget(spec["sampler_name"])
    assert not wf._is_widget(spec["model"])
    assert wf._has_control_after_generate(spec["seed"])
    assert not wf._has_control_after_generate(spec["steps"])


def test_a_link_becomes_an_origin_pair():
    g = ui(
        [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 7}],
            ),
        ],
        links=[[7, 4, 0, 1, 0, "MODEL"]],
    )
    api, _ = wf.to_api(g, OI, strict=False)
    assert api["1"]["inputs"]["model"] == ["4", 0]


# --------------------------------------------------------- collapsing the canvas


def test_a_bypassed_node_is_collapsed_and_its_consumer_rewired():
    """Mode 4 passes its input through. Dropping it without rewiring leaves the
    consumer pointing at nothing, which is why "I bypassed a node and the graph
    broke" happens."""
    g = ui(
        [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(9, "VAEDecode", inputs=[{"name": "samples", "link": 1}], mode=4),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 2}],
            ),
        ],
        links=[[1, 4, 0, 9, 0, "MODEL"], [2, 9, 0, 1, 0, "MODEL"]],
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "9" not in api
    assert api["1"]["inputs"]["model"] == ["4", 0], "not rewired through the bypass"
    assert any(d["node"] == "9" and "bypassed" in d["why"] for d in rep["dropped"])


def test_a_reroute_is_collapsed_into_its_consumer():
    g = ui(
        [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(5, "Reroute", inputs=[{"name": "", "link": 1}]),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 2}],
            ),
        ],
        links=[[1, 4, 0, 5, 0, "MODEL"], [2, 5, 0, 1, 0, "MODEL"]],
    )
    api, _ = wf.to_api(g, OI, strict=False)
    assert "5" not in api
    assert api["1"]["inputs"]["model"] == ["4", 0]


def test_a_link_cycle_raises_instead_of_recursing_for_ever():
    g = ui(
        [
            node(5, "Reroute", inputs=[{"name": "", "link": 2}]),
            node(6, "Reroute", inputs=[{"name": "", "link": 1}]),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 3}],
            ),
        ],
        links=[[1, 5, 0, 6, 0, "*"], [2, 6, 0, 5, 0, "*"], [3, 5, 0, 1, 0, "MODEL"]],
    )
    with pytest.raises(wf.WorkflowError, match="cycle"):
        wf.to_api(g, OI, strict=False)


def test_muted_nodes_are_dropped_by_default_and_kept_on_request():
    g = ui([node(1, "KSampler", [1, "fixed", 20, 8.0, "euler", "normal", 1.0], mode=2)])
    api, rep = wf.to_api(g, OI, strict=False)
    assert api == {} and any("muted" in d["why"] for d in rep["dropped"])
    api2, _ = wf.to_api(g, OI, keep_muted=True, strict=False)
    assert "1" in api2


def test_canvas_only_nodes_are_dropped_and_reported():
    g = ui([node(1, "MarkdownNote", ["# hello"]), node(2, "Note", ["x"])])
    api, rep = wf.to_api(g, OI, strict=False)
    assert api == {}
    assert {d["class_type"] for d in rep["dropped"]} == {"MarkdownNote", "Note"}


# ------------------------------------------------------- missing types, subgraphs


def test_every_missing_node_type_is_named_at_once():
    """One run must list every pack to install, not stop at the first."""
    g = ui(
        [node(1, "NotInstalledA", []), node(2, "NotInstalledB", []), node(3, "NotInstalledA", [])]
    )
    with pytest.raises(wf.WorkflowError) as e:
        wf.to_api(g, OI, strict=True)
    msg = str(e.value)
    assert "NotInstalledA" in msg and "NotInstalledB" in msg
    api, rep = wf.to_api(g, OI, strict=False)
    assert rep["missing_node_types"] == ["NotInstalledA", "NotInstalledB"]
    assert api == {}


def test_a_subgraph_is_named_not_called_a_missing_pack():
    """A UUID class_type is a subgraph instance. Calling it "not installed"
    sends people hunting for a node pack that does not exist."""
    uuid = "cf70afc4-5a03-47ce-8210-734b1de6c6bc"
    g = ui(
        [node(1, uuid, [])],
        definitions={"subgraphs": [{"id": uuid, "name": "First & Last Frame to Video"}]},
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert rep["subgraphs"] and rep["subgraphs"][0]["name"] == "First & Last Frame to Video"
    assert rep["missing_node_types"] == [], "a subgraph is not a missing pack"
    with pytest.raises(wf.WorkflowError, match="SUBGRAPHS"):
        wf.to_api(g, OI, strict=True)


def test_a_subgraph_with_no_body_is_reported_with_the_reason():
    """A definition that only carries id+name cannot be expanded; the report
    must say WHY instead of leaving a bare 'subgraph' entry to decode."""
    uuid = "cf70afc4-5a03-47ce-8210-734b1de6c6bc"
    g = ui(
        [node(1, uuid, [])],
        definitions={"subgraphs": [{"id": uuid, "name": "Empty Shell"}]},
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert rep["subgraphs"][0]["reason"] == "the definition carries no nodes"
    with pytest.raises(wf.WorkflowError, match="could not be expanded"):
        wf.to_api(g, OI, strict=True)


# ---------------------------------------------------------------- subgraph expansion


SUB_UUID = "11111111-2222-3333-4444-555555555555"


def sub_def():
    """A subgraph definition: a loader and a sampler behind one boundary.

    Exposes the loader's MODEL and the sampler's seed; the exposed LATENT
    output is what the sampler produces. The inner `seed` input is boundary-
    wired (link 100 from the inputNode), which is how the frontend feeds a
    promoted widget into the body.
    """
    return {
        "id": SUB_UUID,
        "name": "Seeded Two Step",
        "inputNode": {
            "id": "in",
            "name": "Input",
            "inputs": [
                {"id": "i1", "name": "model", "type": "MODEL"},
                {"id": "i2", "name": "seed", "type": "INT"},
            ],
        },
        "outputNode": {
            "id": "out",
            "name": "Output",
            "outputs": [{"id": "o1", "name": "LATENT", "type": "LATENT"}],
        },
        "widgets": [{"id": "w1", "name": "seed", "value": 1}],
        "nodes": [
            {
                "id": "a",
                "type": "CheckpointLoaderSimple",
                "mode": 0,
                "inputs": [],
                "widgets_values": ["a.safetensors"],
            },
            {
                "id": "b",
                "type": "KSampler",
                "mode": 0,
                "inputs": [
                    {"name": "seed", "link": 100},
                    {"name": "model", "link": 101},
                    {"name": "latent_image", "link": 102},
                ],
                "widgets_values": [7, "fixed", 3, 7.0, "euler", "simple", 1.0],
            },
        ],
        "links": [
            [100, "in", 1, "b", 0, "INT"],
            [101, "in", 0, "b", 0, "MODEL"],
            [102, "a", 0, "b", 3, "LATENT"],
            [103, "b", 0, "out", 0, "LATENT"],
        ],
    }


def instance(nid, widgets=(42,), extra_inputs=()):
    """A subgraph instance node: type is the bare UUID, inputs carry the
    exposed slots, widgets_values are positional against the definition."""
    return {
        "id": nid,
        "type": SUB_UUID,
        "mode": 0,
        "inputs": [
            {"name": "model", "link": 7},
            {"name": "seed", "widget": {"name": "seed"}},
            *extra_inputs,
        ],
        "outputs": [{"name": "LATENT", "links": [8]}],
        "widgets_values": list(widgets),
    }


def subgraph_canvas(instances=None, extra_nodes=(), extra_links=()):
    if instances is None:
        instances = (instance(2),)  # built per call: no shared mutable default
    nodes = [
        node(4, "CheckpointLoaderSimple", ["b.safetensors"]),
        *instances,
        node(5, "VAEDecode", inputs=[{"name": "samples", "link": 8}]),
        *extra_nodes,
    ]
    return ui(
        nodes,
        [[7, 4, 0, 2, 0, "MODEL"], [8, 2, 0, 5, 0, "LATENT"], *extra_links]
        + ([[9, 5, 0, 6, 0, "IMAGE"]] if any(n.get("id") == 6 for n in extra_nodes) else []),
        definitions={"subgraphs": [sub_def()]},
    )


def test_a_subgraph_instance_expands_into_its_inner_nodes():
    api, rep = wf.to_api(subgraph_canvas(), OI)
    assert set(api) == {"4", "2:a", "2:b", "5"}, "the instance is gone, its body is in"
    sampler = api["2:b"]["inputs"]
    assert sampler["model"] == ["4", 0], "exposed input wired to the parent's source"
    assert sampler["seed"] == 42, "the instance's widget value, not the body's default"
    assert sampler["latent_image"] == ["2:a", 0], "the body's own wiring survives"
    assert sampler["steps"] == 3 and sampler["denoise"] == 1.0
    assert rep["subgraphs_expanded"] == [
        {"node": "2", "name": "Seeded Two Step", "nodes_out": 2, "nested": False}
    ]
    assert rep["subgraphs"] == [] and rep["missing_node_types"] == []
    assert any("expanded in place" in d["why"] for d in rep["dropped"])


def test_an_instance_output_rewires_the_outer_consumer():
    api, _ = wf.to_api(subgraph_canvas(), OI)
    assert api["5"]["inputs"]["samples"] == ["2:b", 0]


def test_two_instances_of_one_subgraph_do_not_collide():
    second = instance(8, widgets=(99,))
    g = subgraph_canvas(
        instances=(instance(2), second),
        extra_nodes=[
            node(6, "VAEDecode", inputs=[{"name": "samples", "link": 10}]),
            node(7, "SaveImage", inputs=[{"name": "images", "link": 11}]),
        ],
        extra_links=[[10, 8, 0, 6, 0, "LATENT"], [11, 6, 0, 7, 0, "IMAGE"]],
    )
    api, rep = wf.to_api(g, OI)
    assert {"2:a", "2:b", "8:a", "8:b"} <= set(api)
    assert api["2:b"]["inputs"]["seed"] == 42
    assert api["8:b"]["inputs"]["seed"] == 99, "each instance keeps its own widgets"
    assert api["6"]["inputs"]["samples"] == ["8:b", 0]
    assert [s["node"] for s in rep["subgraphs_expanded"]] == ["2", "8"]


def test_the_instance_widget_value_can_arrive_by_name():
    inst = instance(2, widgets=())
    inst["widgets_values"] = {"seed": 1234}  # some packs serialise widgets by name
    api, _ = wf.to_api(subgraph_canvas(instances=(inst,)), OI)
    assert api["2:b"]["inputs"]["seed"] == 1234


def test_an_unfed_exposed_widget_falls_back_to_the_definition_default():
    inst = instance(2, widgets=())
    inst["inputs"] = [{"name": "model", "link": 7}, {"name": "seed"}]
    inst.pop("widgets_values")
    api, _ = wf.to_api(subgraph_canvas(instances=(inst,)), OI)
    assert api["2:b"]["inputs"]["seed"] == 1, "the definition's own widget value"


def test_an_exposed_input_resolves_through_a_bypassed_node():
    g = subgraph_canvas()
    g["links"] = [[12, 4, 0, 9, 0, "MODEL"], [7, 9, 0, 2, 0, "MODEL"], [8, 2, 0, 5, 0, "LATENT"]]
    g["nodes"].insert(
        0,
        node(
            9,
            "CheckpointLoaderSimple",
            ["b.safetensors"],
            inputs=[{"name": "x", "link": 12}],
            mode=4,
        ),
    )
    api, _ = wf.to_api(g, OI)
    assert api["2:b"]["inputs"]["model"] == ["4", 0], "rewired past the bypass"


def test_an_instance_feeding_another_instance_settles():
    """Instance A's exposed output feeding instance B's exposed input — the
    wire points at an instance that is itself gone, so the fixpoint pass must
    land on the inner node that produces the value."""
    src_uuid = "22222222-2222-3333-4444-555555555555"
    src_def = {
        "id": src_uuid,
        "name": "Model Source",
        "inputNode": {"id": "in", "name": "Input", "inputs": []},
        "outputNode": {
            "id": "out",
            "name": "Output",
            "outputs": [{"id": "o1", "name": "MODEL", "type": "MODEL"}],
        },
        "nodes": [
            {
                "id": "s",
                "type": "CheckpointLoaderSimple",
                "mode": 0,
                "inputs": [],
                "widgets_values": ["a.safetensors"],
            }
        ],
        "links": [[110, "s", 0, "out", 0, "MODEL"]],
    }
    g = subgraph_canvas()
    g["nodes"].append(
        {
            "id": 3,
            "type": src_uuid,
            "mode": 0,
            "inputs": [],
            "outputs": [{"name": "MODEL", "links": [7]}],
            "widgets_values": [],
        }
    )
    g["links"] = [[7, 3, 0, 2, 0, "MODEL"], [8, 2, 0, 5, 0, "LATENT"]]
    g["definitions"]["subgraphs"].append(src_def)
    api, _ = wf.to_api(g, OI)
    assert api["2:b"]["inputs"]["model"] == ["3:s", 0]


def test_nested_subgraphs_expand_recursively():
    outer_uuid = "33333333-2222-3333-4444-555555555555"
    outer_def = {
        "id": outer_uuid,
        "name": "Wrapper",
        "inputNode": {
            "id": "in",
            "name": "Input",
            "inputs": [{"id": "i1", "name": "model", "type": "MODEL"}],
        },
        "outputNode": {
            "id": "out",
            "name": "Output",
            "outputs": [{"id": "o1", "name": "LATENT", "type": "LATENT"}],
        },
        "nodes": [
            {
                "id": "mid",
                "type": SUB_UUID,
                "mode": 0,
                "inputs": [
                    {"name": "model", "link": 200},
                    {"name": "seed", "widget": {"name": "seed"}},
                ],
                "outputs": [{"name": "LATENT", "links": [201]}],
                "widgets_values": [5],
            }
        ],
        "links": [[200, "in", 0, "mid", 0, "MODEL"], [201, "mid", 0, "out", 0, "LATENT"]],
        "definitions": {"subgraphs": [sub_def()]},
    }
    g = subgraph_canvas()
    for n in g["nodes"]:
        if n.get("id") == 2:
            n["type"] = outer_uuid
            n["inputs"] = [{"name": "model", "link": 7}]
            n.pop("widgets_values")
    g["definitions"]["subgraphs"] = [outer_def]
    api, rep = wf.to_api(g, OI)
    assert "2:mid:a" in api and "2:mid:b" in api
    assert api["2:mid:b"]["inputs"]["model"] == ["4", 0]
    assert api["2:mid:b"]["inputs"]["seed"] == 5, "the OUTER instance's widget value"
    assert rep["subgraphs_expanded"][0]["nested"] is True


def test_missing_types_inside_a_subgraph_are_reported_with_prefixed_ids():
    d = sub_def()
    d["nodes"].append(
        {"id": "x", "type": "NotInstalledPack", "mode": 0, "inputs": [], "widgets_values": []}
    )
    g = subgraph_canvas()
    g["definitions"]["subgraphs"] = [d]
    api, rep = wf.to_api(g, OI, strict=False)
    assert rep["missing_node_types"] == ["NotInstalledPack"]
    assert rep["missing"][0]["node"] == "2:x", "the id names where the hole is"
    with pytest.raises(wf.WorkflowError, match="NotInstalledPack"):
        wf.to_api(g, OI, strict=True)


def test_inner_warnings_and_drops_carry_the_instance_prefix():
    d = sub_def()
    d["nodes"].append(
        {
            "id": "x",
            "type": "Reroute",
            "mode": 0,
            "inputs": [{"name": "", "link": 999}],
            "widgets_values": [],
        }
    )
    d["nodes"].append(
        {
            "id": "y",
            "type": "VAEDecode",
            "mode": 0,
            "inputs": [{"name": "samples", "link": 999}],
            "widgets_values": [],
        }
    )
    g = subgraph_canvas()
    g["definitions"]["subgraphs"] = [d]
    _, rep = wf.to_api(g, OI, strict=False)
    assert any(w["node"] == "2:y" for w in rep["warnings"]), "warnings say WHERE the hole is"
    assert any(dd["node"] == "2:x" for dd in rep["dropped"])


def test_a_self_referential_subgraph_hits_the_depth_cap_instead_of_hanging():
    d = sub_def()
    d["nodes"].append(
        {"id": "me", "type": SUB_UUID, "mode": 0, "inputs": [], "outputs": [], "widgets_values": []}
    )
    d["definitions"] = {"subgraphs": [d]}  # the definition contains itself
    g = subgraph_canvas()
    g["definitions"]["subgraphs"] = [d]
    _, rep = wf.to_api(g, OI, strict=False)
    assert any("nested more than" in (s.get("reason") or "") for s in rep["subgraphs"])


def test_subgraph_inventory_describes_the_definitions():
    inv = wf.subgraph_inventory(subgraph_canvas())
    assert len(inv) == 1
    s = inv[0]
    assert s["name"] == "Seeded Two Step" and s["expandable"] is True
    assert s["instances"] == ["2"] and s["nodes"] == 2 and s["links"] == 4
    assert [i["name"] for i in s["inputs"]] == ["model", "seed"]
    assert [o["name"] for o in s["outputs"]] == ["LATENT"]
    assert [w["name"] for w in s["widgets"]] == ["seed"]
    empty = wf.subgraph_inventory(
        ui([node(1, SUB_UUID, [])], definitions={"subgraphs": [{"id": SUB_UUID, "name": "E"}]})
    )
    assert empty[0]["expandable"] is False and "no nodes" in empty[0]["why_not"]


def test_the_already_api_report_carries_the_expansion_key():
    api_in = {"1": {"class_type": "KSampler", "inputs": {}}}
    _, rep = wf.to_api(api_in, OI)
    assert rep["subgraphs_expanded"] == []


# --------------------------------------------------- subgraph expansion via the CLI


def test_workflow_convert_expands_a_subgraph(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "sg.json"
    canvas.write_text(json.dumps(subgraph_canvas()), encoding="utf-8")
    out = str(tmp_path / "api.json")
    human = runner.invoke(
        cl.cli,
        ["--session", str(tmp_path / "s.json"), "workflow", "convert", str(canvas), "-o", out],
    )
    assert human.exit_code == 0, human.output
    assert "expanded subgraph Seeded Two Step (node 2) -> 2 nodes" in human.output
    with open(out, encoding="utf-8") as fh:
        api = json.load(fh)
    assert "2:b" in api and api["2:b"]["inputs"]["model"] == ["4", 0]


def test_workflow_deps_sees_through_a_subgraph(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = sub_def()
    d["nodes"].append(
        {"id": "x", "type": "NotInstalledPack", "mode": 0, "inputs": [], "widgets_values": []}
    )
    g = subgraph_canvas()
    g["definitions"]["subgraphs"] = [d]
    canvas = tmp_path / "sg.json"
    canvas.write_text(json.dumps(g), encoding="utf-8")
    payload = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "deps", str(canvas)]).output)
    assert payload["missing_node_types"] == ["NotInstalledPack"]
    assert payload["subgraphs_expanded"][0]["name"] == "Seeded Two Step"
    assert payload["satisfied"] is False
    human = runner.invoke(cl.cli, ["workflow", "deps", str(canvas)])
    assert human.exit_code == 0
    assert "NotInstalledPack" in human.output
    assert "subgraph (expanded): Seeded Two Step -> 2 node(s)" in human.output


def test_workflow_deps_still_names_an_unexpandable_subgraph(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    sg = tmp_path / "sg.json"
    uid = "11111111-2222-3333-4444-555555555555"
    sg.write_text(
        json.dumps(
            {
                "nodes": [node(1, uid)],
                "links": [],
                "definitions": {"subgraphs": [{"id": uid, "name": "my loop"}]},
            }
        ),
        encoding="utf-8",
    )
    human = runner.invoke(cl.cli, ["workflow", "deps", str(sg)])
    assert human.exit_code == 0 and "subgraph (not expanded): my loop" in human.output


def test_workflow_subgraphs_lists_the_definitions(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "sg.json"
    canvas.write_text(json.dumps(subgraph_canvas()), encoding="utf-8")
    payload = json.loads(
        runner.invoke(cl.cli, ["--json", "workflow", "subgraphs", str(canvas)]).output
    )
    assert payload["count"] == 1
    s = payload["subgraphs"][0]
    assert s["name"] == "Seeded Two Step" and s["instances"] == ["2"]
    assert s["expandable"] is True
    human = runner.invoke(cl.cli, ["workflow", "subgraphs", str(canvas)])
    assert human.exit_code == 0, human.output
    assert "Seeded Two Step" in human.output and "expandable: yes" in human.output
    assert "inputs: model (MODEL), seed (INT)" in human.output


def test_workflow_subgraphs_refuses_a_missing_file():
    res = runner.invoke(cl.cli, ["workflow", "subgraphs", "/no/such/canvas.json"])
    assert res.exit_code != 0 and "no such workflow" in res.output


def test_a_wire_to_a_dropped_node_is_removed_and_warned_about():
    g = ui(
        [
            node(1, "MarkdownNote", ["note"]),
            node(
                2,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 5}],
            ),
        ],
        links=[[5, 1, 0, 2, 0, "MODEL"]],
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "model" not in api["2"]["inputs"]
    assert any("not in the graph" in w["why"] for w in rep["warnings"])


def test_the_already_api_path_returns_the_same_report_shape():
    """The bug that made callers KeyError depending on input format."""
    api_in = {"1": {"class_type": "KSampler", "inputs": {}}}
    api, rep = wf.to_api(api_in, OI)
    assert rep["already_api"] is True
    for key in (
        "dropped",
        "warnings",
        "missing_node_types",
        "missing",
        "subgraphs",
        "nodes_in",
        "nodes_out",
    ):
        assert key in rep, f"{key} missing from the already-API report"


def test_a_workflow_that_is_neither_format_says_so():
    with pytest.raises(wf.WorkflowError, match="not a ComfyUI workflow"):
        wf.to_api({"hello": "world"}, OI)


# ------------------------------------------------------------------- validation


def test_validate_finds_unknown_types_missing_inputs_and_dangling_wires():
    api = {
        "1": {"class_type": "Nope", "inputs": {}},
        "2": {"class_type": "KSampler", "inputs": {"seed": 1}},
        "3": {"class_type": "SaveImage", "inputs": {"images": ["99", 0], "filename_prefix": "x"}},
    }
    res = wf.validate(api, OI)
    assert not res["ok"]
    kinds = {p["problem"] for p in res["problems"]}
    assert any("not installed" in k for k in kinds)
    assert any("required input is missing" in k for k in kinds)
    assert any("not in the graph" in k for k in kinds)


def test_validate_passes_a_complete_graph():
    api = {"3": {"class_type": "SaveImage", "inputs": {"images": ["3", 0], "filename_prefix": "x"}}}
    assert wf.validate(api, OI)["ok"]


def test_outputs_finds_the_nodes_that_write_files():
    api = {
        "1": {"class_type": "KSampler", "inputs": {}},
        "2": {"class_type": "SaveImage", "inputs": {}},
    }
    outs = wf.outputs(api, OI)
    assert [o["node"] for o in outs] == ["2"]
    assert wf.outputs({"1": {"class_type": "KSampler", "inputs": {}}}, OI) == [], (
        "a graph with no output node writes nothing"
    )


def test_set_input_on_a_missing_node_names_the_ones_that_exist():
    api = {"1": {"class_type": "KSampler", "inputs": {}}}
    wf.set_input(api, "1", "seed", 42)
    assert api["1"]["inputs"]["seed"] == 42
    with pytest.raises(wf.WorkflowError, match="no node 99"):
        wf.set_input(api, "99", "seed", 1)


def test_find_nodes_by_type_and_title():
    api = {
        "1": {"class_type": "KSampler", "inputs": {}, "_meta": {"title": "sampler"}},
        "2": {"class_type": "SaveImage", "inputs": {}},
    }
    assert [h["node"] for h in wf.find_nodes(api, class_type="SaveImage")] == ["2"]
    assert [h["node"] for h in wf.find_nodes(api, title="sampler")] == ["1"]


# --------------------------------------------------------------------- session


def test_session_round_trips(tmp_path):
    p = tmp_path / "s.json"
    st = sess.new(url="http://x:1", path=str(p))
    st["workflow"] = {"1": {"class_type": "KSampler", "inputs": {}}}
    assert sess.save(st)["saved"] is True
    back = sess.load(str(p))
    assert back["url"] == "http://x:1"
    assert back["workflow"]["1"]["class_type"] == "KSampler"
    assert back["_path"] == str(p)


def test_dry_run_writes_nothing(tmp_path):
    p = tmp_path / "s.json"
    st = sess.new(path=str(p))
    res = sess.save(st, dry_run=True)
    assert res["saved"] is False and res["dry_run"] is True
    assert not p.exists()


def test_a_corrupt_session_recovers_rather_than_wedging_every_command(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    st = sess.load(str(p))
    assert st.get("_recovered") is True and st["workflow"] is None


def test_concurrent_saves_do_not_interleave(tmp_path):
    p = tmp_path / "s.json"

    def writer(n):
        st = sess.new(path=str(p))
        st["workflow"] = {str(i): {"class_type": "KSampler", "inputs": {}} for i in range(n)}
        sess.save(st)

    threads = [threading.Thread(target=writer, args=(i * 7 + 1,)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    with open(p, encoding="utf-8") as fh:
        json.load(fh)  # a torn write would not parse


# --------------------------------------------------------------------- backend


def test_unavailable_names_the_url_and_how_to_start_one():
    err = be.ComfyUnavailable("http://127.0.0.1:9999", "refused")
    msg = str(err)
    assert "http://127.0.0.1:9999" in msg
    assert "COMFYUI_URL" in msg and "main.py" in msg


def test_a_rejected_prompt_is_flattened_into_readable_lines():
    """`node_errors` is nested three deep; agents routinely read the raw
    envelope as an empty dict."""
    err = be.ComfyPromptRejected(
        {
            "error": {"message": "Prompt has no outputs", "details": "check SaveImage"},
            "node_errors": {
                "7": {
                    "class_type": "KSampler",
                    "errors": [
                        {
                            "message": "value not in list",
                            "extra_info": {"input_name": "sampler_name"},
                        }
                    ],
                }
            },
        }
    )
    msg = str(err)
    assert "Prompt has no outputs" in msg
    assert "node 7 (KSampler)" in msg
    assert "value not in list" in msg and "sampler_name" in msg
    assert err.node_errors["7"]["class_type"] == "KSampler"


def test_outputs_of_reads_every_bucket_not_just_images():
    """The bug that makes every video workflow look like it produced nothing."""
    entry = {
        "outputs": {
            "9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]},
            "10": {"gifs": [{"filename": "b.webp", "subfolder": "s", "type": "output"}]},
            "11": {"videos": [{"filename": "c.mp4", "subfolder": "", "type": "output"}]},
            "12": {"audio": [{"filename": "d.flac", "subfolder": "", "type": "output"}]},
            "13": {"text": "not a list — ignored"},
        }
    }
    got = be.outputs_of(entry)
    assert {f["filename"] for f in got} == {"a.png", "b.webp", "c.mp4", "d.flac"}
    assert {f["bucket"] for f in got} == {"images", "gifs", "videos", "audio"}


def test_outputs_of_survives_an_empty_or_odd_entry():
    assert be.outputs_of({}) == []
    assert be.outputs_of({"outputs": {"1": "not a dict"}}) == []
    assert be.outputs_of({"outputs": {"1": {"images": [{"no_filename": 1}]}}}) == []


def test_queue_row_helpers_tolerate_short_rows():
    assert be._qid([1, "abc", {}]) == "abc"
    assert be._qid([1]) is None
    assert be._qid("nonsense") is None
    q = {"queue_pending": [[1, "a"], [2, "b"]]}
    assert be._position(q, "b") == 2
    assert be._position(q, "missing") is None


# ----------------------------------------------------------- run core (no server)


class FakeClient:
    """A ComfyUI that answers from memory — for the parts that are logic, not HTTP."""

    def __init__(self, outputs=None, fail_on=(), drop_prompt_id=False):
        self.outputs = outputs or {}
        self.fail_on = set(fail_on)
        self.drop_prompt_id = drop_prompt_id
        self.submitted = []
        self.fronts = []
        self.extra_data = []
        self.freed = 0
        self.wrote = {}

    def submit(self, graph, front=False, extra_data=None):
        self.submitted.append(graph)
        self.fronts.append(front)
        self.extra_data.append(extra_data)
        if len(self.submitted) - 1 in self.fail_on:
            raise be.ComfyError("window exploded")
        if self.drop_prompt_id:
            return {"number": 1}
        return {"prompt_id": f"pid-{len(self.submitted)}", "number": len(self.submitted)}

    def wait(self, prompt_id, timeout=1800, poll=1.0, on_tick=None):
        return {
            "prompt_id": prompt_id,
            "history": dict(self.outputs),
            "completed": True,
            "status": "success",
            "waited_s": 0.0,
        }

    def free(self, **kw):
        self.freed += 1
        return {"unload_models": True}

    def download(self, filename, dest, subfolder="", kind="output"):
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        data = b"" if filename == "empty.png" else b"\x89PNG\r\n\x1a\n"
        with open(dest, "wb") as fh:
            fh.write(data)
        self.wrote[dest] = data
        return {"path": dest, "bytes": len(data)}


OUT_ENTRY = {
    "outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}
}

# A failed render's history entry, shaped like the real one: the graph that ran,
# the files it wrote before dying, and the status.messages rows that are the
# ONLY place the server records why it died.
ERR_ENTRY = {
    "prompt": {
        "1": {"class_type": "KSampler", "inputs": {"seed": 1}},
        "3": {"class_type": "VAEDecode", "inputs": {}},
    },
    "outputs": {"9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}},
    "status": {
        "status_str": "error",
        "completed": False,
        "messages": [
            ["execution_start", {"prompt_id": "pid-err"}],
            [
                "execution_error",
                {
                    "node_id": "3",
                    "node_type": "VAEDecode",
                    "exception_type": "OutOfMemoryError",
                    "exception_message": "CUDA out of memory",
                    "traceback": ["  frame 1", "  frame 2"],
                },
            ],
        ],
    },
}


def test_submit_and_wait_flattens_the_outputs():
    res = run_core.submit_and_wait(FakeClient(outputs=OUT_ENTRY), {"1": {"class_type": "X"}})
    assert res["prompt_id"] == "pid-1"
    assert res["output_count"] == 1
    assert res["outputs"][0]["filename"] == "a.png"
    assert res["completed"] is True


def test_submit_and_wait_forwards_front_and_extra_data():
    c = FakeClient(outputs=OUT_ENTRY)
    run_core.submit_and_wait(c, {}, front=True, extra_data={"filename": "job1"})
    assert c.fronts == [True]
    assert c.extra_data == [{"filename": "job1"}]
    # The default path sends neither flag — the ordinary render.
    plain = FakeClient(outputs=OUT_ENTRY)
    run_core.submit_and_wait(plain, {})
    assert plain.fronts == [False] and plain.extra_data == [None]


def test_submit_and_wait_without_a_prompt_id_raises():
    with pytest.raises(RuntimeError, match="no prompt_id"):
        run_core.submit_and_wait(FakeClient(drop_prompt_id=True), {})


def test_fetch_verifies_each_file_landed(tmp_path):
    files = [
        {"filename": "a.png", "subfolder": "", "type": "output"},
        {"filename": "empty.png", "subfolder": "", "type": "output"},
    ]
    got = run_core.fetch(FakeClient(), files, str(tmp_path))
    assert got["downloaded"] == 1
    assert got["empty"] == [got["files"][1]["path"]], "a zero-byte file must not count as fetched"
    with open(got["files"][0]["path"], "rb") as fh:
        assert fh.read(4) == b"\x89PNG"


def test_run_windows_keeps_going_when_a_window_fails():
    c = FakeClient(outputs=OUT_ENTRY, fail_on={1})
    seen = []
    res = run_core.run_windows(c, [{}, {}, {}], on_window=seen.append)
    assert res["succeeded"] == 2 and res["failed"] == 1
    assert "ComfyError" in res["results"][1]["error"]
    assert res["results"][1]["ok"] is False
    assert c.freed == 2, "VRAM freed between windows even after a failure"
    assert len(seen) == 3 and seen[1]["label"] == "window 2/3"
    assert len(res["outputs"]) == 2, "the failed window's outputs are absent, the rest present"


def test_run_windows_can_keep_vram_resident():
    c = FakeClient(outputs=OUT_ENTRY)
    res = run_core.run_windows(c, [{}, {}], free_between=False)
    assert res["failed"] == 0 and c.freed == 0


# --------------------------------------------------- backend transport (no server)


def test_a_url_must_be_http_or_https():
    with pytest.raises(ValueError, match="http"):
        be.ComfyUI(url="file:///etc/passwd")
    with pytest.raises(ValueError, match="http"):
        be.ComfyUI(url="ftp://host/path")
    with pytest.raises(ValueError, match="http"):
        be.ComfyUI(url="http://")  # no host
    assert be.ComfyUI(url="http://10.0.0.5:8188").url == "http://10.0.0.5:8188"


def _patch_urlopen(monkeypatch, behaviour):
    calls = []

    def fake(req, timeout=None):
        calls.append((req.get_method(), req.full_url))
        return behaviour(req)

    monkeypatch.setattr("urllib.request.urlopen", fake)
    return calls


def test_an_http_error_surfaces_the_body(monkeypatch):
    exc = urllib.error.HTTPError(
        "http://x/models", 400, "Bad", {}, io.BytesIO(b'{"detail":"nope"}')
    )
    _patch_urlopen(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    with pytest.raises(be.ComfyError, match="HTTP 400"):
        be.ComfyUI().models("checkpoints")


def test_a_rejected_prompt_post_raises_prompt_rejected(monkeypatch):
    body = json.dumps(
        {"error": {"message": "Failed to validate prompt"}, "node_errors": {"3": {}}}
    ).encode()
    exc = urllib.error.HTTPError("http://x/prompt", 400, "Bad", {}, io.BytesIO(body))
    _patch_urlopen(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    with pytest.raises(be.ComfyPromptRejected):
        be.ComfyUI().submit({"1": {"class_type": "X", "inputs": {}}})


def test_a_dead_server_raises_comfy_unavailable(monkeypatch):
    exc = urllib.error.URLError(OSError("connection refused"))
    _patch_urlopen(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    with pytest.raises(be.ComfyUnavailable, match="No ComfyUI at"):
        be.ComfyUI().system_stats()


def test_a_non_json_reply_is_an_error_not_a_crash(monkeypatch):
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(b"<html>bad gateway</html>"))
    with pytest.raises(be.ComfyError, match="did not return JSON"):
        be.ComfyUI().queue()


def test_view_returns_raw_bytes(monkeypatch):
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(b"PNGDATA"))
    assert be.ComfyUI().view("a.png") == b"PNGDATA"


def test_is_up_reflects_reachability(monkeypatch):
    c = be.ComfyUI()
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(b"{}"))
    assert c.is_up() is True
    exc = urllib.error.URLError(OSError("down"))
    _patch_urlopen(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    assert c.is_up() is False


def test_submit_raises_prompt_rejected_when_the_reply_carries_node_errors(monkeypatch):
    reply = json.dumps(
        {"prompt_id": "x", "number": 1, "node_errors": {"3": {"errors": [{"message": "bad"}]}}}
    ).encode()
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(reply))
    with pytest.raises(be.ComfyPromptRejected):
        be.ComfyUI().submit({"1": {"class_type": "X", "inputs": {}}})


def test_wait_times_out_and_says_so(monkeypatch):
    c = be.ComfyUI()
    monkeypatch.setattr(c, "history", lambda pid=None, max_items=None: {})
    with pytest.raises(be.ComfyError, match="still not finished"):
        c.wait("pid", timeout=-1, poll=0)


def test_wait_reports_the_queue_position_through_on_tick(monkeypatch):
    c = be.ComfyUI()
    pages = [{}, {"pid": {"status": {"completed": True}, "outputs": {}}}]
    monkeypatch.setattr(c, "history", lambda pid=None, max_items=None: pages.pop(0))
    q = {"queue_running": [[1, "pid"]], "queue_pending": [[2, "other"], [3, "pid"]]}
    monkeypatch.setattr(c, "queue", lambda: q)
    ticks = []
    done = c.wait("pid", timeout=5, poll=0, on_tick=ticks.append)
    assert done["completed"] is True
    assert ticks[0]["running"] is True and ticks[0]["pending_position"] == 2


def test_download_writes_the_bytes_to_disk(monkeypatch, tmp_path):
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(b"PNGDATA"))
    dest = tmp_path / "a.png"
    res = be.ComfyUI().download("a.png", str(dest))
    assert res["bytes"] == 7 and dest.read_bytes() == b"PNGDATA"


def test_upload_refuses_a_missing_file(tmp_path):
    with pytest.raises(be.ComfyError, match="no such file"):
        be.ComfyUI().upload_image(str(tmp_path / "missing.png"))


# --------------------------------------------------------------- the CLI commands


runner = CliRunner()


def _write_api_graph(path, prefix="cli"):
    graph = {
        "1": {"class_type": "EmptyImage", "inputs": {"width": 64, "height": 64}},
        "2": {
            "class_type": "SaveImage",
            "inputs": {"images": ["1", 0], "filename_prefix": prefix},
        },
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(graph, fh)
    return path


def _seed_session(path, graph):
    st = sess.new(path=str(path))
    st["workflow"] = graph
    sess.save(st)
    return path


def test_the_cli_reports_its_version():
    assert CLI_VERSION in runner.invoke(cl.cli, ["--version"]).output


def test_traps_list_and_one_in_full():
    d = json.loads(runner.invoke(cl.cli, ["--json", "traps"]).output)
    assert d["count"] >= 8 and "control-after-generate" in {t["id"] for t in d["traps"]}
    human = runner.invoke(cl.cli, ["traps", "--id", "control-after-generate"])
    assert human.exit_code == 0 and "control-after-generate" in human.output


def test_an_unknown_trap_id_names_the_known_ones():
    r = runner.invoke(cl.cli, ["traps", "--id", "nope"])
    assert r.exit_code == 1 and "control-after-generate" in r.output


def test_status_reports_session_state_even_with_the_server_down(tmp_path, monkeypatch):
    class Down:
        def __init__(self, **kw):
            self.url = kw.get("url") or "http://x"

        def is_up(self):
            return False

    monkeypatch.setattr(cl, "ComfyUI", Down)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "KSampler", "inputs": {}}})
    d = json.loads(runner.invoke(cl.cli, ["--json", "--session", str(p), "status"]).output)
    assert d["server_up"] is False and d["nodes"] == 1


def test_workflow_set_patches_the_session_and_find_sees_it(tmp_path):
    p = _seed_session(
        tmp_path / "s.json",
        {
            "1": {
                "class_type": "KSampler",
                "inputs": {"seed": 1},
                "_meta": {"title": "sampler"},
            }
        },
    )
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "set", "1", "seed", "42"])
    assert r.exit_code == 0, r.output
    assert sess.load(str(p))["workflow"]["1"]["inputs"]["seed"] == 42
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "--session", str(p), "workflow", "find", "--type", "KSampler"]
        ).output
    )
    assert d["count"] == 1 and d["matches"][0]["title"] == "sampler"


def test_workflow_set_without_a_workflow_says_so(tmp_path):
    r = runner.invoke(
        cl.cli,
        ["--json", "--session", str(tmp_path / "s.json"), "workflow", "set", "1", "seed", "42"],
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_workflow_convert_with_no_server_fails_loudly(tmp_path, monkeypatch):
    class Down:
        def __init__(self, **kw):
            pass

        def object_info(self):
            raise be.ComfyUnavailable("http://127.0.0.1:8188")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    canvas = tmp_path / "c.json"
    canvas.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
    r = runner.invoke(
        cl.cli,
        ["--json", "--session", str(tmp_path / "s.json"), "workflow", "convert", str(canvas)],
    )
    assert r.exit_code == 1 and "No ComfyUI" in r.output


def test_run_queues_the_session_graph_and_records_the_prompt_id(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    dest = tmp_path / "out"
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "--session", str(p), "run", "--download", str(dest)]
        ).output
    )
    assert d["output_count"] == 1
    assert fake.submitted, "the graph was never submitted"
    assert sess.load(str(p))["last_prompt_id"] == d["prompt_id"]
    assert d["download"]["downloaded"] == 1


def test_run_forwards_extra_data_and_rejects_non_json(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "--session", str(p), "run", "--extra-data", '{"filename": "job1"}'],
        ).output
    )
    assert d["output_count"] == 1
    assert fake.extra_data == [{"filename": "job1"}]
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "run", "--extra-data", "{not json"])
    assert r.exit_code == 1 and "--extra-data must be a JSON object" in r.output
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "run", "--extra-data", "[1, 2]"])
    assert r.exit_code == 1 and "JSON object" in r.output


def test_windows_runs_every_graph_frees_between_and_downloads(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g1 = str(_write_api_graph(tmp_path / "w1.json"))
    g2 = str(_write_api_graph(tmp_path / "w2.json"))
    dest = tmp_path / "out"
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "--session",
                str(tmp_path / "s.json"),
                "windows",
                g1,
                g2,
                "--download",
                str(dest),
            ],
        ).output
    )
    assert d["succeeded"] == 2 and d["failed"] == 0
    assert fake.freed == 1, "one free between two windows"
    assert d["download"]["downloaded"] == 2
    assert dest.is_dir()


def test_windows_fails_with_an_exit_code_when_a_window_fails(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY, fail_on={1})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g1 = str(_write_api_graph(tmp_path / "w1.json"))
    g2 = str(_write_api_graph(tmp_path / "w2.json"))
    r = runner.invoke(cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "windows", g1, g2])
    assert r.exit_code == 1
    d = json.loads(r.output)
    assert d["succeeded"] == 1 and d["failed"] == 1


def test_server_features_and_embeddings_reach_the_server(monkeypatch):
    class Up:
        def __init__(self, **kw):
            pass

        def features(self):
            return {"supports_preview_metadata": True}

        def embeddings(self):
            return ["clip_vision", "samdash"]

    monkeypatch.setattr(cl, "ComfyUI", Up)
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "features"]).output)
    assert d["supports_preview_metadata"] is True
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "embeddings"]).output)
    assert d["count"] == 2


def test_server_features_with_no_server_names_the_problem(monkeypatch):
    class Down:
        def __init__(self, **kw):
            pass

        def features(self):
            raise be.ComfyUnavailable("http://127.0.0.1:8188")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    r = runner.invoke(cl.cli, ["--json", "server", "features"])
    assert r.exit_code == 1 and "No ComfyUI" in r.output


# ----------------------------------------------------------------- refine: backend


def _capture_requests(monkeypatch, payload=b"{}"):
    """Fake urlopen, keeping every Request so bodies and headers are checkable."""
    reqs = []

    def fake(req, timeout=None):
        reqs.append(req)
        return io.BytesIO(payload)

    monkeypatch.setattr("urllib.request.urlopen", fake)
    return reqs


def test_submit_sends_front_and_extra_data(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"prompt_id":"p","number":1}')
    c = be.ComfyUI()
    c.submit({"1": {"class_type": "X", "inputs": {}}}, front=True, extra_data={"note": "hi"})
    body = json.loads(reqs[0].data)
    assert body["front"] is True
    assert body["extra_data"] == {"note": "hi"}
    assert body["client_id"] == c.client_id


def test_history_delete_clears_all_or_deletes_named_prompts(monkeypatch):
    """POST /history: {"clear": true} wipes, {"delete": [...]} prunes named ids."""
    reqs = _capture_requests(monkeypatch)
    c = be.ComfyUI()
    assert c.history_delete() == {"clear": True}
    assert c.history_delete(["pid-9", "pid-8"]) == {"delete": ["pid-9", "pid-8"]}
    assert [(r.get_method(), r.full_url) for r in reqs] == [
        ("POST", "http://127.0.0.1:8188/history"),
        ("POST", "http://127.0.0.1:8188/history"),
    ]
    assert json.loads(reqs[0].data) == {"clear": True}
    assert json.loads(reqs[1].data) == {"delete": ["pid-9", "pid-8"]}


def test_upload_image_carries_kind_and_overwrite_false_in_the_multipart_body(monkeypatch, tmp_path):
    reqs = _capture_requests(monkeypatch, payload=b'{"name":"up.png"}')
    f = tmp_path / "up.png"
    f.write_bytes(b"\x89PNG fake")
    be.ComfyUI().upload_image(str(f), kind="temp", overwrite=False)
    body = reqs[0].data
    assert b'name="type"\r\n\r\ntemp\r\n' in body
    assert b'name="overwrite"\r\n\r\nfalse\r\n' in body


def test_the_mutating_endpoints_hit_their_verbs_paths_and_bodies(monkeypatch):
    reqs = _capture_requests(monkeypatch)
    c = be.ComfyUI()
    c.free(unload_models=False)
    c.clear_queue()
    c.cancel("abc")
    c.interrupt()
    assert [(r.get_method(), r.full_url) for r in reqs] == [
        ("POST", "http://127.0.0.1:8188/free"),
        ("POST", "http://127.0.0.1:8188/queue"),
        ("POST", "http://127.0.0.1:8188/queue"),
        ("POST", "http://127.0.0.1:8188/interrupt"),
    ]
    assert json.loads(reqs[0].data) == {"unload_models": False, "free_memory": True}
    assert json.loads(reqs[1].data) == {"clear": True}
    assert json.loads(reqs[2].data) == {"delete": ["abc"]}


def test_history_models_and_object_info_build_their_query_paths(monkeypatch):
    reqs = _capture_requests(monkeypatch)
    c = be.ComfyUI()
    c.history("pid-9")
    c.history(max_items=5)
    c.models("checkpoints")
    c.models()
    c.object_info("KSampler")
    assert [r.full_url for r in reqs] == [
        "http://127.0.0.1:8188/history/pid-9",
        "http://127.0.0.1:8188/history?max_items=5",
        "http://127.0.0.1:8188/models/checkpoints",
        "http://127.0.0.1:8188/models",
        "http://127.0.0.1:8188/object_info/KSampler",
    ]


def test_upload_image_builds_a_multipart_body(monkeypatch, tmp_path):
    reqs = _capture_requests(monkeypatch, payload=b'{"name":"up.png","subfolder":""}')
    f = tmp_path / "up.png"
    f.write_bytes(b"\x89PNG fake")
    c = be.ComfyUI()
    res = c.upload_image(str(f), subfolder="shots")
    assert res["name"] == "up.png"
    req = reqs[0]
    assert req.get_method() == "POST" and req.full_url.endswith("/upload/image")
    boundary = req.headers["Content-type"].split("boundary=")[1].encode()
    body = req.data
    assert b'name="subfolder"\r\n\r\nshots\r\n' in body
    assert b'name="overwrite"\r\n\r\ntrue\r\n' in body
    assert b'filename="up.png"' in body and b"\x89PNG fake" in body
    assert body.startswith(b"--" + boundary) and body.endswith(b"--" + boundary + b"--\r\n")
    # With no subfolder the field is skipped entirely, not sent empty.
    c.upload_image(str(f))
    assert b'name="subfolder"' not in reqs[1].data


# ------------------------------------------------------------------ refine: run.py


def test_run_windows_reports_a_failed_free_instead_of_dying():
    class FreeBlowsUp(FakeClient):
        def free(self, **kw):
            self.freed += 1
            raise be.ComfyError("free exploded")

    res = run_core.run_windows(FreeBlowsUp(outputs=OUT_ENTRY), [{}, {}])
    assert res["succeeded"] == 2 and res["failed"] == 0
    assert "free exploded" in res["results"][0]["warnings"][0]


# ------------------------------------------------- refine: the rest of the CLI


class FakeServer:
    """A ComfyUI answering every CLI read/write from memory."""

    def __init__(self):
        self.url = "http://127.0.0.1:8188"
        self.free_calls = []
        self.cancelled = []
        self.cleared = 0
        self.uploads = []
        self.upload_kwargs = []
        self.mask_uploads = []
        self.history_deleted = []

    def object_info(self):
        return OI

    def system_stats(self):
        return {
            "system": {
                "comfyui_version": "0.34.5",
                "os": "nt",
                "python_version": "3.12.14 (main)",
                "ram_free": 8 * 2**30,
                "argv": ["main.py", "--listen"],
            },
            "devices": [
                {
                    "name": "RTX 3090",
                    "type": "cuda",
                    "vram_total": 24 * 2**30,
                    "vram_free": 6 * 2**30,
                }
            ],
        }

    def features(self):
        return {"supports_preview_metadata": True}

    def embeddings(self):
        return ["clip_vision"]

    def queue(self):
        return {
            "queue_running": [[1, "run-1"]],
            "queue_pending": [[2, "wait-1"], [3, "wait-2"]],
        }

    def cancel(self, pid):
        self.cancelled.append(pid)
        return {"cancelled": pid}

    def clear_queue(self):
        self.cleared += 1
        return {"cleared": True}

    def history(self, prompt_id=None, max_items=None):
        if prompt_id:
            if prompt_id == "pid-9":
                return {"pid-9": OUT_ENTRY}
            if prompt_id == "pid-err":
                return {"pid-err": ERR_ENTRY}
            return {}
        return {
            "pid-9": OUT_ENTRY,
            "pid-8": {"outputs": {}, "status": {"status_str": "success"}},
        }

    def models(self, folder=None):
        return ["a.safetensors", "b.safetensors"] if folder else ["checkpoints", "loras", "vae"]

    def free(self, **kw):
        self.free_calls.append(kw)
        return {"unload_models": kw.get("unload_models", True), "free_memory": True}

    def interrupt(self):
        return {"interrupted": True}

    def upload_image(self, path, subfolder="", overwrite=True, kind="input"):
        self.uploads.append((path, subfolder))
        self.upload_kwargs.append({"kind": kind, "overwrite": overwrite})
        return {"name": os.path.basename(path), "subfolder": subfolder}

    def history_delete(self, prompt_ids=None):
        self.history_deleted.append(list(prompt_ids) if prompt_ids else None)
        return {"delete": list(prompt_ids)} if prompt_ids else {"clear": True}

    def upload_mask(self, path, original_ref, kind="temp"):
        self.mask_uploads.append((path, original_ref, kind))
        return {"name": os.path.basename(path)}

    def logs(self, limit=None):
        return {
            "entries": [
                {"m": "got prompt", "t": 1},
                {"m": "model loaded", "t": 2},
            ][: limit or None]
        }

    def download(self, filename, dest, subfolder="", kind="output"):
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(b"\x89PNG")
        return {"path": dest, "bytes": 4}


def test_queue_list_cancel_and_clear(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "queue", "list"]).output)
    assert d["running_count"] == 1 and d["pending_count"] == 2
    assert d["pending"][1]["position"] == 2
    human = runner.invoke(cl.cli, ["queue", "list"])
    assert human.exit_code == 0 and "run-1" in human.output
    d = json.loads(runner.invoke(cl.cli, ["--json", "queue", "cancel", "wait-1"]).output)
    assert d["cancelled"] == "wait-1" and fake.cancelled == ["wait-1"]
    d = json.loads(runner.invoke(cl.cli, ["--json", "queue", "clear"]).output)
    assert d["cleared"] is True and fake.cleared == 1


def test_history_list_and_outputs_with_download(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "history", "list"]).output)
    assert d["count"] == 2 and d["prompts"][0]["outputs"] == 1
    dest = tmp_path / "out"
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "history", "outputs", "pid-9", "--download", str(dest)]
        ).output
    )
    assert d["output_count"] == 1 and d["download"]["downloaded"] == 1
    assert (dest / "a.png").read_bytes()[:4] == b"\x89PNG"


def test_history_show_surfaces_the_execution_messages_of_a_failed_prompt(monkeypatch):
    """The reason `history show` exists: a failed render gets a history entry,
    and the ONLY place the server says why is that entry's status.messages.
    `list` and `outputs` both hide it."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "history", "show", "pid-err"]).output)
    assert d["status"] == "error" and d["completed"] is False
    assert d["graph_nodes"] == 2
    assert d["output_count"] == 1 and d["outputs"][0]["filename"] == "a.png"
    events = [m["event"] for m in d["messages"]]
    assert events == ["execution_start", "execution_error"]
    err = d["messages"][1]
    assert err["node_id"] == "3" and err["exception_type"] == "OutOfMemoryError"
    assert err["exception_message"] == "CUDA out of memory"
    # An error entry must fail the invocation, so `history show && …` chains stop.
    r = runner.invoke(cl.cli, ["history", "show", "pid-err"])
    assert r.exit_code == 1
    assert "error on node 3 (VAEDecode): OutOfMemoryError: CUDA out of memory" in r.output
    assert "execution_start" in r.output and "[images] a.png" in r.output


def test_history_show_defaults_to_the_session_prompt(monkeypatch, tmp_path):
    """Without an id it reads the session's last_prompt_id — same default as
    `history outputs`, so a `run` failure can be inspected bare-handed."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    st = sess.load(str(p))
    st["last_prompt_id"] = "pid-9"
    sess.save(st)
    d = json.loads(runner.invoke(cl.cli, ["--json", "--session", str(p), "history", "show"]).output)
    assert d["prompt_id"] == "pid-9" and d["status"] == ""
    assert d["completed"] is True, "an entry with no status block counts as finished"
    assert d["graph_nodes"] is None and d["output_count"] == 1
    r = runner.invoke(cl.cli, ["--session", str(p), "history", "show"])
    assert r.exit_code == 0 and "prompt pid-9" in r.output


def test_history_show_graph_writes_the_graph_that_ran(monkeypatch, tmp_path):
    """`--graph` hands back the exact API graph the server ran — re-runnable
    via `run --path`, diffable via `workflow diff`. The graph is written even
    though the failed entry exits 1: a failure is exactly when you need it."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    out = tmp_path / "ran" / "graph.json"
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "history", "show", "pid-err", "--graph", str(out)]).output
    )
    assert d["graph_nodes"] == 2 and d["graph"] == str(out)
    ran = json.loads(out.read_text(encoding="utf-8"))
    assert ran["1"]["class_type"] == "KSampler", "the graph that RAN, not the session's"
    assert (
        "wrote the graph that ran"
        in runner.invoke(cl.cli, ["history", "show", "pid-err", "--graph", str(out)]).output
    )


def test_history_show_refuses_a_graph_when_the_entry_has_none(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    out = tmp_path / "graph.json"
    r = runner.invoke(cl.cli, ["--json", "history", "show", "pid-9", "--graph", str(out)])
    assert r.exit_code == 1 and "carries no graph" in r.output
    assert not out.exists()


def test_history_show_says_so_when_there_is_no_entry_or_no_id(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "history", "show"])
    assert r.exit_code == 1 and "no prompt id given" in r.output
    r = runner.invoke(cl.cli, ["--json", "history", "show", "pid-nobody"])
    assert r.exit_code == 1 and "no history for prompt pid-nobody" in r.output
    assert "queue list" in r.output


def test_history_show_skips_malformed_message_rows(monkeypatch):
    """A status.messages row that is not an [event, data] pair is skipped, not
    a crash — the server has shipped odd rows here before. A pair whose data is
    a bare string becomes a `detail`, and a long message list is truncated with
    a count rather than flooding the terminal."""

    class Odd(be.ComfyUI):
        def __init__(self, **kw):
            pass

        def history(self, prompt_id=None, max_items=None):
            rows = [
                "not-a-pair",
                ["bare-event"],
                ["progress", {"value": 5}],
                ["note", "server said something odd"],
                None,
            ]
            rows += [[f"event-{i}"] for i in range(12)]
            return {
                "pid-odd": {
                    "status": {"status_str": "success", "completed": True, "messages": rows}
                }
            }

    monkeypatch.setattr(cl, "ComfyUI", Odd)
    r = runner.invoke(cl.cli, ["history", "show", "pid-odd"])
    assert r.exit_code == 0
    assert "… and 5 more message(s)" in r.output, "only the first ten lines flood the screen"
    d = json.loads(runner.invoke(cl.cli, ["--json", "history", "show", "pid-odd"]).output)
    events = [m["event"] for m in d["messages"]]
    assert events[:4] == ["bare-event", "progress", "note", "event-0"]
    assert d["messages"][2]["detail"] == "server said something odd"
    assert d["messages"][1]["value"] == 5
    assert d["status"] == "success" and d["completed"] is True


def test_history_clear_wipes_all_or_one_prompt(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "history", "clear", "--id", "pid-9"]).output)
    assert d["deleted"] == ["pid-9"] and fake.history_deleted == [["pid-9"]]
    human = runner.invoke(cl.cli, ["history", "clear", "--id", "pid-9"])
    assert human.exit_code == 0 and "deleted history for pid-9" in human.output
    d = json.loads(runner.invoke(cl.cli, ["--json", "history", "clear"]).output)
    assert d["cleared"] is True and fake.history_deleted[-1] is None
    human = runner.invoke(cl.cli, ["history", "clear"])
    assert human.exit_code == 0 and "history cleared" in human.output


def test_history_clear_without_a_server_fails_loudly(monkeypatch):
    class Down:
        def __init__(self, **kw):
            pass

        def history_delete(self, prompt_ids=None):
            raise be.ComfyUnavailable("http://127.0.0.1:8188")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    r = runner.invoke(cl.cli, ["--json", "history", "clear"])
    assert r.exit_code == 1 and "No ComfyUI" in r.output


def test_history_outputs_falls_back_to_the_session_and_reports_unknowns(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = str(tmp_path / "s.json")
    st = sess.new(path=p)
    st["workflow"] = {"1": {"class_type": "SaveImage", "inputs": {}}}
    st["last_prompt_id"] = "pid-9"
    sess.save(st)
    d = json.loads(runner.invoke(cl.cli, ["--json", "--session", p, "history", "outputs"]).output)
    assert d["prompt_id"] == "pid-9"
    r = runner.invoke(
        cl.cli, ["--json", "--session", str(tmp_path / "none.json"), "history", "outputs"]
    )
    assert r.exit_code == 1 and "history list" in r.output
    r = runner.invoke(cl.cli, ["--json", "history", "outputs", "nope"])
    assert r.exit_code == 1 and "no history for prompt nope" in r.output


def test_assets_upload_and_download(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    src = tmp_path / "in.png"
    src.write_bytes(b"x")
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "assets", "upload", str(src), "--subfolder", "s"]).output
    )
    assert d["name"] == "in.png" and fake.uploads == [(str(src), "s")]
    dest = tmp_path / "o.png"
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "assets", "download", "a.png", str(dest)]).output
    )
    assert d["bytes"] == 4 and dest.read_bytes() == b"\x89PNG"


def test_assets_upload_kind_and_no_overwrite_reach_the_server(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    src = tmp_path / "in.png"
    src.write_bytes(b"x")
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "assets", "upload", str(src), "--kind", "temp", "--no-overwrite"],
        ).output
    )
    assert d["name"] == "in.png"
    assert fake.upload_kwargs == [{"kind": "temp", "overwrite": False}]
    human = runner.invoke(cl.cli, ["assets", "upload", str(src), "--no-overwrite"])
    assert human.exit_code == 0
    assert fake.upload_kwargs[-1] == {"kind": "input", "overwrite": False}


def test_models_lists_folders_and_one_folder(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "models"]).output)
    assert d["count"] == 3 and d["folder"] is None
    d = json.loads(runner.invoke(cl.cli, ["--json", "models", "checkpoints"]).output)
    assert d["folder"] == "checkpoints" and d["count"] == 2


def test_nodes_list_search_schema_and_categories(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "nodes", "list"]).output)
    assert d["count"] == len(OI)
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "nodes", "list", "--category", "sampling"]).output
    )
    assert d["count"] == 1
    d = json.loads(runner.invoke(cl.cli, ["--json", "nodes", "search", "sampler"]).output)
    assert any(h["name"] == "KSampler" for h in d["matches"])
    d = json.loads(runner.invoke(cl.cli, ["--json", "nodes", "categories"]).output)
    cats = {c["category"]: c["nodes"] for c in d["categories"]}
    assert cats == {"sampling": 1, "(none)": len(OI) - 1}
    d = json.loads(runner.invoke(cl.cli, ["--json", "nodes", "schema", "KSampler"]).output)
    seed = next(r for r in d["inputs"] if r["name"] == "seed")
    assert seed["widget"] is True and seed["control_after_generate"] is True
    model = next(r for r in d["inputs"] if r["name"] == "model")
    assert model["widget"] is False
    r = runner.invoke(cl.cli, ["--json", "nodes", "schema", "Nope"])
    assert r.exit_code == 1 and "nodes search Nope" in r.output


def test_workflow_validate_info_and_outputs_over_a_fake_object_info(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(_write_api_graph(tmp_path / "g.json"))
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "validate", "--path", g]).output)
    assert d["ok"] is False and "EmptyImage" in json.dumps(d["problems"])
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "info", "--path", g]).output)
    assert d["nodes"] == 2 and len(d["output_nodes"]) == 1
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "outputs", "--path", g]).output)
    assert d["output_count"] == 1 and d["outputs"][0]["class_type"] == "SaveImage"


def test_workflow_outputs_without_a_workflow_says_so(tmp_path):
    r = runner.invoke(
        cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "workflow", "outputs"]
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_workflow_deps_names_what_is_missing(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    missing = tmp_path / "missing.json"
    missing.write_text(json.dumps(ui([node(1, "FoobarNode", widgets=[1])])), encoding="utf-8")
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "deps", str(missing)]).output)
    assert d["satisfied"] is False and "FoobarNode" in d["missing_node_types"]
    have = tmp_path / "have.json"
    have.write_text(
        json.dumps(ui([node(1, "KSampler", widgets=[7, "fixed", 4, 1.0, "euler", "simple", 1.0])])),
        encoding="utf-8",
    )
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "deps", str(have)]).output)
    assert d["satisfied"] is True and d["subgraphs"] == []


def test_server_free_and_interrupt(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "free"]).output)
    assert d["unload_models"] is True
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "free", "--keep-models"]).output)
    assert d["unload_models"] is False
    assert fake.free_calls[-1] == {"unload_models": False, "free_memory": True}
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "interrupt"]).output)
    assert d["interrupted"] is True


# ------------------------------------------------ refine round 2: iterate & repro


def test_unset_input_removes_the_override():
    g = {"1": {"class_type": "KSampler", "inputs": {"seed": 42, "steps": 4}}}
    wf.unset_input(g, "1", "seed")
    assert "seed" not in g["1"]["inputs"]
    assert g["1"]["inputs"]["steps"] == 4


def test_unset_input_errors_on_missing_node_or_input():
    g = {"1": {"class_type": "KSampler", "inputs": {}}}
    with pytest.raises(wf.WorkflowError, match="no node 2"):
        wf.unset_input(g, "2", "seed")
    with pytest.raises(wf.WorkflowError, match="no input 'seed'"):
        wf.unset_input(g, "1", "seed")


def test_diff_graphs_reports_added_removed_and_changed_inputs():
    before = {
        "1": {"class_type": "KSampler", "inputs": {"seed": 1, "steps": 4}},
        "2": {"class_type": "SaveImage", "inputs": {}},
    }
    after = {
        "1": {"class_type": "KSampler", "inputs": {"seed": 2}},  # steps gone, seed changed
        "3": {"class_type": "SaveImage", "inputs": {}},
    }
    d = wf.diff_graphs(before, after)
    assert d["same"] is False
    assert d["added"] == ["3"] and d["removed"] == ["2"]
    changes = {(c["input"], c["from"], c["to"]) for c in d["changed"][0]["changes"]}
    assert changes == {("seed", 1, 2), ("steps", 4, "(absent)")}


def test_diff_graphs_sees_a_rewire_and_identical_graphs():
    before = {
        "1": {"class_type": "A", "inputs": {"x": ["2", 0]}},
        "2": {"class_type": "B", "inputs": {}},
    }
    after = {
        "1": {"class_type": "A", "inputs": {"x": ["3", 0]}},
        "2": {"class_type": "B", "inputs": {}},
    }
    d = wf.diff_graphs(before, after)
    assert d["changed"][0]["changes"] == [{"input": "x", "from": ["2", 0], "to": ["3", 0]}]
    assert wf.diff_graphs(before, dict(before))["same"] is True
    assert wf.diff_graphs({}, {})["same"] is True


def test_upload_mask_builds_a_multipart_body_with_the_original_ref(monkeypatch, tmp_path):
    reqs = _capture_requests(monkeypatch, payload=b'{"name":"mask.png"}')
    f = tmp_path / "mask.png"
    f.write_bytes(b"\x89PNG fake mask")
    c = be.ComfyUI()
    res = c.upload_mask(str(f), "up.png", kind="temp")
    assert res["name"] == "mask.png"
    req = reqs[0]
    assert req.get_method() == "POST" and req.full_url.endswith("/upload/mask")
    boundary = req.headers["Content-type"].split("boundary=")[1].encode()
    body = req.data
    # JSON, not a bare filename: the server does json.loads(original_ref) and
    # reads ['filename']. Sending "up.png" made that parse raise and the request
    # came back HTTP 500 with an empty body — green here, broken against the
    # real server, until 2026-09-06.
    assert b'name="original_ref"\r\n\r\n{"filename": "up.png"' in body
    assert b'"type": "output"' in body
    assert b'name="type"\r\n\r\ntemp\r\n' in body
    assert b'filename="mask.png"' in body and b"\x89PNG fake mask" in body
    assert body.startswith(b"--" + boundary) and body.endswith(b"--" + boundary + b"--\r\n")


def test_upload_mask_refuses_a_missing_file(tmp_path):
    with pytest.raises(be.ComfyError, match="no such file"):
        be.ComfyUI().upload_mask(str(tmp_path / "nope.png"), "up.png")


def test_logs_hits_internal_logs_and_honours_a_limit(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"entries":[{"m":"hi"}]}')
    c = be.ComfyUI()
    assert c.logs(limit=50) == {"entries": [{"m": "hi"}]}
    assert reqs[0].full_url == "http://127.0.0.1:8188/internal/logs?limit=50"
    c.logs()
    assert reqs[1].full_url == "http://127.0.0.1:8188/internal/logs"


def test_workflow_export_writes_the_patched_session_graph(tmp_path):
    p = _seed_session(
        tmp_path / "s.json",
        {"1": {"class_type": "KSampler", "inputs": {"seed": 42}}},
    )
    out = str(tmp_path / "patched.json")
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "export", "-o", out])
    assert r.exit_code == 0, r.output
    with open(out, encoding="utf-8") as fh:
        assert json.load(fh) == {"1": {"class_type": "KSampler", "inputs": {"seed": 42}}}


def test_workflow_export_without_a_workflow_says_so(tmp_path):
    r = runner.invoke(
        cl.cli,
        ["--json", "--session", str(tmp_path / "s.json"), "workflow", "export", "-o", "x.json"],
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_workflow_diff_compares_the_session_graph_against_a_file(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(_write_api_graph(tmp_path / "g.json", prefix="old"))
    session = _seed_session(tmp_path / "s.json", json.load(open(g, encoding="utf-8")))
    # patch the session, then diff it against the file
    runner.invoke(
        cl.cli,
        ["--json", "--session", str(session), "workflow", "set", "2", "filename_prefix", "new"],
    )
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "--session", str(session), "workflow", "diff", g]).output
    )
    assert d["same"] is False and d["baseline"] == g
    assert d["changed"][0]["changes"] == [{"input": "filename_prefix", "from": "old", "to": "new"}]


def test_workflow_diff_reports_identical_graphs_and_two_files(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(_write_api_graph(tmp_path / "g.json"))
    session = _seed_session(tmp_path / "s.json", json.load(open(g, encoding="utf-8")))
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "--session", str(session), "workflow", "diff", g]).output
    )
    assert d["same"] is True and d["changed"] == []
    g2 = str(_write_api_graph(tmp_path / "g2.json", prefix="other"))
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "diff", g, g2]).output)
    assert d["baseline"] == g and d["changed"][0]["changes"] == [
        {"input": "filename_prefix", "from": "cli", "to": "other"}
    ]


def test_workflow_diff_with_nothing_to_compare_says_so(tmp_path):
    r = runner.invoke(cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "workflow", "diff"])
    assert r.exit_code == 1 and "give a file" in r.output


def test_workflow_diff_needs_a_loaded_graph_for_the_one_path_form(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(_write_api_graph(tmp_path / "g.json"))
    r = runner.invoke(
        cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "workflow", "diff", g]
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_workflow_unset_removes_the_override_from_the_session(tmp_path):
    p = _seed_session(
        tmp_path / "s.json", {"1": {"class_type": "KSampler", "inputs": {"seed": 42}}}
    )
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "unset", "1", "seed"])
    assert r.exit_code == 0, r.output
    assert sess.load(str(p))["workflow"]["1"]["inputs"] == {}


def test_workflow_unset_errors_name_what_exists(tmp_path):
    p = _seed_session(
        tmp_path / "s.json", {"1": {"class_type": "KSampler", "inputs": {"seed": 42}}}
    )
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "unset", "9", "seed"])
    assert r.exit_code == 1 and "no node 9" in r.output
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "unset", "1", "cfg"])
    assert r.exit_code == 1 and "no input 'cfg'" in r.output
    r = runner.invoke(
        cl.cli,
        ["--json", "--session", str(tmp_path / "empty.json"), "workflow", "unset", "1", "cfg"],
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_assets_mask_uploads_with_the_original_ref(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    f = tmp_path / "mask.png"
    f.write_bytes(b"\x89PNG fake mask")
    d = json.loads(runner.invoke(cl.cli, ["--json", "assets", "mask", str(f), "up.png"]).output)
    assert d["name"] == "mask.png"
    assert fake.mask_uploads == [(str(f), "up.png", "temp")]


def test_server_logs_reports_the_recent_lines(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "logs", "--limit", "1"]).output)
    assert d["count"] == 1 and d["entries"][0]["m"] == "got prompt"


# ------------------------------------- refine round 3: the converter's edge paths


def test_load_names_the_missing_file(tmp_path):
    with pytest.raises(wf.WorkflowError, match="no such workflow"):
        wf.load(str(tmp_path / "absent.json"))


def test_dict_style_link_rows_are_understood_too():
    """Newer canvas builds serialise `links` as objects, not positional rows.

    Reading only the list shape converts every such workflow with every input
    silently unwired — the graph then fails validation with a wall of
    "required input is missing" that looks like a schema problem.
    """
    g = {
        "nodes": [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 7}],
            ),
        ],
        "links": [
            {
                "id": 7,
                "origin_id": 4,
                "origin_slot": 0,
                "target_id": 1,
                "target_slot": 0,
                "type": "MODEL",
            }
        ],
    }
    assert wf.link_map(g) == {7: ("4", 0)}, "the dict row was not read"
    api, _ = wf.to_api(g, OI, strict=False)
    assert api["1"]["inputs"]["model"] == ["4", 0]


def test_a_link_whose_origin_node_does_not_exist_is_dropped_and_warned():
    """Link row present, origin node absent — the canvas of a half-deleted graph."""
    g = ui(
        [
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 7}],
            )
        ],
        links=[[7, 77, 0, 1, 0, "MODEL"]],
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "model" not in api["1"]["inputs"]
    assert any("resolves only to" in w["why"] for w in rep["warnings"])


def test_an_input_with_a_link_id_the_map_never_heard_of_is_warned_about():
    g = ui(
        [
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 9}],
            )
        ],
        links=[[7, 4, 0, 1, 0, "MODEL"]],
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "model" not in api["1"]["inputs"]
    assert any("link 9 has no origin" in w["why"] for w in rep["warnings"])


def test_an_input_with_no_link_at_all_is_skipped_quietly():
    """A placeholder input (link: null) is canvas scaffolding, not an error."""
    g = ui(
        [
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": None}],
            )
        ]
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "model" not in api["1"]["inputs"]
    assert rep["warnings"] == [], "a null link is not worth a warning"


def test_a_bypassed_node_with_no_source_warns_instead_of_silently_rewiring():
    """Bypassed node with NO wired input: pass-through has nothing to pass."""
    g = ui(
        [
            node(9, "VAEDecode", mode=4),
            node(
                1,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 2}],
            ),
        ],
        links=[[2, 9, 0, 1, 0, "MODEL"]],
    )
    api, rep = wf.to_api(g, OI, strict=False)
    assert "model" not in api["1"]["inputs"]
    assert any("resolves only to" in w["why"] for w in rep["warnings"])


def test_widgets_serialised_by_name_skip_the_positional_pass():
    """Some packs write `widgets_values` as {name: value} — nothing positional."""
    g = ui([node(1, "KSampler")])
    g["nodes"][0]["widgets_values"] = {"seed": 5, "steps": 3}
    api, _ = wf.to_api(g, OI, strict=False)
    assert api["1"]["inputs"]["seed"] == 5
    assert api["1"]["inputs"]["steps"] == 3


def test_extra_widget_values_are_ignored_but_reported():
    """A frontend-only widget (or pack drift) leaves values the schema never
    declared. Every NAMED input must still land, and the surplus is surfaced."""
    g = ui([node(1, "KSampler", [71177, "randomize", 4, 1.0, "euler", "simple", 1.0, "EXTRA"])])
    api, rep = wf.to_api(g, OI, strict=False)
    assert api["1"]["inputs"]["denoise"] == 1.0
    extra = [w for w in rep["warnings"] if "extra_values" in w]
    assert extra and extra[0]["extra_values"] == 1
    assert "frontend-only widget" in extra[0]["why"]


def test_a_node_title_travels_into_meta():
    """`workflow find --title` only works if conversion kept the title."""
    g = ui([node(1, "KSampler", [1, "fixed", 20, 8.0, "euler", "normal", 1.0], title="hero")])
    api, _ = wf.to_api(g, OI, strict=False)
    assert api["1"]["_meta"]["title"] == "hero"
    assert wf.find_nodes(api, title="hero")[0]["node"] == "1"


def test_find_nodes_sorts_digit_ids_numerically_and_survives_non_digit_ids():
    api = {
        "10": {"class_type": "SaveImage", "inputs": {}},
        "2": {"class_type": "KSampler", "inputs": {}},
        "aux": {"class_type": "SaveImage", "inputs": {}},
    }
    hits = wf.find_nodes(api, class_type="SaveImage")
    assert [h["node"] for h in hits] == ["aux", "10"], (
        "10 and 2 must not sort as strings ('10' < '2'), and 'aux' anchors at 0"
    )


def test_validate_names_an_entry_with_no_class_type():
    res = wf.validate({"1": {"inputs": {}}}, OI)
    assert not res["ok"]
    assert res["problems"] == [{"node": "1", "problem": "no class_type"}]


def test_diff_graphs_reports_a_class_type_change():
    d = wf.diff_graphs(
        {"1": {"class_type": "KSampler", "inputs": {}}},
        {"1": {"class_type": "KSamplerAdvanced", "inputs": {}}},
    )
    assert d["changed"][0]["changes"] == [
        {"input": "(class_type)", "from": "KSampler", "to": "KSamplerAdvanced"}
    ]


# ------------------------------------- refine round 3: backend and session edges


def test_an_http_error_with_a_non_json_body_still_surfaces_the_text(monkeypatch):
    """A proxy's HTML 502 page is the most common 'why is nothing answering'."""
    exc = urllib.error.HTTPError(
        "http://x/models", 502, "Bad Gateway", {}, io.BytesIO(b"<html>gateway exploded</html>")
    )
    _patch_urlopen(monkeypatch, lambda req: (_ for _ in ()).throw(exc))
    with pytest.raises(be.ComfyError, match="HTTP 502.*gateway exploded"):
        be.ComfyUI().models()


def test_an_empty_reply_is_an_empty_mapping_not_a_crash(monkeypatch):
    _patch_urlopen(monkeypatch, lambda req: io.BytesIO(b""))
    assert be.ComfyUI().models() == {}


def test_features_and_embeddings_hit_their_endpoints(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"supports_preview_metadata": true}')
    c = be.ComfyUI()
    assert c.features() == {"supports_preview_metadata": True}
    assert reqs[0].full_url == "http://127.0.0.1:8188/features"
    reqs2 = _capture_requests(monkeypatch, payload=b'["clip_vision"]')
    assert c.embeddings() == ["clip_vision"]
    assert reqs2[0].full_url == "http://127.0.0.1:8188/embeddings"


def test_wait_polls_and_sleeps_without_an_on_tick(monkeypatch):
    """The no-progress-callback path still polls, sleeps, and times out cleanly."""
    c = be.ComfyUI()
    monkeypatch.setattr(c, "history", lambda pid=None, max_items=None: {})
    with pytest.raises(be.ComfyError, match="still not finished"):
        c.wait("pid", timeout=0.2, poll=0)


def test_load_honours_an_explicit_url_over_the_stored_one(tmp_path):
    """`--url` must beat whatever the session file recorded last time."""
    p = tmp_path / "s.json"
    st = sess.new(url="http://stored:1", path=str(p))
    sess.save(st)
    assert sess.load(str(p), url="http://override:2")["url"] == "http://override:2"


# ------------------------------------- refine round 3: the CLI commands themselves


def test_server_status_reports_version_os_and_vram(monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "status"]).output)
    assert d["up"] is True and d["comfyui_version"] == "0.34.5"
    assert d["devices"][0]["vram_free_gb"] == 6.0
    assert d["devices"][0]["vram_total_gb"] == 24.0
    assert d["ram_free_gb"] == 8.0
    human = runner.invoke(cl.cli, ["server", "status"])
    assert human.exit_code == 0
    assert "ComfyUI 0.34.5 on nt" in human.output
    assert "RTX 3090" in human.output and "6.0/24.0 GB" in human.output


def test_a_command_without_json_falls_back_to_the_json_printer(monkeypatch):
    """`emit`'s third branch: no --json, no human rendering — JSON anyway."""
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeServer())
    d = json.loads(runner.invoke(cl.cli, ["server", "features"]).output)
    assert d["supports_preview_metadata"] is True


def test_workflow_convert_takes_a_canvas_loads_the_session_and_writes_a_file(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "canvas.json"
    canvas.write_text(
        json.dumps(
            ui(
                [
                    node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
                    node(
                        1,
                        "KSampler",
                        [71177, "randomize", 4, 1.0, "euler", "simple", 1.0],
                        inputs=[{"name": "model", "link": 7}],
                        title="hero",
                    ),
                    node(
                        2,
                        "SaveImage",
                        ["comfy"],
                        inputs=[{"name": "images", "link": 8}],
                    ),
                    node(3, "VAEDecode"),
                ],
                links=[[7, 4, 0, 1, 0, "MODEL"], [8, 1, 0, 2, 0, "IMAGE"]],
            ),
        ),
        encoding="utf-8",
    )
    out = str(tmp_path / "api.json")
    session = str(tmp_path / "s.json")
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "--session",
                session,
                "workflow",
                "convert",
                str(canvas),
                "-o",
                out,
            ],
        ).output
    )
    assert d["nodes"] == 4 and d["dropped"] == [], "every node has a schema here and is kept"
    assert sess.load(session)["workflow"]["1"]["_meta"]["title"] == "hero"
    with open(out, encoding="utf-8") as fh:
        assert json.load(fh)["2"]["class_type"] == "SaveImage"


def test_run_reports_a_rejected_graph_on_stderr_with_exit_1(tmp_path, monkeypatch):
    fake = FakeClient(fail_on={0})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "run"])
    assert r.exit_code == 1 and "window exploded" in r.output
    assert sess.load(str(p))["last_prompt_id"] == "", "a failed run records no prompt id"


def test_workflow_validate_exits_1_when_the_graph_is_rejectable(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(_write_api_graph(tmp_path / "g.json"))
    r = runner.invoke(cl.cli, ["workflow", "validate", "--path", g])
    assert r.exit_code == 1, "an invalid graph must fail the shell, not just print"
    assert "problem(s)" in r.output and "not installed" in r.output


# ----------------------------------------------------- refine: userdata (server tree)


class FakeUserdataServer:
    """A ComfyUI answering the /userdata CRUD from memory."""

    def __init__(self, **kw):
        self.url = "http://127.0.0.1:8188"
        self.tree = {"user/default/workflows/a.json": b'{"id": "a"}'}
        self.saved = {}
        self.deleted = []
        self.moved = []

    def userdata_list(self, directory="user", recurse=True, full_info=False, in_use=False):
        hits = [p for p in self.tree if p.startswith(directory.strip("/") + "/") or p == directory]
        if full_info:
            return [{"path": p, "size": len(self.tree[p])} for p in sorted(hits)]
        return sorted(hits)

    def userdata_get(self, path):
        p = path.strip("/")
        if p not in self.tree:
            raise be.ComfyError(f"GET /userdata/{p} -> HTTP 404: not found")
        return self.tree[p]

    def userdata_put(self, path, data, overwrite=True):
        p = path.strip("/")
        if p in self.tree and not overwrite:
            raise be.ComfyError(f"POST /userdata/{p} -> HTTP 409: exists")
        self.saved[p] = data
        self.tree[p] = data
        return {"path": p}

    def userdata_delete(self, path):
        p = path.strip("/")
        self.tree.pop(p, None)
        self.deleted.append(p)
        return {"deleted": p}

    def userdata_move(self, path, to, overwrite=True):
        src = path.strip("/")
        dst = to.strip("/")
        if src not in self.tree:
            raise be.ComfyError(f"POST /userdata/{src}/move -> HTTP 404: not found")
        if dst in self.tree and not overwrite:
            raise be.ComfyError(f"POST /userdata/{dst}/move -> HTTP 409: exists")
        self.tree[dst] = self.tree.pop(src)
        self.moved.append((src, dst))
        return {"path": dst}


def test_userdata_list_sends_dir_recurse_and_full_info(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'["user/default/workflows/a.json"]')
    res = be.ComfyUI().userdata_list("user/default/workflows", recurse=False, full_info=True)
    assert res == ["user/default/workflows/a.json"]
    q = urllib.parse.parse_qs(urllib.parse.urlparse(reqs[0].full_url).query)
    assert q["dir"] == ["user/default/workflows"]
    assert q["recurse"] == ["false"] and q["full_info"] == ["true"]


def test_userdata_get_returns_the_raw_bytes(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"id": "a"}')
    blob = be.ComfyUI().userdata_get("user/default/workflows/a.json")
    assert blob == b'{"id": "a"}', "userdata_get must not JSON-decode a canvas"
    assert reqs[0].get_method() == "GET"
    # The route is /userdata/{file} and aiohttp's {file} does not span "/", so a
    # literal slash matches NO route and the server answers 405. It must be
    # percent-encoded into one segment, which is what the frontend does.
    assert "/userdata/user%2Fdefault%2Fworkflows%2Fa.json" in reqs[0].full_url
    assert "/userdata/user/default" not in reqs[0].full_url


def test_userdata_put_sends_bytes_with_the_overwrite_flag(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"path": "user/default/workflows/a.json"}')
    be.ComfyUI().userdata_put("user/default/workflows/a.json", {"id": "a"})
    req = reqs[0]
    assert req.get_method() == "POST" and "overwrite=true" in req.full_url
    assert req.data == b'{"id": "a"}', "a dict is serialised to bytes for the wire"


def test_userdata_delete_uses_the_delete_method(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b"{}")
    be.ComfyUI().userdata_delete("user/default/workflows/a.json")
    assert reqs[0].get_method() == "DELETE"
    # The route is /userdata/{file} and aiohttp's {file} does not span "/", so a
    # literal slash matches NO route and the server answers 405. It must be
    # percent-encoded into one segment, which is what the frontend does.
    assert "/userdata/user%2Fdefault%2Fworkflows%2Fa.json" in reqs[0].full_url
    assert "/userdata/user/default" not in reqs[0].full_url


def test_userdata_move_hits_the_move_route_with_both_segments_encoded(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"path": "user/default/workflows/b.json"}')
    be.ComfyUI().userdata_move("user/default/workflows/a.json", "user/default/workflows/b.json")
    req = reqs[0]
    assert req.get_method() == "POST"
    # Both {file} and {to} are single route matchers: each path's slash is
    # percent-encoded, and the two segments must NOT be confused with each other.
    assert (
        "/userdata/user%2Fdefault%2Fworkflows%2Fa.json"
        "/move/user%2Fdefault%2Fworkflows%2Fb.json" in req.full_url
    )
    assert "overwrite=true" in req.full_url


def test_userdata_move_no_overwrite_flips_the_query_flag(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b"{}")
    be.ComfyUI().userdata_move("a.json", "b.json", overwrite=False)
    assert "overwrite=false" in reqs[0].full_url


def test_userdata_list_reports_the_server_tree(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "userdata", "list", "user/default/workflows"]).output
    )
    assert d["count"] == 1 and d["items"] == ["user/default/workflows/a.json"]


def test_userdata_get_writes_the_bytes_to_out(tmp_path, monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    out = tmp_path / "a.json"
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "userdata", "get", "user/default/workflows/a.json", "--out", str(out)],
        ).output
    )
    assert d["bytes"] == 11
    assert out.read_bytes() == b'{"id": "a"}'


def test_userdata_get_names_a_missing_file_loudly(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["--json", "userdata", "get", "user/default/workflows/nope.json"])
    assert r.exit_code == 1 and "404" in r.output


def test_userdata_put_saves_text_and_overwrite_refuses(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "userdata", "put", "user/default/workflows/b.json", "--text", '{"id": "b"}'],
        ).output
    )
    assert d == {"path": "user/default/workflows/b.json"}
    assert fake.saved["user/default/workflows/b.json"] == b'{"id": "b"}'
    r = runner.invoke(
        cl.cli,
        [
            "--json",
            "userdata",
            "put",
            "user/default/workflows/b.json",
            "--text",
            "x",
            "--no-overwrite",
        ],
    )
    assert r.exit_code == 1 and "409" in r.output


def test_userdata_put_refuses_ambiguous_input(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["--json", "userdata", "put", "p.json"])
    assert r.exit_code == 1 and "exactly one" in r.output
    r = runner.invoke(cl.cli, ["--json", "userdata", "put", "p.json", "a.json", "--text", "x"])
    assert r.exit_code != 0, "FILE plus --text is a usage error, click or us must refuse"
    assert fake.saved == {}, "no write on a bad invocation"


def test_userdata_delete_removes_from_the_server_tree(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "userdata", "delete", "user/default/workflows/a.json"]
        ).output
    )
    assert d == {"deleted": "user/default/workflows/a.json"}
    assert fake.tree == {} and fake.deleted == ["user/default/workflows/a.json"]


def test_userdata_move_renames_in_the_server_tree(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "userdata",
                "move",
                "user/default/workflows/a.json",
                "user/default/workflows/b.json",
            ],
        ).output
    )
    assert d == {"path": "user/default/workflows/b.json"}
    assert fake.moved == [("user/default/workflows/a.json", "user/default/workflows/b.json")]
    assert list(fake.tree) == ["user/default/workflows/b.json"]
    # the bytes travel with the file — a move is not a create-and-drop
    assert fake.tree["user/default/workflows/b.json"] == b'{"id": "a"}'


def test_userdata_move_names_a_missing_source(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(
        cl.cli, ["--json", "userdata", "move", "user/default/workflows/nope.json", "b.json"]
    )
    assert r.exit_code == 1 and "404" in r.output
    assert fake.moved == [], "nothing recorded when the move failed"


def test_userdata_move_no_overwrite_refuses_a_taken_destination(monkeypatch):
    fake = FakeUserdataServer()
    fake.tree["user/default/workflows/b.json"] = b'{"id": "b"}'
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(
        cl.cli,
        [
            "--json",
            "userdata",
            "move",
            "user/default/workflows/a.json",
            "user/default/workflows/b.json",
            "--no-overwrite",
        ],
    )
    assert r.exit_code == 1 and "409" in r.output
    assert fake.tree["user/default/workflows/b.json"] == b'{"id": "b"}', (
        "the refused move must not clobber the destination"
    )


def test_userdata_copy_round_trips_the_bytes_through_the_client(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "userdata",
                "copy",
                "user/default/workflows/a.json",
                "user/default/workflows/a-v2.json",
            ],
        ).output
    )
    assert d == {
        "copied": "user/default/workflows/a.json",
        "to": "user/default/workflows/a-v2.json",
        "bytes": 11,
    }
    # a copy leaves BOTH files, with identical bytes — that is the whole point
    assert fake.tree["user/default/workflows/a.json"] == b'{"id": "a"}'
    assert fake.tree["user/default/workflows/a-v2.json"] == b'{"id": "a"}'
    assert fake.moved == [], "copy must not be a move in disguise"


def test_userdata_copy_falls_over_when_the_source_is_missing(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(
        cl.cli, ["--json", "userdata", "copy", "user/default/workflows/nope.json", "b.json"]
    )
    assert r.exit_code == 1 and "404" in r.output
    assert fake.saved == {}, "a failed read must not write anything"


# ---------------------------------------------- refine round: failure is loud, everywhere


class Dead:
    """A client whose every method raises — the server died mid-session."""

    def __init__(self, **kw):
        pass

    def __getattr__(self, name):
        def raiser(*a, **kw):
            raise be.ComfyError("server exploded")

        return raiser


def test_every_command_fails_loudly_when_the_server_dies(tmp_path, monkeypatch):
    """One dead server, every command: each must exit 1 and SAY WHY, not traceback."""
    monkeypatch.setattr(cl, "ComfyUI", Dead)
    canvas = tmp_path / "c.json"
    canvas.write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
    graph = str(_write_api_graph(tmp_path / "g.json"))
    mask = tmp_path / "m.png"
    mask.write_bytes(b"PNG")
    invocations = [
        ["server", "free"],
        ["server", "interrupt"],
        ["server", "logs"],
        ["nodes", "list"],
        ["nodes", "search", "sampler"],
        ["nodes", "schema", "KSampler"],
        ["nodes", "categories"],
        ["workflow", "deps", str(canvas)],
        ["workflow", "info", "--path", graph],
        ["workflow", "outputs", "--path", graph],
        ["workflow", "validate", "--path", graph],
        ["run", "--path", graph],
        ["queue", "list"],
        ["queue", "cancel", "pid-1"],
        ["queue", "clear"],
        ["history", "list"],
        ["history", "show", "pid-1"],
        ["history", "outputs", "pid-1"],
        ["assets", "mask", str(mask), "photo.png"],
        ["assets", "download", "a.png", str(tmp_path / "out")],
        ["userdata", "get", "a.json"],
        ["userdata", "delete", "a.json"],
        ["userdata", "move", "a.json", "b.json"],
        ["userdata", "copy", "a.json", "b.json"],
        ["models"],
        ["models", "checkpoints"],
    ]
    for args in invocations:
        r = runner.invoke(cl.cli, ["--json", *args])
        assert r.exit_code == 1, f"{' '.join(args)} exited {r.exit_code}: {r.output}"
        assert "server exploded" in r.output, f"{' '.join(args)} hid the failure: {r.output}"


def test_a_missing_baseline_file_is_named_not_swallowed(tmp_path):
    r = runner.invoke(
        cl.cli, ["--json", "workflow", "diff", str(tmp_path / "missing.json"), "also-missing.json"]
    )
    assert r.exit_code == 1 and "error" in r.output


def test_commands_that_need_a_loaded_graph_say_so(tmp_path):
    """run/export with a session that has no workflow must not guess or crash."""
    st = sess.new(path=str(tmp_path / "s.json"))
    sess.save(st)
    for args in (["run"], ["workflow", "export", "-o", str(tmp_path / "x.json")]):
        r = runner.invoke(cl.cli, ["--json", "--session", str(tmp_path / "s.json"), *args])
        assert r.exit_code == 1, args
        assert "no workflow loaded" in r.output, args


def test_dry_run_patches_but_does_not_persist(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "KSampler", "inputs": {"seed": 1}}})
    r = runner.invoke(
        cl.cli,
        ["--json", "--dry-run", "--session", str(p), "workflow", "set", "1", "seed", "42"],
    )
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["session"]["dry_run"] is True and d["session"]["saved"] is False
    assert sess.load(str(p))["workflow"]["1"]["inputs"]["seed"] == 1, (
        "--dry-run must leave the session file untouched"
    )


def test_url_and_timeout_reach_the_client(monkeypatch):
    seen = {}

    class Probe:
        def __init__(self, **kw):
            seen.update(kw)

        def models(self, folder=None):
            return ["a.safetensors"]

    monkeypatch.setattr(cl, "ComfyUI", Probe)
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--url", "http://10.0.0.9:8188", "--timeout", "7", "--json", "models"],
        ).output
    )
    assert seen["url"] == "http://10.0.0.9:8188" and seen["timeout"] == 7
    assert d["count"] == 1


def test_json_flag_after_the_subcommand_wins(monkeypatch):
    class Probe:
        def __init__(self, **kw):
            pass

        def models(self, folder=None):
            return ["a.safetensors"]

    monkeypatch.setattr(cl, "ComfyUI", Probe)
    d = json.loads(runner.invoke(cl.cli, ["models", "--json"]).output)
    assert d["count"] == 1


def test_the_entrypoint_delegates_to_the_cli(monkeypatch):
    seen = {}
    monkeypatch.setattr(cl, "cli", lambda obj=None: seen.setdefault("obj", obj))
    cl.main()
    assert seen["obj"] == {}


# ------------------------------------------------------------- refine round: the REPL


class FakeSkin:
    """A ReplSkin that feeds canned lines and records what the loop did to it."""

    instances = []

    def __init__(self, lines):
        self.lines = list(lines)
        self.banner = False
        self.bye = False
        self.helped = False
        self.errors = []
        FakeSkin.instances.append(self)

    def print_banner(self):
        self.banner = True

    def create_prompt_session(self):
        return None

    def get_input(self, pt, project_name="", modified=False, context=""):
        if not self.lines:
            raise EOFError()
        return self.lines.pop(0)

    def help(self, commands):
        self.helped = True

    def error(self, message):
        self.errors.append(message)

    def print_goodbye(self):
        self.bye = True


def _patch_skin(monkeypatch, lines):
    skin = FakeSkin(lines)
    monkeypatch.setattr("cli_anything.comfyui.utils.repl_skin.ReplSkin", lambda *a, **kw: skin)
    return skin


def test_the_repl_banner_helps_dispatches_and_exits(tmp_path, monkeypatch):
    skin = _patch_skin(monkeypatch, ["", "help", "traps --id nope", "exit"])
    r = runner.invoke(cl.cli, ["--session", str(tmp_path / "s.json")])
    assert r.exit_code == 0, r.output
    assert skin.banner and skin.helped and skin.bye
    assert skin.errors == [], "a SystemExit from die() is a normal REPL answer, not an error"


def test_the_repl_survives_a_crashing_command(tmp_path, monkeypatch):
    skin = _patch_skin(monkeypatch, ["definitely-not-a-command", "exit"])
    r = runner.invoke(cl.cli, ["--session", str(tmp_path / "s.json")])
    assert r.exit_code == 0, r.output
    assert skin.errors, "the failure must be reported through the skin, not vanish"
    assert skin.bye, "and the REPL keeps running afterwards"


@pytest.mark.parametrize("sentinel", [EOFError, KeyboardInterrupt])
def test_the_repl_leaves_on_eof_and_interrupt(tmp_path, monkeypatch, sentinel):
    skin = FakeSkin([])

    def get_input(pt, project_name="", modified=False, context=""):
        raise sentinel()

    skin.get_input = get_input
    monkeypatch.setattr("cli_anything.comfyui.utils.repl_skin.ReplSkin", lambda *a, **kw: skin)
    r = runner.invoke(cl.cli, ["--session", str(tmp_path / "s.json")])
    assert r.exit_code == 0 and skin.bye and not skin.helped


def test_no_subcommand_enters_the_repl(tmp_path, monkeypatch):
    entered = []
    fake_repl = click.Command("repl", callback=lambda: entered.append(True))
    monkeypatch.setattr(cl, "repl", fake_repl)
    r = runner.invoke(cl.cli, [])
    assert r.exit_code == 0, r.output
    assert entered == [True]


# ------------------------------------- refine round 4: the CLI's untested edges
#
# Coverage had 15 statements in comfyui_cli.py that no test had ever executed:
# nearly all of them the "say WHY it failed" paths and the human-readable
# branches. A CLI whose error paths are untested reports failures nobody has
# ever seen — these tests run each one.


def test_server_status_dies_loudly_when_the_server_errors(monkeypatch):
    class Down:
        def __init__(self, **kw):
            pass

        def system_stats(self):
            raise be.ComfyUnavailable("http://127.0.0.1:8188")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    r = runner.invoke(cl.cli, ["--json", "server", "status"])
    assert r.exit_code == 1 and "No ComfyUI" in r.output


def test_server_embeddings_dies_loudly_when_the_server_errors(monkeypatch):
    class Down:
        def __init__(self, **kw):
            pass

        def embeddings(self):
            raise be.ComfyError("GET /embeddings -> HTTP 500: exploded")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    r = runner.invoke(cl.cli, ["--json", "server", "embeddings"])
    assert r.exit_code == 1 and "HTTP 500" in r.output


def test_workflow_convert_reports_drops_warnings_and_writes_the_out_file(monkeypatch, tmp_path):
    """A muted node is dropped, a dangling link warns, and -o lands on disk."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "c.json"
    canvas.write_text(
        json.dumps(
            ui(
                [
                    node(
                        1,
                        "KSampler",
                        [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                        inputs=[{"name": "model", "link": 9}],
                    ),
                    node(4, "Reroute", mode=2),  # muted: dropped without --keep-muted
                ],
                links=[],
            )
        ),
        encoding="utf-8",
    )
    out = str(tmp_path / "api.json")
    human = runner.invoke(
        cl.cli,
        ["--session", str(tmp_path / "s.json"), "workflow", "convert", str(canvas), "-o", out],
    )
    assert human.exit_code == 0, human.output
    assert "dropped node 4 (Reroute)" in human.output
    assert "warning: node 1" in human.output
    assert f"wrote {os.path.abspath(out)}" in human.output
    with open(out, encoding="utf-8") as fh:
        assert json.load(fh)["1"]["class_type"] == "KSampler"


def test_workflow_deps_names_a_subgraph_instead_of_a_missing_pack(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    sg = tmp_path / "sg.json"
    uid = "11111111-2222-3333-4444-555555555555"
    sg.write_text(
        json.dumps(
            {
                "nodes": [node(1, uid)],
                "links": [],
                "definitions": {"subgraphs": [{"id": uid, "name": "my loop"}]},
            }
        ),
        encoding="utf-8",
    )
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "deps", str(sg)]).output)
    assert [s["name"] for s in d["subgraphs"]] == ["my loop"]
    human = runner.invoke(cl.cli, ["workflow", "deps", str(sg)])
    assert human.exit_code == 0 and "subgraph (not expanded): my loop" in human.output


def test_workflow_info_and_outputs_warn_when_nothing_is_produced(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = tmp_path / "g.json"
    g.write_text(
        json.dumps({"1": {"class_type": "KSampler", "inputs": {"seed": 1}}}),
        encoding="utf-8",
    )
    human = runner.invoke(cl.cli, ["workflow", "info", "--path", str(g)])
    assert human.exit_code == 0, human.output
    assert "WARNING: no output node" in human.output
    human = runner.invoke(cl.cli, ["workflow", "outputs", "--path", str(g)])
    assert human.exit_code == 0, human.output
    assert "WARNING: no output node" in human.output


def test_workflow_set_names_a_missing_node(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "KSampler", "inputs": {"seed": 1}}})
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "set", "9", "seed", "1"])
    assert r.exit_code == 1 and "no node 9" in r.output


def test_workflow_diff_prints_added_and_removed_nodes_in_human_output(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    baseline = tmp_path / "base.json"
    baseline.write_text(
        json.dumps(
            {
                "1": {"class_type": "KSampler", "inputs": {"seed": 1}},
                "2": {"class_type": "SaveImage", "inputs": {}},
            }
        ),
        encoding="utf-8",
    )
    session = _seed_session(
        tmp_path / "s.json",
        {
            "1": {"class_type": "KSampler", "inputs": {"seed": 1}},
            "3": {"class_type": "SaveImage", "inputs": {}},
        },
    )
    human = runner.invoke(cl.cli, ["--session", str(session), "workflow", "diff", str(baseline)])
    assert human.exit_code == 0, human.output
    assert "+ node 3" in human.output and "- node 2" in human.output


def test_a_ui_format_file_given_to_path_is_converted_first(monkeypatch, tmp_path):
    """`workflow info --path canvas.json` must handle the UI format, not just API."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "c.json"
    canvas.write_text(
        json.dumps(ui([node(1, "KSampler", [1, "fixed", 20, 8.0, "euler", "normal", 1.0])])),
        encoding="utf-8",
    )
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "workflow", "info", "--path", str(canvas)]).output
    )
    assert d["nodes"] == 1


def test_run_warns_when_the_graph_produced_nothing(tmp_path, monkeypatch):
    fake = FakeClient(outputs={})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    human = runner.invoke(cl.cli, ["--session", str(p), "run"])
    assert human.exit_code == 0, human.output
    assert "WARNING: nothing was produced" in human.output


def test_windows_dies_loudly_when_the_loop_itself_fails(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)

    def explodes(client, graphs, **kw):
        raise be.ComfyError("the queue is wedged")

    monkeypatch.setattr(cl.run_core, "run_windows", explodes)
    g1 = str(_write_api_graph(tmp_path / "w1.json"))
    g2 = str(_write_api_graph(tmp_path / "w2.json"))
    r = runner.invoke(cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "windows", g1, g2])
    assert r.exit_code == 1 and "wedged" in r.output


def test_assets_upload_dies_loudly_when_the_server_refuses(monkeypatch, tmp_path):
    class Refuses:
        def __init__(self, **kw):
            pass

        def upload_image(self, path, subfolder="", overwrite=True, kind="input"):
            raise be.ComfyError("POST /upload/image -> HTTP 500: disk full")

    monkeypatch.setattr(cl, "ComfyUI", Refuses)
    src = tmp_path / "in.png"
    src.write_bytes(b"x")
    r = runner.invoke(cl.cli, ["--json", "assets", "upload", str(src)])
    assert r.exit_code == 1 and "disk full" in r.output


def test_userdata_list_dies_loudly_when_the_server_refuses(monkeypatch):
    class Refuses:
        def __init__(self, **kw):
            pass

        def userdata_list(self, directory="user", recurse=True, full_info=False, in_use=False):
            raise be.ComfyError("GET /userdata -> HTTP 500: exploded")

    monkeypatch.setattr(cl, "ComfyUI", Refuses)
    r = runner.invoke(cl.cli, ["--json", "userdata", "list"])
    assert r.exit_code == 1 and "HTTP 500" in r.output


def test_userdata_get_prints_the_bytes_when_there_is_no_out(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["userdata", "get", "user/default/workflows/a.json"])
    assert r.exit_code == 0, r.output
    assert '{"id": "a"}' in r.output


def test_userdata_put_reads_a_real_file(monkeypatch, tmp_path):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    f = tmp_path / "graph.json"
    payload = b'{"id": "from-file"}'
    f.write_bytes(payload)
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "userdata", "put", "user/default/workflows/f.json", str(f)]
        ).output
    )
    assert d["path"] == "user/default/workflows/f.json"
    assert fake.saved["user/default/workflows/f.json"] == payload


def test_userdata_copy_dies_loudly_when_the_destination_refuses(monkeypatch):
    fake = FakeUserdataServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(
        cl.cli,
        [
            "--json",
            "userdata",
            "copy",
            "user/default/workflows/a.json",
            "user/default/workflows/a.json",
            "--no-overwrite",
        ],
    )
    assert r.exit_code == 1 and "409" in r.output


# ------------------------------------------------------------------ refine: queue wait


def test_wait_and_collect_flattens_outputs_of_a_prompt_it_did_not_submit():
    res = run_core.wait_and_collect(FakeClient(outputs=OUT_ENTRY), "canvas-pid")
    assert res["prompt_id"] == "canvas-pid"
    assert res["output_count"] == 1
    assert res["outputs"][0]["bucket"] == "images"
    assert res["status"] == "success"
    assert res["completed"] is True


def test_queue_wait_reports_a_prompt_queued_elsewhere(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    assert fake.submitted == [], "queue wait must not submit anything"
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "queue", "wait", "canvas-pid"]
        ).output
    )
    assert d["prompt_id"] == "canvas-pid"
    assert d["output_count"] == 1
    assert d["completed"] is True


def test_queue_wait_downloads_every_bucket(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    dest = tmp_path / "out"
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "queue", "wait", "canvas-pid", "--download", str(dest)],
        ).output
    )
    assert d["download"]["downloaded"] == 1
    assert (dest / "a.png").read_bytes() != b""


def test_queue_wait_times_out_with_a_nonzero_exit(monkeypatch):
    class Stuck:
        def __init__(self, **kw):
            pass

        def wait(self, prompt_id, timeout=1800, poll=1.0, on_tick=None):
            raise be.ComfyError(f"prompt {prompt_id} still not finished after {timeout}s.")

    monkeypatch.setattr(cl, "ComfyUI", Stuck)
    r = runner.invoke(cl.cli, ["--json", "queue", "wait", "slow-pid"])
    assert r.exit_code == 1 and "still not finished" in r.output


def test_the_module_entry_point_reaches_main(monkeypatch, capsys):
    """`python -m cli_anything.comfyui` runs the same CLI."""
    monkeypatch.setattr(sys, "argv", ["cli-anything-comfyui", "--help"])
    with pytest.raises(SystemExit) as exc:
        runpy.run_module("cli_anything.comfyui", run_name="__main__")
    assert exc.value.code == 0
    assert "Drive a running ComfyUI" in capsys.readouterr().out


# --------------------------------------- refine round 13: the last dark branches


def test_workflow_convert_without_an_out_file_and_with_no_load(monkeypatch, tmp_path):
    """`workflow convert` with neither -o nor a load: no file is written, the
    human output says nothing about writing, and the session stays untouched."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    canvas = tmp_path / "canvas.json"
    canvas.write_text(
        json.dumps(ui([node(4, "CheckpointLoaderSimple", ["a.safetensors"])])),
        encoding="utf-8",
    )
    session = str(tmp_path / "s.json")
    r = runner.invoke(
        cl.cli,
        ["--session", session, "workflow", "convert", str(canvas), "--no-load"],
    )
    assert r.exit_code == 0
    assert "converted 1 canvas nodes -> 1 API nodes" in r.output
    assert "wrote" not in r.output, "no -o given, so nothing was written anywhere"
    assert not os.path.exists(session), "--no-load must not create a session file"


def test_workflow_set_raw_keeps_the_string_the_user_typed(tmp_path):
    """--raw keeps 'true' a string instead of coercing it to a boolean."""
    p = _seed_session(
        tmp_path / "s.json",
        {"1": {"class_type": "KSampler", "inputs": {"seed": 0}}},
    )
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "--session", str(p), "workflow", "set", "1", "seed", "true", "--raw"],
        ).output
    )
    assert d["value"] == "true" and isinstance(d["value"], str)
    assert sess.load(str(p))["workflow"]["1"]["inputs"]["seed"] == "true"


def test_workflow_validate_passes_cleanly_and_exits_zero(monkeypatch, tmp_path):
    """The happy path: a complete graph validates and the shell exit is 0."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    graph = {
        "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.safetensors"}},
        "2": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["1", 0],
                "seed": 1,
                "steps": 4,
                "cfg": 8.0,
                "sampler_name": "euler",
                "scheduler": "normal",
                "positive": ["1", 0],
                "negative": ["1", 0],
                "latent_image": ["1", 0],
                "denoise": 1.0,
            },
        },
        "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0], "filename_prefix": "x"}},
    }
    g = tmp_path / "g.json"
    g.write_text(json.dumps(graph), encoding="utf-8")
    r = runner.invoke(cl.cli, ["workflow", "validate", "--path", str(g)])
    assert r.exit_code == 0, "a complete graph must not fail the shell"
    assert "3 nodes: valid" in r.output


def test_a_link_row_that_is_neither_shape_is_skipped():
    """A positional row shorter than 5, a dict without `id`, a bare string and a
    None are all junk the canvas may carry; none of them may wedge link_map."""
    m = wf.link_map({"links": [[1, "a", 0, "b", 0, "IMAGE"], {"origin_id": "x"}, "junk", None]})
    assert m == {1: ("a", 0)}


def test_a_bypassed_node_skips_unwired_inputs_and_takes_the_wired_one():
    """A bypassed node passes its FIRST WIRED input through; inputs whose link
    id is dangling or null are skipped on the way, not fatal."""
    g = ui(
        [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(
                5,
                "KSampler",
                [1, "fixed", 20, 8.0, "euler", "normal", 1.0],
                inputs=[{"name": "model", "link": 9}, {"name": "positive", "link": 7}],
                mode=4,
            ),
            node(2, "SaveImage", ["comfy"], inputs=[{"name": "images", "link": 8}]),
        ],
        links=[[7, 4, 0, 5, 1, "CONDITIONING"], [8, 5, 0, 2, 0, "IMAGE"]],
    )
    api, rep = wf.to_api(g, OI)
    assert "5" not in api
    assert api["2"]["inputs"]["images"] == ["4", 0], (
        "the consumer is rewired through the bypassed node's first wired input, "
        "past the input whose link id the map never heard of"
    )
    assert rep["warnings"] == []


def test_a_widget_that_is_also_wired_takes_the_link_and_the_cursor_still_moves():
    """When a schema widget is ALSO wired over a link the wire wins — but the
    positional cursor must still advance past it AND its control_after_generate
    companion, or every later widget lands one slot off."""
    g = ui(
        [
            node(4, "CheckpointLoaderSimple", ["a.safetensors"]),
            node(
                1,
                "KSampler",
                [71177, "randomize", 4, 1.0, "euler", "simple", 1.0],
                inputs=[{"name": "model", "link": 7}, {"name": "seed", "link": 9}],
            ),
            node(2, "SaveImage", ["comfy"], inputs=[{"name": "images", "link": 8}]),
            node(3, "VAEDecode"),
        ],
        links=[[7, 4, 0, 1, 0, "MODEL"], [8, 1, 0, 2, 0, "IMAGE"], [9, 4, 0, 1, 1, "INT"]],
    )
    api, rep = wf.to_api(g, OI)
    assert api["1"]["inputs"]["seed"] == ["4", 0], "the wire wins over the widget value"
    assert api["1"]["inputs"]["steps"] == 4, (
        "the cursor moved past the wired seed AND its phantom control companion"
    )
    assert api["1"]["inputs"]["cfg"] == 1.0
    assert api["1"]["inputs"]["sampler_name"] == "euler"
    assert rep["warnings"] == []


def test_upload_mask_accepts_a_dict_original_ref_and_omits_an_unset_kind(monkeypatch, tmp_path):
    """original_ref may arrive already as the object the server wants (the CLI
    builds it that way for masks taken from a `workflow find` hit), and a kind
    of None sends no `type` form field at all."""
    reqs = _capture_requests(monkeypatch, payload=b'{"name":"mask.png"}')
    f = tmp_path / "m.png"
    f.write_bytes(b"\x89PNG")
    be.ComfyUI().upload_mask(
        str(f),
        {"filename": "up.png", "type": "output", "subfolder": "sub"},
        kind=None,
    )
    body = reqs[0].data
    assert (
        b'name="original_ref"\r\n\r\n{"filename": "up.png", "type": "output", '
        b'"subfolder": "sub"}' in body
    ), "a dict original_ref is passed through, not double-wrapped"
    assert b'name="type"' not in body, "kind=None must not send an empty type field"
    assert b'filename="m.png"' in body


def test_userdata_put_sends_raw_bytes_untouched(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b"{}")
    be.ComfyUI().userdata_put("user/default/workflows/a.bin", b"\x00\x01raw")
    assert reqs[0].data == b"\x00\x01raw", "bytes go to the wire exactly as given"


def test_graph_of_reads_the_positional_history_row():
    """`entry["prompt"]` is [number, prompt_id, graph, extra, outputs_to_execute].

    Treating the field itself as the graph gets a 5-element list, fails an
    isinstance(dict) check, and reports "this entry carries no graph" about an
    entry that plainly has one. Shipped 2026-09-06 and caught against the real
    server, where a finished render's entry["prompt"][2] held the two nodes it
    had just run.
    """
    graph = {
        "1": {"class_type": "EmptyImage", "inputs": {}},
        "2": {"class_type": "SaveImage", "inputs": {}},
    }
    entry = {"prompt": [3, "abc-123", graph, {"client_id": "x"}, ["2"]]}
    assert be.graph_of(entry) == graph


def test_graph_of_accepts_a_bare_dict_too():
    """Nothing promises the row shape forever."""
    graph = {"1": {"class_type": "EmptyImage", "inputs": {}}}
    assert be.graph_of({"prompt": graph}) == graph


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"prompt": None},
        {"prompt": []},
        {"prompt": [1, "id"]},
        {"prompt": [1, "id", "not a dict", {}, []]},
        {"prompt": {}},
        None,
    ],
)
def test_graph_of_returns_none_when_there_really_is_no_graph(entry):
    assert be.graph_of(entry) is None


# ---------------------------------------------------------------- workflow models


class FakeModelsServer:
    """A ComfyUI answering only /models — for the model-availability check."""

    def __init__(self, folders=None, fail_on=None):
        # folder name -> files; `fail_on` lists folders whose listing raises.
        self.folders = folders or {"checkpoints": ["a.safetensors", "b.safetensors"]}
        self.fail_on = set(fail_on or ())
        self.asked = []

    def object_info(self):
        return OI

    def models(self, folder=None):
        self.asked.append(folder)
        if folder is None:
            return list(self.folders)
        if folder in self.fail_on:
            raise be.ComfyError(f"cannot list {folder}")
        return list(self.folders.get(folder, []))


def test_model_refs_finds_the_loader_widget_inputs():
    g = {
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.safetensors"}},
        "1": {
            "class_type": "KSampler",
            "inputs": {"seed": 1, "model": ["4", 0], "cfg": 8.0},
        },
    }
    refs = wf.model_refs(g, OI)
    assert refs == [
        {
            "node": "4",
            "class_type": "CheckpointLoaderSimple",
            "input": "ckpt_name",
            "model": "a.safetensors",
        }
    ], "the seed INT and the wired `model` link are not model files"


def test_model_refs_skips_links_unknown_types_and_wired_name_inputs():
    local_oi = {
        **OI,
        "LoraLoader": {
            "input": {
                "required": {
                    "lora_name": [["a.safetensors"]],
                    "strength": ["FLOAT", {"default": 1.0}],
                }
            }
        },
    }
    g = {
        "1": {"class_type": "LoraLoader", "inputs": {"lora_name": ["4", 0], "strength": 1.0}},
        "9": {"class_type": "DefinitelyNotInstalled", "inputs": {"ckpt_name": "a.safetensors"}},
    }
    assert wf.model_refs(g, local_oi) == [], (
        "a _name input wired over a link, and a node with no schema, are not filename references"
    )


def test_index_models_builds_filename_to_folders():
    fake = FakeModelsServer(
        folders={"checkpoints": ["a.safetensors"], "loras": ["a.safetensors", "r.safetensors"]}
    )
    index = wf.index_models(fake)
    assert index["a.safetensors"] == ["checkpoints", "loras"], "a file may live in several folders"
    assert index["r.safetensors"] == ["loras"]
    assert fake.asked == [None, "checkpoints", "loras"]


def test_index_models_skips_a_folder_that_refuses_to_be_listed():
    fake = FakeModelsServer(
        folders={"checkpoints": ["a.safetensors"], "broken": []}, fail_on={"broken"}
    )
    index = wf.index_models(fake)
    assert index == {"a.safetensors": ["checkpoints"]}


def test_check_models_reports_hits_and_misses():
    fake = FakeModelsServer(folders={"checkpoints": ["a.safetensors"]})
    g = {
        "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "a.safetensors"}},
        "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "gone.safetensors"}},
    }
    res = wf.check_models(fake, g, OI)
    assert res["ok"] is False
    assert res["count"] == 2 and res["missing_count"] == 1
    assert res["missing"][0]["model"] == "gone.safetensors"
    assert res["refs"][0]["installed_in"] == ["checkpoints"]
    assert res["folders_scanned"] == 1


def test_check_models_makes_no_server_calls_when_nothing_names_a_model():
    class Loud:
        def models(self, folder=None):
            raise AssertionError("no model refs — /models must not be polled")

    g = {"2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}
    res = wf.check_models(Loud(), g, OI)
    assert res["ok"] is True and res["count"] == 0 and res["folders_scanned"] == 0


def test_workflow_models_passes_when_every_model_is_installed(monkeypatch, tmp_path):
    fake = FakeModelsServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(tmp_path / "g.json")
    with open(g, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "a.safetensors"},
                }
            },
            fh,
        )
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "models", g]).output)
    assert d["ok"] is True and d["count"] == 1 and d["missing_count"] == 0
    assert d["refs"][0]["installed_in"] == ["checkpoints"]


def test_workflow_models_names_the_missing_file_and_exits_1(monkeypatch, tmp_path):
    fake = FakeModelsServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(tmp_path / "g.json")
    with open(g, "w", encoding="utf-8") as fh:
        json.dump(
            {
                "4": {
                    "class_type": "CheckpointLoaderSimple",
                    "inputs": {"ckpt_name": "gone.safetensors"},
                }
            },
            fh,
        )
    r = runner.invoke(cl.cli, ["--json", "workflow", "models", g])
    assert r.exit_code == 1
    d = json.loads(r.output)
    assert d["missing_count"] == 1 and d["missing"][0]["model"] == "gone.safetensors"


def test_workflow_models_on_a_graph_with_no_loaders_never_polls_folders(monkeypatch, tmp_path):
    class Loud(FakeModelsServer):
        def models(self, folder=None):
            raise AssertionError("no loaders — /models must not be polled")

    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: Loud())
    g = str(tmp_path / "g.json")
    with open(g, "w", encoding="utf-8") as fh:
        json.dump({"2": {"class_type": "SaveImage", "inputs": {"filename_prefix": "x"}}}, fh)
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "models", g]).output)
    assert d["ok"] is True and d["count"] == 0


def test_index_models_accepts_dict_shaped_listings_and_skips_junk_rows():
    """Some servers answer /models with objects, and a listing can carry
    non-string rows. Both shapes are normalised; junk rows are skipped."""

    class Weird:
        def models(self, folder=None):
            if folder is None:
                return {"checkpoints": "described", "loras": "described"}
            if folder == "checkpoints":
                return {"a.safetensors": {"size": 1}}
            return ["a.safetensors", 42, None]

    index = wf.index_models(Weird())
    assert index == {"a.safetensors": ["checkpoints", "loras"]}


def test_workflow_models_dies_loudly_when_the_server_errors(monkeypatch, tmp_path):
    class Down:
        def __init__(self, **kw):
            pass

        def object_info(self):
            raise be.ComfyUnavailable("http://127.0.0.1:8188", "down")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    sess_file = _seed_session(tmp_path / "s.json", {"2": {"class_type": "SaveImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", str(sess_file), "workflow", "models"])
    assert r.exit_code == 1 and "No ComfyUI" in r.output


# ------------------------------------------------------------------ run_sweep


def test_run_sweep_patches_copies_and_leaves_the_original_alone():
    """The whole point over a shell loop of `workflow set` + `run`: the caller's
    graph (the session's) comes out exactly as it went in."""
    c = FakeClient(outputs=OUT_ENTRY)
    api = {"1": {"class_type": "EmptyImage", "inputs": {"width": 64, "height": 64}}}
    variants = [
        {"label": "w64", "set": {"1": {"width": 64}}},
        {"label": "w128", "set": {"1": {"width": 128}}},
    ]
    res = run_core.run_sweep(c, api, variants, free_between=False)
    assert res["succeeded"] == 2 and res["failed"] == 0
    assert [g["1"]["inputs"]["width"] for g in c.submitted] == [64, 128]
    assert api["1"]["inputs"]["width"] == 64, "the caller's graph was mutated"


def test_run_sweep_reports_a_failed_variant_and_keeps_going():
    c = FakeClient(outputs=OUT_ENTRY, fail_on={1})
    res = run_core.run_sweep(c, {}, [{}, {}, {}])
    assert res["succeeded"] == 2 and res["failed"] == 1
    assert res["results"][1]["ok"] is False
    assert "window exploded" in res["results"][1]["error"]
    assert len(res["outputs"]) == 2, "the two good variants still hand back files"
    assert c.freed == 2, "VRAM freed between variants even across a failure"


def test_run_sweep_can_keep_vram_resident():
    c = FakeClient(outputs=OUT_ENTRY)
    res = run_core.run_sweep(c, {}, [{}, {}], free_between=False)
    assert res["succeeded"] == 2 and c.freed == 0


def test_run_sweep_rejects_a_bad_patch_without_spending_a_queue_slot():
    """An unknown node in variant 2 must fail THAT variant only, before any
    submission — a 12-variant sweep must not be aborted by a typo, nor waste a
    render on one."""
    seen = []

    class Note(FakeClient):
        def submit(self, graph, front=False, extra_data=None):
            seen.append(graph)
            return super().submit(graph, front=front, extra_data=extra_data)

    c = Note(outputs=OUT_ENTRY)
    res = run_core.run_sweep(
        c,
        {"1": {"class_type": "X", "inputs": {}}},
        [{"set": {"1": {"seed": 1}}}, {"set": {"99": {"seed": 2}}}],
    )
    assert res["succeeded"] == 1 and res["failed"] == 1
    assert "no node 99" in res["results"][1]["error"]
    assert len(seen) == 1, "the bad variant must never reach the queue"


def test_run_sweep_defaults_a_label_and_reports_it():
    seen = []
    res = run_core.run_sweep(FakeClient(outputs=OUT_ENTRY), {}, [{}, {}], on_result=seen.append)
    assert res["results"][0]["label"] == "variant 1/2"
    assert seen[0]["label"] == "variant 1/2", "on_result gets each variant as it lands"


def test_sweep_zips_the_params_into_one_variant_each(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "--session",
                p,
                "sweep",
                "--param",
                "1.width=64,128",
                "--param",
                "1.height=32,48",
            ],
        ).output
    )
    assert d["succeeded"] == 2 and d["failed"] == 0
    assert [(g["1"]["inputs"]["width"], g["1"]["inputs"]["height"]) for g in fake.submitted] == [
        (64, 32),
        (128, 48),
    ]
    assert d["results"][0]["label"] == "1.width=64 1.height=32"
    st = json.loads(Path(p).read_text())
    assert st["last_prompt_id"] == "pid-2", "the last finished variant updates the session"


def test_sweep_values_are_json_when_they_parse(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--param", "1.batch_size=2,1"])
    assert [g["1"]["inputs"]["batch_size"] for g in fake.submitted] == [2, 1], (
        "2 must be an INT, not the string '2'"
    )


def test_sweep_cross_takes_the_product(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "--session",
                p,
                "sweep",
                "--cross",
                "--param",
                "1.width=64,128",
                "--param",
                "1.height=32,48",
            ],
        ).output
    )
    assert d["variants"] == 4
    assert [(g["1"]["inputs"]["width"], g["1"]["inputs"]["height"]) for g in fake.submitted] == [
        (64, 32),
        (64, 48),
        (128, 32),
        (128, 48),
    ]


def test_sweep_refuses_uneven_param_lists_without_cross(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(
        cl.cli,
        ["--json", "--session", p, "sweep", "--param", "1.width=64,128", "--param", "1.height=32"],
    )
    assert r.exit_code == 1 and "same length" in r.output


@pytest.mark.parametrize(
    "args,expected",
    [
        ([], "nothing to vary"),
        (["--param", "width=64"], "NODE.INPUT"),
        (["--param", "1width=64"], "NODE.INPUT"),
        (["--param", "1.seed="], "empty value"),
    ],
)
def test_sweep_argument_errors_are_loud(tmp_path, args, expected):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", *args])
    assert r.exit_code == 1 and expected in r.output


def test_sweep_plan_that_exists_but_is_not_json_dies(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    plan = tmp_path / "plan.json"
    plan.write_text("{not json", encoding="utf-8")
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--plan", str(plan)])
    assert r.exit_code == 1 and "not valid JSON" in r.output


def test_sweep_plan_file_that_is_missing_fails_loudly(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--plan", "nope.json"])
    assert r.exit_code != 0 and "nope.json" in r.output


def test_sweep_refuses_param_and_plan_together(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"set": {"1": {"width": 1}}}]), encoding="utf-8")
    r = runner.invoke(
        cl.cli, ["--json", "--session", p, "sweep", "--param", "1.width=64", "--plan", str(plan)]
    )
    assert r.exit_code == 1 and "OR --param" in r.output


def test_sweep_plan_file_drives_explicit_variants(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            [
                {"label": "tall", "set": {"1": {"width": 64, "height": 128}}},
                {"set": {"1": {"width": 128}}},
            ]
        ),
        encoding="utf-8",
    )
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--plan", str(plan)]).output
    )
    assert d["succeeded"] == 2
    assert d["results"][0]["label"] == "tall"
    assert d["results"][1]["label"] == "variant 2/2", "an unlabelled plan variant gets a default"
    assert fake.submitted[0]["1"]["inputs"]["height"] == 128


def test_sweep_with_a_bad_plan_shape_dies(tmp_path):
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    plan = tmp_path / "plan.json"
    plan.write_text(json.dumps([{"label": "no set"}]), encoding="utf-8")
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--plan", str(plan)])
    assert r.exit_code == 1 and "'set'" in r.output


def test_sweep_exits_1_when_a_variant_fails(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY, fail_on={1})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--param", "1.width=64,128,256"])
    assert r.exit_code == 1
    d = json.loads(r.output)
    assert d["succeeded"] == 2 and d["failed"] == 1


def test_sweep_downloads_every_produced_file(tmp_path, monkeypatch):
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    dest = tmp_path / "out"
    d = json.loads(
        runner.invoke(
            cl.cli,
            [
                "--json",
                "--session",
                p,
                "sweep",
                "--param",
                "1.width=64,128",
                "--download",
                str(dest),
            ],
        ).output
    )
    assert d["download"]["downloaded"] == 2 and dest.is_dir()
    assert fake.freed == 1, "VRAM freed between the two variants"


def test_sweep_on_a_bad_patch_fails_that_variant_and_exits_1(tmp_path, monkeypatch):
    """The typo case: no queue slot spent, exit 1, the error names the node."""
    fake = FakeClient(outputs=OUT_ENTRY)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {"1": {"class_type": "EmptyImage", "inputs": {}}})
    r = runner.invoke(cl.cli, ["--json", "--session", p, "sweep", "--param", "99.width=1,2"])
    assert r.exit_code == 1
    d = json.loads(r.output)
    assert d["failed"] == 2 and "no node 99" in d["results"][0]["error"]
    assert fake.submitted == [], "nothing was queued"


# ----------------------------------------------------------------------- review
#
# review/core: contact sheets from produced images, frame sampling from
# produced video. The sheet tests need Pillow (an optional extra); the frame
# tests fake the ffmpeg/ffprobe binaries so they need no ffmpeg on PATH.


import types  # noqa: E402 - review section only

from cli_anything.comfyui.core import review as review_core  # noqa: E402


def _pillow_available() -> bool:
    try:
        import PIL  # noqa: F401

        return True
    except ImportError:
        return False


#: Only the contact-sheet tests genuinely consume Pillow (composing real PNGs
#: and opening the result). Everything else here fakes ffmpeg/ffprobe or tests
#: pure helpers, and must run with or without the optional extra. A module-level
#: importorskip here once collapsed the whole suite to 0 collected, which pytest
#: reports as exit 5 — a red CI job where nothing ran at all.
needs_pillow = pytest.mark.skipif(
    not _pillow_available(),
    reason="needs Pillow (optional extra: pip install 'cli-anything-comfyui[review]')",
)


def _png(path, color=(200, 10, 10), size=(64, 64)):
    from PIL import Image

    Image.new("RGB", size, color).save(path)
    return str(path)


def test_is_image_and_is_video_are_extension_truth():
    assert review_core.is_image("a.png") and review_core.is_image("B.JPG")
    assert review_core.is_image("dir/sub/e.jpg") and not review_core.is_image("a.mp4")
    assert not review_core.is_image("weird") and not review_core.is_image("a")
    assert review_core.is_video("film.mp4") and not review_core.is_video("a.png")
    # gifs ride in both buckets: sheets show their first frame, frames samples them
    assert review_core.is_image("an.gif") and review_core.is_video("an.gif")


@needs_pillow
def test_images_in_dir_sorts_and_ignores_everything_else(tmp_path):
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    (tmp_path / "b.png").write_bytes(b"x")
    assert _png(tmp_path / "a.jpg")
    sub = tmp_path / "sub"
    sub.mkdir()
    assert _png(sub / "c.png")
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "film.mp4").write_bytes(b"x")
    hits = review_core.images_in_dir(tmp_path)
    assert [os.path.basename(p) for p in hits] == ["a.jpg", "b.png", "c.png"]
    with pytest.raises(ComfyError, match="not a directory"):
        review_core.images_in_dir(tmp_path / "nope")


@needs_pillow
def test_make_sheet_composes_a_grid_and_reports_what_it_made(tmp_path):
    paths = [
        _png(tmp_path / "1.png", (255, 0, 0)),
        _png(tmp_path / "2.png", (0, 255, 0)),
        _png(tmp_path / "3.png", (0, 0, 255)),
    ]
    out = tmp_path / "sheet.png"
    d = review_core.make_sheet(paths, str(out), cols=2, thumb=64)
    assert d["tiles"] == 3 and d["rows"] == 2 and d["cols"] == 2
    assert d["width"] == 2 * 64 + 3 * 6  # padding default
    assert d["height"] == d["width"] and d["bytes"] > 0 and d["failed"] == []
    from PIL import Image

    im = Image.open(str(out))
    assert im.size == (d["width"], d["height"])


@needs_pillow
def test_make_sheet_skips_unreadable_files_but_not_when_nothing_reads(tmp_path):
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    good = _png(tmp_path / "good.png")
    (tmp_path / "broken.png").write_bytes(b"not really a png")
    d = review_core.make_sheet(
        [good, str(tmp_path / "broken.png"), str(tmp_path / "gone.png")],
        str(tmp_path / "s.png"),
        thumb=32,
    )
    assert d["tiles"] == 1
    assert {f["path"] for f in d["failed"]} == {
        str(tmp_path / "broken.png"),
        str(tmp_path / "gone.png"),
    }
    with pytest.raises(ComfyError, match="no readable image"):
        review_core.make_sheet([str(tmp_path / "broken.png")], str(tmp_path / "s.png"))
    with pytest.raises(ComfyError):
        review_core.make_sheet([], str(tmp_path / "s.png"))


@needs_pillow
def test_make_sheet_rejects_nonsense_argument_values(tmp_path):
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    p = _png(tmp_path / "a.png")
    with pytest.raises(ComfyError, match="cols"):
        review_core.make_sheet([p], str(tmp_path / "s.png"), cols=0)
    with pytest.raises(ComfyError, match="thumb"):
        review_core.make_sheet([p], str(tmp_path / "s.png"), thumb=4)


def test_make_sheet_without_pillow_says_what_to_install(tmp_path, monkeypatch):
    """Pillow ships as an optional extra; the refusal must name the fix, not
    fall over with an ImportError."""
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    monkeypatch.setitem(sys.modules, "PIL", None)
    with pytest.raises(ComfyError, match=r"pip install 'cli-anything-comfyui\[review\]'"):
        review_core.make_sheet([str(tmp_path / "a.png")], str(tmp_path / "s.png"))


def test_fetch_images_downloads_only_the_image_bucket(tmp_path, monkeypatch):
    """A prompt's history mixes buckets; the sheet is built from the images,
    and the video would be dead weight in the scratch dir."""
    fake = FakeClient()
    files = [
        {"filename": "a.png", "subfolder": "", "type": "output"},
        {"filename": "film.mp4", "subfolder": "", "type": "output"},
        {"filename": "clip.gif", "subfolder": "", "type": "temp"},
    ]
    d = review_core.fetch_images(fake, files, str(tmp_path / "scratch"))
    assert [g["filename"] for g in d["files"]] == ["a.png", "clip.gif"]
    assert d["downloaded"] == 2
    assert "film.mp4" not in fake.wrote, "video never fetched for a sheet"


def test_sample_frames_seeks_evenly_and_keeps_going_after_one_failure(tmp_path, monkeypatch):
    """The windows rule, inside ffmpeg: frame 5 of 8 failing must not lose the
    other seven."""
    video = tmp_path / "film.mp4"
    video.write_bytes(b"container")

    def fake_run(cmd, capture_output=None, text=None):
        bin_name = os.path.basename(cmd[0])
        if bin_name == "ffprobe":
            return types.SimpleNamespace(stdout="1.0\n", stderr="")
        target = cmd[-1]
        index = int(os.path.basename(target).split("-")[-1].split(".")[0])
        if index == 5:
            return types.SimpleNamespace(returncode=1, stderr="decode error here")
        with open(target, "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(review_core, "subprocess", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(
        review_core, "shutil", types.SimpleNamespace(which=lambda b: f"/usr/bin/{b}")
    )
    d = review_core.sample_frames(str(video), count=8)
    assert d["video"] == str(video) and d["duration_s"] == 1.0 and d["count"] == 8
    assert len(d["frames"]) == 7
    assert [os.path.basename(f) for f in d["frames"]][:3] == [
        "frame-0000.png",
        "frame-0001.png",
        "frame-0002.png",
    ]
    assert d["failed"] == [{"at_s": 0.6875, "error": "decode error here"}]


def test_sample_frames_names_its_needs_when_ffmpeg_is_absent(tmp_path, monkeypatch):
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    video = tmp_path / "film.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(review_core, "shutil", types.SimpleNamespace(which=lambda b: None))
    with pytest.raises(ComfyError, match=r"ffmpeg and needs .* on PATH"):
        review_core.sample_frames(str(video))


def test_sample_frames_rejects_bad_counts_and_missing_files(tmp_path):
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    with pytest.raises(ComfyError, match="count must be at least 1"):
        review_core.sample_frames("anything.mp4", count=0)
    with pytest.raises(ComfyError, match="no such file"):
        review_core.sample_frames(str(tmp_path / "gone.mp4"))


def test_sample_frames_reports_an_unprobeable_file(tmp_path, monkeypatch):
    """A file in the video bucket that ffprobe cannot read a duration from is
    refused with the probe's stderr, not a bare ValueError."""
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    video = tmp_path / "junk.mp4"
    video.write_bytes(b"this is a text file with a video extension")

    def fake_run(cmd, capture_output=None, text=None):
        return types.SimpleNamespace(stdout="not-a-number\n", stderr="Invalid data\n")

    monkeypatch.setattr(review_core, "subprocess", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(
        review_core, "shutil", types.SimpleNamespace(which=lambda b: f"/usr/bin/{b}")
    )
    with pytest.raises(ComfyError, match=r"duration from .*Invalid data"):
        review_core.sample_frames(str(video))


class ReviewServer:
    """A ComfyUI whose history entry references REAL pngs on disk, so the
    finished sheet is a thing Pillow can open."""

    def __init__(self, files):
        self.files = files
        self.downloaded = []

    def history(self, pid=None, max_items=None):
        return (
            {
                "pid-review": {
                    "outputs": {
                        "9": {
                            "images": [
                                {"filename": "r1.png", "subfolder": "", "type": "output"},
                                {"filename": "r2.png", "subfolder": "", "type": "output"},
                                {"filename": "film.mp4", "subfolder": "", "type": "output"},
                            ]
                        }
                    }
                }
            }
            if pid == "pid-review"
            else {}
        )

    def download(self, filename, dest, subfolder="", kind="output"):
        os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
        with open(dest, "wb") as fh:
            fh.write(self.files[filename])
        self.downloaded.append(filename)
        return {"path": dest, "bytes": len(self.files[filename])}


@needs_pillow
def test_review_contact_from_a_prompt_fetches_images_and_names_the_sheet(tmp_path, monkeypatch):
    """The sheet from a history entry: image buckets fetched, the video bucket
    untouched, and the default name carried over the prompt id."""
    files = {}
    for name, color in [("r1.png", (255, 0, 0)), ("r2.png", (0, 0, 255))]:
        p = tmp_path / name
        _png(p, color)
        files[name] = p.read_bytes()
    fake = ReviewServer(files)
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        d = json.loads(runner.invoke(cl.cli, ["--json", "review", "contact", "pid-review"]).output)
    finally:
        os.chdir(cwd)
    assert d["origin"] == "pid-review" and d["image_count"] == 2 and d["tiles"] == 2
    assert d["downloaded"] == 2
    assert fake.downloaded == ["r1.png", "r2.png"], "the video bucket is never fetched"
    assert d["out"].endswith("contact-pid-review.png")
    from PIL import Image

    assert Image.open(d["out"]).size == (d["width"], d["height"])


@needs_pillow
def test_review_contact_from_a_local_directory(tmp_path):
    _png(tmp_path / "a.png", (255, 0, 0))
    _png(tmp_path / "b.png", (0, 255, 0))
    (tmp_path / "ignored.txt").write_text("x")
    out = tmp_path / "my.png"
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "review", "contact", "--from", str(tmp_path), "-o", str(out)],
        ).output
    )
    assert d["origin"] == str(tmp_path) and d["image_count"] == 2 and d["tiles"] == 2
    assert d["out"] == str(out) and out.exists()


def test_review_contact_failure_paths_exit_1(tmp_path, monkeypatch):

    fake = ReviewServer({})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["review", "contact", "pid-unknown"])
    assert r.exit_code == 1 and "no history for prompt pid-unknown" in r.output
    r = runner.invoke(cl.cli, ["review", "contact"])
    assert r.exit_code == 1 and "give a prompt id" in r.output
    r = runner.invoke(cl.cli, ["review", "contact", "--from", str(tmp_path)])
    if _pillow_available():
        assert r.exit_code == 1 and "no readable image" in r.output, (
            "a directory of nothing must not print an empty sheet"
        )
    else:
        # Without the optional extra the Pillow refusal precedes the
        # empty-directory check; the invocation must still fail loudly,
        # naming the fix.
        assert r.exit_code == 1 and "review needs Pillow" in r.output


@needs_pillow
def test_review_frames_composes_sampled_frames(tmp_path, monkeypatch):
    """CLI path: ffmpeg faked at the same seam as the core test, real Pillow
    composition on top."""
    video = tmp_path / "film.mp4"
    video.write_bytes(b"container")

    def fake_run(cmd, capture_output=None, text=None):
        if os.path.basename(cmd[0]) == "ffprobe":
            return types.SimpleNamespace(stdout="2.0\n", stderr="")
        _png(cmd[-1], size=(32, 32))
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(review_core, "subprocess", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(
        review_core, "shutil", types.SimpleNamespace(which=lambda b: f"/usr/bin/{b}")
    )
    out = tmp_path / "strip.png"
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "review", "frames", str(video), "--count", "4", "-o", str(out)],
        ).output
    )
    assert d["tiles"] == 4 and d["duration_s"] == 2.0 and d["out"] == str(out)
    assert d["frame_failures"] == [] and out.exists()
    # the default name is derived from the video's
    d2 = json.loads(
        runner.invoke(cl.cli, ["--json", "review", "frames", str(video), "--count", "2"]).output
    )
    assert d2["out"].endswith("frames-film.png")


def test_review_frames_exits_1_before_wasting_a_queue_slot(tmp_path, monkeypatch):

    r = runner.invoke(cl.cli, ["--json", "review", "frames", str(tmp_path / "gone.mp4")])
    assert r.exit_code == 1 and "no such file" in r.output
    monkeypatch.setattr(review_core, "shutil", types.SimpleNamespace(which=lambda b: None))
    video = tmp_path / "film.mp4"
    video.write_bytes(b"x")
    r = runner.invoke(cl.cli, ["--json", "review", "frames", str(video)])
    assert r.exit_code == 1 and "ffmpeg" in r.output


def test_sample_frames_all_frames_failing_is_an_error(tmp_path, monkeypatch):
    """If ffmpeg cannot read a single frame from the container, that is a
    refusal with the reasons, not an empty frame list."""
    from cli_anything.comfyui.utils.comfyui_backend import ComfyError

    video = tmp_path / "film.mp4"
    video.write_bytes(b"container")

    def fake_run(cmd, capture_output=None, text=None):
        if os.path.basename(cmd[0]) == "ffprobe":
            return types.SimpleNamespace(stdout="1.0\n", stderr="")
        return types.SimpleNamespace(returncode=1, stderr="cannot decode\n")

    monkeypatch.setattr(review_core, "subprocess", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(
        review_core, "shutil", types.SimpleNamespace(which=lambda b: f"/usr/bin/{b}")
    )
    with pytest.raises(ComfyError, match="extracted no frames from .*cannot decode"):
        review_core.sample_frames(str(video))


def test_sample_frames_guards_dash_prefixed_video_paths(tmp_path, monkeypatch):
    """A relative video name starting with `-` must reach ffprobe/ffmpeg as
    `./name`, never as something that reads like an option."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "-i.mp4").write_bytes(b"container")
    seen = []

    def fake_run(cmd, capture_output=None, text=None):
        seen.append(list(cmd))
        if os.path.basename(cmd[0]) == "ffprobe":
            return types.SimpleNamespace(stdout="1.0\n", stderr="")
        with open(cmd[-1], "wb") as fh:
            fh.write(b"\x89PNG\r\n\x1a\n")
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(review_core, "subprocess", types.SimpleNamespace(run=fake_run))
    monkeypatch.setattr(
        review_core, "shutil", types.SimpleNamespace(which=lambda b: f"/usr/bin/{b}")
    )
    d = review_core.sample_frames("-i.mp4", count=1)
    assert d["count"] == 1 and len(d["frames"]) == 1
    probe_cmd, ffmpeg_cmd = seen
    guarded = os.path.join(".", "-i.mp4")
    assert probe_cmd[-1] == guarded
    assert ffmpeg_cmd[ffmpeg_cmd.index("-i") + 1] == guarded
    assert "--" not in probe_cmd + ffmpeg_cmd


# ----------------------------------------------------------------- topology


def _chain_api():
    """A canonical small render graph, plus a preview chain that goes nowhere.

    Layers: 5, 6 (sources) -> 3 (KSampler) -> 8 (VAEDecode) -> 9 (SaveImage).
    Node 11 is a second KSampler that produces pixels nothing consumes, and
    node 5's latent feeds only it — exactly what a canvas looks like after a
    final edit made the preview chain redundant.
    """
    return {
        "6": {"class_type": "CheckpointLoaderSimple", "inputs": {}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 512}},
        "3": {"class_type": "KSampler", "inputs": {"model": ["6", 0], "seed": 42}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["6", 1]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0]}},
        "11": {"class_type": "KSampler", "inputs": {"model": ["6", 0], "seed": 7}},
    }


def test_edge_map_collects_only_real_wires():
    api = _chain_api()
    wires = wf.edge_map(api)
    assert ("model", "6", 0) in wires["3"]
    assert ("samples", "3", 0) in wires["8"]
    # a widget value that happens to be a flat list of two scalars must not
    # become a wire just because len == 2
    api_widget = {
        "1": {"class_type": "KSampler", "inputs": {"sampler_name": ["euler", "dpmpp_2m"]}},
        "2": {"class_type": "VAEDecode", "inputs": {}},
    }
    assert wf.edge_map(api_widget) == {}, "a widget tuple must not read as a wire"
    # and a wire to a node NOT in the graph is not an edge of this graph
    dangling = {"1": {"class_type": "KSampler", "inputs": {"model": ["99", 0], "seed": 1}}}
    assert wf.edge_map(dangling) == {}


def test_edge_map_accepts_integer_node_links():
    api = {
        "1": {"class_type": "EmptyImage", "inputs": {}},
        "2": {"class_type": "SaveImage", "inputs": {"images": [1, 0]}},
    }
    assert wf.edge_map(api) == {"2": [("images", "1", 0)]}


def test_topo_layers_orders_sources_before_consumers():
    layers = wf.topo_layers(_chain_api())
    flat = [nid for layer in layers for nid in layer]
    assert flat.index("6") < flat.index("3") < flat.index("8") < flat.index("9")
    # independent sources share the first layer
    assert layers[0] == ["5", "6"]
    assert layers[-1] == ["9"]
    # ids sort the stable way: numerically, not lexically
    assert layers[2] == ["8"]


def test_topo_layers_of_an_empty_graph_is_an_empty_list():
    assert wf.topo_layers({}) == []


def test_topo_layers_names_every_node_stuck_in_a_cycle():
    api = {
        "1": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "seed": 1}},
        "2": {"class_type": "VAEDecode", "inputs": {"samples": ["1", 0], "vae": ["1", 1]}},
        "3": {"class_type": "SaveImage", "inputs": {"images": ["2", 0]}},
    }
    with pytest.raises(wf.WorkflowError) as err:
        wf.topo_layers(api)
    assert "cycle" in str(err.value) and "1" in str(err.value) and "2" in str(err.value)
    # node 3 consumes a member of the cycle, so it never gets its last input
    # either — the message is honest: ALL of them cannot be layered
    assert "3" in str(err.value)


def test_topo_layers_flags_a_self_loop():
    api = {"1": {"class_type": "KSampler", "inputs": {"model": ["1", 0], "seed": 1}}}
    with pytest.raises(wf.WorkflowError, match="cycle"):
        wf.topo_layers(api)


def test_dead_nodes_names_the_branch_nothing_consumes():
    dead = wf.dead_nodes(_chain_api(), OI)
    assert [o["node"] for o in dead["orphans"]] == ["5", "11"], "sorted the stable way"
    assert {o["node"] for o in dead["orphans"]} == {"5", "11"}
    assert [o["node"] for o in dead["output_nodes"]] == ["9"]
    live_ids = {o["node"] for o in dead["live"]}
    assert live_ids == {"3", "6", "8", "9"}


def test_dead_nodes_returns_an_empty_orphan_set_for_a_trim_graph():
    api = {k: v for k, v in _chain_api().items() if k not in ("5", "11")}
    dead = wf.dead_nodes(api, OI)
    assert dead["orphans"] == [] and dead["live"]
    assert [o["node"] for o in dead["output_nodes"]] == ["9"]


def test_dead_nodes_holds_everything_orphaned_when_no_output_exists():
    api = {k: v for k, v in _chain_api().items() if k != "9"}
    dead = wf.dead_nodes(api, OI)
    assert dead["output_nodes"] == []
    assert {o["node"] for o in dead["orphans"]} == set(api), (
        "nothing can reach an output that does not exist"
    )


# -------------------------------------------------- topology over the CLI


def test_workflow_graph_renders_layers_wires_and_dead_marks(tmp_path, monkeypatch):
    """Against the session graph, human output groups nodes into layers."""
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", _chain_api())
    r = runner.invoke(cl.cli, ["--session", str(p), "workflow", "graph"])
    assert r.exit_code == 0, r.output
    lines = r.output.splitlines()
    assert "6 nodes in 4 layer(s), 1 output node(s), 2 dead node(s)" in lines[0]
    assert "layer 0" in r.output and "layer 3" in r.output
    assert "KSampler  ← model:6.0" in r.output
    assert "[OUTPUT]" in r.output and "[DEAD" in r.output
    assert "WARNING: no output node" not in r.output


def test_workflow_graph_json_carries_layers_edges_and_orphans(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", _chain_api())
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "graph"]).output
    )
    assert d["nodes"] == 6 and d["layer_count"] == 4
    assert d["orphan_count"] == 2
    assert d["output_nodes"][0]["node"] == "9"
    layer0 = [row["node"] for row in d["layers"][0]["nodes"]]
    assert layer0 == ["5", "6"]
    sampler = next(row for row in d["layers"][1]["nodes"] if row["node"] == "3")
    assert "model:6.0" in sampler["wires"]
    assert not sampler["dead"]
    # node 11 depends on 6, so it layers beside the 3 it shadows
    dead11 = next(row for row in d["layers"][1]["nodes"] if row["node"] == "11")
    assert dead11["dead"] and not dead11["output"]
    assert {"from": "8", "slot": 0, "to": "9", "input": "images"} in d["edges"]


def test_workflow_graph_refuses_a_cyclic_graph_before_a_queue_slot_is_spent(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    cyclic = {
        "1": {"class_type": "KSampler", "inputs": {"model": ["2", 0], "seed": 1}},
        "2": {"class_type": "VAEDecode", "inputs": {"samples": ["1", 0], "vae": ["1", 1]}},
    }
    p = _seed_session(tmp_path / "s.json", cyclic)
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "graph"])
    assert r.exit_code == 1
    assert "cycle" in r.output and "1" in r.output


def test_workflow_graph_accepts_a_file_with_the_path_option(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _write_api_graph(tmp_path / "g.json")
    d = json.loads(runner.invoke(cl.cli, ["--json", "workflow", "graph", "--path", str(p)]).output)
    assert d["nodes"] == 2 and d["layer_count"] == 2
    assert d["output_count"] == 1 and d["orphan_count"] == 0


def test_workflow_graph_with_no_graph_loaded_says_how_to_get_one(monkeypatch, tmp_path):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(cl.cli, ["--session", str(tmp_path / "s.json"), "workflow", "graph"])
    assert r.exit_code == 1 and "no workflow loaded" in r.output
    assert "workflow convert" in r.output


def test_workflow_orphans_reports_dead_nodes_and_exits_0(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", _chain_api())
    r = runner.invoke(cl.cli, ["--session", str(p), "workflow", "orphans"])
    assert r.exit_code == 0, r.output
    assert "2 feeding no output" in r.output
    assert "dead: node 11 (KSampler)" in r.output
    assert "dead: node 5 (EmptyLatentImage)" in r.output


def test_workflow_orphans_json_shapes_like_outputs(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", _chain_api())
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "orphans"]).output
    )
    assert d["nodes"] == 6 and d["orphan_count"] == 2
    assert [o["node"] for o in d["orphans"]] == ["5", "11"]
    assert {o["class_type"] for o in d["orphans"]} == {"KSampler", "EmptyLatentImage"}
    assert d["output_count"] == 1
    assert {o["node"] for o in d["live"]} == {"3", "6", "8", "9"}


def test_workflow_orphans_is_clean_for_a_trim_graph_and_warns_without_outputs(
    tmp_path, monkeypatch
):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(
        tmp_path / "s.json", {k: v for k, v in _chain_api().items() if k not in ("5", "11")}
    )
    r = runner.invoke(cl.cli, ["--session", str(p), "workflow", "orphans"])
    assert r.exit_code == 0 and "0 feeding no output" in r.output
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "--session", str(p), "workflow", "orphans"],
        ).output
    )
    assert d["orphan_count"] == 0
    # no output node at all: the analysis is meaningless, and the command says so
    p2 = _seed_session(
        tmp_path / "s2.json",
        {k: v for k, v in _chain_api().items() if k != "9"},
    )
    r2 = runner.invoke(cl.cli, ["--session", str(p2), "workflow", "orphans"])
    assert r2.exit_code == 0
    assert "WARNING: no output node" in r2.output and "meaningless" in r2.output
    assert r2.output.count("dead:") >= 5


# ------------------------------------------------------- refine: workflow prune


def test_prune_removes_only_what_cannot_reach_an_output():
    api = _chain_api()
    res = wf.prune(api, OI)
    # the live cone survives byte-for-byte, wired inputs and all
    assert res["graph"] == {k: v for k, v in api.items() if k in ("3", "6", "8", "9")}
    assert [o["node"] for o in res["removed"]] == ["5", "11"]
    assert res["nodes_before"] == 6 and res["nodes_after"] == 4
    assert res["pruned"] is True and res["nodes_after"] == len(res["live"])
    assert res["output_nodes"] == [{"node": "9", "class_type": "SaveImage"}]


def test_prune_leaves_the_input_untouched_and_hands_back_a_copy():
    api = _chain_api()
    before = json.dumps(api, sort_keys=True)
    res = wf.prune(api, OI)
    assert json.dumps(api, sort_keys=True) == before, "prune must not mutate its input"
    # editing the result cannot leak into the caller's graph either
    res["graph"].setdefault("9", {}).setdefault("inputs", {})["images"] = ["99", 0]
    assert api["9"]["inputs"]["images"] == ["8", 0]


def test_prune_of_an_already_live_graph_changes_nothing():
    api = {k: v for k, v in _chain_api().items() if k not in ("5", "11")}
    res = wf.prune(api, OI)
    assert res["pruned"] is False and res["removed"] == []
    assert res["graph"] == api and res["nodes_after"] == 4


def test_prune_refuses_a_graph_with_no_output_node():
    api = {k: v for k, v in _chain_api().items() if k != "9"}
    with pytest.raises(wf.WorkflowError, match="no output node"):
        wf.prune(api, OI)


def test_prune_does_not_touch_titles_overrides_or_dangling_widget_values():
    api = {
        "4": {
            "class_type": "CheckpointLoaderSimple",
            "inputs": {"ckpt_name": "a.safetensors"},
            "_meta": {"title": "the checkpoint"},
        },
        "3": {"class_type": "KSampler", "inputs": {"seed": 42, "model": ["4", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["3", 0]}},
        "5": {"class_type": "EmptyLatentImage", "inputs": {"width": 512}},
    }
    res = wf.prune(api, OI)
    assert set(res["graph"]) == {"3", "4", "9"}
    assert res["graph"]["4"]["_meta"]["title"] == "the checkpoint"
    assert res["graph"]["4"]["inputs"]["ckpt_name"] == "a.safetensors"


def test_workflow_prune_reports_writes_and_loads_back(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    out = tmp_path / "pruned.json"
    p = _seed_session(tmp_path / "s.json", _chain_api())
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "--session", str(p), "workflow", "prune", "-o", str(out)]
        ).output
    )
    assert d["removed_count"] == 2 and d["nodes_after"] == 4 and d["pruned"] is True
    assert {o["node"] for o in d["removed"]} == {"5", "11"}
    assert d["out"] == str(out) and d["output_count"] == 1
    written = json.loads(out.read_text(encoding="utf-8"))
    assert set(written) == {"3", "6", "8", "9"}
    # --load is the default: the session now runs the pruned graph
    assert set(sess.load(str(p))["workflow"]) == {"3", "6", "8", "9"}
    human = runner.invoke(cl.cli, ["--session", str(p), "workflow", "prune", "--no-load"])
    assert human.exit_code == 0 and "nothing to prune" in human.output


def test_workflow_prune_from_a_file_without_load_leaves_the_session(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    g = str(tmp_path / "g.json")
    with open(g, "w", encoding="utf-8") as fh:
        json.dump(_chain_api(), fh)
    session = tmp_path / "s.json"
    d = json.loads(
        runner.invoke(
            cl.cli,
            ["--json", "--session", str(session), "workflow", "prune", "--path", g, "--no-load"],
        ).output
    )
    assert d["source"] == g and d["pruned"] is True and d["session"] is None
    assert sess.load(str(session))["workflow"] is None, "--no-load must not touch the session"


def test_workflow_prune_with_no_output_node_fails_loudly(tmp_path, monkeypatch):
    fake = FakeServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    p = _seed_session(tmp_path / "s.json", {k: v for k, v in _chain_api().items() if k != "9"})
    r = runner.invoke(cl.cli, ["--json", "--session", str(p), "workflow", "prune"])
    assert r.exit_code == 1 and "no output node" in r.output


def test_workflow_prune_without_a_workflow_says_so(tmp_path):
    r = runner.invoke(
        cl.cli, ["--json", "--session", str(tmp_path / "s.json"), "workflow", "prune"]
    )
    assert r.exit_code == 1 and "no workflow loaded" in r.output


def test_skill_docs_are_byte_identical_copies():
    """The published `skills/` copy and the packaged `cli_anything/.../skills/`
    copy must never drift again: one merge, one source of truth, and this test
    fails the moment either is edited without the other."""
    root = Path(__file__).resolve().parents[3]
    published = root / "skills" / "cli-anything-comfyui" / "SKILL.md"
    packaged = root / "cli_anything" / "comfyui" / "skills" / "SKILL.md"
    assert published.is_file() and packaged.is_file()
    assert published.read_bytes() == packaged.read_bytes()


# ------------------------------------------- refine v0.21.0: server settings


def test_settings_reads_the_merged_map(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'{"Comfy.PreviewFormat": "webp"}')
    values = be.ComfyUI().settings()
    assert values == {"Comfy.PreviewFormat": "webp"}
    assert reqs[0].get_method() == "GET" and reqs[0].full_url.endswith("/settings")


def test_setting_escapes_the_id_so_it_cannot_mutate_the_route(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b'"webp"')
    assert be.ComfyUI().setting("Comfy.Preview Format") == "webp"
    url = reqs[0].full_url.split("://", 1)[1]
    assert url == "127.0.0.1:8188/settings/Comfy.Preview%20Format"
    assert reqs[0].get_method() == "GET"


def test_set_setting_sends_the_value_typed_as_json(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b"")
    assert be.ComfyUI().set_setting("Comfy.Test", 42) == {}
    assert reqs[0].get_method() == "POST"
    assert reqs[0].data == b"42"
    assert be.ComfyUI().set_setting("Comfy.Test", "webp") == {}
    assert reqs[1].data == b'"webp"'


def test_set_settings_posts_the_whole_map(monkeypatch):
    reqs = _capture_requests(monkeypatch, payload=b"")
    be.ComfyUI().set_settings({"a": 1})
    assert reqs[0].get_method() == "POST" and reqs[0].data == b'{"a": 1}'


def test_extensions_reads_the_frontend_registry(monkeypatch):
    reqs = _capture_requests(
        monkeypatch, payload=b'["/extensions/core/popup.html", "/extensions/rgthree/config.js"]'
    )
    assert be.ComfyUI().extensions() == [
        "/extensions/core/popup.html",
        "/extensions/rgthree/config.js",
    ]
    assert reqs[0].full_url.endswith("/extensions")


def test_a_setting_get_on_a_missing_server_dies_with_the_url(monkeypatch):
    class Down:
        def __init__(self, **kw):
            self.url = "http://127.0.0.1:8188"

        def setting(self, setting_id):
            raise be.ComfyUnavailable(self.url, "connection refused")

        def settings(self):
            raise be.ComfyUnavailable(self.url, "connection refused")

    monkeypatch.setattr(cl, "ComfyUI", Down)
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "get", "Comfy.DevMode"])
    assert r.exit_code == 1 and "No ComfyUI" in r.output


class FakeSettingsServer:
    """Settings the way the real server behaves: the single-value endpoint
    answers 404 (surfaced as ComfyError) when an id has never been written."""

    def __init__(self, store=None, ignore_writes=False, **kw):
        self.store = dict(store or {})
        self.ignore_writes = ignore_writes
        self.bulk_writes = 0

    def settings(self):
        return dict(self.store)

    def setting(self, setting_id):
        if setting_id in self.store:
            return self.store[setting_id]
        raise be.ComfyError(f"GET /settings/{setting_id} -> HTTP 404: ")

    def set_setting(self, setting_id, value):
        if not self.ignore_writes:
            self.store[setting_id] = value
        return {}

    def set_settings(self, values):
        self.bulk_writes += 1
        if not self.ignore_writes:
            self.store.clear()
            self.store.update(values)
        return {}

    def extensions(self):
        return ["/extensions/core/popup.html"]


def test_server_settings_list_is_sorted_and_counted(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer({"b.id": 2, "a.id": "x"}))
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "settings", "list"]).output)
    assert d["count"] == 2 and list(d["settings"]) == ["a.id", "b.id"]
    human = runner.invoke(cl.cli, ["server", "settings", "list"])
    assert human.exit_code == 0 and 'a.id = "x"' in human.output


def test_server_settings_list_filters_case_insensitively(monkeypatch):
    monkeypatch.setattr(
        cl,
        "ComfyUI",
        lambda **kw: FakeSettingsServer({"Comfy.PreviewFormat": "webp", "Comfy.DevMode": True}),
    )
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "server", "settings", "list", "--query", "previewformat"]
        ).output
    )
    assert d["count"] == 1 and d["settings"]["Comfy.PreviewFormat"] == "webp"


def test_server_settings_list_refuses_a_non_map(monkeypatch):
    class Odd:
        def __init__(self, **kw):
            pass

        def settings(self):
            return []

    monkeypatch.setattr(cl, "ComfyUI", Odd)
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "list"])
    assert r.exit_code == 1 and "not a map" in r.output


def test_server_settings_get_reads_the_single_endpoint(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer({"Comfy.DevMode": True}))
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "server", "settings", "get", "Comfy.DevMode"]).output
    )
    assert d == {"id": "Comfy.DevMode", "value": True, "via": "endpoint"}


def test_server_settings_get_falls_back_to_the_map(monkeypatch):
    """A server (or proxy) whose single-value route is unusable still answers
    out of the full map — the value the UI would load either way."""

    class NoEndpoint(FakeSettingsServer):
        def setting(self, setting_id):
            raise be.ComfyError("GET /settings/{} -> HTTP 405".format(setting_id))

    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: NoEndpoint({"Comfy.PreviewFormat": "webp"}))
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "server", "settings", "get", "Comfy.PreviewFormat"]).output
    )
    assert d["value"] == "webp" and d["via"] == "map"


def test_server_settings_get_on_an_unset_id_names_the_way_out(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer({}))
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "get", "Comfy.DevMode"])
    assert r.exit_code == 1 and "not set" in r.output and "--query" in r.output


def test_server_settings_set_coerces_verifies_and_reports_the_flip(monkeypatch):
    fake = FakeSettingsServer({"Comfy.PreviewFormat": "png"})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    r = runner.invoke(
        cl.cli, ["--json", "server", "settings", "set", "Comfy.PreviewFormat", "webp"]
    )
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["previous"] == "png" and d["value"] == "webp" and d["after"] == "webp"
    assert d["stored"] is True and fake.store["Comfy.PreviewFormat"] == "webp"
    human = runner.invoke(cl.cli, ["server", "settings", "set", "Comfy.PreviewFormat", "png"])
    assert "png" in human.output and "->" in human.output


def test_server_settings_set_types_the_value_and_raw_insists_on_json(monkeypatch):
    fake = FakeSettingsServer()
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "server", "settings", "set", "c.t", "42"]).output
    )
    assert d["value"] == 42, "42 must arrive typed, like `workflow set`"
    d = json.loads(
        runner.invoke(
            cl.cli, ["--json", "server", "settings", "set", "c.s", '"42"', "--raw"]
        ).output
    )
    assert d["value"] == "42", "--raw leaves it a string"


def test_server_settings_set_raw_refuses_a_non_json_value(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer())
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "set", "c.t", "not json", "--raw"])
    assert r.exit_code == 1 and "--raw value is not JSON" in r.output


def test_server_settings_set_that_did_not_stick_fails_loudly(monkeypatch):
    """The whole point of verifying: a proxy that swallows the POST can never
    report success."""
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer(ignore_writes=True))
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "set", "c.t", "42"])
    assert r.exit_code == 1 and "still reports" in r.output


def test_server_settings_unset_saves_the_map_without_the_key(monkeypatch):
    fake = FakeSettingsServer({"Comfy.Old": "gone", "Comfy.Keep": 1})
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: fake)
    d = json.loads(
        runner.invoke(cl.cli, ["--json", "server", "settings", "unset", "Comfy.Old"]).output
    )
    assert d["previous"] == "gone" and d["keys_written"] == 1 and d["removed"] is True
    assert "Comfy.Old" not in fake.store
    assert fake.bulk_writes == 1, "unset is the one bulk POST, not a delete"


def test_server_settings_unset_on_an_unset_id_says_so(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer())
    r = runner.invoke(cl.cli, ["--json", "server", "settings", "unset", "c.t"])
    assert r.exit_code == 1 and "not set" in r.output


def test_server_extensions_lists_the_registry(monkeypatch):
    monkeypatch.setattr(cl, "ComfyUI", lambda **kw: FakeSettingsServer())
    d = json.loads(runner.invoke(cl.cli, ["--json", "server", "extensions"]).output)
    assert d["count"] == 1 and d["extensions"] == ["/extensions/core/popup.html"]
    human = runner.invoke(cl.cli, ["server", "extensions"])
    assert human.exit_code == 0 and "popup.html" in human.output
