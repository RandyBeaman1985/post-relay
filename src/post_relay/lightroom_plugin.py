from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import os
import plistlib
import re
import shutil
import subprocess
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
    "local function encodeJson",
    "encodeJson(body)",
    'headers["Content-Type"] = "application/json"',
)
RUNTIME_VALIDATION_PLATFORMS = ("macos", "windows")
RUNTIME_ATTESTATION_PLACEHOLDER_NOTES = (
    "Set publish_service_visible/publish_five_photos_ok to true only after manual "
    "Lightroom runtime verification with the installed Post Relay Publish Service."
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


@dataclass(frozen=True)
class LightroomRuntimeValidationReport:
    platform: str
    detected_runtime_host_platform: str | None
    detected_runtime_host_matches_requested_platform: bool
    modules_dir: Path
    installed_plugin_root: Path
    detected_lightroom_app_path: str | None
    detected_lightroom_version: str | None
    detected_lightroom_product_variant: str | None
    detected_lightroom_supported_for_plugin_sdk: bool | None
    detected_lightroom_process_running: bool
    detected_plugin_bundle_loaded: bool | None
    detected_loaded_plugin_paths: tuple[str, ...]
    plugin_bundle_valid: bool
    installed_bundle_present: bool
    publish_service_visible: bool
    publish_five_photos_ok: bool
    attestation_present: bool
    attestation_sha256: str | None
    attestation_checked_at: str | None
    attestation_attested_by: str | None
    attestation_lightroom_version: str | None
    attestation_tested_photo_count: int | None
    attestation_evidence_reference: str | None
    attestation_evidence_sha256: str | None
    attestation_failures: tuple[str, ...]
    errors: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.errors and self.publish_service_visible and self.publish_five_photos_ok

    def to_text(self) -> str:
        lines = [
            f"Lightroom runtime audit ({self.platform})",
            f"detected_runtime_host_platform: {self.detected_runtime_host_platform or '<unavailable>'}",
            f"detected_runtime_host_matches_requested_platform: {self.detected_runtime_host_matches_requested_platform}",
            f"modules_dir: {self.modules_dir.as_posix()}",
            f"installed_plugin_root: {self.installed_plugin_root.as_posix()}",
            f"detected_lightroom_app_path: {self.detected_lightroom_app_path or '<unavailable>'}",
            f"detected_lightroom_version: {self.detected_lightroom_version or '<unavailable>'}",
            f"detected_lightroom_product_variant: {self.detected_lightroom_product_variant or '<unavailable>'}",
            f"detected_lightroom_supported_for_plugin_sdk: {self.detected_lightroom_supported_for_plugin_sdk if self.detected_lightroom_supported_for_plugin_sdk is not None else '<unavailable>'}",
            f"detected_lightroom_process_running: {self.detected_lightroom_process_running}",
            f"detected_plugin_bundle_loaded: {self.detected_plugin_bundle_loaded if self.detected_plugin_bundle_loaded is not None else '<unavailable>'}",
            f"installed_bundle_present: {self.installed_bundle_present}",
            f"plugin_bundle_valid: {self.plugin_bundle_valid}",
            f"publish_service_visible: {self.publish_service_visible}",
            f"publish_five_photos_ok: {self.publish_five_photos_ok}",
            f"attestation_present: {self.attestation_present}",
        ]
        if self.errors:
            lines.extend(f"- {error}" for error in self.errors)
        return "\n".join(lines)

    def to_payload(self) -> dict[str, object]:
        return {
            "platform": self.platform,
            "detected_runtime_host_platform": self.detected_runtime_host_platform,
            "detected_runtime_host_matches_requested_platform": self.detected_runtime_host_matches_requested_platform,
            "modules_dir": self.modules_dir.as_posix(),
            "installed_plugin_root": self.installed_plugin_root.as_posix(),
            "detected_lightroom_app_path": self.detected_lightroom_app_path,
            "detected_lightroom_version": self.detected_lightroom_version,
            "detected_lightroom_product_variant": self.detected_lightroom_product_variant,
            "detected_lightroom_supported_for_plugin_sdk": self.detected_lightroom_supported_for_plugin_sdk,
            "detected_lightroom_process_running": self.detected_lightroom_process_running,
            "detected_plugin_bundle_loaded": self.detected_plugin_bundle_loaded,
            "detected_loaded_plugin_paths": list(self.detected_loaded_plugin_paths),
            "installed_bundle_present": self.installed_bundle_present,
            "plugin_bundle_valid": self.plugin_bundle_valid,
            "publish_service_visible": self.publish_service_visible,
            "publish_five_photos_ok": self.publish_five_photos_ok,
            "attestation_present": self.attestation_present,
            "attestation_sha256": self.attestation_sha256,
            "attestation_checked_at": self.attestation_checked_at,
            "attestation_attested_by": self.attestation_attested_by,
            "attestation_lightroom_version": self.attestation_lightroom_version,
            "attestation_tested_photo_count": self.attestation_tested_photo_count,
            "attestation_evidence_reference": self.attestation_evidence_reference,
            "attestation_evidence_sha256": self.attestation_evidence_sha256,
            "attestation_failures": list(self.attestation_failures),
            "errors": list(self.errors),
        }


@dataclass(frozen=True)
class LightroomClassicEntitlementSignal:
    source_path: str
    detected_version: str | None


def plugin_source_root() -> Path:
    return Path(__file__).resolve().parents[2] / "lightroom-plugin" / PLUGIN_BUNDLE_NAME


def default_lightroom_modules_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Adobe" / "Lightroom" / "Modules"
    if os.name == "nt":
        appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        return appdata / "Adobe" / "Lightroom" / "Modules"
    return Path.home() / ".lightroom" / "Modules"


def lightroom_modules_dir_for_platform(platform: str) -> Path:
    normalized = normalize_lightroom_runtime_platform(platform)
    if normalized == "macos":
        return Path.home() / "Library" / "Application Support" / "Adobe" / "Lightroom" / "Modules"
    appdata = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    return appdata / "Adobe" / "Lightroom" / "Modules"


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
    errors = _collect_plugin_bundle_errors(source_root)
    return LightroomPluginValidationReport(plugin_root=source_root, errors=tuple(errors))


def write_lightroom_plugin_validation_report(
    report: LightroomPluginValidationReport,
    output_path: Path,
) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def build_lightroom_runtime_validation_report(
    *,
    platform: str,
    modules_dir: Path | None = None,
    attestation_payload: dict[str, object] | None = None,
    attestation_source_path: Path | None = None,
) -> LightroomRuntimeValidationReport:
    normalized_platform = normalize_lightroom_runtime_platform(platform)
    detected_runtime_host_platform = current_lightroom_runtime_host_platform()
    detected_runtime_host_matches_requested_platform = detected_runtime_host_platform == normalized_platform
    resolved_modules_dir = (modules_dir or lightroom_modules_dir_for_platform(normalized_platform)).expanduser()
    installed_plugin_root = resolved_modules_dir / PLUGIN_BUNDLE_NAME
    detected_lightroom_app_path, detected_lightroom_version = detect_lightroom_application(
        normalized_platform
    )
    detected_lightroom_product_variant = infer_lightroom_product_variant(detected_lightroom_app_path)
    detected_lightroom_supported_for_plugin_sdk = (
        None
        if detected_lightroom_product_variant is None
        else detected_lightroom_product_variant == "lightroom_classic"
    )
    (
        detected_lightroom_process_running,
        detected_plugin_bundle_loaded,
        detected_loaded_plugin_paths,
    ) = detect_lightroom_plugin_runtime_load(
        platform=normalized_platform,
        installed_plugin_root=installed_plugin_root,
        detected_lightroom_app_path=detected_lightroom_app_path,
    )
    errors: list[str] = []
    if not detected_runtime_host_matches_requested_platform:
        host_text = detected_runtime_host_platform or "unknown"
        errors.append(
            f"Requested Lightroom runtime validation platform '{normalized_platform}' does not match the current host platform '{host_text}'. Capture this artifact on a matching host."
        )
    installed_bundle_present = installed_plugin_root.is_dir()
    installed_bundle_valid = False
    if detected_lightroom_supported_for_plugin_sdk is False:
        errors.append(
            "Detected installed Adobe Lightroom app is not Lightroom Classic; the Lua Lightroom plugin SDK targets Lightroom Classic."
        )
    if not installed_bundle_present:
        errors.append(f"Installed Lightroom plugin bundle is missing: {installed_plugin_root.as_posix()}")
    else:
        installed_errors = _collect_plugin_bundle_errors(installed_plugin_root)
        installed_bundle_valid = not installed_errors
        errors.extend(f"Installed bundle: {item}" for item in installed_errors)
    publish_service_visible = bool(attestation_payload and attestation_payload.get("publish_service_visible") is True)
    publish_five_photos_ok = bool(attestation_payload and attestation_payload.get("publish_five_photos_ok") is True)
    attestation_complete = _lightroom_runtime_attestation_complete(
        attestation_payload,
        platform=normalized_platform,
        modules_dir=resolved_modules_dir,
        installed_plugin_root=installed_plugin_root,
        detected_lightroom_app_path=detected_lightroom_app_path,
        detected_lightroom_version=detected_lightroom_version,
    )
    attestation_failures = _lightroom_runtime_attestation_failures(
        attestation_payload,
        platform=normalized_platform,
        modules_dir=resolved_modules_dir,
        installed_plugin_root=installed_plugin_root,
        detected_lightroom_app_path=detected_lightroom_app_path,
        detected_lightroom_version=detected_lightroom_version,
    )
    attestation_present = attestation_complete
    if not attestation_present:
        if attestation_payload is None:
            errors.append("Runtime attestation is missing.")
        else:
            errors.append("Runtime attestation is incomplete.")
            errors.extend(attestation_failures)
    if not publish_service_visible:
        errors.append("Lightroom runtime attestation does not prove the Publish Service is visible.")
    if not publish_five_photos_ok:
        errors.append("Lightroom runtime attestation does not prove five-photo publish flow success.")
    if detected_lightroom_process_running and detected_plugin_bundle_loaded is False:
        errors.append("Running Lightroom process does not appear to have the installed Post Relay plugin bundle loaded.")
    attestation_sha256 = None
    attestation_checked_at = None
    attestation_attested_by = None
    attestation_lightroom_version = None
    attestation_tested_photo_count = None
    attestation_evidence_reference = None
    attestation_evidence_sha256 = None
    if attestation_payload is not None:
        attestation_sha256 = hashlib.sha256(
            json.dumps(attestation_payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        attestation_checked_at = _attestation_str(attestation_payload, "checked_at")
        attestation_attested_by = _attestation_str(attestation_payload, "attested_by")
        attestation_lightroom_version = _attestation_str(attestation_payload, "lightroom_version")
        attestation_evidence_reference = _attestation_str(attestation_payload, "evidence_reference")
        attestation_evidence_sha256 = _resolve_evidence_reference_sha256(
            attestation_evidence_reference,
            source_path=attestation_source_path,
        )
        tested_photo_count = attestation_payload.get("tested_photo_count")
        try:
            attestation_tested_photo_count = int(tested_photo_count)
        except (TypeError, ValueError):
            attestation_tested_photo_count = None
    return LightroomRuntimeValidationReport(
        platform=normalized_platform,
        detected_runtime_host_platform=detected_runtime_host_platform,
        detected_runtime_host_matches_requested_platform=detected_runtime_host_matches_requested_platform,
        modules_dir=resolved_modules_dir,
        installed_plugin_root=installed_plugin_root,
        detected_lightroom_app_path=detected_lightroom_app_path,
        detected_lightroom_version=detected_lightroom_version,
        detected_lightroom_product_variant=detected_lightroom_product_variant,
        detected_lightroom_supported_for_plugin_sdk=detected_lightroom_supported_for_plugin_sdk,
        detected_lightroom_process_running=detected_lightroom_process_running,
        detected_plugin_bundle_loaded=detected_plugin_bundle_loaded,
        detected_loaded_plugin_paths=tuple(detected_loaded_plugin_paths),
        plugin_bundle_valid=installed_bundle_valid,
        installed_bundle_present=installed_bundle_present,
        publish_service_visible=publish_service_visible,
        publish_five_photos_ok=publish_five_photos_ok,
        attestation_present=attestation_present,
        attestation_sha256=attestation_sha256,
        attestation_checked_at=attestation_checked_at,
        attestation_attested_by=attestation_attested_by,
        attestation_lightroom_version=attestation_lightroom_version,
        attestation_tested_photo_count=attestation_tested_photo_count,
        attestation_evidence_reference=attestation_evidence_reference,
        attestation_evidence_sha256=attestation_evidence_sha256,
        attestation_failures=tuple(attestation_failures),
        errors=tuple(errors),
    )


def write_lightroom_runtime_validation_report(
    report: LightroomRuntimeValidationReport,
    output_path: Path,
) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report.to_payload(), indent=2) + "\n", encoding="utf-8")
    return destination


def build_lightroom_runtime_attestation_template(
    *,
    platform: str,
    modules_dir: Path | None = None,
) -> dict[str, object]:
    normalized_platform = normalize_lightroom_runtime_platform(platform)
    resolved_modules_dir = (modules_dir or lightroom_modules_dir_for_platform(normalized_platform)).expanduser()
    installed_plugin_root = resolved_modules_dir / PLUGIN_BUNDLE_NAME
    detected_app_path, detected_version = detect_lightroom_application(normalized_platform)
    return {
        "platform": normalized_platform,
        "modules_dir": resolved_modules_dir.as_posix(),
        "installed_plugin_root": installed_plugin_root.as_posix(),
        "lightroom_app_path": detected_app_path or "",
        "checked_at": "",
        "attested_by": "",
        "lightroom_version": detected_version or "",
        "publish_service_visible": False,
        "publish_five_photos_ok": False,
        "tested_photo_count": 0,
        "evidence_reference": "",
        "notes": RUNTIME_ATTESTATION_PLACEHOLDER_NOTES,
    }


def write_lightroom_runtime_attestation_template(
    template: dict[str, object],
    output_path: Path,
) -> Path:
    destination = output_path.expanduser()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(template, indent=2) + "\n", encoding="utf-8")
    return destination


