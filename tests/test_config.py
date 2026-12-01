import importlib
import os

import pytest

import cookdex.config as config_module
from cookdex.config import (
    env_bool,
    env_float,
    env_int,
    env_or_config,
    normalize_ollama_url,
    require_mealie_url,
    to_bool,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, True),
        (False, False),
        (1, True),
        (0, False),
        ("true", True),
        ("FALSE", False),
        ("yes", True),
        ("off", False),
    ],
)
def test_to_bool_valid_values(value, expected):
    assert to_bool(value) is expected


def test_to_bool_invalid_value():
    with pytest.raises(ValueError):
        to_bool("maybe")


def test_env_or_config_prefers_env(monkeypatch):
    monkeypatch.setenv("UNIT_TEST_INT", "7")
    assert env_or_config("UNIT_TEST_INT", 3, int) == 7


def test_env_or_config_empty_env_falls_back(monkeypatch):
    monkeypatch.setenv("UNIT_TEST_EMPTY", "")
    assert env_or_config("UNIT_TEST_EMPTY", 5, int) == 5


def test_env_or_config_bool_from_env(monkeypatch):
    monkeypatch.setenv("UNIT_TEST_BOOL", "true")
    assert env_or_config("UNIT_TEST_BOOL", False, to_bool) is True


@pytest.mark.parametrize(
    "raw,expected", [(None, "unset"), ("  ", "unset"), ("ON", True), (" 0 ", False), ("y", "unknown")]
)
def test_env_bool_says_what_unset_and_unknown_mean(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("UNIT_TEST_FLAG", raising=False)
    else:
        monkeypatch.setenv("UNIT_TEST_FLAG", raw)
    assert env_bool("UNIT_TEST_FLAG", "unset", on_unknown="unknown") == expected


def test_env_numbers_raise_only_when_strict():
    warnings: list[str] = []
    env = {"N": "2.5", "BLANK": " "}
    assert env_float("N", 1.0, strict=True, env=env) == 2.5
    assert env_int("BLANK", 7, strict=True, env=env) == 7
    assert env_int("N", 7, strict=False, env=env, warn=warnings.append) == 7
    assert warnings == ["N='2.5' isn't a valid number; using 7."]
    with pytest.raises(ValueError):
        env_int("N", 7, strict=True, env=env)


def test_require_mealie_url_normalizes_trailing_slash():
    assert require_mealie_url("http://localhost:9000/api/") == "http://localhost:9000/api"


def test_require_mealie_url_rejects_placeholder():
    with pytest.raises(RuntimeError):
        require_mealie_url("http://your.server.ip.address:9000/api")


def test_require_mealie_url_rejects_non_string():
    with pytest.raises(RuntimeError):
        require_mealie_url({"url": "http://localhost:9000/api"})


def test_repo_root_uses_env_override(monkeypatch, tmp_path):
    custom_root = tmp_path / "custom-root"
    (custom_root / "configs").mkdir(parents=True)

    monkeypatch.setenv("COOKDEX_ROOT", str(custom_root))
    reloaded = importlib.reload(config_module)
    try:
        assert reloaded.REPO_ROOT == custom_root.resolve()
        assert reloaded.resolve_repo_path("configs/x.json") == custom_root.resolve() / "configs" / "x.json"
    finally:
        monkeypatch.delenv("COOKDEX_ROOT", raising=False)
        importlib.reload(config_module)


def test_load_env_file_uses_dotenv_syntax_and_preserves_existing(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                'export COOKDEX_TEST_QUOTED="quoted value"',
                "COOKDEX_TEST_COMMENT=visible # dotenv comment",
                "COOKDEX_TEST_EMPTY=",
                "COOKDEX_TEST_NO_VALUE",
                "COOKDEX_TEST_KEEP=file-value",
            ]
        ),
        encoding="utf-8",
    )

    for key in (
        "COOKDEX_TEST_QUOTED",
        "COOKDEX_TEST_COMMENT",
        "COOKDEX_TEST_EMPTY",
        "COOKDEX_TEST_NO_VALUE",
    ):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("COOKDEX_TEST_KEEP", "environment-value")

    config_module.load_env_file(env_file)

    assert os.environ["COOKDEX_TEST_QUOTED"] == "quoted value"
    assert os.environ["COOKDEX_TEST_COMMENT"] == "visible"
    assert os.environ["COOKDEX_TEST_EMPTY"] == ""
    assert "COOKDEX_TEST_NO_VALUE" not in os.environ
    assert os.environ["COOKDEX_TEST_KEEP"] == "environment-value"


def test_ai_provider_ready_requires_credentials() -> None:
    from cookdex.config import ai_provider_ready, configured_ai_providers

    env = {"OLLAMA_URL": "http://host.docker.internal:11434/api"}
    assert ai_provider_ready("ollama", env) is False  # URL default alone isn't setup
    assert configured_ai_providers(env) == []

    env.update({"OLLAMA_MODEL": "llama3.1", "OPENAI_API_KEY": "k", "ANTHROPIC_API_KEY": "k"})
    assert configured_ai_providers(env) == ["chatgpt", "ollama"]  # anthropic still needs a model
    assert ai_provider_ready("unknown", env) is False


@pytest.mark.parametrize(
    ("entered", "expected"),
    [
        ("", ""),
        ("http://host:11434", "http://host:11434/api"),
        ("http://host:11434/", "http://host:11434/api"),
        ("http://host:11434/api", "http://host:11434/api"),
        ("http://host:11434/api/", "http://host:11434/api"),
        ("http://host:11434/api/tags", "http://host:11434/api"),
    ],
)
def test_normalize_ollama_url(entered, expected):
    assert normalize_ollama_url(entered) == expected


def test_the_repo_root_is_found_without_the_old_taxonomy_folder(monkeypatch, tmp_path):
    """#241: configs/taxonomy was archived; the checkout is still found from another folder."""
    monkeypatch.delenv("COOKDEX_ROOT", raising=False)
    monkeypatch.chdir(tmp_path)
    reloaded = importlib.reload(config_module)
    try:
        assert (reloaded.REPO_ROOT / "configs" / "default_sites.json").is_file()
        assert not (reloaded.REPO_ROOT / "configs" / "taxonomy").exists()
        assert reloaded._looks_like_repo_root(reloaded.REPO_ROOT)
        assert not reloaded._looks_like_repo_root(tmp_path)
    finally:
        importlib.reload(config_module)
