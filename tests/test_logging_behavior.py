from __future__ import annotations

import io
import logging
import os
import sys
import unittest
from pathlib import Path

from venvmux.logging import get_logger


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TESTS = ROOT / "tests"


class TestLoggingBehavior(unittest.TestCase):
    def setUp(self) -> None:
        pp = os.environ.get("PYTHONPATH", "")
        parts = [str(SRC), str(TESTS)] + ([pp] if pp else [])
        os.environ["PYTHONPATH"] = os.pathsep.join(parts)

    def test_no_duplicate_logs_when_root_configured(self) -> None:
        # Configure a root handler
        root_stream = io.StringIO()
        root_handler = logging.StreamHandler(root_stream)
        logging.getLogger().handlers[:] = [root_handler]
        logging.getLogger().setLevel(logging.INFO)

        logger = get_logger()
        # Add a message
        logger.info("hello")
        text = root_stream.getvalue()
        # If propagation is disabled, root should not receive the message
        self.assertEqual(text, "")


if __name__ == "__main__":
    unittest.main()
