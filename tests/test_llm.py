import pytest

from generators.llm import _parse_json, ask_json, make_client


class FakeClient:
    name = "fake"

    def __init__(self, reply: str):
        self.reply = reply

    def complete(self, messages, schema, temperature):
        return self.reply


@pytest.mark.parametrize("reply,expected", [
    ('{"action": "click", "id": 3}', {"action": "click", "id": 3}),
    ('Sure! ```json\n{"action": "done", "id": 0}\n```', {"action": "done", "id": 0}),
])
def test_json_is_recovered_from_chatty_replies(reply, expected):
    assert _parse_json(reply) == expected


def test_unparseable_reply_ends_the_run_safely():
    action, secs = ask_json(FakeClient("I cannot help with that."), [], {}, 0.0)
    assert action["action"] == "done" and secs >= 0


def test_provider_selection():
    assert make_client("ollama", "qwen3:4b").name == "ollama:qwen3:4b"
    assert make_client("openai", "gpt-x", "http://localhost:9/v1").url == "http://localhost:9/v1/chat/completions"
    with pytest.raises(ValueError):
        make_client("nope", "m")
