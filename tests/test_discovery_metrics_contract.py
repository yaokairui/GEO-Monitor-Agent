from dataclasses import dataclass
from datetime import UTC, datetime

from core.discovery_metrics_contract import (
    discovery_response,
    empty_baseline_metrics,
    json_value,
)


@dataclass(frozen=True)
class Sample:
    happened_at: datetime
    tags: tuple[str, ...]


def test_json_value_converts_dataclasses_tuples_and_timestamps():
    value = Sample(
        happened_at=datetime(2026, 10, 29, tzinfo=UTC),
        tags=("fixed", "baseline"),
    )

    assert json_value(value) == {
        "happened_at": "2026-10-29T00:00:00+00:00",
        "tags": ["fixed", "baseline"],
    }


def test_empty_baseline_metrics_keeps_all_three_metric_denominators_empty():
    metrics = empty_baseline_metrics("not_published")

    assert set(metrics) == {
        "combined_fixed_baseline",
        "unprompted_natural_discovery",
        "branded_baseline",
    }
    assert all(
        metric["denominator"] == 0
        and metric["numerator"] == 0
        and metric["rate"] is None
        and metric["status"] == "not_published"
        for metric in metrics.values()
    )


def test_discovery_response_keeps_exploration_separate_from_fixed_metrics():
    exploration = {"status": "ready", "metric": {"rate": 0.5}}

    response = discovery_response(
        brand_id="brand-1",
        query={"platforms": ("chatgpt",)},
        status="not_published",
        data_quality={"comparable": False, "reason_codes": []},
        metrics=empty_baseline_metrics("not_published"),
        cohorts=[],
        published_scope={"geo_core_version": None},
        exploration=exploration,
    )

    assert response["schema_version"] == 1
    assert response["status"] == "not_published"
    assert response["metrics"]["unprompted_natural_discovery"]["rate"] is None
    assert response["exploration"] == exploration
    assert response["query"]["platforms"] == ["chatgpt"]
