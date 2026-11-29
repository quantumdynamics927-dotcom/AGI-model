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


class _FakeRoute:
    def __init__(self, allowed, direct, path, budget, reason):
        self.allowed = allowed
        self.direct = direct
        self.path = path
        self.context_budget_ratio = budget
        self.reason = reason


class _FakeOrchestrator:
    """Minimal stand-in for the Vault orchestrator used only in unit tests."""

    def __init__(self, topology_mode):
        self.topology_mode = topology_mode

    @classmethod
    def from_profiles(
        cls,
        profiles,
        node_mapping=None,
        execution_mode=None,
        topology_mode=None,
    ):
        assert len(profiles) == 5
        return cls(topology_mode or "metatron13")

    def handoff_route(self, source, target):
        if self.topology_mode == "flat_mesh":
            return _FakeRoute(True, True, [source, target], 1.0, "flat-mesh")
        if (source, target) == ("QAGI_Validator", "TIG_Auditor"):
            return _FakeRoute(
                True,
                False,
                ["QAGI_Validator", "QNN_Agent", "TIG_Auditor"],
                0.434533,
                "weak-coupling-rerouted",
            )
        if (source, target) == ("Phi_Agent", "TIG_Auditor"):
            return _FakeRoute(
                True,
                False,
                ["Phi_Agent", "Ghost_Agent", "TIG_Auditor"],
                0.2,
                "weak-coupling-rerouted",
            )
        if source not in metatron_adapter.AGI_AGENT_DIRECTORIES or target not in (
            metatron_adapter.AGI_AGENT_DIRECTORIES
        ):
            return _FakeRoute(False, False, [source, target], 0.0, "unknown-agent")
        budget = 0.434533 if (source, target) == ("QNN_Agent", "QAGI_Validator") else 1.0
        return _FakeRoute(True, True, [source, target], budget, "strong-coupling")


class _FakeAgentRole:
    SYNTHESIZER = "synthesizer"
    WORKFLOW = "workflow"
    DATA = "data"
    FRACTAL = "fractal"
    MIRROR = "mirror"


class _FakeAgentProfile:
    def __init__(self, **kwargs):
        self.__dict__.update(kwargs)


class _FakeExecutionMode:
    SIMULATION = "simulation"


@pytest.fixture
def stub_router(monkeypatch):
    monkeypatch.setattr(metatron_adapter, "is_metatron_available", lambda: True)
    monkeypatch.setattr(
        metatron_adapter,
        "_load_profile_factory",
        lambda: (_FakeAgentProfile, _FakeAgentRole),
    )
    monkeypatch.setattr(
        metatron_adapter,
        "_load_orchestrator",
        lambda: (_FakeOrchestrator, _FakeExecutionMode),
    )
    return metatron_adapter.AGIMetatronRouter()


def test_vault_free_direct_and_rerouted_handoffs(stub_router) -> None:
    direct = stub_router.route_handoff("DNA_Agent", "Phi_Agent")
    rerouted = stub_router.route_handoff("QAGI_Validator", "TIG_Auditor")

    assert direct["allowed"] is True
    assert direct["direct"] is True
    assert direct["path"] == ["DNA_Agent", "Phi_Agent"]
    assert rerouted["allowed"] is True
    assert rerouted["direct"] is False
    assert rerouted["path"] == ["QAGI_Validator", "QNN_Agent", "TIG_Auditor"]
    assert rerouted["context_budget_ratio"] == pytest.approx(0.434533)


def test_vault_free_unknown_and_ghost_handoffs(stub_router) -> None:
    unknown = stub_router.route_handoff("DNA_Agent", "Unknown_Agent")

    assert unknown["allowed"] is False
    assert unknown["reason"] == "unknown-agent"

    with pytest.raises(RuntimeError, match="Ghost_Agent"):
        stub_router.route_handoff("Phi_Agent", "TIG_Auditor")


def test_vault_free_plan_pipeline_default_and_custom(stub_router) -> None:
    default = stub_router.plan_pipeline()
    custom = stub_router.plan_pipeline(["DNA_Agent", "Phi_Agent", "QNN_Agent"])

    assert default["all_allowed"] is True
    assert default["total_hops"] == 5
    assert default["rerouted_steps"] == 1
    assert default["avg_context_budget"] == pytest.approx(0.7172665)
    assert custom["total_hops"] == 2
    assert custom["rerouted_steps"] == 0
    assert custom["avg_context_budget"] == pytest.approx(1.0)


def test_vault_free_compare_topologies(stub_router) -> None:
    comparison = stub_router.compare_topologies()

    assert comparison["metatron13"]["avg_context_budget"] == pytest.approx(0.7172665)
    assert comparison["flat_mesh"]["avg_context_budget"] == pytest.approx(1.0)
    assert comparison["budget_reduction_pct"] == pytest.approx(28.27335)


def test_lazy_package_access_raises_for_unknown_attribute() -> None:
    import packages.agi_model_integrations as package

    with pytest.raises(AttributeError, match="does_not_exist"):
        getattr(package, "does_not_exist")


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
