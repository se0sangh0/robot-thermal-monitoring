"""
calibration.py - Thermal-RGB Homography 캘리브레이션 도구

Thermal 이미지와 RGB 이미지에서 대응점을 선택하여 Homography 행렬을 계산합니다.
계산된 행렬은 thermal_to_rgb.npy로 저장됩니다.

조작:
    마우스 클릭 (좌우 교차) : RGB → Thermal 대응점 선택
    S             : 현재까지의 점으로 Homography 계산 및 저장
    R             : 모든 선택점 초기화
    Z             : 마지막 선택점 취소 (Undo)
    ESC / Q       : 종료 (변경사항 저장 안 함)
"""

import cv2
import numpy as np
import sys
import os
import glob
import tempfile
from pathlib import Path

from ..config import factory_mode_enabled, load_config, require_approved_config, resolve_runtime_path

thermal_pts = []
rgb_pts = []
pair_state = "rgb"  # "rgb" or "thermal"
t_mouse_x, t_mouse_y = -1, -1  # Thermal 창 마우스 (원본 해상도)
r_mouse_x, r_mouse_y = -1, -1  # RGB 창 마우스 (원본 해상도)

ZOOM_SIZE = 10      # 확대경 영역 크기 (px)
ZOOM_SCALE = 3.0    # 확대 배율
MAX_MEAN_ERROR_PX = 100.0   # 평균 재투영 오차 허용 기준
MAX_POINT_ERROR_PX = 250.0  # 개별 최대 오차 허용 기준
MIN_CALIBRATION_POINT_PAIRS = 6
BUTTON_BAR_HEIGHT = 44
CALIBRATION_WINDOW_TITLE = "Calibration - Thermal | RGB"
CALIBRATION_WINDOW_WIDTH = 1344
CALIBRATION_WINDOW_HEIGHT = 756
CALIBRATION_WINDOW_MIN_WIDTH = 400
CALIBRATION_WINDOW_MIN_HEIGHT = 240
# 현장 PC 모니터 해상도에 맞춰 사용하는 최종 작업창 비율이다.
CALIBRATION_WINDOW_RATIO = 0.40
_BUTTONS = [
    ("Save",  (50, 160, 50), "save"),
    ("Undo",  (160, 160, 50), "undo"),
    ("Reset", (180, 80, 50), "reset"),
    ("Quit",  (50, 50, 180), "quit"),
]


def draw_crosshair(img, x, y, color, size=4, thickness=1, gap=2):
    """정밀 마커: 십자선 + 얇은 원 (중심점이 빈 공간으로 보임)"""
    cv2.line(img, (x - size, y), (x - gap, y), color, thickness)
    cv2.line(img, (x + gap, y), (x + size, y), color, thickness)
    cv2.line(img, (x, y - size), (x, y - gap), color, thickness)
    cv2.line(img, (x, y + gap), (x, y + size), color, thickness)
    cv2.circle(img, (x, y), size, color, 1)


def click_thermal(event, x, y, flags, param):
    global pair_state, t_mouse_x, t_mouse_y
    if event == cv2.EVENT_MOUSEMOVE or event == cv2.EVENT_LBUTTONDOWN:
        t_mouse_x, t_mouse_y = x, y
    if event == cv2.EVENT_LBUTTONDOWN:
        if pair_state == "thermal":
            thermal_pts.append([x, y])
            pair_state = "rgb"
            print(f"[{len(thermal_pts)}] Thermal : {x}, {y} -> RGB 클릭 대기")
        else:
            print("[경고] RGB 포인트를 먼저 클릭하세요.")


def click_rgb(event, x, y, flags, param):
    global pair_state, r_mouse_x, r_mouse_y
    if event == cv2.EVENT_MOUSEMOVE or event == cv2.EVENT_LBUTTONDOWN:
        r_mouse_x, r_mouse_y = x, y
    if event == cv2.EVENT_LBUTTONDOWN:
        if pair_state == "rgb":
            rgb_pts.append([x, y])
            pair_state = "thermal"
            print(f"[{len(rgb_pts)}] RGB : {x}, {y} -> Thermal 클릭 대기")
        else:
            print("[경고] Thermal 포인트를 먼저 클릭하세요.")


