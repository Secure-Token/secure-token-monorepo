from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from src.st_app.rate_limit import RateLimited, SharedRateLimiter


def test_two_instances_share_one_window():
    instance_a, instance_b = SharedRateLimiter(), SharedRateLimiter()
    key = f"client-{uuid4()}"
    for i in range(6):
        (instance_a if i % 2 else instance_b).check("test", key, 6)
    with pytest.raises(RateLimited) as blocked:
        instance_a.check("test", key, 6)
    assert blocked.value.retry_after >= 1
    instance_b.check("test", f"other-{uuid4()}", 6)  # other keys are unaffected


def test_concurrent_hits_never_exceed_the_limit():
    key = f"burst-{uuid4()}"

    def hit(_):
        try:
            SharedRateLimiter().check("burst", key, 5)
            return True
        except RateLimited:
            return False

    with ThreadPoolExecutor(max_workers=8) as pool:
        allowed = sum(pool.map(hit, range(20)))
    assert allowed == 5


def test_window_expiry_frees_capacity():
    limiter = SharedRateLimiter(window_seconds=0.5)
    key = f"expiry-{uuid4()}"
    limiter.check("expiry", key, 1)
    with pytest.raises(RateLimited):
        limiter.check("expiry", key, 1)
    import time
    time.sleep(0.6)
    limiter.check("expiry", key, 1)
