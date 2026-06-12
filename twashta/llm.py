"""LLM access — presence-based provider rule.

claude_cli (subscription) for interactive and manual-batch work; anthropic_api
for unattended runs. Same prompts, different transport. The system prompt goes
through --system-prompt, never stdin concatenation: extraction depends on
strict JSON and a real system prompt is what makes that reliable.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from dataclasses import dataclass


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class LLMResult:
    text: str
    provider: str
    model: str

    def json(self) -> object:
        """Parse the response as JSON, tolerating a fenced code block."""
        text = self.text.strip()
        fence = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.DOTALL)
        if fence:
            text = fence.group(1)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            # NEVER echo the response — a misbehaving model can quote the
            # submitted document text, and LLMError surfaces to stderr. The
            # decode position/message is enough to diagnose malformed JSON.
            raise LLMError(
                f"model did not return valid JSON ({len(self.text)} chars): {e}"
            ) from e


def call(
    system_prompt: str,
    user_message: str,
    *,
    model: str,
    provider: str = "claude_cli",
    timeout: int = 300,
) -> LLMResult:
    if provider == "claude_cli":
        return _call_cli(system_prompt, user_message, model=model, timeout=timeout)
    if provider == "anthropic_api":
        return _call_api(system_prompt, user_message, model=model)
    raise LLMError(f"unknown LLM provider {provider!r}")


def _call_cli(system_prompt: str, user_message: str, *, model: str, timeout: int) -> LLMResult:
    cmd = [
        "claude",
        "--model", model,
        "--print",
        "--system-prompt", system_prompt,
    ]
    try:
        result = subprocess.run(
            cmd,
            input=user_message,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError:
        raise LLMError(
            "`claude` CLI not found on PATH — install Claude Code, or set "
            "LLM_PROVIDER_*=anthropic_api with an ANTHROPIC_API_KEY"
        ) from None
    except subprocess.TimeoutExpired:
        raise LLMError(f"claude CLI timed out after {timeout}s") from None
    if result.returncode != 0:
        raise LLMError(f"claude CLI exited {result.returncode}: {result.stderr.strip()[:2000]}")
    return LLMResult(text=result.stdout.strip(), provider="claude_cli", model=model)


def _call_api(system_prompt: str, user_message: str, *, model: str) -> LLMResult:
    try:
        import anthropic
    except ImportError:
        raise LLMError("anthropic_api provider needs `pip install twashta[api]`") from None
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise LLMError("ANTHROPIC_API_KEY is not set")
    client = anthropic.Anthropic()
    msg = client.messages.create(
        model=model,
        max_tokens=8192,
        system=system_prompt,
        messages=[{"role": "user", "content": user_message}],
    )
    text = "".join(block.text for block in msg.content if block.type == "text")
    return LLMResult(text=text.strip(), provider="anthropic_api", model=model)
