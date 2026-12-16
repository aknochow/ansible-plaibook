# -*- coding: utf-8 -*-
"""Jinja filters for the OpenAI Chat Completions wire format.

The review role keeps one provider-neutral, Claude-shaped conversation so the
existing tool runner can execute read-only tools in Ansible.  OpenAI uses a
different representation for assistant tool calls and tool results, so this
module translates at the provider boundary instead of duplicating the review
loop.
"""
from __future__ import annotations

import importlib.util
import ipaddress
import json
import os
import re
import socket
from pathlib import Path
from urllib.parse import urlparse, urlsplit

_GPT56 = re.compile(r"^gpt-5\.6(?:$|-)")
_GPT6_LUNA = re.compile(r"^gpt-6-luna(?:$|-)")
# Hosts known to accept the ``developer`` role. Every other OpenAI-compatible
# server gets ``system``: the Ollama, llama.cpp, and vLLM chat templates
# drop a ``developer`` message, so the model never sees its instructions.
_DEVELOPER_ROLE_HOSTS = frozenset({"api.openai.com", "api.x.ai"})
_INSTRUCTION_ROLES = ("developer", "system")


def _copy_encrypted(item: dict, message: dict) -> dict:
    """Keep a prior turn's encrypted reasoning on the translated message."""
    encrypted = message.get("encrypted_content")
    if isinstance(encrypted, str) and encrypted:
        item["encrypted_content"] = encrypted
    return item


def to_openai_messages(messages: list) -> list:
    """Translate the role's Claude-shaped conversation to Chat Completions messages."""
    result = []
    for message in messages:
        role = message.get("role")
        content = message.get("content")

        if isinstance(content, str):
            result.append(_copy_encrypted({"role": role, "content": content}, message))
            continue

        blocks = content or []
        text_parts = []
        tool_calls = []
        tool_results = []
        for block in blocks:
            block_type = block.get("type")
            if block_type == "text" and block.get("text"):
                text_parts.append(block["text"])
            elif block_type == "tool_use":
                tool_calls.append(
                    {
                        "id": block["id"],
                        "type": "function",
                        "function": {
                            "name": block["name"],
                            "arguments": json.dumps(block.get("input") or {}, separators=(",", ":")),
                        },
                    }
                )
            elif block_type == "tool_result":
                tool_results.append(
                    {
                        "role": "tool",
                        "tool_call_id": block.get("tool_use_id"),
                        "content": str(block.get("content", "")),
                    }
                )
            else:
                text_parts.append(str(block))

        if role == "assistant":
            assistant = {"role": "assistant", "content": "\n".join(text_parts) or None}
            if tool_calls:
                assistant["tool_calls"] = tool_calls
            result.append(_copy_encrypted(assistant, message))
        elif tool_results:
            result.extend(tool_results)
        else:
            result.append({"role": role, "content": "\n".join(text_parts)})

    return result


def to_openai_tools(tools: list) -> list:
    """Translate Claude-shaped tool definitions to OpenAI function tools."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": tool["input_schema"],
            },
        }
        for tool in tools
    ]


def openai_response_to_message_content(text: str, tool_calls: list) -> list:
    """Translate a flattened collection response into Claude-shaped content blocks."""
    blocks = []
    if text:
        blocks.append({"type": "text", "text": text})
    for call in tool_calls or []:
        blocks.append(
            {
                "type": "tool_use",
                "id": call.get("id"),
                "name": call.get("name"),
                "input": call.get("args") or {},
            }
        )
    return blocks


def _trusted_as_template_type():
    """Return Ansible 2.19's template tag, or None on ansible-core 2.16."""
    try:
        from ansible._internal._datatag._tags import TrustedAsTemplate
    except ImportError:
        return None
    return TrustedAsTemplate


def _wrap_var_func():
    """Return ansible-core 2.16's unsafe wrapper, when that module exists."""
    try:
        from ansible.utils.unsafe_proxy import wrap_var
    except ImportError:
        return None
    return wrap_var


