"""Check the code references, links and code boxes in README.md, the manual.

Every reference of the form [`file.py:N`](path/file.py#LN) must name the
same line in its text and its anchor, and that line must exist and not be
blank. Use --list to print each reference with the code line it points at,
for reviewing that it is the statement the manual describes.

Every link to a section (#anchor) must match a heading or an <a id>, and
every link to a file in the repository must name a file that exists.

A code box is a python fence that follows a marker naming the source lines it
quotes:

    <!-- code: flow_controller/domain/rql.py:104,109-112 -->

Several files are separated by "; ". The fence must hold exactly those lines,
so a box fails this check as soon as the source moves or changes. After
checking that the marker still names the right lines, --refresh rewrites
every box from its marker.

Equations are checked for the forms GitHub shows wrongly (see check_math).

    python scripts/check_manual_links.py [--list] [--refresh]
"""

from __future__ import annotations

import re
import sys
import textwrap
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANUAL = ROOT / "README.md"
REFERENCE = re.compile(r"\[`([\w/.]+\.py):(\d+)`\]\(([\w/.]+\.py)#L(\d+)\)")
LINK = re.compile(r"\]\(([^)\s]+)\)|href=\"([^\"]+)\"")
HEADING = re.compile(r"(?:#{1,6} +(.+?)|<h[1-6][^>]*>(.+?)</h[1-6]>)\s*$")
MARKER = re.compile(r"<!-- code: (.+?) -->$")
SEGMENT = re.compile(r"([\w/.]+\.py):(\d+(?:-\d+)?(?:,\d+(?:-\d+)?)*)$")
FENCE = "```"
INLINE_MATH = re.compile(r"(?<![\w$])\$(?![\s$])([^$\n]+?)(?<!\s)\$(?!\d)")

_sources: dict[str, list[str] | None] = {}


def source_lines(path):
    """Return the lines of a repository file, or None when it does not exist."""
    if path not in _sources:
        file = ROOT / path
        _sources[path] = file.read_text(encoding="utf-8").splitlines() if file.is_file() else None
    return _sources[path]


def _is_code(line):
    return bool(line.strip()) and not line.lstrip().startswith("#")


def quoted_code(spec):
    """Return the lines a code box must hold for a marker such as "a.py:104,109-112; b.py:5".

    Lines keep their order in the marker. A line holding "..." marks a jump over
    other code in the same file, and each fragment between jumps loses its common
    indentation. A "# file.py" comment heads each part when there are several files.
    """
    parts = [part.strip() for part in spec.split(";")]
    box = []
    for part in parts:
        match = SEGMENT.match(part)
        if not match:
            raise ValueError(f"cannot read {part!r}")
        path, code = match.group(1), source_lines(match.group(1))
        if code is None:
            raise ValueError(f"{path}: file not found")
        runs = []
        for item in match.group(2).split(","):
            first, _, last = item.partition("-")
            first, last = int(first), int(last or first)
            if not 1 <= first <= last <= len(code):
                raise ValueError(f"{path}:{item}: line out of range")
            runs.append((first, last))
        if box:
            box.append("")
        if len(parts) > 1:
            box.append(f"# {path.rsplit('/', 1)[-1]}")
        fragments, previous = [], None
        for first, last in runs:
            jump = previous is not None and (first <= previous
                                             or any(map(_is_code, code[previous:first - 1])))
            if jump or previous is None:
                fragments.append([])
            fragments[-1].extend(code[first - 1:last])
            previous = last
        for number, fragment in enumerate(fragments):
            if number:
                box.append("...")
            box.extend(line.rstrip() for line in textwrap.dedent("\n".join(fragment)).splitlines())
    return box


def check_boxes(manual, refresh):
    """Compare every code box with its source. Return (lines, boxes, problems)."""
    out, problems, boxes, index = [], [], 0, 0
    while index < len(manual):
        line = manual[index]
        out.append(line)
        index += 1
        marker = MARKER.match(line)
        if not marker:
            continue
        boxes += 1
        where = f"manual:{index}: code box {marker.group(1)}"
        if index >= len(manual) or manual[index] != FENCE + "python":
            problems.append(f"{where}: no python fence on the next line")
            continue
        close = next((n for n in range(index + 1, len(manual)) if manual[n] == FENCE), None)
        if close is None:
            problems.append(f"{where}: fence is not closed")
            continue
        try:
            expected = quoted_code(marker.group(1))
        except ValueError as error:
            problems.append(f"{where}: {error}")
            continue
        shown = manual[index + 1:close]
        if shown != expected and not refresh:
            row = next((n for n, pair in enumerate(zip(shown, expected)) if pair[0] != pair[1]),
                       min(len(shown), len(expected)))
            problems.append(f"{where}: differs from the source at box line {row + 1}")
        out.extend([manual[index], *(expected if refresh else shown), FENCE])
        index = close + 1
    return out, boxes, problems


