"""LLM access: headless `claude -p` first, Anthropic SDK as a fallback."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from typing import Any

from .config import ReviewConfig


class LLMError(Exception):
    """The model could not be reached or its answer could not be used."""


def call_claude_cli(prompt: str, cfg: ReviewConfig) -> str:
    """Run `claude -p --output-format json` with no tools.

    It runs in a new empty folder that only this user can open (removed afterwards), so no project
    files left by someone else are loaded.

    Args:
        prompt: The prompt, sent on stdin.
        cfg: Reviewer config (`claude_bin`, `model`, `llm_timeout`).

    Returns:
        The result text.

    Raises:
        LLMError: If the command fails, times out, or its output has no result text.
    """
    cwd = tempfile.mkdtemp(prefix="telltale-reviewer-")  # mode 0700
    cmd = [
        cfg.claude_bin,
        "-p",
        "--output-format",
        "json",
        "--model",
        cfg.model,
        "--tools",
        "",
        "--no-session-persistence",
        "--disable-slash-commands",
    ]
    try:
        proc = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, timeout=cfg.llm_timeout, cwd=cwd
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LLMError(f"claude CLI failed: {e}") from e
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
    if proc.returncode != 0:
        raise LLMError(f"claude CLI exit {proc.returncode}: {proc.stderr.strip()[:300]}")
    try:
        data = json.loads(proc.stdout)
    except ValueError as e:
        raise LLMError(f"claude CLI gave non-JSON output: {proc.stdout[:200]!r}") from e
    if isinstance(data, dict):
        if data.get("is_error"):
            raise LLMError(f"claude CLI reported an error: {str(data.get('result'))[:300]}")
        if isinstance(data.get("result"), str):
            return data["result"]
    raise LLMError("claude CLI output has no 'result' text")


def call_sdk(prompt: str, cfg: ReviewConfig) -> str:
    """Send the prompt through the Anthropic SDK (model `cfg.api_model`) and return the text.

    Raises:
        LLMError: If the SDK is not installed.
    """
    try:
        import anthropic  # type: ignore
    except ImportError as e:
        raise LLMError("anthropic SDK not installed (uv pip install anthropic)") from e
    client = anthropic.Anthropic()
    msg = client.messages.create(
        model=cfg.api_model, max_tokens=8000, messages=[{"role": "user", "content": prompt}]
    )
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")


def call_llm(prompt: str, cfg: ReviewConfig) -> str:
    """Ask the model: the CLI first; if it fails and ANTHROPIC_API_KEY is set, the SDK."""
    try:
        return call_claude_cli(prompt, cfg)
    except LLMError as first:
        if os.environ.get("ANTHROPIC_API_KEY"):
            return call_sdk(prompt, cfg)
        raise first


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.M)


def extract_json(text: str) -> Any:
    """Parse JSON from model text, tolerating code fences and surrounding prose.

    Raises:
        ValueError: If no JSON is found.
    """
    t = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(t)
    except ValueError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i != -1 and j > i:
            try:
                return json.loads(t[i : j + 1])
            except ValueError:
                continue
    raise ValueError("no JSON found in model output")
