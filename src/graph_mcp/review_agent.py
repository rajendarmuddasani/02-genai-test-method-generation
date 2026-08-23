"""LLM-based ReviewAgent: checks generated Java against a fixed checklist.

Agent 2 in the multi-agent pipeline.  Requires OPENAI_API_KEY.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any

from .workflow import WorkflowRejection

_REVIEW_SYSTEM = """\
You are a Java test-method code reviewer for a semiconductor test framework.

Review the supplied Java source against this checklist.
Return ONLY a valid JSON object — no explanation, no markdown:

{
  "approved": true | false,
  "checklist": {
    "extends_base_class":     true | false,
    "has_javadoc":            true | false,
    "uses_config_loader":     true | false,
    "defines_test_sequences": true | false,
    "no_hardcoded_strings":   true | false,
    "correct_package":        true | false
  },
  "issues": ["<specific issue text>", ...],
  "reviewer_notes": "<one sentence overall summary>"
}

approved must be true only when ALL checklist items are true and issues is empty.\
"""


@dataclass
class ReviewResult:
    """Structured output from the LLM ReviewAgent."""

    approved: bool
    checklist: dict[str, bool]
    issues: list[str]
    reviewer_notes: str
    agent: str = "llm_review_agent_v1"


class ReviewAgent:
    """Agent 2: audits generated Java with an LLM checklist before final delivery.

    Requires OPENAI_API_KEY in the environment or .env file.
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

    def review(self, source: str, class_name: str, package_name: str) -> ReviewResult:
        """Run a checklist review on the generated Java source."""
        prompt = (
            f"Class: {class_name}\nPackage: {package_name}\n\n"
            f"Source:\n```java\n{source[:4000]}\n```"
        )
        try:
            response = self._client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": _REVIEW_SYSTEM},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=512,
                temperature=0.0,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            raise WorkflowRejection(
                "review_api_error",
                f"ReviewAgent API call failed: {type(exc).__name__}: {exc}",
            ) from exc

        raw = (response.choices[0].message.content or "").strip()
        try:
            data: dict[str, Any] = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise WorkflowRejection(
                "review_parse_error",
                f"ReviewAgent returned non-JSON: {raw[:120]}",
            ) from exc

        return ReviewResult(
            approved=bool(data.get("approved", False)),
            checklist=data.get("checklist", {}),
            issues=list(data.get("issues", [])),
            reviewer_notes=str(data.get("reviewer_notes", "")),
        )
