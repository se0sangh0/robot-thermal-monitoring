"""Resizable Tkinter dialog for ROI editing."""

from __future__ import annotations

from dataclasses import dataclass
from copy import deepcopy
from pathlib import Path
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

import cv2
import numpy as np
from PIL import Image, ImageTk

from ..config import (
    RoiEntry, factory_mode_enabled, load_config, require_approved_config, resolve_runtime_path,
    save_collection_config,
)
from .tk_controls import BUTTON_FONT, grid_button_row, icon_image, icon_label, wrap_to_width


try:
    _LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # Pillow < 9.1
    _LANCZOS = Image.LANCZOS


@dataclass(frozen=True)
class ImageRect:
    x: int
    y: int
    width: int
    height: int
    scale: float

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height

    def to_source(self, x: int, y: int) -> tuple[int, int]:
        return (
            int((x - self.x) / self.scale),
            int((y - self.y) / self.scale),
        )

    def to_canvas(self, x: float, y: float) -> tuple[int, int]:
        return (
            self.x + int(x * self.scale),
            self.y + int(y * self.scale),
        )


def fit_image_rect(
    source_width: int,
    source_height: int,
    area_x: int,
    area_y: int,
    area_width: int,
    area_height: int,
) -> ImageRect:
    """Fit an image inside an area without changing its aspect ratio."""
    usable_width = max(1, area_width)
    usable_height = max(1, area_height)
    scale = min(usable_width / source_width, usable_height / source_height)
    width = max(1, int(source_width * scale))
    height = max(1, int(source_height * scale))
    return ImageRect(
        area_x + (usable_width - width) // 2,
        area_y + (usable_height - height) // 2,
        width,
        height,
        scale,
    )


def calibration_hull_canvas_points(
    hull: np.ndarray | None,
    image_rect: ImageRect,
) -> list[int]:
    """Convert the saved Visual calibration hull to Tk canvas coordinates."""
    if hull is None:
        return []
    points = np.asarray(hull, dtype=np.float32).reshape(-1, 2)
    if len(points) < 3:
        return []
    canvas_points: list[int] = []
    for x, y in points:
        canvas_points.extend(image_rect.to_canvas(float(x), float(y)))
    return canvas_points


def roi_is_inside_calibration_hull(roi: dict, hull: np.ndarray | None) -> bool:
    """ROI의 네 꼭짓점이 모두 캘리브레이션 Hull 내부인지 확인한다."""
    if hull is None:
        return True
    return all(
        cv2.pointPolygonTest(hull, (float(x), float(y)), False) >= 0
        for x, y in (
            (roi["x1"], roi["y1"]),
            (roi["x2"], roi["y1"]),
            (roi["x2"], roi["y2"]),
            (roi["x1"], roi["y2"]),
        )
    )


def roi_coordinate_text(roi: dict) -> str:
    """환경설정 ROI 편집창에 표시할 좌표 문자열."""
    x1, y1 = int(roi["x1"]), int(roi["y1"])
    x2, y2 = int(roi["x2"]), int(roi["y2"])
    return f"({x1}, {y1})-({x2}, {y2}) · {abs(x2 - x1)}×{abs(y2 - y1)} px"


def transformed_roi_bounds(roi: dict, homography: np.ndarray) -> dict:
    """ROI 사각형 네 꼭짓점을 변환하고 축 정렬 좌표 범위를 반환한다."""
    corners = np.array([
        [roi["x1"], roi["y1"]],
        [roi["x2"], roi["y1"]],
        [roi["x2"], roi["y2"]],
        [roi["x1"], roi["y2"]],
    ], dtype=np.float32).reshape(-1, 1, 2)
    transformed = cv2.perspectiveTransform(corners, homography).reshape(-1, 2)
    return {
        "x1": int(round(transformed[:, 0].min())),
        "y1": int(round(transformed[:, 1].min())),
        "x2": int(round(transformed[:, 0].max())),
        "y2": int(round(transformed[:, 1].max())),
    }


