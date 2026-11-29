"""Lightweight tests for the portable results-directory changes."""

from __future__ import annotations

import importlib
from pathlib import Path

import quantum_calibration_framework as calibration
import quantum_hardware_validation as hardware
import quantum_results_analysis as results


def test_hardware_default_results_dir_is_project_relative(monkeypatch) -> None:
    monkeypatch.delenv("QUANTUM_RESULTS_DIR", raising=False)

    module = importlib.reload(hardware)

    assert module.DEFAULT_RESULTS_DIR == (
        Path(module.__file__).resolve().parent / "raw_hardware"
    )


def test_calibration_main_uses_quantum_results_dir(
    tmp_path, monkeypatch
) -> None:
    results_dir = tmp_path / "calibration-results"
    results_dir.mkdir()
    for job_id in ("d7854nak86tc739us8o0", "d7854nik86tc739us8p0"):
        (results_dir / f"job-{job_id}-result.json").write_text(
            "{}", encoding="utf-8"
        )
    monkeypatch.setenv("QUANTUM_RESULTS_DIR", str(results_dir))
    monkeypatch.chdir(tmp_path)

    def fake_analysis(result_path, info_path, predicted_phi, calibrator):
        job_id = result_path.name.split("-")[1]
        metadata = calibration.HardwareMetadata(
            job_id=job_id,
            gene="OXT",
            backend="ibm_fez",
            shots=16,
            execution_time_seconds=1.0,
            cost=0,
        )
        return calibration.ValidationResult(
            metadata=metadata,
            predicted_phi=predicted_phi,
            measured_phi=predicted_phi - 0.01,
            raw_phi=predicted_phi - 0.01,
            deviation=0.01,
            absolute_deviation=0.01,
            tolerance=0.15,
            passed=True,
            entropy=1.0,
            mean_probability=0.5,
            std_probability=0.1,
            top_active_bits=[0, 1],
        )

    monkeypatch.setattr(calibration, "analyze_job_with_calibration", fake_analysis)

    calibration.main()

    assert (tmp_path / "quantum_calibration_report.json").is_file()


def test_hardware_main_uses_quantum_results_dir(tmp_path, monkeypatch) -> None:
    results_dir = tmp_path / "hardware-results"
    results_dir.mkdir()
    job_file = results_dir / "job-d7854nak86tc739us8o0-result.json"
    job_file.write_text("{}", encoding="utf-8")

    monkeypatch.setenv("QUANTUM_RESULTS_DIR", str(results_dir))
    module = importlib.reload(hardware)
    monkeypatch.chdir(tmp_path)

    def fake_analyze(_path):
        return {
            "job_id": "d7854nak86tc739us8o0",
            "gene": "OXT",
            "duration_seconds": 1.0,
            "num_bits": 2,
            "fields": {
                "meas": {
                    "num_shots": 16,
                    "validation_passed": True,
                    "phi_resonance": 0.75,
                    "expected_resonance": 0.786,
                    "resonance_deviation": 0.036,
                    "statistics": {
                        "mean_probability": 0.5,
                        "std_probability": 0.1,
                        "entropy": 0.7,
                        "top_bits": [0, 1],
                    },
                }
            },
        }

    monkeypatch.setattr(module, "analyze_job_result", fake_analyze)

    module.main()

    assert (tmp_path / "quantum_hardware_validation_report.txt").is_file()


def test_results_analysis_main_uses_quantum_results_dir(
    tmp_path, monkeypatch, capsys
) -> None:
    results_dir = tmp_path / "analysis-results"
    results_dir.mkdir()
    monkeypatch.setenv("QUANTUM_RESULTS_DIR", str(results_dir))
    monkeypatch.chdir(tmp_path)

    results.main()

    output = capsys.readouterr().out
    assert "QUANTUM JOB RESULTS ANALYSIS" in output
    assert "File not found:" in output
