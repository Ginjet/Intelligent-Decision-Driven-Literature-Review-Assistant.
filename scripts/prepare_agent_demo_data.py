"""Create small deterministic Markdown and PDF inputs for the local Agent demo."""

from __future__ import annotations

import shutil
from pathlib import Path

import fitz


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    output = root / ".local" / "scratch" / "agent-demo-inputs"
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True, exist_ok=True)

    markdown = output / "reporting-deadlines.md"
    markdown.write_text(
        "# Reporting deadlines\n\n"
        "## Annual report\n\n"
        "The annual report must be filed by 30 June.\n\n"
        "## Review\n\n"
        "The review committee meets in September.\n",
        encoding="utf-8",
    )

    pdf = output / "visual-report.pdf"
    document = fitz.open()
    page = document.new_page(width=595, height=842)
    page.insert_text((60, 70), "Visual report", fontsize=22)
    page.insert_text((60, 110), "Quarterly results", fontsize=14)
    table = fitz.Rect(60, 150, 420, 330)
    page.draw_rect(table, color=(0.1, 0.2, 0.4), width=1.5)
    for y in (195, 240, 285):
        page.draw_line((60, y), (420, y), color=(0.2, 0.2, 0.2), width=0.8)
    for x in (180, 300):
        page.draw_line((x, 150), (x, 330), color=(0.2, 0.2, 0.2), width=0.8)
    for position, label in [((80, 180), "Metric"), ((205, 180), "Q1"), ((325, 180), "Q2"), ((80, 225), "Revenue"), ((205, 225), "120"), ((325, 225), "145"), ((80, 270), "Margin"), ((205, 270), "20%"), ((325, 270), "24%")]:
        page.insert_text(position, label, fontsize=11)
    page.draw_circle((470, 250), 45, color=(0.1, 0.45, 0.3), width=2)
    page.insert_text((438, 255), "24%", fontsize=12)
    document.save(pdf)
    document.close()
    print(f"Prepared demo inputs under {output}")


if __name__ == "__main__":
    main()