def thermal_bounds_for_roi(roi: dict, inverse_homography: np.ndarray) -> dict:
    """기존 ROI는 저장 원본을, 편집된 ROI는 Visual 역변환값을 반환한다."""
    original = roi.get("_thermal_bounds")
    if original is not None:
        return dict(original)
    return transformed_roi_bounds(roi, inverse_homography)


def thermal_roi_bounds_are_valid(
    bounds: dict,
    width: int = 640,
    height: int = 480,
) -> bool:
    """끝 좌표 미포함 규칙으로 Thermal ROI 범위를 검사한다."""
    return (
        0 <= bounds["x1"] < bounds["x2"] <= width
        and 0 <= bounds["y1"] < bounds["y2"] <= height
    )


def calibration_resolution_status(
    saved_thermal_size,
    saved_visual_size,
    current_thermal_size,
    current_visual_size,
) -> str:
    """캘리브레이션과 현재 원본 이미지 해상도의 비교 상태를 반환한다."""
    if saved_thermal_size is None or saved_visual_size is None:
        return "unknown"
    saved_thermal = tuple(int(value) for value in saved_thermal_size)
    saved_visual = tuple(int(value) for value in saved_visual_size)
    current_thermal = tuple(int(value) for value in current_thermal_size)
    current_visual = tuple(int(value) for value in current_visual_size)
    return (
        "match"
        if saved_thermal == current_thermal and saved_visual == current_visual
        else "mismatch"
    )


def recommended_window_size(
    screen_width: int,
    screen_height: int,
    width_ratio: float,
    height_ratio: float,
    minimum: tuple[int, int],
    maximum: tuple[int, int],
) -> tuple[int, int]:
    """Return a resolution-aware initial size in Tk logical pixels."""
    width = max(minimum[0], min(int(screen_width * width_ratio), maximum[0]))
    height = max(minimum[1], min(int(screen_height * height_ratio), maximum[1]))
    return width, height


def apply_adaptive_geometry(
    window,
    parent,
    width_ratio: float,
    height_ratio: float,
    minimum: tuple[int, int],
    maximum: tuple[int, int],
) -> None:
    """Size a dialog for the current Tk display and center it over its parent."""
    parent.update_idletasks()
    width, height = recommended_window_size(
        parent.winfo_screenwidth(),
        parent.winfo_screenheight(),
        width_ratio,
        height_ratio,
        minimum,
        maximum,
    )
    center_x = parent.winfo_rootx() + parent.winfo_width() // 2
    center_y = parent.winfo_rooty() + parent.winfo_height() // 2
    window.geometry(
        f"{width}x{height}+{center_x - width // 2}+{center_y - height // 2}",
    )


def _roi_values(entry) -> tuple[str, int, int, int, int]:
    if isinstance(entry, dict):
        return (
            entry.get("name", "ROI"),
            int(entry["x1"]), int(entry["y1"]),
            int(entry["x2"]), int(entry["y2"]),
        )
    return entry.name, entry.x1, entry.y1, entry.x2, entry.y2


ROI_INSTRUCTION = "가시광 이미지에서 드래그해 감시 영역을 지정하세요."


