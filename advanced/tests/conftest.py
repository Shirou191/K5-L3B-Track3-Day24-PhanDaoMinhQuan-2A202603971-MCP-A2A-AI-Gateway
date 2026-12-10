from __future__ import annotations

import pytest


@pytest.fixture()
def anyio_backend() -> str:
    # Async tests are marked `pytest.mark.anyio` (anyio's pytest plugin ships with anyio).
    return "asyncio"
