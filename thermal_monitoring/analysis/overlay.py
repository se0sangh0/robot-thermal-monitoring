"""
overlay.py - 과열 부위 시각화 (Thermal / RGB Overlay)

Thermal 이미지 또는 RGB 이미지 위에 ROI 박스 + 온도 정보를 표시합니다.
thermal_to_rgb.npy (Homography)가 있으면 RGB 이미지에 오버레이하고,
없으면 Thermal 이미지에 직접 그립니다.

출력 이미지는 thermal_dataset/overlay/ 디렉토리에 timestamp_overlay.jpg 로 저장됩니다.
"""

import os
from dataclasses import dataclass
import sys
import cv2
import numpy as np

from ..config import load_config, resolve_runtime_path
from ..logger import get_logger

_log = get_logger("analysis.overlay")

# Module imports happen before the dashboard's strict configuration gate.  Keep
# import-time values inert; operational calls resolve the already-validated
# settings only when they actually process an image.
DATASET_DIR = "thermal_dataset"
HOMOGRAPHY_PATH = "thermal_to_rgb.npy"
OVERLAY_DIR = "thermal_dataset/overlay"
DISPLAY_W = 640
DISPLAY_H = 480


def _runtime_paths() -> tuple[str, str, int, int]:
    cfg = load_config()
    return (
        str(resolve_runtime_path(cfg.paths.homography_path)),
        str(resolve_runtime_path(cfg.paths.overlay_dir)),
        int(cfg.display.roi_display_width),
        int(cfg.display.roi_display_height),
    )

# 시각화 스타일
ROI_COLOR_NORMAL = (0, 255, 0)    # 초록
ROI_COLOR_WARNING = (0, 200, 255) # 주황
ROI_COLOR_CRITICAL = (0, 0, 255)  # 빨강
HOTSPOT_COLOR = (0, 0, 255)       # 빨강 (핫스팟 마커)
HOTSPOT_OUTLINE = (255, 255, 255) # 흰색 외곽선 (대비용)
TEXT_COLOR = (255, 255, 255)
TEXT_BG = (0, 0, 0)
LINE_THICKNESS = 2
FONT = cv2.FONT_HERSHEY_SIMPLEX
HOTSPOT_MARKER_RADIUS = 12


def _status_color(status: str) -> tuple:
    if status == "Critical":
        return ROI_COLOR_CRITICAL
    elif status == "Warning":
        return ROI_COLOR_WARNING
    return ROI_COLOR_NORMAL


def _load_homography(homography_path: str | None = None) -> np.ndarray | None:
    """Homography 행렬 로드 (구/신 포맷 호환), 없으면 None.
    
    구 포맷: np.save("thermal_to_rgb.npy", H)           → shape (3,3)
    신 포맷: np.save("thermal_to_rgb.npy", {"H": ..., ...}) → 0-d array wrapping dict
    """
    homography_path = homography_path or _runtime_paths()[0]
    if os.path.isfile(homography_path):
        data = np.load(homography_path, allow_pickle=True)
        if isinstance(data, np.ndarray) and data.ndim == 0:
            data = data.item()  # unwrap 0-d array (dict case)
        if isinstance(data, dict):
            return data.get("H")
        if isinstance(data, np.ndarray) and data.shape == (3, 3):
            return data
    return None


def _load_calibration(
    homography_path: str | None = None,
) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """(H, thermal_pts, visual_pts) 반환. 대응점 없으면 (H, None, None)."""
    homography_path = homography_path or _runtime_paths()[0]
    if not os.path.isfile(homography_path):
        return None, None, None
    data = np.load(homography_path, allow_pickle=True)
    if isinstance(data, np.ndarray) and data.ndim == 0:
        data = data.item()
    if isinstance(data, dict):
        return data.get("H"), data.get("thermal_pts"), data.get("visual_pts")
    if isinstance(data, np.ndarray) and data.shape == (3, 3):
        return data, None, None
    return None, None, None


