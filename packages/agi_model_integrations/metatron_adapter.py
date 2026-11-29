"""Metatron-13 adapter for the real AGI-model agents.

The adapter is deliberately inert at import time. It imports
``tmt_quantum_vault`` only when a router is constructed, so AGI-model can be
used without the Vault checkout and so the A004 integrity check stays clean.

Canonical node assignment (verified against the packaged 13x13 coupling matrix):

- ``DNA_Agent``      -> node 0  (center)
- ``Phi_Agent``      -> node 1  (inner ring)
- ``QNN_Agent``      -> node 2  (inner ring)
- ``QAGI_Validator`` -> node 7  (outer ring)
- ``TIG_Auditor``    -> node 9  (outer ring)

Nodes 7 and 9 are 120 degrees apart, so their coupling is weak (0.188819)
and a handoff must be rerouted through a registered interior/center agent.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Any, Sequence

METATRON_REQUIREMENT = "tmt-quantum-vault>=0.5.3"
DEFAULT_TOPOLOGY_MODE = "metatron13"
DEFAULT_PIPELINE: tuple[str, ...] = (
    "DNA_Agent",
    "Phi_Agent",
    "QNN_Agent",
    "QAGI_Validator",
    "TIG_Auditor",
)


class MetatronUnavailableError(RuntimeError):
    """Raised when the optional Vault orchestration dependency is unavailable."""


@dataclass(frozen=True)
class MetatronAgent:
    """One AGI-model agent mapped onto a canonical Metatron-13 node."""

    agent_id: int
    directory: str
    node_index: int
    layer: str


AGI_AGENTS: tuple[MetatronAgent, ...] = (
    MetatronAgent(0, "DNA_Agent", 0, "center"),
    MetatronAgent(1, "Phi_Agent", 1, "inner_ring"),
    MetatronAgent(2, "QNN_Agent", 2, "inner_ring"),
    MetatronAgent(3, "QAGI_Validator", 7, "outer_ring"),
    MetatronAgent(4, "TIG_Auditor", 9, "outer_ring"),
)

AGI_AGENT_DIRECTORIES: frozenset[str] = frozenset(
    agent.directory for agent in AGI_AGENTS
)
NODE_MAPPING: dict[str, int] = {
    agent.directory: agent.node_index for agent in AGI_AGENTS
}


def _validate_registry() -> None:
    """Fail fast if the canonical adapter registry is internally inconsistent."""
    for field_name, values in (
        ("agent_id", [agent.agent_id for agent in AGI_AGENTS]),
        ("directory", [agent.directory for agent in AGI_AGENTS]),
        ("node_index", [agent.node_index for agent in AGI_AGENTS]),
    ):
        if len(values) != len(set(values)):
            raise RuntimeError(f"Duplicate {field_name} in AGI Metatron registry")


_validate_registry()


def is_metatron_available() -> bool:
    """Return whether the Vault orchestration package can be imported.

    ``find_spec`` is intentional: it does not import the Vault orchestration
    module. When the parent package is missing, ``find_spec`` raises
    ``ModuleNotFoundError``, which is treated as "unavailable".
    """
    try:
        return importlib.util.find_spec("tmt_quantum_vault.orchestration") is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _require_metatron() -> None:
    if not is_metatron_available():
        raise MetatronUnavailableError(
            "The AGI Metatron-13 adapter requires "
            f"{METATRON_REQUIREMENT}. Install the package and expose "
            "tmt_quantum_vault on PYTHONPATH (or install the wheel) before "
            "constructing AGIMetatronRouter."
        )


def _load_orchestrator() -> tuple[Any, Any]:
    """Load the Vault orchestrator lazily for production and test injection."""
    from tmt_quantum_vault.orchestration.orchestrator import (
        AgentOrchestrator,
        ExecutionMode,
    )

    return AgentOrchestrator, ExecutionMode


def _load_profile_factory() -> tuple[Any, Any]:
    """Load AgentProfile and AgentRole lazily for production and test injection."""
    from tmt_quantum_vault.orchestration.models import AgentRole
    from tmt_quantum_vault.orchestration.orchestrator import AgentProfile

    return AgentProfile, AgentRole


def _build_profiles() -> list[Any]:
    """Build fresh AgentProfile objects for one orchestrator.

    Imports are local by design: importing this module must not load Vault.
    """
    AgentProfile, AgentRole = _load_profile_factory()

    roles = {
        "DNA_Agent": AgentRole.SYNTHESIZER,
        "Phi_Agent": AgentRole.WORKFLOW,
        "QNN_Agent": AgentRole.DATA,
        "QAGI_Validator": AgentRole.FRACTAL,
        "TIG_Auditor": AgentRole.MIRROR,
    }
    specializations = {
        "DNA_Agent": "genetic encoding and DNA-to-circuit translation",
        "Phi_Agent": "phi-resonance analysis",
        "QNN_Agent": "quantum neural network inference",
        "QAGI_Validator": "quantum AGI validation",
        "TIG_Auditor": "topology integrity audit",
    }
    frequencies = {
        "DNA_Agent": 528.0,
        "Phi_Agent": 432.0,
        "QNN_Agent": 639.0,
        "QAGI_Validator": 741.0,
        "TIG_Auditor": 852.0,
    }
    fitness = {
        "DNA_Agent": 1.0,
        "Phi_Agent": 0.95,
        "QNN_Agent": 0.90,
        "QAGI_Validator": 0.85,
        "TIG_Auditor": 0.80,
    }

    return [
        AgentProfile(
            agent_id=agent.agent_id,
            agent_name=agent.directory,
            agent_role=roles[agent.directory],
            fitness=fitness[agent.directory],
            phi_score=0.618033988749895,
            resonance_frequency=frequencies[agent.directory],
            specialization=specializations[agent.directory],
            directory=agent.directory,
        )
        for agent in AGI_AGENTS
    ]


class AGIMetatronRouter:
    """Thin, side-effect-free adapter over TMT's Metatron-13 orchestrator."""

    def __init__(self, topology_mode: str = DEFAULT_TOPOLOGY_MODE):
        _require_metatron()
        AgentOrchestrator, ExecutionMode = _load_orchestrator()

        self.topology_mode = topology_mode
        self.node_mapping = dict(NODE_MAPPING)
        self._registered_directories = AGI_AGENT_DIRECTORIES
        self._orchestrator = AgentOrchestrator.from_profiles(
            _build_profiles(),
            node_mapping=self.node_mapping,
            execution_mode=ExecutionMode.SIMULATION,
            topology_mode=topology_mode,
        )

    @property
    def registered_agents(self) -> tuple[MetatronAgent, ...]:
        return AGI_AGENTS

    def route_handoff(self, source: str, target: str) -> dict[str, Any]:
        """Return a JSON-friendly handoff decision with no ghost relays."""
        if (
            source not in self._registered_directories
            or target not in self._registered_directories
        ):
            return {
                "allowed": False,
                "direct": False,
                "path": [source, target],
                "context_budget_ratio": 0.0,
                "reason": "unknown-agent",
            }

        route = self._orchestrator.handoff_route(source, target)
        path = list(route.path)
        ghosts = [node for node in path if node not in self._registered_directories]
        if ghosts:
            raise RuntimeError(
                "Metatron route contains unregistered relay node(s): "
                + ", ".join(ghosts)
            )

        return {
            "allowed": bool(route.allowed),
            "direct": bool(route.direct),
            "path": path,
            "context_budget_ratio": float(route.context_budget_ratio),
            "reason": route.reason,
        }

    def plan_pipeline(
        self,
        stages: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Evaluate a pipeline through the registered Metatron topology."""
        stage_list = list(stages) if stages is not None else list(DEFAULT_PIPELINE)
        unknown = [stage for stage in stage_list if stage not in self._registered_directories]
        if unknown:
            raise ValueError(
                "Unknown AGI agent(s) in pipeline: " + ", ".join(unknown)
            )

        steps: list[dict[str, Any]] = []
        for source, target in zip(stage_list, stage_list[1:]):
            route = self.route_handoff(source, target)
            steps.append({"source": source, "target": target, **route})

        total_hops = sum(len(step["path"]) - 1 for step in steps)
        rerouted_steps = sum(1 for step in steps if not step["direct"])
        avg_budget = (
            sum(step["context_budget_ratio"] for step in steps) / len(steps)
            if steps
            else 0.0
        )

        return {
            "stages": stage_list,
            "steps": steps,
            "total_hops": total_hops,
            "rerouted_steps": rerouted_steps,
            "avg_context_budget": avg_budget,
            "all_allowed": all(step["allowed"] for step in steps),
        }

    def compare_topologies(
        self,
        stages: Sequence[str] | None = None,
    ) -> dict[str, Any]:
        """Compare Metatron-13 with a flat mesh, entirely in memory."""
        stage_list = list(stages) if stages is not None else list(DEFAULT_PIPELINE)
        metatron = AGIMetatronRouter("metatron13").plan_pipeline(stage_list)
        flat = AGIMetatronRouter("flat_mesh").plan_pipeline(stage_list)

        flat_budget = flat["avg_context_budget"]
        metatron_budget = metatron["avg_context_budget"]
        reduction = (
            ((flat_budget - metatron_budget) / flat_budget) * 100.0
            if flat_budget
            else 0.0
        )

        def summary(result: dict[str, Any]) -> dict[str, Any]:
            return {
                "avg_context_budget": result["avg_context_budget"],
                "total_hops": result["total_hops"],
                "rerouted_steps": result["rerouted_steps"],
                "all_allowed": result["all_allowed"],
            }

        return {
            "stages": stage_list,
            "metatron13": summary(metatron),
            "flat_mesh": summary(flat),
            "budget_reduction_pct": reduction,
        }
