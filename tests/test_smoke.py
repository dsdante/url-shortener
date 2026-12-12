"""Smoke tests for the quality gate: package import and async test support."""

import asyncio

import backend


def test_backend_package_importable() -> None:
    assert backend.__name__ == "backend"


async def test_pytest_asyncio_support() -> None:
    # Exercises pytest-asyncio; only runs with an actual event loop if the plugin is active.
    assert asyncio.get_running_loop().is_running()
