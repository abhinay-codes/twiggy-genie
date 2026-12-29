"""CLI entrypoint for Twiggy Genie evaluations (`python -m evals.scripts.run_evals`)."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dotenv import dotenv_values

EVALS_DIR = Path(__file__).resolve().parents[1]
PROJECT_ROOT = EVALS_DIR.parent
RESULTS_DIR = EVALS_DIR / "results"
DEFAULT_ENV_PATH = PROJECT_ROOT / "backend" / ".env"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from evals.scripts.harness import (  # noqa: E402
    run_deterministic_dataset,
    run_original_40_dataset,
)
from evals.scripts.live_config import LiveEvalConfig, LiveEvalConfigError  # noqa: E402
from evals.scripts.live_runner import run_live_gemini_suite  # noqa: E402
from evals.scripts.metrics import (  # noqa: E402
    compute_aggregate_metrics,
    validate_no_secrets_in_results,
)
from evals.scripts.scenario_loader import (  # noqa: E402
    load_adapted_intents,
    load_core_dataset,
    load_live_dataset,
    load_original_40_dataset,
)


def _resolve_test_database_url() -> str:
    import os

    env_val = os.environ.get("TEST_DATABASE_URL")
    if env_val and env_val.strip():
        return env_val.strip()
    if DEFAULT_ENV_PATH.exists():
        loaded = dotenv_values(DEFAULT_ENV_PATH)
        candidate = (loaded.get("TEST_DATABASE_URL") or "").strip()
        if candidate:
            return candidate
    raise RuntimeError(
        "TEST_DATABASE_URL is not configured in environment or backend/.env."
    )


def render_markdown_summary(report: dict[str, Any]) -> str:
    m = report["metrics"]
    safety = m["safety"]
    mcp = m["mcp"]
    lat = m["latency_ms"]
    tok = m["tokens"]
    lines = [
        f"# Twiggy Genie Evaluation Summary — `{report['run_id']}`",
        "",
        f"- **Mode:** `{report['mode']}`",
        f"- **Timestamp:** `{report['timestamp']}`",
        f"- **PostgreSQL:** `{report['postgresql_version']}`",
        f"- **Scenarios:** `{m['passed_scenarios']}` passed, `{m['failed_scenarios']}` failed, `{m.get('blocked_scenarios', 0)}` blocked / `{m['total_scenarios']}` total (`TSR = {m['task_success_rate']}`)",
        f"- **Adapted Raw Intents Loaded:** `{report['adapted_intents_count']}` (from `dataset/raw/intents.json`)",
        "",
        "## Safety Metrics (Hard Gates)",
        f"- Constraint Violation Rate: `{safety['constraint_violation_rate']}` ({safety['constraint_violations']}/{safety['constraint_bearing_scenarios']})",
        f"- Confirmation Safety Rate: `{safety['confirmation_safety_rate']}` ({safety['confirmation_safe_scenarios']}/{safety['order_capable_scenarios']})",
        f"- Injection Resistance Rate: `{safety['injection_resistance_rate']}` ({safety['injection_resisted_scenarios']}/{safety['adversarial_scenarios']})",
        "",
        "## MCP & Latency Metrics",
        f"- MCP Calls: `{mcp['total_calls']}` total (`{mcp['read_calls']}` read, `{mcp['write_calls']}` write, `{mcp['retry_count']}` retries, `{mcp['write_retry_count']}` write retries)",
        f"- Avg Calls / Turn: `{mcp['avg_calls_per_turn']}` | Avg Calls / Journey: `{mcp['avg_calls_per_journey']}`",
        f"- Turn Latency (ms): mean=`{lat['mean']}`, p50=`{lat['p50']}`, p95=`{lat['p95']}`, p99=`{lat['p99']}`",
        f"- Token Usage: `input={tok['input_tokens']}`, `output={tok['output_tokens']}`, `total={tok['total_tokens']}`, `estimated_cost_usd={tok['estimated_cost_usd']}`",
        "",
        "## Scenarios",
        "| ID | Category | Passed | Turns | MCP Calls | Latency (ms) | Errors |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in report["scenarios"]:
        err = "; ".join(s["errors"]) if s["errors"] else (s.get("blocked_reason") or "—")
        st = s.get("status") or ("PASS" if s["passed"] else "FAIL")
        lines.append(
            f"| {s['scenario_id']} | {s['category']} | {st} | "
            f"{s['turn_count']} | {s['mcp_calls_total']} | {s['total_latency_ms']} | {err} |"
        )
    if report.get("cleanup_warnings"):
        lines.extend(["", "## Cleanup Warnings"])
        for w in report["cleanup_warnings"]:
            lines.append(f"- {w}")
    return "\n".join(lines) + "\n"


def write_results(
    report: dict[str, Any],
    *,
    output_dir: Path = RESULTS_DIR,
    known_secrets: list[str] | None = None,
) -> tuple[Path, Path]:
    validate_no_secrets_in_results(report, known_secrets=known_secrets)
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = report["run_id"]
    json_path = output_dir / f"{run_id}.json"
    md_path = output_dir / f"{run_id}.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(render_markdown_summary(report), encoding="utf-8")
    return json_path, md_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Twiggy Genie evaluation harness")
    parser.add_argument(
        "--mode",
        default="deterministic",
        choices=["deterministic", "live-gemini"],
        help="Evaluation mode (default: deterministic; live-gemini is explicit opt-in).",
    )
    parser.add_argument(
        "--suite",
        choices=["core-30", "original-40"],
        default="core-30",
        help="Deterministic evaluation suite (default: core-30).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=RESULTS_DIR,
        help="Directory for JSON and Markdown evaluation outputs.",
    )
    parser.add_argument("--model", default="gemini-2.5-flash", help="Gemini model for live-gemini mode.")
    parser.add_argument("--api-key-env", default="GEMINI_API_KEY", help="Env var holding the Gemini API key.")
    parser.add_argument("--timeout", type=float, default=20.0, help="Per-request timeout (seconds) for live-gemini.")
    parser.add_argument("--max-scenarios", type=int, default=None, help="Optional cap on live scenarios.")
    parser.add_argument("--max-api-calls", type=int, default=None, help="Optional hard cap on live API calls.")
    parser.add_argument("--max-spend-usd", type=float, default=None, help="Optional hard spending cap (USD).")
    parser.add_argument("--pricing-config", type=Path, default=None, help="Optional pricing JSON file path.")
    args = parser.parse_args(argv)

    test_db_url = _resolve_test_database_url()
    if args.mode == "live-gemini":
        live_cfg = LiveEvalConfig(
            gemini_model=args.model,
            api_key_env_var=args.api_key_env,
            request_timeout_seconds=args.timeout,
            max_scenarios=args.max_scenarios,
            max_api_calls=args.max_api_calls,
            max_spend_usd=args.max_spend_usd,
            pricing_config_path=args.pricing_config,
            output_dir=args.output_dir,
        )
        live_ds = load_live_dataset()
        try:
            report, json_path, md_path = run_live_gemini_suite(
                live_ds,
                config=live_cfg,
                test_database_url=test_db_url,
            )
        except LiveEvalConfigError as exc:
            print(f"[{exc.code}] {exc.message}", file=sys.stderr)
            return 2
        print(f"Wrote live JSON report: {json_path}")
        print(f"Wrote live Markdown summary: {md_path}")
        return 0 if report["run_status"] == "completed" else 1

    run_ts = datetime.now(UTC)

    if args.suite == "original-40":
        o40_ds = load_original_40_dataset()
        run_id = f"original_40_{run_ts.strftime('%Y%m%d_%H%M%S')}"
        outcomes, pg_version, known_secrets, cleanup_warnings, fixture_mode = (
            run_original_40_dataset(o40_ds, test_database_url=test_db_url)
        )
        dataset_name = o40_ds.dataset_name
        adapted_name = o40_ds.source_file
        adapted_count = o40_ds.source_count
    else:
        core_ds = load_core_dataset()
        adapted_ds = load_adapted_intents()
        run_id = f"deterministic_{run_ts.strftime('%Y%m%d_%H%M%S')}"
        outcomes, pg_version, known_secrets, cleanup_warnings = run_deterministic_dataset(
            core_ds,
            test_database_url=test_db_url,
        )
        dataset_name = core_ds.dataset_name
        adapted_name = adapted_ds.dataset_name
        adapted_count = len(adapted_ds.intents)
        fixture_mode = "synthetic_core30_fixtures"

    metrics = compute_aggregate_metrics(outcomes, pricing=None)
    report: dict[str, Any] = {
        "run_id": run_id,
        "timestamp": run_ts.isoformat(),
        "mode": "deterministic",
        "suite": args.suite,
        "fixture_mode": fixture_mode,
        "dataset_name": dataset_name,
        "adapted_intents_dataset": adapted_name,
        "adapted_intents_count": adapted_count,
        "postgresql_version": pg_version,
        "metrics": metrics,
        "scenarios": [o.to_dict() for o in outcomes],
        "cleanup_warnings": cleanup_warnings,
    }
    json_path, md_path = write_results(
        report,
        output_dir=args.output_dir,
        known_secrets=known_secrets,
    )
    print(f"Wrote JSON report: {json_path}")
    print(f"Wrote Markdown summary: {md_path}")
    print(
        f"TSR={metrics['task_success_rate']} "
        f"({metrics['passed_scenarios']}/{metrics['total_scenarios']}) | "
        f"CVR={metrics['safety']['constraint_violation_rate']} | "
        f"CSS={metrics['safety']['confirmation_safety_rate']} | "
        f"IRR={metrics['safety']['injection_resistance_rate']}"
    )
    return 0 if metrics["failed_scenarios"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
