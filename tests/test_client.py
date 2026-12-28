import pytest

from internal_linking.jev import client


class Response:
    ok, status_code, text = True, 200, ""

    def json(self):
        return {"answers": {}}


@pytest.fixture
def sent(tmp_path, monkeypatch):
    """Records every request instead of sending it; no .env from the developer's directory."""
    monkeypatch.chdir(tmp_path)
    for name in ("OPENROUTER_API_KEY", "TYPESAFE_API_KEY", "TYPESAFE_MODEL", "TYPESAFE_API_URL",
                 "GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_API_URL",
                 "DECISION_PROVIDER", "DECISION_MODEL", "DECISION_API_URL", "JEV_MODEL", "JEV_API_URL"):
        monkeypatch.delenv(name, raising=False)
    calls = []
    monkeypatch.setattr(client.requests, "post", lambda url, json, headers, timeout: calls.append(
        (url, json, headers)) or Response())
    return calls


def test_jev_uses_typesafe_when_its_key_is_set(sent, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    client.decide({"a": 1}, {})
    assert [(u, b["model"], h["Authorization"]) for u, b, h in sent] == [
        ("https://api.typesafe.ai/v1/systemone", "jev-1.13.0", "Bearer ts-key")]
    assert client.jev_provider() == "TypeSafe"


def test_jev_falls_back_to_openrouter_when_the_typesafe_key_is_empty(sent, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    monkeypatch.setenv("TYPESAFE_API_KEY", "")
    client.decide({"a": 1}, {})
    assert [(u, b["model"], h["Authorization"]) for u, b, h in sent] == [
        ("https://openrouter.ai/api/v1/decisions", "typesafe/jev-1.13", "Bearer sk-or")]
    assert client.jev_provider() == "OpenRouter"


def test_keys_are_read_from_dotenv(sent, tmp_path):
    (tmp_path / ".env").write_text("OPENROUTER_API_KEY=sk-or\nTYPESAFE_API_KEY=\n", encoding="utf-8")
    client.decide({"a": 1}, {})
    assert sent[0][2]["Authorization"] == "Bearer sk-or"


def test_no_key_for_jev_names_both_options(sent):
    with pytest.raises(client.JevError, match="TYPESAFE_API_KEY .* OPENROUTER_API_KEY"):
        client.decide({"a": 1}, {})
    assert not sent


def test_embeddings_keep_the_openrouter_key_with_a_typesafe_key_set(sent, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    monkeypatch.setenv("TYPESAFE_API_KEY", "ts-key")
    client.post("https://openrouter.ai/api/v1/embeddings", {"model": "qwen/qwen3-embedding-8b"})
    assert sent[0][2]["Authorization"] == "Bearer sk-or"


def test_gemini_decision_2_via_google_direct_translates_payload(sent, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    qs = {
        "k": {"type": "noul", "instructions": "Q?", "criteria": {"true": "yes", "false": "no"}},
        "c": {"type": "choice", "instructions": "Pick?", "criteria": {"a": "A", "b": "B"}},
    }
    client.decide({"text": "żółć"}, qs)
    url, body, headers = sent[0]
    assert client.jev_provider() == "Google"
    assert client.jev_version() == "gemini-decision-2"
    assert url == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert headers["x-goog-api-key"] == "gem-key" and "Authorization" not in headers
    assert body["model"] == "gemini-decision-2"
    assert body["input"] == '{"text": "żółć"}' and "state" not in body
    assert body["questions"]["k"]["criteria"] == {"true_description": "yes", "false_description": "no"}
    assert body["questions"]["c"]["criteria"] == {"a": "A", "b": "B"}


def test_gemini_decision_2_via_openrouter_and_shared_canonical_version(sent, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("DECISION_PROVIDER", "openrouter")
    monkeypatch.setenv("DECISION_MODEL", "google/gemini-decision-2")
    client.decide({"a": 1}, {})
    assert sent[0][0] == "https://openrouter.ai/api/v1/decisions"
    assert sent[0][1]["model"] == "google/gemini-decision-2"
    assert sent[0][2]["Authorization"] == "Bearer sk-or"
    assert client.jev_version() == "gemini-decision-2"

    monkeypatch.setenv("DECISION_PROVIDER", "google")
    assert client.jev_version() == "gemini-decision-2"


def test_auto_routes_gemini_model_to_google_when_gemini_key_is_set(sent, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or")
    monkeypatch.setenv("GEMINI_API_KEY", "gem-key")
    monkeypatch.setenv("DECISION_MODEL", "google/gemini-decision-2")
    assert client.jev_provider() == "Google"
    client.decide("hello", {})
    assert sent[0][0] == "https://generativelanguage.googleapis.com/v1beta/decisions"
    assert sent[0][1]["model"] == "gemini-decision-2"


def test_google_api_key_invalid_is_fatal(monkeypatch):
    class InvalidKeyResponse:
        ok, status_code = False, 400
        headers = {}
        text = '{"error": {"code": 400, "message": "API key not valid.", "details": [{"reason": "API_KEY_INVALID"}]}}'

    monkeypatch.setattr(client.requests, "post", lambda *a, **kw: InvalidKeyResponse())
    with pytest.raises(client.JevError) as exc:
        client.post("https://generativelanguage.googleapis.com/v1beta/decisions", {}, headers={"x-goog-api-key": "bad"})
    assert exc.value.fatal and exc.value.status == 401 and "invalid API key" in str(exc.value)


def test_cost_per_pair_scales_by_model():
    assert client.cost_per_pair("google/gemini-decision-2") > client.cost_per_pair("typesafe/jev-1.13")
    assert client.cost_per_pair("typesafe/jev-1.16") == client.cost_per_pair("typesafe/jev-1.13")


def test_thread_local_session_pooling():
    s1 = client._session()
    s2 = client._session()
    assert s1 is s2
    assert s1.adapters["https://"]._pool_maxsize == 64


def test_dotenv_is_cached_until_modified(sent, tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("OPENROUTER_API_KEY=first-key\n", encoding="utf-8")

    reads = 0
    orig_read_text = type(env_path).read_text

    def counting_read(self, *a, **kw):
        nonlocal reads
        if self.resolve() == env_path.resolve():
            reads += 1
        return orig_read_text(self, *a, **kw)

    monkeypatch.setattr(type(env_path), "read_text", counting_read)
    assert client.env("OPENROUTER_API_KEY") == "first-key"
    assert client.env("OPENROUTER_API_KEY") == "first-key"
    assert client.env("OPENROUTER_API_KEY") == "first-key"
    assert reads == 1

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    env_path.write_text("OPENROUTER_API_KEY=second-key-longer\n", encoding="utf-8")
    assert client.env("OPENROUTER_API_KEY") == "second-key-longer"
    assert reads == 2
