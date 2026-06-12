"""LLM result parsing — a malformed model reply must surface a diagnosable
error WITHOUT echoing the response. The content-date extractor feeds raw_text
to the model, so a reply can quote the submitted document verbatim; LLMError
surfaces to stderr (cli), so it must never carry that text.
"""

from __future__ import annotations

import pytest

from twashta.llm import LLMError, LLMResult


def test_fenced_json_is_parsed():
    r = LLMResult(text='```json\n{"date": "2026-02-01"}\n```',
                  provider="claude_cli", model="m")
    assert r.json() == {"date": "2026-02-01"}


def test_invalid_json_error_never_leaks_response_body():
    # The reply is not valid JSON and quotes the submitted document text. The
    # error must report only the decode position + length, never the body.
    leak = "CONFIDENTIAL: the board approved the acquisition on 2026-02-01"
    r = LLMResult(text=f"Sure! {leak}", provider="claude_cli", model="m")
    with pytest.raises(LLMError) as exc:
        r.json()
    msg = str(exc.value)
    assert "CONFIDENTIAL" not in msg and "board" not in msg
    assert "did not return valid JSON" in msg
