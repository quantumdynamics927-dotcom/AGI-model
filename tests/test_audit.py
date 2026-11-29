"""Tests for the deterministic audit script.

The tests use small synthetic repositories so each check has a positive and a
negative case without depending on the real repository's git or LFS state.
"""

from __future__ import annotations

import json

from tools import audit as audit_tool


def _write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _clean_repo(tmp_path):
    root = tmp_path / "repo"
    _write(
        root / "pyproject.toml",
        '[tool.poetry.dependencies]\npython = ">=3.10"\nnetworkx = "^3.0"\n',
    )
    _write(root / "requirements.txt", "networkx>=3.0\n")
    _write(root / "poetry.lock", "")
    _write(root / "tests" / "test_sample.py", "from sample_pkg import thing\n")
    _write(root / "src" / "sample_pkg" / "__init__.py", "")
    _write(root / "src" / "sample_pkg" / "core.py", "thing = 1\n")
    _write(
        root / "raw_hardware" / "measurement.json",
        json.dumps(
            {
                "measurement_class": "measurement_clean",
                "provider_path": {
                    "purity": 1.0,
                    "sources": {"ollama_local": 40},
                },
                "config": {
                    "no_fallback": True,
                    "require_single_backend": True,
                },
                "measurement_requirements": ["provider_purity == 1.0"],
            }
        ),
    )
    return root


def _run(root):
    ctx = audit_tool.build_context(root)
    return ctx, audit_tool.run_audit(ctx)


def test_clean_repository_has_no_findings(tmp_path) -> None:
    root = _clean_repo(tmp_path)

    ctx, findings = _run(root)

    assert ctx.is_git is False
    assert findings == []


def test_g001_flags_env_file(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(root / ".env", "TOKEN=not-a-real-secret\n")

    ctx, findings = _run(root)

    assert [f.id for f in findings] == ["G001"]
    assert findings[0].severity == "CRITICAL"


def test_g002_flags_dependency_missing_from_requirements(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(root / "requirements.txt", "numpy>=1.26.0\n")

    ctx, findings = _run(root)

    g002 = [f for f in findings if f.id == "G002"]
    assert len(g002) == 1
    assert "networkx" in g002[0].evidence["missing_from_requirements"]


def test_g003_flags_absolute_user_path(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    # Build the literal at runtime so this test file does not itself contain
    # a path that G003 would flag.
    absolute_path = "/" + "home/alice/private/cache"
    _write(
        root / "src" / "sample_pkg" / "bad.py",
        f'CACHE = "{absolute_path}"\n',
    )

    ctx, findings = _run(root)

    g003 = [f for f in findings if f.id == "G003"]
    assert len(g003) == 1
    expected_prefix = "/" + "home/alice"
    assert expected_prefix in g003[0].evidence["matches"][0]


def test_g004_flags_package_without_tests(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(root / "src" / "untested" / "__init__.py", "")

    ctx, findings = _run(root)

    g004 = [f for f in findings if f.id == "G004"]
    assert len(g004) == 1
    assert g004[0].path == "src/untested"


def test_g005_suggests_lockfile_when_absent(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    (root / "poetry.lock").unlink()

    ctx, findings = _run(root)

    g005 = [f for f in findings if f.id == "G005"]
    assert len(g005) == 1
    assert g005[0].severity == "SUGGESTION"


def test_a001_flags_clean_label_with_fallback_only_sources(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "raw_hardware" / "measurement.json",
        json.dumps(
            {
                "measurement_class": "measurement_clean",
                "provider_path": {
                    "purity": 1.0,
                    "sources": {"fallback": 40},
                },
                "config": {
                    "no_fallback": False,
                    "require_single_backend": True,
                },
                "measurement_requirements": ["provider_purity == 1.0"],
            }
        ),
    )

    ctx, findings = _run(root)

    a001 = [f for f in findings if f.id == "A001"]
    assert len(a001) == 1
    assert a001[0].severity == "CRITICAL"
    assert "fallback sources present" in " ".join(a001[0].evidence["violations"])


def test_a002_skips_lfs_pointer_json(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    pointer = (
        "version https://git-lfs.github.com/spec/v1\n"
        "oid sha256:0123456789abcdef\n"
        "size 3008\n"
    )
    _write(root / "raw_hardware" / "lfs_artifact.json", pointer)

    ctx, findings = _run(root)

    assert [f for f in findings if f.id == "A002"] == []


def test_a002_flags_invalid_and_empty_json(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(root / "raw_hardware" / "broken.json", "{not json")
    _write(root / "raw_hardware" / "empty.json", "{}")

    ctx, findings = _run(root)

    a002 = [f for f in findings if f.id == "A002"]
    assert {f.path for f in a002} == {
        "raw_hardware/broken.json",
        "raw_hardware/empty.json",
    }
    by_path = {f.path: f for f in a002}
    assert by_path["raw_hardware/broken.json"].severity == "CRITICAL"
    assert by_path["raw_hardware/empty.json"].severity == "WARNING"


def test_a003_flags_missing_measurement_provenance(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "raw_hardware" / "measurement.json",
        json.dumps({"measurement_class": "measurement_mixed"}),
    )

    ctx, findings = _run(root)

    a003 = [f for f in findings if f.id == "A003"]
    assert len(a003) == 1
    assert set(a003[0].evidence["missing_fields"]) == {
        "config",
        "provider_path",
        "measurement_requirements",
    }


def test_a004_flags_top_level_vault_import(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "packages" / "agi_model_integrations" / "tmt_vault_integration.py",
        "import tmt_quantum_vault\n",
    )

    ctx, findings = _run(root)

    a004 = [f for f in findings if f.id == "A004"]
    assert len(a004) == 1
    assert a004[0].severity == "CRITICAL"


def test_a005_flags_or_based_classifier_and_missing_field(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "phi_recursive_validation.py",
        "def classify_measurement(config, provider_purity):\n"
        "    if config.no_fallback or config.require_single_backend:\n"
        "        return 'measurement_clean'\n"
        "    return 'production_resilient'\n"
        "\n"
        "class GenerationRecord:\n"
        "    pass\n",
    )

    ctx, findings = _run(root)

    a005 = [f for f in findings if f.id == "A005"]
    assert any(f.severity == "CRITICAL" for f in a005)
    assert any("OR" in f.title for f in a005)
    assert any("is_fallback" in f.title for f in a005)


def test_main_writes_report_and_returns_zero_for_clean_repo(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    output = tmp_path / "reports"

    code = audit_tool.main(
        [
            "--repo-root",
            str(root),
            "--output-dir",
            str(output),
            "--quiet",
        ]
    )

    assert code == 0
    reports = list(output.glob("deterministic_audit_*.json"))
    assert len(reports) == 1
    payload = json.loads(reports[0].read_text(encoding="utf-8"))
    assert payload["schema_version"] == audit_tool.SCHEMA_VERSION
    assert payload["totals"]["total"] == 0


def test_main_returns_one_for_critical_findings(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(root / ".env", "TOKEN=not-a-real-secret\n")

    code = audit_tool.main(
        [
            "--repo-root",
            str(root),
            "--output-dir",
            str(tmp_path / "reports"),
            "--quiet",
        ]
    )

    assert code == 1
