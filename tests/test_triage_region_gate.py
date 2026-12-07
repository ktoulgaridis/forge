#!/usr/bin/env python3
"""The triage verb's MCP-connection gate is region-aware (optional `region:` per server).

An org that runs one MCP server per region (same tools, one server per geo) lists every
regional server in the triage graph's `mcp_servers`, so the triager's allow/deny lists
cover them all. The gate in the /triage verb then must not demand every region's server
for a single-region triage:

  - no server declares `region:` -> the gate renders exactly as before (byte-identical);
  - any server declares one -> the gate requires every region-independent server, the
    fixed region's server, every regional server only when the trigger spans regions,
    and at least one when the region is unknown before launch (the worker then ends
    BLOCKED naming another region's server it needs and the session lacks);
  - both targets (Claude Code skill, opencode skill) render the same gate;
  - an invalid `region:` refuses to emit.

Run:  uv run --with pytest --with pyyaml pytest tests/test_triage_region_gate.py -q
"""
import sys
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "tests"))
import emit  # noqa: E402
from test_triage_graph import load  # noqa: E402

# The gate exactly as it rendered before `region:` existed (the example catalog's servers).
FLAT_GATE = {
    "claude-code": (
        "## 2. Check the MCP servers are connected\n\n"
        "The worker needs `plugin_telemetry_telemetry`, `plugin_support_support` from "
        "**this session** — it cannot connect a server\n"
        "itself. List your connected MCP servers; if one is missing or unauthenticated, "
        "stop and\n"
        "ask the engineer to connect it before you launch. Do not call an "
        "environment-switching\n"
        "tool on them: it moves the region for every client of the server.\n\n"
        "## 3. Launch one triager"),
    "opencode": (
        "## 2. Check the MCP servers are connected\n\n"
        "The worker needs `telemetry`, `support` from **this session** — it cannot "
        "connect a server\n"
        "itself. List your connected MCP servers; if one is missing or unauthenticated, "
        "stop and\n"
        "ask the engineer to connect it before you launch. Do not call an "
        "environment-switching\n"
        "tool on them: it moves the region for every client of the server.\n\n"
        "## 3. Launch one triager"),
}
METRIC_READS = ["run_query", "search_logs", "get_trace"]
TICKET_READS = ["get_ticket", "search_tickets"]
NAMES = {  # handle -> (claude-code name, opencode name)
    "metrics-us": ("plugin_obs_metrics-us", "metrics-us"),
    "metrics-eu": ("plugin_obs_metrics-eu", "metrics-eu"),
    "tickets": ("plugin_desk_tickets", "tickets"),
}


def regional(cfg, regions=None):
    """One telemetry server per region (`metrics-us`, `metrics-eu`) + a region-independent
    `tickets` server; allow/deny name every server's tools."""
    regions = regions if regions is not None else {"metrics-us": "us", "metrics-eu": "eu"}
    t = cfg["graphs"]["triage"]
    t["mcp_servers"] = {}
    for h, (cc, oc) in NAMES.items():
        t["mcp_servers"][h] = {"claude-code": cc, "opencode": oc}
        if h in regions:
            t["mcp_servers"][h]["region"] = regions[h]
    t["allow"] = (["Grep", "Glob"]
                  + [f"mcp__{h}__{x}" for h in ("metrics-us", "metrics-eu") for x in METRIC_READS]
                  + [f"mcp__tickets__{x}" for x in TICKET_READS])
    t["deny"] = [f"mcp__{h}__set_environment" for h in NAMES]


def emit_to(target, cfg):
    out = Path(tempfile.mkdtemp(prefix=f"emit-region-{target}-")) / "out"
    emit.TARGETS[target](cfg, out)
    return out


def skill(out, target):
    return (out / ("skills" if target == "claude-code" else "skill") / "triage"
            / "SKILL.md").read_text()


def intake(out, target):
    rel = ("skills/triage-intake/SKILL.md" if target == "claude-code"
           else "skill/triage-intake/SKILL.md")
    return (out / rel).read_text()


def gate_section(text):
    return text.split("## 2. Check the MCP servers are connected", 1)[1].split("## 3.", 1)[0]


def host(h, target):
    return NAMES[h][0 if target == "claude-code" else 1]


TARGETS = ["claude-code", "opencode"]


# --- no region: unchanged ---------------------------------------------------------------

