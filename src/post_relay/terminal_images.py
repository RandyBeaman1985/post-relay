from __future__ import annotations

import base64
import io
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Optional, Sequence, TextIO

from PIL import Image


TRUTHY_VALUES = {"1", "true", "yes", "on"}
MAX_INLINE_WIDTH_PX = 1024
KITTY_CHUNK_SIZE = 4096


@dataclass(frozen=True)
class TerminalImageSupport:
    supported: bool
    protocol: Optional[str]
    reason: Optional[str]
    warnings: list[str]


def detect_terminal_image_support(
    *,
    stream: Optional[TextIO] = None,
    env: Optional[Mapping[str, str]] = None,
    no_inline: bool = False,
) -> TerminalImageSupport:
    active_stream = stream or sys.stdout
    active_env = dict(os.environ if env is None else env)

    if not _is_tty(active_stream):
        return TerminalImageSupport(False, None, "stdout is not a TTY", [])

    if no_inline:
        return TerminalImageSupport(False, None, "disabled by --no-inline", [])

    if _is_truthy(active_env.get("POST_RELAY_NO_INLINE")):
        return TerminalImageSupport(False, None, "disabled by POST_RELAY_NO_INLINE", [])

    if active_env.get("TMUX"):
        return TerminalImageSupport(
            False,
            None,
            "tmux passthrough is not configured",
            ["tmux detected; inline previews disabled. Enable `set -g allow-passthrough on` or run outside tmux."],
        )

    protocol: Optional[str] = None
    term_program = (active_env.get("TERM_PROGRAM") or "").lower()
    if term_program == "iterm.app" or active_env.get("WEZTERM_PANE"):
        protocol = "iterm"
    elif term_program == "ghostty" or active_env.get("KITTY_WINDOW_ID"):
        protocol = "kitty"

    if protocol is None:
        return TerminalImageSupport(False, None, "no supported terminal image protocol detected", [])

    warnings: list[str] = []
    if active_env.get("SSH_CONNECTION"):
        warnings.append("SSH session detected; inline previews may render slowly.")
    return TerminalImageSupport(True, protocol, None, warnings)


def render_inline_file_paths(
    paths: Sequence[str | Path],
    *,
    stream: Optional[TextIO] = None,
    env: Optional[Mapping[str, str]] = None,
    no_inline: bool = False,
) -> list[str]:
    active_stream = stream or sys.stdout
    support = detect_terminal_image_support(stream=active_stream, env=env, no_inline=no_inline)
    if not support.supported:
        return support.warnings

    notes = list(support.warnings)
    seen_paths: set[str] = set()
    for raw_path in paths:
        path = Path(raw_path)
        path_string = path.as_posix()
        if path_string in seen_paths or not path.is_file():
            continue
        seen_paths.add(path_string)
        payload = _png_payload(path)
        if payload is None:
            continue
        escape_sequence = _build_escape_sequence(support.protocol, payload)
        active_stream.write(escape_sequence)
        active_stream.write("\n")
        active_stream.flush()
        notes.append(f"Inline preview source: {path_string}")
    return notes


def _build_escape_sequence(protocol: Optional[str], payload: str) -> str:
    if protocol == "kitty":
        return _kitty_escape_sequence(payload)
    return f"\033]1337;File=inline=1:{payload}\a"


def _kitty_escape_sequence(payload: str) -> str:
    chunks = [payload[index:index + KITTY_CHUNK_SIZE] for index in range(0, len(payload), KITTY_CHUNK_SIZE)]
    if not chunks:
        chunks = [""]
    parts: list[str] = []
    for index, chunk in enumerate(chunks):
        more = 1 if index < len(chunks) - 1 else 0
        parts.append(f"\033_Gf=100,a=T,t=d,m={more};{chunk}\033\\")
    return "".join(parts)


def _png_payload(path: Path) -> Optional[str]:
    try:
        with Image.open(path) as image:
            prepared = image.convert("RGBA")
            if prepared.width > MAX_INLINE_WIDTH_PX:
                height = max(1, int(round(prepared.height * (MAX_INLINE_WIDTH_PX / prepared.width))))
                prepared = prepared.resize((MAX_INLINE_WIDTH_PX, height), Image.Resampling.LANCZOS)
            buffer = io.BytesIO()
            prepared.save(buffer, format="PNG", optimize=True)
    except OSError:
        return None
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def _is_tty(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    if callable(isatty):
        try:
            return bool(isatty())
        except OSError:
            return False
    return False


def _is_truthy(value: Optional[str]) -> bool:
    return (value or "").strip().lower() in TRUTHY_VALUES
