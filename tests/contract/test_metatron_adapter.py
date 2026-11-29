"""Contract tests for the optional Metatron-13 orchestration adapter.

The import-registry tests always run. The routing tests run only when a real
``tmt_quantum_vault`` checkout is available on ``PYTHONPATH``.
"""

from __future__ import annotations

import importlib
import sys

import pytest

from packages.agi_model_integrations import metatron_adapter


VAULT_AVAILABLE = metatron_adapter.is_metatron_available()


def test_import_does_not_load_tmt_quantum_vault() -> None:
    for name in list(sys.modules):
        if name == "tmt_quantum_vault" or name.startswith("tmt_quantum_vault."):
            del sys.modules[name]

    importlib.reload(metatron_adapter)

    loaded = [
        name
        for name in sys.modules
        if name == "tmt_quantum_vault" or name.startswith("tmt_quantum_vault.")
    ]
    assert loaded == []


def test_canonical_registry_is_unique() -> None:
    agent_ids = [agent.agent_id for agent in metatron_adapter.AGI_AGENTS]
    directories = [agent.directory for agent in metatron_adapter.AGI_AGENTS]
    nodes = [agent.node_index for agent in metatron_adapter.AGI_AGENTS]

    assert len(metatron_adapter.AGI_AGENTS) == 5
    assert agent_ids == [0, 1, 2, 3, 4]
    assert len(set(agent_ids)) == 5
    assert len(set(directories)) == 5
    assert set(nodes) == {0, 1, 2, 7, 9}
    assert metatron_adapter.AGI_AGENT_DIRECTORIES == frozenset(directories)


def test_package_exports_adapter_lazily() -> None:
    from packages.agi_model_integrations import AGIMetatronRouter

    assert AGIMetatronRouter is metatron_adapter.AGIMetatronRouter


def test_router_raises_when_vault_is_unavailable(monkeypatch) -> None:
    monkeypatch.setattr(metatron_adapter, "is_metatron_available", lambda: False)

    with pytest.raises(metatron_adapter.MetatronUnavailableError, match="0.5.3"):
        metatron_adapter.AGIMetatronRouter()


@pytest.mark.skipif(not VAULT_AVAILABLE, reason="tmt_quantum_vault is not available")
def test_direct_center_to_inner_handoff() -> None:
    router = metatron_adapter.AGIMetatronRouter()

    route = router.route_handoff("DNA_Agent", "Phi_Agent")

    assert route["allowed"] is True
    assert route["direct"] is True
    assert route["path"] == ["DNA_Agent", "Phi_Agent"]
    assert route["context_budget_ratio"] == pytest.approx(1.0)
    assert set(route["path"]).issubset(metatron_adapter.AGI_AGENT_DIRECTORIES)


@pytest.mark.skipif(not VAULT_AVAILABLE, reason="tmt_quantum_vault is not available")
def test_weak_outer_handoff_reroutes_through_registered_agent() -> None:
    router = metatron_adapter.AGIMetatronRouter()

    route = router.route_handoff("QAGI_Validator", "TIG_Auditor")

    assert route["allowed"] is True
    assert route["direct"] is False
    assert route["reason"] == "weak-coupling-rerouted"
    assert route["path"][0] == "QAGI_Validator"
    assert route["path"][-1] == "TIG_Auditor"
    assert len(route["path"]) >= 3
    assert set(route["path"]).issubset(metatron_adapter.AGI_AGENT_DIRECTORIES)
    assert any(
        node in {"DNA_Agent", "Phi_Agent", "QNN_Agent"}
        for node in route["path"][1:-1]
    )


@pytest.mark.skipif(not VAULT_AVAILABLE, reason="tmt_quantum_vault is not available")
def test_full_pipeline_plan() -> None:
    router = metatron_adapter.AGIMetatronRouter()

    plan = router.plan_pipeline()

    assert plan["stages"] == list(metatron_adapter.DEFAULT_PIPELINE)
    assert len(plan["steps"]) == 4
    assert plan["all_allowed"] is True
    assert plan["total_hops"] == 5
    assert plan["rerouted_steps"] == 1
    assert plan["avg_context_budget"] < 1.0
    for step in plan["steps"]:
        assert set(step["path"]).issubset(metatron_adapter.AGI_AGENT_DIRECTORIES)


@pytest.mark.skipif(not VAULT_AVAILABLE, reason="tmt_quantum_vault is not available")
def test_compare_topologies_budget_reduction() -> None:
    comparison = metatron_adapter.AGIMetatronRouter().compare_topologies()

    assert comparison["metatron13"]["avg_context_budget"] < 1.0
    assert comparison["flat_mesh"]["avg_context_budget"] == pytest.approx(1.0)
    assert comparison["metatron13"]["rerouted_steps"] >= 1
    assert comparison["budget_reduction_pct"] > 0.0


@pytest.mark.skipif(not VAULT_AVAILABLE, reason="tmt_quantum_vault is not available")
def test_router_has_no_disk_side_effects(monkeypatch, tmp_path) -> None:
    cwd = tmp_path / "cwd"
    home = tmp_path / "home"
    cwd.mkdir()
    home.mkdir()
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))

    router = metatron_adapter.AGIMetatronRouter()
    router.plan_pipeline()
    router.compare_topologies()

    assert list(cwd.iterdir()) == []
    assert not (home / ".tmt_quantum").exists()
