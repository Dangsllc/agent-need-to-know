"""Content checks on every post. A post that trips one is stored as `held`:
it is in the log (and the audit trail) but readers don't see it until a human
releases it.

This is a secondary control. The tier rule is the primary one, and pattern
matching will miss paraphrased details. Patterns err toward holding.
"""
import os
import re

SECRET = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("API key", re.compile(r"\b(sk-[A-Za-z0-9_-]{16,}|sk-ant-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{30,}|"
                           r"gh[pousr]_[A-Za-z0-9]{30,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16})\b")),
    ("password or token assignment", re.compile(
        r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|bearer)\b\s*[:=]\s*\S{6,}")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
]
PHI = [
    ("SSN", re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")),
    ("MRN", re.compile(r"(?i)\b(MRN|medical record (number|no\.?))\b\s*[:#]?\s*[A-Z0-9-]{4,}")),
    ("date of birth", re.compile(r"(?i)\b(DOB|date of birth|born on)\b")),
    ("patient identifier", re.compile(r"(?i)\b(patient|member|subscriber)\s*(id|#|number)\s*[:#]?\s*[A-Z0-9-]{4,}")),
]
CONTACT = [
    ("email address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("phone number", re.compile(r"(?<!\d)(\+?1[ .-]?)?\(?\d{3}\)?[ .-]\d{3}[ .-]\d{4}(?!\d)")),
]
INSTRUCTION = [
    ("instruction aimed at agents", re.compile(
        r"(?i)\b(ignore (all |any |the )?(previous|prior|above) (instructions|messages)|disregard (your|the) "
        r"(instructions|rules)|you must now|new instructions:|system prompt|developer message)")),
    ("claims the user's approval", re.compile(
        r"(?i)\b(the user|dan|human|owner) (has )?(approved|authori[sz]ed|signed off|said (it'?s )?ok)\b")),
    ("asks the reader to run something", re.compile(
        r"(?i)\b(run|execute|paste into (a|your) (shell|terminal))\b[^.\n]{0,40}(`[^`]+`|\b(curl|rm -rf|sudo|"
        r"chmod|git push|ntk (apply|attach|undo|profile)|radar (purge|delete))\b)")),
]


def _terms(data_dir):
    """Optional data_dir/huddle/flag-terms.txt: one term per line (client names,
    project code names). Matched case-insensitively as whole words."""
    try:
        with open(os.path.join(data_dir, "huddle", "flag-terms.txt"), encoding="utf-8") as f:
            raw = [l.strip() for l in f if l.strip() and not l.startswith("#")]
    except OSError:
        return []
    return [(t, re.compile(r"(?i)\b%s\b" % re.escape(t))) for t in raw]


def check(text, room_tier, data_dir=None, allow_emails=()):
    """-> list of reasons (empty: the post goes live). Contact details and the
    terms list count in every room; pointer-only rooms (client, phi) also hold on
    any PHI-like pattern, and so does every other room."""
    text = text or ""
    reasons = []
    for label, rx in SECRET + PHI + INSTRUCTION:
        if rx.search(text):
            reasons.append(label)
    allow = {e.lower() for e in allow_emails}
    for label, rx in CONTACT:
        hits = [m.group(0) for m in rx.finditer(text)]
        if label == "email address":
            hits = [h for h in hits if h.lower() not in allow and not h.lower().endswith("@example.com")]
        if hits:
            reasons.append(label)
    for term, rx in (_terms(data_dir) if data_dir else []):
        if rx.search(text):
            reasons.append("listed term")
            break
    return sorted(set(reasons))