def _copy_model_value(value, untag_type, wrap):
    """Copy model text without leaving it templatable on the controller.

    Ansible 2.19 re-templates a string tagged ``TrustedAsTemplate``, so those
    strings are untagged. Ansible 2.16 has no such tag; ``wrap_var`` keeps the
    copy unsafe after ``dict()`` drops the original wrapper.
    """
    if isinstance(value, str):
        if untag_type is not None:
            return untag_type.untag(value)
        if wrap is not None:
            return wrap(value)
        return value
    if isinstance(value, dict):
        return {key: _copy_model_value(item, untag_type, wrap) for key, item in value.items()}
    if isinstance(value, list):
        return [_copy_model_value(item, untag_type, wrap) for item in value]
    return value


def openai_tool_calls_with_input(tool_calls: list) -> list:
    """Add the shared loop's ``input`` alias to the collection's ``args`` calls.

    ``args`` is model-controlled text. Copying it into a new dict drops
    Ansible's unsafe wrapper, and the next ``{{ input.findings }}`` then
    templates ``{{ }}`` inside that text on the controller.
    """
    untag_type = _trusted_as_template_type()
    wrap = None if untag_type is not None else _wrap_var_func()
    wrapped = []
    for call in tool_calls or []:
        args = call.get("args") or {}
        wrapped.append(dict(call, input=_copy_model_value(args, untag_type, wrap)))
    return wrapped


def openai_endpoint_display(base_url: str) -> str:
    """The endpoint's scheme, host, and port only: safe to print.

    For failure messages: an operator's OPENAI_BASE_URL may embed
    credentials as userinfo (https://user:pass@host) or a token in the
    path, and echoing the raw URL into a fail_msg would land them in
    job output and CI logs. The PATH is deliberately omitted and
    userinfo stripped; a URL with no hostname or an unparseable port
    renders as a fixed placeholder rather than any raw text.
    """
    if not base_url:
        return ""
    try:
        parsed = urlsplit(str(base_url).strip())
    except ValueError:
        return "<redacted endpoint>"
    host = parsed.hostname or ""
    if not host:
        return "<redacted endpoint>"
    try:
        port = parsed.port
    except ValueError:
        # The port text itself is untrusted input; do not let the
        # exception message echo it.
        return "<redacted endpoint>"
    return f"{parsed.scheme}://{host}" + (f":{port}" if port else "")


def _hostname_is_loopback(host: str) -> bool:
    """Local-host policy: 'localhost', a real loopback IP, or an unspecified address.

    Unspecified (0.0.0.0, ::) is not technically loopback, but
    connecting to either reaches the local host on Linux and macOS, so
    the never-send-a-real-key-to-a-local-service policy applies to them
    too. Everything else -- including a 127.-looking name that is not a
    valid IP -- is not local.
    """
    host = (host or "").lower().rstrip(".")
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    # IPv4-mapped IPv6 (::ffff:127.0.0.1) is loopback only under IPv4
    # semantics -- IPv6Address.is_loopback is true for ::1 alone, so an
    # unmapped check would hand the REAL provider key to a local
    # service reachable through its mapped form.
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or addr.is_unspecified


def openai_is_loopback_endpoint(base_url: str) -> bool:
    """True for an HTTP(S) endpoint whose host is localhost or a loopback IP.

    Multi-model dispatch sends a NON-SECRET local key to loopback
    endpoints (see dispatch_lens_openai_multi.yml): a local router or
    service must never receive, log, or expose the real OpenAI provider
    credential. Both HTTP and HTTPS loopback endpoints qualify.
    """
    try:
        parsed = urlsplit(str(base_url or "").strip())
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    return _hostname_is_loopback(parsed.hostname or "")


