"""LLM-based intent parser: normalises free-form NL to the bounded grammar.

Agent 1 in the multi-agent pipeline.  Requires OPENAI_API_KEY.
"""
from __future__ import annotations

import json
import os
from typing import Any

from .workflow import GenerationIntent, WorkflowRejection

_SYSTEM_PROMPT = """\
You are an intent extraction assistant for a Java test-generation system.

Given a free-form request, extract exactly these five fields and return ONLY
a valid JSON object — no explanation, no markdown, no extra keys:

{
  "class_name":    "<PascalCase Java class, 1-64 chars>",
  "package_name":  "<dot.separated.lowercase, 2-6 segments>",
  "module_name":   "<single lowercase identifier>",
  "config_path":   "<relative/path.toml>",
  "version":       "<vX.Y.Z>"
}

Rules:
- class_name: starts with uppercase letter, letters and digits only
- package_name: all lowercase, 2-6 dot-separated segments
- module_name: single lowercase word, letters/digits/underscores only
- config_path: relative path ending in .toml, no absolute paths, no ..
- version: exactly v<major>.<minor>.<patch>
If any field cannot be reliably extracted, set its value to null.\
"""


class LLMIntentParser:
    """Agent 1: uses OpenAI to extract a GenerationIntent from free-form text.

    Requires OPENAI_API_KEY in the environment or .env file.
    Raises WorkflowRejection (not an exception) on any failure so the
    caller gets a typed, safe error response rather than an unhandled crash.
    """

    def __init__(self, model: str = "gpt-4o-mini") -> None:
        self.model = model
        self._client = self._build_client()

    @staticmethod
    def _build_client() -> Any:
        try:
            from openai import OpenAI  # noqa: PLC0415
        except ImportError as exc:
            raise WorkflowRejection(
                "llm_unavailable",
                "openai package is not installed; run: pip install 'openai>=1.0.0'",
            ) from exc
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise WorkflowRejection(
                "llm_no_api_key",
                "OPENAI_API_KEY is not set; add it to your .env file",
            )
        return OpenAI(api_key=api_key)

    def parse(self, request: str) -> GenerationIntent:
        """Normalise free-form NL to a validated GenerationIntent via LLM."""
        if not isinstance(request, str) or not (10 <= len(request) <= 1000):
            raise WorkflowRejection(
                "invalid_intent_length", "Intent must be 10-1000 characters"
            )
        if "\x00" in request:
            raise WorkflowRejection(
                "invalid_intent_control_character",
                "Intent must not contain null bytes",
            )
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": request},
                ],
                max_tokens=256,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            raise WorkflowRejection(
                "llm_api_error",
                f"OpenAI API call failed: {type(exc).__name__}: {exc}",
            ) from exc

        raw = (response.choices[0].message.content or "").strip()
        try:
            fields: dict[str, Any] = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise WorkflowRejection(
                "llm_parse_error",
                f"LLM returned non-JSON: {raw[:120]}",
            ) from exc

        null_fields = sorted(k for k, v in fields.items() if v is None)
        if null_fields:
            raise WorkflowRejection(
                "llm_extraction_incomplete",
                f"LLM could not extract: {', '.join(null_fields)}",
            )
        return GenerationIntent.from_mapping(fields)