# ------------------------------------------------------------
# 표시 이미지 선택 및 ROI 좌표 변환
# ------------------------------------------------------------
def _prepare_canvas(
    thermal_jpg_path: str,
    visual_jpg_path: str,
    roi_bounds: tuple,
    homography: np.ndarray | None = None,
    display_width: int = DISPLAY_W,
    display_height: int = DISPLAY_H,
    thermal_image: np.ndarray | None = None,
) -> tuple[np.ndarray, tuple, float, float]:
    """
    오버레이 대상 이미지와 ROI 박스 좌표를 준비.

    homography가 있으면 visual 이미지에 thermal ROI를 투영.
    없으면 thermal 이미지에 직접 그림.

    Returns:
        (canvas, (x1, y1, x2, y2), scale_x, scale_y)

        scale은 원본 좌표 -> 표시용 좌표 변환 비율 (thermal 이미지는 640x480 그대로 사용)
    """
    tx1, ty1, tx2, ty2 = roi_bounds
    # GUI-UPDATE: RGB 파일이 없는 thermal-only 모드의 fallback을 위해 선초기화한다.
    canvas = None

    if homography is not None and os.path.isfile(visual_jpg_path):
        canvas = cv2.imread(visual_jpg_path)
        if canvas is None:
            print(f"[overlay] WARNING: cannot read {visual_jpg_path}, falling back to thermal")
            homography = None

    if homography is None or canvas is None:
        canvas = thermal_image.copy() if thermal_image is not None else cv2.imread(thermal_jpg_path)
        if canvas is None:
            raise FileNotFoundError(f"Cannot read thermal image: {thermal_jpg_path}")
        thermal_h, thermal_w = canvas.shape[:2]
        return canvas, roi_bounds, thermal_w / display_width, thermal_h / display_height

    # Homography 적용: thermal 좌표 -> visual 좌표
    vis_h, vis_w = canvas.shape[:2]

    corners_thermal = np.array([
        [tx1, ty1],
        [tx2, ty1],
        [tx2, ty2],
        [tx1, ty2],
    ], dtype=np.float32).reshape(-1, 1, 2)

    projected = cv2.perspectiveTransform(corners_thermal, homography)
    pts = projected.reshape(4, 2)

    vx1 = int(pts[:, 0].min())
    vy1 = int(pts[:, 1].min())
    vx2 = int(pts[:, 0].max())
    vy2 = int(pts[:, 1].max())

    # 클리핑
    vx1 = max(0, vx1)
    vy1 = max(0, vy1)
    vx2 = min(vis_w, vx2)
    vy2 = min(vis_h, vy2)

    return canvas, (vx1, vy1, vx2, vy2), 1.0, 1.0


# ------------------------------------------------------------
# 오버레이 그리기
# ------------------------------------------------------------
def draw_overlay(
    canvas: np.ndarray,
    roi_bounds: tuple,
    max_temp: float,
    mean_temp: float,
    hot_temp: float,
    status: str,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    hotspot_centroids: list | None = None,
) -> np.ndarray:
    """
    이미지 위에 ROI 박스 + 온도 정보 + 상태 표시를 그립니다.
    hotspot_centroids가 있으면 각 핫스팟 위치에 마커를 표시합니다.
    원본을 변경하지 않고 복사본을 반환합니다.
    """
    img = canvas.copy()
    h, w = img.shape[:2]
    color = _status_color(status)

    x1, y1, x2, y2 = roi_bounds
    x1_s = int(x1 * scale_x)
    y1_s = int(y1 * scale_y)
    x2_s = int(x2 * scale_x)
    y2_s = int(y2 * scale_y)

    # ROI 박스
    cv2.rectangle(img, (x1_s, y1_s), (x2_s, y2_s), color, LINE_THICKNESS)

    # 핫스팟 마커
    if hotspot_centroids:
        for cx, cy, spot_temp in hotspot_centroids:
            cx_s = int(cx * scale_x)
            cy_s = int(cy * scale_y)
            if not (0 <= cx_s < w and 0 <= cy_s < h):
                continue
            # 외부 원 (흰색 테두리로 가시성 확보)
            cv2.circle(img, (cx_s, cy_s), HOTSPOT_MARKER_RADIUS + 2, HOTSPOT_OUTLINE, 1)
            cv2.circle(img, (cx_s, cy_s), HOTSPOT_MARKER_RADIUS, HOTSPOT_COLOR, 2)
            # 내부 채움 원
            cv2.circle(img, (cx_s, cy_s), 4, HOTSPOT_COLOR, -1)
            # 십자선 - 원 밖으로 뻗어나가도록
            cross_len = HOTSPOT_MARKER_RADIUS + 8
            cv2.line(img, (cx_s - cross_len, cy_s), (cx_s + cross_len, cy_s), HOTSPOT_OUTLINE, 3)
            cv2.line(img, (cx_s, cy_s - cross_len), (cx_s, cy_s + cross_len), HOTSPOT_OUTLINE, 3)
            cv2.line(img, (cx_s - cross_len, cy_s), (cx_s + cross_len, cy_s), HOTSPOT_COLOR, 2)
            cv2.line(img, (cx_s, cy_s - cross_len), (cx_s, cy_s + cross_len), HOTSPOT_COLOR, 2)
            # 온도 라벨
            label = f"{spot_temp:.1f}C"
            (lw, lh), _ = cv2.getTextSize(label, FONT, 0.4, 1)
            lx = cx_s + HOTSPOT_MARKER_RADIUS + 8
            ly = cy_s + lh // 2
            if lx + lw + 4 > w:
                lx = cx_s - lw - HOTSPOT_MARKER_RADIUS - 12
            cv2.rectangle(img, (lx - 2, ly - lh - 2), (lx + lw + 2, ly + 2), TEXT_BG, -1)
            cv2.putText(img, label, (lx, ly), FONT, 0.4, HOTSPOT_COLOR, 1)

    # 온도 텍스트
    lines = [
        f"Status : {status}",
        f"Max    : {max_temp:.1f}C",
        f"Mean   : {mean_temp:.1f}C",
        f"95th   : {hot_temp:.1f}C",
    ]

    font_scale = 0.6
    thickness = 1
    line_height = 22
    margin = 10

    # 텍스트 박스 위치 (ROI 위쪽, 공간 부족하면 그림 아래)
    text_x = x1_s
    text_y = y1_s - (len(lines) * line_height + margin)
    if text_y < margin:
        text_x = 10
        text_y = 30

    # 배경 박스
    max_text_w = 0
    for line in lines:
        (tw, th), _ = cv2.getTextSize(line, FONT, font_scale, thickness)
        max_text_w = max(max_text_w, tw)

    cv2.rectangle(
        img,
        (text_x - 4, text_y - th - margin),
        (text_x + max_text_w + 4, text_y + (len(lines) - 1) * line_height + 4),
        TEXT_BG,
        -1,
    )

    # 텍스트 그리기
    for i, line in enumerate(lines):
        cv2.putText(
            img, line,
            (text_x, text_y + i * line_height),
            FONT, font_scale, color if i == 0 else TEXT_COLOR, thickness,
        )

    return img