def _is_noncanonical_ipv4(host: str) -> bool:
    """A numeric IPv4 form the OS resolves but ipaddress rejects (127.1, 0x7f.1, 2130706433).

    socket.inet_aton accepts the short/hex/octal forms an OS resolver
    also accepts; ipaddress only accepts the canonical dotted-quad. A
    form in that gap (e.g. 127.1, which resolves to 127.0.0.1) would
    otherwise slip past the loopback policy and send a real provider
    key to a local service. Such hosts fail the endpoint policy closed:
    write the canonical form instead.
    """
    try:
        socket.inet_aton(host)
    except OSError:
        return False
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return True
    return False


def openai_endpoint_allows_credential(base_url: str) -> bool:
    """True when provider credentials may be sent to this endpoint.

    Policy for the multi-model lens dispatch: HTTPS for any non-loopback
    host; HTTP only for loopback (a local router such as Ollama or vLLM,
    which receives an automatic non-secret local key -- see
    ANSIBLE_OPENAI_LOCAL_API_KEY in dispatch_lens_openai_multi.yml). A
    cleartext non-loopback endpoint fails closed -- the wrapper asserts
    this before dispatch rather than silently sending the key. So does
    a NONCANONICAL numeric IPv4 host (127.1, 0x7f.1, 2130706433): the
    OS resolves them -- to loopback, typically -- so they must never
    receive a real key under either branch; write the canonical form.
    """
    try:
        parsed = urlsplit(str(base_url or "").strip())
    except ValueError:
        return False
    host = parsed.hostname or ""
    if _is_noncanonical_ipv4(host):
        return False
    if parsed.scheme.lower() == "https":
        return True
    if parsed.scheme.lower() != "http":
        return False
    if not host:
        return False
    return _hostname_is_loopback(host)


# The lens-result validity check mirrors compute_review_scores.py's
# required per-finding keys and value enums: severity_points (merge
# time), the _finding_item schema, and these two sets must stay in sync
# deliberately -- a finding outside the contract would otherwise pass
# dispatch and either fail the whole target's merge or silently score
# its lens 100 from zero matching findings.
_LENS_SEVERITIES = frozenset(("Critical", "Major", "Minor", "Nit"))
# The lens names compute_review_scores.LENSES (and the schema enum)
# score against; an unknown lens matches none of them.
_LENS_FINDING_LENSES = frozenset(("Functionality", "Security", "Quality"))
_LENS_REQUIRED_FINDING_KEYS = frozenset(("file", "line", "severity", "evidence", "lens"))


def _findings_list_valid(findings: object) -> bool:
    """Every entry is a dict with merge's required keys and known severity and lens values."""
    if not isinstance(findings, list):
        return False
    for finding in findings:
        if not isinstance(finding, dict):
            return False
        if not _LENS_REQUIRED_FINDING_KEYS.issubset(finding):
            return False
        severity = finding["severity"]
        # isinstance first: an unhashable severity (list, mapping) raises
        # TypeError in the set-membership test, and an exception here
        # would abort the rescue/salvage path instead of recording this
        # one model as failed.
        if not isinstance(severity, str) or severity not in _LENS_SEVERITIES:
            return False
        # Same reasoning for lens: an unknown or unhashable lens value
        # matches none of the per-lens score computations, silently
        # reading as a clean 100 instead of this model's failure.
        lens = finding["lens"]
        if not isinstance(lens, str) or lens not in _LENS_FINDING_LENSES:
            return False
    return True


def openai_lens_result_valid(result: object) -> bool:
    """True when a raw lens result carries the structured findings it promised.

    The dispatch gates use this instead of testing ``structured`` alone:
    a mapping without a ``findings`` key (or a null one) would otherwise
    pass, be accumulated as coverage, and merge as zero findings --
    silent non-coverage. ``findings`` must be a list (the schema shape)
    or a JSON-encoded STRING -- and the string must actually decode to
    a list. Every ENTRY must then be dict-carrying the full per-finding
    contract (file, line, severity, evidence, lens -- see
    compute_review_scores.py and dedupe_findings.py) with a severity in
    the schema's enum, so malformed entries enter the per-model rescue
    path here instead of failing the whole target's merge. An empty list is a valid clean result.
    """
    if not isinstance(result, dict):
        return False
    structured = result.get("structured")
    if not isinstance(structured, dict):
        return False
    findings = structured.get("findings")
    if findings is None:
        return False
    if isinstance(findings, str):
        try:
            findings = json.loads(findings)
        except (json.JSONDecodeError, ValueError):
            return False
    return _findings_list_valid(findings)


