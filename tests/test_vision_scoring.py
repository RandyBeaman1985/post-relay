import hashlib
from pathlib import Path
import time
from types import SimpleNamespace

from PIL import Image, ImageDraw, ImageFilter
from typer.testing import CliRunner

from post_relay.cli import app
from post_relay.db import connect_db, initialize_db
from post_relay.recommendations import build_candidate_rankings
from post_relay.vision import (
    benchmark_vision_index_audit,
    benchmark_vision_index,
    build_candidate_near_duplicate_report,
    build_vision_status,
    compute_quality_scores,
    index_vision_features,
    prepare_vision_model_assets,
    render_candidate_near_duplicate_report,
    render_vision_benchmark_audit_report,
    render_vision_benchmark_report,
    render_vision_status,
    VisionSetupResult,
)


runner = CliRunner()


def test_compute_quality_scores_prefers_sharp_balanced_image(tmp_path: Path):
    sharp_path = tmp_path / "sharp.png"
    blurry_path = tmp_path / "blurry.png"
    balanced_path = tmp_path / "balanced.png"
    clipped_path = tmp_path / "clipped.png"
    _make_checkerboard(sharp_path)
    Image.open(sharp_path).filter(ImageFilter.GaussianBlur(radius=5)).save(blurry_path)
    Image.new("RGB", (160, 160), color=(120, 120, 120)).save(balanced_path)
    Image.new("RGB", (160, 160), color=(255, 255, 255)).save(clipped_path)

    sharp_score = compute_quality_scores(sharp_path)
    blurry_score = compute_quality_scores(blurry_path)
    balanced_score = compute_quality_scores(balanced_path)
    clipped_score = compute_quality_scores(clipped_path)

    assert sharp_score.sharpness > blurry_score.sharpness
    assert balanced_score.exposure > clipped_score.exposure
    assert sharp_score.overall > blurry_score.overall


def test_index_vision_features_is_idempotent_and_reindexes_changed_file(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)
    original_bytes = photo_path.read_bytes()

    first = index_vision_features(connection, model_id="basic_local_v1")
    second = index_vision_features(connection, model_id="basic_local_v1")

    assert first.processed_count == 1
    assert first.skipped_count == 0
    assert second.processed_count == 0
    assert second.skipped_count == 1
    assert photo_path.read_bytes() == original_bytes

    time.sleep(0.01)
    Image.new("RGB", (160, 160), color=(40, 80, 160)).save(photo_path)
    third = index_vision_features(connection, model_id="basic_local_v1")

    assert third.processed_count == 1
    assert third.skipped_count == 0


def test_indexed_embeddings_are_stable_across_forced_runs(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)

    first = index_vision_features(connection, model_id="basic_local_v1", force=True)
    first_payload = connection.execute(
        "select embedding from media_embeddings where photo_id = 1 and model_id = 'basic_local_v1'"
    ).fetchone()[0]
    second = index_vision_features(connection, model_id="basic_local_v1", force=True)
    second_payload = connection.execute(
        "select embedding from media_embeddings where photo_id = 1 and model_id = 'basic_local_v1'"
    ).fetchone()[0]

    assert first.processed_count == 1
    assert second.processed_count == 1
    assert first_payload == second_payload


def test_prepare_vision_model_assets_downloads_and_verifies_sha256(tmp_path: Path):
    cache_dir = tmp_path / "models"
    expected_payload = b"verified-model-payload"
    expected_sha256 = hashlib.sha256(expected_payload).hexdigest()

    def fake_info_loader(repo_id: str):
        assert repo_id == "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
        return SimpleNamespace(
            siblings=[
                SimpleNamespace(
                    rfilename="open_clip_model.safetensors",
                    lfs=SimpleNamespace(sha256=expected_sha256),
                )
            ]
        )

    def fake_downloader(*, repo_id: str, filename: str, target_dir: Path):
        assert repo_id == "laion/CLIP-ViT-B-32-laion2B-s34B-b79K"
        assert filename == "open_clip_model.safetensors"
        target_path = target_dir / filename
        target_path.write_bytes(expected_payload)
        return str(target_path)

    result = prepare_vision_model_assets(
        model_id="vit_b_32",
        cache_dir=cache_dir,
        info_loader=fake_info_loader,
        downloader=fake_downloader,
    )
    manifest_path = cache_dir / "vit_b_32" / "post_relay_model_manifest.json"

    assert result.downloaded is True
    assert result.sha256 == expected_sha256
    assert result.asset_path == cache_dir / "vit_b_32" / "open_clip_model.safetensors"
    assert manifest_path.exists()
    assert f'"sha256": "{expected_sha256}"' in manifest_path.read_text(encoding="utf-8")


