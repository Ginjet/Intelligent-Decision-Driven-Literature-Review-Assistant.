from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .pdf_backend import get_pdf_name


class JsonLogger:
    """Persist the PDF parser's structured progress log."""

    def __init__(self, file_path):
        current_time = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.filename = f"{get_pdf_name(file_path)}_{current_time}.json"
        self.log_data: list[object] = []
        Path(".local", "runtime", "pdf-logs").mkdir(parents=True, exist_ok=True)

    def log(self, level, message, **kwargs):
        del level, kwargs
        if isinstance(message, dict):
            self.log_data.append(message)
        else:
            self.log_data.append({"message": message})
        self._filepath().write_text(
            json.dumps(self.log_data, indent=2),
            encoding="utf-8",
        )

    def info(self, message, **kwargs):
        self.log("INFO", message, **kwargs)

    def error(self, message, **kwargs):
        self.log("ERROR", message, **kwargs)

    def debug(self, message, **kwargs):
        self.log("DEBUG", message, **kwargs)

    def exception(self, message, **kwargs):
        kwargs["exception"] = True
        self.log("ERROR", message, **kwargs)

    def _filepath(self) -> Path:
        return Path(".local", "runtime", "pdf-logs", self.filename)


def add_node_text(node, pdf_pages) -> None:
    """Populate each PDF tree node with its inclusive physical-page text."""

    if isinstance(node, dict):
        start_page = node.get("start_index")
        end_page = node.get("end_index")
        node["text"] = "".join(
            pdf_pages[page_number][0] for page_number in range(start_page - 1, end_page)
        )
        if "nodes" in node:
            add_node_text(node["nodes"], pdf_pages)
    elif isinstance(node, list):
        for child in node:
            add_node_text(child, pdf_pages)