def openai_is_xai_endpoint(base_url: str) -> bool:
    """True only for an HTTPS URL whose actual host is exactly api.x.ai.

    Credential-boundary check for the multi-model lens dispatch: a
    prefix regex also matches attacker lookalikes
    (https://api.x.ai.attacker.example) and is fooled by userinfo
    (https://api.x.ai@evil.example, whose host is evil.example), so the
    xAI key is only selected on the parsed hostname -- and only over
    HTTPS, so http://api.x.ai never sends the key in cleartext.
    urlsplit's ``hostname`` lowercases and strips userinfo, port, and
    path.
    """
    try:
        parsed = urlsplit(str(base_url or "").strip())
    except ValueError:
        return False
    host = parsed.hostname
    if host:
        # A single terminal dot is a legal FQDN marker and DNS-equivalent:
        # https://api.x.ai./v1 IS api.x.ai. Strip exactly one trailing
        # dot (a double dot is malformed input, not a name to guess
        # about) so the credential chain is never silently selected the
        # wrong way around a formatting difference.
        host = host[:-1] if host.endswith(".") else host
    return parsed.scheme.lower() == "https" and bool(host) and host.lower() == "api.x.ai"


def openai_lens_reasoning_effort(model: str, configured: str = "") -> str:
    """Reasoning effort for a structured lens call.

    An operator value wins. gpt-5.6 Chat Completions rejects function tools
    unless the effort is ``none``. Every other model keeps the API default,
    which is an empty string the task omits. ``default`` means the same
    thing. The API rejects it as a literal value.
    """
    chosen = (configured or "").strip()
    if chosen.lower() == "default":
        chosen = ""
    if chosen:
        return chosen
    if _GPT56.match((model or "").strip().lower()):
        return "none"
    return ""


def openai_instruction_role(base_url: str, configured: str = "") -> str:
    """Role for the instruction message of a Chat Completions call.

    An operator value (``developer`` or ``system``) wins. Otherwise
    ``developer`` for the hosted OpenAI and xAI APIs, and ``system`` for any
    other base URL.
    """
    chosen = (configured or "").strip().lower()
    if chosen:
        if chosen not in _INSTRUCTION_ROLES:
            raise ValueError(
                f"review_openai_instruction_role must be developer or system, not {configured!r}"
            )
        return chosen
    host = (urlparse((base_url or "").strip()).hostname or "").lower()
    return "developer" if host in _DEVELOPER_ROLE_HOSTS else "system"


def openai_tool_reasoning_effort(model: str) -> str:
    """Reasoning effort for a Chat Completions call that sends function tools.

    gpt-5.6 and gpt-6-luna require ``none``. Other models stay on the API default.
    """
    name = (model or "").strip().lower()
    if _GPT56.match(name) or _GPT6_LUNA.match(name):
        return "none"
    return ""


_XAI_END_REASONS = {"stop", "REASON_STOP", "FINISH_REASON_STOP"}


def xai_stop_reason(finish_reason: str, has_tool_calls: bool = False) -> str:
    """Map an xAI finish reason onto the shared explore/verify stop_reason.

    The SDK has returned ``stop``, ``REASON_STOP``, and ``FINISH_REASON_STOP``
    for a normal end. A tool call is ``tool_use`` regardless of that string.
    """
    if has_tool_calls:
        return "tool_use"
    reason = finish_reason or ""
    if reason in _XAI_END_REASONS:
        return "end_turn"
    return reason or "unknown"


_failure_classifier = None


