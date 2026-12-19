#!/usr/bin/env python3
"""Checks the documents that go into the PDF (the PARTS list in build_pdf.py):

- every file path written in `code` exists in the obzen-listen folder (runtime-only names are listed below),
- every `--dart-define=NAME` is read by the app or its tests,
- every relative Markdown link and #anchor resolves,
- every "Part N, *Title*" reference names a document or heading in that part.

    python scripts/check_docs.py      # exits 1 and lists the problems if anything is wrong
"""
import re
import sys
from pathlib import Path

from markdown.extensions.toc import slugify

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_pdf import PARTS  # noqa: E402

# Names that exist only on a phone, on the mic, in build output or in a third-party tool, never in this folder.
RUNTIME = {"mic.json", "language.txt", "models-fc480-v1/", "models-<code>-v1/", "epoch-99.pt", "app-arm64-v8a-release.apk",
           "app/build/app/outputs/flutter-apk/", "app/build/app/outputs/flutter-apk/app-arm64-v8a-release.apk",
           "zipformer/export-onnx-streaming.py", "Downloads/OBZEN Listen Documentation", "docs/artifacts",
           "docs-output/", "trans.txt", "trans.tsv", "Product/index.html", "Internal/index.html", "build/app/outputs/flutter-apk/app-arm64-v8a-release.apk"}
SEARCH = ["", "app", "app/lib", "firmware/obzen_mic", "docs", ".."]  # ".." = the repository root
NAMES = {f.name for f in ROOT.rglob("*") if not {"build", ".dart_tool", ".gradle", "__pycache__"} & set(f.parts)}
EXT = r"\.(dart|ino|h|py|md|kts|xml|yaml|lock|swift|kt|zip|plist|json|txt|onnx|vocab|apk|svg|js|css|ttf)$"


def headings(path: Path) -> tuple[str, set[str]]:
    text = path.read_text(encoding="utf-8")
    hs = re.findall(r"^(#{1,6}) (.+?)\s*$", text, re.M)
    return (hs[0][1] if hs else ""), {slugify(h, "-") for _, h in hs} | {h for _, h in hs}


def main():
    problems = []
    defines = set()
    for f in (ROOT / "app").rglob("*.dart"):
        if "build" not in f.parts and ".dart_tool" not in f.parts:
            defines |= set(re.findall(r"fromEnvironment\('(\w+)'\)", f.read_text(encoding="utf-8")))

    titles = {}  # part number → {document title or heading text}
    for pi, (_, _, items) in enumerate(PARTS, 1):
        names = titles.setdefault(pi, set())
        for rel, override in items:
            h1, hs = headings(ROOT / rel)
            names |= hs | {override or h1}

    for pi, (_, _, items) in enumerate(PARTS, 1):
        for rel, _ in items:
            path = ROOT / rel
            text = path.read_text(encoding="utf-8")
            prose = re.sub(r"```.*?```", "", text, flags=re.S)
            for code in re.findall(r"`([^`\n]+)`", prose):
                token = re.sub(r":\d+$", "", code.strip())
                if " " in token or "://" in token or "*" in token or token in RUNTIME or token.startswith(("-", "RELEASES/")):
                    continue
                if not (re.search(EXT, token) or token.endswith("/")):
                    continue
                if "<" in token:
                    token = token.split("<")[0].rstrip("-_/")
                    if not token or "/" not in token:
                        continue
                if "/" not in token.rstrip("/") and token.rstrip("/") in NAMES:
                    continue
                if not any((ROOT / base / token).exists() or (path.parent / token).exists() for base in SEARCH):
                    problems.append(f"{rel}: path `{code}` not found")
            for name in re.findall(r"--dart-define=(\w+)", text):
                if name not in defines:
                    problems.append(f"{rel}: --dart-define={name} is not read by the app or its tests")
            for target in re.findall(r"\]\(([^)\s]+)\)", text):
                if re.match(r"^(https?:|mailto:)", target):
                    continue
                file, _, anchor = target.partition("#")
                dest = (path.parent / file).resolve() if file else path
                if not dest.exists():
                    problems.append(f"{rel}: link target {target} does not exist")
                elif anchor and dest.suffix == ".md" and anchor not in headings(dest)[1]:
                    problems.append(f"{rel}: link {target} has no heading #{anchor}")
            for n, title in re.findall(r"Part (\d), \*([^*]+)\*", text):
                if title not in titles.get(int(n), set()):
                    problems.append(f"{rel}: “Part {n}, *{title}*” names no document or heading in Part {n}")

    if problems:
        print("\n".join("PROBLEM: " + p for p in problems))
        sys.exit(1)
    print(f"check_docs: {sum(len(i) for _, _, i in PARTS)} documents, all paths, defines, links and part references resolve")


if __name__ == "__main__":
    main()
