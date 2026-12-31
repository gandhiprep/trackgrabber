#!/usr/bin/env python3
"""Stops a change people can see from going live without a design review by someone who didn't build it.

  design_review.py status                    what needs a review, and on which screens
  design_review.py start NAME --builder WHO  set up (or reset) the review in design-review/NAME/
  design_review.py check                     exit 1 if anything visible has no finished review
  design_review.py check --build             same, for a build command: only warns on previews and on your own machine
  design_review.py baseline                  once per project: accept what is live today

How it knows: every visible file is fingerprinted (full-line comments and spacing don't count). Each fingerprint has to be in
the baseline or in a finished review, so an edit made after the review needs another look, and going back to an old version doesn't.
Settings are in design-review/config.json. In patterns there, * also matches folders.
Copied from gandhiprep/engineering-harness templates/project. Fix it there first. Python standard library only.
"""
from __future__ import annotations

import argparse
import datetime
import fnmatch
import hashlib
import json
import os
import re
import struct
import sys
from pathlib import Path

ASKS = {
    "words": "As few words as the screen needs, and plain ones",
    "space": "Uses the whole screen, nothing cramped at the top with empty space below",
    "hierarchy": "One main thing per screen, and the eye goes there first",
    "value_prop": "Someone new can tell what this is and why they'd care, on every step",
    "furniture": "No site menu, footer or other leftovers that don't belong on this screen",
    "ai_look": "Doesn't look or read AI-made or like a template",
}
TEXT = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".css", ".scss", ".html", ".vue", ".svelte", ".py", ".swift"}
SKIP = {"node_modules", ".git", ".next", ".venv", "__pycache__", "design-review"}
SIZES = {"phone": (320, 430), "desktop": (1280, 1920)}
CODE = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".css")


def matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def fingerprint(path: Path, ignore: list[str] = ()) -> str:
    data = path.read_bytes()
    if path.suffix in TEXT:
        out, inside = [], False
        for line in data.decode("utf-8", "replace").splitlines():
            line = line.strip()
            if not inside and re.match(r"\{?/\*", line):
                inside = True
            if inside:
                if "*/" not in line:
                    continue
                inside, line = False, line.split("*/", 1)[1].lstrip("}").strip()
            if path.suffix == ".py" and line.startswith("#"):
                continue
            if not line or line.startswith("//") or any(re.fullmatch(p, line) for p in ignore):
                continue
            out.append(line)
        data = "\n".join(out).encode()
    return hashlib.sha256(data).hexdigest()[:20]


