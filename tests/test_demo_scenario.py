from __future__ import annotations

import pytest

from scripts.simulate import priya_raj_beta


@pytest.mark.asyncio
async def test_priya_raj_beta_demo_scenario() -> None:
    await priya_raj_beta()
