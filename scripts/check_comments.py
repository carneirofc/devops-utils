"""Fail when Python files gain comments beyond the recorded baseline."""

import argparse
import io
import json
import re
import subprocess
import sys
import tokenize
from pathlib import Path

BASELINE = Path(__file__).with_name("comment_baseline.json")
DIRECTIVE = re.compile(
    r"#\s*(noqa|type:\s*ignore|ty:\s*ignore|pyright:|mypy:|pragma:|fmt:|ruff:|isort:|nosec|pylint:|SPDX-|-\*-)"
)
SCRIPT_METADATA = re.compile(r"(?m)^# /// \w+$\n(?:^#(?: .*)?$\n)+?^# ///$")


def tracked_python_files() -> list[str]:
    listing = subprocess.run(
        ["git", "ls-files", "-co", "--exclude-standard", "-z", "*.py"],
        check=True,
        capture_output=True,
        text=True,
    )
    return sorted(
        path for path in listing.stdout.split("\0") if path and Path(path).is_file()
    )


def metadata_lines(source: str) -> set[int]:
    lines: set[int] = set()
    for block in SCRIPT_METADATA.finditer(source):
        first = source.count("\n", 0, block.start()) + 1
        lines.update(range(first, first + block.group().count("\n") + 1))
    return lines


def comments(path: str) -> list[tuple[int, str]]:
    with tokenize.open(path) as handle:
        source = handle.read()
    skipped = metadata_lines(source)
    return [
        (token.start[0], token.string)
        for token in tokenize.generate_tokens(io.StringIO(source).readline)
        if token.type == tokenize.COMMENT
        and token.start[0] not in skipped
        and not (token.start[0] == 1 and token.string.startswith("#!"))
        and not DIRECTIVE.match(token.string)
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update", action="store_true", help="record current counts as the baseline"
    )
    update = parser.parse_args().update

    found = {path: comments(path) for path in tracked_python_files()}
    counts = {path: len(items) for path, items in found.items() if items}
    if update:
        BASELINE.write_text(
            json.dumps(counts, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return 0

    baseline: dict[str, int] = json.loads(BASELINE.read_text(encoding="utf-8"))
    failed = False
    for path, count in counts.items():
        allowed = baseline.get(path, 0)
        if count <= allowed:
            continue
        failed = True
        print(
            f"{path}: {count} comments, {allowed} allowed. Rename or restructure instead."
        )
        for line, text in found[path]:
            print(f"  {path}:{line}: {text}")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
