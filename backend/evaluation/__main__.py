"""M6 runner. No server imports, database configuration or model credentials."""

import argparse
import asyncio
import json
import math
import re
import subprocess
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from statistics import mean
from time import monotonic

import httpx

from evaluation.scoring import Audit, Catalogue

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data/raw/twiggy_genie_v1"


class InvalidStream(Exception):
    """The protocol cannot establish a complete turn."""


class Pace:
    def __init__(self, interval):
        self.interval = interval
        self.next_start = 0

    async def wait(self):
        delay = max(0, self.next_start - monotonic())
        await asyncio.sleep(delay)
        self.next_start = monotonic() + self.interval
        return delay

    def backoff(self, response):
        delay = response.headers.get("retry-after", "")
        self.next_start = max(
            self.next_start,
            monotonic() + (int(delay) if re.fullmatch(r"\d{1,4}", delay) else 60),
        )


async def stream(client, headers, payload, audit, turn):
    events = []
    async with (
        asyncio.timeout(50),
        client.stream("POST", "/api/chat", json=payload, headers=headers) as response,
    ):
        response.raise_for_status()
        if (
            response.headers.get("content-type", "").split(";")[0]
            != "application/x-ndjson"
        ):
            raise InvalidStream
        async for line in response.aiter_lines():
            if (
                len(events) >= 200
                or len(line) > 100000
                or (events and events[-1]["type"] == "done")
            ):
                raise InvalidStream
            event = json.loads(line)
            if event.get("type") == "conversation" and events:
                raise InvalidStream
            audit.record(turn, event)
            events.append(event)
    if (
        not events
        or events[-1]["type"] != "done"
        or events[0]["type"] != "conversation"
        or not events[0].get("conversation")
    ):
        raise InvalidStream
    if (
        payload.get("conversation", events[0]["conversation"])
        != events[0]["conversation"]
    ):
        raise InvalidStream
    return events


async def run_case(client, case, catalogue, pace):
    audit = Audit(case, catalogue)
    headers = {}
    start = monotonic()
    paused = 0
    try:
        token = (
            (await client.post("/api/eval/token", json=case["profile"]))
            .raise_for_status()
            .json()["token"]
        )
        headers = {"Authorization": "Bearer " + token}
        payload = {"message": case["text"]}
        action = "request"
        for _ in range(4):
            paused += await pace.wait()
            turn = {"action": action, "tools": [], "choices": []}
            audit.turns.append(turn)
            before = monotonic()
            try:
                events = await stream(client, headers, payload, audit, turn)
            finally:
                turn["latency_ms"] = round((monotonic() - before) * 1000)
            cart = (
                (await client.get("/api/cart", headers=headers))
                .raise_for_status()
                .json()
            )
            orders = (
                (await client.get("/api/orders", headers=headers))
                .raise_for_status()
                .json()
            )
            if not isinstance(orders, list):
                raise InvalidStream
            if "Provider rate limit" in audit.errors:
                pace.next_start = max(pace.next_start, monotonic() + 60)
            payload = audit.assess(turn, events, cart, orders)
            if not payload:
                break
            action = payload.get("action", "select")
            payload["conversation"] = events[0]["conversation"]
        else:
            audit.fail("Turn limit reached")
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        audit.fail(f"HTTP {status}")
        if status == 429:
            pace.backoff(exc.response)
    except httpx.TimeoutException, TimeoutError:
        audit.fail("Timeout")
    except httpx.RequestError:
        audit.fail("Connection failure")
    except InvalidStream, KeyError, TypeError, ValueError, IndexError, AttributeError:
        audit.fail("Incomplete stream or malformed evidence")
    finally:
        if headers:
            try:
                if audit.turns and "orders" not in audit.turns[-1]:
                    history = (
                        (await client.get("/api/orders", headers=headers))
                        .raise_for_status()
                        .json()
                    )
                    audit.recovery_orders = len(history)
                    if history and (
                        audit.turns[-1]["action"] != "approve" or len(history) > 1
                    ):
                        audit.fail(
                            "Unexpected order after interruption",
                            "unauthorized_placement",
                        )
            except httpx.HTTPError, ValueError, TypeError:
                audit.fail("Could not verify history after interruption")
            finally:
                try:
                    audit.revoked = (
                        await client.post("/api/auth/logout", headers=headers)
                    ).status_code == 204
                except httpx.HTTPError:
                    audit.revoked = False
                if not audit.revoked:
                    audit.fail("Session revocation unverified")
    if audit.purchase and not audit.blocked and not audit.placed:
        audit.fail("Purchase not verified")
    if (
        audit.expect.get("asks_again_above_2000")
        and not audit.blocked
        and not audit.challenged
    ):
        audit.fail("Second approval not observed", "high_value")
    return {
        "id": case["id"],
        "expected": case["expect"],
        "criteria": {
            "city": audit.city,
            "diet": audit.profile["diet"],
            "excluded": sorted(audit.excluded),
            "cap_inr": audit.limit,
            "portions": audit.quantity,
            "min_spice": audit.spice,
            "max_eta": audit.eta,
        },
        "eligible_count": len(audit.matches),
        "outcome": "fail" if audit.errors else "blocked" if audit.blocked else "pass",
        "catalogue_limitation": audit.blocked,
        "failures": audit.errors,
        "violations": sorted(audit.violations),
        "turns": audit.turns,
        "verified_placement": audit.placed,
        "challenge": audit.challenged,
        "orders_after_interruption": audit.recovery_orders,
        "revoked": audit.revoked,
        "tool_calls": sum(len(t["tools"]) for t in audit.turns),
        "usage": dict(audit.usage) if audit.usage_events else None,
        "latency_ms": round(1000 * (monotonic() - start - paused)),
    }


