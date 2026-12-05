"""Tests for ScoutConfig and profile management."""

from __future__ import annotations

import json

import pytest

from domain_scout.config import ScoutConfig


class TestScoutConfig:
    def test_defaults(self) -> None:
        """Default config matches 'balanced' profile defaults."""
        config = ScoutConfig()
        # Check a few defaults
        assert config.org_match_threshold == 0.65
        assert config.inclusion_threshold == 0.6
        assert config.seed_confirm_threshold == 0.6
        assert config.include_non_resolving is False
        assert config.rdap_corroborate_max == 10

    def test_from_profile_broad(self) -> None:
        """'broad' profile lowers thresholds and enables non-resolving."""
        config = ScoutConfig.from_profile("broad")
        assert config.org_match_threshold == 0.50
        assert config.inclusion_threshold == 0.40
        assert config.seed_confirm_threshold == 0.45
        assert config.include_non_resolving is True
        assert config.rdap_corroborate_max == 15

    def test_from_profile_balanced(self) -> None:
        """'balanced' profile is identical to defaults."""
        config = ScoutConfig.from_profile("balanced")
        assert config == ScoutConfig()

    def test_from_profile_strict(self) -> None:
        """'strict' profile raises thresholds."""
        config = ScoutConfig.from_profile("strict")
        assert config.org_match_threshold == 0.80
        assert config.inclusion_threshold == 0.75
        assert config.seed_confirm_threshold == 0.75
        assert config.rdap_corroborate_max == 20
        # Should still default to False for non-resolving
        assert config.include_non_resolving is False

    def test_from_profile_unknown(self) -> None:
        """Unknown profile name raises ValueError."""
        with pytest.raises(ValueError, match="Unknown profile: 'mega-strict'"):
            ScoutConfig.from_profile("mega-strict")  # type: ignore[arg-type]

    def test_from_profile_overrides(self) -> None:
        """Overrides take precedence over profile defaults."""
        config = ScoutConfig.from_profile(
            "broad",
            org_match_threshold=0.99,
            include_non_resolving=False,
        )
        # Overridden
        assert config.org_match_threshold == 0.99
        assert config.include_non_resolving is False
        # Inherited from 'broad'
        assert config.inclusion_threshold == 0.40

    def test_from_profile_overrides_unknown_arg(self) -> None:
        """Passing unknown arguments to overrides raises TypeError."""
        with pytest.raises(TypeError):
            ScoutConfig.from_profile("balanced", non_existent_param=123)

    def test_to_dict(self) -> None:
        """to_dict returns a dictionary with all fields."""
        config = ScoutConfig(org_match_threshold=0.123)
        data = config.to_dict()
        assert isinstance(data, dict)
        assert data["org_match_threshold"] == 0.123
        assert "dns_nameservers" in data
        assert "guess_tlds" in data

    @pytest.mark.parametrize(
        ("api_key", "expected"),
        [("ds_free_SENTINEL", "set"), (None, None), ("", None), (" \t", "set")],
    )
    def test_to_dict_redacts_api_key(self, api_key: str | None, expected: str | None) -> None:
        """Audit snapshots record credential presence without changing the live key."""
        config = ScoutConfig(ctscout_api_key=api_key, total_timeout=123)

        data = config.to_dict()

        assert data["ctscout_api_key"] in ("set", None)
        assert data["ctscout_api_key"] == expected
        assert "ds_free_SENTINEL" not in json.dumps(data)
        assert data["total_timeout"] == 123
        assert config.ctscout_api_key == api_key

    def test_to_dict_redacts_by_field(self) -> None:
        """Redacting a key must not rewrite matching text in unrelated audit settings."""
        sentinel = "ds_free_SENTINEL"
        url = f"https://{sentinel}.example.test"
        config = ScoutConfig(ctscout_api_key=sentinel, ctscout_api_url=url)

        data = config.to_dict()

        assert data["ctscout_api_key"] == "set"
        assert data["ctscout_api_url"] == url

    def test_repr_omits_api_key(self) -> None:
        """A traceback or log that reprs the config must not print the credential."""
        sentinel = "ds_free_SENTINEL"
        config = ScoutConfig(ctscout_api_key=sentinel)

        assert sentinel not in repr(config)
        assert sentinel not in str(config)
        assert config.ctscout_api_key == sentinel
