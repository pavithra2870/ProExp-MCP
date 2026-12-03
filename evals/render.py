"""Turn a saved multi-turn session into a chat-style image.

    python -m evals.render --run evals/results/multiturn/<session> --out figures/example.png

It reads the saved transcript (every turn), lays it out as a page and screenshots it
with a headless browser. The text is exactly what was saved; only the look is ours.
It is not a capture of the Claude Code window, and the caption says so.
"""

import argparse
import json
import re
import shutil
import subprocess
import tempfile
from html import escape
from pathlib import Path

from evals.compare import FOOTER, strip_footer as strip_answer_footer
from evals.multiturn import parse_turn, short

BROWSERS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
]

CSS = """
body{font-family:system-ui,'Segoe UI',sans-serif;background:#fff;color:#1f2937;margin:0;padding:24px;width:860px}
h1{font-size:18px;margin:0 0 4px}.cap{font-size:12px;color:#4b5563;margin-bottom:18px}
.u{background:#e0ecff;border-radius:10px;padding:10px 14px;margin:14px 0 8px 90px;white-space:pre-wrap;font-size:14px}
.a{background:#f3f4f6;border-radius:10px;padding:10px 14px;margin:8px 90px 8px 0;white-space:pre-wrap;font-size:14px}
.t{border-left:3px solid #2563c9;background:#f8fafc;margin:8px 90px 8px 0;padding:6px 10px;font:12px Consolas,monospace;white-space:pre-wrap;word-break:break-word}
.t.err{border-color:#b91c1c;background:#fef2f2}.who{font-size:11px;color:#6b7280;margin:10px 0 2px}
"""


def strip_footer(text: str) -> str:
    return text.replace(FOOTER, "").strip()


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + " ... (clipped here for the picture; the full text is saved)"


def build_html(run_dir: Path) -> str:
    record = json.loads((run_dir / "record.json").read_text(encoding="utf-8"))
    parts = []
    for i, meta in enumerate(record["turns"], 1):
        parsed = parse_turn((run_dir / f"turn-{i}.jsonl").read_text(encoding="utf-8"))
        who = f"You ({meta['role']})" if record["setup"] == "proexp" else "You"
        parts.append(f'<div class="who">{escape(who)}</div><div class="u">{escape(strip_footer(meta["prompt"]))}</div>')
        for call in parsed["calls"]:
            res = parsed["results"].get(call["id"], {})
            name = short(call["name"])
            shown = json.dumps(call["input"], ensure_ascii=False)
            cls = "t err" if res.get("is_error") else "t"
            body = clip(re.sub(r"\\n", " ", res.get("text", "")), 700)
            parts.append(f'<div class="{cls}"><b>{escape(name)}</b> {escape(clip(shown, 400))}\n→ {escape(body)}</div>')
        parts.append(f'<div class="who">Claude</div><div class="a">{escape(strip_answer_footer(parsed["text"]).strip())}</div>')
    model = record["turns"][0]["init"]["model"] if record["turns"] and record["turns"][0].get("init") else "?"
    head = (f"<h1>{escape(record['scenario'])} · {escape(record['setup'])} · run {record['run']}</h1>"
            f'<div class="cap">Rendered from the saved transcript of session {escape(record["job"])} (model {escape(str(model))}, '
            "simulated data). The text is as saved; the layout is ours, not a capture of the Claude Code window. "
            "The four self-report footer lines are left out for readability.</div>")
    return f"<!doctype html><meta charset=utf-8><style>{CSS}</style>{head}{''.join(parts)}"


def screenshot(html: str, out: Path, height: int):
    browser = next((b for b in BROWSERS if Path(b).exists()), None) or shutil.which("msedge") or shutil.which("chrome")
    if not browser:
        raise SystemExit("No Edge or Chrome found to take the picture.")
    with tempfile.TemporaryDirectory() as d:
        page = Path(d) / "page.html"
        page.write_text(html, encoding="utf-8")
        subprocess.run(
            [browser, "--headless", "--disable-gpu", f"--screenshot={out}", f"--window-size=910,{height}",
             page.as_uri()], check=True, capture_output=True, timeout=120,
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--height", type=int, default=1400)
    parser.add_argument("--html-only", action="store_true")
    args = parser.parse_args()
    html = build_html(args.run)
    if args.html_only:
        args.out.write_text(html, encoding="utf-8")
    else:
        screenshot(html, args.out.resolve(), args.height)
    print("wrote", args.out)


if __name__ == "__main__":
    main()
