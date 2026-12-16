#!/usr/bin/python
# Copyright: (c) 2026, Adam Knochowski (@aknochow)
# GNU General Public License v3.0+ (see COPYING or https://www.gnu.org/licenses/gpl-3.0.txt)
# SPDX-License-Identifier: GPL-3.0+
"""Offline stand-in for aknochow.openai.chat. Never calls a provider API.

OPENAI_CHAT_STUB_FILE holds a JSON object keyed by
"<schema-name>@<model>", where schema-name is the response_format
json_schema name the dispatch sends (security_review_findings /
code_review_findings) and model is the requested model id -- so one
stub file can answer every lens of every model of a multi-model
dispatch with different findings. A value is one response, or a list of
responses used in order. A response with failed=true is a fail_json. A
response with sleep=<seconds> sleeps first, simulating a lens that never
finishes within the async budget (Ansible's async limit kills it).
Each call appends its key (which already embeds the model) to <file>.calls; the
lenses run in parallel, so an append is atomic (a single short write).
"""

from __future__ import annotations

import json
import os

from ansible.module_utils.basic import AnsibleModule

DOCUMENTATION = r"""
---
module: openai_chat_stub
short_description: Offline stand-in for aknochow.openai.chat
description:
  - Test double used by tests/test_multi_model_lens_dispatch.yml.
  - Returns the response for this schema+model from $OPENAI_CHAT_STUB_FILE.
author:
  - Adam Knochowski (@aknochow)
options:
  base_url:
    description: Ignored.
    type: str
  api_key:
    description: Ignored.
    type: str
  model:
    description: Selects the response together with the schema name.
    type: str
  reasoning_effort:
    description: Ignored.
    type: raw
  max_completion_tokens:
    description: Ignored.
    type: raw
  timeout:
    description: Ignored.
    type: raw
  llama_server_mode:
    description: Ignored.
    type: bool
  messages:
    description: Ignored.
    type: raw
  response_format:
    description: Its json_schema.name selects the response together with model.
    type: raw
"""


def main() -> None:
    module = AnsibleModule(
        argument_spec=dict(
            base_url=dict(type="str"),
            api_key=dict(type="str", no_log=True),
            model=dict(type="str"),
            reasoning_effort=dict(type="raw"),
            max_completion_tokens=dict(type="raw"),
            timeout=dict(type="raw"),
            llama_server_mode=dict(type="bool"),
            messages=dict(type="raw"),
            response_format=dict(type="raw"),
        ),
        supports_check_mode=False,
    )
    path = os.environ.get("OPENAI_CHAT_STUB_FILE", "")
    if not path:
        module.fail_json(msg="OPENAI_CHAT_STUB_FILE is unset; refusing a live provider call")
        return
    with open(path, encoding="utf-8") as handle:
        payload = json.load(handle)

    schema = ""
    response_format = module.params["response_format"]
    if isinstance(response_format, dict):
        schema = str((response_format.get("json_schema") or {}).get("name") or "")
    model = str(module.params["model"] or "")
    key = f"{schema}@{model}"

    calls_path = f"{path}.calls"
    earlier = 0
    if os.path.exists(calls_path):
        with open(calls_path, encoding="utf-8") as handle:
            earlier = handle.read().split().count(key)
    with open(calls_path, "a", encoding="utf-8") as handle:
        handle.write(f"{key}\n")

    if key not in payload:
        module.fail_json(msg=f"openai chat stub has no response for {key}")
        return
    response = payload[key]
    if isinstance(response, list):
        response = response[min(earlier, len(response) - 1)]
    response = dict(response)
    # Simulate a lens that never finishes inside the async budget: the
    # stub sleeps, and Ansible's async limit kills the job.
    sleep_seconds = response.pop("sleep", None)
    if isinstance(sleep_seconds, (int, float)) and sleep_seconds > 0:
        import time

        time.sleep(float(sleep_seconds))
    if response.pop("failed", False):
        module.fail_json(msg=response.pop("msg", "openai chat stub failure"), **response)
        return
    module.exit_json(changed=False, **response)


if __name__ == "__main__":
    main()
