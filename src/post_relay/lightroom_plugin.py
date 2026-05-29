from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import os
import shutil
import sys


PLUGIN_BUNDLE_NAME = "post-relay.lrdevplugin"
REQUIRED_PLUGIN_FILES = (
    "Info.lua",
    "PostRelayPublishServiceProvider.lua",
    "PostRelayPublishSettings.lua",
    "PostRelayHttp.lua",
)
INFO_MARKERS = (
    'LrPluginName = "Post Relay"',
    'LrSdkMinimumVersion = 12.0',
    'LrExportServiceProvider = {',
    'file = "PostRelayPublishServiceProvider.lua"',
)
PROVIDER_MARKERS = (
    'propertyTable.serverUrl = propertyTable.serverUrl or "http://localhost:8765"',
    'propertyTable.apiKey = propertyTable.apiKey or ""',
    'HANDSHAKE_PROTOCOL_VERSION = 1',
    '"/lightroom/handshake"',
    '"/lightroom/ingest"',
)
SETTINGS_MARKERS = (
    'title = "Post Relay"',
    'Configure the local daemon URL and API key.',
)
HTTP_MARKERS = (
    "LrHttp.post",
    "LrJson.encode",
    'headers["Content-Type"] = "application/json"',
)


@dataclass(frozen=True)
class LightroomPluginValidationReport:
    plugin_root: Path
    errors: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_text(self) -> str:
        if self.ok:
            return (
                f"Lightroom plugin bundle valid: {self.plugin_root.as_posix()}\n"
                "Ready to install with `post-relay lightroom install-plugin`."
            )
        lines = [f"Lightroom plugin bundle invalid: {self.plugin_root.as_posix()}"]
        lines.extend(f"- {error}" for error in self.errors)
        return "\n".join(lines)

    def to_payload(self) -> dict[str, object]:
        return {
            "plugin_root": self.plugin_root.as_posix(),
            "basic_validation_passed": self.ok,
            "errors": list(self.errors),
        }


def plugin_source_root() -> Path:
    return Path(__file__).resolve().parents[2] / "lightroom-plugin" / PLUGIN_BUNDLE_NAME


def default_lightroom_modules_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Adobe" / "Lightroom" / "Modules"
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return appdata / "Adobe" / "Lightroom" / "Modules"
    return Path.home() / ".lightroom" / "Modules"


def install_lightroom_plugin(*, modules_dir: Path | None = None) -> Path:
    destination_root = (modules_dir or default_lightroom_modules_dir()).expanduser()
    destination_root.mkdir(parents=True, exist_ok=True)
    source_root = plugin_source_root()
    destination = destination_root / PLUGIN_BUNDLE_NAME
    shutil.copytree(source_root, destination, dirs_exist_ok=True)
    return destination


def uninstall_lightroom_plugin(*, modules_dir: Path | None = None) -> bool:
    destination = (modules_dir or default_lightroom_modules_dir()).expanduser() / PLUGIN_BUNDLE_NAME
    if not destination.exists():
        return False
    shutil.rmtree(destination)
    return True


def validate_lightroom_plugin_bundle() -> list[str]:
    return list(build_lightroom_plugin_validation_report().errors)


def build_lightroom_plugin_validation_report() -> LightroomPluginValidationReport:
    source_root = plugin_source_root()
    errors: list[str] = []
    for filename in REQUIRED_PLUGIN_FILES:
        required = source_root / filename
        if not required.is_file():
            errors.append(f"Missing plugin file: {required.name}")
    _validate_markers(source_root / "Info.lua", INFO_MARKERS, errors)
    _validate_markers(source_root / "PostRelayPublishServiceProvider.lua", PROVIDER_MARKERS, errors)
    _validate_markers(source_root / "PostRelayPublishSettings.lua", SETTINGS_MARKERS, errors)
    _validate_markers(source_root / "PostRelayHttp.lua", HTTP_MARKERS, errors)
    return LightroomPluginValidationReport(plugin_root=source_root, errors=tuple(errors))


def write_lightroom_plugin_validation_report(
    report: LightroomPluginValidationReport,
    output_path: Path,
) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def _validate_markers(path: Path, markers: tuple[str, ...], errors: list[str]) -> None:
    if not path.is_file():
        return
    content = path.read_text(encoding="utf-8")
    for marker in markers:
        if marker not in content:
            errors.append(f"{path.name} missing marker: {marker}")
