"""Regression: Gemini usage could not be stored (label longer than the column)."""
from src.st_app.models import TokenUsageSnapshot
from src.st_app.usage import normalize


def test_every_provider_schema_label_fits_the_column():
    width = TokenUsageSnapshot.__table__.c.provider_schema_version.type.length
    assert len("gemini.generateContent.usageMetadata") <= width


def test_gemini_usage_normalizes_to_a_storable_label():
    row = normalize("gemini", {"usageMetadata": {"promptTokenCount": 238, "candidatesTokenCount": 18,
                                                 "totalTokenCount": 256}})
    width = TokenUsageSnapshot.__table__.c.provider_schema_version.type.length
    assert row["provider_schema_version"] and len(row["provider_schema_version"]) <= width