def test_index_vision_features_uses_vit_b32_embedding_path_when_prepared(tmp_path: Path, monkeypatch):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)
    cache_dir = tmp_path / "models"
    model_dir = cache_dir / "vit_b_32"
    model_dir.mkdir(parents=True)
    asset_path = model_dir / "open_clip_pytorch_model.bin"
    asset_path.write_bytes(b"fake-weights")
    (model_dir / "post_relay_model_manifest.json").write_text(
        '{"model_id":"vit_b_32","filename":"open_clip_pytorch_model.bin","sha256":"abc"}',
        encoding="utf-8",
    )
    calls: dict[str, object] = {}

    def fake_compute_open_clip_embedding(path: Path, *, model_id: str, cache_dir: Path, device: str):
        calls["path"] = path
        calls["model_id"] = model_id
        calls["cache_dir"] = cache_dir
        calls["device"] = device
        return [0.25, 0.75]

    monkeypatch.setattr("post_relay.vision._compute_open_clip_embedding", fake_compute_open_clip_embedding)
    result = index_vision_features(connection, model_id="vit_b_32", cache_dir=cache_dir, device="cpu")
    stored = connection.execute(
        "select model_id, embedding_dim from media_embeddings where photo_id = 1"
    ).fetchone()

    assert result.processed_count == 1
    assert calls == {
        "path": photo_path,
        "model_id": "vit_b_32",
        "cache_dir": cache_dir,
        "device": "cpu",
    }
    assert stored == ("vit_b_32", 2)


def test_resolve_torch_device_auto_falls_back_to_cpu_when_acceleration_missing():
    from post_relay.vision import _resolve_torch_device

    fake_torch = SimpleNamespace(
        cuda=SimpleNamespace(is_available=lambda: False),
        backends=SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False)),
    )

    assert _resolve_torch_device(fake_torch, requested="auto") == "cpu"


def test_benchmark_vision_index_reports_target_pass_and_jsonable_metrics(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)
    calls: dict[str, object] = {}

    def fake_indexer(connection, *, model_id, cache_dir, device, photo_ids, force, near_dup_threshold):
        calls["photo_ids"] = list(photo_ids)
        calls["model_id"] = model_id
        calls["device"] = device
        return SimpleNamespace(
            processed_count=1,
            skipped_count=0,
            missing_count=0,
            warnings=[],
        )

    timestamps = iter([100.0, 101.5])
    report = benchmark_vision_index(
        connection,
        model_id="basic_local_v1",
        cache_dir=None,
        device="cpu",
        sample_size=1,
        target_photo_count=1,
        target_max_seconds=300.0,
        indexer=fake_indexer,
        time_func=lambda: next(timestamps),
    )
    rendered = render_vision_benchmark_report(report)

    assert calls == {"photo_ids": [1], "model_id": "basic_local_v1", "device": "cpu"}
    assert report.meets_prd_target is True
    assert report.total_seconds == 1.5
    assert report.photos_per_second == 1 / 1.5
    assert report.benchmark_run_id.startswith("vision-benchmark-basic_local_v1-")
    assert report.effective_device == "cpu"
    assert "Benchmark run: vision-benchmark-basic_local_v1-" in rendered
    assert "Device request: cpu" in rendered
    assert "Effective device: cpu" in rendered
    assert "PRD AC5.2 target: PASS" in rendered
    assert "Throughput: 0.67 photos/sec" in rendered


