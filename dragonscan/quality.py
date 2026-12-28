"""The code quality area: file size, nesting, duplication and hotspots."""
import hashlib
import re
from collections import defaultdict
from collections.abc import Iterator
from itertools import pairwise

from .repo import Repo
from .rubric import Check, grade, pct


def nested_share(text: str, limit: int = 7) -> tuple[int, int]:
    lines = [(len(x := line.expandtabs(4)) - len(x.lstrip()), line) for line in text.splitlines() if line.strip()]
    steps = [b - a for (a, _), (b, _) in pairwise(lines) if b - a in (2, 4)]
    if not steps:
        return 0, len(lines)
    unit = max(set(steps), key=steps.count)
    return sum(1 for i, _ in lines if i // unit >= limit), len(lines)


def duplication(r: Repo, files: list[str], window: int = 8) -> tuple[float, list[tuple[str, str]]]:
    """Share of substantial lines that sit in a repeated `window`-line block."""
    seen: dict[bytes, tuple[str, int]] = {}
    dup: dict[str, set[int]] = defaultdict(set)
    where: dict[tuple[str, str], int] = defaultdict(int)
    total = 0
    for f in files:
        lines = [x for x in (re.sub(r"\s+", " ", y).strip() for y in r.text(f).splitlines())
                 if len(x) > 3 and not re.match(r"(import|using|package|from)\b|//|/?\*|#", x)]
        total += len(lines)
        for i in range(len(lines) - window + 1):
            h = hashlib.blake2b("\n".join(lines[i:i + window]).encode(), digest_size=12).digest()
            if h in seen:
                g, j = seen[h]
                if g == f and i - j < window:
                    continue
                dup[f].update(range(i, i + window))
                dup[g].update(range(j, j + window))
                where[(f, g) if f <= g else (g, f)] += 1
            else:
                seen[h] = (f, i)
    n = sum(len(x) for x in dup.values())
    return (n / total if total else 0), sorted(where, key=where.__getitem__, reverse=True)


def quality(r: Repo) -> Iterator[Check]:
    A, src = "quality", r.source
    if not src:
        yield Check(A, "Source code", 25, None, "No recognized source files")
        return
    size = {f: r.loc(f) for f in src}
    total = sum(size.values()) or 1
    big = sorted((f for f in src if size[f] > 500), key=size.__getitem__, reverse=True)
    share = sum(size[f] for f in big) / total
    yield Check(A, "File size", 8, grade(share, .05, .5),
                f"{len(big)} files over 500 lines hold {pct(share)} of the source",
                details=[f"{f} ({size[f]:,} lines)" for f in big[:5]])

    n = d = 0
    for f in src:
        a, b = nested_share(r.text(f))
        n, d = n + a, d + b
    yield Check(A, "Nesting depth", 5, grade(n / (d or 1), .02, .15), f"{pct(n / (d or 1))} of lines are nested 7+ levels deep")

    share, pairs = duplication(r, src)
    yield Check(A, "Duplication", 6, grade(share, .03, .2), f"{pct(share)} of lines sit in repeated 8-line blocks",
                details=[a if a == b else f"{a} ↔ {b}" for a, b in pairs[:5]])

    if len(r.messages) < 30:
        yield Check(A, "Hotspots", 6, None, f"Only {len(r.messages)} commits available, too few to judge")
        return
    churn = {f: r.churn[f] for f in src if r.churn[f] and f not in r.unread}
    top = sorted(churn, key=churn.__getitem__, reverse=True)[:20]
    hot = [f for f in top if size[f] > 500]
    yield Check(A, "Hotspots", 6, 1 - len(hot) / len(top) if top else None,
                f"{len(hot)} of the {len(top)} most-changed files are over 500 lines" if top else "No change history for the source files",
                details=[f"{f} ({churn[f]} changes, {size[f]:,} lines)" for f in hot[:5]])
