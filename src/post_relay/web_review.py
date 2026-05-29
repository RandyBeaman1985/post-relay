from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
from multiprocessing import Process
import os
from pathlib import Path
import secrets
import signal
import socket
import time
import webbrowser
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from PIL import Image
import uvicorn

from post_relay.approvals import submit_draft_for_review
from post_relay.db import connect_db, initialize_db
from post_relay.media_selection import build_draft_media_plan, save_normalized_crop_box
from post_relay.repository import (
    get_draft,
    list_active_approvals,
    list_candidate_group_photo_items,
    mark_r2_staged_objects_stale_for_draft,
    update_candidate_group_photo_crop,
    update_candidate_group_photo_item,
    update_draft_content,
)
from post_relay.state import DraftState, transition_draft_state


NO_MUTATION_STATEMENT = (
    "No Discord, R2, or Meta network calls were made. No posts, approvals, "
    "schedules, opportunities, publish attempts, or analytics rows were mutated."
)
DEFAULT_PORT_RANGE = (8000, 9000)


@dataclass(frozen=True)
class WebReviewSessionInfo:
    pid: int
    port: int
    draft_id: int
    token: str
    db_path: str
    started_at: str

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?token={self.token}"


class WebReviewController:
    def __init__(
        self,
        *,
        db_path: Path,
        draft_id: int,
        session_token: str,
        shutdown_grace_seconds: int,
    ) -> None:
        self.db_path = db_path
        self.draft_id = draft_id
        self.session_token = session_token
        self.shutdown_grace_seconds = shutdown_grace_seconds
        self.active_websockets = 0
        self.has_seen_client = False
        self.last_activity = time.monotonic()
        self.server: Optional[uvicorn.Server] = None

    def touch(self) -> None:
        self.has_seen_client = True
        self.last_activity = time.monotonic()

    def is_authorized(self, token: Optional[str]) -> bool:
        return bool(token) and secrets.compare_digest(token, self.session_token)

    def build_state(self) -> dict:
        connection = connect_db(self.db_path)
        initialize_db(connection)
        draft = get_draft(connection, self.draft_id)
        if draft is None:
            raise HTTPException(status_code=404, detail=f"Post #{self.draft_id} was not found")
        plan = build_draft_media_plan(connection, self.draft_id)
        items = [
            {
                "review_number": item.review_number,
                "photo_id": item.photo_id,
                "local_file_path": item.local_file_path,
                "role": item.role,
                "include_status": item.include_status,
                "crop_ratio": item.crop_ratio,
                "crop_anchor_x": item.crop_anchor_x,
                "crop_anchor_y": item.crop_anchor_y,
                "crop_tightness": item.crop_tightness,
                "crop_box_x": item.crop_box_x,
                "crop_box_y": item.crop_box_y,
                "crop_box_width": item.crop_box_width,
                "crop_box_height": item.crop_box_height,
                "crop_aspect_ratio": item.crop_aspect_ratio,
            }
            for item in plan.items
        ]
        return {
            "draft_id": draft.id,
            "post_type": draft.post_type,
            "status": draft.status,
            "items": items,
        }

    def fingerprint(self) -> str:
        return json.dumps(self.build_state(), sort_keys=True)

    async def monitor_shutdown(self) -> None:
        while self.server and not self.server.should_exit:
            await asyncio.sleep(1)
            if not self.has_seen_client:
                continue
            if self.active_websockets == 0 and (time.monotonic() - self.last_activity) >= self.shutdown_grace_seconds:
                self.server.should_exit = True
                return


def lock_path_for_db(db_path: Path) -> Path:
    return db_path.parent / "web_ui.lock"


