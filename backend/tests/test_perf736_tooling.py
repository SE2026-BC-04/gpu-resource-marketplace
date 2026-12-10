"""Bridge the dependency-free PERF-736 tooling contract suite into Compose CI."""

from pathlib import Path
import shutil
import subprocess


def test_perf736_tooling_contracts() -> None:
    node = shutil.which("node")
    assert node is not None, "Node.js is required to verify the PERF-736 runner contract"
    repository = Path(__file__).resolve().parents[2]
    suites = [
        repository / "benchmarks" / "perf736" / "tests" / "tooling.test.mjs",
        repository / "benchmarks" / "perf736" / "tests" / "campaign-analysis.test.mjs",
    ]
    subprocess.run([node, "--test", *(str(suite) for suite in suites)], cwd=repository, check=True, timeout=60)