# ------------------------------------------------------------
# 메인 오버레이 함수
# ------------------------------------------------------------
def create_overlay(
    thermal_jpg_path: str,
    visual_jpg_path: str,
    roi_bounds: tuple,
    max_temp: float,
    mean_temp: float,
    hot_temp: float,
    status: str,
    homography: np.ndarray | None = None,
    hotspot_centroids: list | None = None,
    roi_bounds_list: list[tuple] | None = None,
    roi_names: list[str] | None = None,
    *,
    runtime_paths: tuple[str, str, int, int] | None = None,
    thermal_image: np.ndarray | None = None,
) -> np.ndarray:
    """
    오버레이 이미지 생성.

    roi_bounds_list가 제공되면 모든 ROI 박스를 그립니다.
    roi_names가 제공되면 각 박스에 이름 라벨을 표시합니다.
    """
    homography_path, _overlay_dir, display_width, display_height = runtime_paths or _runtime_paths()
    if homography is None:
        homography = _load_homography(homography_path)
        if homography is not None:
            _log.info("Homography loaded from %s", homography_path)
    # GUI-UPDATE: Visual 파일이 없으면 Homography를 적용하지 않고 Thermal에 표시한다.
    if homography is not None and (
        not visual_jpg_path or not os.path.isfile(visual_jpg_path)
    ):
        _log.info("Visual not available, using thermal-only overlay")
        homography = None

    canvas, canvas_roi, sx, sy = _prepare_canvas(
        thermal_jpg_path,
        visual_jpg_path,
        roi_bounds,
        homography,
        display_width,
        display_height,
        thermal_image,
    )

    # 호모그래피 사용 시 핫스팟 좌표도 visual 좌표계로 변환
    transformed_centroids = None
    if hotspot_centroids and homography is not None:
        transformed_centroids = []
        for cx, cy, spot_temp in hotspot_centroids:
            pt = np.array([[[cx, cy]]], dtype=np.float32)
            projected = cv2.perspectiveTransform(pt, homography)
            vx, vy = projected[0][0]
            transformed_centroids.append((round(vx), round(vy), spot_temp))
    elif hotspot_centroids:
        transformed_centroids = hotspot_centroids

    img = draw_overlay(canvas, canvas_roi, max_temp, mean_temp, hot_temp, status, sx, sy, transformed_centroids)

    # 다중 ROI 박스 그리기 (주 ROI 외 추가 영역)
    if roi_bounds_list and len(roi_bounds_list) > 1:
        _draw_multi_roi_boxes(img, roi_bounds_list, roi_names, sx, sy, homography, thermal_jpg_path)

    return img


