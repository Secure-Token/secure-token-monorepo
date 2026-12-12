"""Web research runs when it helps, and pages the person links are read first."""
from src.st_app import research


def test_builds_changes_and_web_cues_trigger_research():
    located = [{"path": "app.py"}]
    assert research.should_research("BUILD", 0.9, located)
    assert research.should_research("CHANGE", 0.9, located)
    assert research.should_research("FIX", 0.9, located, raw_request="fix it using current best practices")
    assert research.should_research("QUESTION", 0.9, located, raw_request="design a UI like https://example.com")
    assert not research.should_research("FIX", 0.9, located, raw_request="fix the TypeError in app.py")


def test_only_public_https_links_are_read():
    text = ("make it like https://dribbble.com/shots/123, not http://plain.example or https://localhost:3000 "
            "or https://10.0.0.5/admin or https://intranet.local/x.")
    assert research.request_urls(text) == ["https://dribbble.com/shots/123"]


def test_linked_pages_come_first():
    def search(_query):
        return [{"url": "https://docs.example.org/auth", "title": "Auth guide", "content": "tokens", "score": 0.5}]

    def extract(urls):
        return {url: f"full text of {url}" for url in urls}

    sources, failures = research.gather_web(["auth"], search, extract)
    pages = research.pointed_pages(["https://dribbble.com/shots/123"], extract)
    assert failures == 0 and pages[0]["url"] == "https://dribbble.com/shots/123"
    assert pages[0]["content"].startswith("full text") and sources[0]["source_id"] == "WEB-01"
