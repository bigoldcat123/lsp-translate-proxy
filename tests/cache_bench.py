"""Run with python3 -B tests/cache_bench.py after cargo build --release."""
import math
import re
from statistics import median

import lsp
from translation import Translation

SAMPLES = 30
BLOCKS = 12


def measure(case, label, expected):
    start = len(case.api.calls)
    for sample in range(SAMPLES):
        document = "\n\n".join(
            f"Read the documentation for example {sample} in chapter {n}."
            for n in range(BLOCKS)
        )
        case.send(lsp.frame(method="mock/document", params={"text": document}))
        case.hover(sample)
        result = document if label == "cold" else "第一段。" + "\n\n第二段。" * (BLOCKS - 1)
        case.assertEqual(case.content(sample), result)
    if label == "cold":
        # Wait outside the measured hovers before replaying the same samples.
        case.settled(SAMPLES * BLOCKS, expected)
    calls = len(case.api.calls) - start
    case.assertEqual(calls, expected)
    return label, calls


def report(logs, groups):
    latencies = [int(v) / 1000 for v in re.findall(r"processing_us=(\d+)", logs)]
    counts = [(int(m), int(s)) for m, s in re.findall(r"memory=(\d+) sqlite=(\d+)", logs)]
    assert len(latencies) == len(counts) == len(groups) * SAMPLES
    for i, (label, calls) in enumerate(groups):
        group = slice(i * SAMPLES, (i + 1) * SAMPLES)
        times = sorted(latencies[group])
        hits = sum(m + s for m, s in counts[group])
        p95 = times[math.ceil(0.95 * SAMPLES) - 1]
        print(f"{label:8} p50={median(times):.3f}ms p95={p95:.3f}ms "
              f"hits={hits}/{SAMPLES * BLOCKS} requests={calls}")
        expected = {"cold": (0, 0), "memory": (BLOCKS, 0), "sqlite": (0, BLOCKS)}
        assert all(row == expected[label] for row in counts[group])


def benchmark():
    lsp.PROXY = lsp.ROOT / "target/release" / lsp.PROXY.name
    case = Translation()
    try:
        case.setUp()
        case.launch(LSP_TRANSLATE_SCOPE="all")
        cold = measure(case, "cold", 2 * SAMPLES)
        hot = measure(case, "memory", 0)
        case.finish_session()
        report(case.logs(), [cold, hot])
        case.launch(LSP_TRANSLATE_SCOPE="all")
        disk = measure(case, "sqlite", 0)
        case.finish_session()
        report(case.logs(), [disk])
    finally:
        case.doCleanups()


if __name__ == "__main__":
    benchmark()
