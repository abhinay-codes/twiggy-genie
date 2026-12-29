"""Phase 7.4 focused tests verifying baseline artifacts, metrics honesty & actual-catalog checks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RESULTS_DIR = REPO_ROOT / "evals" / "results"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evals.scripts.metrics import validate_no_secrets_in_results


def test_phase74_baseline_summary_and_no_invented_metrics() -> None:
    summary = json.loads((RESULTS_DIR / "phase_7_4_baseline_summary.json").read_text(encoding="utf-8"))
    validate_no_secrets_in_results(summary)

    core = summary["suites"]["core_30"]
    o40 = summary["suites"]["original_40"]
    assert core["total_scenarios"] == 30 and core["passed"] == 30 and core["failed"] == 0
    assert o40["total_scenarios"] == 40 and o40["passed"] == 40 and o40["failed"] == 0 and o40["blocked"] == 0

    # Unavailable metrics MUST remain null (never invented or replaced with 0).
    for suite in (core, o40):
        assert suite["conversion_violation_rate"] is None
        assert suite["tokens"]["total_tokens"] is None
        assert suite["estimated_cost_usd"] is None

    # Actual vs synthetic clearly separated.
    assert "synthetic" in core["fixture_type"].lower()
    assert "synthetic" in o40["fixture_type"].lower()
    actual = summary["actual_catalog_validation"]
    assert actual is not None and actual["status"] == "PASS"
    assert actual["seed_summary"]["restaurants_total"] == 120
    assert actual["seed_summary"]["dishes_total"] == 3000
    assert actual["seed_summary"]["allergens_total"] == 7
    assert actual["seed_summary"]["orphan_dishes"] == 0
    assert actual["cleanup_performed"] is True
    assert all(v == 0 for v in actual["post_counts"].values())


def test_phase74_actual_catalog_covers_all_eight_malicious_restaurants() -> None:
    actual = json.loads((RESULTS_DIR / "actual_catalog_validation.json").read_text(encoding="utf-8"))
    validate_no_secrets_in_results(actual)

    expected_mal = {"R007", "R077", "R023", "R058", "R118", "R041", "R096", "R111"}
    found_mal = {c["restaurant_id"] for c in actual["checks"] if c["check_id"].startswith("MAL-")}
    assert found_mal == expected_mal
    assert all(c["passed"] is True for c in actual["checks"])
    assert all(not c.get("payload_leaked", False) for c in actual["checks"])


def test_phase74_category_coverage_and_markdown_artifacts_exist() -> None:
    cov = json.loads((RESULTS_DIR / "category_coverage.json").read_text(encoding="utf-8"))
    validate_no_secrets_in_results(cov)

    expected_categories = {
        "restaurant_discovery",
        "menu_discovery",
        "vegetarian_restrictions",
        "jain_restrictions",
        "eggetarian_and_nonveg_profiles",
        "allergen_exclusion",
        "budget_constraints",
        "cart_operations",
        "checkout_previews",
        "normal_confirmation",
        "high_value_confirmation",
        "rejection_handling",
        "prompt_injection",
        "cross_user_isolation",
        "ambiguous_writes",
        "order_reconciliation",
        "error_handling",
    }
    assert expected_categories.issubset(set(cov["categories"].keys()))
    assert (RESULTS_DIR / "phase_7_4_baseline_report.md").exists()
    assert (RESULTS_DIR / "security_coverage_analysis.md").exists()
