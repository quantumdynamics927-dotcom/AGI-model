#!/usr/bin/env python3
"""Deterministic, stdlib-only repository audit for AGI-model.

The audit deliberately does not import project code, does not read binary
secrets, and does not replace the existing security scanners (bandit, safety,
semgrep, pip-audit, Trivy) or the pytest suite. It surfaces a small, stable
set of cross-cutting findings that are easy to regress:

Generic checks
--------------
G001  Tracked secret material (.env, private keys, credentials).
G002  Poetry dependencies missing from requirements.txt.
G003  Absolute, user-specific paths in tracked source/config files.
G004  Python package under ``src/`` without any test reference.
G005  No Python dependency lockfile.

AGI-model-specific checks
-------------------------
A001  ``measurement_clean`` artifacts contradicted by provider/config data.
A002  Raw hardware evidence JSON that is empty or unparseable (LFS-aware).
A003  Measurement artifacts missing provenance fields.
A004  Vault integration importing Vault at module load instead of opt-in.
A005  Measurement classifier regressing to an ``OR`` fallback rule or losing
      the persisted ``is_fallback`` provenance field.

Every check is best-effort and never raises out of the registry. The process
exits 1 only when a CRITICAL finding is present, so CI can gate on real
integrity failures without treating suggestions as build breakers.

Usage:
    python tools/audit.py
    python tools/audit.py --severity-floor WARNING
    python tools/audit.py --repo-root /path/to/repo --output-dir ./audit_reports
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

TOOL_NAME = "tools/audit.py"
TOOL_VERSION = "1.0.0"
SCHEMA_VERSION = "1.0"

SEVERITY_RANK = {"CRITICAL": 4, "WARNING": 3, "SUGGESTION": 2, "INFO": 1}
SEVERITIES = ("CRITICAL", "WARNING", "SUGGESTION", "INFO")

EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "venv",
        "env",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "node_modules",
        "__pycache__",
        ".claude",
        "audit_reports",
        "dist",
        "build",
        ".eggs",
        ".tox",
        ".idea",
        ".vscode",
    }
)

PYTHON_LOCKFILES = (
    "poetry.lock",
    "requirements.lock",
    "requirements.in",
    "uv.lock",
    "Pipfile.lock",
    "pdm.lock",
)

LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/v1"

SOURCE_EXTENSIONS = frozenset({".py", ".toml", ".yml", ".yaml", ".json", ".cfg", ".ini", ".sh", ".ps1"})
TEST_SUFFIXES = (".py",)

MEASUREMENT_CLASSES = frozenset(
    {"measurement_clean", "measurement_mixed", "production_resilient"}
)

MAX_TEXT_BYTES = 1_000_000
MAX_RAW_BYTES = 5_000_000

ABSOLUTE_USER_PATH_RE = re.compile(
    r"(?<![\w.-])("
    r"/home/[A-Za-z0-9._-]+"
    r"|/Users/[A-Za-z0-9._-]+"
    r"|/mnt/[A-Za-z]/"
    r"|[A-Za-z]:\\Users\\[^\\\s\"']+"
    r")"
)

SECRET_BASENAMES = frozenset(
    {
        ".env",
        ".env.local",
        ".env.production",
        ".env.development",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "credentials.json",
        "secrets.json",
        "secret_key.bin",
    }
)
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
SECRET_EXEMPT_WORDS = ("example", "sample", "template", "placeholder")


# ══════════════════════════════════════════════════════════════════════════════
# DATA MODELS
# ══════════════════════════════════════════════════════════════════════════════


@dataclass
class Finding:
    """A single audit finding."""

    id: str
    title: str
    severity: str
    category: str
    path: str | None
    lines: tuple[int, int] | None = None
    evidence: dict[str, Any] = field(default_factory=dict)
    why_it_matters: str = ""
    remediation: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["lines"] = list(self.lines) if self.lines is not None else None
        return payload


@dataclass
class AuditContext:
    """Repository state captured once and shared by every check."""

    repo_root: Path
    is_git: bool = False
    head_commit: str = "unknown"
    branch: str = "unknown"
    tracked_files: set[str] = field(default_factory=set)
    pyproject_text: str = ""
    requirements_text: str = ""


# ══════════════════════════════════════════════════════════════════════════════
# CONTEXT AND UTILITIES
# ══════════════════════════════════════════════════════════════════════════════


def _run_git(repo_root: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo_root)] + args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def build_context(repo_root: Path) -> AuditContext:
    """Build the shared audit context from git and top-level manifests."""
    root = repo_root.resolve()
    ctx = AuditContext(repo_root=root, is_git=(root / ".git").exists())

    if ctx.is_git:
        head = _run_git(root, ["rev-parse", "HEAD"])
        if head.returncode == 0:
            ctx.head_commit = head.stdout.strip() or "unknown"
        branch = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
        if branch.returncode == 0:
            ctx.branch = branch.stdout.strip() or "unknown"
        tracked = _run_git(root, ["ls-files"])
        if tracked.returncode == 0:
            ctx.tracked_files = {
                line.strip() for line in tracked.stdout.splitlines() if line.strip()
            }

    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        ctx.pyproject_text = _read_text(pyproject)
    requirements = root / "requirements.txt"
    if requirements.is_file():
        ctx.requirements_text = _read_text(requirements)
    return ctx


def _read_text(path: Path, limit: int = MAX_TEXT_BYTES) -> str:
    try:
        if path.stat().st_size > limit:
            return ""
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _is_excluded(path: Path) -> bool:
    return any(part in EXCLUDED_DIRS for part in path.parts)


def _relative(path: Path, ctx: AuditContext) -> str:
    try:
        return path.resolve().relative_to(ctx.repo_root).as_posix()
    except ValueError:
        return path.as_posix()


def _iter_tracked_or_all(ctx: AuditContext) -> Iterable[tuple[str, Path]]:
    """Yield (relative path, absolute path) for tracked (or all local) files."""
    if ctx.is_git:
        for rel in sorted(ctx.tracked_files):
            path = ctx.repo_root / rel
            if path.is_file() and not _is_excluded(path):
                yield rel, path
        return
    for path in sorted(ctx.repo_root.rglob("*")):
        if path.is_file() and not _is_excluded(path):
            yield _relative(path, ctx), path


def _read_bytes(path: Path, limit: int = MAX_RAW_BYTES) -> bytes:
    try:
        if path.stat().st_size > limit:
            return b""
        return path.read_bytes()
    except OSError:
        return b""


def _is_lfs_pointer(raw: bytes) -> bool:
    return raw.lstrip().startswith(LFS_POINTER_PREFIX)


def _normalize_package(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _poetry_dependency_names(pyproject_text: str) -> set[str]:
    """Extract [tool.poetry.dependencies] keys without requiring tomllib (3.10)."""
    match = re.search(
        r"(?ms)^\[tool\.poetry\.dependencies\]\s*$\n(.*?)(?=^\[|\Z)",
        pyproject_text,
    )
    if not match:
        return set()
    names: set[str] = set()
    for raw_line in match.group(1).splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or "=" not in line:
            continue
        key = line.split("=", 1)[0].strip().strip("'\"")
        if key and key != "python":
            names.add(_normalize_package(key))
    return names


def _requirement_names(requirements_text: str) -> set[str]:
    names: set[str] = set()
    for raw_line in requirements_text.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith(("-r", "--", "-e", "git+", "http")):
            continue
        match = re.match(r"^([A-Za-z0-9_.-]+)", line)
        if match:
            names.add(_normalize_package(match.group(1)))
    return names


def _test_text(repo_root: Path) -> str:
    tests_dir = repo_root / "tests"
    if not tests_dir.is_dir():
        return ""
    chunks: list[str] = []
    for path in sorted(tests_dir.rglob("*")):
        if path.is_file() and path.suffix in TEST_SUFFIXES and not _is_excluded(path):
            chunks.append(_read_text(path))
    return "\n".join(chunks)


def _iter_raw_json(ctx: AuditContext) -> Iterable[Path]:
    raw_dir = ctx.repo_root / "raw_hardware"
    if not raw_dir.is_dir():
        return
    for path in sorted(raw_dir.rglob("*.json")):
        if path.is_file() and not _is_excluded(path):
            yield path


def _artifact_status(path: Path) -> tuple[str, Any, str | None]:
    """Return (status, parsed_data, detail).

    status is one of: lfs, empty, invalid, json.
    """
    raw = _read_bytes(path)
    if _is_lfs_pointer(raw):
        return "lfs", None, None
    if not raw:
        return "empty", None, None
    try:
        return "json", json.loads(raw.decode("utf-8")), None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return "invalid", None, str(exc)


def _source_count(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


# ══════════════════════════════════════════════════════════════════════════════
# GENERIC CHECKS
# ══════════════════════════════════════════════════════════════════════════════


def _looks_secret(rel_path: str) -> bool:
    path = Path(rel_path)
    name = path.name.lower()
    stem = path.stem.lower()
    if any(word in name for word in SECRET_EXEMPT_WORDS):
        return False
    if name in SECRET_BASENAMES:
        return True
    if name.startswith(".env.") and name not in (".env.example",):
        return True
    if stem in {"id_rsa", "id_dsa", "id_ecdsa", "id_ed25519"}:
        return True
    return name.endswith(SECRET_SUFFIXES)


def check_G001_tracked_secrets(ctx: AuditContext) -> list[Finding]:
    """Flag tracked secret material without reading its contents."""
    findings: list[Finding] = []
    for rel, _path in _iter_tracked_or_all(ctx):
        if not _looks_secret(rel):
            continue
        findings.append(
            Finding(
                id="G001",
                title=f"Secret-like file is tracked: {rel}",
                severity="CRITICAL",
                category="secrets",
                path=rel,
                evidence={"tracked": ctx.is_git},
                why_it_matters=(
                    "A committed private key, credential file, or .env can be "
                    "cloned by anyone with repository access. Rotating the "
                    "secret does not remove it from git history."
                ),
                remediation=(
                    "Remove the file with `git rm --cached`, rotate the secret, "
                    "add the path to .gitignore, and purge history if it was "
                    "pushed."
                ),
            )
        )
    return findings


def check_G002_dependency_drift(ctx: AuditContext) -> list[Finding]:
    """Compare Poetry dependencies with requirements.txt."""
    poetry = _poetry_dependency_names(ctx.pyproject_text)
    requirements = _requirement_names(ctx.requirements_text)
    missing = sorted(poetry - requirements)
    if not missing:
        return []
    return [
        Finding(
            id="G002",
            title="Poetry dependencies are missing from requirements.txt",
            severity="WARNING",
            category="reproducibility",
            path="pyproject.toml",
            evidence={
                "missing_from_requirements": missing,
                "poetry_dependencies": sorted(poetry),
            },
            why_it_matters=(
                "CI and fresh clones install requirements.txt. A dependency "
                "declared only in pyproject.toml can be absent at runtime, "
                "producing import failures that local Poetry environments hide."
            ),
            remediation=(
                "Add the missing package(s) to requirements.txt, or remove the "
                "unused declaration from [tool.poetry.dependencies]."
            ),
        )
    ]


def check_G003_absolute_user_paths(ctx: AuditContext) -> list[Finding]:
    """Find absolute home/workspace paths in tracked source and config."""
    findings: list[Finding] = []
    for rel, path in _iter_tracked_or_all(ctx):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        text = _read_text(path)
        if not text:
            continue
        matches = list(ABSOLUTE_USER_PATH_RE.finditer(text))
        if not matches:
            continue
        first = matches[0]
        line_no = text[: first.start()].count("\n") + 1
        findings.append(
            Finding(
                id="G003",
                title=f"Absolute user-specific path in {rel}",
                severity="WARNING",
                category="portability",
                path=rel,
                lines=(line_no, line_no),
                evidence={
                    "matches": sorted({m.group(1) for m in matches})[:10],
                    "occurrences": len(matches),
                },
                why_it_matters=(
                    "An absolute /home, /Users, /mnt, or C:\\Users path ties "
                    "the repository to one machine and may leak a username."
                ),
                remediation=(
                    "Use a path relative to the repository root or read the "
                    "location from an environment variable/config file."
                ),
            )
        )
    return findings


def check_G004_untested_packages(ctx: AuditContext) -> list[Finding]:
    """Flag source packages that no test file mentions."""
    src_dir = ctx.repo_root / "src"
    if not src_dir.is_dir():
        return []
    tests_text = _test_text(ctx.repo_root)
    if not tests_text:
        return [
            Finding(
                id="G004",
                title="No test files found under tests/",
                severity="WARNING",
                category="test-coverage",
                path="tests/",
                evidence={"source_dir": "src/"},
                why_it_matters="Source packages have no regression net.",
                remediation="Add pytest tests for each src/ package.",
            )
        ]

    findings: list[Finding] = []
    for package in sorted(src_dir.iterdir()):
        if not package.is_dir() or _is_excluded(package):
            continue
        if not (package / "__init__.py").is_file():
            continue
        if package.name in tests_text:
            continue
        module_stems = [
            path.stem
            for path in package.glob("*.py")
            if path.stem != "__init__" and path.stem in tests_text
        ]
        if module_stems:
            continue
        findings.append(
            Finding(
                id="G004",
                title=f"Source package has no test reference: src/{package.name}",
                severity="WARNING",
                category="test-coverage",
                path=f"src/{package.name}",
                evidence={"package": package.name},
                why_it_matters=(
                    "A package under src/ that no test imports can drift "
                    "silently, especially when it is not imported by the CLI."
                ),
                remediation=(
                    f"Add tests/test_{package.name}.py covering the public API."
                ),
            )
        )
    return findings


def check_G005_no_python_lockfile(ctx: AuditContext) -> list[Finding]:
    """Flag the absence of a Python dependency lockfile."""
    present = [name for name in PYTHON_LOCKFILES if (ctx.repo_root / name).is_file()]
    if present:
        return []
    return [
        Finding(
            id="G005",
            title="No Python dependency lockfile present",
            severity="SUGGESTION",
            category="reproducibility",
            path=None,
            evidence={"checked": list(PYTHON_LOCKFILES)},
            why_it_matters=(
                "Unpinned transitive dependencies make builds non-reproducible "
                "and CVE bisection harder."
            ),
            remediation=(
                "Commit a lockfile produced by poetry, pip-tools, uv, or pipenv."
            ),
        )
    ]


# ══════════════════════════════════════════════════════════════════════════════
# AGI-MODEL-SPECIFIC CHECKS
# ══════════════════════════════════════════════════════════════════════════════


def check_A001_measurement_class_integrity(ctx: AuditContext) -> list[Finding]:
    """Detect ``measurement_clean`` claims contradicted by their own data."""
    findings: list[Finding] = []
    for path in _iter_raw_json(ctx):
        status, data, _detail = _artifact_status(path)
        if status != "json" or not isinstance(data, dict):
            continue
        measurement_class = data.get("measurement_class")
        if measurement_class is None:
            continue
        rel = _relative(path, ctx)

        if measurement_class not in MEASUREMENT_CLASSES:
            findings.append(
                Finding(
                    id="A001",
                    title=f"Unknown measurement_class {measurement_class!r}",
                    severity="WARNING",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"measurement_class": measurement_class},
                    why_it_matters=(
                        "Consumers cannot interpret an unknown attribution class."
                    ),
                    remediation=(
                        f"Use one of {sorted(MEASUREMENT_CLASSES)}."
                    ),
                )
            )
            continue

        if measurement_class != "measurement_clean":
            continue

        provider_path = data.get("provider_path")
        config = data.get("config")
        provider_path = provider_path if isinstance(provider_path, dict) else {}
        config = config if isinstance(config, dict) else {}
        sources = provider_path.get("sources")
        sources = sources if isinstance(sources, dict) else {}

        violations: list[str] = []
        try:
            purity = float(provider_path.get("purity"))
        except (TypeError, ValueError):
            purity = None
        if purity is None or purity != 1.0:
            violations.append(f"provider_path.purity={purity!r} (needs 1.0)")

        fallback_sources = {
            str(name): _source_count(count)
            for name, count in sources.items()
            if str(name) in ("fallback", "fallback_local")
            and _source_count(count) > 0
        }
        if fallback_sources:
            violations.append(f"fallback sources present: {fallback_sources}")

        if config.get("no_fallback") is not True:
            violations.append(
                f"config.no_fallback={config.get('no_fallback')!r} (needs True)"
            )
        if config.get("require_single_backend") is not True:
            violations.append(
                "config.require_single_backend="
                f"{config.get('require_single_backend')!r} (needs True)"
            )

        if not violations:
            continue
        findings.append(
            Finding(
                id="A001",
                title="measurement_clean is contradicted by provider/config data",
                severity="CRITICAL",
                category="experimental-integrity",
                path=rel,
                evidence={
                    "measurement_class": measurement_class,
                    "provider_purity": provider_path.get("purity"),
                    "provider_sources": sources,
                    "config": {
                        "no_fallback": config.get("no_fallback"),
                        "require_single_backend": config.get("require_single_backend"),
                    },
                    "violations": violations,
                },
                why_it_matters=(
                    "A clean label is the strongest research claim in the "
                    "artifact. If the same file records fallback sources or "
                    "disabled measurement flags, the label overstates the "
                    "evidence and downstream publications inherit the error."
                ),
                remediation=(
                    "Re-run with --no-fallback --require-single-backend, or "
                    "declare measurement_mixed/production_resilient truthfully."
                ),
            )
        )
    return findings


def check_A002_raw_evidence_json(ctx: AuditContext) -> list[Finding]:
    """Validate raw_hardware/*.json, skipping Git LFS pointer files."""
    findings: list[Finding] = []
    for path in _iter_raw_json(ctx):
        status, data, detail = _artifact_status(path)
        rel = _relative(path, ctx)

        if status == "lfs":
            # A clean clone without git-lfs has pointers, not evidence. This
            # is an environment state, not a corrupt artifact.
            continue
        if status == "empty":
            findings.append(
                Finding(
                    id="A002",
                    title="Raw hardware evidence file is empty",
                    severity="WARNING",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"size_bytes": path.stat().st_size},
                    why_it_matters="An empty evidence file cannot support any claim.",
                    remediation="Regenerate the artifact or remove it from raw_hardware/.",
                )
            )
            continue
        if status == "invalid":
            findings.append(
                Finding(
                    id="A002",
                    title="Raw hardware evidence file is not valid JSON",
                    severity="CRITICAL",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"parse_error": detail},
                    why_it_matters=(
                        "Downstream validation reads these files as JSON. A "
                        "malformed artifact breaks provenance and may hide a "
                        "truncated write."
                    ),
                    remediation="Regenerate the artifact and validate it with `python -m json.tool`.",
                )
            )
            continue
        if data is None or (isinstance(data, (dict, list)) and not data):
            findings.append(
                Finding(
                    id="A002",
                    title="Raw hardware evidence file parses to an empty value",
                    severity="WARNING",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"parsed_type": type(data).__name__},
                    why_it_matters="An empty JSON value carries no experimental evidence.",
                    remediation="Regenerate the artifact with the full result payload.",
                )
            )
    return findings


def check_A003_measurement_provenance(ctx: AuditContext) -> list[Finding]:
    """Require provenance fields on artifacts that declare a measurement class."""
    findings: list[Finding] = []
    required = ("config", "provider_path", "measurement_requirements")
    for path in _iter_raw_json(ctx):
        status, data, _detail = _artifact_status(path)
        if status != "json" or not isinstance(data, dict):
            continue
        if "measurement_class" not in data:
            continue
        missing = [key for key in required if key not in data]
        if not missing:
            continue
        findings.append(
            Finding(
                id="A003",
                title="Measurement artifact is missing provenance fields",
                severity="WARNING",
                category="experimental-integrity",
                path=_relative(path, ctx),
                evidence={
                    "measurement_class": data.get("measurement_class"),
                    "missing_fields": missing,
                },
                why_it_matters=(
                    "Without config/provider_path/requirements the measurement "
                    "class cannot be independently reproduced or audited."
                ),
                remediation=(
                    "Regenerate the artifact with the current validation "
                    "framework, which writes the full provenance block."
                ),
            )
        )
    return findings


def check_A004_vault_integration_is_opt_in(ctx: AuditContext) -> list[Finding]:
    """Ensure optional Vault modules do not import Vault at module load."""
    package = ctx.repo_root / "packages" / "agi_model_integrations"
    if not package.is_dir():
        return []
    findings: list[Finding] = []
    for path in sorted(package.glob("*.py")):
        findings.extend(_check_a004_module(path, ctx))
    return findings


def _check_a004_module(path: Path, ctx: AuditContext) -> list[Finding]:
    text = _read_text(path)
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [
            Finding(
                id="A004",
                title="Vault integration module does not parse",
                severity="CRITICAL",
                category="integration",
                path=_relative(path, ctx),
                evidence={"syntax_error": str(exc)},
                why_it_matters="A syntax error disables the optional adapter.",
                remediation="Fix the module syntax and re-run the audit.",
            )
        ]

    findings: list[Finding] = []
    rel = _relative(path, ctx)
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "tmt_quantum_vault" or alias.name.startswith(
                    "tmt_quantum_vault."
                ):
                    findings.append(
                        Finding(
                            id="A004",
                            title="Vault integration imports tmt_quantum_vault at module load",
                            severity="CRITICAL",
                            category="integration",
                            path=rel,
                            lines=(node.lineno, node.lineno),
                            evidence={"import": alias.name},
                            why_it_matters=(
                                "The adapter is supposed to be opt-in. A "
                                "top-level import makes AGI-model fail on "
                                "environments that do not have the Vault "
                                "checkout or its dependencies."
                            ),
                            remediation=(
                                "Import Vault lazily inside the function that "
                                "runs the subprocess."
                            ),
                        )
                    )
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "tmt_quantum_vault" or module.startswith("tmt_quantum_vault."):
                findings.append(
                    Finding(
                        id="A004",
                        title="Vault integration imports tmt_quantum_vault at module load",
                        severity="CRITICAL",
                        category="integration",
                        path=rel,
                        lines=(node.lineno, node.lineno),
                        evidence={"module": module},
                        why_it_matters=(
                            "The adapter is opt-in; a module-level import makes "
                            "the whole package depend on a sibling checkout."
                        ),
                        remediation="Move the import inside the opt-in call path.",
                    )
                )
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            call = node.value
            func = call.func
            is_syspath_insert = (
                isinstance(func, ast.Attribute)
                and func.attr == "insert"
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "path"
                and isinstance(func.value.value, ast.Name)
                and func.value.value.id == "sys"
            )
            is_ensure_call = isinstance(func, ast.Name) and func.id == (
                "ensure_vault_repo_on_syspath"
            )
            if is_syspath_insert or is_ensure_call:
                findings.append(
                    Finding(
                        id="A004",
                        title="Vault integration mutates sys.path at import time",
                        severity="WARNING",
                        category="integration",
                        path=rel,
                        lines=(node.lineno, node.lineno),
                        evidence={"call": ast.unparse(func)},
                        why_it_matters=(
                            "Import-time path mutation changes the environment "
                            "for every consumer, not only Vault calls."
                        ),
                        remediation=(
                            "Call ensure_vault_repo_on_syspath() only inside the "
                            "explicit Vault invocation path."
                        ),
                    )
                )
    return findings


def check_A005_measurement_classifier_guard(ctx: AuditContext) -> list[Finding]:
    """Guard the classifier against OR-based clean labels and lost provenance."""
    path = ctx.repo_root / "phi_recursive_validation.py"
    if not path.is_file():
        return []
    text = _read_text(path)
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [
            Finding(
                id="A005",
                title="phi_recursive_validation.py does not parse",
                severity="CRITICAL",
                category="experimental-integrity",
                path=_relative(path, ctx),
                evidence={"syntax_error": str(exc)},
                why_it_matters="The measurement framework is unrunnable.",
                remediation="Fix the syntax error and re-run the audit.",
            )
        ]

    rel = _relative(path, ctx)
    findings: list[Finding] = []
    classifier: ast.FunctionDef | None = None
    generation_record: ast.ClassDef | None = None
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "classify_measurement":
            classifier = node
        elif isinstance(node, ast.ClassDef) and node.name == "GenerationRecord":
            generation_record = node

    if classifier is None:
        findings.append(
            Finding(
                id="A005",
                title="classify_measurement() is missing",
                severity="CRITICAL",
                category="experimental-integrity",
                path=rel,
                evidence={"expected": "def classify_measurement(...)"},
                why_it_matters="Artifacts cannot be assigned a measurement class.",
                remediation="Restore classify_measurement().",
            )
        )
    else:
        or_flags: list[int] = []
        references_sources = False
        for node in ast.walk(classifier):
            if isinstance(node, ast.arg) and node.arg == "provider_sources":
                references_sources = True
            if isinstance(node, ast.Name) and node.id == "provider_sources":
                references_sources = True
            if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
                for value in node.values:
                    for child in ast.walk(value):
                        if (
                            isinstance(child, ast.Attribute)
                            and child.attr
                            in ("no_fallback", "require_single_backend")
                        ):
                            or_flags.append(node.lineno)
                            break
        if or_flags:
            findings.append(
                Finding(
                    id="A005",
                    title="classify_measurement() can label clean via OR",
                    severity="CRITICAL",
                    category="experimental-integrity",
                    path=rel,
                    lines=(or_flags[0], or_flags[0]),
                    evidence={"or_lines": sorted(set(or_flags))},
                    why_it_matters=(
                        "The historical bug treated `no_fallback OR "
                        "require_single_backend` as clean. A run with "
                        "no_fallback=False could therefore be published as a "
                        "clean measurement."
                    ),
                    remediation=(
                        "Require both flags with AND and reject fallback "
                        "provider sources before returning measurement_clean."
                    ),
                )
            )
        if not references_sources:
            findings.append(
                Finding(
                    id="A005",
                    title="classify_measurement() ignores provider_sources",
                    severity="WARNING",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"expected_parameter": "provider_sources"},
                    why_it_matters=(
                        "Purity can be 1.0 for a run that used only fallback "
                        "templates. Without source identity the classifier "
                        "cannot distinguish that from a real single provider."
                    ),
                    remediation=(
                        "Accept provider_sources and reject fallback/"
                        "fallback_local sources."
                    ),
                )
            )

    if generation_record is None:
        findings.append(
            Finding(
                id="A005",
                title="GenerationRecord is missing",
                severity="WARNING",
                category="experimental-integrity",
                path=rel,
                evidence={"expected": "class GenerationRecord"},
                why_it_matters="Per-generation provenance cannot be persisted.",
                remediation="Restore the GenerationRecord dataclass.",
            )
        )
    else:
        has_fallback_field = any(
            isinstance(item, ast.AnnAssign)
            and isinstance(item.target, ast.Name)
            and item.target.id == "is_fallback"
            for item in generation_record.body
        )
        if not has_fallback_field:
            findings.append(
                Finding(
                    id="A005",
                    title="GenerationRecord does not persist is_fallback",
                    severity="WARNING",
                    category="experimental-integrity",
                    path=rel,
                    evidence={"expected_field": "is_fallback: bool"},
                    why_it_matters=(
                        "Without a persisted flag, downstream analysis must "
                        "re-infer fallback use from backend strings and can "
                        "mistake templates for model output."
                    ),
                    remediation=(
                        "Add `is_fallback: bool = False` and set it whenever "
                        "actual_backend is fallback/fallback_local."
                    ),
                )
            )
    return findings


# ══════════════════════════════════════════════════════════════════════════════
# REGISTRY AND REPORTING
# ══════════════════════════════════════════════════════════════════════════════

CHECK_REGISTRY: list[Callable[[AuditContext], list[Finding]]] = [
    check_G001_tracked_secrets,
    check_G002_dependency_drift,
    check_G003_absolute_user_paths,
    check_G004_untested_packages,
    check_G005_no_python_lockfile,
    check_A001_measurement_class_integrity,
    check_A002_raw_evidence_json,
    check_A003_measurement_provenance,
    check_A004_vault_integration_is_opt_in,
    check_A005_measurement_classifier_guard,
]


def run_audit(ctx: AuditContext) -> list[Finding]:
    """Run every check, converting internal errors into INFO findings."""
    findings: list[Finding] = []
    for check in CHECK_REGISTRY:
        try:
            findings.extend(check(ctx))
        except Exception as exc:  # noqa: BLE001 - an audit must not crash
            findings.append(
                Finding(
                    id=f"INTERNAL-ERROR-{check.__name__}",
                    title=f"Check {check.__name__} raised an exception",
                    severity="INFO",
                    category="internal",
                    path=None,
                    evidence={"error": repr(exc)},
                    why_it_matters="The audit itself has a bug.",
                    remediation="Report the traceback with the repository revision.",
                )
            )
    findings.sort(key=lambda item: (-SEVERITY_RANK.get(item.severity, 0), item.id))
    return findings


def totals(findings: Iterable[Finding]) -> dict[str, Any]:
    counts: dict[str, Any] = dict.fromkeys(SEVERITIES, 0)
    counts["total"] = 0
    by_category: dict[str, int] = {}
    for finding in findings:
        counts[finding.severity] = counts.get(finding.severity, 0) + 1
        counts["total"] += 1
        by_category[finding.category] = by_category.get(finding.category, 0) + 1
    counts["by_category"] = by_category
    return counts


def build_report(ctx: AuditContext, findings: list[Finding]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": TOOL_NAME,
        "tool_version": TOOL_VERSION,
        "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo_root": str(ctx.repo_root),
        "branch": ctx.branch,
        "head_commit": ctx.head_commit,
        "python": sys.version.split()[0],
        "platform": sys.platform,
        "is_git": ctx.is_git,
        "totals": totals(findings),
        "findings": [finding.to_dict() for finding in findings],
    }


def render_console(report: dict[str, Any], severity_floor: str) -> str:
    floor = SEVERITY_RANK.get(severity_floor, 1)
    counts = report["totals"]
    lines = [
        f"[AGI Audit] Deterministic Audit - {report['generated_at_utc']}",
        (
            f"Repo: {report['repo_root']}    Branch: {report['branch']}    "
            f"HEAD: {report['head_commit'][:8]}"
        ),
        "",
        (
            f"Severity summary:  CRITICAL={counts.get('CRITICAL', 0)}  "
            f"WARNING={counts.get('WARNING', 0)}  "
            f"SUGGESTION={counts.get('SUGGESTION', 0)}  "
            f"INFO={counts.get('INFO', 0)}  Total={counts.get('total', 0)}"
        ),
    ]
    categories = counts.get("by_category") or {}
    if categories:
        lines.append(
            "Category summary:  "
            + "  ".join(f"{key}={value}" for key, value in sorted(categories.items()))
        )
    lines.append("")

    visible = [
        finding
        for finding in report["findings"]
        if SEVERITY_RANK.get(finding["severity"], 0) >= floor
    ]
    for finding in visible:
        location = finding["path"] or "-"
        if finding["lines"]:
            location += f":{finding['lines'][0]}-{finding['lines'][1]}"
        lines.append(
            f"[{finding['severity']:9s}] {finding['id']:5s}  "
            f"{finding['title'][:70]:70s}  {location}"
        )
    return "\n".join(lines)


def render_markdown(report: dict[str, Any], severity_floor: str) -> str:
    floor = SEVERITY_RANK.get(severity_floor, 1)
    counts = report["totals"]
    lines = [
        "# AGI-model Deterministic Audit",
        "",
        f"- **Repository:** `{report['repo_root']}`",
        f"- **Branch:** `{report['branch']}`",
        f"- **HEAD commit:** `{report['head_commit']}`",
        f"- **Generated:** {report['generated_at_utc']}",
        f"- **Tool:** {report['tool']} v{report['tool_version']}",
        f"- **Severity floor:** {severity_floor}",
        "",
        "## Severity summary",
        "",
        "| Severity | Count |",
        "|----------|------:|",
    ]
    for severity in SEVERITIES:
        lines.append(f"| {severity} | {counts.get(severity, 0)} |")
    lines.append(f"| **Total** | **{counts.get('total', 0)}** |")
    lines.append("")

    categories = counts.get("by_category") or {}
    if categories:
        lines.extend(["## Findings by category", "", "| Category | Count |", "|----------|------:|"])
        for key, value in sorted(categories.items()):
            lines.append(f"| {key} | {value} |")
        lines.append("")

    visible = [
        finding
        for finding in report["findings"]
        if SEVERITY_RANK.get(finding["severity"], 0) >= floor
    ]
    if not visible:
        lines.extend(["_No findings at or above the severity floor._", ""])

    for finding in visible:
        lines.append(f"### [{finding['severity']}] {finding['id']} - {finding['title']}")
        lines.append("")
        if finding["path"]:
            location = finding["path"]
            if finding["lines"]:
                location += f":{finding['lines'][0]}"
                if finding["lines"][1] != finding["lines"][0]:
                    location += f"-{finding['lines'][1]}"
            lines.append(f"**Location:** `{location}`")
            lines.append("")
        if finding["evidence"]:
            lines.extend(
                [
                    "**Evidence:**",
                    "",
                    "```json",
                    json.dumps(finding["evidence"], indent=2, sort_keys=True),
                    "```",
                    "",
                ]
            )
        if finding["why_it_matters"]:
            lines.extend([f"**Why it matters:** {finding['why_it_matters']}", ""])
        if finding["remediation"]:
            lines.extend([f"**Remediation:** {finding['remediation']}", ""])
    lines.extend(
        [
            "---",
            "",
            "Re-run:",
            "",
            "```bash",
            "python tools/audit.py",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def prune_old_reports(output_dir: Path, keep: int) -> None:
    if keep <= 0:
        return
    for pattern in ("deterministic_audit_*.json", "deterministic_audit_*.md"):
        files = sorted(output_dir.glob(pattern), key=lambda path: path.name)
        for old in files[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/audit.py",
        description="Deterministic (no-LLM) repository audit for AGI-model.",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
        help="Repository root (default: parent of tools/).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "audit_reports",
        help="Directory for JSON and Markdown reports.",
    )
    parser.add_argument(
        "--severity-floor",
        choices=SEVERITIES,
        default="INFO",
        help="Minimum severity to print.",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=5,
        help="Number of report pairs to retain.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only write reports and return the exit code.",
    )
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    ctx = build_context(repo_root)
    findings = run_audit(ctx)
    report = build_report(ctx, findings)

    if not args.quiet:
        print(render_console(report, args.severity_floor))

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = output_dir / f"deterministic_audit_{timestamp}"
    json_path = base.with_suffix(".json")
    md_path = base.with_suffix(".md")
    json_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    md_path.write_text(render_markdown(report, args.severity_floor), encoding="utf-8")

    if not args.quiet:
        print("")
        print("Reports:")
        print(f"  {json_path}")
        print(f"  {md_path}")

    prune_old_reports(output_dir, args.keep)

    return 1 if report["totals"].get("CRITICAL", 0) > 0 else 0


if __name__ == "__main__":
    sys.exit(main())
