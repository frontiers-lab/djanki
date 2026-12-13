"""Shared test setup for the abuse-filter app."""

from __future__ import annotations

import pytest

from apps.abuse.context import clear_abuse_context
from apps.abuse.services.filters import filter_cache


@pytest.fixture(autouse=True)
def _reset_abuse_runtime_state():
    """Clear the process-local rule cache and collectors around every test."""
    filter_cache.clear()
    clear_abuse_context()
    yield
    filter_cache.clear()
    clear_abuse_context()
