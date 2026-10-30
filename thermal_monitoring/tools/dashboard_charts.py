"""대시보드 온도 추이 그래프와 상태 게이지 그리기.

모든 함수는 전달받은 Tk Canvas에만 그림을 그리며 대시보드 상태를 직접
바꾸지 않는다. 마우스 툴팁에 필요한 점 좌표는 반환값으로 돌려준다.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Optional

import tkinter as tk

from ..analysis.threshold import Status
from .dashboard_theme import COLORS

# (canvas x, canvas y, 촬영 시각, 최대 온도)
TrendPoint = tuple[float, float, datetime, float]

TOOLTIP_TAG = "trend_tooltip"
TOOLTIP_HIT_RADIUS = 14
AXIS_COLOR = "#6f7b84"


def downsample_temperature_history(history, max_points):
    """Keep graph drawing light while preserving the hottest point per bucket."""
    if len(history) <= max_points:
        return list(history)
    bucket_size = math.ceil(len(history) / max_points)
    reduced = []
    for start in range(0, len(history), bucket_size):
        bucket = history[start:start + bucket_size]
        reduced.append(max(bucket, key=lambda point: point[1]))
    reduced.sort(key=lambda point: point[0])
    return reduced


def draw_temperature_trend(
    canvas: tk.Canvas,
    history: list[tuple[datetime, float]],
    *,
    baseline: float,
    warning_temp: float,
    critical_temp: float,
    max_points: int,
) -> list[TrendPoint]:
    """온도 추이 선 그래프를 그리고 툴팁용 점 좌표를 반환한다."""
    canvas.delete("all")
    hover_points: list[TrendPoint] = []
    display_history = downsample_temperature_history(history, max_points)

    width = max(canvas.winfo_width(), 480)
    height = max(canvas.winfo_height(), 220)
    left, top, right, bottom = 54, 18, width - 18, height - 36
    values = [value for _, value in display_history]
    y_min = min([baseline, *values], default=baseline) - 5
    y_max = max([critical_temp, *values], default=critical_temp) + 5
    if y_max <= y_min:
        y_max = y_min + 10

    def y_for(value):
        return bottom - (value - y_min) / (y_max - y_min) * (bottom - top)

    canvas.create_line(left, top, left, bottom, fill=AXIS_COLOR)
    canvas.create_line(left, bottom, right, bottom, fill=AXIS_COLOR)
    threshold_lines = (
        (warning_temp, "경고 기준", COLORS["orange"]),
        (critical_temp, "위험 기준", COLORS["red"]),
    )
    for value, label, color in threshold_lines:
        y = y_for(value)
        canvas.create_line(left, y, right, y, fill=color, dash=(5, 3))
        canvas.create_text(
            right - 4,
            y - 8,
            anchor="e",
            text=f"{label} {value:.1f}°C",
            fill=color,
            font=("맑은 고딕", 8, "bold"),
        )
    canvas.create_text(
        8,
        top,
        anchor="nw",
        text=f"{y_max:.0f}",
        fill=COLORS["muted"],
        font=("맑은 고딕", 8),
    )
    canvas.create_text(
        8,
        bottom - 10,
        anchor="nw",
        text=f"{y_min:.0f}",
        fill=COLORS["muted"],
        font=("맑은 고딕", 8),
    )

    if len(display_history) < 2:
        if display_history:
            captured_at, value = display_history[0]
            canvas.create_text(
                left,
                bottom + 18,
                anchor="w",
                text=captured_at.strftime("%H:%M:%S"),
                fill=COLORS["muted"],
                font=("맑은 고딕", 8),
            )
            canvas.create_oval(
                left - 3,
                y_for(value) - 3,
                left + 3,
                y_for(value) + 3,
                fill=COLORS["green"],
                outline="",
            )
            hover_points.append((left, y_for(value), captured_at, float(value)))
        canvas.create_text(
            (left + right) // 2,
            (top + bottom) // 2,
            text="촬영 데이터가 쌓이면 온도 추이가 표시됩니다.",
            fill=COLORS["muted"],
            font=("맑은 고딕", 10),
        )
        return hover_points

    points = []
    count = len(display_history)
    for index, (captured_at, value) in enumerate(display_history):
        x = left + index / max(1, count - 1) * (right - left)
        y = y_for(value)
        points.extend((x, y))
        hover_points.append((x, y, captured_at, float(value)))
    canvas.create_line(*points, fill=COLORS["green"], width=3, smooth=True)
    for x, y, _, _ in hover_points:
        canvas.create_oval(
            x - 3,
            y - 3,
            x + 3,
            y + 3,
            fill=COLORS["green"],
            outline=COLORS["dark"],
        )

    tick_count = min(5, count)
    tick_indexes = sorted({
        round(position * (count - 1) / max(1, tick_count - 1))
        for position in range(tick_count)
    })
    span = display_history[-1][0] - display_history[0][0]
    if span >= timedelta(days=1):
        tick_format = "%m-%d %H:%M"
    else:
        tick_format = "%H:%M:%S"
    for tick_index in tick_indexes:
        captured_at, _ = display_history[tick_index]
        x = left + tick_index / max(1, count - 1) * (right - left)
        canvas.create_line(x, bottom, x, bottom + 5, fill=AXIS_COLOR)
        if tick_index == 0:
            anchor = "w"
        elif tick_index == count - 1:
            anchor = "e"
        else:
            anchor = "center"
        canvas.create_text(
            x,
            bottom + 18,
            anchor=anchor,
            text=captured_at.strftime(tick_format),
            fill=COLORS["muted"],
            font=("맑은 고딕", 8),
        )
    return hover_points


def draw_status_gauge(
    canvas: tk.Canvas,
    status: Status,
    latest_temp: Optional[float],
) -> None:
    """Draw the latest NORMAL/WARNING/CRITICAL state as a semicircle gauge."""
    canvas.delete("all")
    width = max(canvas.winfo_width(), 260)
    height = max(canvas.winfo_height(), 210)
    center_x = width / 2
    center_y = min(height - 48, 155)
    radius = min(width * 0.39, center_y - 28)
    bbox = (
        center_x - radius,
        center_y - radius,
        center_x + radius,
        center_y + radius,
    )

    canvas.create_text(
        center_x,
        16,
        text="현재 온도 상태",
        fill=COLORS["text"],
        font=("맑은 고딕", 11, "bold"),
    )
    # Tk의 0도는 오른쪽이므로 위험→경고→정상 순서로 반원을 그린다.
    for start, extent, color in (
        (4, 54, COLORS["red"]),
        (63, 54, COLORS["orange"]),
        (122, 54, COLORS["green"]),
    ):
        canvas.create_arc(
            *bbox,
            start=start,
            extent=extent,
            style="arc",
            outline=color,
            width=22,
        )

    state_angles = {
        Status.NORMAL: 149,
        Status.WARNING: 90,
        Status.CRITICAL: 31,
    }
    state_labels = {
        Status.NORMAL: ("정상", COLORS["green"]),
        Status.WARNING: ("경고", COLORS["orange"]),
        Status.CRITICAL: ("위험", COLORS["red"]),
    }
    angle = math.radians(state_angles.get(status, 149))
    needle_length = radius * 0.68
    needle_x = center_x + math.cos(angle) * needle_length
    needle_y = center_y - math.sin(angle) * needle_length
    canvas.create_line(
        center_x,
        center_y,
        needle_x,
        needle_y,
        fill="white",
        width=6,
        capstyle="round",
    )
    canvas.create_oval(
        center_x - 10,
        center_y - 10,
        center_x + 10,
        center_y + 10,
        fill="white",
        outline=COLORS["muted"],
        width=2,
    )

    label, state_color = state_labels.get(
        status,
        ("확인 중", COLORS["muted"]),
    )
    if latest_temp is not None:
        temperature_text = f"{latest_temp:.1f} °C"
    else:
        temperature_text = "측정 대기"
    label_y = center_y + 26
    canvas.create_text(
        center_x,
        label_y,
        text=f"{label}  {temperature_text}",
        fill=state_color,
        font=("맑은 고딕", 14, "bold"),
    )
    canvas.create_text(
        center_x - radius * 0.76,
        center_y + 3,
        text="정상",
        fill=COLORS["green"],
        font=("맑은 고딕", 9, "bold"),
    )
    canvas.create_text(
        center_x,
        center_y - radius - 15,
        text="경고",
        fill=COLORS["orange"],
        font=("맑은 고딕", 9, "bold"),
    )
    canvas.create_text(
        center_x + radius * 0.76,
        center_y + 3,
        text="위험",
        fill=COLORS["red"],
        font=("맑은 고딕", 9, "bold"),
    )


def clear_trend_tooltip(canvas: tk.Canvas) -> None:
    canvas.delete(TOOLTIP_TAG)


def show_trend_tooltip(
    canvas: tk.Canvas,
    hover_points: list[TrendPoint],
    mouse_x: int,
    mouse_y: int,
) -> None:
    """마우스와 가장 가까운 점의 촬영 시각과 온도를 툴팁으로 표시한다."""
    clear_trend_tooltip(canvas)
    if not hover_points:
        return
    nearest = min(
        hover_points,
        key=lambda point: (point[0] - mouse_x) ** 2 + (point[1] - mouse_y) ** 2,
    )
    x, y, captured_at, temperature = nearest
    distance_squared = (x - mouse_x) ** 2 + (y - mouse_y) ** 2
    if distance_squared > TOOLTIP_HIT_RADIUS ** 2:
        return

    text = f"{captured_at:%Y-%m-%d %H:%M:%S}\n최대 온도 {temperature:.1f} °C"
    place_left = x > canvas.winfo_width() - 190
    place_below = y < 65
    text_x = x - 12 if place_left else x + 12
    text_y = y + 12 if place_below else y - 12
    if place_left and place_below:
        anchor = "ne"
    elif place_left:
        anchor = "se"
    elif place_below:
        anchor = "nw"
    else:
        anchor = "sw"

    text_id = canvas.create_text(
        text_x,
        text_y,
        anchor=anchor,
        text=text,
        fill="white",
        font=("맑은 고딕", 9, "bold"),
        tags=TOOLTIP_TAG,
    )
    bbox = canvas.bbox(text_id)
    if bbox:
        padding = 6
        background_id = canvas.create_rectangle(
            bbox[0] - padding,
            bbox[1] - padding,
            bbox[2] + padding,
            bbox[3] + padding,
            fill="#202a32",
            outline=COLORS["green"],
            tags=TOOLTIP_TAG,
        )
        canvas.tag_lower(background_id, text_id)
