"""Configuration constants and defaults."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from typing import Literal

ProfileName = Literal["broad", "balanced", "strict"]
LocalMode = Literal["disabled", "local_only", "local_first"]
DiscoveryMode = Literal["default", "fingerprint"]

_PROFILES: dict[str, dict[str, object]] = {
    "broad": {
        "org_match_threshold": 0.50,
        "inclusion_threshold": 0.40,
        "seed_confirm_threshold": 0.45,
        "include_non_resolving": True,
        "rdap_corroborate_max": 15,
    },
    "balanced": {},  # all defaults
    "strict": {
        "org_match_threshold": 0.80,
        "inclusion_threshold": 0.75,
        "seed_confirm_threshold": 0.75,
        "rdap_corroborate_max": 20,
    },
}


@dataclass(frozen=True)
class ScoutConfig:
    """All tunables for a scout run."""

    # --- Timeouts (seconds) ---
    postgres_timeout: int = 15
    # Bounds the TCP connect to crt.sh Postgres; without it a black-holed host
    # blocks for the OS TCP timeout (~2 min) while holding the CT semaphore (#165).
    postgres_connect_timeout: int = 10
    http_timeout: int = 15
    dns_timeout: float = 5.0
    total_timeout: int = 90

    # --- Retries ---
    postgres_max_retries: int = 2
    http_max_retries: int = 2

    # --- Rate limiting ---
    max_concurrent_queries: int = 5
    burst_delay: float = 1.0

    # --- Confidence thresholds ---
    seed_confirm_threshold: float = 0.6
    org_match_threshold: float = 0.65
    inclusion_threshold: float = 0.6

    # --- CT search ---
    ct_recent_years: int = 2
    ct_max_results: int = 200

    # --- crt.sh connection ---
    crtsh_postgres_host: str = "crt.sh"
    crtsh_postgres_port: int = 5432
    crtsh_postgres_db: str = "certwatch"
    crtsh_postgres_user: str = "guest"
    crtsh_json_base_url: str = "https://crt.sh"

    # --- Domain guessing ---
    guess_tlds: tuple[str, ...] = (".com", ".net", ".io", ".co", ".org")

    # --- Infrastructure checks ---
    infra_check_max: int = 10

    # --- RDAP corroboration ---
    rdap_corroborate_max: int = 10

    # --- DNS ---
    dns_nameservers: list[str] = field(default_factory=lambda: ["8.8.8.8", "1.1.1.1"])

    # --- Deep mode (GeoDNS) ---
    deep_mode: bool = False
    geodns_base_url: str = "https://geonet.shodan.io/api/geodns"
    geodns_concurrency: int = 3
    geodns_delay: float = 0.5  # seconds between requests per concurrent slot

    # --- Circuit breaker (crt.sh Postgres) ---
    cb_failure_threshold: int = 3
    cb_recovery_timeout: float = 30.0

    # --- RDAP rate limiting ---
    # DEPRECATED (#172): rdap.org is a shared external resource, so the
    # concurrency cap is process-wide (RDAP_MAX_CONCURRENT in sources/rdap.py),
    # not per-scan. This field no longer sizes the shared semaphore; it is kept
    # for constructor compatibility and a non-default value logs a warning.
    max_rdap_concurrent: int = 3
    rdap_cb_failure_threshold: int = 3
    rdap_cb_recovery_timeout: float = 30.0

    # --- Local parquet warehouse ---
    warehouse_path: str | None = None
    local_mode: LocalMode = "disabled"
    local_fuzzy_threshold: float = 65.0
    local_max_fuzzy_matches: int = 10

    # --- Subsidiary expansion ---
    subsidiaries_path: str | None = None
    subsidiary_max_queries: int = 10

    # --- GLEIF corporate tree ---
    gleif_db_path: str | None = None
    gleif_max_subsidiaries: int = 5

    # --- CTScout remote API ---
    # repr=False: a repr in a traceback or log must not print the credential
    ctscout_api_key: str | None = field(default=None, repr=False)
    ctscout_api_url: str = "https://ctscout.dev"

    # --- Discovery mode ---
    discovery_mode: DiscoveryMode = "default"
    fp_candidate_limit: int = 200  # max candidates to fingerprint-verify

    # --- Scoring ---
    use_learned_scorer: bool = False

    # --- Output filtering ---
    include_non_resolving: bool = False

    def to_dict(self) -> dict[str, object]:
        """Serialize an audit snapshot with credentials recorded only as presence markers."""
        snapshot = dataclasses.asdict(self)
        snapshot["ctscout_api_key"] = "set" if self.ctscout_api_key else None
        return snapshot

    @classmethod
    def from_profile(cls, profile: ProfileName, **overrides: object) -> ScoutConfig:
        """Create a config from a named profile with optional overrides."""
        if profile not in _PROFILES:
            raise ValueError(f"Unknown profile: {profile!r}. Choose from: {', '.join(_PROFILES)}")
        base: dict[str, object] = dict(_PROFILES[profile])
        base.update(overrides)
        return cls(**base)  # type: ignore[arg-type]
