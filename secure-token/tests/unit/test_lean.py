"""Lean execution: which steps skip the model, and what deterministic discovery hands to the next agent."""
from types import SimpleNamespace

import pytest

from src.st_app import lean

UNITTEST_OUTPUT = """..F.E
======================================================================
ERROR: test_round_trip (tests.test_auth.AuthTests.test_round_trip)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "C:\\work\\repo\\tests\\test_auth.py", line 12, in test_round_trip
    claims = verify(token, SECRET, now=1001)
  File "C:\\work\\repo\\shop\\auth.py", line 41, in verify
    raise InvalidToken("bad signature")
shop.auth.InvalidToken: bad signature
======================================================================
FAIL: test_percent_rounds_half_up (tests.test_money.MoneyTests.test_percent_rounds_half_up)
----------------------------------------------------------------------
Traceback (most recent call last):
  File "/usr/lib/python3.11/unittest/case.py", line 57, in testPartExecutor
  File "/work/repo/tests/test_money.py", line 23, in test_percent_rounds_half_up
    self.assertEqual(Money(1000).percent(7.25), Money(73))
AssertionError: Money(minor=72, currency='USD') != Money(minor=73, currency='USD')

----------------------------------------------------------------------
Ran 5 tests in 0.004s

FAILED (failures=1, errors=1)
"""


def test_failing_tests_assertions_and_project_frames_are_extracted():
    found = lean.summarize_test_output(UNITTEST_OUTPUT)
    assert found["failing"] == ["tests.test_auth.AuthTests.test_round_trip",
                                "tests.test_money.MoneyTests.test_percent_rounds_half_up"]
    assert found["assertions"] == ["shop.auth.InvalidToken: bad signature",
                                   "AssertionError: Money(minor=72, currency='USD') != Money(minor=73, currency='USD')"]
    assert "tests/test_money.py:23" in found["frames"] and "shop/auth.py:41" in found["frames"]
    assert not any("unittest/case.py" in f for f in found["frames"])  # stdlib frames are noise
    assert found["tail"].endswith("FAILED (failures=1, errors=1)")


def test_pytest_short_summary_is_understood():
    found = lean.summarize_test_output("FAILED tests/test_x.py::test_y - assert 1 == 2\n1 failed in 0.1s")
    assert found["failing"] == ["tests/test_x.py::test_y"]


@pytest.mark.parametrize("task_type, owner, expected", [
    ("TEST", "AGENT", "VERIFY"), ("DISCOVERY", "AGENT", "DISCOVER"), ("REVIEW", "AGENT", "REVIEW"),
    ("IMPLEMENTATION", "AGENT", None), ("INTERFACE", "AGENT", None), ("TEST", "USER", None),
])
def test_only_steps_whose_work_is_deterministic_or_single_shot_skip_the_agent_loop(monkeypatch, task_type, owner,
                                                                                   expected):
    monkeypatch.delenv("ST_LEAN_EXECUTION", raising=False)
    assert lean.mode_for(SimpleNamespace(task_type=task_type, owner_type=owner)) == expected


def test_lean_execution_can_be_switched_off_for_ab_runs(monkeypatch):
    monkeypatch.setenv("ST_LEAN_EXECUTION", "false")
    assert lean.mode_for(SimpleNamespace(task_type="TEST", owner_type="AGENT")) is None
