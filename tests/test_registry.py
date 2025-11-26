from __future__ import annotations

import unittest


class TestRegistryRemoved(unittest.TestCase):
    def test_placeholder(self) -> None:
        # The registry and decorator were removed; keep a placeholder test to
        # preserve test numbering and avoid breaking CI filters.
        self.assertTrue(True)


if __name__ == "__main__":
    unittest.main()
