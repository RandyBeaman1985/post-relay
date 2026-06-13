from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, asdict
from hashlib import sha256
from io import BytesIO
import json
import mimetypes
from multiprocessing import Process
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from time import perf_counter
from typing import Optional
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
import uvicorn

from post_relay.meta_graph import MetaGraphClient
from post_relay.publishing import PublishValidationError
from post_relay.repository import get_candidate_group, get_draft, list_candidate_group_photo_items
from post_relay.scheduled_publish_runner import (
    ScheduledPublishNotReady,
    ScheduledPublishPreflightResult,
    execute_scheduled_publish_from_urls,
    preflight_scheduled_publish_from_urls,
)


TUNNEL_DEFAULT_TTL_SECONDS = 600
TUNNEL_DEFAULT_IDLE_SHUTDOWN_SECONDS = 30
TUNNEL_DEFAULT_PROVIDER = "cloudflared"
TUNNEL_DEFAULT_PORT_RANGE = (9100, 9199)
TUNNEL_SMOKE_FETCH_ATTEMPT_TIMEOUT_SECONDS = 5
TUNNEL_SMOKE_RETRYABLE_HTTP_STATUS_CODES = {502, 503, 504, 530}
TUNNEL_PUBLIC_DNS_PROPAGATION_TIMEOUT_SECONDS = 10


class TunnelStartError(ValueError):
    pass


class ActiveTunnelSessionError(ValueError):
    pass


class TunnelSessionNotFound(ValueError):
    pass


class TunnelSmokeFetchError(URLError):
    def __init__(self, message: str, *, smoke_report: "TunnelSmokeReport"):
        super().__init__(message)
        self.smoke_report = smoke_report


@dataclass(frozen=True)
class TunnelFetchResult:
    payload: bytes
    content_type: str
    status_code: int


@dataclass(frozen=True)
class TunnelMediaItem:
    photo_id: int
    source_path: str
    expiry_timestamp: int
    signature: str
    suffix: str
    public_url: str


@dataclass(frozen=True)
class TunnelSessionInfo:
    port: int
    server_pid: int
    tunnel_pid: int
    provider: str
    public_url_prefix: str
    secret: str
    ttl_seconds: int
    idle_shutdown_seconds: int
    draft_id: Optional[int]
    started_at: str
    media_items: list[TunnelMediaItem]


@dataclass(frozen=True)
class TunnelStagingPlan:
    draft_id: int
    candidate_title: str
    public_url_prefix: str
    ttl_seconds: int
    media_items: list[TunnelMediaItem]

    def to_text(self) -> str:
        lines = [
            "Tunnel staging plan (dry run)",
            f"Post ID: {self.draft_id}",
            f"Candidate: {self.candidate_title}",
            f"Public URL prefix: {self.public_url_prefix}",
            f"TTL seconds: {self.ttl_seconds}",
            "Media:",
        ]
        if not self.media_items:
            lines.append("  <none>")
        else:
            lines.extend(
                f"  {index}. [{item.photo_id}] {item.source_path} -> {item.public_url}"
                for index, item in enumerate(self.media_items, start=1)
            )
        lines.append("No R2 upload or cleanup calls were made.")
        lines.append("No Meta publishing endpoints were called.")
        return "\n".join(lines)


@dataclass(frozen=True)
class TunnelSmokeReport:
    smoke_run_id: str
    draft_id: int
    requested_provider: str
    provider: str
    public_url_prefix: str
    media_url: str
    launch_seconds: float
    fetch_seconds: float
    http_status: int
    content_type: str
    content_length: int
    content_sha256: str
    launch_within_target: bool
    mutation_statement: str = (
        "Smoke run starts and stops a local tunnel session and reads media through the signed public URL. "
        "No Meta publishing endpoints were called."
    )

    def to_text(self) -> str:
        lines = [
            "Tunnel smoke evidence",
            f"Smoke run: {self.smoke_run_id}",
            f"Draft ID: {self.draft_id}",
            f"Requested provider: {self.requested_provider}",
            f"Provider: {self.provider}",
            f"Public URL prefix: {self.public_url_prefix}",
            f"Media URL: {self.media_url}",
            f"Launch seconds: {self.launch_seconds:.2f}",
            f"Fetch seconds: {self.fetch_seconds:.2f}",
            f"HTTP status: {self.http_status}",
            f"Content-Type: {self.content_type}",
            f"Content-Length: {self.content_length}",
            f"Content SHA256: {self.content_sha256 or '<unavailable>'}",
            f"AC6.1 launch target (<=30s): {'PASS' if self.launch_within_target else 'FAIL'}",
            self.mutation_statement,
        ]
        return "\n".join(lines)


