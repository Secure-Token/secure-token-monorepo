"""Phrases from manual testing that must be chat, and work requests that must stay tasks."""
import pytest

from src.st_app.intent import is_conversational

CHAT = [
    "hi how's your day ging",
    "hey can u read the docs if i upload here",
    "hey",
    "provide me the constraints this follows",
    "provide me a clear architecture on which this was built",
    "can you summarise the uploaded spec",
    "what does load() do",
    "hello, where is the price formatted",
    "get me the readme from this repo",
]
WORK = [
    "Fix load() failing on files with a byte-order mark",
    "Build a checkout page with form validation",
    "Lazy-load the cart widget",
    "Stream the CSV instead of loading it into memory",
    "hey can you fix the BOM bug in load.py",
    "Add a docstring and tests to pipeline/load.py",
    "write a plan to migrate the database",
]


@pytest.mark.parametrize("text", CHAT)
def test_chat(text):
    assert is_conversational(text)


@pytest.mark.parametrize("text", WORK)
def test_work(text):
    assert not is_conversational(text)
