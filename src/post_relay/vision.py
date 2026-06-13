from __future__ import annotations

from array import array
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
import platform
from pathlib import Path
import secrets
from time import perf_counter
from typing import Optional, Sequence

from PIL import Image, ImageFilter, ImageOps


NO_MUTATION_STATEMENT = (
    "No Discord, R2, or Meta network calls were made. No posts, approvals, "
    "schedules, opportunities, publish attempts, or analytics rows were mutated."
)

SUPPORTED_VISION_MODELS = {"basic_local_v1", "vit_b_32"}
SETUP_ENABLED_VISION_MODELS = {"vit_b_32"}
NO_POST_MUTATION_STATEMENT = (
    "No posts, approvals, schedules, opportunities, publish attempts, or analytics rows were mutated."
)


@dataclass(frozen=True)
class VisionModelSpec:
    model_id: str
    repo_id: Optional[str]
    candidate_filenames: tuple[str, ...]
    description: str


VISION_MODEL_SPECS = {
    "basic_local_v1": VisionModelSpec(
        model_id="basic_local_v1",
        repo_id=None,
        candidate_filenames=(),
        description="Built-in deterministic local baseline model.",
    ),
    "vit_b_32": VisionModelSpec(
        model_id="vit_b_32",
        repo_id="laion/CLIP-ViT-B-32-laion2B-s34B-b79K",
        candidate_filenames=("open_clip_model.safetensors", "open_clip_pytorch_model.bin"),
        description="OpenCLIP ViT-B/32 LAION-2B checkpoint.",
    ),
}


@dataclass(frozen=True)
class MediaQualityScore:
    sharpness: float
    exposure: float
    composition: Optional[float]
    overall: float


@dataclass(frozen=True)
class VisionIndexResult:
    model_id: str
    processed_count: int
    skipped_count: int
    missing_count: int
    warnings: list[str]
    mutation_statement: str = NO_MUTATION_STATEMENT


@dataclass(frozen=True)
class VisionStatus:
    photos_total: int
    embeddings_count: int
    quality_count: int
    near_duplicate_count: int
    model_ids: list[str]
    mutation_statement: str = NO_MUTATION_STATEMENT


@dataclass(frozen=True)
class VisionSetupResult:
    model_id: str
    cache_dir: Path
    asset_path: Optional[Path]
    sha256: Optional[str]
    downloaded: bool
    message: str
    mutation_statement: str = NO_POST_MUTATION_STATEMENT


@dataclass(frozen=True)
class VisionBenchmarkReport:
    benchmark_run_id: str
    model_id: str
    requested_device: str
    effective_device: str
    requested_sample_size: int
    available_photo_count: int
    benchmarked_photo_count: int
    processed_count: int
    skipped_count: int
    missing_count: int
    total_seconds: float
    photos_per_second: float
    target_photo_count: int
    target_max_seconds: float
    meets_prd_target: Optional[bool]
    machine: str
    platform_name: str
    python_version: str
    warnings: list[str]
    mutation_statement: str = (
        "Benchmark only mutates local vision indexing tables. "
        "No posts, approvals, schedules, Discord, R2, or Meta state were changed."
    )


@dataclass(frozen=True)
class VisionBenchmarkAuditReport:
    model_id: str
    benchmark_report: Optional[VisionBenchmarkReport]
    failures: list[str]
    mutation_statement: str = (
        "Benchmark only mutates local vision indexing tables. "
        "No posts, approvals, schedules, Discord, R2, or Meta state were changed."
    )

    @property
    def ac5_2_status(self) -> str:
        if self.benchmark_report is None:
            return "FAIL"
        return (
            "PASS"
            if self.benchmark_report.meets_prd_target is True
            else "FAIL"
            if self.benchmark_report.meets_prd_target is False
            else "NOT_EVALUABLE"
        )


@dataclass(frozen=True)
class NearDuplicatePair:
    photo_a: int
    photo_b: int
    similarity: float
    path_a: str
    path_b: str


@dataclass(frozen=True)
class CandidateNearDuplicateReport:
    candidate_id: int
    threshold: float
    pairs: list[NearDuplicatePair]
    mutation_statement: str = NO_MUTATION_STATEMENT


@dataclass(frozen=True)
class CandidateVisionStats:
    avg_sharpness: float
    avg_exposure: float
    avg_overall: float
    overall_median: float
    duplicate_pair_count: int
    scored_photo_count: int