class RoiTkDialog:
    def __init__(self, parent, thermal_path: str, visual_path: str, *, expected_config=None):
        self.parent = parent
        # This dialog is launched only by the validated dashboard.  Never fall
        # back to legacy migration/default creation if its approved config was
        # removed or damaged while the dashboard is open.
        self.cfg = load_config(force_reload=True, strict=factory_mode_enabled(), reject_invalid=True, require_existing=True, cache_result=False)
        require_approved_config(self.cfg, expected_config)
        self.thermal_path = thermal_path
        self.visual_path = visual_path
        self.result = False
        self.rois: list[dict] = []
        self.selected = -1
        self.undo_stack: list[list[dict]] = []
        self.drag_start: tuple[int, int] | None = None
        self.drag_end: tuple[int, int] | None = None
        self.photo = None
        self.image_rect: ImageRect | None = None
        self._redraw_id = None

        homography_path = resolve_runtime_path(self.cfg.paths.homography_path)
        if not homography_path.exists():
            raise FileNotFoundError("캘리브레이션 정보가 없습니다. 캘리브레이션을 먼저 실행하세요.")
        calib_data = np.load(homography_path, allow_pickle=True)
        if isinstance(calib_data, np.ndarray) and calib_data.ndim == 0:
            calib_data = calib_data.item()
        if isinstance(calib_data, dict):
            self.homography = calib_data["H"]
            self._calib_visual_pts = calib_data.get("visual_pts")
            self._calib_thermal_size = calib_data.get("thermal_size")
            self._calib_visual_size = calib_data.get("visual_size")
        else:
            self.homography = calib_data
            self._calib_visual_pts = None
            self._calib_thermal_size = None
            self._calib_visual_size = None
        if self.homography.shape != (3, 3):
            raise ValueError("캘리브레이션 행렬 형식이 올바르지 않습니다.")
        self.inverse_homography = np.linalg.inv(self.homography)
        
        # convex hull for calibration boundary check
        self._calib_hull = None
        if self._calib_visual_pts is not None and len(self._calib_visual_pts) >= 3:
            self._calib_hull = cv2.convexHull(
                self._calib_visual_pts.reshape(-1, 1, 2).astype(np.float32)
            )
        
        with Image.open(thermal_path) as thermal_image:
            self.current_thermal_size = thermal_image.size
        self.image = Image.open(visual_path).convert("RGB")
        self.source_width, self.source_height = self.image.size
        self.current_visual_size = self.image.size
        self._resolution_status = calibration_resolution_status(
            self._calib_thermal_size,
            self._calib_visual_size,
            self.current_thermal_size,
            self.current_visual_size,
        )
        self._load_rois()

        self.win = tk.Toplevel(parent)
        self.win.title("ROI 설정")
        apply_adaptive_geometry(
            self.win,
            parent,
            width_ratio=0.70,
            height_ratio=0.70,
            minimum=(600, 360),
            maximum=(1400, 900),
        )
        self.win.resizable(True, True)
        self.win.transient(parent)
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self.win.columnconfigure(0, weight=1)
        self.win.rowconfigure(1, weight=1)

        header = ttk.Frame(self.win, padding=(12, 8))
        header.grid(row=0, column=0, sticky="ew")
        self.guidance = icon_label(header, text=ROI_INSTRUCTION, font=BUTTON_FONT)
        self.guidance.pack(fill="x")
        self.selection_label = ttk.Label(header, justify="left")
        self.selection_label.pack(fill="x")
        wrap_to_width(self.selection_label)
        self.status = ttk.Label(header)
        self.status.pack(fill="x")
        wrap_to_width(self.status)

        self.canvas = tk.Canvas(self.win, background="#0b1014", highlightthickness=0)
        self.canvas.grid(row=1, column=0, sticky="nsew", padx=10)
        self.canvas.bind("<Configure>", self._schedule_redraw)
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)

        toolbar = ttk.Frame(self.win, padding=10)
        toolbar.grid(row=2, column=0, sticky="ew")
        grid_button_row(toolbar, [
            ttk.Button(toolbar, text=text, command=command, style="Roi.TButton")
            for text, command in (
                ("추가", self.add), ("다음", self.next), ("삭제", self.delete),
                ("되돌리기", self.undo), ("전체 삭제", self.reset), ("저장", self.save),
                ("닫기", self.close),
            )
        ])
        toolbar.update_idletasks()
        self.win.minsize(max(600, toolbar.winfo_reqwidth()), 360)

        for key, command in (
            ("<Key-n>", self.add),
            ("<Tab>", self.next),
            ("<Delete>", self.delete),
            ("<Key-z>", self.undo),
            ("<Key-r>", self.reset),
            ("<Key-s>", self.save),
            ("<Key-q>", self.close),
            ("<Escape>", self.close),
        ):
            self.win.bind(key, lambda _event, fn=command: fn())
        self.win.after_idle(self._show_resolution_status)

    def _show_resolution_status(self):
        current_text = (
            f"현재 이미지: Thermal {self.current_thermal_size[0]}×{self.current_thermal_size[1]} / "
            f"Visual {self.current_visual_size[0]}×{self.current_visual_size[1]}"
        )
        if self._resolution_status == "unknown":
            messagebox.showinfo(
                "캘리브레이션 해상도 검사 불가",
                "기존 캘리브레이션 파일에 원본 이미지 해상도 정보가 없습니다.\n\n"
                f"{current_text}\n\n"
                "ROI 작업은 계속할 수 있습니다. 다음 캘리브레이션부터 해상도가 저장됩니다.",
                parent=self.win,
            )
            return

        saved_thermal = tuple(int(value) for value in self._calib_thermal_size)
        saved_visual = tuple(int(value) for value in self._calib_visual_size)
        saved_text = (
            f"캘리브레이션: Thermal {saved_thermal[0]}×{saved_thermal[1]} / "
            f"Visual {saved_visual[0]}×{saved_visual[1]}"
        )
        if self._resolution_status == "match":
            messagebox.showinfo(
                "캘리브레이션 해상도 일치",
                f"{saved_text}\n{current_text}\n\n원본 이미지 해상도가 일치합니다.",
                parent=self.win,
            )
        else:
            messagebox.showwarning(
                "캘리브레이션 해상도 불일치",
                f"{saved_text}\n{current_text}\n\n"
                "원본 이미지 해상도가 다르므로 ROI 좌표가 어긋날 수 있습니다.\n"
                "검사 결과만 안내하며 ROI 작업은 차단하지 않습니다.",
                parent=self.win,
            )

    def _load_rois(self):
        entries = self.cfg.roi.rois or []
        if not entries:
            entries = [RoiEntry(
                name="ROI-1",
                x1=self.cfg.roi.x1,
                y1=self.cfg.roi.y1,
                x2=self.cfg.roi.x2,
                y2=self.cfg.roi.y2,
            )]
        for entry in entries:
            name, x1, y1, x2, y2 = _roi_values(entry)
            # thermal(640x480) ROI 네 꼭짓점을 visual 좌표로 변환
            thermal = np.array([
                [x1, y1], [x2, y1], [x2, y2], [x1, y2],
            ], dtype=np.float32).reshape(-1, 1, 2)
            visual = cv2.perspectiveTransform(thermal, self.homography).reshape(-1, 2)
            self.rois.append({
                "name": name,
                "x1": int(round(visual[:, 0].min())),
                "y1": int(round(visual[:, 1].min())),
                "x2": int(round(visual[:, 0].max())),
                "y2": int(round(visual[:, 1].max())),
                # 화면 표시용 Visual AABB와 별도로 기존 Thermal ROI를 보존한다.
                # 사용자가 이 ROI를 다시 그리면 새 dict로 교체되어 이 값이 제거된다.
                "_thermal_bounds": {
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                },
            })
        self.selected = 0 if self.rois else -1

    def show(self) -> bool:
        self.win.grab_set()
        self.win.focus_force()
        self.win.wait_window()
        return self.result

    def _snapshot(self):
        self.undo_stack.append([dict(item) for item in self.rois])
        del self.undo_stack[:-30]

    def _schedule_redraw(self, _event=None):
        if self._redraw_id:
            self.win.after_cancel(self._redraw_id)
        self._redraw_id = self.win.after(40, self.redraw)

    def redraw(self):
        self._redraw_id = None
        width = max(1, self.canvas.winfo_width())
        height = max(1, self.canvas.winfo_height())
        self.image_rect = fit_image_rect(
            self.source_width, self.source_height, 0, 0, width, height,
        )
        resized = self.image.resize(
            (self.image_rect.width, self.image_rect.height), _LANCZOS,
        )
        self.photo = ImageTk.PhotoImage(resized)
        self.canvas.delete("all")
        self.canvas.create_image(
            self.image_rect.x,
            self.image_rect.y,
            image=self.photo,
            anchor="nw",
        )
        hull_points = calibration_hull_canvas_points(
            self._calib_hull,
            self.image_rect,
        )
        if hull_points:
            # 저장 시 pointPolygonTest에 사용하는 것과 동일한 영역을 먼저 그린다.
            self.canvas.create_polygon(
                *hull_points,
                fill="#e2a93b",
                stipple="gray25",
                outline="#ffd166",
                width=2,
                dash=(6, 4),
            )
            label_x, label_y = hull_points[0], hull_points[1]
            self._draw_image_label(
                label_x + 6,
                max(self.image_rect.y + 12, label_y - 12),
                text="ROI 설정 가능 영역",
                fill="#ffd166",
                font=("맑은 고딕", 9, "bold"),
            )
        for index, roi in enumerate(self.rois):
            x1, y1 = self.image_rect.to_canvas(roi["x1"], roi["y1"])
            x2, y2 = self.image_rect.to_canvas(roi["x2"], roi["y2"])
            color = "#00ff55" if index == self.selected else "#38a3ff"
            self.canvas.create_rectangle(
                x1, y1, x2, y2,
                outline=color,
                width=3 if index == self.selected else 1,
            )
            self._draw_image_label(
                x1 + 4, max(self.image_rect.y + 10, y1 - 10),
                text=roi["name"], fill=color,
            )
        selected = self.rois[self.selected] if 0 <= self.selected < len(self.rois) else None
        name = selected["name"] if selected is not None else "없음"
        self.selection_label.configure(text=f"선택 {name} · 총 {len(self.rois)}개")
        guidance = ROI_INSTRUCTION
        guidance_color = ""
        guidance_image = ""
        coordinate_text = ""
        if self.drag_start and self.drag_end:
            x1, y1 = self.image_rect.to_canvas(*self.drag_start)
            x2, y2 = self.image_rect.to_canvas(*self.drag_end)
            drag_roi = {
                "x1": min(self.drag_start[0], self.drag_end[0]),
                "y1": min(self.drag_start[1], self.drag_end[1]),
                "x2": max(self.drag_start[0], self.drag_end[0]),
                "y2": max(self.drag_start[1], self.drag_end[1]),
            }
            inside_hull = roi_is_inside_calibration_hull(
                drag_roi, self._calib_hull,
            )
            drag_color = "#ffff00" if inside_hull else "#ff3b30"
            self.canvas.create_rectangle(
                x1, y1, x2, y2, outline=drag_color, width=3,
            )
            if not inside_hull:
                guidance = "보정 영역 밖"
                guidance_color = "#9b251d"
                guidance_image = icon_image(self.guidance, "warning", BUTTON_FONT, guidance_color)
            bounds = transformed_roi_bounds(drag_roi, self.inverse_homography)
            coordinate_text = f"지정 중 · 열화상 640×480 좌표 {roi_coordinate_text(bounds)}"
        elif selected is not None:
            bounds = thermal_bounds_for_roi(selected, self.inverse_homography)
            coordinate_text = f"열화상 640×480 좌표 {roi_coordinate_text(bounds)}"
        self.guidance.configure(text=guidance, foreground=guidance_color, image=guidance_image)
        self.status.configure(text=coordinate_text)

    def _draw_image_label(self, x, y, **options):
        rect = self.image_rect
        item = self.canvas.create_text(x, y, anchor="w", width=max(1, rect.width - 8), **options)
        left, top, right, bottom = self.canvas.bbox(item)
        dx = max(rect.x - left, min(0, rect.x + rect.width - right))
        dy = max(rect.y - top, min(0, rect.y + rect.height - bottom))
        self.canvas.move(item, dx, dy)
        background = self.canvas.create_rectangle(
            left + dx, top + dy, right + dx, bottom + dy, fill="#0b1014", outline="",
        )
        self.canvas.tag_lower(background, item)

    def _source_point(self, event) -> tuple[int, int] | None:
        if not self.image_rect or not self.image_rect.contains(event.x, event.y):
            return None
        x, y = self.image_rect.to_source(event.x, event.y)
        return (
            max(0, min(x, self.source_width - 1)),
            max(0, min(y, self.source_height - 1)),
        )

    def _press(self, event):
        point = self._source_point(event)
        if point:
            self.drag_start = self.drag_end = point

    def _drag(self, event):
        point = self._source_point(event)
        if self.drag_start and point:
            self.drag_end = point
            self.redraw()

    def _release(self, event):
        point = self._source_point(event)
        if not self.drag_start or not point:
            self.drag_start = self.drag_end = None
            self.redraw()
            return
        self.drag_end = point
        x1, x2 = sorted((self.drag_start[0], self.drag_end[0]))
        y1, y2 = sorted((self.drag_start[1], self.drag_end[1]))
        if x2 - x1 > 5 and y2 - y1 > 5:
            candidate = {"x1": x1, "y1": y1, "x2": x2, "y2": y2}
            if not roi_is_inside_calibration_hull(candidate, self._calib_hull):
                self.drag_start = self.drag_end = None
                self.redraw()
                messagebox.showwarning(
                    "ROI 범위 초과",
                    "선택한 ROI가 캘리브레이션 가능 영역을 벗어났습니다.\n\n"
                    "노란색 캘리브레이션 영역 안에서 다시 지정하세요.\n"
                    "기존 ROI 좌표는 변경하지 않았습니다.",
                    parent=self.win,
                )
                return
            self._snapshot()
            if 0 <= self.selected < len(self.rois):
                name = self.rois[self.selected]["name"]
                self.rois[self.selected] = {
                    "name": name, "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                }
            else:
                self.rois.append({
                    "name": f"ROI-{len(self.rois) + 1}",
                    "x1": x1, "y1": y1, "x2": x2, "y2": y2,
                })
                self.selected = len(self.rois) - 1
        self.drag_start = self.drag_end = None
        self.redraw()

    def add(self):
        name = simpledialog.askstring(
            "ROI 추가",
            "ROI 이름을 입력하세요.",
            initialvalue=f"ROI-{len(self.rois) + 1}",
            parent=self.win,
        )
        if name is None:
            return
        if not name.strip() or name != name.strip():
            messagebox.showwarning("ROI 설정", "이름을 입력하고 앞뒤 공백을 제거하세요.", parent=self.win)
            return
        if len(name) > 191:
            messagebox.showwarning("ROI 설정", "ROI 이름은 191자 이하여야 합니다.", parent=self.win)
            return
        if any(str(roi["name"]).strip().casefold() == name.casefold() for roi in self.rois):
            messagebox.showwarning("ROI 설정", f"이미 사용 중인 ROI 이름입니다: {name}", parent=self.win)
            return
        self._snapshot()
        self.rois.append({
            "name": name,
            "x1": 0, "y1": 0,
            "x2": self.source_width - 1,
            "y2": self.source_height - 1,
        })
        self.selected = len(self.rois) - 1
        self.redraw()

    def next(self):
        if self.rois:
            self.selected = (self.selected + 1) % len(self.rois)
            self.redraw()

    def delete(self):
        if 0 <= self.selected < len(self.rois):
            self._snapshot()
            self.rois.pop(self.selected)
            self.selected = min(self.selected, len(self.rois) - 1)
            self.redraw()

    def undo(self):
        if self.undo_stack:
            self.rois = self.undo_stack.pop()
            self.selected = min(max(0, self.selected), len(self.rois) - 1)
            self.redraw()

    def reset(self):
        if self.rois:
            self._snapshot()
            self.rois.clear()
            self.selected = -1
            self.redraw()

    def save(self):
        if not self.rois:
            messagebox.showwarning("ROI 설정", "ROI를 하나 이상 지정하세요.", parent=self.win)
            return
        names = [str(roi["name"]).strip() for roi in self.rois]
        if any(str(roi["name"]) != name for roi, name in zip(self.rois, names)):
            messagebox.showwarning("ROI 설정", "이름에 앞뒤 공백이 있는 ROI를 삭제하고 다시 추가한 뒤 저장하세요.", parent=self.win)
            return False
        if any(len(name) > 191 for name in names):
            messagebox.showwarning("ROI 설정", "ROI 이름은 191자 이하여야 합니다.", parent=self.win)
            return False
        normalized_names = [name.casefold() for name in names]
        if not all(names) or len(normalized_names) != len(set(normalized_names)):
            messagebox.showwarning("ROI 설정", "ROI 이름은 비워 두거나 중복할 수 없습니다.", parent=self.win)
            return False
        entries = []
        for roi in self.rois:
            # hull boundary check: 네 꼭짓점이 모두 hull 안에 있어야 통과
            if not roi_is_inside_calibration_hull(roi, self._calib_hull):
                messagebox.showwarning(
                    "ROI 범위 초과",
                    f"'{roi['name']}' ROI가 캘리브레이션 영역 밖에 있습니다.\n\n"
                    f"호모그래피 변환이 정확하지 않은 영역입니다.\n"
                    f"ROI를 캘리브레이션 대응점 범위 안으로 옮기세요.",
                    parent=self.win,
                )
                return False

            # 사각형 네 꼭짓점을 모두 변환한 후 축 정렬 바운딩 박스 사용.
            thermal_bounds = thermal_bounds_for_roi(
                roi, self.inverse_homography,
            )
            raw_x1 = thermal_bounds["x1"]
            raw_y1 = thermal_bounds["y1"]
            raw_x2 = thermal_bounds["x2"]
            raw_y2 = thermal_bounds["y2"]

            # Thermal ROI는 640×480 표준 좌표계의 끝 좌표 미포함 규칙을 사용한다.
            # 좌표를 임의로 클램핑하지 않고 유효한 변환값만 그대로 저장한다.
            if not thermal_roi_bounds_are_valid(thermal_bounds):
                messagebox.showwarning(
                    "ROI 범위 초과",
                    f"'{roi['name']}' ROI의 열화상 좌표가 유효하지 않습니다.\n\n"
                    f"변환 좌표: ({raw_x1},{raw_y1})-({raw_x2},{raw_y2})\n"
                    "허용 범위: 0 ≤ x1 < x2 ≤ 640\n"
                    "           0 ≤ y1 < y2 ≤ 480\n\n"
                    "오른쪽·아래쪽 끝 좌표 640/480은 영역에 포함되지 않는 경계입니다.\n\n"
                    f"ROI를 카메라 중앙 쪽으로 옮기거나\n"
                    f"캘리브레이션 대응점을 카메라 전체에 고르게 다시 지정하세요.",
                    parent=self.win,
                )
                return False

            entries.append(RoiEntry(
                name=roi["name"],
                x1=raw_x1, y1=raw_y1, x2=raw_x2, y2=raw_y2,
            ))
        if not entries:
            return False
        candidate = deepcopy(self.cfg)
        candidate.roi.rois = entries
        first = entries[0]
        candidate.roi.x1, candidate.roi.y1 = first.x1, first.y1
        candidate.roi.x2, candidate.roi.y2 = first.x2, first.y2
        try:
            save_collection_config(candidate, require_unchanged=True)
        except Exception as exc:
            messagebox.showerror(
                "ROI 저장 실패",
                "설정 파일을 저장하지 못했습니다. 저장 경로를 확인하고 다시 저장하세요.\n\n"
                f"{exc}",
                parent=self.win,
            )
            return
        self.cfg = candidate
        self.result = True
        self.close()

    def close(self):
        try:
            self.win.grab_release()
        except tk.TclError:
            pass
        if self.win.winfo_exists():
            self.win.destroy()


def show_roi_dialog(
    parent,
    thermal_path: str,
    visual_path: str,
    *,
    expected_config=None,
) -> bool:
    return RoiTkDialog(
        parent,
        thermal_path,
        visual_path,
        expected_config=expected_config,
    ).show()
