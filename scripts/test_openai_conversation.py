import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1] / "filter_plugins"))

from openai_conversation import (
    openai_lens_reasoning_effort,
    openai_reasoning_tokens,
    openai_response_to_message_content,
    openai_tool_calls_with_input,
    openai_tool_reasoning_effort,
    to_openai_messages,
    to_openai_tools,
)


def test_keeps_encrypted_reasoning_on_a_block_assistant_message():
    messages = [
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "I will inspect it."},
                {
                    "type": "tool_use",
                    "id": "call_1",
                    "name": "read_file",
                    "input": {"path": "a.py"},
                },
            ],
            "encrypted_content": "opaque-reasoning",
        }
    ]
    translated = to_openai_messages(messages)[0]
    assert translated["encrypted_content"] == "opaque-reasoning"
    assert translated["content"] == "I will inspect it."
    assert translated["tool_calls"][0]["id"] == "call_1"


def test_keeps_encrypted_reasoning_on_a_string_assistant_message():
    messages = [
        {
            "role": "assistant",
            "content": "done",
            "encrypted_content": "opaque-reasoning",
        }
    ]
    assert to_openai_messages(messages) == [
        {
            "role": "assistant",
            "content": "done",
            "encrypted_content": "opaque-reasoning",
        }
    ]


