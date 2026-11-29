"""Regression tests for measurement-class attribution.

A provider-purity value of 1.0 only means "one source dominated"; it does not
prove that the source was a real model backend. These tests pin the stricter
contract: ``measurement_clean`` requires both measurement flags and no
fallback provider source.
"""

from __future__ import annotations

from phi_recursive_validation import (
    GenerationRecord,
    PhiMetrics,
    PhiRecursiveValidation,
    PhiValidationConfig,
    classify_measurement,
)


def _config(*, no_fallback: bool, require_single_backend: bool) -> PhiValidationConfig:
    return PhiValidationConfig(
        no_fallback=no_fallback,
        require_single_backend=require_single_backend,
    )


def test_clean_requires_both_flags_and_no_fallback_sources() -> None:
    config = _config(no_fallback=True, require_single_backend=True)

    assert (
        classify_measurement(config, 1.0, {"ollama_local": 40})
        == "measurement_clean"
    )


def test_fallback_only_run_is_never_clean_even_at_purity_one() -> None:
    # 40/40 fallback samples, purity 1.0, no_fallback=False. The old
    # ``no_fallback OR require_single_backend`` classifier called this clean.
    config = _config(no_fallback=False, require_single_backend=True)

    assert (
        classify_measurement(config, 1.0, {"fallback": 40})
        == "measurement_mixed"
    )


def test_clean_requires_no_fallback_even_with_single_real_backend() -> None:
    config = _config(no_fallback=False, require_single_backend=True)

    assert (
        classify_measurement(config, 1.0, {"ollama_local": 40})
        == "production_resilient"
    )


def test_mixed_purity_is_mixed_regardless_of_flags() -> None:
    config = _config(no_fallback=True, require_single_backend=True)

    assert (
        classify_measurement(config, 0.75, {"ollama_local": 30, "fallback": 10})
        == "measurement_mixed"
    )


def test_generation_record_persists_fallback_provenance() -> None:
    record = GenerationRecord(
        run_id="r1",
        timestamp="2026-01-01T00:00:00",
        prompt_hash="abc",
        prompt_family="neutral_emergence",
        prompt_type="test",
        model_id="m",
        runtime_backend="fallback",
        framework_version="1.0.0",
        prompt_text="p",
        generated_text="g",
        generation_tokens=1,
        inference_time_ms=1.0,
        metrics=PhiMetrics(),
        actual_backend="fallback",
        is_fallback=True,
    )

    assert record.to_dict()["is_fallback"] is True


def test_run_single_generation_marks_fallback_backend() -> None:
    framework = PhiRecursiveValidation(
        PhiValidationConfig(no_fallback=False, require_single_backend=False)
    )

    record = framework.run_single_generation(
        "Describe emergence.",
        "neutral_emergence",
        "test",
        "llama3",
        "fallback",
    )

    assert record.actual_backend == "fallback"
    assert record.is_fallback is True
    assert record.to_dict()["is_fallback"] is True
