"""The handbook block points to the handbook in the /docs zone of the Backstage and to the MCP `docs` (#71).

Offline and stdlib only.

    python3 -m unittest discover -s .github/scripts -p handbook_block_test.py -v
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
SOURCE = REPO / "agents" / "handbook-block.md"
AGENTS = REPO / "AGENTS.md"
BLOCK = re.compile(r"<!-- barte:handbook:start -->.*?<!-- barte:handbook:end -->\n?", re.S)


class HandbookBlock(unittest.TestCase):
    def setUp(self) -> None:
        self.block = SOURCE.read_text(encoding="utf-8")

    # #71/AC-1: the block points to the /docs zone and to the MCP `docs`.
    def test_points_to_the_docs_zone_and_the_docs_mcp(self) -> None:
        self.assertIn("https://backstage.barte.ai/docs", self.block)
        self.assertIn("MCP `docs`", self.block)
        self.assertIn("`docs_*`", self.block)

    # #71/AC-1: nothing of the retired site or MCP is left in the block.
    def test_drops_the_retired_site_and_mcp(self) -> None:
        for retired in ("pages.github.io", "barte-handbook", "ai-services-handbook"):
            self.assertNotIn(retired, self.block)

    def test_this_repository_carries_the_current_block(self) -> None:
        found = BLOCK.search(AGENTS.read_text(encoding="utf-8"))
        self.assertIsNotNone(found)
        self.assertEqual(found.group(0).rstrip("\n"), self.block.rstrip("\n"))

    def test_the_check_tries_the_download_again(self) -> None:
        """#177/AC-5"""
        text = (REPO / ".github" / "workflows" / "handbook-check.yml").read_text(encoding="utf-8")
        downloads = [line for line in text.splitlines() if line.strip().startswith("curl ")]
        self.assertEqual(len(downloads), 1)
        self.assertRegex(downloads[0], r"--retry [1-9]\d* --retry-all-errors --max-time \d+ ")


if __name__ == "__main__":
    unittest.main()
