"""Tests for the deterministic audit script.

The tests use small synthetic repositories so each check has a positive and a
negative case without depending on the real repository's git or LFS state.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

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


def test_a004_flags_top_level_vault_import_in_metatron_adapter(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "packages" / "agi_model_integrations" / "metatron_adapter.py",
        "from tmt_quantum_vault.orchestration import AgentOrchestrator\n",
    )

    ctx, findings = _run(root)

    a004 = [f for f in findings if f.id == "A004"]
    assert len(a004) == 1
    assert a004[0].path == "packages/agi_model_integrations/metatron_adapter.py"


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


def _git_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(
        ["git", "config", "user.email", "audit@example.com"], cwd=root, check=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Audit Test"], cwd=root, check=True
    )
    _write(root / "tracked.txt", "tracked\n")
    subprocess.run(["git", "add", "tracked.txt"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)


def test_build_context_reads_git_metadata_and_tracked_files(tmp_path) -> None:
    root = tmp_path / "gitrepo"
    _git_repo(root)

    ctx = audit_tool.build_context(root)

    assert ctx.is_git is True
    assert ctx.head_commit != "unknown"
    assert ctx.branch in {"main", "master"}
    assert "tracked.txt" in ctx.tracked_files
    items = dict(audit_tool._iter_tracked_or_all(ctx))
    assert items["tracked.txt"] == root / "tracked.txt"


def test_helper_edge_cases(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    ctx = audit_tool.build_context(root)

    assert audit_tool._read_text(root / "missing.txt") == ""
    assert audit_tool._read_text(root / "requirements.txt", limit=2) == ""
    assert audit_tool._read_bytes(root / "missing.bin") == b""
    assert audit_tool._read_bytes(root / "requirements.txt", limit=2) == b""

    outside = tmp_path / "outside.py"
    outside.write_text("x = 1\n", encoding="utf-8")
    assert audit_tool._relative(outside, ctx) == outside.as_posix()

    assert audit_tool._is_excluded(Path(".venv") / "x.py") is True
    assert audit_tool._is_excluded(Path("src") / "x.py") is False

    assert audit_tool._poetry_dependency_names("no dependencies") == set()
    assert audit_tool._poetry_dependency_names(
        '[tool.poetry.dependencies]\n'
        'python = ">=3.10"\n'
        "# comment\n"
        'Foo_Bar = "1"\n'
        'broken line\n'
    ) == {"foo-bar"}

    assert audit_tool._requirement_names(
        "-r other.txt\n--index-url https://x\n"
        "git+https://example/x\nhttp://example/y\n"
        "# comment\nFoo.Bar>=1\n!!!\n"
    ) == {"foo-bar"}

    no_tests = tmp_path / "no-tests"
    no_tests.mkdir()
    assert audit_tool._test_text(no_tests) == ""
    assert list(audit_tool._iter_raw_json(audit_tool.build_context(no_tests))) == []
    assert audit_tool._source_count("not-an-int") == 0
    assert audit_tool._source_count("3") == 3


def test_secret_name_classifier() -> None:
    assert audit_tool._looks_secret(".env") is True
    assert audit_tool._looks_secret(".env.production") is True
    assert audit_tool._looks_secret(".env.custom") is True
    assert audit_tool._looks_secret(".env.example") is False
    assert audit_tool._looks_secret("id_rsa") is True
    assert audit_tool._looks_secret("id_rsa.pub") is True
    assert audit_tool._looks_secret("server.pem") is True
    assert audit_tool._looks_secret("notes.txt") is False


def test_g004_reports_missing_tests_directory(tmp_path) -> None:
    root = tmp_path / "notests"
    _write(root / "src" / "pkg" / "__init__.py", "")

    findings = audit_tool.check_G004_untested_packages(
        audit_tool.build_context(root)
    )

    assert [finding.id for finding in findings] == ["G004"]
    assert findings[0].path == "tests/"


def test_a001_unknown_class_and_missing_purity(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "raw_hardware" / "unknown.json",
        json.dumps({"measurement_class": "not-a-class"}),
    )
    _write(
        root / "raw_hardware" / "no-purity.json",
        json.dumps(
            {
                "measurement_class": "measurement_clean",
                "provider_path": {"sources": {}},
                "config": {
                    "no_fallback": True,
                    "require_single_backend": True,
                },
                "measurement_requirements": [],
            }
        ),
    )

    findings = audit_tool.check_A001_measurement_class_integrity(
        audit_tool.build_context(root)
    )
    by_path = {finding.path: finding for finding in findings}

    assert by_path["raw_hardware/unknown.json"].severity == "WARNING"
    assert by_path["raw_hardware/no-purity.json"].severity == "CRITICAL"
    assert any(
        "purity" in violation
        for violation in by_path["raw_hardware/no-purity.json"].evidence["violations"]
    )


def test_a002_zero_byte_json(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    (root / "raw_hardware" / "zero.json").write_bytes(b"")

    findings = audit_tool.check_A002_raw_evidence_json(
        audit_tool.build_context(root)
    )

    zero = [finding for finding in findings if finding.path == "raw_hardware/zero.json"]
    assert len(zero) == 1
    assert zero[0].severity == "WARNING"


def test_a004_syntax_importfrom_and_syspath(tmp_path) -> None:
    package = tmp_path / "repo" / "packages" / "agi_model_integrations"

    _write(package / "tmt_vault_integration.py", "def broken(:\n")
    findings = audit_tool.check_A004_vault_integration_is_opt_in(
        audit_tool.build_context(tmp_path / "repo")
    )
    assert any(finding.id == "A004" for finding in findings)

    _write(
        package / "tmt_vault_integration.py",
        "from tmt_quantum_vault.orchestration import AgentOrchestrator\n",
    )
    findings = audit_tool.check_A004_vault_integration_is_opt_in(
        audit_tool.build_context(tmp_path / "repo")
    )
    assert any(finding.title.startswith("Vault integration imports") for finding in findings)

    _write(
        package / "tmt_vault_integration.py",
        "import sys\nsys.path.insert(0, 'TMT_Quantum_Vault-')\n"
        "ensure_vault_repo_on_syspath()\n",
    )
    findings = audit_tool.check_A004_vault_integration_is_opt_in(
        audit_tool.build_context(tmp_path / "repo")
    )
    assert len([finding for finding in findings if finding.id == "A004"]) == 2


def test_a005_syntax_and_missing_symbols(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    phi = root / "phi_recursive_validation.py"

    _write(phi, "def broken(:\n")
    findings = audit_tool.check_A005_measurement_classifier_guard(
        audit_tool.build_context(root)
    )
    assert any("does not parse" in finding.title for finding in findings)

    _write(phi, "class GenerationRecord:\n    is_fallback: bool = False\n")
    findings = audit_tool.check_A005_measurement_classifier_guard(
        audit_tool.build_context(root)
    )
    assert any("classify_measurement() is missing" in finding.title for finding in findings)

    _write(
        phi,
        "def classify_measurement(config, provider_purity, provider_sources=None):\n"
        "    return 'production_resilient'\n",
    )
    findings = audit_tool.check_A005_measurement_classifier_guard(
        audit_tool.build_context(root)
    )
    assert any("GenerationRecord is missing" in finding.title for finding in findings)

    _write(
        phi,
        "def classify_measurement(config, provider_purity):\n"
        "    return 'production_resilient'\n"
        "class GenerationRecord:\n"
        "    is_fallback: bool = False\n",
    )
    findings = audit_tool.check_A005_measurement_classifier_guard(
        audit_tool.build_context(root)
    )
    assert any("ignores provider_sources" in finding.title for finding in findings)


def test_run_audit_converts_exceptions_to_info(tmp_path, monkeypatch) -> None:
    ctx = audit_tool.build_context(_clean_repo(tmp_path))

    def boom(_ctx):
        raise RuntimeError("boom")

    monkeypatch.setattr(audit_tool, "CHECK_REGISTRY", [boom])
    findings = audit_tool.run_audit(ctx)

    assert len(findings) == 1
    assert findings[0].id == "INTERNAL-ERROR-boom"
    assert findings[0].severity == "INFO"


def test_render_console_and_markdown_cover_finding_fields(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    ctx = audit_tool.build_context(root)
    finding = audit_tool.Finding(
        id="G999",
        title="Example finding",
        severity="WARNING",
        category="example",
        path="example.py",
        lines=(3, 5),
        evidence={"key": "value"},
        why_it_matters="Because it matters.",
        remediation="Fix it.",
    )
    report = audit_tool.build_report(ctx, [finding])

    console = audit_tool.render_console(report, "INFO")
    assert "G999" in console
    assert "example.py:3-5" in console
    assert "Category summary" in console

    markdown = audit_tool.render_markdown(report, "INFO")
    assert "**Evidence:**" in markdown
    assert "**Remediation:**" in markdown
    assert "`example.py:3-5`" in markdown

    empty = audit_tool.render_markdown(audit_tool.build_report(ctx, []), "INFO")
    assert "_No findings at or above the severity floor._" in empty


def test_prune_and_non_quiet_main(tmp_path, capsys) -> None:
    output = tmp_path / "reports"
    output.mkdir()
    for index in range(3):
        stamp = f"2026010{index}T000000Z"
        (output / f"deterministic_audit_{stamp}.json").write_text("{}", encoding="utf-8")
        (output / f"deterministic_audit_{stamp}.md").write_text("x", encoding="utf-8")

    audit_tool.prune_old_reports(output, keep=1)

    assert len(list(output.glob("deterministic_audit_*.json"))) == 1
    assert len(list(output.glob("deterministic_audit_*.md"))) == 1

    root = _clean_repo(tmp_path)
    code = audit_tool.main(
        [
            "--repo-root",
            str(root),
            "--output-dir",
            str(tmp_path / "main-reports"),
            "--keep",
            "1",
        ]
    )
    assert code == 0
    captured = capsys.readouterr().out
    assert "Reports:" in captured
    assert "deterministic_audit_" in captured


def test_g004_skip_branches(tmp_path) -> None:
    no_src = tmp_path / "no-src"
    no_src.mkdir()
    assert audit_tool.check_G004_untested_packages(
        audit_tool.build_context(no_src)
    ) == []

    root = tmp_path / "g4"
    _write(root / "src" / "loose.txt", "x")
    _write(root / "src" / "pkg" / "core.py", "x = 1\n")
    _write(root / "src" / "stem_pkg" / "__init__.py", "")
    _write(root / "src" / "stem_pkg" / "core.py", "x = 1\n")
    _write(root / "tests" / "test_stems.py", "core\n")

    assert audit_tool.check_G004_untested_packages(
        audit_tool.build_context(root)
    ) == []


def test_a001_require_single_backend_branch(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "raw_hardware" / "flag.json",
        json.dumps(
            {
                "measurement_class": "measurement_clean",
                "provider_path": {"purity": 1.0, "sources": {"ollama_local": 1}},
                "config": {
                    "no_fallback": True,
                    "require_single_backend": False,
                },
                "measurement_requirements": [],
            }
        ),
    )

    findings = audit_tool.check_A001_measurement_class_integrity(
        audit_tool.build_context(root)
    )

    flag = [finding for finding in findings if finding.path == "raw_hardware/flag.json"]
    assert len(flag) == 1
    assert any(
        "require_single_backend" in violation
        for violation in flag[0].evidence["violations"]
    )


def test_a005_provider_sources_name_branch(tmp_path) -> None:
    root = _clean_repo(tmp_path)
    _write(
        root / "phi_recursive_validation.py",
        "def classify_measurement(config, provider_purity):\n"
        "    provider_sources = {}\n"
        "    return 'production_resilient'\n"
        "class GenerationRecord:\n"
        "    is_fallback: bool = False\n",
    )

    assert (
        audit_tool.check_A005_measurement_classifier_guard(
            audit_tool.build_context(root)
        )
        == []
    )


def test_prune_keep_zero_is_noop(tmp_path) -> None:
    output = tmp_path / "keep-zero"
    output.mkdir()
    (output / "deterministic_audit_1.json").write_text("{}", encoding="utf-8")
    (output / "deterministic_audit_1.md").write_text("x", encoding="utf-8")

    audit_tool.prune_old_reports(output, keep=0)

    assert len(list(output.glob("deterministic_audit_*"))) == 2
