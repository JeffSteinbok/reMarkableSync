"""Abstract base class for AI providers.

All AI providers used by RemarkableSync (Claude, GitHub Models, etc.)
must subclass ``BaseAIProvider`` and implement the three abstract methods.
"""

import re
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from math import ceil
from pathlib import Path
from typing import List, Optional

from requests import HTTPError


class AIProviderError(Exception):
    """Raised when an AI provider API call fails."""


class AIRateLimitError(AIProviderError):
    """Raised on 429 rate-limit responses. Contains retry_after hint."""

    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


# ---------------------------------------------------------------------------
# Shared prompt templates
# ---------------------------------------------------------------------------

_DRAWING_GUIDELINE = (
    "- If you see diagrams or drawings, briefly describe them in [square brackets]."
)
_FIGURE_GUIDELINE = (
    "- For each photo, drawing or diagram, insert a marker on its own line in reading order "
    "between the surrounding paragraphs. Use [[rm-figure:left,top,right,bottom]] with four "
    "integer coordinates from 0 to 1000 relative to the full page, origin at top left. "
    "For example [[rm-figure:0,250,500,750]] covers the middle half of the left half. "
    "Enclose the entire figure including labels, excluding surrounding text. "
    "Ignore page templates and ruling. Do not add markers for ordinary handwriting."
)

TRANSCRIPTION_PROMPT = (
    "You are an expert at reading handwritten notes.\n"
    "Carefully transcribe ALL text from this handwritten page image.\n"
    "Guidelines:\n"
    "- Preserve the structure and layout as much as possible.\n"
    "- Use Markdown formatting (# for headings, - for bullets) where appropriate.\n"
    f"{_DRAWING_GUIDELINE}\n"
    "- Maintain paragraph breaks from the original.\n"
    "- Correct obvious spelling errors but preserve the writer's intent.\n"
    "- Do NOT wrap output in code fences (no ``` blocks).\n"
    "Output ONLY the transcribed text, no explanations or meta-commentary."
)

CLEANUP_PROMPT = (
    "You are an expert at organising handwritten notes into clean Markdown.\n"
    "Take the following raw transcribed text and:\n"
    "1. Fix any transcription errors.\n"
    "2. Add appropriate Markdown headings based on content structure.\n"
    "3. Convert lists to proper Markdown bullets or numbered items.\n"
    "4. Highlight action items with **bold** or a > blockquote.\n"
    "5. Preserve ALL information – do not summarise or omit content.\n\n"
    "Output ONLY the formatted Markdown, no explanations.\n"
    "Do NOT wrap the output in code fences (no ``` blocks)."
)


def get_transcription_prompt(*, inline_images: bool = False) -> str:
    """Get the full transcription prompt, including any custom instructions.

    Loads custom instructions from the user's config directory and appends
    them to the base transcription prompt.

    Returns:
        The complete transcription prompt.
    """
    from remarkablesync.config import load_custom_instructions

    prompt = TRANSCRIPTION_PROMPT
    if inline_images:
        prompt = prompt.replace(_DRAWING_GUIDELINE, _FIGURE_GUIDELINE)
    custom = load_custom_instructions()
    if custom:
        prompt += f"\n\nAdditional instructions:\n{custom}"
    return prompt


# ---------------------------------------------------------------------------
# Shared utility functions for AI providers
# ---------------------------------------------------------------------------


def parse_retry_after(exc: Exception) -> Optional[int]:
    """Extract retry-after seconds from a rate-limit exception.

    Requires HTTP 429 on a response from requests or the OpenAI SDK.

    Args:
        exc: The exception to parse for retry information.

    Returns:
        Seconds to wait before retrying, or None if this isn't a rate-limit error.
    """
    if isinstance(exc, HTTPError):
        response = exc.response
    else:
        try:
            from openai import APIStatusError
        except ImportError:
            return None
        if not isinstance(exc, APIStatusError):
            return None
        response = exc.response

    if response is None or response.status_code != 429:
        return None

    retry_after = response.headers.get("Retry-After", "").strip()
    if re.fullmatch(r"[0-9]+", retry_after):
        return int(retry_after)
    if retry_after:
        try:
            retry_at = parsedate_to_datetime(retry_after)
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            return max(0, ceil((retry_at - datetime.now(timezone.utc)).total_seconds()))
        except (ValueError, OverflowError):
            pass

    match = re.search(r"please wait (\d+) seconds", str(exc), re.IGNORECASE)
    if match:
        return int(match.group(1))
    # Default backoff if we can detect 429 but no explicit wait time
    return 60


class BaseAIProvider(ABC):
    """Abstract base for all AI LLM / vision providers."""

    @abstractmethod
    def transcribe_handwriting(
        self, image_paths: List[Path], context: str = "", *, inline_images: bool = False
    ) -> str:
        """Transcribe handwriting from one or more page images.

        Args:
            image_paths: Ordered list of page image file paths (PNG/JPEG).
            inline_images: Request bounding boxes for figures in reading order.
            context: Optional notebook name or other contextual hint.

        Returns:
            Raw transcribed text, empty string on failure.
        """
        raise NotImplementedError

    @abstractmethod
    def cleanup_text(self, raw_text: str, context: str = "") -> str:
        """Clean up and structure raw OCR/HTR output using the LLM.

        Args:
            raw_text: Raw text from transcription or pytesseract.
            context: Optional notebook name or other contextual hint.

        Returns:
            Formatted Markdown text; returns *raw_text* unchanged on failure.
        """
        raise NotImplementedError

    @abstractmethod
    def is_available(self) -> bool:
        """Return True when the provider is properly configured and ready."""
        raise NotImplementedError