def create_visual_roi_overlay(
    visual_img: np.ndarray,
    roi_bounds_list: list[tuple],
    roi_names: list[str] | None,
    roi_statuses: list | None,
    *,
    calibration_path: str | None = None,
    thermal_size: tuple[int, int] | None = None,
) -> tuple[np.ndarray, str | None]:
    """Project thermal ROI polygons onto the visual image.

    Returns the untouched visual frame plus a warning when calibration is
    unavailable or its saved resolutions do not match the current frames.
    """
    if visual_img is None or visual_img.size == 0:
        return visual_img, "가시광 이미지 없음"
    calibration_path = str(
        resolve_runtime_path(calibration_path)
        if calibration_path
        else _runtime_paths()[0]
    )
    raw = visual_img.copy()
    if not os.path.isfile(calibration_path):
        return raw, "캘리브레이션 정보 없음"

    try:
        data = np.load(calibration_path, allow_pickle=True)
        if isinstance(data, np.ndarray) and data.ndim == 0:
            data = data.item()
        if not isinstance(data, dict):
            return raw, "캘리브레이션 해상도 정보 없음"

        homography = np.asarray(data.get("H"), dtype=np.float64)
        if homography.shape != (3, 3) or not np.isfinite(homography).all():
            return raw, "캘리브레이션 행렬 오류"

        saved_thermal = data.get("thermal_size")
        saved_visual = data.get("visual_size")
        current_visual = (visual_img.shape[1], visual_img.shape[0])
        if saved_thermal is None or saved_visual is None or thermal_size is None:
            return raw, "캘리브레이션 해상도 정보 없음"
        if (
            tuple(int(v) for v in saved_thermal) != tuple(int(v) for v in thermal_size)
            or tuple(int(v) for v in saved_visual) != current_visual
        ):
            return raw, "캘리브레이션 해상도 불일치"

        projected_rois = []
        for bounds in roi_bounds_list:
            x1, y1, x2, y2 = bounds
            corners = np.array(
                [[x1, y1], [x2, y1], [x2, y2], [x1, y2]],
                dtype=np.float32,
            ).reshape(-1, 1, 2)
            projected = cv2.perspectiveTransform(corners, homography).reshape(-1, 2)
            if not np.isfinite(projected).all():
                return raw, "ROI 좌표 변환 실패"
            projected_rois.append(np.rint(projected).astype(np.int32))

        image = raw.copy()
        height, width = image.shape[:2]
        thickness = max(2, round(width / 1000))
        for index, points in enumerate(projected_rois):
            if (
                points[:, 0].max() < 0 or points[:, 1].max() < 0
                or points[:, 0].min() >= width or points[:, 1].min() >= height
            ):
                return raw, "투영 ROI가 가시광 범위를 벗어남"

            status = roi_statuses[index] if roi_statuses and index < len(roi_statuses) else "Normal"
            status_value = getattr(status, "value", str(status))
            color = _status_color(status_value)
            cv2.polylines(image, [points.reshape(-1, 1, 2)], True, color, thickness, cv2.LINE_AA)

            label = roi_names[index] if roi_names and index < len(roi_names) else f"ROI-{index + 1}"
            label_origin = points[np.argmin(points[:, 1])]
            label_x = max(4, min(int(label_origin[0]), width - 8))
            label_y = max(24, min(int(label_origin[1]) - 8, height - 8))
            font_scale = max(0.55, width / 2600)
            (text_width, text_height), baseline = cv2.getTextSize(
                label, FONT, font_scale, thickness,
            )
            cv2.rectangle(
                image,
                (label_x - 3, label_y - text_height - 5),
                (min(width - 1, label_x + text_width + 4), min(height - 1, label_y + baseline + 3)),
                TEXT_BG,
                -1,
            )
            cv2.putText(
                image, label, (label_x, label_y), FONT, font_scale,
                color, thickness, cv2.LINE_AA,
            )
        return image, None
    except (OSError, ValueError, TypeError, cv2.error) as exc:
        _log.warning("Visual ROI projection disabled: %s", exc)
        return raw, "캘리브레이션 정보 읽기 실패"


