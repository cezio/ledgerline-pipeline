import pytest
from pydantic import SecretStr
from pydantic_ai import NativeOutput
from pydantic_ai.models import Model
from pydantic_ai.models.function import FunctionModel

from ledgerline_pipeline.config import Settings
from ledgerline_pipeline.models import Lead
from ledgerline_pipeline.pipeline import MessageClassifier
from ledgerline_pipeline.pipeline.llm_backends import (
    AnthropicBackend,
    LLMBackend,
    available_backends,
    get_backend,
    register_backend,
)


def test_registry_lists_builtin_backends():
    assert {"mock", "anthropic"} <= set(available_backends())


def test_unknown_backend_names_the_options():
    with pytest.raises(ValueError, match="available: .*anthropic.*mock"):
        get_backend(Settings(_env_file=None, llm_mode="nope"))


def test_anthropic_backend_uses_llm_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    s = Settings(_env_file=None, llm_mode="anthropic", llm_api_key=SecretStr("sk-ant-test"), llm_effort="low")
    backend = get_backend(s)
    assert isinstance(backend, AnthropicBackend)
    model = backend.build_model()
    assert model.model_name == "claude-haiku-5-5"
    assert model.client.api_key == "sk-ant-test"
    assert isinstance(backend.output_type(Lead), NativeOutput)
    assert backend.model_settings()["anthropic_effort"] == "low"
    assert "extra_body" not in backend.model_settings()  # no server-side fallback on Haiku


def test_server_fallback_only_on_models_that_support_it():
    s = Settings(_env_file=None, llm_mode="anthropic", llm_model="claude-opus-5-5", llm_server_fallback=True)
    assert get_backend(s).model_settings()["extra_body"] == {"fallbacks": "default"}
    haiku = s.model_copy(update={"llm_model": "claude-haiku-5-5"})
    assert "extra_body" not in get_backend(haiku).model_settings()


async def test_custom_backend_can_be_registered():
    @register_backend("test-echo")
    class EchoBackend(LLMBackend):
        def build_model(self) -> Model:
            from ledgerline_pipeline.pipeline.heuristics import mock_model_fn

            assert self.api_key == "k"
            return FunctionModel(mock_model_fn)

    s = Settings(_env_file=None, llm_mode="test-echo", llm_api_key=SecretStr("k"))
    out = await MessageClassifier(s).check(Lead(lead_id="x", message="asdf"))
    assert out.intent == "spam"


def test_model_defaults_per_backend_and_can_be_overridden():
    s = Settings(_env_file=None, llm_mode="anthropic", llm_api_key=SecretStr("k"))
    assert get_backend(s).model_name == "claude-haiku-5-5"
    opus = get_backend(s.model_copy(update={"llm_model": "claude-opus-5-5"}))
    assert opus.build_model().model_name == "claude-opus-5-5"
    assert get_backend(Settings(_env_file=None)).model_name == "mock-heuristics"


@pytest.mark.parametrize("effort,sent", [("high", "high"), ("max", "max"), ("default", None)])
def test_effort_is_sent_or_left_to_the_model(effort, sent):
    s = Settings(_env_file=None, llm_mode="anthropic", llm_effort=effort)
    assert get_backend(s).model_settings().get("anthropic_effort") == sent


def test_invalid_effort_is_rejected_by_settings():
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Settings(_env_file=None, llm_effort="extreme")


def test_backend_can_narrow_supported_efforts():
    @register_backend("two-levels")
    class TwoLevels(LLMBackend):
        supported_efforts = frozenset({"low", "high", "default"})

        def build_model(self) -> Model:
            raise NotImplementedError

    with pytest.raises(ValueError, match="does not support effort 'max'"):
        get_backend(Settings(_env_file=None, llm_mode="two-levels", llm_effort="max"))


def test_cli_model_and_effort_options():
    from typer.testing import CliRunner

    from ledgerline_pipeline.cli import app

    runner = CliRunner()
    ok = runner.invoke(app, ["classify-message", "Interested in a demo for our 40 person firm",
                             "--model", "mock-v2", "--effort", "high"])
    assert ok.exit_code == 0, ok.output
    bad = runner.invoke(app, ["classify-message", "hi", "--effort", "extreme"])
    assert bad.exit_code != 0
