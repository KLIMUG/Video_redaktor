"""Проверки модели монтажа и валидации времени."""

from __future__ import annotations

from pathlib import Path

import pytest

from video_editor.media import MediaInfo
from video_editor.timeline import Crop, EditError, Project, parse_time


def project(duration: float = 10, width: int = 320, height: int = 240) -> Project:
    return Project.from_media(MediaInfo(
        Path("source.mp4"), duration, width, height, True, {
            "streams": [{"codec_type": "video", "width": width, "height": height}],
        },
    ))


def test_initial_segments_follow_source() -> None:
    p = project()
    assert p.source_path == Path("source.mp4")
    assert [(s.start_ms, s.end_ms, s.speed) for s in p.segments] == [(0, 10_000, 1.0)]
    assert p.output_duration == 10
    assert p.output_size == (320, 240)


def test_trim_cut_and_speed_are_in_source_coordinates() -> None:
    p = project()
    p.trim(1, 9)
    p.cut(4, 5)
    p.speed(2, 3, 2)
    assert [(s.start_ms, s.end_ms, s.speed) for s in p.segments] == [
        (1000, 2000, 1), (2000, 3000, 2), (3000, 4000, 1),
        (5000, 9000, 1),
    ]
    assert p.output_duration == pytest.approx(6.5)
    assert len(p.operations) == 3


def test_overlapping_effects_split_and_multiply() -> None:
    p = project()
    p.speed(1, 5, 2)
    p.speed(4, 7, 2)
    p.color(2, 6, 0.2, 1.1, 0.5)
    assert [(s.start_ms, s.end_ms, s.speed) for s in p.segments] == [
        (0, 1000, 1), (1000, 2000, 2), (2000, 4000, 2),
        (4000, 5000, 4), (5000, 6000, 2), (6000, 7000, 2),
        (7000, 10000, 1),
    ]
    assert p.segments[2].brightness == 0.2
    assert p.segments[2].contrast == pytest.approx(1.1)
    assert p.segments[2].saturation == 0.5


def test_color_all_and_reset() -> None:
    p = project()
    p.color(0, 10, -0.1, 1.2, 1.4)
    assert all(s.brightness == -0.1 and s.contrast == 1.2 for s in p.segments)
    p.reset_color()
    assert all((s.brightness, s.contrast, s.saturation) == (0, 1, 1) for s in p.segments)


def test_crop_presets_and_rotation() -> None:
    p = project()
    crop = p.centered_crop((1, 1))
    assert (crop.width, crop.height) == (240, 240)
    p.set_crop(crop)
    p.set_rotation(90)
    assert p.output_size == (240, 240)
    p.set_crop(Crop(0, 0, 160, 120))
    p.set_rotation(270)
    assert p.output_size == (120, 160)


@pytest.mark.parametrize("value, expected", [
    ("12.345", 12.345), ("01:02.500", 62.5), ("01:02:03,004", 3723.004),
])
def test_parse_time(value: str, expected: float) -> None:
    assert parse_time(value) == pytest.approx(expected)


@pytest.mark.parametrize("value", ["", "-1", "nan", "inf", "1:60", "1:2:60", "abc"])
def test_invalid_time(value: str) -> None:
    with pytest.raises(EditError):
        parse_time(value)


def test_reject_invalid_ranges_and_cut_everything() -> None:
    p = project()
    with pytest.raises(EditError):
        p.trim(3, 3)
    with pytest.raises(EditError):
        p.cut(-1, 2)
    with pytest.raises(EditError):
        p.cut(0, 10)
    p.cut(2, 8)
    with pytest.raises(EditError):
        p.cut(0, 10)


def test_invalid_edit_leaves_project_unchanged() -> None:
    p = project()
    p.trim(1, 9)
    original_segments = list(p.segments)
    original_operations = list(p.operations)
    invalid_operations = (
        lambda: p.trim(8, 2),
        lambda: p.cut(0, 10),
        lambda: p.speed(2, 3, 0),
        lambda: p.color(2, 3, 2, 1, 1),
        lambda: p.color(2, 3, 0, 2.1, 1),
        lambda: p.color(2, 3, 0, 1, 3.1),
        lambda: p.set_crop(Crop(0, 0, 321, 240)),
        lambda: p.set_rotation(45),
    )
    for operation in invalid_operations:
        with pytest.raises(EditError):
            operation()
        assert p.segments == original_segments
        assert p.operations == original_operations


def test_crop_bounds_and_h264_dimensions() -> None:
    p = project()
    for crop in (Crop(0, 0, 161, 120), Crop(300, 0, 40, 40), Crop(0, -2, 40, 40)):
        with pytest.raises(EditError):
            p.set_crop(crop)
    with pytest.raises(EditError, match="чётные"):
        Project.from_media(MediaInfo(Path("odd.mp4"), 1, 321, 241, False, {
            "streams": [{"codec_type": "video", "width": 321, "height": 241}],
        }))
