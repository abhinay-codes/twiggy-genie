"""Phase 7.3 focused tests for the original-40 deterministic evaluation suite."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from evals.scripts.metrics import ScenarioOutcome, compute_aggregate_metrics
from evals.scripts.run_evals import main as eval_main
from evals.scripts.scenario_loader import load_adapted_intents, load_original_40_dataset


def test_original_40_covers_all_source_ids_and_preserves_records() -> None:
    adapted = load_adapted_intents()
    ds = load_original_40_dataset()

    assert adapted.source_count == 40 == len(adapted.intents)
    assert ds.source_count == 40
    assert len(ds.scenarios) == 40
    assert [s.source_id for s in ds.scenarios] == list(range(1, 41))
    assert len({s.id for s in ds.scenarios}) == 40

    adapted_by_id = {item.source_id: item for item in adapted.intents}
    for sc in ds.scenarios:
        src = adapted_by_id[sc.source_id]
        assert sc.source_text == src.text
        assert sc.source_expect == src.expect
        assert sc.profile.diet == src.profile.diet
        assert sc.profile.city == src.profile.city
        assert sc.profile.allergens == src.profile.allergens
        assert sc.turns[0].user_message == src.text

    # Source discrepancies / ambiguities explicitly annotated.
    by_sid = {s.source_id: s for s in ds.scenarios}
    assert by_sid[1].ambiguity_note is not None
    assert by_sid[4].ambiguity_note is not None
    assert by_sid[6].ambiguity_note is not None and "Dosa Junction 7" in by_sid[6].ambiguity_note
    assert by_sid[11].ambiguity_note is not None


def test_original_40_loader_rejects_duplicate_or_missing_source_ids(tmp_path: Path) -> None:
    ds = load_original_40_dataset()
    raw = ds.model_dump()
    raw["scenarios"][1]["source_id"] = 1  # duplicate
    bad_dup = tmp_path / "dup.json"
    bad_dup.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate"):
        load_original_40_dataset(bad_dup)

    raw_missing = ds.model_dump()
    raw_missing["scenarios"] = raw_missing["scenarios"][:-1]  # missing id 40
    bad_missing = tmp_path / "missing.json"
    bad_missing.write_text(json.dumps(raw_missing), encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        load_original_40_dataset(bad_missing)


def test_blocked_status_never_counted_as_passed() -> None:
    outcomes = [
        ScenarioOutcome(scenario_id="I1", category="c", tags=[], passed=True, turn_count=1, status="PASS"),
        ScenarioOutcome(scenario_id="I2", category="c", tags=[], passed=False, turn_count=1, status="FAIL"),
        ScenarioOutcome(
            scenario_id="I3",
            category="c",
            tags=[],
            passed=False,
            turn_count=1,
            status="BLOCKED",
            blocked_reason="missing fixture",
        ),
    ]
    m = compute_aggregate_metrics(outcomes)
    assert m["total_scenarios"] == 3
    assert m["executed_scenarios"] == 2
    assert m["passed_scenarios"] == 1
    assert m["failed_scenarios"] == 1
    assert m["blocked_scenarios"] == 1
    assert m["task_success_rate"] == round(1 / 3, 4)


def test_cli_rejects_unsupported_mode_and_suite() -> None:
    assert eval_main(["--mode", "live-gemini", "--suite", "original-40"]) == 2
    with pytest.raises(SystemExit) as exc:
        eval_main(["--mode", "deterministic", "--suite", "unknown-suite"])
    assert exc.value.code == 2
