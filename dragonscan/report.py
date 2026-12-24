import dataclasses
import json
import re
from html import escape
from typing import Any

from .checks import AREAS, Check

Report = dict[str, Any]  # what `scan` returns

NOTE = ("This is a point-in-time readiness check, not a security assessment. "
        "Weights and thresholds are provisional.")
RISKS = "Other risks (not part of the score)"
OVERALL = "Overall is the weighted average of the areas below."
SITE = "https://dragonscan.ai"
INSTALL = "https://dragonscan.ai/#install"
START = "Where to start"
CONTACT = "Want professionals to take a look? Mystic Coders can help you decide what matters and fix it:"


UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u2028-\u202e\u2066-\u2069]")


def clean(text: object) -> str:
    """Neutralize control and text-direction characters, so a scanned repo can't take over the terminal."""
    return UNSAFE.sub("?", str(text))


def e(text: object) -> str:
    """Text that's safe inside HTML, without control characters."""
    return escape(clean(text))


def install_hint(s: Report) -> str:
    """How to get tools whose checks were skipped because they're missing, or "" if none were."""
    missing = any(x.status == "skipped" and "isn't installed" in x.evidence for x in s["risks"])
    return f"To include missing tools, see {INSTALL}" if missing else ""


def receipt(s: Report) -> str:
    """What the scan really read, and what the user withheld."""
    line = f"Read {s['read']['files']:,} files and {s['read']['commits']:,} commit messages."
    if n := s["read"]["skipped"]:
        line += f" {n:,} {'file' if n == 1 else 'files'} couldn't be read, or {'was' if n == 1 else 'were'} over 1 MB."
    line += f" Ran `{clean(s['ran'])}`." if s["ran"] else " Ran nothing from the repo."
    line += f" Asked GitHub about {s['github']} through gh." if s["github"] else " Dragonscan itself sent nothing." if s["ran"] else " Sent nothing."
    if s["tools"]:
        line += f" Also ran {' and '.join(s['tools'])}, which you allowed."
    if "osv-scanner" in s["tools"]:
        line += " It downloads public vulnerability data, and sent no code or package names."
    if s["not_allowed"]:
        line += f" Partial scan, not allowed to read: {', '.join(s['not_allowed'])}."
    return line


def mark(c: Check) -> str:
    return "n/a" if c.ratio is None else "pass" if c.ratio >= .8 else "part" if c.ratio >= .3 else "fail"


def gap_count(s: Report) -> int:
    """How many separate problems fell short. Checks that fail for one shared reason count once."""
    return len({c.root or c.name for c in s["checks"] if mark(c) in ("part", "fail")})


def gaps(s: Report) -> str:
    n = gap_count(s)
    risks = sum(x.status == "found" for x in s["risks"])
    parts = [f"{k} {word if k == 1 else word + 's'}" for k, word in ((n, "gap"), (risks, "risk")) if k]
    return f"This scan found {' and '.join(parts)}." if parts else ""


def as_json(s: Report) -> str:
    d = dict(s, note=NOTE, contact=SITE, gaps=gap_count(s))
    d["checks"] = [{k: v for k, v in dataclasses.asdict(c).items() if k != "root"} | {"status": mark(c)} for c in s["checks"]]
    d["risks"] = [dataclasses.asdict(x) for x in s["risks"]]
    return json.dumps(d, indent=2, ensure_ascii=True)


def as_text(s: Report) -> str:
    out = [f"\nDragonscan: {clean(s['repo'])}", f"Overall {s['score']}/100  {s['level']}", OVERALL]
    if s["cap"]:
        out.append(s["cap"])
    for key, a in s["areas"].items():
        out.append(f"\n{a['title']}  {'n/a' if a['score'] is None else a['score']} (weight {a['weight']})")
        for c in s["checks"]:
            if c.area == key:
                out.append(f"  [{mark(c):4}] {c.name}: {clean(c.evidence)}")
                out += [f"           - {clean(x)}" for x in c.details if mark(c) != "pass"]
    if s["risks"]:
        out.append(f"\n{RISKS}")
        for x in s["risks"]:
            out.append(f"  [{x.status:7}] {x.name}: {clean(x.evidence)}")
            out += [f"              - {clean(d)}" for d in x.details]
        out += [f"  {x}" for x in [install_hint(s)] if x]
    out.append("\nAsk the team (a scan can't see these)")
    out += [f"  - {q}" for q in s["not_visible"]]
    end = [x for x in [gaps(s)] if x]
    if s["suggestions"]:
        end += ["", START, *(f"  {i}. {x['suggestion']}" for i, x in enumerate(s["suggestions"], 1)), ""]
    return "\n".join([*out, "", receipt(s), NOTE, "", *end, CONTACT, SITE, ""])


