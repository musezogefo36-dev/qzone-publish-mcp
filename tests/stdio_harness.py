"""Subprocess MCP server with a recording runtime for offline stdio tests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from qzone_mcp.server import create_server
from qzone_mcp.service import QZoneService


class RecordingRuntime:
    def __init__(self, calls_path: Path) -> None:
        self.calls_path = calls_path

    def _record(self, name: str, payload: dict[str, Any]) -> None:
        with self.calls_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"method": name, **payload}, ensure_ascii=False) + "\n")

    def publish_text(self, text: str) -> dict[str, Any]:
        self._record("publish_text", {"text": text})
        return {"ok": True, "verified": {"tid": "fake-text-tid", "content": text}}

    def publish_image(self, text: str, image_path: Path) -> dict[str, Any]:
        self._record("publish_image", {"text": text, "path": str(image_path)})
        return {"ok": True, "verified": {"tid": "fake-image-tid", "content": text}}

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"unexpected runtime method: {name}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--content-root", required=True, type=Path)
    parser.add_argument("--calls-file", required=True, type=Path)
    args = parser.parse_args()
    service = QZoneService(
        runtime=RecordingRuntime(args.calls_file),  # type: ignore[arg-type]
        content_root=args.content_root,
    )
    create_server(service).run("stdio")


if __name__ == "__main__":
    main()