def image_size(path: Path) -> tuple[int, int] | None:
    d = path.read_bytes()
    if d[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", d[16:24])
    if d[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(d):
            if d[i] != 0xFF:
                return None
            if d[i + 1] in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", d[i + 5:i + 9])
                return w, h
            i += 2 + struct.unpack(">H", d[i + 2:i + 4])[0]
    return None


class Project:
    def __init__(self, root: Path):
        self.root, self.dir = root, root / "design-review"
        self.config = json.loads((self.dir / "config.json").read_text())
        ignore = self.config.get("ignore_lines", [])
        self.files = {}
        for base, dirs, names in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP]
            for n in names:
                p = Path(base) / n
                rel = p.relative_to(root).as_posix()
                if n != ".DS_Store" and matches(rel, self.config["visible"]) and not matches(rel, self.config.get("hidden", [])):
                    self.files[rel] = fingerprint(p, ignore)

    # Which screens show a file. Next.js apps work it out from imports, others list it in config.json under "screens".
    def screens(self) -> dict[str, set[str]]:
        app = self.config.get("next_app")
        if not app:
            return {s: {f for f in self.files if matches(f, pats)} for s, pats in self.config.get("screens", {}).items()}
        out = {}
        for page in sorted(p for n in ("page.*", "not-found.*") for p in (self.root / app).rglob(n)):
            parts = [p for p in page.relative_to(self.root / app).parts[:-1] if not p.startswith("(")]
            route = "/" + "/".join(parts)
            if page.stem != "page":
                route = route.rstrip("/") + "/" + page.stem
            if route in self.config.get("skip_screens", []) or page.relative_to(self.root).as_posix() not in self.files:
                continue
            todo, seen = [page], set()
            folder = page.parent
            while True:
                todo += [f for n in ("layout", "template", "loading", "error") for f in folder.glob(n + ".*")]
                if folder == self.root / app:
                    break
                folder = folder.parent
            while todo:
                f = todo.pop()
                if f in seen:
                    continue
                seen.add(f)
                todo += self.imports(f)
            out[route] = {f.relative_to(self.root).as_posix() for f in seen} & set(self.files)
        return out

    def imports(self, f: Path) -> list[Path]:
        if f.suffix not in CODE or f.suffix == ".css":
            return []
        found = []
        for m in re.findall(r"""(?:from|import)\s*\(?\s*["']([^"']+)["']""", f.read_text("utf-8", "replace")):
            if m.startswith("@/"):
                p = self.root / self.config.get("alias", "src") / m[2:]
            elif m.startswith("."):
                p = Path(os.path.normpath(f.parent / m))
            else:
                continue
            found += [c for c in [p, *(Path(str(p) + e) for e in CODE), *(p / ("index" + e) for e in CODE)] if c.is_file()][:1]
        return found

    def baseline(self) -> tuple[dict, list[str]]:
        p = self.dir / "baseline.json"
        if not p.exists():
            return {}, ["there is no design-review/baseline.json"]
        if hashlib.sha256(p.read_bytes()).hexdigest() != self.config.get("baseline_sha256"):
            return {}, ["design-review/baseline.json was edited. It only holds what was live on day one, so put it back and get a review instead"]
        return json.loads(p.read_text()), []

    def reviews(self) -> dict[str, dict]:
        out = {}
        for p in sorted(self.dir.glob("*/review.json")):
            try:
                out[p.parent.name] = json.loads(p.read_text())
            except ValueError:
                out[p.parent.name] = {}
        return out

    def problems(self, name: str, r: dict) -> list[str]:
        """What stops this review from counting."""
        if not r.get("files"):
            return ["it lists no files, or isn't valid JSON"]
        bad = []
        if r.get("seal") != seal(r):
            bad.append("its list of files or screens was edited by hand. Run start again and look at the screens again")
        builder, reviewer = (str(r.get(k, "")).strip() for k in ("builder", "reviewer"))
        if not builder or not reviewer:
            bad.append("say who built it and who reviewed it")
        elif builder.lower() == reviewer.lower():
            bad.append("the reviewer has to be someone who didn't build it")
        for k, ask in ASKS.items():
            a = r.get("answers", {}).get(k, {})
            if a.get("pass") is not True:
                bad.append(f"'{k}' hasn't passed: {ask}")
            elif len(str(a.get("why", "")).strip()) < 40:
                bad.append(f"'{k}' needs a real reason, naming what's on the screen")
        for f in r.get("findings", []):
            if f.get("status") != "fixed" and f.get("severity") != "minor":
                bad.append(f"still open: {f.get('what', 'a finding')}")
        done = set()
        for s in r.get("screens", []):
            where, fine = f"{s.get('screen')} ({s.get('state', '')})", True
            for size, (lo, hi) in SIZES.items():
                shot = self.dir / name / str(s.get(size, ""))
                got = image_size(shot) if s.get(size) and shot.is_file() else None
                if not got or not lo <= got[0] <= hi:
                    fine = False
                    bad.append(f"{where} needs a {size} screenshot {lo} to {hi} wide" + (f", this one is {got[0]}" if got else ""))
            if fine:
                done.add(s.get("screen"))
        bad += [f"nobody looked at {s}" for s in r.get("must_see", []) if s not in done]
        if not done:
            bad.append("it has no screens")
        return bad

    def check(self, leave_out: str = "") -> tuple[list[str], list[str]]:
        """Files with no finished review, and what's missing."""
        base, why = self.baseline()
        ok, half = set(base.items()), {}
        for name, r in self.reviews().items():
            if name == leave_out:
                continue
            bad = self.problems(name, r)
            if bad:
                half[name] = (r, bad)
            else:
                ok |= set(r["files"].items())
        todo = {f: h for f, h in self.files.items() if (f, h) not in ok}
        for name, (r, bad) in half.items():
            if not r.get("files") or any(todo.get(f) == h for f, h in r["files"].items()):
                why += [f"design-review/{name}: {b}" for b in bad]
        return sorted(todo), why

    def must_see(self, files: list[str]) -> list[str]:
        return sorted(s for s, shows in self.screens().items() if shows & set(files))

    def start(self, name: str, builder: str) -> dict:
        todo, _ = self.check(leave_out=name)
        path = self.dir / name / "review.json"
        old = json.loads(path.read_text()) if path.exists() else {}
        for shot in (self.dir / name).glob("*.[jp][pn]g"):
            shot.unlink()
        r = {
            "what": old.get("what", ""), "builder": builder or old.get("builder", ""), "reviewer": "",
            "date": datetime.date.today().isoformat(),
            "files": {f: self.files[f] for f in todo}, "must_see": self.must_see(todo),
            "screens": [{**s, "phone": "", "desktop": ""} for s in old.get("screens", [])],
            "answers": {k: {"pass": False, "why": ""} for k in ASKS}, "findings": old.get("findings", []),
        }
        have = {s["screen"] for s in r["screens"]}
        r["screens"] += [{"screen": s, "url": "" if "[" in s else s, "state": "first look", "phone": "", "desktop": ""}
                         for s in r["must_see"] if s not in have]
        r["seal"] = seal(r)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(r, indent=2) + "\n")
        return r


