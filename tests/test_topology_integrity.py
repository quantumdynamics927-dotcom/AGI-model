"""Tests for the topology integrity graph security package.

These tests exercise the public API used by the QSG security model without
touching a quantum backend or any network resource.
"""

from __future__ import annotations

import copy
import json

import pytest

from topology_integrity import (
    EdgeClass,
    ForbiddenEdgeError,
    MetricsCalculator,
    NodeClass,
    PathAnalyzer,
    PathRisk,
    QSGComponent,
    QSGMapper,
    SnapshotDiffer,
    TopologyIntegrityGraph,
    create_sample_qsg_topology,
)


def test_sample_topology_shape_and_constraints() -> None:
    tig = create_sample_qsg_topology()

    assert tig.graph.number_of_nodes() == 11
    assert tig.graph.number_of_edges() == 14
    assert tig.count_forbidden_edges() == 0
    assert tig.get_layer("core-1") == 0
    assert tig.get_layer("client-1") == 3
    assert len(tig.compute_fingerprint()) == 32


def test_forbidden_edge_is_rejected() -> None:
    tig = create_sample_qsg_topology()

    with pytest.raises(ForbiddenEdgeError):
        tig.add_edge("client-1", "core-1", EdgeClass.TRANSPORT)


def test_unknown_nodes_are_rejected() -> None:
    tig = TopologyIntegrityGraph()

    with pytest.raises(ValueError, match="does not exist"):
        tig.add_edge("missing", "core-1", EdgeClass.TRUST)


def test_baseline_drift_detects_valid_topology_change() -> None:
    tig = create_sample_qsg_topology()
    tig.set_baseline()

    assert tig.has_drifted() is False

    tig.add_node("client-3", NodeClass.CLIENT, role="new_device")
    tig.add_edge("relay-1", "client-3", EdgeClass.TRANSPORT)

    assert tig.has_drifted() is True


def test_path_analysis_flags_verifier_bypass() -> None:
    tig = create_sample_qsg_topology()
    tig.add_node("malicious", NodeClass.CLIENT)
    # Bypass add_edge() to simulate a compromised graph loaded from disk.
    tig.graph.add_edge("malicious", "core-1", **{"class": "transport"})

    analyzer = PathAnalyzer(tig)
    result = analyzer.full_analysis()

    assert result.total_paths == 1
    assert result.critical_paths == 1
    assert len(result.bypass_paths) == 1
    assert result.bypass_paths[0].risk == PathRisk.CRITICAL
    assert "Path to CORE bypasses VERIFIER layer" in result.bypass_paths[0].issues
    assert tig.count_forbidden_edges() == 1


def test_sample_path_metrics_are_empty_but_well_formed() -> None:
    analyzer = PathAnalyzer(create_sample_qsg_topology())

    assert analyzer.find_all_paths_to_core() == []
    assert analyzer.compute_path_metrics()["total_paths"] == 0


def test_metrics_calculator_reports_security_metrics() -> None:
    metrics = MetricsCalculator(create_sample_qsg_topology()).compute_all_metrics()

    assert metrics.total_nodes == 11
    assert metrics.total_edges == 14
    assert metrics.forbidden_edges == 0
    assert metrics.nodes_by_class["core"] == 1
    assert metrics.nodes_by_class["client"] == 2
    assert metrics.entropy_source_isolation == 1.0
    assert len(metrics.fingerprint) == 32


def test_snapshot_diff_classifies_added_elements() -> None:
    baseline = create_sample_qsg_topology()
    current = create_sample_qsg_topology()
    current.add_node("client-3", NodeClass.CLIENT, role="new_device")
    current.add_edge("relay-1", "client-3", EdgeClass.TRANSPORT)

    differ = SnapshotDiffer(baseline)
    diff = differ.diff(current)

    assert diff.has_drifted is True
    assert [c.element_id for c in diff.added_nodes] == ["client-3"]
    assert [c.element_id for c in diff.added_edges] == ["relay-1 -> client-3"]
    assert differ.classify_severity(diff) == {
        "info": 0,
        "warning": 2,
        "error": 0,
        "critical": 0,
    }
    assert json.loads(differ.to_json(diff))["has_drifted"] is True


def test_qsg_mapping_and_integration_validation() -> None:
    mapper = QSGMapper(create_sample_qsg_topology())

    assert len(mapper.map_all_nodes()) == 11
    assert mapper.map_node("missing") is None
    assert mapper.get_component_nodes(QSGComponent.QRNG) == ["source-1"]
    assert len(mapper.get_data_flows()) == 14

    errors = mapper.validate_integration()
    assert "Missing required flow: qrng -> entropy_validator" in errors


def test_graph_round_trip_preserves_fingerprint() -> None:
    tig = create_sample_qsg_topology()
    payload = copy.deepcopy(tig.to_dict())

    restored = TopologyIntegrityGraph.from_dict(payload)

    assert restored.compute_fingerprint() == tig.compute_fingerprint()
    assert restored.graph.number_of_nodes() == tig.graph.number_of_nodes()
    assert restored.graph.number_of_edges() == tig.graph.number_of_edges()