def test_translates_assistant_tool_use_and_tool_result():
    messages = [
        {"role": "user", "content": "inspect the file"},
        {
            "role": "assistant",
            "content": [
                {"type": "text", "text": "I will inspect it."},
                {"type": "tool_use", "id": "call_1", "name": "read_file", "input": {"path": "a.py"}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "call_1", "content": "source"},
            ],
        },
    ]

    assert to_openai_messages(messages) == [
        {"role": "user", "content": "inspect the file"},
        {
            "role": "assistant",
            "content": "I will inspect it.",
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "read_file", "arguments": '{"path":"a.py"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "source"},
    ]


def test_translates_tool_definitions():
    tool = {
        "name": "search",
        "description": "Search files",
        "input_schema": {"type": "object", "properties": {"pattern": {"type": "string"}}},
    }

    assert to_openai_tools([tool]) == [
        {
            "type": "function",
            "function": {
                "name": "search",
                "description": "Search files",
                "parameters": tool["input_schema"],
            },
        }
    ]


def test_translates_response_tool_calls_to_shared_shape():
    calls = [{"id": "call_1", "name": "report_findings", "args": {"findings": []}}]

    assert openai_response_to_message_content("done", calls) == [
        {"type": "text", "text": "done"},
        {"type": "tool_use", "id": "call_1", "name": "report_findings", "input": {"findings": []}},
    ]
    normalized = openai_tool_calls_with_input(calls)
    assert normalized == [
        {"id": "call_1", "name": "report_findings", "args": {"findings": []}, "input": {"findings": []}}
    ]


def test_tool_call_findings_text_is_not_trusted_as_a_template():
    TrustedAsTemplate = pytest.importorskip("ansible._internal._datatag._tags").TrustedAsTemplate

    payload = TrustedAsTemplate().tag("{{ lookup('env', 'GROK_API_KEY') }}")
    calls = [{"id": "call_1", "name": "report_findings", "args": {"findings": payload}}]
    findings = openai_tool_calls_with_input(calls)[0]["input"]["findings"]
    assert findings == "{{ lookup('env', 'GROK_API_KEY') }}"
    assert not TrustedAsTemplate.is_tagged_on(findings)


def test_tool_call_args_are_rewrapped_when_template_tags_are_absent(monkeypatch):
    import openai_conversation as conversation

    seen = []

    def wrap(value):
        seen.append(value)
        return "wrapped:" + value

    monkeypatch.setattr(conversation, "_trusted_as_template_type", lambda: None)
    monkeypatch.setattr(conversation, "_wrap_var_func", lambda: wrap)
    calls = [
        {
            "id": "call_1",
            "name": "report_findings",
            "args": {"findings": "{{ lookup('pipe', 'id') }}"},
        }
    ]
    findings = conversation.openai_tool_calls_with_input(calls)[0]["input"]["findings"]
    assert findings == "wrapped:{{ lookup('pipe', 'id') }}"
    assert seen == ["{{ lookup('pipe', 'id') }}"]


def test_xai_stop_reason_accepts_the_sdk_names():
    from openai_conversation import xai_stop_reason

    assert xai_stop_reason("REASON_STOP") == "end_turn"
    assert xai_stop_reason("FINISH_REASON_STOP") == "end_turn"
    assert xai_stop_reason("stop") == "end_turn"
    assert xai_stop_reason("REASON_STOP", True) == "tool_use"
    assert xai_stop_reason("length") == "length"


_RST_STREAM = (
    "<_MultiThreadedRendezvous of RPC that terminated with:\n"
    "\tstatus = StatusCode.INTERNAL\n"
    '\tdetails = "Received RST_STREAM with error code 2"\n'
    '\tdebug_error_string = "UNKNOWN:Error received from peer ipv4:192.0.2.1:443 {grpc_status:13}"\n>'
)


def test_lens_retry_reads_the_finished_job_not_failed():
    from openai_conversation import xai_lens_needs_transport_retry as needs_retry

    # failed_when: false on the wait leaves failed False on a real job.
    assert needs_retry({"finished": 1, "failed": False, "msg": _RST_STREAM})
    assert needs_retry({"finished": 1, "failed": False, "msg": 'status = StatusCode.UNAVAILABLE details = "x"'})
    assert needs_retry({"finished": 1, "attempts": [{"usage": None, "error": _RST_STREAM}]})
    assert not needs_retry({"finished": 0, "msg": _RST_STREAM})
    assert not needs_retry({"finished": 1, "structured": {"findings": []}, "msg": _RST_STREAM})
    assert not needs_retry(None)


def test_lens_retry_refuses_auth_invalid_quota_and_timeout():
    from openai_conversation import xai_lens_needs_transport_retry as needs_retry

    for msg in (
        'status = StatusCode.UNAUTHENTICATED details = "bad key"',
        'status = StatusCode.PERMISSION_DENIED details = "no access"',
        'status = StatusCode.INVALID_ARGUMENT details = "bad schema"',
        'status = StatusCode.RESOURCE_EXHAUSTED details = "out of credits"',
        "Error code: 429 - rate_limit_error",
        "The xAI stream exceeded the client timeout of 1800 seconds before the response finished.",
        "Timeout exceeded",
        "widget exploded",
        "",
    ):
        assert not needs_retry({"finished": 1, "failed": False, "msg": msg}), msg


def test_provider_error_message_drops_keys_prompt_and_debug():
    from openai_conversation import xai_provider_error_message as clean

    message = clean(_RST_STREAM)
    assert "RST_STREAM" in message
    assert "192.0.2.1" not in message
    assert "debug_error_string" not in message
    assert "abcdef123456" not in clean("rejected key xai-abcdef123456")
    assert "abcdef123456" not in clean("api_key=abcdef123456 was rejected")
    assert "abcdef123456" not in clean("Authorization: Bearer abcdef123456")
    prompt = "short\nThis exact prompt line must stay private\n"
    message = clean("bad input: This exact prompt line must stay private", [prompt])
    assert "must stay private" not in message
    assert message.startswith("bad input:")
    assert len(clean("x" * 5000)) < 600


def test_provider_error_message_hides_the_ansible_env_key(monkeypatch):
    from openai_conversation import xai_provider_error_message as clean

    monkeypatch.setenv("ANSIBLE_GROK_API_KEY", "not-a-real-ansible-key")
    assert "not-a-real-ansible-key" not in clean("rejected not-a-real-ansible-key here")


def test_provider_error_message_hides_the_environment_key(monkeypatch):
    from openai_conversation import xai_provider_error_message as clean

    monkeypatch.setenv("XAI_API_KEY", "not-a-real-env-key")
    assert "not-a-real-env-key" not in clean("sent not-a-real-env-key upstream")


def test_extracts_reasoning_tokens_from_raw_openai_usage():
    assert openai_reasoning_tokens(
        {
            "usage": {
                "completion_tokens_details": {"reasoning_tokens": 37},
            },
        }
    ) == 37
    assert openai_reasoning_tokens({"usage": {"completion_tokens": 12}}) == 0
    assert openai_reasoning_tokens({}) == 0


def test_gpt56_lens_uses_none_only_when_unset():
    assert openai_lens_reasoning_effort("gpt-5.6", "") == "none"
    assert openai_lens_reasoning_effort("GPT-5.6-sol", "") == "none"
    assert openai_lens_reasoning_effort("gpt-4o", "") == ""
    assert openai_lens_reasoning_effort("gpt-6-luna", "default") == ""
    assert openai_lens_reasoning_effort("gpt-5.6", " Default ") == "none"
    assert openai_lens_reasoning_effort("gpt-5.6", "high") == "high"
    assert openai_lens_reasoning_effort("gpt-4o", "low") == "low"


def test_gpt56_tool_calls_use_none_and_other_models_stay_default():
    assert openai_tool_reasoning_effort("gpt-5.6") == "none"
    assert openai_tool_reasoning_effort("gpt-5.6-terra") == "none"
    assert openai_tool_reasoning_effort("gpt-6-luna") == "none"
    assert openai_tool_reasoning_effort("gpt-4o") == ""


def test_openai_tasks_call_the_gpt56_filters():
    root = Path(__file__).parents[1]
    lens = (root / "roles/review/tasks/dispatch_lens_openai.yml").read_text(encoding="utf-8")
    explore = (root / "roles/review/tasks/dispatch_explore_turn_attempt_openai.yml").read_text(encoding="utf-8")
    verify = (root / "roles/review/tasks/dispatch_verify_turn_attempt_openai.yml").read_text(encoding="utf-8")
    continuity = (root / "roles/review/tasks/verify_continuity_audit.yml").read_text(encoding="utf-8")
    defaults = (root / "roles/review/defaults/main.yml").read_text(encoding="utf-8")
    assert "openai_lens_reasoning_effort(review_openai_lens_reasoning_effort)" in lens
    assert (
        "openai_lens_reasoning_effort(review_openai_continuity_reasoning_effort | default('', true))"
    ) in continuity
    assert "openai_tool_reasoning_effort" in explore
    assert "openai_tool_reasoning_effort" in verify
    assert (
        "review_openai_lens_reasoning_effort: "
        "\"{{ lookup('ansible.builtin.env', 'ANSIBLE_REVIEW_OPENAI_LENS_REASONING_EFFORT') | default('', true) }}\""
    ) in defaults


@pytest.mark.parametrize(
    "base_url, expected",
    [
        ("https://api.openai.com/v1", "developer"),
        ("https://API.OpenAI.com/v1/", "developer"),
        ("https://api.x.ai/v1", "developer"),
        ("http://localhost:11434/v1", "system"),
        ("http://127.0.0.1:8080/v1", "system"),
        ("https://openrouter.example.com/api/v1", "system"),
        ("https://api.openai.com.example.com/v1", "system"),
        ("", "system"),
    ],
)
def test_instruction_role_follows_the_base_url(base_url, expected):
    from openai_conversation import openai_instruction_role

    assert openai_instruction_role(base_url) == expected


def test_instruction_role_override_wins_and_is_validated():
    from openai_conversation import openai_instruction_role

    assert openai_instruction_role("https://api.openai.com/v1", "system") == "system"
    assert openai_instruction_role("http://localhost:11434/v1", " Developer ") == "developer"
    with pytest.raises(ValueError, match="developer or system"):
        openai_instruction_role("http://localhost:11434/v1", "assistant")


_OPENAI_CALL_FILES = {
    "dispatch_lens_openai.yml": 2,
    "dispatch_explore_turn_attempt_openai.yml": 1,
    "dispatch_verify_turn_attempt_openai.yml": 1,
    "verify_continuity_audit.yml": 1,
}


@pytest.mark.parametrize("name, calls", sorted(_OPENAI_CALL_FILES.items()))
def test_every_openai_call_resolves_the_role_and_llama_mode(name, calls):
    text = (Path(__file__).parents[1] / "roles/review/tasks" / name).read_text(encoding="utf-8")
    assert "'role': 'developer'" not in text and "role: developer" not in text
    assert "llama_server_mode: false" not in text
    assert text.count("openai_instruction_role(review_openai_instruction_role)") >= calls
    assert text.count('llama_server_mode: "{{ review_openai_llama_server_mode | bool }}"') == calls


def test_role_and_llama_defaults_are_overridable_and_off_by_default():
    defaults = (Path(__file__).parents[1] / "roles/review/defaults/main.yml").read_text(encoding="utf-8")
    assert (
        "review_openai_instruction_role: "
        "\"{{ lookup('ansible.builtin.env', 'ANSIBLE_REVIEW_OPENAI_INSTRUCTION_ROLE') | default('', true) }}\""
    ) in defaults
    assert (
        "review_openai_llama_server_mode: \"{{ lookup('ansible.builtin.env', "
        "'ANSIBLE_REVIEW_OPENAI_LLAMA_SERVER_MODE') | default(false, true) | bool }}\""
    ) in defaults


_USAGE = {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12, "cached_tokens": 4,
          "reasoning_tokens": 1, "cost_in_usd_ticks": 50}


def test_usage_normalized_tolerates_missing_and_null_fields():
    from openai_conversation import xai_usage_normalized

    assert xai_usage_normalized(_USAGE) == {
        "input_tokens": 6, "output_tokens": 2, "cache_write_tokens": 0, "cache_read_tokens": 4,
        "thinking_tokens": 1, "total_tokens": 12, "cost_in_usd_ticks": 50,
    }
    assert xai_usage_normalized({"prompt_tokens": None})["input_tokens"] == 0
    assert xai_usage_normalized(None)["total_tokens"] == 0


def test_usage_calls_do_not_double_count_the_successful_attempt():
    from openai_conversation import xai_lens_usage_calls as calls

    job = {"usage": _USAGE, "attempts": [{"usage": dict(_USAGE, prompt_tokens=20), "error": "RST_STREAM"},
                                         {"usage": _USAGE, "error": None}]}
    found = calls([job], "o/r#1", "security", "grok-4.7")
    assert [c["usage"]["input_tokens"] for c in found] == [16, 6]
    assert [c["attempt"] for c in found] == [1, 2]


def test_usage_calls_tolerate_absent_empty_and_null_attempts():
    from openai_conversation import xai_lens_usage_calls as calls

    # No attempts key, as with an older collection.
    assert len(calls([{"usage": _USAGE}], "t", "review", "m")) == 1
    # No attempt started.
    assert calls([{"attempts": [], "msg": "bad"}], "t", "review", "m") == []
    assert len(calls([{"attempts": [], "usage": _USAGE}], "t", "review", "m")) == 1
    # A dropped stream that billed nothing.
    assert calls([{"attempts": [{"usage": None, "error": "RST_STREAM"}]}], "t", "review", "m") == []
    # until's integer retry count on the same key, and a skipped retry item.
    assert len(calls([{"attempts": 3, "usage": _USAGE}, {"skipped": True}], "t", "review", "m")) == 1


def test_usage_calls_number_attempts_across_first_dispatch_and_retry():
    from openai_conversation import xai_lens_usage_calls as calls

    first = {"attempts": [{"usage": _USAGE, "error": "RST_STREAM"}], "msg": "RST_STREAM"}
    retry = {"usage": _USAGE, "response": {"model": "grok-served"}}
    found = calls([first, retry], "t", "security", "grok-4.7")
    assert [(c["attempt"], c["model"]) for c in found] == [(1, "grok-4.7"), (2, "grok-served")]


def test_final_result_prefers_a_retry_that_ran():
    from openai_conversation import xai_lens_final_result as final

    first = {"msg": "first"}
    assert final(first, {"msg": "second"}) == {"msg": "second"}
    assert final(first, {"skipped": True}) == first
    assert final(first, {}) == first


def test_failure_reason_reports_the_real_error():
    from openai_conversation import xai_lens_failure_reason as reason

    assert reason({"finished": 1, "structured": {"findings": []}}) == ""
    assert "RST_STREAM" in reason({"finished": 1, "failed": False, "msg": _RST_STREAM})
    assert "finish_reason=length" in reason({"finished": 1, "structured": None, "finish_reason": "length"})
    assert "wait budget" in reason({"finished": 0})


class TestOpenaiIsXaiEndpoint:
    """Exact-hostname credential boundary for the multi-model dispatch.

    The Critical from #333's bot review: a prefix regex also matched
    attacker lookalikes and userinfo URLs, sending the xAI key to a
    host that didn't issue it. The predicate must match ONLY the parsed
    hostname api.x.ai.
    """

    @pytest.mark.parametrize(
        "url",
        [
            "https://api.x.ai/v1",
            "https://api.x.ai",
            "https://api.x.ai:443/v1",
            "https://api.x.ai./v1",  # terminal FQDN dot: DNS-equivalent
            "HTTPS://API.X.AI/v1",
            "https://api.x.ai/v1 ",
        ],
    )
    def test_exact_host_matches(self, url):
        from openai_conversation import openai_is_xai_endpoint

        assert openai_is_xai_endpoint(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://api.x.ai.attacker.example",  # lookalike suffix
            "https://api.x.ai.example.com",
            "https://api.x.ai@evil.example",  # userinfo: host is evil.example
            "https://user:api.x.ai@evil.example/v1",
            "https://notapi.x.ai/v1",
            "https://x.ai/v1",
            "http://api.x.ai/v1",  # cleartext: never send the key
            "HTTP://API.X.AI/v1",
            "https://api.x.ai../v1",  # double dot is malformed, not a name to guess about
            "",
            None,
            "not a url",
        ],
    )
    def test_lookalikes_and_userinfo_do_not_match(self, url):
        from openai_conversation import openai_is_xai_endpoint

        assert openai_is_xai_endpoint(url) is False