def normalize_lightroom_runtime_platform(platform: str) -> str:
    normalized = str(platform).strip().lower()
    if normalized not in RUNTIME_VALIDATION_PLATFORMS:
        raise ValueError(
            f"Unsupported Lightroom runtime validation platform: {platform}. Expected one of: {', '.join(RUNTIME_VALIDATION_PLATFORMS)}."
        )
    return normalized


def current_lightroom_runtime_host_platform() -> str | None:
    if sys.platform == "darwin":
        return "macos"
    if os.name == "nt":
        return "windows"
    return None


def load_lightroom_runtime_attestation(attestation_file: Path) -> dict[str, object]:
    try:
        payload = json.loads(attestation_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Runtime attestation file could not be read as JSON: {error}") from error
    if not isinstance(payload, dict):
        raise ValueError("Runtime attestation file must contain a JSON object.")
    return payload


def infer_lightroom_product_variant(app_path: str | None) -> str | None:
    if not app_path:
        return None
    normalized = app_path.replace("\\", "/").strip().lower()
    if not normalized:
        return None
    if "lightroom classic" in normalized or normalized.endswith("/lightroomclassic.exe"):
        return "lightroom_classic"
    if normalized.endswith("/adobe lightroom.app") or normalized.endswith("/lightroom.exe"):
        return "lightroom_cloud"
    if "lightroom" in normalized and "classic" not in normalized:
        return "lightroom_cloud"
    return None


def detect_lightroom_application(platform: str) -> tuple[str | None, str | None]:
    normalized = normalize_lightroom_runtime_platform(platform)
    candidates: list[Path]
    if normalized == "macos":
        candidates = [
            Path("/Applications/Adobe Lightroom Classic/Adobe Lightroom Classic.app"),
            Path("/Applications/Adobe Lightroom Classic.app"),
            Path.home() / "Applications" / "Adobe Lightroom Classic" / "Adobe Lightroom Classic.app",
            Path.home() / "Applications" / "Adobe Lightroom Classic.app",
            Path("/Applications/Adobe Lightroom.app"),
            Path.home() / "Applications" / "Adobe Lightroom.app",
        ]
    else:
        candidates = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Adobe" / "Adobe Lightroom Classic" / "LightroomClassic.exe",
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")) / "Adobe" / "Adobe Lightroom" / "Lightroom.exe",
        ]
    for candidate in candidates:
        if not candidate.exists():
            continue
        version = _read_lightroom_application_version(candidate, normalized)
        return candidate.as_posix(), version
    return None, None


