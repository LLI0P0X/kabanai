"""The settings chain is a rule, not an accident: project > system > defaults.

docs/09 config philosophy: "no magic numbers" — every cap, TTL, budget and tick is
a named key, resolved through one deep-merge chain. These tests pin the three
layers and the env/file entry points so a literal that slips into a service would
be caught as a missing key here.
"""

import pytest
from kabanai.core.config import ProjectSettings, deep_merge, resolve_system_settings, system_mapping
from pydantic import ValidationError


def test_deep_merge_nests_instead_of_replacing() -> None:
    base = {"limits": {"card_payload_tokens": 1200, "title_chars": 80}, "risk_default": "low"}
    over = {"limits": {"card_payload_tokens": 300}}
    merged = deep_merge(base, over)
    assert merged["limits"]["card_payload_tokens"] == 300
    assert merged["limits"]["title_chars"] == 80
    assert merged["risk_default"] == "low"


def test_project_settings_override_system_defaults() -> None:
    settings = ProjectSettings.model_validate(
        {
            "limits": {"card_payload_tokens": 99},
            "lease": {"agent_ttl_min": 5},
            "stage": {"in_review": 3},
        }
    )
    assert settings.limits.card_payload_tokens == 99
    assert settings.limits.debriefs_in_payload == 3  # untouched default survives
    assert settings.lease.agent_ttl_min == 5
    assert settings.stage.in_review == 3
    assert settings.git.branch_prefix == "kaban"


def test_system_file_reaches_the_server_scoped_group(tmp_path, monkeypatch) -> None:
    config = tmp_path / "kabanai.toml"
    config.write_text("[housekeeping]\ntick_s = 11\n")
    monkeypatch.setenv("KABANAI_CONFIG", str(config))
    resolved = resolve_system_settings()
    assert resolved.housekeeping.tick_s == 11
    assert resolved.worker.heartbeat_min == 10  # defaults survive under the file


def test_env_nesting_overrides_the_file(tmp_path, monkeypatch) -> None:
    config = tmp_path / "kabanai.toml"
    config.write_text("[housekeeping]\ntick_s = 11\n")
    monkeypatch.setenv("KABANAI_CONFIG", str(config))
    monkeypatch.setenv("KABANAI_HOUSEKEEPING__TICK_S", "0")
    assert resolve_system_settings().housekeeping.tick_s == 0
    monkeypatch.delenv("KABANAI_HOUSEKEEPING__TICK_S")
    assert resolve_system_settings().housekeeping.tick_s == 11


def test_unknown_setting_keys_fail_loudly() -> None:
    with pytest.raises(ValidationError) as failure:
        ProjectSettings.model_validate({"limits": {"typo": 2}})
    assert "typo" in str(failure.value)


def test_system_mapping_reads_a_named_file(tmp_path) -> None:
    config = tmp_path / "kabanai.toml"
    config.write_text("[limits]\ntitle_chars = 7\n")
    assert system_mapping(str(config)) == {"limits": {"title_chars": 7}}
