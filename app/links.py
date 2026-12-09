"""Links that open an AI assistant with the transcript, and nothing else, as the first message."""

from urllib.parse import quote

CHATGPT_URL = "https://chatgpt.com/"
CLAUDE_URL = "https://claude.ai/new"
GEMINI_URL = "https://gemini.google.com/app"


def ai_links(text: str, max_encoded_chars: int) -> dict[str, str]:
    """Prefilled links when the encoded text fits in a URL, plain home pages otherwise.

    Gemini has no documented way to prefill a prompt from a link, so it always gets its home page.
    """
    encoded = quote(text.strip(), safe="")
    fits = 0 < len(encoded) <= max_encoded_chars
    return {
        "chatgpt": f"{CHATGPT_URL}?q={encoded}" if fits else CHATGPT_URL,
        "claude": f"{CLAUDE_URL}?q={encoded}" if fits else CLAUDE_URL,
        "gemini": GEMINI_URL,
    }
