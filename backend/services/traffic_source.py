"""Extract transport sections without inferring operational status."""
import re

_HEADING = re.compile(
    r"(?m)^[ \t]*(?:[一二三四五六七八九十]+[、.]|\d+[.、])\s*"
    r"(?P<mode>海運|船舶|空運|航空|陸運|客運|鐵路|公路)"
    r"(?:行駛概況|交通情形|情形)?[ \t]*[：:]?[ \t]*"
)
_TOP_LEVEL = re.compile(r"(?m)^[ \t]*[一二三四五六七八九十]+、")


def transport_sections(text):
    """Return exact source substrings, excluding unrelated following top-level sections."""
    text = text or ""
    headings = list(_HEADING.finditer(text))
    result = []
    for i, heading in enumerate(headings):
        end = headings[i + 1].start() if i + 1 < len(headings) else len(text)
        # Numeric subheadings belong to 陸海空交通; the next Chinese heading ends it.
        if re.match(r"\s*\d", heading.group()):
            following = _TOP_LEVEL.search(text, heading.end())
            if following:
                end = min(end, following.start())
        result.append((heading.group("mode"), text[heading.end():end].strip()))
    return result
