from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass, asdict
from hashlib import sha256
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
import time
from time import perf_counter
from typing import Optional
from urllib.error import URLError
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


class TunnelStartError(ValueError):
    pass


class ActiveTunnelSessionError(ValueError):
    pass


class TunnelSessionNotFound(ValueError):
    pass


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
            f"AC6.1 launch target (<=30s): {'PASS' if self.launch_within_target else 'FAIL'}",
            self.mutation_statement,
        ]
        return "\n".join(lines)


def write_tunnel_smoke_report(report: TunnelSmokeReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = asdict(report)
    payload["ac6_1_status"] = "PASS" if report.launch_within_target else "FAIL"
    payload["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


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
        match = re.search(r"https://[A-Za-z0-9.-]+", line)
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
    authtoken = os.environ.get("POST_RELAY_NGROK_AUTHTOKEN")
    if not authtoken:
        raise TunnelStartError("POST_RELAY_NGROK_AUTHTOKEN is required when POST_RELAY_TUNNEL_PROVIDER=ngrok.")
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
    time_func=perf_counter,
    fetcher=urlopen,
) -> TunnelSmokeReport:
    requested_provider = provider or os.environ.get("POST_RELAY_TUNNEL_PROVIDER", TUNNEL_DEFAULT_PROVIDER)
    smoke_run_id = f"tunnel-smoke-{draft_id}-{secrets.token_hex(4)}"
    started = time_func()
    session = start_tunnel_session(db_path=db_path, provider=provider, requested_port=requested_port)
    launch_seconds = max(float(time_func() - started), 0.0)
    try:
        plan = plan_tunnel_staging_for_draft(connection, draft_id, db_path=db_path)
        if not plan.media_items:
            raise TunnelSessionNotFound(f"Draft {draft_id} has no staged tunnel media items.")
        media_url = plan.media_items[0].public_url
        fetch_started = time_func()
        with fetcher(media_url, timeout=fetch_timeout_seconds) as response:
            payload = response.read()
            content_type = response.headers.get("Content-Type", "")
            status_code = int(getattr(response, "status", 200))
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
            launch_within_target=launch_seconds <= 30.0,
        )
    finally:
        stop_tunnel_session(db_path=db_path)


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