CSS = """
:root{--bg:#f7f8f6;--fg:#1c2321;--dim:#5b6663;--line:#d5dbd8;--pass:#17694c;--part:#8a5a00;--fail:#b3271e;--bar:#285e61}
@media(prefers-color-scheme:dark){:root{--bg:#141918;--fg:#e6ebe9;--dim:#9caaa6;--line:#323b39;--pass:#6fcfa6;--part:#e2b25a;--fail:#f28b82;--bar:#6db3b5}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.55 system-ui,sans-serif}
main{max-width:860px;margin:auto;padding:48px 20px 72px}h1{font-size:1.1rem;margin:0;overflow-wrap:anywhere}
h2{font-size:1.25rem;margin:44px 0 12px}.score{font-size:5rem;line-height:1.1;font-weight:700;font-variant-numeric:tabular-nums}
.score small{font-size:1.4rem;color:var(--dim);font-weight:400}.level{font-size:1.25rem;margin:0}.dim{color:var(--dim)}
.area{display:grid;grid-template-columns:minmax(0,15rem) 1fr 3rem;gap:14px;align-items:center;padding:7px 0}
.track{height:10px;background:var(--line)}.fill{height:100%;background:var(--bar)}.num{text-align:right;font-variant-numeric:tabular-nums}
li{margin:8px 0}h3{font-size:1rem;margin:28px 0 4px}.check{display:grid;grid-template-columns:5rem 1fr;gap:12px;padding:11px 0;
border-top:1px solid var(--line)}
.check>div{min-width:0;overflow-wrap:anywhere}.tag{font-weight:600}.pass{color:var(--pass)}.part{color:var(--part)}.fail{color:var(--fail)}
a{color:var(--bar)}.contact{border:1px solid var(--bar);padding:16px 18px;margin:32px 0}
code{font:.85rem/1.5 ui-monospace,monospace}ul.files{list-style:none;padding:0;margin:4px 0 0}ul.files li{margin:2px 0}
@media(max-width:560px){.area{grid-template-columns:1fr 3rem}.track{grid-row:2;grid-column:1/-1}}
"""
WORD = {"pass": "Pass", "part": "Partial", "fail": "Fail", "n/a": "N/A"}


def as_html(s: Report) -> str:
    bars = "".join(
        f'<div class="area"><span>{e(a["title"])}</span><div class="track"><div class="fill" style="width:{a["score"] or 0}%"></div></div>'
        f'<span class="num">{"n/a" if a["score"] is None else a["score"]}</span></div>' for a in s["areas"].values())
    detail = ""
    for key in AREAS:
        detail += f"<h3>{e(AREAS[key][0])}</h3>"
        for c in (c for c in s["checks"] if c.area == key):
            files = "".join(f"<li><code>{e(x)}</code></li>" for x in c.details if mark(c) != "pass")
            tag = f'<span class="tag {mark(c).replace("/", "")}">{WORD[mark(c)]}</span>'
            detail += (f'<div class="check">{tag}<div><strong>{e(c.name)}</strong><br>'
                       f'<span class="dim">{e(c.evidence)}</span>{f"<ul class=files>{files}</ul>" if files else ""}</div></div>')
    cap = "<p>" + e(s["cap"]) + "</p>" if s["cap"] else ""
    contact = f'<p class="contact"><strong>{e(gaps(s))}</strong> {e(CONTACT)} <a href="{SITE}">dragonscan.ai</a></p>'
    start = "".join(f"<li>{e(x['suggestion'])}</li>" for x in s["suggestions"])
    start = f"<h2>{START}</h2><ol>{start}</ol>" if start else ""
    risks = ""
    for x in s["risks"]:
        files = "".join(f"<li><code>{e(clean(d))}</code></li>" for d in x.details)
        tone = {"found": "fail", "clear": "pass"}.get(x.status, "na")
        risks += (f'<div class="check"><span class="tag {tone}">{e(x.status.title())}</span><div><strong>{e(x.name)}</strong><br>'
                  f'<span class="dim">{e(x.evidence)}</span>{f"<ul class=files>{files}</ul>" if files else ""}</div></div>')
    hint = f'<p class="dim">To include missing tools, see <a href="{INSTALL}">{INSTALL}</a></p>' if install_hint(s) else ""
    risks = f"<h2>{e(RISKS)}</h2>{risks}{hint}" if risks else ""
    asks = "".join(f"<li>{e(q)}</li>" for q in s["not_visible"])
    return (f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Dragonscan: {e(s["repo"])}</title><style>{CSS}</style></head><body><main><h1>Dragonscan: {e(s["repo"])}</h1>'
            f'<div class="score">{s["score"]}<small>/100 overall</small></div><p class="level">{e(s["level"])}</p>'
            f'{cap}<h2>Score by area</h2><p class="dim">{e(OVERALL)}</p>{bars}{start}{contact}{risks}'
            f'<h2>Every check</h2>{detail}<h2>Ask the team</h2>'
            f'<p class="dim">A scan of the files can’t answer these.</p><ul>{asks}</ul>{contact}'
            f'<p class="dim">{e(receipt(s))}</p><p class="dim">{e(NOTE)}</p></main></body></html>')
