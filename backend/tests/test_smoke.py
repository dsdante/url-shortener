"""Smoke test: the backend package imports cleanly."""

import shortener


def test_package_imports() -> None:
    assert shortener.__name__ == "shortener"