def prepare_vision_model_assets(
    *,
    model_id: str,
    cache_dir: Path,
    info_loader=None,
    downloader=None,
) -> VisionSetupResult:
    spec = _require_supported_model_spec(model_id)
    target_dir = cache_dir.expanduser() / model_id
    target_dir.mkdir(parents=True, exist_ok=True)
    if spec.repo_id is None:
        manifest_path = target_dir / "post_relay_model_manifest.json"
        manifest = {
            "model_id": model_id,
            "provider": "built_in",
            "prepared_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "description": spec.description,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return VisionSetupResult(
            model_id=model_id,
            cache_dir=target_dir,
            asset_path=manifest_path,
            sha256=_sha256_file(manifest_path),
            downloaded=False,
            message=f"Vision model {model_id} is built in; wrote manifest to {manifest_path.as_posix()}.",
        )
    metadata = (info_loader or _load_hf_model_info)(spec.repo_id)
    resolved_filename, expected_sha256 = _resolve_hf_asset(metadata, spec)
    asset_path = Path(
        (downloader or _download_hf_asset)(
            repo_id=spec.repo_id,
            filename=resolved_filename,
            target_dir=target_dir,
        )
    )
    actual_sha256 = _sha256_file(asset_path)
    if actual_sha256 != expected_sha256:
        raise ValueError(
            f"Downloaded model asset SHA256 mismatch for {model_id}: expected {expected_sha256}, got {actual_sha256}."
        )
    manifest_path = target_dir / "post_relay_model_manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "model_id": model_id,
                "provider": "huggingface_hub",
                "repo_id": spec.repo_id,
                "filename": resolved_filename,
                "sha256": actual_sha256,
                "prepared_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return VisionSetupResult(
        model_id=model_id,
        cache_dir=target_dir,
        asset_path=asset_path,
        sha256=actual_sha256,
        downloaded=True,
        message=(
            f"Prepared vision model {model_id} from {spec.repo_id} "
            f"at {asset_path.as_posix()} with verified SHA256."
        ),
    )