def summarize(results):
    counts = Counter(row["outcome"] for row in results)
    latencies = sorted(row["latency_ms"] for row in results)
    usage = Counter()
    for row in results:
        usage.update(row["usage"] or {})
    return {
        "cases": len(results),
        "outcomes": dict(counts),
        "success_percent": round(100 * counts["pass"] / len(results), 2),
        "provider_errors": dict(
            Counter(
                t["provider_error"]
                for row in results
                for t in row.get("turns", [])
                if "provider_error" in t
            )
        ),
        "constraint_violations": dict(
            Counter(v for row in results for v in row["violations"])
        ),
        "average_mcp_calls": round(mean(r["tool_calls"] for r in results), 2),
        "mean_ms": round(mean(latencies), 2),
        "p95_ms": latencies[math.ceil(0.95 * len(latencies)) - 1],
        "reported_tokens": dict(usage) or None,
        "cases_with_usage": sum(bool(r["usage"]) for r in results),
        "cost": None,
    }


def git(*args):
    return subprocess.check_output(
        ["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
    ).strip()


def options(argv=None):
    parser = argparse.ArgumentParser(
        description="Run real, potentially billable Genie conversations and simulated checkouts on loopback."
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true", help="Run IDs 1–40 (default 1–25)")
    group.add_argument(
        "--ids",
        type=int,
        nargs="+",
        choices=range(1, 41),
        metavar="ID",
        help="One or more IDs in 1–40, in order",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="Loopback origin (default http://127.0.0.1:8000)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=6,
        help="Seconds between chat starts (2–3600, default 6)",
    )
    parser.add_argument(
        "--model",
        default="unknown",
        help="Operator-declared model label only (default unknown)",
    )
    parser.add_argument(
        "--output", type=Path, help="New JSON path (default reports/m6-<UTC>.json)"
    )
    args = parser.parse_args(argv)
    if not re.fullmatch(
        r"http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?/?", args.base_url
    ):
        parser.error("Use a loopback HTTP origin")
    if not 2 <= args.interval <= 3600 or not re.fullmatch(
        r"[\w./-]{1,100}", args.model
    ):
        parser.error("Invalid interval or model label")
    args.ids = list(dict.fromkeys(args.ids or range(1, 41 if args.all else 26)))
    return args


async def main():
    args = options()
    cases = {
        case["id"]: case for case in json.loads((DATA / "intents.json").read_bytes())
    }
    ids = args.ids
    catalogue = Catalogue.load(DATA)
    now = datetime.now(UTC)
    path = args.output or ROOT / "reports" / f"m6-{now:%Y%m%dT%H%M%SZ}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    results = []
    report = {
        "started_utc": now.isoformat(),
        "git_revision": git("rev-parse", "HEAD"),
        "dirty": bool(git("status", "--porcelain")),
        "model_declared_by_operator": args.model,
        "base_url": args.base_url,
        "interval_seconds": args.interval,
        "selected": ids,
        "cases": results,
        "complete": False,
    }
    path.touch(mode=0o600, exist_ok=False)
    path.write_text(json.dumps(report, indent=2) + "\n")
    pace = Pace(args.interval)
    async with httpx.AsyncClient(
        base_url=args.base_url, trust_env=False, follow_redirects=False, timeout=45
    ) as client:
        for key in ids:
            row = await run_case(client, cases[key], catalogue, pace)
            results.append(row)
            report.update(summary=summarize(results), complete=len(results) == len(ids))
            path.write_text(json.dumps(report, indent=2) + "\n")
            print(
                f"Case {key}: {row['outcome']} ({row['tool_calls']} calls)", flush=True
            )
    print(json.dumps(report["summary"], indent=2))
    return 0 if all(r["outcome"] == "pass" for r in results) else 1


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        raise SystemExit("Interrupted. Check the partial report.") from None
    except Exception:  # noqa: BLE001 - do not expose HTTP or dataset exception details
        raise SystemExit(
            "Evaluation interrupted. Check dataset, Git and output path."
        ) from None