@pytest.mark.parametrize("target", TARGETS)
def test_no_region_renders_the_gate_exactly_as_before(target):
    out = emit_to(target, load())
    assert FLAT_GATE[target] in skill(out, target), gate_section(skill(out, target))
    for text in (skill(out, target), intake(out, target)):
        assert "region-independent" not in text and "spans regions" not in text


# --- region: the region-aware gate, on both targets -------------------------------------

@pytest.mark.parametrize("target", TARGETS)
def test_region_config_renders_the_region_aware_gate(target):
    cfg = load(regional)
    out = emit_to(target, cfg)
    gate = gate_section(skill(out, target))
    us, eu, tk = (host(h, target) for h in ("metrics-us", "metrics-eu", "tickets"))
    assert "The worker needs" not in gate, "the all-servers gate survived: " + gate
    # every region-independent server, always
    always = next(ln for ln in gate.splitlines() if ln.startswith("- **Always**"))
    assert f"`{tk}`" in always and us not in always and eu not in always, always
    # the server map, so the orchestrator can pick the fixed region's server
    assert f"`{us}` (region `us`)" in gate and f"`{eu}` (region `eu`)" in gate, gate
    for case in ("**One region", "**The trigger spans regions", "**Region unknown"):
        assert case in gate, (case, gate)
    spans = next(ln for ln in gate.splitlines() if "spans regions" in ln)
    assert "every regional server" in spans, spans
    unknown = gate[gate.index("**Region unknown"):]
    assert "at least one regional server" in unknown and "BLOCKED" in unknown, unknown
    assert "environment-switching" in gate, "the environment-switch warning was dropped"
    # the other host's names never appear
    other = "opencode" if target == "claude-code" else "claude-code"
    for h in ("metrics-us", "metrics-eu"):
        assert f"`{host(h, other)}`" not in gate


@pytest.mark.parametrize("target", TARGETS)
def test_region_config_tells_the_worker_to_stop_for_a_missing_regional_server(target):
    text = " ".join(intake(emit_to(target, load(regional)), target).split())
    us, eu = host("metrics-us", target), host("metrics-eu", target)
    assert f"`{us}` (region `us`)" in text and f"`{eu}` (region `eu`)" in text, text
    assert "not connected in your session, end `BLOCKED` naming that server" in text, text


def test_all_regional_servers_without_a_shared_one_drop_the_always_line():
    def mutate(cfg):
        regional(cfg, {"metrics-us": "us", "metrics-eu": "eu", "tickets": "us"})
    gate = gate_section(skill(emit_to("claude-code", load(mutate)), "claude-code"))
    assert "- **Always**" not in gate, gate
    assert "`plugin_desk_tickets` (region `us`)" in gate, gate


@pytest.mark.parametrize("target", TARGETS)
def test_region_config_keeps_every_server_in_the_tool_lists(target):
    out = emit_to(target, load(regional))
    agent = (out / ("agents" if target == "claude-code" else "agent") / "triager.md").read_text()
    for h in NAMES:
        n = host(h, target)
        key = f"mcp__{n}__set_environment" if target == "claude-code" else f"{n}_set_environment"
        assert key in agent, (key, agent[:2000])
    for h in ("metrics-us", "metrics-eu"):
        n = host(h, target)
        key = f"mcp__{n}__search_logs" if target == "claude-code" else f"{n}_search_logs"
        assert key in agent, key


# --- invalid region values refuse -------------------------------------------------------

@pytest.mark.parametrize("bad, match", [
    ({"metrics-us": 7, "metrics-eu": "eu"}, r"region must be"),
    ({"metrics-us": "", "metrics-eu": "eu"}, r"region must be"),
    ({"metrics-us": "us east", "metrics-eu": "eu"}, r"region must be"),
    ({"metrics-us": "us", "metrics-eu": "us"}, r"at least two distinct regions"),
    ({"metrics-us": "us"}, r"at least two distinct regions"),
])
def test_invalid_region_refuses(bad, match):
    with pytest.raises(SystemExit, match=match):
        emit.build_bindings(load(lambda c: regional(c, bad)))


def test_region_outside_the_triage_graph_refuses():
    def mutate(cfg):
        b = cfg["graphs"]["build"]
        b["mcp_servers"] = {"a": {"claude-code": "a", "opencode": "a", "region": "us"},
                            "b": {"claude-code": "b", "opencode": "b", "region": "eu"}}
    with pytest.raises(SystemExit, match=r"region.*triage"):
        emit.build_bindings(load(mutate))
