"""python3 scripts/test_design_review.py"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import design_review as d  # noqa: E402

LONG = "The answer box is the one big thing on the screen and everything else is quieter"


def png(path: Path, w: int, h: int = 700):
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0\0\0\rIHDR" + struct.pack(">II", w, h))


class Gate(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.put("src/app/page.tsx", 'import { Box } from "@/components/Box";\nexport default () => <Box/>;')
        self.put("src/app/about/page.tsx", "export default () => <p>About</p>;")
        self.put("src/app/api/x/route.ts", "export const GET = 1;")
        self.put("src/components/Box.tsx", "// a box\nexport const Box = () => <b>Hi</b>;")
        self.put("design-review/config.json", json.dumps({
            "visible": ["src/*"], "hidden": ["src/app/api/*"], "next_app": "src/app", "ignore_lines": [r"track\([^;]*\);"]}))
        self.assertEqual(self.run_it("baseline").returncode, 0)

    def put(self, path, text):
        p = self.root / path; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text)

    def run_it(self, *args, **env):
        clean = {k: v for k, v in os.environ.items() if k not in ("CI", "VERCEL", "VERCEL_ENV")}
        return subprocess.run([sys.executable, str(HERE / "design_review.py"), *args, "--root", str(self.root)],
                              capture_output=True, text=True, env={**clean, **env})

    def change(self, text="<b>Hello there</b>"):
        self.put("src/components/Box.tsx", f"export const Box = () => {text};")

    def review(self, **over):
        self.assertEqual(self.run_it("start", "r1", "--builder", "builder").returncode, 0)
        p = self.root / "design-review/r1/review.json"; r = json.loads(p.read_text())
        png(p.parent / "p.png", 390); png(p.parent / "d.png", 1440)
        for s in r["screens"]:
            s.update(phone="p.png", desktop="d.png")
        r.update(reviewer="someone else", answers={k: {"pass": True, "why": LONG} for k in d.ASKS}); r.update(over)
        p.write_text(json.dumps(r)); return r

    def stopped(self, says=""):
        r = self.run_it("check"); self.assertEqual(r.returncode, 1, r.stdout); self.assertIn(says, r.stdout)

    def passes(self):
        r = self.run_it("check"); self.assertEqual(r.returncode, 0, r.stdout)

    def test_nothing_changed(self): self.passes()

    def test_invisible_changes_pass(self):
        self.put("src/app/api/x/route.ts", "export const GET = 2;")
        self.put("src/components/Box.tsx", "/* new\n note */\n  export const Box = () => <b>Hi</b>;\ntrack(\"seen\");")
        self.passes()

    def test_visible_change_is_stopped_and_names_the_screen(self):
        self.change(); self.stopped("Screens to look at: /\n")

    def test_new_page_and_new_image_are_stopped(self):
        self.put("src/app/new/page.tsx", "export default () => <p>New</p>;"); self.stopped("/new")

    def test_reviewed_change_passes(self): self.change(); self.review(); self.passes()

    def test_edit_after_review_is_stopped(self):
        self.change(); self.review(); self.change("<b>One more tweak</b>"); self.stopped("Box.tsx")

    def test_going_back_to_a_reviewed_version_passes(self):
        self.change(); self.review(); self.put("src/components/Box.tsx", "export const Box = () => <b>Hi</b>;"); self.passes()

    def test_builder_cannot_review(self): self.change(); self.review(reviewer="Builder"); self.stopped("didn't build it")

    def test_failed_or_empty_answer(self):
        self.change(); r = self.review()
        self.review(answers={**r["answers"], "space": {"pass": False, "why": LONG}}); self.stopped("'space' hasn't passed")
        self.review(answers={**r["answers"], "words": {"pass": True, "why": "ok"}}); self.stopped("'words' needs a real reason")

    def test_open_finding(self):
        self.change(); self.review(findings=[{"what": "Footer in the game", "severity": "major", "status": "open"}]); self.stopped("Footer in the game")
        self.review(findings=[{"what": "Footer in the game", "severity": "major", "status": "fixed"}]); self.passes()

    def test_missing_or_wrong_size_screenshot(self):
        self.change(); r = self.review()
        self.review(screens=[{**r["screens"][0], "phone": "d.png"}]); self.stopped("needs a phone screenshot")
        self.review(screens=[{**r["screens"][0], "desktop": ""}]); self.stopped("nobody looked at /")

    def test_hand_edited_scope(self): self.change(); self.review(must_see=[]); self.stopped("edited by hand")

    def test_baseline_cannot_grow(self):
        self.change(); p = self.root / "design-review/baseline.json"
        p.write_text(json.dumps(d.Project(self.root).files)); self.stopped("baseline.json was edited")

    def test_builds(self):
        self.change()
        self.assertEqual(self.run_it("check", "--build").returncode, 0)
        self.assertEqual(self.run_it("check", "--build", VERCEL="1", VERCEL_ENV="preview").returncode, 0)
        self.assertEqual(self.run_it("check", "--build", VERCEL="1", VERCEL_ENV="production").returncode, 1)
        self.assertEqual(self.run_it("check", "--build", CI="1").returncode, 1)


if __name__ == "__main__":
    unittest.main()
