from __future__ import annotations

import argparse
import os
from pathlib import Path
import secrets
import socket
import sqlite3
import subprocess
import sys
import time
from typing import Optional

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
import uvicorn

from post_relay.candidates import build_candidate_groups
from post_relay.db import connect_db, initialize_db
from post_relay.lightroom import RAW_EXTENSIONS
from post_relay.repository import upsert_lightroom_connection, upsert_lightroom_photo


API_KEY_HEADER = "X-Post-Relay-Api-Key"
DEFAULT_DAEMON_PORT = 8765
DAEMON_VERSION = "0.1.0"
HANDSHAKE_PROTOCOL_VERSION = 1


class LightroomHandshakeRequest(BaseModel):
    plugin_version: Optional[str] = None
    protocol_version: Optional[int] = None
    lightroom_version: Optional[str] = None
    platform: Optional[str] = None


class LightroomIngestPhoto(BaseModel):
    path: str
    lr_image_id: int = Field(..., alias="lr_image_id")


class LightroomIngestRequest(BaseModel):
    session_id: str
    catalog_path: str
    collection_name: str = "Post Relay"
    photos: list[LightroomIngestPhoto]


def create_daemon_app(*, db_path: Path, api_key: str) -> FastAPI:
    app = FastAPI()

    def require_api_key(x_post_relay_api_key: Optional[str] = Header(None)) -> None:
        if not x_post_relay_api_key or not secrets.compare_digest(x_post_relay_api_key, api_key):
            raise HTTPException(status_code=401, detail="Invalid API key")

    @app.post("/lightroom/handshake")
    def handshake(
        payload: Optional[LightroomHandshakeRequest] = None,
        x_post_relay_api_key: Optional[str] = Header(None),
    ):
        require_api_key(x_post_relay_api_key)
        if payload and payload.protocol_version not in (None, HANDSHAKE_PROTOCOL_VERSION):
            raise HTTPException(
                status_code=409,
                detail=(
                    "Plugin / daemon handshake protocol mismatch. "
                    f"Daemon expects version {HANDSHAKE_PROTOCOL_VERSION}."
                ),
            )
        return {
            "version": DAEMON_VERSION,
            "protocol_version": HANDSHAKE_PROTOCOL_VERSION,
            "capabilities": {
                "lightroom_ingest": True,
                "republish_updates": True,
                "api_key_auth": True,
            },
        }

    @app.post("/lightroom/ingest")
    def ingest(payload: LightroomIngestRequest, x_post_relay_api_key: Optional[str] = Header(None)):
        require_api_key(x_post_relay_api_key)
        connection = connect_db(db_path)
        initialize_db(connection)
        _start_ingest_session(connection, payload.session_id)
        try:
            connection_record = upsert_lightroom_connection(
                connection,
                catalog_path=payload.catalog_path,
                catalog_schema_version=None,
                collection_name=payload.collection_name,
                collection_id_local=None,
                status="active",
            )
            for photo in payload.photos:
                path = Path(photo.path)
                extension = path.suffix.lower()
                media_type = "raw" if extension in RAW_EXTENSIONS else "image"
                processed_status = "needs_export" if extension in RAW_EXTENSIONS else "processed"
                upsert_lightroom_photo(
                    connection,
                    lightroom_connection_id=connection_record.id,
                    lightroom_image_id_local=photo.lr_image_id,
                    local_file_path=path.as_posix(),
                    source_name=f"Lightroom · {payload.collection_name}",
                    inferred_year=_infer_year(path),
                    media_type=media_type,
                    processed_status=processed_status,
                )
            candidate_result = build_candidate_groups(connection)
            _finish_ingest_session(connection, payload.session_id, photo_count=len(payload.photos), status="completed")
            connection.commit()
            return {
                "session_id": payload.session_id,
                "photo_count": len(payload.photos),
                "candidate_groups_created": candidate_result.created_count,
                "connection_id": connection_record.id,
            }
        except Exception:
            _finish_ingest_session(connection, payload.session_id, photo_count=0, status="failed")
            connection.commit()
            raise

    @app.get("/lightroom/status")
    def status(session_id: str, x_post_relay_api_key: Optional[str] = Header(None)):
        require_api_key(x_post_relay_api_key)
        connection = connect_db(db_path)
        initialize_db(connection)
        row = connection.execute(
            """
            select session_id, started_at, ended_at, photo_count, status
            from lightroom_ingest_sessions
            where session_id = ?
            """,
            (session_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Unknown ingest session")
        return {
            "session_id": str(row[0]),
            "started_at": str(row[1]),
            "ended_at": None if row[2] is None else str(row[2]),
            "photo_count": int(row[3]),
            "status": str(row[4]),
        }

    return app


def generate_or_load_api_key(*, db_path: Path) -> str:
    api_key_path = daemon_api_key_path(db_path)
    if api_key_path.exists():
        return api_key_path.read_text(encoding="utf-8").strip()
    api_key = secrets.token_urlsafe(32)
    api_key_path.parent.mkdir(parents=True, exist_ok=True)
    api_key_path.write_text(api_key, encoding="utf-8")
    return api_key


def daemon_api_key_path(db_path: Path) -> Path:
    return db_path.parent / "lightroom_daemon_api_key.txt"


def daemon_pid_path(db_path: Path) -> Path:
    return db_path.parent / "lightroom_daemon.pid"


def daemon_port_path(db_path: Path) -> Path:
    return db_path.parent / "lightroom_daemon.port"


def is_daemon_running(*, db_path: Path) -> bool:
    pid_path = daemon_pid_path(db_path)
    if not pid_path.exists():
        return False
    try:
        pid = int(pid_path.read_text(encoding="utf-8").strip())
    except ValueError:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def start_daemon_process(*, db_path: Path, port: int = DEFAULT_DAEMON_PORT) -> int:
    if is_daemon_running(db_path=db_path):
        return int(daemon_pid_path(db_path).read_text(encoding="utf-8").strip())
    generate_or_load_api_key(db_path=db_path)
    daemon_port_path(db_path).write_text(str(port), encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "post_relay.daemon",
            "serve",
            "--db",
            db_path.as_posix(),
            "--port",
            str(port),
        ],
        env=_daemon_subprocess_env(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    daemon_pid_path(db_path).write_text(str(process.pid), encoding="utf-8")
    deadline = time.time() + 10
    while time.time() < deadline:
        if _port_accepting("127.0.0.1", port):
            return process.pid
        if process.poll() is not None:
            raise RuntimeError("Daemon process exited before it started listening")
        time.sleep(0.1)
    raise RuntimeError("Timed out waiting for daemon to start")


def stop_daemon_process(*, db_path: Path) -> bool:
    pid_path = daemon_pid_path(db_path)
    if not pid_path.exists():
        return False
    pid = int(pid_path.read_text(encoding="utf-8").strip())
    try:
        os.kill(pid, 15)
    except OSError:
        pass
    pid_path.unlink(missing_ok=True)
    daemon_port_path(db_path).unlink(missing_ok=True)
    return True


def daemon_status_text(*, db_path: Path) -> str:
    if not is_daemon_running(db_path=db_path):
        return "Daemon offline."
    port = daemon_port_path(db_path).read_text(encoding="utf-8").strip() if daemon_port_path(db_path).exists() else str(DEFAULT_DAEMON_PORT)
    return f"Daemon running on http://127.0.0.1:{port}"


def serve_daemon(*, db_path: Path, port: int) -> None:
    api_key = generate_or_load_api_key(db_path=db_path)
    app = create_daemon_app(db_path=db_path, api_key=api_key)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def _start_ingest_session(connection, session_id: str) -> None:
    connection.execute(
        """
        insert into lightroom_ingest_sessions (session_id, status)
        values (?, 'running')
        on conflict(session_id) do update set
            started_at = current_timestamp,
            ended_at = null,
            photo_count = 0,
            status = 'running'
        """,
        (session_id,),
    )


def _finish_ingest_session(connection, session_id: str, *, photo_count: int, status: str) -> None:
    connection.execute(
        """
        update lightroom_ingest_sessions
        set ended_at = current_timestamp,
            photo_count = ?,
            status = ?
        where session_id = ?
        """,
        (photo_count, status, session_id),
    )


def _infer_year(path: Path) -> Optional[int]:
    for part in path.parts:
        if len(part) == 4 and part.isdigit() and part.startswith("20"):
            return int(part)
    return None


def _port_accepting(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        return sock.connect_ex((host, port)) == 0


def _daemon_subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    source_root = Path(__file__).resolve().parents[1]
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = (
        f"{source_root.as_posix()}{os.pathsep}{existing}" if existing else source_root.as_posix()
    )
    return env


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)
    serve_parser = subparsers.add_parser("serve")
    serve_parser.add_argument("--db", required=True)
    serve_parser.add_argument("--port", type=int, default=DEFAULT_DAEMON_PORT)
    args = parser.parse_args(argv)
    if args.command == "serve":
        serve_daemon(db_path=Path(args.db), port=int(args.port))
        return 0
    return 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