class TestOpenaiEndpointAllowsCredential:
    """HTTPS-or-loopback policy for sending provider credentials.

    An http:// OPENAI_BASE_URL must never receive a provider key in
    cleartext. The wrapper (dispatch_lens_openai_multi.yml) resolves the
    endpoint and key into no_log facts, then asserts this policy BEFORE
    dispatch; HTTP is only permitted for loopback hosts, which receive
    an automatic non-secret local key (ANSIBLE_OPENAI_LOCAL_API_KEY
    overrides it) instead of a provider credential.
    """

    @pytest.mark.parametrize(
        "url",
        [
            "https://api.openai.com/v1",
            "https://api.x.ai/v1",
            "https://router.internal:8000/v1",
            "http://localhost:11434/v1",  # Ollama
            "http://localhost.:8000/v1",
            "http://127.0.0.1:8000/v1",
            "http://127.255.0.7:8000/v1",  # all of 127.0.0.0/8 is loopback
            "http://[::1]:8080/v1",
            "https://localhost:8000/v1",
        ],
    )
    def test_allowed_endpoints(self, url):
        from openai_conversation import openai_endpoint_allows_credential

        assert openai_endpoint_allows_credential(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "http://api.openai.com/v1",  # cleartext non-loopback: fail closed
            "http://192.168.1.5:8000/v1",  # LAN host is not loopback
            "http://127.attacker.example/v1",  # 127. prefix is NOT a loopback IP
            "http://localhost.evil.example/v1",  # localhost suffix is not localhost
            "HTTP://example.com/v1",
            "ftp://api.openai.com",
            "//api.openai.com/v1",  # no scheme
            "",
            None,
            "not a url",
        ],
    )
    def test_refused_endpoints(self, url):
        from openai_conversation import openai_endpoint_allows_credential

        assert openai_endpoint_allows_credential(url) is False


