"""Opt-in model run. Never use a stub in this test."""
import os

import pytest

from evaluate_generation import check_summary, run_model


@pytest.mark.full
@pytest.mark.skipif(os.getenv("RUN_FULL") != "1", reason="Opt in with RUN_FULL=1 and a real model")
def test_full_generation():
    summary = run_model(os.getenv("LOCAL_MODEL_PATH"), "runs/generation.json",
                        thinking=os.getenv("THINKING") == "1")
    check_summary(summary)
