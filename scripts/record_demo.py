# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright>=1.50", "pillow>=11"]
# ///
"""Record the README demo GIF by driving the running Streamlit UI with Playwright.

Flow: a read question -> SQL + result table -> a write request -> approval card -> approve.
Long LLM waits are cut to a single "waiting" frame, so the GIF stays short.

    docker compose up -d                      # db, mcp, api, ui (+ Ollama on the host)
    uv run --script scripts/record_demo.py    # -> docs/demo.gif

Uses the installed Edge or Chrome (`--channel`), so no browser download is needed.
The escalations the demo approves are written by reviewer "demo"; delete them afterwards:
    docker compose exec db psql -U postgres -d ops \
        -c "DELETE FROM ops.escalations WHERE approved_by = 'demo'"
"""

from __future__ import annotations

import argparse
import io
from pathlib import Path

from PIL import Image
from playwright.sync_api import Page, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
READ_Q = "2018'de en çok sipariş alan 5 eyalet hangileri?"
WRITE_Q = "Ağustos 2018'de 7 günden fazla geciken siparişler için eskalasyon kaydı aç."
LLM_TIMEOUT_MS = 6 * 60_000


class Recorder:
    """Collects screenshots with how long each one is shown in the GIF."""

    def __init__(self, page: Page, width: int) -> None:
        self.page = page
        self.width = width
        self.frames: list[tuple[Image.Image, int]] = []

    def shot(self, ms: int) -> None:
        image = Image.open(io.BytesIO(self.page.screenshot())).convert("RGB")
        height = round(image.height * self.width / image.width)
        self.frames.append((image.resize((self.width, height), Image.LANCZOS), ms))

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # one shared palette keeps colours stable between frames and the file small
        palette = self.frames[0][0].quantize(colors=128, method=Image.Quantize.MEDIANCUT)
        images = [
            frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame, _ in self.frames
        ]
        images[0].save(
            path,
            save_all=True,
            append_images=images[1:],
            loop=0,
            optimize=True,
            duration=[ms for _, ms in self.frames],
            disposal=1,
        )


def type_question(rec: Recorder, text: str) -> None:
    """Type into the chat input in a few chunks (frames), then send."""
    box = rec.page.get_by_placeholder("Sorunu yaz...")
    box.click()
    step = max(1, len(text) // 4)
    for i in range(0, len(text), step):
        box.press_sequentially(text[i : i + step])
        rec.shot(250)
    rec.shot(600)
    box.press("Enter")


def wait_for_reply(rec: Recorder, assistant_messages: int) -> None:
    """One frame of the spinner, then wait (unrecorded) until the answer is on screen."""
    page = rec.page
    spinner = page.get_by_text("Düşünüyorum")
    expect(spinner).to_be_visible(timeout=10_000)
    rec.shot(1500)
    expect(spinner).to_be_hidden(timeout=LLM_TIMEOUT_MS)
    messages = page.locator('[data-testid="stChatMessage"]')
    expect(messages).to_have_count(assistant_messages * 2, timeout=10_000)
    page.wait_for_timeout(800)


def record(url: str, out: Path, channel: str, width: int) -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=channel)
        page = browser.new_page(viewport={"width": 1280, "height": 860}, locale="tr-TR")
        rec = Recorder(page, width)
        page.goto(url)
        expect(page.get_by_text("Operasyon veri asistanı")).to_be_visible(timeout=60_000)
        reviewer = page.get_by_label("Onaylayan (reviewer)")
        reviewer.fill("demo")
        reviewer.press("Enter")
        page.wait_for_timeout(1000)
        rec.shot(1500)

        # 1) read question -> answer -> SQL + table
        type_question(rec, READ_Q)
        wait_for_reply(rec, assistant_messages=1)
        rec.shot(2000)
        page.get_by_text("SQL ve sonuç").last.click()
        page.wait_for_timeout(800)
        page.get_by_text("SQL ve sonuç").last.scroll_into_view_if_needed()
        rec.shot(4500)
        page.get_by_text("SQL ve sonuç").last.click()  # collapse again
        page.wait_for_timeout(500)

        # 2) write request -> approval card -> approve
        type_question(rec, WRITE_Q)
        wait_for_reply(rec, assistant_messages=2)
        expect(page.get_by_text("Onay bekliyor")).to_be_visible()
        page.get_by_text("Onay bekliyor").scroll_into_view_if_needed()
        rec.shot(3500)
        page.get_by_text("Siparişler (").click()
        page.wait_for_timeout(800)
        rec.shot(4000)
        page.get_by_role("button", name="Onayla").click()
        expect(page.get_by_text("Onay bekliyor")).to_be_hidden(timeout=LLM_TIMEOUT_MS)
        page.wait_for_timeout(1000)
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(500)
        rec.shot(5000)
        browser.close()
    rec.save(out)
    print(f"{out} ({len(rec.frames)} frames, {out.stat().st_size / 1e6:.1f} MB)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default="http://127.0.0.1:8501")
    parser.add_argument("--out", type=Path, default=ROOT / "docs" / "demo.gif")
    parser.add_argument("--channel", default="msedge", help="msedge or chrome")
    parser.add_argument("--width", type=int, default=960, help="GIF width in pixels")
    args = parser.parse_args()
    record(args.url, args.out, args.channel, args.width)


if __name__ == "__main__":
    main()
