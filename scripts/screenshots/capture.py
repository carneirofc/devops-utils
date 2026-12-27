"""Render the README screenshots from real CLI runs on invented data.

Every picture shows what the commands printed in a pseudo-terminal; only the
window frame is added. Azure DevOps is a local mock, so no account is needed.

Needs the ``azure`` and ``tui`` extras, and bat, jq, column, chromium, magick
and exiftool on the PATH::

    uv run --all-extras python scripts/screenshots/capture.py
"""

import argparse
import fcntl
import html
import io
import os
import pty
import shutil
import struct
import subprocess
import sys
import termios
from dataclasses import dataclass
from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory

from mock_azure import serve
from rich.console import Console
from rich.terminal_theme import TerminalTheme
from rich.text import Text

HERE = Path(__file__).parent
GALLERY = HERE.parents[1] / "docs" / "screenshots"
FIXTURES = ("shop.yml", "plan.yml")
MAX_LINES = {14: 34, 15: 31}
PROMPT = "\x1b[1;32m$\x1b[0m "

PALETTE = TerminalTheme(
    (30, 30, 46),
    (205, 214, 244),
    [
        (69, 71, 90),
        (243, 139, 168),
        (166, 227, 161),
        (249, 226, 175),
        (137, 180, 250),
        (245, 194, 231),
        (148, 226, 213),
        (186, 194, 222),
    ],
    [
        (127, 132, 156),
        (243, 139, 168),
        (166, 227, 161),
        (249, 226, 175),
        (137, 180, 250),
        (245, 194, 231),
        (148, 226, 213),
        (205, 214, 244),
    ],
)


@dataclass(frozen=True)
class Command:
    line: str
    typed: str = ""


@dataclass(frozen=True)
class Pane:
    title: str
    columns: int
    commands: tuple[Command, ...]


@dataclass(frozen=True)
class Shot:
    name: str
    font_size: int
    panes: tuple[Pane, ...]


SHOTS = (
    Shot(
        "sanitize",
        14,
        (
            Pane("Before", 66, (Command("bat -p shop.yml"),)),
            Pane(
                "After",
                66,
                (Command("devops-utils sanitize shop.yml -o - | bat -pl yaml"),),
            ),
        ),
    ),
    Shot(
        "build-digest",
        14,
        (
            Pane(
                "Why did the last build on main fail?",
                140,
                (
                    Command(
                        "devops-utils azdo digest build "
                        '--project "Contoso Shop" --branch main | jq'
                    ),
                ),
            ),
        ),
    ),
    Shot(
        "backlog",
        15,
        (
            Pane(
                "The state of the backlog",
                128,
                (
                    Command(
                        'devops-utils azdo digest backlog --project "Contoso Shop" \\\n'
                        "    | jq '{by_state, by_assignee}'"
                    ),
                    Command(
                        'devops-utils azdo digest backlog --project "Contoso Shop" \\\n'
                        "    | jq -r '.rows[] | @tsv' \\\n"
                        "    | column -t -s $'\\t' -N ID,TYPE,STATE,ASSIGNEE,TITLE"
                    ),
                ),
            ),
        ),
    ),
    Shot(
        "plan-approval",
        14,
        (
            Pane(
                "One review before a whole plan is applied",
                140,
                (Command("devops-utils azdo apply plan.yml", typed="y\n"),),
            ),
        ),
    ),
)


def run_in_terminal(
    command: Command, columns: int, cwd: Path, env: dict[str, str]
) -> str:
    """Run one command in a pseudo-terminal and return exactly what it showed."""
    ours, theirs = pty.openpty()
    fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 50, columns, 0, 0))
    process = subprocess.Popen(
        ["bash", "-o", "pipefail", "-c", command.line],
        cwd=cwd,
        env=env,
        stdin=theirs,
        stdout=theirs,
        stderr=theirs,
        start_new_session=True,
    )
    os.close(theirs)
    shown = bytearray()
    unsent = command.typed
    while chunk := _read(ours):
        shown += chunk
        if unsent and shown.rstrip().endswith(b"[y/N]:"):
            os.write(ours, unsent.encode())
            unsent = ""
    os.close(ours)
    if process.wait() != 0:
        raise RuntimeError(f"{command.line!r} failed:\n{shown.decode()}")
    return shown.decode().replace("\r\n", "\n").rstrip("\n")


def _read(descriptor: int) -> bytes:
    try:
        return os.read(descriptor, 65536)
    except OSError:
        return b""


def pane_html(pane: Pane, max_lines: int, cwd: Path, env: dict[str, str]) -> str:
    shown = "\n\n".join(
        f"{PROMPT}{command.line}\n{run_in_terminal(command, pane.columns, cwd, env)}"
        for command in pane.commands
    )
    lines = [
        row
        for line in Text.from_ansi(shown).split("\n", allow_blank=True)
        for row in (
            line.divide(range(pane.columns, len(line), pane.columns))
            if line
            else [line]
        )
    ]
    if len(lines) > max_lines:
        raise RuntimeError(f"{pane.title!r} has {len(lines)} lines, {max_lines} fit")
    console = Console(
        record=True, width=pane.columns, file=io.StringIO(), color_system="truecolor"
    )
    console.print(Text("\n").join(lines), soft_wrap=True)
    body = console.export_html(theme=PALETTE, code_format="{code}", inline_styles=True)
    return (
        f"<section><header><i></i><i></i><i></i><h1>{html.escape(pane.title)}</h1>"
        f"</header><pre>{body}</pre></section>"
    )


def photograph(page: Path, picture: Path, env: dict[str, str]) -> None:
    subprocess.run(
        [
            "chromium",
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            "--force-device-scale-factor=2",
            "--window-size=1280,800",
            f"--user-data-dir={page.parent / 'chromium'}",
            f"--screenshot={picture}",
            page.as_uri(),
        ],
        check=True,
        capture_output=True,
        env=env,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Render the README screenshots.")
    parser.add_argument("--png-dir", type=Path, help="also keep lossless PNGs here")
    png_dir: Path | None = parser.parse_args().png_dir

    template = Template((HERE / "frame.html").read_text(encoding="utf-8"))
    GALLERY.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as scratch, serve() as org_url:
        home = Path(scratch)
        for fixture in FIXTURES:
            shutil.copy(HERE / fixture, home)
        env = {
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "HOME": scratch,
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "BAT_THEME": "Catppuccin Mocha",
            "AZURE_DEVOPS_ORG_URL": org_url,
            "AZURE_DEVOPS_TOKEN": "invented",
        }
        for shot in SHOTS:
            panes = [
                pane_html(pane, MAX_LINES[shot.font_size], home, env)
                for pane in shot.panes
            ]
            page = home / f"{shot.name}.html"
            page.write_text(
                template.substitute(
                    font_size=f"{shot.font_size}px", panes="".join(panes)
                ),
                encoding="utf-8",
            )
            png = page.with_suffix(".png")
            photograph(page, png, env)
            webp = GALLERY / f"{shot.name}.webp"
            subprocess.run(["magick", png, "-quality", "88", webp], check=True)
            for picture in (png, webp):
                subprocess.run(
                    ["exiftool", "-q", "-all=", "-overwrite_original", picture],
                    check=True,
                )
            if png_dir:
                png_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy(png, png_dir)


if __name__ == "__main__":
    main()