@dataclass(frozen=True)
class TunnelSmokeAuditReport:
    draft_id: int
    smoke_report: Optional[TunnelSmokeReport]
    failures: tuple[str, ...]
    mutation_statement: str = "Smoke run starts and stops a local tunnel session and reads media through the signed public URL. No Meta publishing endpoints were called."

    @property
    def ac6_1_status(self) -> str:
        if self.smoke_report is None:
            return "FAIL"
        return "PASS" if self.smoke_report.launch_within_target and not self.failures else "FAIL"

    def to_text(self) -> str:
        lines = [
            "Tunnel smoke audit",
            f"Draft ID: {self.draft_id}",
            f"AC6.1 launch target (<=30s): {self.ac6_1_status}",
        ]
        if self.smoke_report is not None:
            lines.append(f"Smoke run: {self.smoke_report.smoke_run_id}")
            lines.append(f"Requested provider: {self.smoke_report.requested_provider}")
            lines.append(f"Provider: {self.smoke_report.provider}")
            lines.append(f"Public URL prefix: {self.smoke_report.public_url_prefix}")
            lines.append(f"Media URL: {self.smoke_report.media_url}")
            lines.append(f"HTTP status: {self.smoke_report.http_status}")
        for failure in self.failures:
            lines.append(f"- {failure}")
        lines.append(self.mutation_statement)
        return "\n".join(lines)


