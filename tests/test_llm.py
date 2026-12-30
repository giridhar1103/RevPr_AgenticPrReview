import json

import pytest
from model_server import ModelServer

from revpr.llm import client

SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
          "additionalProperties": False}


@pytest.fixture
def use(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "secret")
    monkeypatch.setattr(client.time, "sleep", lambda s: None)

    def set_provider(url, **entry):
        p = {"model": "claude-sonnet-5-6", "api_key_env": "TEST_KEY", "base_url": url, **entry}
        monkeypatch.setattr(client, "_config", {"providers": {"main": p},
                                                "roles": {"default": "main"}})
    return set_provider


@pytest.mark.parametrize("kind,path", [("anthropic", "/v1/messages"),
                                       ("openai", "/chat/completions")])
def test_reply_is_schema_constrained_and_counted(use, kind, path):
    with ModelServer({"answer": "yes"}) as api:
        use(api.url, type=kind, price_per_mtok={"input": 2, "output": 10})
        obj, res = client.complete_json("reviewer", "Be brief.", "Is it?", SCHEMA)
    sent_path, _, body = api.requests[0]
    assert obj == {"answer": "yes"} and sent_path == path
    fmt = (body["output_config"]["format"]["schema"] if kind == "anthropic"
           else body["response_format"]["json_schema"]["schema"])
    assert fmt["required"] == ["answer"]
    assert (res.tokens_in, res.tokens_out) == (100, 20)
    assert res.cost_usd == pytest.approx(0.0004)


def test_open_map_is_not_enforced_so_its_keys_survive(use):
    schema = {"type": "object", "properties": {"args": {"type": "object"}}, "required": ["args"]}
    with ModelServer({"args": {"name": "parse"}}) as api:
        use(api.url, type="anthropic")
        obj, _ = client.complete_json("answer", "s", "q", schema)
    assert obj == {"args": {"name": "parse"}}
    assert "format" not in api.requests[0][2].get("output_config", {})


def test_schema_failure_is_asked_again_without_enforcement(use):
    with ModelServer({"answer": "yes"}, stop="schema_enforcement_failed") as api:
        use(api.url, type="anthropic")
        with pytest.raises(client.SchemaError):
            client.complete("reviewer", "s", "q", SCHEMA)
        assert len(api.requests) == 1
        api.requests.clear()
        with pytest.raises(client.SchemaError):
            client.complete_json("reviewer", "s", "q", SCHEMA)
    assert ["format" in r[2].get("output_config", {}) for r in api.requests] == [True, False]


@pytest.mark.parametrize("stop", ["refusal", "max_tokens"])
def test_declined_or_cut_short_reply_is_an_error(use, stop):
    with ModelServer({"answer": "ye"}, stop=stop) as api:
        use(api.url, type="anthropic")
        with pytest.raises(client.LLMError, match=stop):
            client.complete("reviewer", "s", "q", SCHEMA)


def test_missing_key_and_http_errors_are_plain(use, monkeypatch):
    with ModelServer("x", status=500) as api:
        use(api.url, type="anthropic")
        with pytest.raises(client.LLMError, match="HTTP 500") as e:
            client.complete("reviewer", "s", "q")
        assert "secret" not in str(e.value) and len(api.requests) == 3
    monkeypatch.delenv("TEST_KEY")
    use("http://127.0.0.1:9", type="anthropic", max_tokens=1)
    with pytest.raises(client.LLMError, match="set TEST_KEY"):
        client.complete("reviewer", "s", "q")


def test_system_and_prompt_are_sent(use):
    with ModelServer(json.dumps({"answer": "ok"})) as api:
        use(api.url, type="openai", effort="low")
        client.complete("reviewer", "You review.", "Diff here")
    body = api.requests[0][2]
    assert [m["content"] for m in body["messages"]] == ["You review.", "Diff here"]
    assert body["reasoning_effort"] == "low"
