#!/usr/bin/env python3
"""
cost.py — Parse proxy.log and print a cost report.

Usage:
    python3 cost.py
    python3 cost.py --log /path/to/proxy.log
"""

import re
import argparse
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# Output token pricing (per 1M tokens)
OUTPUT_PRICING = {
    "deepseek-chat":                    1.10,
    "deepseek-reasoner":               16.00,
    "llama-3.3-70b-versatile":          0.79,  # groq
    "meta/llama-3.3-70b-instruct":      0.42,  # nvidia
    "claude-opus-4-7":                 75.00,
}

# Input, output, and cache-read pricing (per 1M tokens)
TOKEN_PRICING = {
    "MiniMax-M4": {"input": 0.80, "output": 3.10, "cache_read": 0.05},
    "MiniMax-M3.1-Flash": {"input": 0.15, "output": 0.60, "cache_read": 0.015},
    "MiniMax-M3": {"input": 0.30, "output": 1.20, "cache_read": 0.06},
}
M3_LONG_CONTEXT_THRESHOLD = 512_000
M3_LONG_CONTEXT_PRICING = {"input": 0.60, "output": 2.40, "cache_read": 0.12}
OPUS_PRICE = 75.00   # Claude Opus 4.7 output $/1M — reference
FALLBACK_PRICE = 1.00

# ANSI colours
GREEN  = "\033[32m"
BOLD   = "\033[1m"
DIM    = "\033[2m"
CYAN   = "\033[36m"
YELLOW = "\033[33m"
RESET  = "\033[0m"

# Log line patterns
# → deepseek-chat [complete] tools=0 | 'preview'
RE_REQUEST = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO .+: → (\S+) \[(complete|stream)\]"
)
# ← model-id [complete] stop=end_turn out_tokens=6
RE_COMPLETE_RESP = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO .+: ← (\S+) \[complete\]"
    r".*out_tokens=(\d+)(?:.*?in_tokens=(\d+))?(?:.*?cache_read_tokens=(\d+))?$"
)
# ← model-id [stream] done  (optionally: in_tokens=123 cache_read_tokens=45)
RE_STREAM_RESP = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ INFO .+: ← (\S+) \[stream\] done"
    r"(?:.*?in_tokens=(\d+))?(?:.*?cache_read_tokens=(\d+))?(?:.*?out_tokens=(\d+))?$"
)


def parse_log(log_path: Path) -> dict:
    stats: dict = {
        "first_ts": None,
        "last_ts":  None,
        "models":   defaultdict(lambda: {
            "complete": 0, "stream": 0,
            "out_tokens": 0, "in_tokens": 0, "cache_read_tokens": 0,
            "usage_records": [],
        }),
    }

    def update_ts(ts_str: str):
        ts = datetime.strptime(ts_str, "%Y-%m-%d %H:%M:%S")
        if stats["first_ts"] is None or ts < stats["first_ts"]:
            stats["first_ts"] = ts
        if stats["last_ts"] is None or ts > stats["last_ts"]:
            stats["last_ts"] = ts

    with open(log_path) as f:
        for line in f:
            line = line.rstrip()

            m = RE_COMPLETE_RESP.match(line)
            if m:
                ts_str, model, out_tok, in_tok, cache_read_tok = m.groups()
                update_ts(ts_str)
                stats["models"][model]["complete"] += 1
                stats["models"][model]["out_tokens"] += int(out_tok)
                if in_tok:
                    stats["models"][model]["in_tokens"] += int(in_tok)
                if cache_read_tok:
                    stats["models"][model]["cache_read_tokens"] += int(cache_read_tok)
                stats["models"][model]["usage_records"].append({
                    "out_tokens": int(out_tok),
                    "in_tokens": int(in_tok or 0),
                    "cache_read_tokens": int(cache_read_tok or 0),
                    "input_tokens_known": in_tok is not None,
                })
                continue

            m = RE_STREAM_RESP.match(line)
            if m:
                ts_str, model, in_tok, cache_read_tok, out_tok = m.groups()
                update_ts(ts_str)
                stats["models"][model]["stream"] += 1
                if out_tok:
                    stats["models"][model]["out_tokens"] += int(out_tok)
                if in_tok:
                    stats["models"][model]["in_tokens"] += int(in_tok)
                if cache_read_tok:
                    stats["models"][model]["cache_read_tokens"] += int(cache_read_tok)
                stats["models"][model]["usage_records"].append({
                    "out_tokens": int(out_tok or 0),
                    "in_tokens": int(in_tok or 0),
                    "cache_read_tokens": int(cache_read_tok or 0),
                    "input_tokens_known": in_tok is not None,
                })
                continue

            # Capture timestamps from any INFO line for date range
            m = RE_REQUEST.match(line)
            if m:
                update_ts(m.group(1))

    return stats


def price_for(model: str) -> float:
    if model in TOKEN_PRICING:
        return TOKEN_PRICING[model]["output"]
    if model in OUTPUT_PRICING:
        return OUTPUT_PRICING[model]
    for key, price in OUTPUT_PRICING.items():
        # Direct MiniMax prices do not describe custom IDs or gateway routes.
        if not key.startswith("MiniMax-") and key in model:
            return price
    return FALLBACK_PRICE