def write_tunnel_smoke_report(report: TunnelSmokeReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(report)
    payload["ac6_1_status"] = "PASS" if report.launch_within_target else "FAIL"
    payload["failure_kind"] = None
    payload["hostname_resolution_failed"] = False
    payload["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def write_tunnel_smoke_audit_report(report: TunnelSmokeAuditReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    smoke = report.smoke_report
    failure_kind = classify_tunnel_smoke_failures(report.failures)
    payload = {
        "draft_id": report.draft_id,
        "smoke_run_id": None if smoke is None else smoke.smoke_run_id,
        "requested_provider": None if smoke is None else smoke.requested_provider,
        "provider": None if smoke is None else smoke.provider,
        "public_url_prefix": None if smoke is None else smoke.public_url_prefix,
        "media_url": None if smoke is None else smoke.media_url,
        "launch_seconds": None if smoke is None else smoke.launch_seconds,
        "fetch_seconds": None if smoke is None else smoke.fetch_seconds,
        "http_status": None if smoke is None else smoke.http_status,
        "content_type": None if smoke is None else smoke.content_type,
        "content_length": None if smoke is None else smoke.content_length,
        "content_sha256": None if smoke is None else smoke.content_sha256,
        "launch_within_target": None if smoke is None else smoke.launch_within_target,
        "ac6_1_status": report.ac6_1_status,
        "failure_kind": failure_kind,
        "hostname_resolution_failed": failure_kind == "dns_resolution",
        "failures": list(report.failures),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "mutation_statement": report.mutation_statement,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def classify_tunnel_smoke_failures(failures: tuple[str, ...] | list[str]) -> str | None:
    normalized = [str(failure).lower() for failure in failures]
    if any(
        phrase in failure
        for failure in normalized
        for phrase in (
            "nodename nor servname",
            "name or service not known",
            "could not resolve",
            "temporary failure in name resolution",
        )
    ):
        return "dns_resolution"
    if any("timed out" in failure or "timeout" in failure for failure in normalized):
        return "timeout"
    if any("http error 502" in failure or "http error 503" in failure or "http error 504" in failure or "http error 530" in failure for failure in normalized):
        return "upstream_http"
    return None


def tunnel_lock_path_for_db(db_path: Path) -> Path:
    return db_path.parent / "tunnel_session.json"


def read_tunnel_session(lock_path: Path) -> Optional[TunnelSessionInfo]:
    if not lock_path.exists():
        return None
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    media_items = [
        TunnelMediaItem(
            photo_id=int(item["photo_id"]),
            source_path=str(item["source_path"]),
            expiry_timestamp=int(item["expiry_timestamp"]),
            signature=str(item["signature"]),
            suffix=str(item.get("suffix") or ".jpg"),
            public_url=str(item.get("public_url") or ""),
        )
        for item in payload.get("media_items") or []
    ]
    return TunnelSessionInfo(
        port=int(payload["port"]),
        server_pid=int(payload["server_pid"]),
        tunnel_pid=int(payload["tunnel_pid"]),
        provider=str(payload["provider"]),
        public_url_prefix=str(payload["public_url_prefix"]),
        secret=str(payload["secret"]),
        ttl_seconds=int(payload["ttl_seconds"]),
        idle_shutdown_seconds=int(payload["idle_shutdown_seconds"]),
        draft_id=int(payload["draft_id"]) if payload.get("draft_id") is not None else None,
        started_at=str(payload["started_at"]),
        media_items=media_items,
    )


def write_tunnel_session(lock_path: Path, session) -> None:
    if isinstance(session, TunnelSessionInfo):
        payload = asdict(session)
    else:
        payload = dict(session)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def clear_tunnel_session(lock_path: Path) -> None:
    lock_path.unlink(missing_ok=True)


def create_tunnel_media_app(*, lock_path: Path) -> FastAPI:
    app = FastAPI()

    @app.get("/media/{photo_id}/{expiry_timestamp}/{signature_token}")
    def get_media(photo_id: int, expiry_timestamp: int, signature_token: str):
        session = read_tunnel_session(lock_path)
        if session is None:
            raise HTTPException(status_code=404, detail="No active tunnel session")
        signature, suffix = _split_signature_suffix(signature_token)
        expected = generate_tunnel_signature(session.secret, photo_id=photo_id, expiry_timestamp=expiry_timestamp)
        if signature != expected:
            raise HTTPException(status_code=403, detail="Invalid tunnel signature")
        media_item = next((item for item in session.media_items if item.photo_id == photo_id), None)
        if media_item is None:
            raise HTTPException(status_code=404, detail="Media item not registered")
        now_ts = int(time.time())
        effective_expiry = max(expiry_timestamp, media_item.expiry_timestamp)
        if now_ts > effective_expiry:
            raise HTTPException(status_code=410, detail="Tunnel URL expired")
        next_expiry = max(effective_expiry, now_ts + session.ttl_seconds)
        _update_media_item_expiry(lock_path, photo_id=photo_id, expiry_timestamp=next_expiry, public_url=media_item.public_url)
        source = Path(media_item.source_path)
        if not source.is_file():
            raise HTTPException(status_code=404, detail="Source file missing")
        content_type = _content_type_from_suffix(suffix)
        return Response(content=source.read_bytes(), media_type=content_type)

    return app


def launch_cloudflared_tunnel(*, local_url: str, timeout_seconds: int = 30):
    binary = shutil.which("cloudflared")
    if not binary:
        raise TunnelStartError(
            "cloudflared is not installed. Install it first with `brew install cloudflared`."
        )
    process = subprocess.Popen(
        [binary, "tunnel", "--url", local_url],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.time() + timeout_seconds
    public_url = None
    while time.time() < deadline:
        line = process.stdout.readline() if process.stdout else ""
        if process.poll() is not None:
            break
        if not line:
            time.sleep(0.05)
            continue
        match = re.search(r"https://[A-Za-z0-9.-]+\.trycloudflare\.com", line)
        if match:
            public_url = match.group(0).rstrip("/")
            break
    if public_url is None:
        with suppress(Exception):
            process.terminate()
        raise TunnelStartError("Timed out waiting for cloudflared to print a public URL.")
    return process, public_url


def launch_ngrok_tunnel(*, local_url: str, timeout_seconds: int = 30):
    binary = shutil.which("ngrok")
    if not binary:
        raise TunnelStartError(
            "ngrok is not installed. Install it first from https://ngrok.com/downloads or switch to `cloudflared`."
        )
    authtoken = os.environ.get("POST_RELAY_NGROK_AUTHTOKEN") or os.environ.get("NGROK_AUTHTOKEN")
    if not authtoken:
        raise TunnelStartError(
            "POST_RELAY_NGROK_AUTHTOKEN or NGROK_AUTHTOKEN is required when POST_RELAY_TUNNEL_PROVIDER=ngrok."
        )
    process = subprocess.Popen(
        [binary, "http", local_url, "--authtoken", authtoken, "--log", "stdout", "--log-format", "json"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if process.poll() is not None:
            break
        public_url = _read_ngrok_public_url()
        if public_url:
            return process, public_url
        time.sleep(0.1)
    with suppress(Exception):
        process.terminate()
    raise TunnelStartError("Timed out waiting for ngrok to expose a public URL on the local agent API.")


def start_tunnel_session(
    *,
    db_path: Path,
    provider: Optional[str] = None,
    requested_port: Optional[int] = None,
    ttl_seconds: Optional[int] = None,
    idle_shutdown_seconds: Optional[int] = None,
) -> TunnelSessionInfo:
    lock_path = tunnel_lock_path_for_db(db_path)
    existing = read_tunnel_session(lock_path)
    if existing and _is_process_running(existing.server_pid) and _is_process_running(existing.tunnel_pid):
        raise ActiveTunnelSessionError("A tunnel session is already active. Run `post-relay tunnel stop` first.")
    clear_tunnel_session(lock_path)
    port = _choose_port(requested_port=requested_port)
    server_process = Process(target=_run_tunnel_media_server, args=(lock_path, port), daemon=True)
    server_process.start()
    try:
        _wait_for_port("127.0.0.1", port, timeout_seconds=5)
        selected_provider = provider or os.environ.get("POST_RELAY_TUNNEL_PROVIDER", TUNNEL_DEFAULT_PROVIDER)
        local_url = f"http://127.0.0.1:{port}"
        if selected_provider == "cloudflared":
            tunnel_process, public_url = launch_cloudflared_tunnel(local_url=local_url)
        elif selected_provider == "ngrok":
            tunnel_process, public_url = launch_ngrok_tunnel(local_url=local_url)
        else:
            raise TunnelStartError(f"Unsupported tunnel provider: {selected_provider}")
        session = TunnelSessionInfo(
            port=port,
            server_pid=server_process.pid,
            tunnel_pid=int(tunnel_process.pid),
            provider=selected_provider,
            public_url_prefix=public_url,
            secret=os.urandom(32).hex(),
            ttl_seconds=ttl_seconds or int(os.environ.get("POST_RELAY_TUNNEL_URL_TTL_SECONDS", str(TUNNEL_DEFAULT_TTL_SECONDS))),
            idle_shutdown_seconds=idle_shutdown_seconds or int(os.environ.get("POST_RELAY_TUNNEL_IDLE_SHUTDOWN_SECONDS", str(TUNNEL_DEFAULT_IDLE_SHUTDOWN_SECONDS))),
            draft_id=None,
            started_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            media_items=[],
        )
        write_tunnel_session(lock_path, session)
        return session
    except Exception:
        with suppress(Exception):
            server_process.terminate()
        raise


def stop_tunnel_session(*, db_path: Path) -> bool:
    lock_path = tunnel_lock_path_for_db(db_path)
    session = read_tunnel_session(lock_path)
    if session is None:
        return False
    for pid in (session.tunnel_pid, session.server_pid):
        with suppress(OSError):
            os.kill(pid, signal.SIGTERM)
    clear_tunnel_session(lock_path)
    return True


def tunnel_status_text(*, db_path: Path) -> str:
    session = read_tunnel_session(tunnel_lock_path_for_db(db_path))
    if session is None:
        return "No active tunnel session."
    return (
        f"Tunnel active on {session.public_url_prefix} "
        f"(provider={session.provider}, port={session.port}, draft={session.draft_id or '<unbound>'})"
    )


def plan_tunnel_staging_for_draft(connection, draft_id: int, *, db_path: Path) -> TunnelStagingPlan:
    lock_path = tunnel_lock_path_for_db(db_path)
    session = read_tunnel_session(lock_path)
    if session is None:
        raise TunnelSessionNotFound("No active tunnel session. Run `post-relay tunnel start` first.")
    plan = _build_tunnel_staging_plan(
        connection,
        draft_id=draft_id,
        public_url_prefix=session.public_url_prefix,
        secret=session.secret,
        ttl_seconds=session.ttl_seconds,
    )
    _write_session_media_items(lock_path, draft_id=draft_id, media_items=plan.media_items)
    return plan


def resolve_tunnel_publish_image_urls(connection, draft_id: int, *, db_path: Path) -> list[str]:
    plan = plan_tunnel_staging_for_draft(connection, draft_id, db_path=db_path)
    return [item.public_url for item in plan.media_items]


def preflight_due_scheduled_publish_from_tunnel(
    connection,
    draft_id: int,
    *,
    db_path: Path,
    now: Optional[str] = None,
) -> ScheduledPublishPreflightResult:
    image_urls = resolve_tunnel_publish_image_urls(connection, draft_id, db_path=db_path)
    return preflight_scheduled_publish_from_urls(
        connection,
        draft_id,
        image_urls=image_urls,
        now=now,
        require_due=True,
    )


def execute_due_scheduled_publish_from_tunnel(
    connection,
    draft_id: int,
    *,
    db_path: Path,
    client: MetaGraphClient,
    now: Optional[str] = None,
):
    session = start_tunnel_session(db_path=db_path)
    try:
        plan = _build_tunnel_staging_plan(
            connection,
            draft_id=draft_id,
            public_url_prefix=session.public_url_prefix,
            secret=session.secret,
            ttl_seconds=session.ttl_seconds,
        )
        if read_tunnel_session(tunnel_lock_path_for_db(db_path)) is not None:
            _write_session_media_items(
                tunnel_lock_path_for_db(db_path),
                draft_id=draft_id,
                media_items=plan.media_items,
            )
        return execute_scheduled_publish_from_urls(
            connection,
            draft_id,
            image_urls=[item.public_url for item in plan.media_items],
            client=client,
            now=now,
        )
    except (ScheduledPublishNotReady, PublishValidationError):
        raise
    finally:
        stop_tunnel_session(db_path=db_path)


def run_tunnel_smoke_for_draft(
    connection,
    draft_id: int,
    *,
    db_path: Path,
    provider: Optional[str] = None,
    requested_port: Optional[int] = None,
    fetch_timeout_seconds: int = 30,
    retry_interval_seconds: float = 1.0,
    time_func=perf_counter,
    sleep_func=time.sleep,
    fetcher=urlopen,
    dns_waiter=None,
) -> TunnelSmokeReport:
    requested_provider = provider or os.environ.get("POST_RELAY_TUNNEL_PROVIDER", TUNNEL_DEFAULT_PROVIDER)
    smoke_run_id = f"tunnel-smoke-{draft_id}-{secrets.token_hex(4)}"
    started = time_func()
    session = start_tunnel_session(db_path=db_path, provider=provider, requested_port=requested_port)
    launch_seconds = max(float(time_func() - started), 0.0)

    def build_failure_report(
        *,
        fetch_seconds: float,
        http_status: int = 0,
        content_type: str = "",
        payload: bytes = b"",
    ) -> TunnelSmokeReport:
        return TunnelSmokeReport(
            smoke_run_id=smoke_run_id,
            draft_id=draft_id,
            requested_provider=requested_provider,
            provider=session.provider,
            public_url_prefix=session.public_url_prefix,
            media_url=media_url,
            launch_seconds=launch_seconds,
            fetch_seconds=fetch_seconds,
            http_status=http_status,
            content_type=content_type,
            content_length=len(payload),
            content_sha256="" if not payload else sha256(payload).hexdigest(),
            launch_within_target=launch_seconds <= 30.0,
        )

    try:
        plan = plan_tunnel_staging_for_draft(connection, draft_id, db_path=db_path)
        if not plan.media_items:
            raise TunnelSessionNotFound(f"Draft {draft_id} has no staged tunnel media items.")
        media_url = plan.media_items[0].public_url
        if session.provider == "cloudflared":
            hostname = _extract_tunnel_hostname(session.public_url_prefix)
            if hostname is not None:
                waiter = dns_waiter or _wait_for_public_dns_resolution
                waiter(
                    hostname,
                    timeout_seconds=min(fetch_timeout_seconds, TUNNEL_PUBLIC_DNS_PROPAGATION_TIMEOUT_SECONDS),
                    retry_interval_seconds=retry_interval_seconds,
                    sleep_func=sleep_func,
                )
        fetch_started = time_func()
        fetch_deadline = time.time() + max(fetch_timeout_seconds, 1)
        last_error: Optional[URLError] = None
        while True:
            remaining_seconds = max(fetch_deadline - time.time(), 0.0)
            if remaining_seconds <= 0:
                fetch_seconds = max(float(time_func() - fetch_started), 0.0)
                raise TunnelSmokeFetchError(
                    str(last_error) if last_error is not None else "Tunnel smoke fetch timed out.",
                    smoke_report=build_failure_report(fetch_seconds=fetch_seconds),
                ) from last_error
            attempt_timeout_seconds = min(
                float(fetch_timeout_seconds),
                float(TUNNEL_SMOKE_FETCH_ATTEMPT_TIMEOUT_SECONDS),
                remaining_seconds,
            )
            try:
                fetch_result = _fetch_tunnel_media(
                    media_url,
                    timeout_seconds=attempt_timeout_seconds,
                    fetcher=fetcher,
                )
                payload = fetch_result.payload
                content_type = fetch_result.content_type
                status_code = fetch_result.status_code
                break
            except HTTPError as error:
                error_payload = error.read() if error.fp is not None else b""
                if error.fp is not None:
                    error.fp = BytesIO(error_payload)
                last_error = error
                if error.code in TUNNEL_SMOKE_RETRYABLE_HTTP_STATUS_CODES and time.time() < fetch_deadline:
                    sleep_func(min(retry_interval_seconds, max(fetch_deadline - time.time(), 0.0)))
                    continue
                fetch_seconds = max(float(time_func() - fetch_started), 0.0)
                raise TunnelSmokeFetchError(
                    str(error),
                    smoke_report=build_failure_report(
                        fetch_seconds=fetch_seconds,
                        http_status=int(error.code),
                        content_type=error.headers.get("Content-Type", "") if error.headers is not None else "",
                        payload=error_payload,
                    ),
                ) from error
            except URLError as error:
                last_error = error
                if time.time() >= fetch_deadline:
                    fetch_seconds = max(float(time_func() - fetch_started), 0.0)
                    raise TunnelSmokeFetchError(
                        str(last_error),
                        smoke_report=build_failure_report(fetch_seconds=fetch_seconds),
                    ) from last_error
                sleep_func(min(retry_interval_seconds, max(fetch_deadline - time.time(), 0.0)))
        fetch_seconds = max(float(time_func() - fetch_started), 0.0)
        return TunnelSmokeReport(
            smoke_run_id=smoke_run_id,
            draft_id=draft_id,
            requested_provider=requested_provider,
            provider=session.provider,
            public_url_prefix=session.public_url_prefix,
            media_url=media_url,
            launch_seconds=launch_seconds,
            fetch_seconds=fetch_seconds,
            http_status=status_code,
            content_type=content_type,
            content_length=len(payload),
            content_sha256=sha256(payload).hexdigest(),
            launch_within_target=launch_seconds <= 30.0,
        )
    finally:
        stop_tunnel_session(db_path=db_path)


def _fetch_tunnel_media(url: str, *, timeout_seconds: float, fetcher=urlopen) -> TunnelFetchResult:
    try:
        with fetcher(url, timeout=timeout_seconds) as response:
            return TunnelFetchResult(
                payload=response.read(),
                content_type=response.headers.get("Content-Type", ""),
                status_code=int(getattr(response, "status", 200)),
            )
    except URLError as error:
        curl_result = _fetch_tunnel_media_with_curl(url, timeout_seconds=timeout_seconds)
        if curl_result is not None:
            return curl_result
        raise error


def _fetch_tunnel_media_with_curl(url: str, *, timeout_seconds: float) -> Optional[TunnelFetchResult]:
    binary = shutil.which("curl")
    if not binary:
        return None
    rounded_timeout = max(int(timeout_seconds), 1)
    with tempfile.NamedTemporaryFile(delete=False) as body_file:
        body_path = Path(body_file.name)
    try:
        result = subprocess.run(
            [
                binary,
                "-sS",
                "--location",
                "--output",
                body_path.as_posix(),
                "--dump-header",
                "-",
                "--connect-timeout",
                str(rounded_timeout),
                "--max-time",
                str(rounded_timeout),
                url,
            ],
            capture_output=True,
            text=False,
            check=False,
        )
        if result.returncode != 0:
            return None
        headers_text = result.stdout.decode("iso-8859-1", errors="replace")
        header_blocks = [block for block in headers_text.split("\r\n\r\n") if block.strip()]
        if not header_blocks:
            return None
        final_headers = header_blocks[-1].splitlines()
        if not final_headers:
            return None
        status_match = re.match(r"HTTP/\S+\s+(\d+)", final_headers[0].strip())
        if status_match is None:
            return None
        content_type = ""
        for line in final_headers[1:]:
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            if key.strip().lower() == "content-type":
                content_type = value.strip()
                break
        return TunnelFetchResult(
            payload=body_path.read_bytes(),
            content_type=content_type,
            status_code=int(status_match.group(1)),
        )
    finally:
        with suppress(OSError):
            body_path.unlink()


def _extract_tunnel_hostname(public_url_prefix: str) -> Optional[str]:
    match = re.match(r"https://([^/]+)$", public_url_prefix.strip())
    if match is None:
        return None
    return match.group(1).strip().lower() or None


def _wait_for_public_dns_resolution(
    hostname: str,
    *,
    timeout_seconds: float,
    retry_interval_seconds: float,
    sleep_func=time.sleep,
) -> bool:
    if not hostname.endswith(".trycloudflare.com"):
        return True
    deadline = time.time() + max(timeout_seconds, 0.0)
    while True:
        if _public_dns_has_a_record(hostname):
            return True
        remaining_seconds = max(deadline - time.time(), 0.0)
        if remaining_seconds <= 0:
            return False
        sleep_func(min(retry_interval_seconds, remaining_seconds))


def _public_dns_has_a_record(hostname: str) -> bool:
    for url in (
        f"https://dns.google/resolve?name={hostname}&type=A",
        f"https://cloudflare-dns.com/dns-query?name={hostname}&type=A",
    ):
        try:
            with urlopen(url, timeout=2.0) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except Exception:
            continue
        status = int(payload.get("Status", 1))
        answers = payload.get("Answer") or []
        if status == 0 and any(int(answer.get("type", 0)) == 1 for answer in answers if isinstance(answer, dict)):
            return True
    return False


def generate_tunnel_signature(secret: str, *, photo_id: int, expiry_timestamp: int) -> str:
    return sha256(f"{secret}{photo_id}{expiry_timestamp}".encode("utf-8")).hexdigest()


def _build_tunnel_staging_plan(
    connection,
    *,
    draft_id: int,
    public_url_prefix: str,
    secret: str,
    ttl_seconds: int,
) -> TunnelStagingPlan:
    draft = get_draft(connection, draft_id)
    candidate = get_candidate_group(connection, draft.candidate_group_id) if draft is not None else None
    candidate_title = candidate.title if candidate is not None else f"candidate #{draft.candidate_group_id}" if draft else f"post #{draft_id}"
    return TunnelStagingPlan(
        draft_id=draft_id,
        candidate_title=candidate_title,
        public_url_prefix=public_url_prefix,
        ttl_seconds=ttl_seconds,
        media_items=_build_tunnel_media_items(
            connection,
            draft_id=draft_id,
            public_url_prefix=public_url_prefix,
            secret=secret,
            ttl_seconds=ttl_seconds,
        ),
    )


def _build_tunnel_media_items(
    connection,
    *,
    draft_id: int,
    public_url_prefix: str,
    secret: str,
    ttl_seconds: int,
) -> list[TunnelMediaItem]:
    expiry_timestamp = int(time.time()) + ttl_seconds
    items = []
    for item in list_candidate_group_photo_items(connection, get_draft(connection, draft_id).candidate_group_id, included_only=True):
        source = Path(item.local_file_path)
        suffix = source.suffix.lower() or ".jpg"
        signature = generate_tunnel_signature(secret, photo_id=item.photo_id, expiry_timestamp=expiry_timestamp)
        token = f"{signature}{suffix}"
        public_url = f"{public_url_prefix}/media/{item.photo_id}/{expiry_timestamp}/{token}"
        items.append(
            TunnelMediaItem(
                photo_id=item.photo_id,
                source_path=source.as_posix(),
                expiry_timestamp=expiry_timestamp,
                signature=signature,
                suffix=suffix,
                public_url=public_url,
            )
        )
    return items


def _write_session_media_items(lock_path: Path, *, draft_id: int, media_items: list[TunnelMediaItem]) -> None:
    session = read_tunnel_session(lock_path)
    if session is None:
        raise TunnelSessionNotFound("No active tunnel session")
    payload = asdict(session)
    payload["draft_id"] = draft_id
    payload["media_items"] = [asdict(item) for item in media_items]
    write_tunnel_session(lock_path, payload)


def _update_media_item_expiry(lock_path: Path, *, photo_id: int, expiry_timestamp: int, public_url: str) -> None:
    session = read_tunnel_session(lock_path)
    if session is None:
        return
    payload = asdict(session)
    updated_items = []
    for item in payload.get("media_items") or []:
        if int(item["photo_id"]) == photo_id:
            item["expiry_timestamp"] = expiry_timestamp
            item["public_url"] = public_url
        updated_items.append(item)
    payload["media_items"] = updated_items
    write_tunnel_session(lock_path, payload)


def _split_signature_suffix(signature_token: str) -> tuple[str, str]:
    if "." not in signature_token:
        return signature_token, ".jpg"
    signature, suffix = signature_token.split(".", 1)
    return signature, f".{suffix}"


def _content_type_from_suffix(suffix: str) -> str:
    guessed = mimetypes.guess_type(f"file{suffix.lower()}")[0]
    return guessed or "application/octet-stream"


def _choose_port(*, requested_port: Optional[int]) -> int:
    if requested_port is not None:
        if _port_available(requested_port):
            return requested_port
        raise TunnelStartError(f"Port {requested_port} is unavailable")
    start, end = TUNNEL_DEFAULT_PORT_RANGE
    for port in range(start, end + 1):
        if _port_available(port):
            return port
    raise TunnelStartError("No available localhost port found for tunnel staging")


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _wait_for_port(host: str, port: int, *, timeout_seconds: int) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.2)
            if sock.connect_ex((host, port)) == 0:
                return
        time.sleep(0.05)
    raise TunnelStartError(f"Timed out waiting for localhost:{port} to accept connections")


def _run_tunnel_media_server(lock_path: Path, port: int) -> None:
    app = create_tunnel_media_app(lock_path=lock_path)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def _is_process_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _read_ngrok_public_url() -> Optional[str]:
    for agent_path, key in (
        ("http://127.0.0.1:4040/api/endpoints", "url"),
        ("http://127.0.0.1:4040/api/tunnels", "public_url"),
    ):
        try:
            with urlopen(agent_path, timeout=0.2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, URLError, json.JSONDecodeError, TimeoutError):
            continue
        items = payload.get("endpoints") or payload.get("tunnels") or []
        for item in items:
            public_url = item.get(key)
            if isinstance(public_url, str) and public_url.startswith("https://"):
                return public_url.rstrip("/")
    return None