def read_web_review_session(lock_path: Path) -> Optional[WebReviewSessionInfo]:
    if not lock_path.exists():
        return None
    try:
        payload = json.loads(lock_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    required = {"pid", "port", "draft_id", "token", "db_path", "started_at"}
    if not required.issubset(payload):
        return None
    return WebReviewSessionInfo(
        pid=int(payload["pid"]),
        port=int(payload["port"]),
        draft_id=int(payload["draft_id"]),
        token=str(payload["token"]),
        db_path=str(payload["db_path"]),
        started_at=str(payload["started_at"]),
    )


def write_web_review_session(lock_path: Path, session: WebReviewSessionInfo) -> None:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path.write_text(json.dumps(asdict(session), indent=2), encoding="utf-8")


def clear_web_review_session(lock_path: Path) -> None:
    if lock_path.exists():
        lock_path.unlink()


def is_process_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def choose_review_port(*, requested_port: Optional[int] = None, port_range: tuple[int, int] = DEFAULT_PORT_RANGE) -> int:
    if requested_port is not None:
        if _port_available(requested_port):
            return requested_port
        raise ValueError(f"Port {requested_port} is unavailable")
    start, end = port_range
    for port in range(start, end + 1):
        if _port_available(port):
            return port
    raise ValueError("No available localhost port found in the configured range")


def create_web_review_app(controller: WebReviewController) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        asyncio.create_task(controller.monitor_shutdown())
        yield

    app = FastAPI(lifespan=lifespan)

    async def require_token(
        token: Optional[str] = Query(None),
        x_session_token: Optional[str] = Header(None),
    ) -> None:
        supplied = x_session_token or token
        if not controller.is_authorized(supplied):
            raise HTTPException(status_code=401, detail="Invalid or missing session token")
        controller.touch()

    @app.get("/", response_class=HTMLResponse)
    async def shell(token: Optional[str] = Query(None)) -> HTMLResponse:
        if not controller.is_authorized(token):
            return HTMLResponse("Unauthorized", status_code=401)
        controller.touch()
        return HTMLResponse(_html_shell(controller.draft_id))

    @app.get("/api/drafts/{draft_id}")
    async def get_draft_state(draft_id: int, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        return JSONResponse(controller.build_state())

    @app.post("/api/drafts/{draft_id}/reorder")
    async def reorder_draft(draft_id: int, payload: dict, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        photo_ids = [int(value) for value in payload.get("photo_ids") or []]
        state = _reorder_included_photo_ids(controller.db_path, draft_id=draft_id, ordered_photo_ids=photo_ids)
        return JSONResponse(state)

    @app.post("/api/drafts/{draft_id}/lead")
    async def lead_draft(draft_id: int, payload: dict, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        photo_id = int(payload["photo_id"])
        state = _set_lead_photo(controller.db_path, draft_id=draft_id, photo_id=photo_id)
        return JSONResponse(state)

    @app.post("/api/drafts/{draft_id}/include")
    async def include_draft(draft_id: int, payload: dict, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        photo_id = int(payload["photo_id"])
        included = bool(payload["included"])
        state = _set_photo_included(controller.db_path, draft_id=draft_id, photo_id=photo_id, included=included)
        return JSONResponse(state)

    @app.post("/api/drafts/{draft_id}/crop")
    async def crop_draft(draft_id: int, payload: dict, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        state = _save_crop_box(
            controller.db_path,
            draft_id=draft_id,
            photo_id=int(payload["photo_id"]),
            aspect_ratio=str(payload["aspect"]),
            x=float(payload["x"]),
            y=float(payload["y"]),
            width=float(payload["w"]),
            height=float(payload["h"]),
        )
        return JSONResponse(state)

    @app.post("/api/drafts/{draft_id}/submit")
    async def submit_draft(draft_id: int, _auth: None = Depends(require_token)) -> JSONResponse:
        _require_draft_match(controller, draft_id)
        connection = connect_db(controller.db_path)
        initialize_db(connection)
        submit_draft_for_review(connection, draft_id)
        connection.commit()
        controller.touch()
        return JSONResponse(controller.build_state())

    @app.websocket("/ws/drafts/{draft_id}")
    async def draft_updates(websocket: WebSocket, draft_id: int) -> None:
        if not controller.is_authorized(websocket.query_params.get("token")):
            await websocket.close(code=4401)
            return
        _require_draft_match(controller, draft_id)
        await websocket.accept()
        controller.touch()
        controller.active_websockets += 1
        try:
            last_fingerprint = controller.fingerprint()
            await websocket.send_json({"type": "state", "draft": controller.build_state()})
            while True:
                try:
                    await asyncio.wait_for(websocket.receive_text(), timeout=1.0)
                    controller.touch()
                except asyncio.TimeoutError:
                    pass
                current_fingerprint = controller.fingerprint()
                if current_fingerprint != last_fingerprint:
                    await websocket.send_json({"type": "refresh", "draft": controller.build_state()})
                    last_fingerprint = current_fingerprint
        except WebSocketDisconnect:
            controller.last_activity = time.monotonic()
        finally:
            controller.active_websockets = max(0, controller.active_websockets - 1)
            controller.last_activity = time.monotonic()

    return app


def start_web_review_server(
    *,
    db_path: Path,
    draft_id: int,
    port: Optional[int] = None,
    force: bool = False,
    open_browser: bool = True,
    shutdown_grace_seconds: int = 5,
    port_range: tuple[int, int] = DEFAULT_PORT_RANGE,
) -> WebReviewSessionInfo:
    lock_path = lock_path_for_db(db_path)
    existing = read_web_review_session(lock_path)
    if existing and is_process_running(existing.pid):
        if not force:
            raise ValueError(f"Web review is already running on port {existing.port} for post #{existing.draft_id}")
        stop_web_review_server(db_path=db_path)
    selected_port = choose_review_port(requested_port=port, port_range=port_range)
    token = secrets.token_urlsafe(24)
    process = Process(
        target=_run_web_review_server_process,
        args=(db_path.as_posix(), draft_id, token, selected_port, shutdown_grace_seconds),
    )
    process.start()
    session = WebReviewSessionInfo(
        pid=process.pid,
        port=selected_port,
        draft_id=draft_id,
        token=token,
        db_path=db_path.as_posix(),
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    write_web_review_session(lock_path, session)
    _wait_for_server_port(session.port)
    if open_browser:
        try:
            webbrowser.open(session.url)
        except Exception:
            pass
    return session


def stop_web_review_server(*, db_path: Path) -> bool:
    lock_path = lock_path_for_db(db_path)
    session = read_web_review_session(lock_path)
    if session is None:
        return False
    if is_process_running(session.pid):
        os.kill(session.pid, signal.SIGTERM)
    clear_web_review_session(lock_path)
    return True


def web_review_status(*, db_path: Path) -> str:
    session = read_web_review_session(lock_path_for_db(db_path))
    if session is None:
        return "No local web review session is active."
    if not is_process_running(session.pid):
        clear_web_review_session(lock_path_for_db(db_path))
        return "No local web review session is active."
    return (
        f"Web review active for post #{session.draft_id} on 127.0.0.1:{session.port}\n"
        f"URL: {session.url}\n"
        f"PID: {session.pid}\n"
        f"Started: {session.started_at}\n"
        f"{NO_MUTATION_STATEMENT}"
    )


def _run_web_review_server_process(
    db_path: str,
    draft_id: int,
    session_token: str,
    port: int,
    shutdown_grace_seconds: int,
) -> None:
    db_file = Path(db_path)
    controller = WebReviewController(
        db_path=db_file,
        draft_id=draft_id,
        session_token=session_token,
        shutdown_grace_seconds=shutdown_grace_seconds,
    )
    app = create_web_review_app(controller)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    controller.server = server
    try:
        server.run()
    finally:
        clear_web_review_session(lock_path_for_db(db_file))


def _reorder_included_photo_ids(db_path: Path, *, draft_id: int, ordered_photo_ids: list[int]) -> dict:
    connection = connect_db(db_path)
    initialize_db(connection)
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} was not found")
    plan = build_draft_media_plan(connection, draft_id)
    included_ids = [item.photo_id for item in plan.items if item.include_status == "included"]
    if set(ordered_photo_ids) != set(included_ids) or len(ordered_photo_ids) != len(included_ids):
        raise HTTPException(status_code=400, detail="Reorder payload must include every currently included photo exactly once")
    by_photo_id = {item.photo_id: item for item in plan.items}
    excluded_items = [item for item in plan.items if item.include_status != "included"]
    sort_order = 1
    for index, photo_id in enumerate(ordered_photo_ids):
        item = by_photo_id[photo_id]
        update_candidate_group_photo_item(
            connection,
            group_id=draft.candidate_group_id,
            photo_id=photo_id,
            sort_order=sort_order,
            role="primary" if index == 0 else "support",
            include_status=item.include_status,
        )
        sort_order += 1
    for item in excluded_items:
        update_candidate_group_photo_item(
            connection,
            group_id=draft.candidate_group_id,
            photo_id=item.photo_id,
            sort_order=sort_order,
            role="support",
            include_status=item.include_status,
        )
        sort_order += 1
    _apply_material_edit_effects(connection, draft_id=draft_id, reason="material post media reorder edit")
    connection.commit()
    return WebReviewController(db_path=db_path, draft_id=draft_id, session_token="", shutdown_grace_seconds=5).build_state()


def _set_lead_photo(db_path: Path, *, draft_id: int, photo_id: int) -> dict:
    connection = connect_db(db_path)
    initialize_db(connection)
    plan = build_draft_media_plan(connection, draft_id)
    current_included = [item.photo_id for item in plan.items if item.include_status == "included"]
    if photo_id not in current_included:
        raise HTTPException(status_code=400, detail="Lead photo must already be included")
    ordered = [photo_id] + [value for value in current_included if value != photo_id]
    return _reorder_included_photo_ids(db_path, draft_id=draft_id, ordered_photo_ids=ordered)


def _set_photo_included(db_path: Path, *, draft_id: int, photo_id: int, included: bool) -> dict:
    connection = connect_db(db_path)
    initialize_db(connection)
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} was not found")
    plan = build_draft_media_plan(connection, draft_id)
    by_photo = {item.photo_id: item for item in plan.items}
    if photo_id not in by_photo:
        raise HTTPException(status_code=400, detail="Unknown photo for this post")
    current_included = [item.photo_id for item in plan.items if item.include_status == "included"]
    if included and photo_id not in current_included:
        current_included.append(photo_id)
    if not included and photo_id in current_included:
        current_included = [value for value in current_included if value != photo_id]
    if not current_included:
        raise HTTPException(status_code=400, detail="At least one photo must remain included")
    if draft.post_type == "single_image" and len(current_included) != 1:
        raise HTTPException(status_code=400, detail="single_image posts must include exactly one photo")
    if draft.post_type == "carousel" and len(current_included) < 2:
        raise HTTPException(status_code=400, detail="carousel posts must include at least two photos")
    if draft.post_type == "carousel" and len(current_included) > 10:
        raise HTTPException(status_code=400, detail="carousel posts support at most ten photos")
    return _reorder_included_photo_ids(db_path, draft_id=draft_id, ordered_photo_ids=current_included)


def _save_crop_box(
    db_path: Path,
    *,
    draft_id: int,
    photo_id: int,
    aspect_ratio: str,
    x: float,
    y: float,
    width: float,
    height: float,
) -> dict:
    if min(x, y, width, height) < 0 or max(x, y, width, height) > 1:
        raise HTTPException(status_code=400, detail="Crop box values must be normalized between 0 and 1")
    if x + width > 1 or y + height > 1:
        raise HTTPException(status_code=400, detail="Crop box must fit within the normalized image bounds")
    connection = connect_db(db_path)
    initialize_db(connection)
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} was not found")
    items = list_candidate_group_photo_items(connection, draft.candidate_group_id)
    matched = next((item for item in items if item.photo_id == photo_id), None)
    if matched is None:
        raise HTTPException(status_code=400, detail="Unknown photo for this post")
    save_normalized_crop_box(
        connection,
        draft_id=draft_id,
        photo_id=photo_id,
        aspect_ratio=aspect_ratio,
        x=x,
        y=y,
        width=width,
        height=height,
    )
    if aspect_ratio == "freeform":
        with Image.open(Path(matched.local_file_path)) as raw:
            image = raw.copy()
        derived_ratio = (width * image.width) / max(height * image.height, 1)
    else:
        derived_ratio = _ratio_from_aspect_text(aspect_ratio)
    derived_ax = min(max(x + (width / 2), 0.0), 1.0)
    derived_ay = min(max(y + (height / 2), 0.0), 1.0)
    update_candidate_group_photo_crop(
        connection,
        group_id=draft.candidate_group_id,
        photo_id=photo_id,
        crop_ratio=derived_ratio,
        crop_anchor_x=derived_ax,
        crop_anchor_y=derived_ay,
        crop_tightness=1.0,
    )
    _apply_material_edit_effects(connection, draft_id=draft_id, reason="material post crop box edit")
    connection.commit()
    return WebReviewController(db_path=db_path, draft_id=draft_id, session_token="", shutdown_grace_seconds=5).build_state()


def _apply_material_edit_effects(connection, *, draft_id: int, reason: str) -> None:
    draft = get_draft(connection, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} was not found")
    active_approvals = list_active_approvals(connection, draft_id)
    status = None
    if active_approvals:
        from post_relay.repository import invalidate_active_approvals

        invalidate_active_approvals(connection, draft_id, reason=reason)
        status = transition_draft_state(DraftState(draft.status), DraftState.NEEDS_EDITS).value
    updated = update_draft_content(connection, draft_id, status=status)
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} was not found")
    connection.execute(
        """
        update drafts
        set media_selection_confirmed_at = coalesce(media_selection_confirmed_at, current_timestamp),
            updated_at = current_timestamp
        where id = ?
        """,
        (draft_id,),
    )
    mark_r2_staged_objects_stale_for_draft(
        connection,
        draft_id,
        reason=f"{reason}; restage publish exports before publishing",
        kind="draft_media",
    )


def _require_draft_match(controller: WebReviewController, draft_id: int) -> None:
    if draft_id != controller.draft_id:
        raise HTTPException(status_code=404, detail=f"Post #{draft_id} is not part of this web review session")


def _ratio_from_aspect_text(aspect_ratio: str) -> float:
    normalized = aspect_ratio.strip().lower()
    known = {"4:5": 0.8, "1:1": 1.0, "16:9": 16 / 9, "9:16": 9 / 16, "3:4": 3 / 4}
    if normalized in known:
        return known[normalized]
    if ":" in normalized:
        left, right = normalized.split(":", 1)
        return float(left) / float(right)
    return float(normalized)


def _html_shell(draft_id: int) -> str:
    return """
<!doctype html>
<html>
  <head>
    <meta charset="utf-8" />
    <title>Post Relay Web Review</title>
    <style>
      body { font-family: system-ui, sans-serif; background: #111; color: #eee; margin: 24px; }
      .item { padding: 8px 0; border-bottom: 1px solid #333; }
      .muted { color: #aaa; }
    </style>
  </head>
  <body>
    <h1>Post Relay Web Review</h1>
    <p class="muted">This local UI stays bound to 127.0.0.1 and mirrors the SQLite-backed draft state.</p>
    <div id="items"></div>
    <script>
      const token = new URLSearchParams(window.location.search).get("token");
      async function load() {
        const response = await fetch(`/api/drafts/__DRAFT_ID__?token=${token}`);
        if (!response.ok) return;
        const draft = await response.json();
        document.getElementById("items").innerHTML = draft.items.map((item) =>
          `<div class="item">#${item.review_number} · ${item.role} · ${item.include_status} · ${item.local_file_path}</div>`
        ).join("");
      }
      load();
    </script>
  </body>
</html>
""".replace("__DRAFT_ID__", str(draft_id))


def _port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _wait_for_server_port(port: int, *, timeout_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(0.1)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise ValueError(f"Web review server on port {port} did not start within {timeout_seconds} seconds")