def estimate_cost(model: str, usage: dict) -> float:
    usage_records = usage.get("usage_records")
    if usage_records:
        return sum(estimate_cost(model, record) for record in usage_records)
    pricing = TOKEN_PRICING.get(model)
    if pricing:
        input_tokens = usage["in_tokens"]
        if model == "MiniMax-M3" and (
            input_tokens > M3_LONG_CONTEXT_THRESHOLD
            or not usage.get("input_tokens_known", True)
        ):
            pricing = M3_LONG_CONTEXT_PRICING
        cache_read_tokens = min(usage["cache_read_tokens"], input_tokens)
        uncached_input_tokens = input_tokens - cache_read_tokens
        return (
            uncached_input_tokens / 1_000_000 * pricing["input"]
            + cache_read_tokens / 1_000_000 * pricing["cache_read"]
            + usage["out_tokens"] / 1_000_000 * pricing["output"]
        )
    return usage["out_tokens"] / 1_000_000 * price_for(model)


def fmt_cost(dollars: float) -> str:
    if dollars < 0.0001:
        return f"${dollars * 1_000_000:.4f} (micro-dollars)"
    if dollars < 0.01:
        return f"${dollars:.6f}"
    return f"${dollars:.4f}"


def main():
    parser = argparse.ArgumentParser(description="Backdoor proxy cost report")
    parser.add_argument("--log", default="proxy.log", help="Path to proxy.log")
    args = parser.parse_args()

    log_path = Path(args.log)
    if not log_path.exists():
        print(f"{YELLOW}Log file not found: {log_path}{RESET}")
        return

    stats = parse_log(log_path)
    models = stats["models"]

    if not models:
        print(f"{YELLOW}No request/response lines found in {log_path}{RESET}")
        return

    total_complete = sum(v["complete"] for v in models.values())
    total_stream   = sum(v["stream"]   for v in models.values())
    total_requests = total_complete + total_stream
    total_out_tok  = sum(v["out_tokens"] for v in models.values())
    total_in_tok   = sum(v["in_tokens"]  for v in models.values())
    total_cache_read_tok = sum(v["cache_read_tokens"] for v in models.values())
    has_in_tokens  = total_in_tok > 0

    actual_cost = sum(
        estimate_cost(model, v)
        for model, v in models.items()
    )
    opus_cost = total_out_tok / 1_000_000 * OPUS_PRICE
    multiplier = (opus_cost / actual_cost) if actual_cost > 0 else float("inf")

    date_range = "unknown"
    if stats["first_ts"] and stats["last_ts"]:
        if stats["first_ts"].date() == stats["last_ts"].date():
            date_range = stats["first_ts"].strftime("%Y-%m-%d")
        else:
            date_range = (f"{stats['first_ts'].strftime('%Y-%m-%d')} → "
                          f"{stats['last_ts'].strftime('%Y-%m-%d')}")

    G, B, D, C, Y, R = GREEN, BOLD, DIM, CYAN, YELLOW, RESET

    print()
    print(f"{G}{B}╔══════════════════════════════════════════╗{R}")
    print(f"{G}{B}║        BACKDOOR  —  COST  REPORT         ║{R}")
    print(f"{G}{B}╚══════════════════════════════════════════╝{R}")
    print(f"  {D}Date range:{R}  {date_range}")
    print()
    print(f"  {B}Requests{R}")
    print(f"    Complete  {C}{total_complete:>6}{R}")
    print(f"    Stream    {C}{total_stream:>6}{R}")
    print(f"    Total     {C}{total_requests:>6}{R}")
    print()
    print(f"  {B}Per-model breakdown{R}")
    for model, v in sorted(models.items()):
        cost = estimate_cost(model, v)
        print(f"    {G}{model}{R}")
        token_details = f"out_tokens: {v['out_tokens']:,}"
        if v["in_tokens"]:
            token_details += f" | in_tokens: {v['in_tokens']:,}"
        if v["cache_read_tokens"]:
            token_details += f" | cache_read_tokens: {v['cache_read_tokens']:,}"
        print(f"      requests: {v['complete']} complete + {v['stream']} stream  "
              f"| {token_details}  | est. cost: {fmt_cost(cost)}")
    print()
    print(f"  {B}Tokens tracked{R}")
    print(f"    Output tokens  {C}{total_out_tok:>10,}{R}")
    if has_in_tokens:
        print(f"    Input tokens   {C}{total_in_tok:>10,}{R}")
    if total_cache_read_tok:
        print(f"    Cache reads    {C}{total_cache_read_tok:>10,}{R}")
    print()
    print(f"  {B}Cost estimate{R}")
    print(f"    Current provider   {G}{B}{fmt_cost(actual_cost)}{R}")
    print(f"    Claude Opus 4.7    {Y}{fmt_cost(opus_cost)}{R}")
    if actual_cost > 0:
        print(f"    Savings            {G}{B}{multiplier:.0f}x cheaper{R}  than Opus 4.7")
    print()
    print(f"  {D}⚠  Older log entries may omit input, output, and cache-read tokens.{R}")
    if not has_in_tokens:
        print(f"  {D}   Costs shown are output-only — true spend is higher.{R}")
    print()


if __name__ == "__main__":
    main()