def resize_for_display(img, width):
    h, w = img.shape[:2]
    height = int(h * width / w)
    return cv2.resize(img, (width, height))


def calibration_point_metrics(points, image_width: int, image_height: int) -> dict:
    """대응점의 가로·세로 분포와 Convex Hull 면적 비율을 계산한다."""
    pts = np.asarray(points, dtype=np.float32).reshape(-1, 2)
    if len(pts) == 0 or image_width <= 0 or image_height <= 0:
        return {
            "point_count": len(pts),
            "x_span_ratio": 0.0,
            "y_span_ratio": 0.0,
            "hull_area_ratio": 0.0,
        }

    x_span = float(pts[:, 0].max() - pts[:, 0].min()) / image_width
    y_span = float(pts[:, 1].max() - pts[:, 1].min()) / image_height
    hull_area = 0.0
    if len(pts) >= 3:
        hull = cv2.convexHull(pts.reshape(-1, 1, 2))
        hull_area = float(cv2.contourArea(hull))
    return {
        "point_count": len(pts),
        "x_span_ratio": x_span,
        "y_span_ratio": y_span,
        "hull_area_ratio": hull_area / float(image_width * image_height),
    }


def _compute_button_rects(canvas_width: int, image_height: int):
    """ROI 설정 도구와 같은 방식으로 하단 버튼 위치를 계산한다."""
    gap = 8
    button_width = min(
        92,
        max(52, (canvas_width - 16 - (len(_BUTTONS) - 1) * gap) // len(_BUTTONS)),
    )
    button_height = 30
    total_width = len(_BUTTONS) * button_width + (len(_BUTTONS) - 1) * gap
    start_x = (canvas_width - total_width) // 2
    y = image_height + (BUTTON_BAR_HEIGHT - button_height) // 2
    return [
        (start_x + index * (button_width + gap), y,
         start_x + index * (button_width + gap) + button_width, y + button_height)
        for index in range(len(_BUTTONS))
    ]


def _draw_button_bar(canvas, image_height, button_rects):
    """Thermal 창 하단에 클릭 가능한 버튼 바를 그린다."""
    cv2.rectangle(
        canvas, (0, image_height), (canvas.shape[1], canvas.shape[0]),
        (55, 55, 55), -1,
    )
    cv2.line(canvas, (0, image_height), (canvas.shape[1], image_height), (100, 100, 100), 1)
    for (label, rgb, _), (x1, y1, x2, y2) in zip(_BUTTONS, button_rects):
        bgr = (rgb[2], rgb[1], rgb[0])
        cv2.rectangle(canvas, (x1, y1), (x2, y2), bgr, -1)
        cv2.rectangle(canvas, (x1, y1), (x2, y2), (180, 180, 180), 1)
        size = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.52, 2)[0]
        text_x = x1 + (x2 - x1 - size[0]) // 2
        text_y = y1 + (y2 - y1 + size[1]) // 2
        cv2.putText(
            canvas, label, (text_x, text_y),
            cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 2,
        )



def _read_image(path):
    """Decode an image from bytes so Windows Unicode paths work reliably."""
    if not path:
        return None
    try:
        data = Path(path).read_bytes()
        if not data:
            return None
        return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    except (OSError, ValueError, cv2.error):
        return None
def _save_calibration(output_path, calibration_data, *, expected_config=None):
    """Atomically publish the locally stored calibration."""
    if expected_config is not None:
        current = load_config(force_reload=True, strict=factory_mode_enabled(), reject_invalid=True, require_existing=True, cache_result=False)
        require_approved_config(current, expected_config)
    target = Path(output_path)
    descriptor, staged_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent,
    )
    staged = Path(staged_name)
    try:
        with os.fdopen(descriptor, "wb") as calibration_file:
            np.save(calibration_file, calibration_data)
            calibration_file.flush()
            os.fsync(calibration_file.fileno())
        os.replace(staged, target)
    finally:
        staged.unlink(missing_ok=True)

