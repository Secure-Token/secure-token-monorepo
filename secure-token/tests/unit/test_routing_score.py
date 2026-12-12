"""The routing score: hard gates first, then 0.40Q + 0.25E + 0.20L + 0.10A + 0.05F + preference."""
from types import SimpleNamespace

from src.st_app.routing import RouteRequest, score_candidates


def model(key, locality="CENTRAL", window=128_000, profile=None, state="AVAILABLE"):
    return SimpleNamespace(model_registry_id=key, model_key=key, locality=locality, context_window=window,
                           availability_state=state, benchmark_profile={"IMPLEMENT": profile} if profile else {})


def req(**kw):
    return RouteRequest(project_id="p", stage="AGENT", task_class="IMPLEMENT", required_context_tokens=4000,
                        max_output_tokens=1000, **kw)


def test_unbenchmarked_local_wins_on_efficiency_and_central_spend_counts():
    rows = score_candidates([model("cloud"), model("local", "LOCAL", 32_000)], req())
    assert rows[0]["model"].model_key == "local"
    assert rows[0]["components"]["E"] == 1.0 and rows[1]["components"]["Q"] == 0.5


def test_quality_outweighs_order_preference():
    good = model("good", profile={"mandatory_pass_rate": 0.95, "expected_central_tokens": 9000, "latency_p90_ms": 4000})
    weak = model("weak", profile={"mandatory_pass_rate": 0.40, "expected_central_tokens": 9000, "latency_p90_ms": 4000})
    rows = score_candidates([weak, good], req(preferred_model_keys=["weak", "good"]))
    assert [r["model"].model_key for r in rows] == ["good", "weak"]
    assert rows[1]["preference"] == 0.05


def test_score_is_the_documented_weighted_sum():
    m = model("m", profile={"mandatory_pass_rate": 0.8, "expected_central_tokens": 1000, "latency_p90_ms": 2000,
                            "availability": 0.9}, window=10_000)
    row = score_candidates([m], req())[0]
    c = row["components"]
    assert c == {"Q": 0.8, "E": 0.0, "L": 0.0, "A": 0.9, "F": 0.5}
    assert row["score"] == round(0.40 * 0.8 + 0.10 * 0.9 + 0.05 * 0.5, 4)