def detect_lightroom_classic_entitlement() -> LightroomClassicEntitlementSignal | None:
    if sys.platform != "darwin":
        return None
    logs_dir = Path.home() / "Library" / "Logs" / "CreativeCloud" / "ACC"
    if not logs_dir.is_dir():
        return None
    log_paths = sorted(
        logs_dir.glob("*.log"),
        key=lambda path: path.stat().st_mtime if path.exists() else 0,
        reverse=True,
    )
    marker = "CCAppsUI: AppsStoreProvider: getAppsWithActiveLicense: "
    version_pattern = re.compile(r'"sapcode":"LTRM","codexVersion":"([^"]+)"')
    for log_path in log_paths:
        try:
            with log_path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    if marker not in line or '"sapcode":"LTRM"' not in line:
                        continue
                    version_match = version_pattern.search(line)
                    version = version_match.group(1).strip() if version_match else None
                    return LightroomClassicEntitlementSignal(
                        source_path=log_path.as_posix(),
                        detected_version=version or None,
                    )
        except OSError:
            continue
    return None


def _read_lightroom_application_version(path: Path, platform: str) -> str | None:
    if platform == "macos":
        info_plist = path / "Contents" / "Info.plist"
        if not info_plist.is_file():
            return None
        try:
            with info_plist.open("rb") as handle:
                payload = plistlib.load(handle)
        except Exception:
            return None
        for key in ("CFBundleShortVersionString", "CFBundleVersion"):
            value = str(payload.get(key) or "").strip()
            if value:
                return value
        return None
    return None


