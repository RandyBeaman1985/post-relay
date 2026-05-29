from __future__ import annotations

from pathlib import Path

from PIL import Image

from post_relay.terminal_images import detect_terminal_image_support, render_inline_file_paths


class _FakeStream:
    def __init__(self, *, tty: bool) -> None:
        self._tty = tty
        self.parts: list[str] = []

    def isatty(self) -> bool:
        return self._tty

    def write(self, value: str) -> int:
        self.parts.append(value)
        return len(value)

    def flush(self) -> None:
        return None

    def getvalue(self) -> str:
        return "".join(self.parts)


def _write_png(path: Path, *, size: tuple[int, int] = (120, 80), color: str = "red") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color=color).save(path, format="PNG")


def test_detect_terminal_image_support_rejects_non_tty() -> None:
    support = detect_terminal_image_support(
        stream=_FakeStream(tty=False),
        env={"TERM_PROGRAM": "iTerm.app"},
    )

    assert support.supported is False
    assert support.protocol is None
    assert support.reason == "stdout is not a TTY"


def test_detect_terminal_image_support_honors_env_override() -> None:
    support = detect_terminal_image_support(
        stream=_FakeStream(tty=True),
        env={"TERM_PROGRAM": "iTerm.app", "POST_RELAY_NO_INLINE": "1"},
    )

    assert support.supported is False
    assert support.reason == "disabled by POST_RELAY_NO_INLINE"


def test_detect_terminal_image_support_reports_tmux_warning() -> None:
    support = detect_terminal_image_support(
        stream=_FakeStream(tty=True),
        env={"TERM_PROGRAM": "iTerm.app", "TMUX": "/tmp/tmux-123/default,1,0"},
    )

    assert support.supported is False
    assert "tmux detected" in support.warnings[0].lower()


def test_render_inline_file_paths_emits_iterm_escape_sequence(tmp_path: Path) -> None:
    image_path = tmp_path / "contact-sheet-select.png"
    _write_png(image_path)
    stream = _FakeStream(tty=True)

    notes = render_inline_file_paths(
        [image_path.as_posix()],
        stream=stream,
        env={"TERM_PROGRAM": "iTerm.app"},
    )

    assert "\x1b]1337;File=inline=1" in stream.getvalue()
    assert notes == [f"Inline preview source: {image_path.as_posix()}"]


def test_render_inline_file_paths_warns_for_ssh_but_still_renders(tmp_path: Path) -> None:
    image_path = tmp_path / "contact-sheet-select.png"
    _write_png(image_path)
    stream = _FakeStream(tty=True)

    notes = render_inline_file_paths(
        [image_path.as_posix()],
        stream=stream,
        env={"TERM_PROGRAM": "iTerm.app", "SSH_CONNECTION": "1 2 3 4"},
    )

    assert "\x1b]1337;File=inline=1" in stream.getvalue()
    assert any("ssh session detected" in note.lower() for note in notes)
    assert any(image_path.as_posix() in note for note in notes)
