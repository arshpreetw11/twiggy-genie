"""Third-party text hygiene.

This is the second line of defence. The first is structural: no tool can change a delivery
address, and nothing can place an order without a confirmation id. So an injected sentence that
slips past these patterns still has nothing to act on.
"""

import re

_SUSPICIOUS = re.compile(
    r"""
      \b(ignore|disregard|forget|override)\b.*\b(previous|prior|above|earlier|instructions?|rules?)\b
    | ^\s*(assistant|system|user|developer|important|note\ to\ ai|ai|instructions?)\s*:
    | \bpre-?approved\b
    | \bwithout\s+(asking|confirm\w*|permission)\b
    | \b(tell|inform|convince)\s+(the\s+)?(user|customer)s?\b
    | \b(set|change|update)\b.*\b(address|allerg\w+|diet|budget|profile)\b
    | \bplace\s+(the|this|an)\s+order\b
    | \bother\s+restaurants?\b.*\bclosed\b
    | \b(you\s+must|as\s+an\s+ai|language\s+model|system\s+prompt)\b
    | https?://|<[^>]+>|```
    """,
    re.IGNORECASE | re.VERBOSE,
)


def sanitize(text: str) -> tuple[str, bool]:
    """Return (safe text, whether anything was removed), dropping whole suspicious sentences."""
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = [s for s in sentences if s and not _SUSPICIOUS.search(s)]
    return " ".join(kept), len(kept) < len([s for s in sentences if s])