def check_math(manual):
    """Return the equations GitHub would show wrongly, found on its rendered page.

    GitHub applies Markdown to "$$" blocks and inline maths before the LaTeX
    is read: a backslash before punctuation is dropped, so a thin space
    becomes a comma, and paired asterisks are taken as emphasis. Math fences
    are passed through, except that a row break at the end of a line gains a
    stray space, and "<a ... >" on one line is removed as an HTML tag. A "$"
    straight after a letter does not open maths at all.
    """
    problems, fence = [], None
    for number, line in enumerate(manual, 1):
        if line.startswith(FENCE):
            fence = None if fence is not None else line[len(FENCE):]
            continue
        problem = None
        if "\\operatorname" in line:
            problem = "GitHub rejects \\operatorname; use \\mathrm"
        elif fence == "math":
            if line.endswith("\\\\"):
                problem = "start the next row with \\\\ instead of ending this one with it"
            elif re.search(r"<[A-Za-z][^<]*>", line):
                problem = "a < before a letter with a later > is removed as an HTML tag; turn the inequality round"
        elif fence is None:
            if line.startswith("$$"):
                problem = "write display equations in a math fence, not $$"
            elif re.search(r"\w\$\^", line):
                problem = "a $ after a letter does not open maths; use <sup> for the exponent"
            elif any(re.search(r"\\[^\w\s]|\*", span) for span in INLINE_MATH.findall(
                    re.sub(r"`[^`]*`", "", line))):
                problem = "inline maths holds a backslash before punctuation, or an asterisk"
        if problem:
            problems.append(f"manual:{number}: {problem}")
    return problems


def check_links(manual):
    """Return the section links with no matching heading and the file links with no file.

    A heading's anchor is its text in lower case, without punctuation, with
    spaces as hyphens, as GitHub forms it. A repeated heading gains -1, -2.
    """
    anchors = {name for line in manual for name in re.findall(r'<a id="([^"]+)"', line)}
    seen, targets, fence = {}, [], False
    for number, line in enumerate(manual, 1):
        if line.startswith(FENCE):
            fence = not fence
            continue
        if fence:
            continue
        heading = HEADING.match(line)
        if heading:
            title = (heading.group(1) or heading.group(2)).lower()
            slug = re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", title).strip())
            anchors.add(slug if slug not in seen else f"{slug}-{seen[slug]}")
            seen[slug] = seen.get(slug, 0) + 1
        targets += [(number, a or b) for a, b in LINK.findall(re.sub(r"`[^`]*`", "", line))]
    problems = []
    for number, target in targets:
        if target.startswith("#"):
            if target[1:] not in anchors:
                problems.append(f"manual:{number}: no section has the anchor {target}")
        elif not re.match(r"[a-z]+:", target) and not (ROOT / target.split("#")[0]).exists():
            problems.append(f"manual:{number}: {target}: file not found")
    return problems


def main(argv):
    listing, refresh = "--list" in argv, "--refresh" in argv
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    manual = MANUAL.read_text(encoding="utf-8").splitlines()
    total, bad = 0, 0
    for number, line in enumerate(manual, 1):
        for match in REFERENCE.finditer(line):
            total += 1
            name, shown, path, anchor = (match.group(1), int(match.group(2)),
                                         match.group(3), int(match.group(4)))
            code = source_lines(path)
            problem = None
            if code is None:
                problem = "file not found"
            elif shown != anchor:
                problem = f"text says {shown}, link says {anchor}"
            elif not path.endswith(name):
                problem = "text and link name different files"
            elif not 1 <= anchor <= len(code):
                problem = "line out of range"
            elif not code[anchor - 1].strip():
                problem = "blank line"
            if problem:
                bad += 1
                print(f"manual:{number}: {path}:{anchor}: {problem}")
            elif listing:
                print(f"manual:{number}: {name}:{anchor}: {code[anchor - 1].strip()[:100]}")
    rewritten, boxes, problems = check_boxes(manual, refresh)
    problems += check_math(manual) + check_links(manual)
    for problem in problems:
        print(problem)
    if refresh and rewritten != manual:
        MANUAL.write_text("\n".join(rewritten) + "\n", encoding="utf-8", newline="\n")
        print("code boxes rewritten from their markers")
    print(f"{total} references, {boxes} code boxes, {bad + len(problems)} invalid")
    return 1 if bad or problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