def detect_lightroom_plugin_runtime_load(
    *,
    platform: str,
    installed_plugin_root: Path,
    detected_lightroom_app_path: str | None,
) -> tuple[bool, bool | None, tuple[str, ...]]:
    normalized = normalize_lightroom_runtime_platform(platform)
    if normalized != "macos" or not detected_lightroom_app_path:
        return False, None, ()
    try:
        process = subprocess.run(
            ["pgrep", "-f", detected_lightroom_app_path],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return False, None, ()
    pid_lines = [line.strip() for line in process.stdout.splitlines() if line.strip()]
    if not pid_lines:
        return False, False, ()
    pid = pid_lines[0]
    try:
        lsof_result = subprocess.run(
            ["lsof", "-p", pid],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return True, None, ()
    plugin_root_text = installed_plugin_root.as_posix()
    matches: list[str] = []
    for line in lsof_result.stdout.splitlines():
        if plugin_root_text not in line:
            continue
        fields = line.split()
        if fields:
            candidate = fields[-1]
            if candidate not in matches:
                matches.append(candidate)
    return True, bool(matches), tuple(matches)


def _lightroom_runtime_attestation_complete(
    attestation_payload: dict[str, object] | None,
    *,
    platform: str,
    modules_dir: Path,
    installed_plugin_root: Path,
    detected_lightroom_app_path: str | None = None,
    detected_lightroom_version: str | None = None,
) -> bool:
    return not _lightroom_runtime_attestation_failures(
        attestation_payload,
        platform=platform,
        modules_dir=modules_dir,
        installed_plugin_root=installed_plugin_root,
        detected_lightroom_app_path=detected_lightroom_app_path,
        detected_lightroom_version=detected_lightroom_version,
    )


def _lightroom_runtime_attestation_failures(
    attestation_payload: dict[str, object] | None,
    *,
    platform: str,
    modules_dir: Path,
    installed_plugin_root: Path,
    detected_lightroom_app_path: str | None = None,
    detected_lightroom_version: str | None = None,
) -> list[str]:
    if attestation_payload is None:
        return ["Runtime attestation payload is missing."]
    failures: list[str] = []
    if str(attestation_payload.get("platform") or "").strip().lower() != platform:
        failures.append(f"Runtime attestation platform does not match requested platform '{platform}'.")
    if str(attestation_payload.get("modules_dir") or "").strip() != modules_dir.as_posix():
        failures.append(
            f"Runtime attestation modules_dir does not match expected path '{modules_dir.as_posix()}'."
        )
    if str(attestation_payload.get("installed_plugin_root") or "").strip() != installed_plugin_root.as_posix():
        failures.append(
            "Runtime attestation installed_plugin_root does not match the installed plugin bundle path."
        )
    attested_lightroom_app_path = str(attestation_payload.get("lightroom_app_path") or "").strip()
    if detected_lightroom_app_path:
        if not attested_lightroom_app_path:
            failures.append("Runtime attestation field 'lightroom_app_path' is missing.")
        elif attested_lightroom_app_path != detected_lightroom_app_path:
            failures.append(
                "Runtime attestation lightroom_app_path does not match the detected local Lightroom install path."
            )
    if not str(attestation_payload.get("checked_at") or "").strip():
        failures.append("Runtime attestation field 'checked_at' is missing.")
    if not str(attestation_payload.get("attested_by") or "").strip():
        failures.append("Runtime attestation field 'attested_by' is missing.")
    attested_lightroom_version = str(attestation_payload.get("lightroom_version") or "").strip()
    if not attested_lightroom_version:
        failures.append("Runtime attestation field 'lightroom_version' is missing.")
    elif detected_lightroom_version and attested_lightroom_version != detected_lightroom_version:
        failures.append(
            "Runtime attestation lightroom_version does not match the detected local Lightroom install version."
        )
    tested_photo_count = attestation_payload.get("tested_photo_count")
    try:
        tested_photo_count_value = int(tested_photo_count)
    except (TypeError, ValueError):
        failures.append("Runtime attestation field 'tested_photo_count' is missing or invalid.")
        tested_photo_count_value = 0
    if tested_photo_count_value < 5:
        failures.append("Runtime attestation field 'tested_photo_count' must be at least 5.")
    evidence_reference = str(attestation_payload.get("evidence_reference") or "").strip()
    if not evidence_reference:
        failures.append("Runtime attestation field 'evidence_reference' is missing.")
    notes = str(attestation_payload.get("notes") or "").strip()
    if not notes:
        failures.append("Runtime attestation field 'notes' is missing.")
    if notes == RUNTIME_ATTESTATION_PLACEHOLDER_NOTES:
        failures.append("Runtime attestation notes still contain the generated placeholder text.")
    return failures


def _attestation_str(attestation_payload: dict[str, object], key: str) -> str | None:
    value = str(attestation_payload.get(key) or "").strip()
    return value or None


def _resolve_evidence_reference_sha256(reference: str | None, *, source_path: Path | None) -> str | None:
    if not reference:
        return None
    if "://" in reference and not reference.startswith("file://"):
        return None
    candidate = Path(reference.replace("file://", "")).expanduser()
    if not candidate.is_absolute() and source_path is not None:
        candidate = source_path.expanduser().parent / candidate
    if not candidate.is_file():
        return None
    return hashlib.sha256(candidate.read_bytes()).hexdigest()


def _collect_plugin_bundle_errors(root: Path) -> list[str]:
    errors: list[str] = []
    for filename in REQUIRED_PLUGIN_FILES:
        required = root / filename
        if not required.is_file():
            errors.append(f"Missing plugin file: {required.name}")
    _validate_markers(root / "Info.lua", INFO_MARKERS, errors)
    _validate_markers(root / "PostRelayPublishServiceProvider.lua", PROVIDER_MARKERS, errors)
    _validate_markers(root / "PostRelayPublishSettings.lua", SETTINGS_MARKERS, errors)
    _validate_markers(root / "PostRelayHttp.lua", HTTP_MARKERS, errors)
    return errors


def _validate_markers(path: Path, markers: tuple[str, ...], errors: list[str]) -> None:
    if not path.is_file():
        return
    content = path.read_text(encoding="utf-8")
    for marker in markers:
        if marker not in content:
            errors.append(f"{path.name} missing marker: {marker}")
