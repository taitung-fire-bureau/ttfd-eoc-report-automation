"""Auditable report coverage; inclusion is not a claim of semantic correctness."""
import hashlib
import re

SCORING_VERSION = "full-report-v1"
# UTF-8 bytes upper-bound token count for the supported byte-based tokenizer.
# Leave space for system instructions and the short score response in 64K context.
MAX_PROMPT_BYTES = 60000


def coverage_manifest(body):
    starts = [m.start() for m in re.finditer(r"(?m)^## (?!#)", body)]
    boundaries = sorted(set([0, *starts, len(body)]))
    sections = []
    for start, end in zip(boundaries, boundaries[1:]):
        text = body[start:end]
        sections.append({"title": text.splitlines()[0].lstrip("# ") if text else "前言",
                         "start": start, "end": end, "characters": end - start,
                         "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()})
    return {"version": SCORING_VERSION, "body_sha256": hashlib.sha256(body.encode("utf-8")).hexdigest(),
            "body_characters": len(body), "sections": sections,
            "scope": "完整正文的整體評分；尚非逐章獨立分數。證據使用既有評分摘要，數值來源另行檢核。"}