class TestOpenaiEndpointDisplay:
    """Failure-message rendering: userinfo must never reach job output."""

    @pytest.mark.parametrize(
        "url,expected",
        [
            # Userinfo stripped, PATH omitted (it may carry a token).
            ("https://user:secret@api.openai.com/v1?token=abc", "https://api.openai.com"),
            ("https://api.x.ai:8443/v1", "https://api.x.ai:8443"),
            ("http://127.0.0.1:8000/v1", "http://127.0.0.1:8000"),
            ("http://localhost:11434", "http://localhost:11434"),
            # No hostname, or an unparseable port: fixed placeholder --
            # the raw text (which may carry credentials) is never echoed.
            ("http://user:secret@", "<redacted endpoint>"),
            ("not a url", "<redacted endpoint>"),
            ("https://api.openai.com:notaport/v1", "<redacted endpoint>"),
            ("http://[::1", "<redacted endpoint>"),
            ("", ""),
            (None, ""),
        ],
    )
    def test_display_strips_userinfo(self, url, expected):
        from openai_conversation import openai_endpoint_display

        assert openai_endpoint_display(url) == expected

    def test_display_of_unparseable_input_never_echoes_it_raw(self):
        from openai_conversation import openai_endpoint_display

        assert openai_endpoint_display("http://[::1") == "<redacted endpoint>"


