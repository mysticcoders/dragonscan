"""The AI governance area: policy, human review, attribution and shared agent settings."""
import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from .repo import CONTRIBUTOR_FILES, POLICY_FILES, Repo
from .rubric import Check

AI = r"(AI[- ](generated|assisted|written|authored)|\bAI (tools?|agents?|assistants?|contributions?|usage|use)\b|coding agents?|\bLLMs?\b|generative AI)"

REVIEW_RULE = re.compile(
    r"(?P<ban>\b(never|don't|do not|must not) (merge|push|commit|deploy)\b[^.\n]{0,60}"
    r"\b(without|unless|until)\b[^.\n]{0,40}\b(review|approv|ask|permission))|"
    r"\b(human|maintainer|person|engineer|teammate)s?\b[^.\n]{0,40}\b(must|should|has to|needs? to|will)?\s*\b(reviews?|approves?|approval)\b|"
    r"\b(review(ed)?|approv(ed|al)) (by|from) (a |an |another |the )?(human|maintainer|person|engineer|teammate|owner)", re.I)
NOT = r"(\b(not|never|no|cannot)\b|n['’]t\b)"


def review_rule(text: str) -> re.Match[str] | None:
    """The first sentence that requires a person's review, skipping ones that waive it."""
    for m in REVIEW_RULE.finditer(text):
        before = re.split(r"[.\n]", text[max(0, m.start() - 120):m.start()])[-1]
        after = text[m.end():m.end() + 40]
        if m["ban"]:
            return m
        if re.search(NOT, m[0], re.I) or re.search(r"\bno\s+(\w+\s+)?$", before, re.I):
            continue
        if re.match(rf"\s*(is|are|was)?\s*{NOT}[^.\n]*\b(required|needed|necessary)|\s+(is|are) optional", after, re.I):
            continue
        if re.search(r"\bwithout\s+(\w+\s+)?$", before, re.I) and not re.search(NOT, before, re.I):
            continue
        return m
    return None


RECENT = 100  # commits, because a practice that stopped shouldn't keep earning credit
AI_NAMES = r"(claude|copilot|cursor|codex|gemini|devin|amp|aider|openai|anthropic)"
AI_MARK = re.compile(rf"^Claude-Session:|^(Co-authored-by|Assisted-by|Generated-by):.*\b{AI_NAMES}\b|"
                     r"Generated with \[?(Claude|Codex|Cursor|Gemini)", re.I | re.M)
MARKS = r"\b(co-authored-by|assisted-by|generated-by|generated with)\b"
# Product names count only as names, because "cursor" and "amp" are ordinary words.
AI_WORD = r"\b(?:AI|LLMs?|[Cc]oding agents?|Claude|Copilot|Codex|Cursor|Gemini|Devin|Aider)\b"
# "Attribution" or "disclose" has to be close to the AI it's about. An app can have both words in one long sentence.
AI_CREDIT = re.compile(rf"{AI_WORD}[^.]{{0,40}}\b(?:[Aa]ttribut|[Dd]isclos)\w*|\b(?:[Aa]ttribut|[Dd]isclos)\w*[^.]{{0,40}}{AI_WORD}")
AI_USED = r"\b(what|which|whether|if|any)\b[^.\n]{0,25}\b(AI|LLMs?)\b[^.\n]{0,30}\b(use[ds]?|using|tools?|assist\w*|help\w*|wrote|written|generated)\b"


def paragraphs(text: str) -> list[str]:
    """Wrapped lines joined back together, with each list item on its own. A line scan, so hostile text can't slow it down."""
    out: list[list[str]] = []
    fresh = True
    for line in text.splitlines():
        words = line.strip()
        if words and not fresh and not re.match(r"[-*#>|]|\d{1,3}\.", words):
            out[-1].append(words)
        elif words:
            out.append([words])
        fresh = not words
    return [" ".join(x) for x in out]


def attribution_rule(text: str) -> tuple[float, str]:
    """Whether the project says how AI work gets recorded, on commits or in pull requests. A rule that only bans it gets half."""
    banned = ""
    for line in paragraphs(text):
        for sentence in re.split(r"(?<=[.!?])\s+", line):
            found = re.search(AI_USED, sentence, re.I) or re.search(MARKS, sentence, re.I) or AI_CREDIT.search(sentence)
            if not found:
                continue
            start = max(0, found.start() - 40)
            quote = f"“{sentence[start:start + 110].strip(' -*#>|')}”"
            if not re.search(r"\b(don't|do not|never|no|must not|without|avoid|omit|remove)\b|don’t", sentence, re.I):
                return 1.0, quote
            banned = banned or quote
    return (.5, f"The only rule is against it: {banned}") if banned else (0.0, "No rule on how AI work is recorded")


def governance(r: Repo) -> Iterator[Check]:
    A = "governance"
    named = [f for f in r.match(POLICY_FILES) if "GOVERNANCE" not in PurePosixPath(f).name.upper()]
    mentions = [f for f in r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}") if f not in named and re.search(AI, r.text(f))]
    found = named + mentions
    yield Check(A, "AI-use policy", 4, 1.0 if found else 0.0,
                f"Found {named[0]}" if named else f"AI use is mentioned in {mentions[0]}" if mentions else "No AI policy in contributor docs")
    text = "\n".join(r.text(f) for f in dict.fromkeys(r.agent_files + found + r.match(f"{POLICY_FILES}|{CONTRIBUTOR_FILES}")))
    rule = review_rule(text)
    yield Check(A, "Human review rule", 2, float(bool(rule)), f"“{rule[0].strip()[:110]}”" if rule else "No rule on who reviews or approves agent changes")
    ratio, evidence = attribution_rule(text)
    yield Check(A, "AI attribution rule", 1, ratio, evidence)
    recent = r.messages[:RECENT]
    tagged = sum(bool(AI_MARK.search(m)) for m in recent)
    yield Check(A, "AI attribution in recent commits", 1, min(1.0, tagged / len(recent) / .05) if recent else None,
                f"{tagged} of the last {len(recent)} commits are marked as written with AI. Unmarked ones may be too" if recent
                else "The git history couldn't be read" if r.history_failed else "No commits to check")
    perms = r.match(r"^\.claude/settings\.json$|^\.codex/config\.toml$|"
                    r"^\.cursor/(permissions|cli)\.json$|^opencode\.jsonc?$|^\.gemini/settings\.json$")
    yield Check(A, "Shared agent settings", 2, float(bool(perms)), f"Found {perms[0]}" if perms else "No committed agent permissions or settings")