def run_calibration(
    thermal_path=None,
    rgb_path=None,
    event_pump=None,
    display_bounds=None,
    expected_config=None,
):
    """GUI 또는 CLI에서 호출 가능한 캘리브레이션 진입점."""
    global thermal_pts, rgb_pts, pair_state, t_mouse_x, t_mouse_y, r_mouse_x, r_mouse_y
    thermal_pts.clear()
    rgb_pts.clear()
    pair_state = "rgb"
    t_mouse_x = t_mouse_y = r_mouse_x = r_mouse_y = -1

    # Calibration is a dashboard-owned tool.  It must not resurrect a missing
    # config via legacy fallback after the production startup gate accepted it.
    cfg = load_config(force_reload=True, strict=factory_mode_enabled(), reject_invalid=True, require_existing=True, cache_result=False)
    require_approved_config(cfg, expected_config)
    DATASET_DIR = str(resolve_runtime_path(cfg.paths.dataset_dir))

    if thermal_path is None:
        if len(sys.argv) >= 3:
            thermal_path = sys.argv[1]
            rgb_path = sys.argv[2]
        elif len(sys.argv) == 2:
            thermal_path = sys.argv[1]
            rgb_path = os.path.splitext(thermal_path)[0] + "_visual.jpg"
        else:
            jpg_files = sorted(glob.glob(os.path.join(DATASET_DIR, "**", "*.jpg"), recursive=True))
            visual_files = [f for f in jpg_files if os.path.basename(f).find("_visual") != -1]
            thermal_files = [f for f in jpg_files if os.path.basename(f).find("_visual") == -1 and os.path.basename(f).find("_overlay") == -1]
            if thermal_files:
                thermal_path = thermal_files[-1]
                matching_visual = os.path.splitext(thermal_path)[0] + "_visual.jpg"
                rgb_path = matching_visual if matching_visual in visual_files else (visual_files[-1] if visual_files else None)

    thermal = _read_image(thermal_path)
    rgb = _read_image(rgb_path)

    if thermal is None:
        print(f"Thermal 이미지를 불러올 수 없습니다: {thermal_path}")
        return
    if rgb is None:
        print(f"RGB 이미지를 불러올 수 없습니다: {rgb_path}")
        return

    # ── 동일 캡처 사이클 쌍인지 검증 ──
    t_stem = os.path.splitext(os.path.basename(thermal_path))[0]
    v_stem = os.path.splitext(os.path.basename(rgb_path))[0]
    if v_stem.endswith("_visual"):
        v_base = v_stem[:-len("_visual")]
    else:
        v_base = v_stem
    if t_stem != v_base:
        print(f"\n⚠  경고: Thermal과 Visual이 같은 촬영 시점이 아닙니다!")
        print(f"  Thermal  →  {os.path.basename(thermal_path)}")
        print(f"  Visual   →  {os.path.basename(rgb_path)}")
        print(f"  서로 다른 시점의 이미지로 캘리브레이션하면 로봇이 움직인")
        print(f"  만큼 Homography가 틀어져 오버레이 정합도가 떨어집니다.")
        print(f"\n  계속하려면 Enter, 중단하려면 Ctrl+C: ", end="")
        input()

    print(f"Thermal: {thermal_path}")
    print(f"RGB: {rgb_path}")
    print("  Click alternating: RGB -> Thermal -> RGB -> ...")
    print("  S = compute & save   R = reset   Z = undo   ESC/Q = quit without saving")

    screen_x, screen_y, screen_w, screen_h = display_bounds or (0, 0, 1920, 1080)
    # 실제 캘리브레이션 캔버스는 화면의 40%를 사용한다. 바깥쪽 OpenCV/OS
    # 프레임까지 포함하면 ROI 창보다 조금 작은 수준의 체감 크기가 된다.
    canvas_width = max(
        CALIBRATION_WINDOW_MIN_WIDTH,
        min(int(screen_w * CALIBRATION_WINDOW_RATIO), CALIBRATION_WINDOW_WIDTH),
    )
    canvas_width -= canvas_width % 2
    canvas_height = max(
        CALIBRATION_WINDOW_MIN_HEIGHT,
        min(int(screen_h * CALIBRATION_WINDOW_RATIO), CALIBRATION_WINDOW_HEIGHT),
    )
    image_area_height = canvas_height - BUTTON_BAR_HEIGHT
    panel_width = canvas_width // 2

    thermal_width_by_height = int(
        image_area_height * thermal.shape[1] / thermal.shape[0]
    )
    rgb_width_by_height = int(
        image_area_height * rgb.shape[1] / rgb.shape[0]
    )
    responsive_width = max(
        160,
        min(panel_width, thermal_width_by_height, rgb_width_by_height),
    )

    # WINDOW_AUTOSIZE는 창 관리자·DPI 환경에 따라 이미지 원본 크기를 우선해
    # 계산된 반응형 크기가 적용되지 않을 수 있다. WINDOW_NORMAL로 생성한 뒤
    # 목표 작업 영역을 명시적으로 지정한다.
    cv2.namedWindow(CALIBRATION_WINDOW_TITLE, cv2.WINDOW_NORMAL)
    cv2.resizeWindow(
        CALIBRATION_WINDOW_TITLE,
        canvas_width,
        canvas_height,
    )
    try:
        cv2.setWindowProperty(
            CALIBRATION_WINDOW_TITLE, cv2.WND_PROP_TOPMOST, 1,
        )
    except cv2.error:
        pass

    thermal_disp = resize_for_display(thermal, responsive_width)
    rgb_disp = resize_for_display(rgb, responsive_width)

    rgb_x_offset = (panel_width - rgb_disp.shape[1]) // 2
    thermal_x_offset = panel_width + (panel_width - thermal_disp.shape[1]) // 2
    rgb_y_offset = (image_area_height - rgb_disp.shape[0]) // 2
    thermal_y_offset = (image_area_height - thermal_disp.shape[0]) // 2
    cv2.moveWindow(
        CALIBRATION_WINDOW_TITLE,
        screen_x + max(12, (screen_w - canvas_width) // 2),
        screen_y + max(12, (screen_h - canvas_height) // 2),
    )

    thermal_scale = thermal.shape[1] / thermal_disp.shape[1]
    rgb_scale = rgb.shape[1] / rgb_disp.shape[1]
    button_rects = _compute_button_rects(canvas_width, image_area_height)
    button_action = {"value": None}

    def calibration_callback(event, x, y, flags, param):
        if y >= image_area_height:
            if event == cv2.EVENT_LBUTTONDOWN:
                for (_, _, action), (x1, y1, x2, y2) in zip(_BUTTONS, button_rects):
                    if x1 <= x <= x2 and y1 <= y <= y2:
                        button_action["value"] = action
                        break
            return
        rgb_local_x = x - rgb_x_offset
        rgb_local_y = y - rgb_y_offset
        if (
            0 <= rgb_local_x < rgb_disp.shape[1]
            and 0 <= rgb_local_y < rgb_disp.shape[0]
        ):
            return click_rgb(
                event,
                int(rgb_local_x * rgb_scale),
                int(rgb_local_y * rgb_scale),
                flags,
                param,
            )
        thermal_local_x = x - thermal_x_offset
        thermal_local_y = y - thermal_y_offset
        if (
            0 <= thermal_local_x < thermal_disp.shape[1]
            and 0 <= thermal_local_y < thermal_disp.shape[0]
        ):
            return click_thermal(
                event,
                int(thermal_local_x * thermal_scale),
                int(thermal_local_y * thermal_scale),
                flags,
                param,
            )

    cv2.setMouseCallback(CALIBRATION_WINDOW_TITLE, calibration_callback)

    windows_rendered = False
    while True:
        # 닫힌 창을 다음 imshow가 다시 생성하기 전에 감지한다.
        if windows_rendered:
            try:
                if cv2.getWindowProperty(
                    CALIBRATION_WINDOW_TITLE, cv2.WND_PROP_VISIBLE,
                ) < 1:
                    print("Quit without saving.")
                    cv2.destroyAllWindows()
                    return False
            except cv2.error:
                print("Quit without saving.")
                cv2.destroyAllWindows()
                return False

        t = thermal_disp.copy()
        r = rgb_disp.copy()

        for i, pt in enumerate(thermal_pts):
            dp = (int(pt[0] / thermal_scale), int(pt[1] / thermal_scale))
            draw_crosshair(t, *dp, (0, 0, 255), size=4)
            cv2.putText(t, str(i + 1), (dp[0] + 6, dp[1] - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
        for i, pt in enumerate(rgb_pts):
            dp = (int(pt[0] / rgb_scale), int(pt[1] / rgb_scale))
            draw_crosshair(r, *dp, (0, 0, 255), size=4)
            cv2.putText(r, str(i + 1), (dp[0] + 6, dp[1] - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)

        if t_mouse_x >= 0 and t_mouse_y >= 0:
            hs = ZOOM_SIZE // 2
            ox, oy = t_mouse_x, t_mouse_y
            x1, y1 = max(0, ox - hs), max(0, oy - hs)
            x2, y2 = min(thermal.shape[1], ox + hs), min(thermal.shape[0], oy + hs)
            if x2 > x1 and y2 > y1:
                roi = thermal[y1:y2, x1:x2]
                zoomed = cv2.resize(roi, None, fx=ZOOM_SCALE, fy=ZOOM_SCALE,
                                    interpolation=cv2.INTER_NEAREST)
                cx = int((ox - x1) * ZOOM_SCALE)
                cy = int((oy - y1) * ZOOM_SCALE)
                draw_crosshair(zoomed, cx, cy, (0, 255, 255), size=3, thickness=1, gap=1)
                zh, zw = zoomed.shape[:2]
                margin = 8
                px = t.shape[1] - zw - margin
                py = t.shape[0] - zh - margin
                if px >= 0 and py >= 0:
                    zoomed = cv2.rectangle(zoomed, (0, 0), (zw - 1, zh - 1), (255, 255, 0), 1)
                    t[py:py + zh, px:px + zw] = zoomed

        if r_mouse_x >= 0 and r_mouse_y >= 0:
            hs = ZOOM_SIZE // 2
            ox, oy = r_mouse_x, r_mouse_y
            x1, y1 = max(0, ox - hs), max(0, oy - hs)
            x2, y2 = min(rgb.shape[1], ox + hs), min(rgb.shape[0], oy + hs)
            if x2 > x1 and y2 > y1:
                roi = rgb[y1:y2, x1:x2]
                zoomed = cv2.resize(roi, None, fx=ZOOM_SCALE, fy=ZOOM_SCALE,
                                    interpolation=cv2.INTER_NEAREST)
                cx = int((ox - x1) * ZOOM_SCALE)
                cy = int((oy - y1) * ZOOM_SCALE)
                draw_crosshair(zoomed, cx, cy, (0, 255, 255), size=3, thickness=1, gap=1)
                zh, zw = zoomed.shape[:2]
                margin = 8
                px = r.shape[1] - zw - margin
                py = r.shape[0] - zh - margin
                if px >= 0 and py >= 0:
                    zoomed = cv2.rectangle(zoomed, (0, 0), (zw - 1, zh - 1), (255, 255, 0), 1)
                    r[py:py + zh, px:px + zw] = zoomed

        cv2.putText(t, "Thermal | S: save  R: reset  Z: undo  Q: quit",
                    (10, t.shape[0] - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
        cv2.putText(r, "RGB | S: save  R: reset  Z: undo  Q: quit",
                    (10, r.shape[0] - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)

        canvas = np.zeros(
            (canvas_height, canvas_width, 3), dtype=np.uint8,
        )
        canvas[
            rgb_y_offset:rgb_y_offset + r.shape[0],
            rgb_x_offset:rgb_x_offset + r.shape[1],
        ] = r
        canvas[
            thermal_y_offset:thermal_y_offset + t.shape[0],
            thermal_x_offset:thermal_x_offset + t.shape[1],
        ] = t
        cv2.line(
            canvas, (panel_width, 0), (panel_width, image_area_height),
            (120, 120, 120), 1,
        )
        cv2.putText(
            canvas, "VISUAL (RGB)", (10, 22),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2,
        )
        cv2.putText(
            canvas, "THERMAL", (panel_width + 10, 22),
            cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2,
        )
        _draw_button_bar(canvas, image_area_height, button_rects)

        cv2.imshow(CALIBRATION_WINDOW_TITLE, canvas)
        windows_rendered = True

        key = cv2.waitKey(1)
        if event_pump is not None:
            event_pump()
        action = button_action["value"]
        button_action["value"] = None

        # 두 창 중 하나라도 X로 닫히면 Quit과 동일하게 전체 작업을 종료한다.
        try:
            window_closed = cv2.getWindowProperty(
                CALIBRATION_WINDOW_TITLE, cv2.WND_PROP_VISIBLE,
            ) < 1
        except cv2.error:
            window_closed = True

        if window_closed or key == ord('q') or key == 27 or action == "quit":
            print("Quit without saving.")
            cv2.destroyAllWindows()
            return False
        elif key == ord('r') or action == "reset":
            thermal_pts.clear()
            rgb_pts.clear()
            pair_state = "rgb"
            print("[Reset] All points cleared.")
        elif key == ord('z') or action == "undo":
            if pair_state == "rgb" and thermal_pts:
                thermal_pts.pop()
                pair_state = "thermal"
                print(f"[Undo] Last thermal point removed ({len(thermal_pts)} remaining)")
            elif pair_state == "thermal" and rgb_pts:
                rgb_pts.pop()
                pair_state = "rgb"
                print(f"[Undo] Last RGB point removed ({len(rgb_pts)} remaining)")
            else:
                print("[Undo] Nothing to undo.")
        elif key == ord('s') or action == "save":
            if len(thermal_pts) < MIN_CALIBRATION_POINT_PAIRS:
                print(
                    f"[Save] Need at least {MIN_CALIBRATION_POINT_PAIRS} point pairs, "
                    f"currently have {len(thermal_pts)}"
                )
                _show_minimum_points_dialog(len(thermal_pts))
            elif len(thermal_pts) != len(rgb_pts):
                print(f"[Save] Point count mismatch: thermal={len(thermal_pts)} vs rgb={len(rgb_pts)}")
            else:
                break

    cv2.destroyAllWindows()

    thermal_arr = np.array(thermal_pts, dtype=np.float32)
    rgb_arr = np.array(rgb_pts, dtype=np.float32)

    H, _ = cv2.findHomography(thermal_arr, rgb_arr)
    if H is None:
        print("Homography 계산 실패 (점들이 동일선상에 있을 수 있습니다).")
        return False

    # 재투영 오차 검증
    projected = cv2.perspectiveTransform(thermal_arr.reshape(-1, 1, 2), H).reshape(-1, 2)
    errors = np.linalg.norm(projected - rgb_arr, axis=1)
    mean_error = float(errors.mean())
    max_error = float(errors.max())

    print(f"평균 재투영 오차: {mean_error:.4f}")
    print(f"최대 재투영 오차: {max_error:.4f}")
    for i, e in enumerate(errors):
        print(f"  pair {i}: {e:.4f}")

    if mean_error > MAX_MEAN_ERROR_PX or max_error > MAX_POINT_ERROR_PX:
        print(f"[오차 초과] 평균 {mean_error:.2f}px / 최대 {max_error:.2f}px")
        print(f"허용 기준: 평균 {MAX_MEAN_ERROR_PX:.1f}px 이하, 최대 {MAX_POINT_ERROR_PX:.1f}px 이하")
        print("전체 리셋 후 특징이 명확하고 화면 전체에 고르게 분포된 대응점을 다시 선택하세요.")
        _show_error_dialog(mean_error, max_error, len(thermal_arr))
        return False

    output_path = str(resolve_runtime_path(cfg.paths.homography_path))
    # H + 대응점을 dict로 묶어서 저장 (기존 호환성을 위해 .npz 대신 .npy 확장자 유지)
    calib_data = {
        "H": H,
        "thermal_pts": np.array(thermal_pts, dtype=np.float32),
        "visual_pts": np.array(rgb_pts, dtype=np.float32),
        "thermal_size": (thermal.shape[1], thermal.shape[0]),
        "visual_size": (rgb.shape[1], rgb.shape[0]),
    }
    thermal_metrics = calibration_point_metrics(
        thermal_pts, thermal.shape[1], thermal.shape[0],
    )
    visual_metrics = calibration_point_metrics(
        rgb_pts, rgb.shape[1], rgb.shape[0],
    )
    for label, metrics in (("Thermal", thermal_metrics), ("Visual", visual_metrics)):
        print(
            f"{label} 대응점 분포: "
            f"가로 {metrics['x_span_ratio'] * 100:.1f}% / "
            f"세로 {metrics['y_span_ratio'] * 100:.1f}% / "
            f"Hull 면적 {metrics['hull_area_ratio'] * 100:.1f}%"
        )
    _show_calibration_quality_dialog(
        thermal_metrics,
        visual_metrics,
        mean_error,
        max_error,
    )

    _save_calibration(output_path, calib_data, expected_config=cfg)
    print(f"Homography saved: {output_path}")
    print("Homography matrix:")
    print(H)

    pt = np.array([[[320, 240]]], dtype=np.float32)
    rgb_pt = cv2.perspectiveTransform(pt, H)
    print(rgb_pt)
    return True


def _show_error_dialog(mean_error: float, max_error: float, pair_count: int):
    """Tkinter 경고창: 오차가 기준을 초과하면 알림."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning(
            "캘리브레이션 보정 필요",
            "캘리브레이션 오차가 허용 기준보다 큽니다.\n"
            "보정값을 저장하지 않았습니다.\n\n"
            f"대응점: {pair_count}쌍\n"
            f"평균 오차: {mean_error:.2f}px\n"
            f"최대 오차: {max_error:.2f}px\n\n"
            f"허용 기준: 평균 {MAX_MEAN_ERROR_PX:.1f}px 이하, 최대 {MAX_POINT_ERROR_PX:.1f}px 이하\n\n"
            "전체 리셋(R) 후 화면 전체에 고르게 분포된 대응점을 다시 선택하세요.",
        )
        root.destroy()
    except Exception:
        pass


def _show_minimum_points_dialog(pair_count: int):
    """대응점이 6쌍 미만이면 저장하지 않고 추가 선택을 안내한다."""
    try:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        messagebox.showwarning(
            "캘리브레이션 대응점 부족",
            "캘리브레이션을 완료하려면 대응점을 6쌍 이상 지정해야 합니다.\n"
            "보정값을 저장하지 않았습니다.\n\n"
            f"현재 대응점: {pair_count}쌍\n"
            f"필요 대응점: {MIN_CALIBRATION_POINT_PAIRS}쌍 이상\n\n"
            "RGB와 Thermal 이미지에서 같은 위치의 대응점을 추가로 선택한 뒤 "
            "다시 저장하세요.",
        )
        root.destroy()
    except Exception:
        pass


def _show_calibration_quality_dialog(
    thermal_metrics: dict,
    visual_metrics: dict,
    mean_error: float,
    max_error: float,
):
    """저장을 차단하지 않고 캘리브레이션 점 분포 정보를 보여준다."""
    try:
        import tkinter as tk
        from tkinter import messagebox

        def metrics_text(label: str, metrics: dict) -> str:
            return (
                f"{label} ({metrics['point_count']}점)\n"
                f"- 가로 분포: {metrics['x_span_ratio'] * 100:.1f}%\n"
                f"- 세로 분포: {metrics['y_span_ratio'] * 100:.1f}%\n"
                f"- Convex Hull 면적: {metrics['hull_area_ratio'] * 100:.1f}%"
            )

        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "캘리브레이션 저장 완료 · 점 분포 정보",
            "캘리브레이션을 저장했습니다.\n"
            "\n"
            f"{metrics_text('Thermal', thermal_metrics)}\n\n"
            f"{metrics_text('Visual', visual_metrics)}\n\n"
            f"평균 재투영 오차: {mean_error:.2f}px\n"
            f"최대 재투영 오차: {max_error:.2f}px",
        )
        root.destroy()
    except Exception:
        pass


if __name__ == "__main__":
    from ..operational_mode import exit_legacy_operation

    exit_legacy_operation("python -m thermal_monitoring.ui.calibration")