def _provider_failure_class(msg: str) -> str:
    """Use the verify classifier, so xAI lens, explore, and verify share one list."""
    global _failure_classifier
    if _failure_classifier is None:
        path = Path(__file__).resolve().parents[1] / "action_plugins" / "classify_verify_provider_failure.py"
        spec = importlib.util.spec_from_file_location("_plaibook_provider_failure", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _failure_classifier = module.provider_failure_class
    return _failure_classifier(msg)


def _xai_error_text(result: dict) -> str:
    """The module's own error: msg, else the error on its last attempt."""
    msg = result.get("msg")
    if msg:
        return str(msg)
    attempts = result.get("attempts")
    if isinstance(attempts, list) and attempts and isinstance(attempts[-1], dict):
        return str(attempts[-1].get("error") or "")
    return ""


def xai_lens_needs_transport_retry(result: dict) -> bool:
    """True when one lens died on a dropped stream and should be sent once more.

    The wait task's failed_when: false rewrites ``failed``, so this reads what
    the job left: it finished, it has no structured output, and its message is
    a transient failure. Auth, invalid-request, quota, and timeout are not.
    """
    if not isinstance(result, dict) or not result.get("finished"):
        return False
    if isinstance(result.get("structured"), dict):
        return False
    return _provider_failure_class(_xai_error_text(result)) == "transient"


_XAI_KEY_PATTERNS = (
    re.compile(r"\bxai-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bBearer\s+\S+", re.IGNORECASE),
)
_XAI_KEY_ASSIGNMENT = re.compile(r"\b(api[_-]?key|auth[_-]?token)(\s*[=:]\s*)[^\s,;]+", re.IGNORECASE)
_GRPC_DEBUG_TEXT = re.compile(r"\s*debug_error_string\s*=.*", re.DOTALL)
_XAI_ERROR_LIMIT = 500


def xai_provider_error_message(msg: str, redact=None) -> str:
    """Make provider error text safe to show in a failure message.

    Removes API keys, gRPC's peer debug string, and any line of the prompts in
    ``redact``. The text is from the provider, so it stays untemplatable.
    """
    text = _GRPC_DEBUG_TEXT.sub("", str(msg or ""))
    for name in ("XAI_API_KEY", "GROK_API_KEY", "ANSIBLE_GROK_API_KEY"):
        secret = os.environ.get(name)
        if secret:
            text = text.replace(secret, "<api_key>")
    for pattern in _XAI_KEY_PATTERNS:
        text = pattern.sub("<api_key>", text)
    text = _XAI_KEY_ASSIGNMENT.sub(r"\1\2<api_key>", text)
    for prompt in redact or []:
        for line in str(prompt).splitlines():
            line = line.strip()
            # Short lines are headings and common words, not prompt content.
            if len(line) >= 20 and line in text:
                text = text.replace(line, "<prompt text>")
    text = " ".join(text.split())
    if len(text) > _XAI_ERROR_LIMIT:
        text = text[:_XAI_ERROR_LIMIT] + "..."
    untag_type = _trusted_as_template_type()
    return _copy_model_value(text, untag_type, None if untag_type is not None else _wrap_var_func())


def _usage_int(usage: dict, key: str) -> int:
    value = usage.get(key)
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def xai_usage_normalized(usage: dict) -> dict:
    """Translate aknochow.xai.chat usage to the pipeline's normalized shape."""
    if not isinstance(usage, dict):
        usage = {}
    cached = _usage_int(usage, "cached_tokens")
    return {
        "input_tokens": max(_usage_int(usage, "prompt_tokens") - cached, 0),
        "output_tokens": _usage_int(usage, "completion_tokens"),
        "cache_write_tokens": 0,
        "cache_read_tokens": cached,
        "thinking_tokens": _usage_int(usage, "reasoning_tokens"),
        "total_tokens": _usage_int(usage, "total_tokens"),
        "cost_in_usd_ticks": _usage_int(usage, "cost_in_usd_ticks"),
    }


def _xai_billed_usages(result: dict) -> list:
    """Every usage one job billed, oldest first.

    ``attempts`` has one entry per module attempt, and its last entry is the
    response top-level ``usage`` also reports, so only one of the two counts.
    A collection without ``attempts`` has only top-level ``usage``.
    """
    attempts = result.get("attempts")
    if isinstance(attempts, list):
        usages = [a["usage"] for a in attempts if isinstance(a, dict) and isinstance(a.get("usage"), dict)]
        if usages:
            return usages
    usage = result.get("usage")
    return [usage] if isinstance(usage, dict) and usage else []


def xai_lens_usage_calls(results: list, target: str, lens: str, model: str) -> list:
    """pipeline_agent_calls entries for one lens's jobs, first dispatch and retry.

    An attempt with no usage is left out. It billed nothing, and a zero entry
    would mark a model priced only by ticks as unpriced.
    """
    calls = []
    for result in results or []:
        if not isinstance(result, dict):
            continue
        response = result.get("response")
        served = response.get("model") if isinstance(response, dict) else None
        for usage in _xai_billed_usages(result):
            calls.append(
                {
                    "target": target,
                    "lens": lens,
                    "model": served or model,
                    "usage": xai_usage_normalized(usage),
                    "attempt": len(calls) + 1,
                }
            )
    return calls


def xai_lens_final_result(first: dict, retry: dict) -> dict:
    """The retry's result when one ran, so the last error is the one reported."""
    if isinstance(retry, dict) and retry and not retry.get("skipped"):
        return retry
    return first


def xai_lens_failure_reason(result: dict, redact=None) -> str:
    """Empty when the lens has structured output. Otherwise a sanitized reason."""
    if not isinstance(result, dict):
        return "the lens returned no result"
    if isinstance(result.get("structured"), dict):
        return ""
    if not result.get("finished"):
        return "the job did not finish inside the wait budget"
    error = _xai_error_text(result)
    if error:
        return xai_provider_error_message(error, redact)
    reason = re.sub(r"[^A-Za-z0-9_.-]", "", str(result.get("finish_reason") or "unknown"))
    return f"no structured output despite response_schema being set (finish_reason={reason})"


def openai_reasoning_tokens(response: dict) -> int:
    """Return provider-reported hidden reasoning tokens from a raw response."""
    if not isinstance(response, dict):
        return 0
    usage = response.get("usage")
    if not isinstance(usage, dict):
        return 0
    details = usage.get("completion_tokens_details")
    if not isinstance(details, dict):
        return 0
    value = details.get("reasoning_tokens", 0)
    return int(value) if isinstance(value, (int, float)) else 0


class FilterModule:
    def filters(self):
        return {
            "to_openai_messages": to_openai_messages,
            "to_openai_tools": to_openai_tools,
            "openai_response_to_message_content": openai_response_to_message_content,
            "openai_tool_calls_with_input": openai_tool_calls_with_input,
            "openai_lens_reasoning_effort": openai_lens_reasoning_effort,
            "openai_tool_reasoning_effort": openai_tool_reasoning_effort,
            "openai_instruction_role": openai_instruction_role,
            "openai_reasoning_tokens": openai_reasoning_tokens,
            "openai_is_xai_endpoint": openai_is_xai_endpoint,
            "openai_endpoint_allows_credential": openai_endpoint_allows_credential,
            "openai_endpoint_display": openai_endpoint_display,
            "openai_is_loopback_endpoint": openai_is_loopback_endpoint,
            "openai_lens_result_valid": openai_lens_result_valid,
            "xai_stop_reason": xai_stop_reason,
            "xai_lens_needs_transport_retry": xai_lens_needs_transport_retry,
            "xai_provider_error_message": xai_provider_error_message,
            "xai_usage_normalized": xai_usage_normalized,
            "xai_lens_usage_calls": xai_lens_usage_calls,
            "xai_lens_final_result": xai_lens_final_result,
            "xai_lens_failure_reason": xai_lens_failure_reason,
        }