def seal(r: dict) -> str:
    return hashlib.sha256(json.dumps([r.get("files"), r.get("must_see")], sort_keys=True).encode()).hexdigest()[:20]


def main() -> int:
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("do", choices=["status", "start", "check", "baseline"])
    a.add_argument("name", nargs="?", default="")
    a.add_argument("--builder", default="")
    a.add_argument("--build", action="store_true")
    a.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    o = a.parse_args()
    p = Project(o.root)

    if o.do == "baseline":
        path = p.dir / "baseline.json"
        if path.exists():
            print("There's already a baseline. Changes from here on need a review.")
            return 1
        path.write_text(json.dumps(p.files, indent=0, sort_keys=True) + "\n")
        p.config["baseline_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        (p.dir / "config.json").write_text(json.dumps(p.config, indent=2) + "\n")
        print(f"Baseline written for {len(p.files)} visible files.")
        return 0
    if o.do == "start":
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]+", o.name) or not o.builder:
            print("Use: start 2027-01-05-short-name --builder WHO")
            return 1
        if not p.check(leave_out=o.name)[0]:
            print("Nothing visible changed, no review needed.")
            return 0
        r = p.start(o.name, o.builder)
        print(f"design-review/{o.name}/review.json covers {len(r['files'])} files. Look at: {', '.join(r['must_see']) or 'the screens that show them'}")
        return 0

    todo, why = p.check()
    if not todo and not why:
        print("Design review: nothing people can see is waiting for one.")
        return 0
    print("\nDESIGN REVIEW NEEDED" + (f": {len(todo)} visible files changed since anyone else looked" if todo else ""))
    for f in todo[:25]:
        print("  " + f)
    if len(todo) > 25:
        print(f"  and {len(todo) - 25} more")
    see = p.must_see(todo)
    if see:
        print("Screens to look at: " + ", ".join(see))
    for w in why:
        print("- " + w)
    print("What to do: design-review/README.md\n")
    if o.do == "status":
        return 0
    # Only a real release is stopped. An unknown build counts as a real one.
    env = os.environ
    if o.build and (env.get("VERCEL_ENV") == "preview" or not (env.get("CI") or env.get("VERCEL") or env.get("VERCEL_ENV"))):
        print("This is a preview or a local build, so it carries on. A release would stop here.\n")
        return 0
    print("Stopped. Nothing from this version goes live until the review is done.\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
