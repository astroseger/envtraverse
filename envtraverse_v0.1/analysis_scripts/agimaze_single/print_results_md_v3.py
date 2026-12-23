#!/usr/bin/env python3
"""Refresh AGI Maze analysis and report non-training RHAE70 and cost tokens in millions."""
from __future__ import annotations

import argparse
from pathlib import Path
from statistics import fmean
import subprocess
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from analysis_scripts.agimaze_single.print_results_md_v2 import (
    ANALYSIS_PATH,
    COST_TOKENS_FILENAME,
    RESULTS_FILENAME,
    LabyrinthResult,
    load_results,
    load_total_cost_tokens,
    markdown_cell,
    order_results,
    solved_tiers,
)


def rhae70(result: LabyrinthResult) -> float:
    """Return the unrounded score in [0, 1] using the replay-confirmed x5 outcome."""
    if not result.solved:
        return 0.0
    baseline = 0.7 * result.max_steps
    if result.steps <= baseline:
        return 1.0
    return (baseline / result.steps) ** 2


def render_markdown(results: list[LabyrinthResult]) -> str:
    headers = ("name", "steps/max_steps", "x5/x2/x1 solved", "RHAE70")
    scores = [rhae70(result) for result in results]
    tiers = [solved_tiers(result) for result in results]
    rows = [
        (markdown_cell(result.name), f"{result.steps}/{result.max_steps}",
         "/".join(map(str, flags)), f"{score:.2%}")
        for result, flags, score in zip(results, tiers, scores)
    ]
    widths = [max(map(len, column)) for column in zip(headers, *rows)]
    separators = ["-" * widths[0], *("-" * (width - 1) + ":" for width in widths[1:])]
    lines = [
        "RHAE70 gives 0% for unsolved labyrinths and 100% for solutions using at most "
        "`0.7 * max_steps` steps. Longer solutions score `100 * (0.7 * max_steps / steps) ** 2` "
        "percent. Higher is better.",
        "",
        "| " + " | ".join(header.ljust(width) for header, width in zip(headers, widths)) + " |",
        "| " + " | ".join(separators) + " |",
    ]
    for name, steps, flags, score in rows:
        lines.append(
            f"| {name:<{widths[0]}} | {steps:>{widths[1]}} "
            f"| {flags:>{widths[2]}} | {score:>{widths[3]}} |"
        )

    lines.append("")
    for index, tier in enumerate(("x5", "x2", "x1")):
        solved = sum(flags[index] for flags in tiers)
        lines.append(f"{tier} solved: {solved}/{len(results)}")
    average = fmean(scores) if scores else 0.0
    lines.append(f"average RHAE70: {average:.2%}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_folder", type=Path, help="Run directory containing <alias>/server/server.log and per-game agent logs")
    args = parser.parse_args(argv)
    try:
        run_folder = args.run_folder.expanduser().resolve()
        # Always refresh and keep extractor and replay progress off Markdown stdout.
        subprocess.run([sys.executable, str(ANALYSIS_PATH), str(run_folder)], check=True, stdout=sys.stderr)
        results = load_results(run_folder / RESULTS_FILENAME)
        total_cost_tokens = load_total_cost_tokens(run_folder / COST_TOKENS_FILENAME, {result.name for result in results})
        output = render_markdown(order_results(results)) + f"\ntotal cost tokens (M): {total_cost_tokens / 1_000_000:,.2f}"
    except subprocess.CalledProcessError as exc:
        print("Error: analysis failed; no report was generated.", file=sys.stderr)
        return exc.returncode if exc.returncode > 0 else 1
    except (OSError, UnicodeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