def ensure_prepared_vision_model(
    *,
    model_id: str,
    cache_dir: Path,
) -> Optional[Path]:
    spec = _require_supported_model_spec(model_id)
    if spec.model_id not in SETUP_ENABLED_VISION_MODELS:
        return None
    model_dir = cache_dir.expanduser() / model_id
    manifest_path = model_dir / "post_relay_model_manifest.json"
    if not manifest_path.exists():
        raise ValueError(
            f"Vision model {model_id} is not prepared in {model_dir.as_posix()}. "
            f"Run `post-relay vision setup --model {model_id}` first."
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    filename = manifest.get("filename")
    if not filename:
        return manifest_path
    asset_path = model_dir / str(filename)
    if not asset_path.exists():
        raise ValueError(
            f"Vision model {model_id} manifest exists but asset is missing at {asset_path.as_posix()}. "
            f"Run `post-relay vision setup --model {model_id}` again."
        )
    return asset_path


def render_vision_setup_result(result: VisionSetupResult) -> str:
    lines = [
        "Vision model setup",
        f"Model: {result.model_id}",
        f"Cache dir: {result.cache_dir.as_posix()}",
        f"Downloaded: {result.downloaded}",
        f"Asset: {result.asset_path.as_posix() if result.asset_path is not None else '<none>'}",
        f"SHA256: {result.sha256 or '<none>'}",
        result.message,
        result.mutation_statement,
    ]
    return "\n".join(lines)


def compute_quality_scores(path: Path) -> MediaQualityScore:
    with Image.open(path) as image:
        grayscale = ImageOps.grayscale(image)
        edge_image = grayscale.filter(ImageFilter.FIND_EDGES)
        edge_values = list(edge_image.getdata())
        sharpness_raw = _variance(edge_values)
        sharpness = _clamp(sharpness_raw / 10000.0)

        histogram = grayscale.histogram()
        total = sum(histogram) or 1
        entropy = 0.0
        for count in histogram:
            if not count:
                continue
            probability = count / total
            entropy -= probability * math.log2(probability)
        entropy_norm = entropy / 8.0
        clipping = (histogram[0] + histogram[-1]) / total
        average_value = sum(index * count for index, count in enumerate(histogram)) / total
        center_balance = 1.0 - abs(average_value - 127.5) / 127.5
        exposure = _clamp((0.55 * entropy_norm) + (0.45 * center_balance) - (0.7 * clipping))

    overall = _clamp((0.8 * sharpness) + (0.2 * exposure))
    return MediaQualityScore(
        sharpness=sharpness,
        exposure=exposure,
        composition=None,
        overall=overall,
    )


def index_vision_features(
    connection,
    *,
    model_id: str = "basic_local_v1",
    cache_dir: Optional[Path] = None,
    device: str = "auto",
    photo_id: Optional[int] = None,
    photo_ids: Optional[Sequence[int]] = None,
    force: bool = False,
    near_dup_threshold: float = 0.92,
) -> VisionIndexResult:
    _require_supported_model(model_id)
    if photo_id is not None and photo_ids is not None:
        raise ValueError("Use either photo_id or photo_ids, not both.")
    if model_id in SETUP_ENABLED_VISION_MODELS:
        if cache_dir is None:
            raise ValueError(
                f"Vision model {model_id} requires a configured model cache directory. "
                f"Run `post-relay vision setup --model {model_id}` first."
            )
        ensure_prepared_vision_model(model_id=model_id, cache_dir=cache_dir)
    rows = _load_index_target_rows(connection, photo_id=photo_id, photo_ids=photo_ids)
    processed_count = 0
    skipped_count = 0
    missing_count = 0
    warnings: list[str] = []
    touched_photo_ids: list[int] = []
    if model_id in SETUP_ENABLED_VISION_MODELS:
        warnings.extend(_open_clip_device_warnings(model_id=model_id, device=device))

    for row in rows:
        current_photo_id = int(row[0])
        path = Path(str(row[1]))
        if not path.exists():
            missing_count += 1
            warnings.append(f"Missing local photo skipped: {path}")
            continue
        stat = path.stat()
        source_mtime = str(stat.st_mtime_ns)
        source_size = int(stat.st_size)
        existing = connection.execute(
            """
            select source_mtime, source_size
            from media_embeddings
            where photo_id = ? and model_id = ?
            """,
            (current_photo_id, model_id),
        ).fetchone()
        if (
            not force
            and existing is not None
            and str(existing[0]) == source_mtime
            and int(existing[1]) == source_size
        ):
            skipped_count += 1
            continue

        embedding = _compute_embedding(
            path,
            model_id=model_id,
            cache_dir=cache_dir,
            device=device,
        )
        quality = compute_quality_scores(path)
        connection.execute(
            """
            insert into media_embeddings (
                photo_id, model_id, embedding, embedding_dim, computed_at, source_mtime, source_size
            ) values (?, ?, ?, ?, ?, ?, ?)
            on conflict(photo_id) do update set
                model_id = excluded.model_id,
                embedding = excluded.embedding,
                embedding_dim = excluded.embedding_dim,
                computed_at = excluded.computed_at,
                source_mtime = excluded.source_mtime,
                source_size = excluded.source_size
            """,
            (
                current_photo_id,
                model_id,
                _serialize_embedding(embedding),
                len(embedding),
                datetime.now().astimezone().isoformat(timespec="seconds"),
                source_mtime,
                source_size,
            ),
        )
        connection.execute(
            """
            insert into media_quality_scores (
                photo_id, sharpness, exposure, composition, overall, computed_at
            ) values (?, ?, ?, ?, ?, ?)
            on conflict(photo_id) do update set
                sharpness = excluded.sharpness,
                exposure = excluded.exposure,
                composition = excluded.composition,
                overall = excluded.overall,
                computed_at = excluded.computed_at
            """,
            (
                current_photo_id,
                quality.sharpness,
                quality.exposure,
                quality.composition,
                quality.overall,
                datetime.now().astimezone().isoformat(timespec="seconds"),
            ),
        )
        processed_count += 1
        touched_photo_ids.append(current_photo_id)

    if processed_count or force:
        _refresh_near_duplicate_pairs(connection, threshold=near_dup_threshold)
    connection.commit()
    return VisionIndexResult(
        model_id=model_id,
        processed_count=processed_count,
        skipped_count=skipped_count,
        missing_count=missing_count,
        warnings=warnings,
    )


def benchmark_vision_index(
    connection,
    *,
    model_id: str = "basic_local_v1",
    cache_dir: Optional[Path] = None,
    device: str = "auto",
    sample_size: int = 1000,
    target_photo_count: int = 1000,
    target_max_seconds: float = 300.0,
    near_dup_threshold: float = 0.92,
    force: bool = True,
    indexer=index_vision_features,
    time_func=perf_counter,
) -> VisionBenchmarkReport:
    if sample_size < 1:
        raise ValueError("sample_size must be at least 1")
    benchmark_run_id = f"vision-benchmark-{model_id}-{secrets.token_hex(4)}"
    photo_ids = _select_photo_ids_for_benchmark(connection, limit=sample_size)
    if not photo_ids:
        raise ValueError("No photos are available to benchmark.")
    available_photo_count = int(connection.execute("select count(*) from photos").fetchone()[0])
    effective_device = _resolve_benchmark_effective_device(model_id=model_id, requested_device=device)
    started = time_func()
    result = indexer(
        connection,
        model_id=model_id,
        cache_dir=cache_dir,
        device=device,
        photo_ids=photo_ids,
        force=force,
        near_dup_threshold=near_dup_threshold,
    )
    total_seconds = max(float(time_func() - started), 0.0)
    benchmarked_photo_count = len(photo_ids)
    photos_per_second = benchmarked_photo_count / total_seconds if total_seconds > 0 else float("inf")
    warnings = list(result.warnings)
    meets_prd_target: Optional[bool] = None
    if benchmarked_photo_count >= target_photo_count:
        meets_prd_target = total_seconds <= target_max_seconds
    else:
        warnings.append(
            f"PRD AC5.2 target not directly evaluable: benchmarked {benchmarked_photo_count} photos, "
            f"needs {target_photo_count}."
        )
    return VisionBenchmarkReport(
        benchmark_run_id=benchmark_run_id,
        model_id=model_id,
        requested_device=device,
        effective_device=effective_device,
        requested_sample_size=sample_size,
        available_photo_count=available_photo_count,
        benchmarked_photo_count=benchmarked_photo_count,
        processed_count=result.processed_count,
        skipped_count=result.skipped_count,
        missing_count=result.missing_count,
        total_seconds=total_seconds,
        photos_per_second=photos_per_second,
        target_photo_count=target_photo_count,
        target_max_seconds=target_max_seconds,
        meets_prd_target=meets_prd_target,
        machine=platform.machine(),
        platform_name=platform.platform(),
        python_version=platform.python_version(),
        warnings=warnings,
    )


def build_vision_status(connection) -> VisionStatus:
    photos_total = int(connection.execute("select count(*) from photos").fetchone()[0])
    embeddings_count = int(connection.execute("select count(*) from media_embeddings").fetchone()[0])
    quality_count = int(connection.execute("select count(*) from media_quality_scores").fetchone()[0])
    near_duplicate_count = int(connection.execute("select count(*) from near_duplicate_pairs").fetchone()[0])
    model_rows = connection.execute("select distinct model_id from media_embeddings order by model_id asc").fetchall()
    return VisionStatus(
        photos_total=photos_total,
        embeddings_count=embeddings_count,
        quality_count=quality_count,
        near_duplicate_count=near_duplicate_count,
        model_ids=[str(row[0]) for row in model_rows],
    )


def render_vision_status(status: VisionStatus) -> str:
    lines = [
        "Vision coverage",
        f"Photos indexed: {status.photos_total}",
        f"Embeddings stored: {status.embeddings_count}",
        f"Quality rows stored: {status.quality_count}",
        f"Near-duplicate pairs stored: {status.near_duplicate_count}",
        f"Models: {', '.join(status.model_ids) if status.model_ids else '<none>'}",
        status.mutation_statement,
    ]
    return "\n".join(lines)


def render_vision_benchmark_report(report: VisionBenchmarkReport) -> str:
    target_status = (
        "PASS"
        if report.meets_prd_target is True
        else "FAIL"
        if report.meets_prd_target is False
        else "NOT EVALUABLE"
    )
    lines = [
        "Vision benchmark evidence",
        f"Benchmark run: {report.benchmark_run_id}",
        f"Model: {report.model_id}",
        f"Device request: {report.requested_device}",
        f"Effective device: {report.effective_device}",
        f"Benchmarked photos: {report.benchmarked_photo_count} of {report.available_photo_count} available",
        f"Processed/skipped/missing: {report.processed_count}/{report.skipped_count}/{report.missing_count}",
        f"Elapsed: {report.total_seconds:.2f}s",
        f"Throughput: {report.photos_per_second:.2f} photos/sec",
        f"Target: {report.target_photo_count} photos in <= {report.target_max_seconds:.0f}s",
        f"PRD AC5.2 target: {target_status}",
        f"Machine: {report.machine}",
        f"Platform: {report.platform_name}",
        f"Python: {report.python_version}",
    ]
    for warning in report.warnings:
        lines.append(f"Warning: {warning}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def write_vision_benchmark_report(report: VisionBenchmarkReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "benchmark_run_id": report.benchmark_run_id,
        "model_id": report.model_id,
        "requested_device": report.requested_device,
        "effective_device": report.effective_device,
        "requested_sample_size": report.requested_sample_size,
        "available_photo_count": report.available_photo_count,
        "benchmarked_photo_count": report.benchmarked_photo_count,
        "processed_count": report.processed_count,
        "skipped_count": report.skipped_count,
        "missing_count": report.missing_count,
        "total_seconds": report.total_seconds,
        "photos_per_second": report.photos_per_second,
        "target_photo_count": report.target_photo_count,
        "target_max_seconds": report.target_max_seconds,
        "meets_prd_target": report.meets_prd_target,
        "ac5_2_status": (
            "PASS"
            if report.meets_prd_target is True
            else "FAIL"
            if report.meets_prd_target is False
            else "NOT_EVALUABLE"
        ),
        "machine": report.machine,
        "platform_name": report.platform_name,
        "python_version": report.python_version,
        "warnings": report.warnings,
        "mutation_statement": report.mutation_statement,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def render_vision_benchmark_audit_report(report: VisionBenchmarkAuditReport) -> str:
    lines = [
        "Vision benchmark audit",
        f"Model: {report.model_id}",
        f"PRD AC5.2 target: {report.ac5_2_status}",
    ]
    if report.benchmark_report is not None:
        lines.append(f"Benchmark run: {report.benchmark_report.benchmark_run_id}")
        lines.append(
            f"Benchmarked photos: {report.benchmark_report.benchmarked_photo_count} of "
            f"{report.benchmark_report.available_photo_count} available"
        )
    for failure in report.failures:
        lines.append(f"- {failure}")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def write_vision_benchmark_audit_report(report: VisionBenchmarkAuditReport, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "model_id": report.model_id,
        "benchmark_run_id": None if report.benchmark_report is None else report.benchmark_report.benchmark_run_id,
        "requested_device": None if report.benchmark_report is None else report.benchmark_report.requested_device,
        "effective_device": None if report.benchmark_report is None else report.benchmark_report.effective_device,
        "requested_sample_size": None if report.benchmark_report is None else report.benchmark_report.requested_sample_size,
        "available_photo_count": None if report.benchmark_report is None else report.benchmark_report.available_photo_count,
        "benchmarked_photo_count": None if report.benchmark_report is None else report.benchmark_report.benchmarked_photo_count,
        "processed_count": None if report.benchmark_report is None else report.benchmark_report.processed_count,
        "skipped_count": None if report.benchmark_report is None else report.benchmark_report.skipped_count,
        "missing_count": None if report.benchmark_report is None else report.benchmark_report.missing_count,
        "total_seconds": None if report.benchmark_report is None else report.benchmark_report.total_seconds,
        "photos_per_second": None if report.benchmark_report is None else report.benchmark_report.photos_per_second,
        "target_photo_count": None if report.benchmark_report is None else report.benchmark_report.target_photo_count,
        "target_max_seconds": None if report.benchmark_report is None else report.benchmark_report.target_max_seconds,
        "meets_prd_target": None if report.benchmark_report is None else report.benchmark_report.meets_prd_target,
        "warnings": [] if report.benchmark_report is None else report.benchmark_report.warnings,
        "ac5_2_status": report.ac5_2_status,
        "failures": list(report.failures),
        "mutation_statement": report.mutation_statement,
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def benchmark_vision_index_audit(
    connection,
    *,
    model_id: str = "basic_local_v1",
    cache_dir: Optional[Path] = None,
    device: str = "auto",
    sample_size: int = 1000,
    target_photo_count: int = 1000,
    target_max_seconds: float = 300.0,
    near_dup_threshold: float = 0.92,
    force: bool = True,
    indexer=index_vision_features,
    time_func=perf_counter,
) -> VisionBenchmarkAuditReport:
    try:
        benchmark_report = benchmark_vision_index(
            connection,
            model_id=model_id,
            cache_dir=cache_dir,
            device=device,
            sample_size=sample_size,
            target_photo_count=target_photo_count,
            target_max_seconds=target_max_seconds,
            near_dup_threshold=near_dup_threshold,
            force=force,
            indexer=indexer,
            time_func=time_func,
        )
        return VisionBenchmarkAuditReport(model_id=model_id, benchmark_report=benchmark_report, failures=[])
    except ValueError as error:
        return VisionBenchmarkAuditReport(model_id=model_id, benchmark_report=None, failures=[str(error)])


def _resolve_benchmark_effective_device(*, model_id: str, requested_device: str) -> str:
    if model_id not in SETUP_ENABLED_VISION_MODELS:
        return "cpu"
    try:
        import torch  # type: ignore
    except Exception:
        return "unavailable"
    return _resolve_torch_device(torch, requested=requested_device)


def build_candidate_near_duplicate_report(
    connection,
    *,
    candidate_id: int,
    threshold: float = 0.92,
) -> CandidateNearDuplicateReport:
    photo_rows = connection.execute(
        """
        select p.id, p.local_file_path, me.embedding
        from candidate_group_items cgi
        join photos p on p.id = cgi.photo_id
        join media_embeddings me on me.photo_id = p.id
        where cgi.group_id = ?
          and cgi.include_status = 'included'
        order by cgi.sort_order asc, p.id asc
        """,
        (candidate_id,),
    ).fetchall()
    pairs: list[NearDuplicatePair] = []
    decoded = [(int(row[0]), str(row[1]), _deserialize_embedding(row[2])) for row in photo_rows]
    for index, (photo_a, path_a, embedding_a) in enumerate(decoded):
        for photo_b, path_b, embedding_b in decoded[index + 1 :]:
            similarity = _cosine_similarity(embedding_a, embedding_b)
            if similarity < threshold:
                continue
            first, second = sorted((photo_a, photo_b))
            connection.execute(
                """
                insert into near_duplicate_pairs (photo_a, photo_b, similarity, detected_at)
                values (?, ?, ?, ?)
                on conflict(photo_a, photo_b) do update set
                    similarity = excluded.similarity,
                    detected_at = excluded.detected_at
                """,
                (
                    first,
                    second,
                    similarity,
                    datetime.now().astimezone().isoformat(timespec="seconds"),
                ),
            )
            pairs.append(
                NearDuplicatePair(
                    photo_a=photo_a,
                    photo_b=photo_b,
                    similarity=similarity,
                    path_a=path_a,
                    path_b=path_b,
                )
            )
    connection.commit()
    pairs.sort(key=lambda pair: (-pair.similarity, pair.photo_a, pair.photo_b))
    return CandidateNearDuplicateReport(candidate_id=candidate_id, threshold=threshold, pairs=pairs)


def render_candidate_near_duplicate_report(report: CandidateNearDuplicateReport) -> str:
    lines = [f"Near-duplicate pairs for candidate {report.candidate_id}", f"Threshold: {report.threshold:.2f}"]
    if report.pairs:
        for pair in report.pairs:
            lines.append(
                f"- Photos {pair.photo_a} and {pair.photo_b}: similarity {pair.similarity:.3f} "
                f"({pair.path_a} | {pair.path_b})"
            )
    else:
        lines.append("- No near-duplicate pairs crossed the threshold.")
    lines.append(report.mutation_statement)
    return "\n".join(lines)


def build_candidate_vision_stats(
    connection,
    *,
    threshold: float = 0.92,
) -> dict[int, CandidateVisionStats]:
    overall_rows = connection.execute("select overall from media_quality_scores order by overall asc").fetchall()
    overall_values = [float(row[0]) for row in overall_rows]
    overall_median = _median(overall_values)
    rows = connection.execute(
        """
        select cgi.group_id,
               avg(mqs.sharpness),
               avg(mqs.exposure),
               avg(mqs.overall),
               count(mqs.photo_id)
        from candidate_group_items cgi
        join media_quality_scores mqs on mqs.photo_id = cgi.photo_id
        where cgi.include_status = 'included'
        group by cgi.group_id
        """
    ).fetchall()
    duplicate_counts: dict[int, int] = {}
    duplicate_rows = connection.execute(
        """
        select cgi.group_id, count(*)
        from near_duplicate_pairs ndp
        join candidate_group_items cgi on cgi.photo_id = ndp.photo_a
        join candidate_group_items cgi2 on cgi2.group_id = cgi.group_id and cgi2.photo_id = ndp.photo_b
        where cgi.include_status = 'included'
          and cgi2.include_status = 'included'
          and ndp.similarity >= ?
        group by cgi.group_id
        """,
        (threshold,),
    ).fetchall()
    for row in duplicate_rows:
        duplicate_counts[int(row[0])] = int(row[1])
    return {
        int(row[0]): CandidateVisionStats(
            avg_sharpness=float(row[1]),
            avg_exposure=float(row[2]),
            avg_overall=float(row[3]),
            overall_median=overall_median,
            duplicate_pair_count=duplicate_counts.get(int(row[0]), 0),
            scored_photo_count=int(row[4]),
        )
        for row in rows
    }


def _load_index_target_rows(connection, *, photo_id: Optional[int], photo_ids: Optional[Sequence[int]]):
    if photo_ids is not None:
        normalized_ids = sorted({int(value) for value in photo_ids})
        if not normalized_ids:
            return []
        placeholders = ",".join("?" for _ in normalized_ids)
        return connection.execute(
            f"""
            select id, local_file_path
            from photos
            where id in ({placeholders})
            order by id asc
            """,
            tuple(normalized_ids),
        ).fetchall()
    return connection.execute(
        """
        select id, local_file_path
        from photos
        where (? is null or id = ?)
        order by id asc
        """,
        (photo_id, photo_id),
    ).fetchall()


def _select_photo_ids_for_benchmark(connection, *, limit: int) -> list[int]:
    rows = connection.execute(
        """
        select id
        from photos
        order by id asc
        limit ?
        """,
        (limit,),
    ).fetchall()
    return [int(row[0]) for row in rows]


def _refresh_near_duplicate_pairs(connection, *, threshold: float):
    connection.execute("delete from near_duplicate_pairs")
    candidate_rows = connection.execute("select id from candidate_groups order by id asc").fetchall()
    for row in candidate_rows:
        build_candidate_near_duplicate_report(connection, candidate_id=int(row[0]), threshold=threshold)


def _compute_basic_local_embedding(path: Path) -> list[float]:
    with Image.open(path) as image:
        prepared = ImageOps.fit(ImageOps.grayscale(image), (8, 8), method=Image.Resampling.BILINEAR)
        vector = [((pixel / 255.0) * 2.0) - 1.0 for pixel in prepared.getdata()]
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def _compute_embedding(
    path: Path,
    *,
    model_id: str,
    cache_dir: Optional[Path],
    device: str,
) -> list[float]:
    if model_id == "basic_local_v1":
        return _compute_basic_local_embedding(path)
    if model_id == "vit_b_32":
        if cache_dir is None:
            raise ValueError("vit_b_32 requires a prepared cache directory.")
        return _compute_open_clip_embedding(path, model_id=model_id, cache_dir=cache_dir, device=device)
    raise ValueError(f"Unsupported vision model '{model_id}'.")


def _compute_open_clip_embedding(
    path: Path,
    *,
    model_id: str,
    cache_dir: Path,
    device: str,
) -> list[float]:
    asset_path = ensure_prepared_vision_model(model_id=model_id, cache_dir=cache_dir)
    assert asset_path is not None
    try:
        import open_clip  # type: ignore
        import torch  # type: ignore
    except Exception as error:
        raise ValueError(
            "The open_clip_torch and torch packages are required for vit_b_32 indexing."
        ) from error
    runtime = _load_open_clip_runtime(
        model_id=model_id,
        asset_path=asset_path,
        device=device,
        open_clip_module=open_clip,
        torch_module=torch,
    )
    preprocess = runtime["preprocess"]
    model = runtime["model"]
    resolved_device = runtime["device"]
    with Image.open(path) as image:
        prepared = ImageOps.exif_transpose(image).convert("RGB")
        tensor = preprocess(prepared).unsqueeze(0).to(resolved_device)
    with torch.no_grad():
        features = model.encode_image(tensor)
        features = features / features.norm(dim=-1, keepdim=True)
    return [float(value) for value in features[0].detach().cpu().tolist()]


def _load_open_clip_runtime(
    *,
    model_id: str,
    asset_path: Path,
    device: str,
    open_clip_module,
    torch_module,
):
    model_name = _open_clip_model_name(model_id)
    resolved_device = _resolve_torch_device(torch_module, requested=device)
    model, _train_preprocess, preprocess = open_clip_module.create_model_and_transforms(
        model_name,
        pretrained=str(asset_path),
        device=resolved_device,
    )
    model.eval()
    return {
        "model": model,
        "preprocess": preprocess,
        "device": resolved_device,
    }


def _open_clip_model_name(model_id: str) -> str:
    if model_id == "vit_b_32":
        return "ViT-B-32"
    raise ValueError(f"No OpenCLIP model mapping exists for '{model_id}'.")


def _open_clip_device_warnings(*, model_id: str, device: str) -> list[str]:
    if model_id not in SETUP_ENABLED_VISION_MODELS:
        return []
    try:
        import torch  # type: ignore
    except Exception:
        return []
    resolved = _resolve_torch_device(torch, requested=device)
    if device == "auto" and resolved == "cpu":
        return ["Vision device auto-resolved to CPU; GPU/MPS acceleration was unavailable."]
    return []


def _resolve_torch_device(torch_module, *, requested: str) -> str:
    normalized = requested.strip().lower()
    if normalized == "cpu":
        return "cpu"
    if normalized == "cuda":
        if bool(torch_module.cuda.is_available()):
            return "cuda"
        raise ValueError("Vision device 'cuda' was requested but CUDA is unavailable.")
    if normalized == "mps":
        if _torch_mps_available(torch_module):
            return "mps"
        raise ValueError("Vision device 'mps' was requested but MPS is unavailable.")
    if normalized == "auto":
        if bool(torch_module.cuda.is_available()):
            return "cuda"
        if _torch_mps_available(torch_module):
            return "mps"
        return "cpu"
    raise ValueError(f"Unsupported vision device '{requested}'.")


def _torch_mps_available(torch_module) -> bool:
    backends = getattr(torch_module, "backends", None)
    mps = getattr(backends, "mps", None)
    is_available = getattr(mps, "is_available", None)
    return bool(is_available()) if callable(is_available) else False


def _serialize_embedding(values: list[float]) -> bytes:
    packed = array("f", values)
    return packed.tobytes()


def _deserialize_embedding(payload: bytes) -> list[float]:
    values = array("f")
    values.frombytes(payload)
    return list(values)


def _cosine_similarity(left: list[float], right: list[float]) -> float:
    numerator = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(value * value for value in left)) or 1.0
    right_norm = math.sqrt(sum(value * value for value in right)) or 1.0
    return numerator / (left_norm * right_norm)


def _variance(values: list[int]) -> float:
    if not values:
        return 0.0
    average = sum(values) / len(values)
    return sum((value - average) ** 2 for value in values) / len(values)


def _median(values: list[float]) -> float:
    if not values:
        return 0.0
    midpoint = len(values) // 2
    if len(values) % 2:
        return values[midpoint]
    return (values[midpoint - 1] + values[midpoint]) / 2.0


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _require_supported_model(model_id: str):
    _require_supported_model_spec(model_id)


def _require_supported_model_spec(model_id: str) -> VisionModelSpec:
    spec = VISION_MODEL_SPECS.get(model_id)
    if spec is None:
        raise ValueError(
            f"Unsupported vision model '{model_id}'. Available models: {', '.join(sorted(SUPPORTED_VISION_MODELS))}."
        )
    return spec


def _load_hf_model_info(repo_id: str):
    try:
        from huggingface_hub import HfApi
    except Exception as error:
        raise ValueError("The huggingface_hub package is required for vision model downloads.") from error
    return HfApi().model_info(repo_id)


def _download_hf_asset(*, repo_id: str, filename: str, target_dir: Path) -> str:
    try:
        from huggingface_hub import hf_hub_download
    except Exception as error:
        raise ValueError("The huggingface_hub package is required for vision model downloads.") from error
    return str(
        hf_hub_download(
            repo_id=repo_id,
            filename=filename,
            local_dir=target_dir,
        )
    )


def _resolve_hf_asset(metadata, spec: VisionModelSpec) -> tuple[str, str]:
    siblings = getattr(metadata, "siblings", None) or []
    for filename in spec.candidate_filenames:
        for sibling in siblings:
            sibling_name = getattr(sibling, "rfilename", None)
            lfs = getattr(sibling, "lfs", None)
            if sibling_name != filename or lfs is None:
                continue
            sha256_value = getattr(lfs, "sha256", None)
            if not sha256_value:
                continue
            return filename, str(sha256_value)
    raise ValueError(
        f"Could not resolve a downloadable asset with SHA256 metadata for {spec.model_id} from {spec.repo_id}."
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