def _draw_multi_roi_boxes(
    img: np.ndarray,
    roi_bounds_list: list[tuple],
    roi_names: list[str] | None,
    sx: float, sy: float,
    homography: np.ndarray | None,
    thermal_jpg_path: str,
):
    """캔버스 위에 다중 ROI 박스와 이름 라벨을 그립니다."""
    h, w = img.shape[:2]
    for i, bounds in enumerate(roi_bounds_list):
        tx1, ty1, tx2, ty2 = bounds
        if homography is not None:
            corners_thermal = np.array([
                [tx1, ty1], [tx2, ty1], [tx2, ty2], [tx1, ty2],
            ], dtype=np.float32).reshape(-1, 1, 2)
            projected = cv2.perspectiveTransform(corners_thermal, homography)
            pts = projected.reshape(4, 2)
            vx1, vy1 = int(pts[:, 0].min()), int(pts[:, 1].min())
            vx2, vy2 = int(pts[:, 0].max()), int(pts[:, 1].max())
        else:
            vx1, vy1 = int(tx1 * sx), int(ty1 * sy)
            vx2, vy2 = int(tx2 * sx), int(ty2 * sy)

        vx1, vy1 = max(0, vx1), max(0, vy1)
        vx2, vy2 = min(w, vx2), min(h, vy2)

        if vx2 <= vx1 or vy2 <= vy1:
            continue

        color = (255, 200, 0)  # 주황-노랑 점선 느낌
        cv2.rectangle(img, (vx1, vy1), (vx2, vy2), color, 1)

        if roi_names and i < len(roi_names):
            label = roi_names[i]
            cv2.putText(img, label, (vx1 + 3, vy2 - 5), FONT, 0.4, color, 1)


def save_overlay(
    base_filename: str,
    overlay_img: np.ndarray,
    overlay_dir: str | None = None,
) -> str:
    """오버레이 이미지를 overlay/ 디렉토리에 저장하고 경로를 반환"""
    overlay_dir = overlay_dir or _runtime_paths()[1]
    os.makedirs(overlay_dir, exist_ok=True)
    out_path = os.path.join(overlay_dir, f"{base_filename}_overlay.jpg")
    cv2.imwrite(out_path, overlay_img)
    print(f"[overlay] saved: {out_path}")
    return out_path


# ------------------------------------------------------------
# 디스플레이 유틸
# ------------------------------------------------------------
def show_overlay(overlay_img: np.ndarray, window_name: str = "Overlay"):
    """오버레이 이미지를 창에 표시 (아무 키나 누르면 닫힘)"""
    max_w = 1200
    h, w = overlay_img.shape[:2]
    if w > max_w:
        scale = max_w / w
        overlay_img = cv2.resize(overlay_img, (max_w, int(h * scale)))

    cv2.imshow(window_name, overlay_img)
    cv2.waitKey(0)
    cv2.destroyAllWindows()


# ------------------------------------------------------------
# 테스트
# ------------------------------------------------------------
if __name__ == "__main__":
    from .._encoding import setup_encoding
    setup_encoding()

    print("=== Overlay Test ===\n")

    # 최신 이미지 쌍 찾기
    if not os.path.isdir(DATASET_DIR):
        print(f"'{DATASET_DIR}' not found")
        sys.exit(1)

    files = os.listdir(DATASET_DIR)
    thermal_jpgs = sorted([f for f in files if f.endswith(".jpg") and "_visual" not in f and "_overlay" not in f])

    if not thermal_jpgs:
        print("No thermal images found")
        sys.exit(1)

    test_jpg = thermal_jpgs[-1]
    base = test_jpg.replace(".jpg", "")
    thermal_path = os.path.join(DATASET_DIR, test_jpg)
    visual_path = os.path.join(DATASET_DIR, f"{base}_visual.jpg")

    print(f"Thermal: {thermal_path}")
    print(f"Visual : {visual_path} (exists: {os.path.isfile(visual_path)})")

    H = _load_homography()
    print(f"Homography: {'found' if H is not None else 'not found (using thermal image)'}")

    # ROI 값 (roi.py에서 가져오거나 직접 지정)
    # 테스트용: Thermal 이미지 기준 중앙 영역
    test_roi = (140, 80, 330, 280)

    overlay = create_overlay(
        thermal_jpg_path=thermal_path,
        visual_jpg_path=visual_path,
        roi_bounds=test_roi,
        max_temp=55.3,
        mean_temp=42.1,
        hot_temp=50.2,
        status="Warning",
        homography=H,
    )

    save_overlay(base, overlay)
    print("Overlay image saved. Run with GUI to preview: cv2.imshow")
    # show_overlay(overlay)  # GUI 필요