def test_benchmark_vision_index_warns_when_corpus_is_too_small(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)

    report = benchmark_vision_index(
        connection,
        model_id="basic_local_v1",
        sample_size=1,
        target_photo_count=1000,
        indexer=lambda *args, **kwargs: SimpleNamespace(
            processed_count=1,
            skipped_count=0,
            missing_count=0,
            warnings=[],
        ),
        time_func=iter([0.0, 2.0]).__next__,
    )

    assert report.meets_prd_target is None
    assert any("not directly evaluable" in warning for warning in report.warnings)


def test_benchmark_vision_index_audit_collects_missing_photo_failure(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)

    report = benchmark_vision_index_audit(connection, model_id="basic_local_v1", sample_size=10)
    rendered = render_vision_benchmark_audit_report(report)

    assert report.ac5_2_status == "FAIL"
    assert report.benchmark_report is None
    assert report.failures == ["No photos are available to benchmark."]
    assert "Vision benchmark audit" in rendered


def test_benchmark_vision_index_audit_wraps_successful_benchmark(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    photo_path = tmp_path / "scene.png"
    _make_checkerboard(photo_path)
    _seed_photo(connection, photo_id=1, path=photo_path)

    report = benchmark_vision_index_audit(connection, model_id="basic_local_v1", sample_size=1, target_photo_count=1)

    assert report.benchmark_report is not None
    assert report.ac5_2_status in {"PASS", "FAIL"}
    assert report.failures == []


def test_candidate_near_duplicate_report_flags_similar_pairs(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    third = tmp_path / "third.png"
    _make_checkerboard(first)
    _make_checkerboard(second)
    Image.new("RGB", (160, 160), color=(0, 0, 0)).save(third)
    _seed_candidate(connection, candidate_id=1, items=[first, second, third])

    index_vision_features(connection, model_id="basic_local_v1")
    report = build_candidate_near_duplicate_report(connection, candidate_id=1, threshold=0.98)
    rendered = render_candidate_near_duplicate_report(report)

    assert len(report.pairs) == 1
    assert {report.pairs[0].photo_a, report.pairs[0].photo_b} == {1, 2}
    assert report.pairs[0].similarity >= 0.98
    assert "Near-duplicate pairs for candidate 1" in rendered


def test_candidate_rankings_include_vision_signal_lines_when_present(tmp_path: Path):
    connection = connect_db(tmp_path / "post_relay.sqlite")
    initialize_db(connection)
    strong_first = tmp_path / "strong-first.png"
    strong_second = tmp_path / "strong-second.png"
    weak_only = tmp_path / "weak-only.png"
    _make_checkerboard(strong_first)
    _make_checkerboard(strong_second)
    Image.new("RGB", (160, 160), color=(255, 255, 255)).save(weak_only)
    _seed_candidate(connection, candidate_id=1, title="Strong set", items=[strong_first, strong_second])
    _seed_candidate(connection, candidate_id=2, title="Weak set", items=[weak_only], start_photo_id=10)

    index_vision_features(connection, model_id="basic_local_v1")
    rankings = build_candidate_rankings(connection, limit=2, vision_enabled=True)

    assert rankings[0].candidate_id == 1
    assert any(item.startswith("Vision: avg sharpness") for item in rankings[0].score_breakdown)
    assert any(item.startswith("Vision: duplicate pairs") for item in rankings[0].score_breakdown)


def test_vision_status_and_cli_dedupe_are_read_only(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    _make_checkerboard(first)
    _make_checkerboard(second)
    _seed_candidate(connection, candidate_id=1, items=[first, second])

    index_vision_features(connection, model_id="basic_local_v1")
    status = build_vision_status(connection)
    rendered = render_vision_status(status)
    draft_count_before = connection.execute("select count(*) from drafts").fetchone()[0]

    dedupe_result = runner.invoke(
        app,
        ["vision", "dedupe", "--candidate-id", "1", "--threshold", "0.98", "--db", str(db_path)],
    )

    draft_count_after = connection.execute("select count(*) from drafts").fetchone()[0]
    assert status.embeddings_count == 2
    assert "Vision coverage" in rendered
    assert dedupe_result.exit_code == 0
    assert "Near-duplicate pairs for candidate 1" in dedupe_result.output
    assert draft_count_after == draft_count_before


def test_cli_recommendations_candidates_can_disable_vision_with_config(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    strong_first = tmp_path / "strong-first.png"
    strong_second = tmp_path / "strong-second.png"
    _make_checkerboard(strong_first)
    _make_checkerboard(strong_second)
    _seed_candidate(connection, candidate_id=1, title="Strong set", items=[strong_first, strong_second])
    index_vision_features(connection, model_id="basic_local_v1")
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        "\n".join(
            [
                "photo_sources:",
                "  - name: processed",
                f"    root: {tmp_path.as_posix()}",
                "    source_type: processed_folder",
                "    enabled: true",
                "vision:",
                "  enabled: false",
                "  default_model: basic_local_v1",
            ]
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["recommendations", "candidates", "--limit", "1", "--config", str(config_path), "--db", str(db_path)],
    )

    assert result.exit_code == 0
    assert "Vision:" not in result.output


def test_cli_vision_setup_uses_configured_cache_dir(tmp_path: Path, monkeypatch):
    config_path = tmp_path / "photo_sources.yaml"
    expected_cache_dir = tmp_path / "custom-model-cache"
    config_path.write_text(
        "\n".join(
            [
                "vision:",
                "  model_cache_dir: " + expected_cache_dir.as_posix(),
            ]
        ),
        encoding="utf-8",
    )
    captured: dict[str, object] = {}

    def fake_prepare(*, model_id: str, cache_dir: Path, info_loader=None, downloader=None):
        captured["model_id"] = model_id
        captured["cache_dir"] = cache_dir
        return VisionSetupResult(
            model_id=model_id,
            cache_dir=cache_dir / model_id,
            asset_path=cache_dir / model_id / "weights.bin",
            sha256="abc123",
            downloaded=True,
            message="prepared",
        )

    monkeypatch.setattr("post_relay.cli.prepare_vision_model_assets", fake_prepare)
    result = runner.invoke(app, ["vision", "setup", "--model", "vit_b_32", "--config", str(config_path)])

    assert result.exit_code == 0
    assert captured == {"model_id": "vit_b_32", "cache_dir": expected_cache_dir}
    assert "Vision model setup" in result.output
    assert "custom-model-cache" in result.output


def test_cli_vision_index_requires_prepared_model_assets(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text(
        "\n".join(
            [
                "vision:",
                "  model_cache_dir: " + (tmp_path / "models").as_posix(),
            ]
        ),
        encoding="utf-8",
    )

    result = runner.invoke(
        app,
        ["vision", "index", "--model", "vit_b_32", "--config", str(config_path), "--db", str(db_path)],
    )

    assert result.exit_code != 0
    assert "Vision model vit_b_32 is not prepared" in result.output
    assert "vision setup" in result.output


def test_cli_vision_benchmark_writes_json_artifact(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text("vision:\n  model_cache_dir: " + (tmp_path / "models").as_posix(), encoding="utf-8")
    json_path = tmp_path / "artifacts" / "vision-benchmark.json"

    def fake_benchmark(connection, *, model_id, cache_dir, device, sample_size, near_dup_threshold):
        return SimpleNamespace(
            benchmark_run_id="vision-benchmark-basic_local_v1-abc12345",
            model_id=model_id,
            requested_device=device,
            effective_device="cpu",
            requested_sample_size=sample_size,
            available_photo_count=12,
            benchmarked_photo_count=12,
            processed_count=12,
            skipped_count=0,
            missing_count=0,
            total_seconds=24.0,
            photos_per_second=0.5,
            target_photo_count=1000,
            target_max_seconds=300.0,
            meets_prd_target=None,
            machine="arm64",
            platform_name="macOS-test",
            python_version="3.11.0",
            warnings=["PRD AC5.2 target not directly evaluable: benchmarked 12 photos, needs 1000."],
            mutation_statement="Benchmark only mutates local vision indexing tables.",
        )

    monkeypatch.setattr("post_relay.cli.benchmark_vision_index", fake_benchmark)
    result = runner.invoke(
        app,
        [
            "vision",
            "benchmark",
            "--model",
            "basic_local_v1",
            "--sample-size",
            "12",
            "--config",
            str(config_path),
            "--json-out",
            str(json_path),
            "--db",
            str(db_path),
        ],
    )

    assert result.exit_code == 0
    assert "Vision benchmark evidence" in result.output
    assert "Benchmark run: vision-benchmark-basic_local_v1-abc12345" in result.output
    assert "Benchmark JSON written to" in result.output
    assert json_path.exists()


def test_cli_vision_benchmark_audit_writes_fail_json_artifact(tmp_path: Path):
    db_path = tmp_path / "post_relay.sqlite"
    connection = connect_db(db_path)
    initialize_db(connection)
    config_path = tmp_path / "photo_sources.yaml"
    config_path.write_text("vision:\n  model_cache_dir: " + (tmp_path / "models").as_posix(), encoding="utf-8")
    json_path = tmp_path / "artifacts" / "vision-benchmark.json"

    result = runner.invoke(
        app,
        [
            "vision",
            "benchmark-audit",
            "--model",
            "basic_local_v1",
            "--sample-size",
            "12",
            "--config",
            str(config_path),
            "--json-out",
            str(json_path),
            "--db",
            str(db_path),
        ],
    )

    payload = __import__("json").loads(json_path.read_text(encoding="utf-8"))
    assert result.exit_code == 2
    assert "Vision benchmark audit" in result.output
    assert "Benchmark audit JSON written to" in result.output
    assert payload["ac5_2_status"] == "FAIL"
    assert payload["failures"] == ["No photos are available to benchmark."]


def _make_checkerboard(path: Path):
    image = Image.new("RGB", (160, 160), color=(0, 0, 0))
    draw = ImageDraw.Draw(image)
    tile = 20
    for y in range(0, 160, tile):
        for x in range(0, 160, tile):
            if (x // tile + y // tile) % 2 == 0:
                draw.rectangle((x, y, x + tile - 1, y + tile - 1), fill=(255, 255, 255))
    image.save(path)


def _seed_photo(connection, *, photo_id: int, path: Path):
    connection.execute(
        "insert into photo_sources (id, name, root, source_type) values (1, 'processed', ?, 'local')",
        (str(path.parent),),
    )
    connection.execute(
        """
        insert into photos (id, source_id, source_name, local_file_path, source_type, inferred_year, width, height)
        values (?, 1, 'processed', ?, 'local', 2026, 160, 160)
        """,
        (photo_id, path.as_posix()),
    )
    connection.commit()


def _seed_candidate(connection, *, candidate_id: int, items: list[Path], title: str = "Candidate", start_photo_id: int = 1):
    if connection.execute("select 1 from photo_sources where id = 1").fetchone() is None:
        connection.execute(
            "insert into photo_sources (id, name, root, source_type) values (1, 'processed', ?, 'local')",
            (str(items[0].parent),),
        )
    connection.execute(
        """
        insert into candidate_groups (id, title, source_name, source_folder, source_year, post_type_recommendation, reason)
        values (?, ?, 'processed', ?, 2026, 'carousel', 'vision test candidate')
        """,
        (candidate_id, title, f"2026/{title.lower().replace(' ', '-')}",),
    )
    for offset, path in enumerate(items):
        photo_id = start_photo_id + offset
        connection.execute(
            """
            insert into photos (id, source_id, source_name, local_file_path, source_type, inferred_year, width, height)
            values (?, 1, 'processed', ?, 'local', 2026, 160, 160)
            """,
            (photo_id, path.as_posix()),
        )
        connection.execute(
            """
            insert into candidate_group_items (group_id, photo_id, sort_order, role, include_status)
            values (?, ?, ?, ?, 'included')
            """,
            (candidate_id, photo_id, offset + 1, "lead" if offset == 0 else "support"),
        )
    connection.commit()