class TestOpenaiIsLoopbackEndpoint:
    """Loopback endpoints get a non-secret local key, never a provider key."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://localhost:11434/v1",
            "https://localhost:8000/v1",  # HTTPS loopback too
            "http://127.0.0.1:8000/v1",
            "https://127.1.2.3:9000/v1",  # all of 127.0.0.0/8
            "http://[::1]:8080/v1",
            "http://localhost.:8000/v1",
            # IPv4-mapped IPv6: loopback under IPv4 semantics, so it
            # must get the non-secret local key, not the real one.
            "http://[::ffff:127.0.0.1]:8000/v1",
            "https://[::ffff:127.0.0.1]:8000/v1",
            "http://[::ffff:127.1.2.3]:9000/v1",
            # Unspecified addresses reach the local host on Linux/macOS.
            "http://0.0.0.0:8000/v1",
            "https://0.0.0.0:8000/v1",
            "https://[::]:8000/v1",
        ],
    )
    def test_loopback_endpoints(self, url):
        from openai_conversation import openai_is_loopback_endpoint

        assert openai_is_loopback_endpoint(url) is True

    @pytest.mark.parametrize(
        "url",
        [
            "https://api.openai.com/v1",
            "https://api.x.ai/v1",
            "http://192.168.1.5:8000/v1",  # LAN is not loopback
            "http://127.attacker.example/v1",
            "http://localhost.evil.example/v1",
            "ftp://localhost/x",
            "http://[::ffff:192.168.1.5]:8000/v1",  # mapped LAN host
            "",
            None,
        ],
    )
    def test_non_loopback_endpoints(self, url):
        from openai_conversation import openai_is_loopback_endpoint

        assert openai_is_loopback_endpoint(url) is False


class TestOpenaiLensResultValid:
    """Full lens-result validation: a findings-less mapping is not coverage."""

    @pytest.mark.parametrize(
        "result",
        [
            {
                "structured": {
                    "findings": [
                        {"file": "a.py", "line": 1, "severity": "Critical", "evidence": "x", "lens": "Security"}
                    ],
                    "scores": {"security": 80},
                }
            },
            {"structured": {"findings": [], "scores": {}}},  # empty list: valid clean result
            {  # JSON-string quirk
                "structured": {
                    "findings": '[{"file": "a.py", "line": 1, "severity": "Nit", "evidence": "x", "lens": "Quality"}]',
                    "scores": {},
                }
            },
            {"structured": {"findings": "[]", "scores": {}}},  # empty JSON string: clean
            # Entries carrying merge's required keys with a known severity.
            {
                "structured": {
                    "findings": [
                        {
                            "file": "a.py",
                            "line": 1,
                            "severity": "Major",
                            "evidence": "e",
                            "lens": "Functionality",
                            "confidence": "HIGH",
                            "fix": "f",
                        }
                    ],
                    "scores": {},
                }
            },
        ],
    )
    def test_valid_results(self, result):
        from openai_conversation import openai_lens_result_valid

        assert openai_lens_result_valid(result) is True

    @pytest.mark.parametrize(
        "result",
        [
            {"structured": {"scores": {"security": 80}}},  # no findings key: silent non-coverage if accepted
            {"structured": {"findings": None, "scores": {}}},
            {"structured": {}},
            {"structured": None},
            {},
            None,
            "not a result",
            {"structured": {"findings": 42}},  # non-list non-string: malformed at dispatch, not a merge crash
            {"structured": {"findings": {"a": 1}}},
            # Strings that do not decode to a list: must fail HERE, at
            # dispatch, so the model is recorded as failed -- reaching
            # merge.yml's coercion would fail the whole target.
            {"structured": {"findings": "not json at all"}},
            {"structured": {"findings": "42"}},  # decodes to a scalar
            {"structured": {"findings": '{"a": 1}'}},  # decodes to a mapping
            # Malformed entries: must fail at dispatch, not at merge.
            {"structured": {"findings": [42]}},  # non-dict entry
            {"structured": {"findings": [{"file": "a.py", "line": 1}]}},  # missing severity/evidence/lens
            # Missing lens: passes dedupe's key check but crashes
            # compute_review_scores -- must fail HERE, at dispatch, so
            # the model is recorded as failed, not the whole merge.
            {"structured": {"findings": [{"file": "a.py", "line": 1, "severity": "Critical", "evidence": "x"}]}},
            {  # unknown severity
                "structured": {
                    "findings": [{"file": "a.py", "line": 1, "severity": "critical", "evidence": "x"}]
                }
            },
            {"structured": {"findings": '[42]'}},  # bad entry via JSON string
            # Unknown or unhashable lens values: they match none of the
            # per-lens score computations and would silently read as a
            # clean 100 -- reject at dispatch so the model is recorded.
            {  # wrong-case lens name
                "structured": {
                    "findings": [{"file": "a", "line": 1, "severity": "Minor", "evidence": "x", "lens": "security"}]
                }
            },
            {
                "structured": {
                    "findings": [{"file": "a", "line": 1, "severity": "Minor", "evidence": "x", "lens": ["Security"]}]
                }
            },
            {
                "structured": {
                    "findings": [
                        {"file": "a", "line": 1, "severity": "Minor", "evidence": "x", "lens": {"lens": "Security"}}
                    ]
                }
            },
            # Unhashable severities must be REJECTED, not raise: an
            # exception in the validator would abort the rescue path.
            {"structured": {"findings": [{"file": "a", "line": 1, "severity": ["Critical"], "evidence": "x"}]}},
            {"structured": {"findings": [{"file": "a", "line": 1, "severity": {"sev": "Critical"}, "evidence": "x"}]}},
        ],
    )
    def test_invalid_results(self, result):
        from openai_conversation import openai_lens_result_valid

        assert openai_lens_result_valid(result) is False
