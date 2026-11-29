"""Integration-layer package namespace."""

from .tmt_vault_integration import (
    DEFAULT_VAULT_REPO_CANDIDATES,
    VAULT_INTEROP_CONTRACT_VERSION,
    VAULT_REPO_ENV_VARS,
    VaultCommandResult,
    VaultIntegrationError,
    VaultInteropConfig,
    ensure_vault_repo_on_syspath,
    resolve_vault_repo_path,
    resolve_vault_repo_path_or_fallback,
    vault_interop_contract,
)

__all__ = [
    "DEFAULT_VAULT_REPO_CANDIDATES",
    "VAULT_INTEROP_CONTRACT_VERSION",
    "VAULT_REPO_ENV_VARS",
    "VaultCommandResult",
    "VaultIntegrationError",
    "VaultInteropConfig",
    "ensure_vault_repo_on_syspath",
    "resolve_vault_repo_path",
    "resolve_vault_repo_path_or_fallback",
    "vault_interop_contract",
    "AGI_AGENTS",
    "AGI_AGENT_DIRECTORIES",
    "AGIMetatronRouter",
    "MetatronAgent",
    "MetatronUnavailableError",
    "is_metatron_available",
]

_METATRON_EXPORTS = frozenset(
    {
        "AGI_AGENTS",
        "AGI_AGENT_DIRECTORIES",
        "AGIMetatronRouter",
        "MetatronAgent",
        "MetatronUnavailableError",
        "is_metatron_available",
    }
)


def __getattr__(name: str):
    """Load the Metatron adapter lazily, keeping Vault out of package import."""
    if name in _METATRON_EXPORTS:
        from . import metatron_adapter

        return getattr(metatron_adapter, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
