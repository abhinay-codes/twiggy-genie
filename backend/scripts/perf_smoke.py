"""Opt-in lightweight performance smoke script for Twiggy Genie (zero Gemini calls).

Measures under explicit local conditions:
- Concurrent HTTP `/health` latency (in-process ASGI `TestClient` or live `--base-url`)
- Optional catalog query latency (`--base-url` hitting `/api/restaurants`)
- Optional MCP session `initialize` + tool discovery overhead (`--mcp-token-env` reading env var name only)

Never reads `backend/.env`, never prints tokens or passwords, and never mutates DB data.
"""

from __future__ import annotations

import argparse
import asyncio
import math
import os
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import httpx2


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return ordered[idx]


def _summarize(label: str, samples_ms: list[float], errors: int) -> None:
    if not samples_ms:
        print(f"{label}: count=0 errors={errors}")
        return
    print(
        f"{label}: count={len(samples_ms)} errors={errors} "
        f"p50={_percentile(samples_ms, 50):.2f}ms "
        f"p95={_percentile(samples_ms, 95):.2f}ms "
        f"max={max(samples_ms):.2f}ms "
        f"mean={statistics.mean(samples_ms):.2f}ms"
    )


def _bench_http_get(base_url: str, path: str, *, total: int, concurrency: int) -> None:
    def _one(_idx: int) -> tuple[bool, float]:
        t0 = time.perf_counter()
        try:
            with httpx2.Client(base_url=base_url, timeout=10.0) as client:
                r = client.get(path)
                ok = 200 <= r.status_code < 400
        except Exception:
            ok = False
        return ok, (time.perf_counter() - t0) * 1000.0

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        results = list(pool.map(_one, range(total)))
    ok_samples = [ms for ok, ms in results if ok]
    errors = sum(1 for ok, _ in results if not ok)
    _summarize(f"HTTP GET {path} (c={concurrency})", ok_samples, errors)


async def _bench_mcp_init(base_url: str, token: str, *, total: int) -> None:
    from app.agent.mcp_client import AuthenticatedMCPClient

    samples: list[float] = []
    errors = 0
    mcp_url = base_url.rstrip("/") + "/mcp"
    for _ in range(total):
        t0 = time.perf_counter()
        try:
            async with AuthenticatedMCPClient(
                bearer_token=token,
                mcp_server_url=mcp_url,
            ) as client:
                await client.discover_tools()
            samples.append((time.perf_counter() - t0) * 1000.0)
        except Exception:
            errors += 1
    _summarize("MCP init+discover", samples, errors)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lightweight Twiggy Genie perf smoke test.")
    parser.add_argument("--base-url", required=True, help="Target server base URL (e.g. http://127.0.0.1:8000).")
    parser.add_argument("--requests", type=int, default=20, help="Total requests per benchmark.")
    parser.add_argument("--concurrency", type=int, default=5, help="Concurrent worker count.")
    parser.add_argument("--mcp-token-env", default=None, help="Optional env var name holding a bearer token for MCP init timing.")
    parser.add_argument("--mcp-iters", type=int, default=5, help="MCP init iterations.")
    args = parser.parse_args(argv)

    print(f"Conditions: base_url={args.base_url} requests={args.requests} concurrency={args.concurrency}")
    _bench_http_get(args.base_url, "/health", total=args.requests, concurrency=args.concurrency)
    _bench_http_get(args.base_url, "/api/restaurants?limit=10", total=args.requests, concurrency=args.concurrency)

    if args.mcp_token_env:
        tok = os.environ.get(args.mcp_token_env)
        if not tok:
            print(f"MCP init skipped: env var '{args.mcp_token_env}' is not set.")
        else:
            asyncio.run(_bench_mcp_init(args.base_url, tok, total=args.mcp_iters))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
