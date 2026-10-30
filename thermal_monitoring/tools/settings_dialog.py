"""환경설정 창: 카메라 주소, 저장 폴더, ROI, 온도 기준과 알림 설정."""

from __future__ import annotations

import os
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import cv2
import requests
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from ..config import (
    PROJECT_ROOT,
    ConfigValidationError,
    bounded_backend_timeout,
    factory_mode_enabled,
    load_config,
    resolve_runtime_path,
    save_collection_config,
    validate_config,
)
from ..data import pairs
from ..logger import get_logger
from .telegram_settings_panel import TelegramSettingsPanel

if TYPE_CHECKING:
    from .product_dashboard import ProductDashboard

_file_log = get_logger("tools.dashboard")


class SettingsDialog:
    def __init__(self, dashboard: ProductDashboard):
        self.d = dashboard
        self.win = tk.Toplevel(dashboard.root)
        self.win.title("환경설정")
        self.win.geometry("720x620")
        self.win.transient(dashboard.root)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._roi_editor_running = False
        self._calibration_running = False
        self._tool_running: Optional[str] = None
        self._tool_window_titles: tuple[str, ...] = ()
        self._tool_guard_window: Optional[tk.Toplevel] = None
        notebook = ttk.Notebook(self.win)
        notebook.pack(fill="both", expand=True, padx=14, pady=14)
        general = ttk.Frame(notebook, padding=16)
        roi = ttk.Frame(notebook, padding=16)
        advanced = ttk.Frame(notebook, padding=16)
        notifications = ttk.Frame(notebook, padding=16)
        notebook.add(general, text="일반")
        notebook.add(roi, text="감시 영역")
        notebook.add(advanced, text="고급 설정")
        notebook.add(notifications, text="알림 전송 설정")
        self.ip = tk.StringVar(value=self.d.cfg.camera.ip)
        self.dataset_dir = tk.StringVar(value=self.d.cfg.paths.dataset_dir)
        self.baseline = tk.StringVar(value=str(self.d.cfg.roi.baseline_temp))
        self.warning = tk.StringVar(value=str(self.d.cfg.roi.warning_delta))
        self.critical = tk.StringVar(value=str(self.d.cfg.roi.critical_delta))
        self._build_general_tab(general)
        self._build_roi_tab(roi)
        self._build_advanced_tab(advanced)
        self.telegram_panel = TelegramSettingsPanel(
            notifications,
            dialog_window=self.win,
            dashboard=self.d,
        )
        buttons = ttk.Frame(self.win)
        buttons.pack(fill="x", padx=14, pady=(0, 14))
        ttk.Button(buttons, text="취소", command=self.close).pack(side="right", padx=4)
        ttk.Button(
            buttons,
            text="저장",
            style="Action.TButton",
            command=self.save,
        ).pack(side="right", padx=4)

    def _build_general_tab(self, parent):
        self._field(parent, "카메라 주소", self.ip, 0)
        self._path_field(parent, "데이터 저장 폴더", self.dataset_dir, 1)
        ttk.Label(
            parent,
            text="촬영 이미지, 온도 배열과 오버레이가 선택한 폴더에 저장됩니다.",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=12)

    def _build_roi_tab(self, parent):
        ttk.Label(
            parent,
            text="가시광 이미지에서 감시할 설비 영역을 지정합니다.",
            font=("맑은 고딕", 11, "bold"),
        ).pack(anchor="w", pady=8)
        self.roi_button = ttk.Button(
            parent,
            text="가시광 이미지에서 ROI 설정",
            command=self.open_roi_editor,
        )
        self.roi_button.pack(anchor="w", pady=8)
        ttk.Separator(parent, orient="horizontal").pack(fill="x", pady=14)
        ttk.Label(
            parent,
            text="Thermal-RGB 위치 보정",
            font=("맑은 고딕", 11, "bold"),
        ).pack(anchor="w", pady=(0, 4))
        ttk.Label(
            parent,
            text="카메라 설치 위치가 바뀐 경우 두 영상의 대응점을 다시 지정합니다.",
        ).pack(anchor="w", pady=(0, 8))
        self.calibration_button = ttk.Button(
            parent,
            text="캘리브레이션 실행",
            command=self.open_calibration,
        )
        self.calibration_button.pack(anchor="w", pady=4)

    def _build_advanced_tab(self, parent):
        self._field(parent, "정상 기준 온도(°C)", self.baseline, 0)
        self._field(parent, "경고 상승폭(°C)", self.warning, 1)
        self._field(parent, "위험 상승폭(°C)", self.critical, 2)

    def close(self):
        if self._tool_running:
            return
        if not self.telegram_panel.close_for_dialog():
            return
        self.d.settings_dialog = None
        self.d.settings_button.configure(style="Action.TButton")
        if self.win.winfo_exists():
            self.win.destroy()

    def _focus_running_tool(self):
        """실행 중인 OpenCV 도구 창을 새로 만들지 않고 앞으로 가져온다."""
        for title in self._tool_window_titles:
            try:
                if cv2.getWindowProperty(title, cv2.WND_PROP_VISIBLE) >= 1:
                    cv2.setWindowProperty(title, cv2.WND_PROP_TOPMOST, 1)
            except cv2.error:
                continue

    def _show_tool_guard(self):
        """OpenCV 도구 실행 중 대시보드 입력이 대기열에 쌓이지 않게 한다."""
        guard = tk.Toplevel(self.win)
        guard.title("작업 진행 중")
        guard.transient(self.win)
        guard.resizable(False, False)
        # 실제 캘리브레이션 작업창과는 별도인 안내창이다. 고정 320×130은
        # 고해상도·고DPI 화면에서 지나치게 작으므로 화면 비율 안에서 제한한다.
        screen_width = self.win.winfo_screenwidth()
        screen_height = self.win.winfo_screenheight()
        guard_width = max(380, min(460, int(screen_width * 0.28)))
        guard_height = max(160, min(190, int(screen_height * 0.18)))
        guard.geometry(f"{guard_width}x{guard_height}")
        guard.protocol("WM_DELETE_WINDOW", lambda: None)

        body = ttk.Frame(guard, padding=18)
        body.pack(fill="both", expand=True)
        ttk.Label(
            body,
            text="캘리브레이션 창에서 작업을 완료하세요.",
            font=("맑은 고딕", 11, "bold"),
        ).pack(pady=(0, 16))
        ttk.Button(
            body,
            text="캘리브레이션 창 보기",
            command=self._focus_running_tool,
        ).pack()

        guard.update_idletasks()
        x = self.win.winfo_rootx() + (self.win.winfo_width() - guard.winfo_width()) // 2
        y = self.win.winfo_rooty() + (self.win.winfo_height() - guard.winfo_height()) // 2
        guard.geometry(f"+{max(0, x)}+{max(0, y)}")
        guard.grab_set()
        guard.lift()
        guard.focus_force()
        self._tool_guard_window = guard

    def _pump_tool_events(self):
        """OpenCV 루프 중 모달 가드의 Tk 이벤트를 처리한다."""
        try:
            if self._tool_guard_window and self._tool_guard_window.winfo_exists():
                self._tool_guard_window.update()
        except tk.TclError:
            # 종료 경합으로 가드가 먼저 파괴돼도 OpenCV 도구는 계속 종료할 수 있다.
            pass

    def _begin_tool(self, tool_name: str) -> bool:
        """ROI/캘리브레이션 도구는 프로세스에서 한 번에 하나만 실행한다."""
        if self._tool_running:
            self.d._add_operating_log(
                "설정", "실패", f"{self._tool_running} 작업이 이미 실행 중"
            )
            messagebox.showinfo(
                "작업 진행 중",
                f"{self._tool_running} 작업이 이미 실행 중입니다.",
                parent=self.win,
            )
            return False
        self._tool_running = tool_name
        self._roi_editor_running = tool_name == "ROI 설정"
        self._calibration_running = tool_name == "캘리브레이션"
        self.roi_button.configure(
            style="Active.TButton" if self._roi_editor_running else "TButton"
        )
        self.calibration_button.configure(
            style="Active.TButton" if self._calibration_running else "TButton"
        )
        self.win.update_idletasks()
        self.win.grab_release()
        return True

    def _end_tool(self):
        if self._tool_guard_window:
            try:
                if self._tool_guard_window.winfo_exists():
                    self._tool_guard_window.grab_release()
                    self._tool_guard_window.destroy()
            except tk.TclError:
                pass
            self._tool_guard_window = None
        self._tool_running = None
        self._tool_window_titles = ()
        self._roi_editor_running = False
        self._calibration_running = False
        self.roi_button.configure(style="TButton")
        self.calibration_button.configure(style="TButton")
        if self.win.winfo_exists():
            self.win.grab_set()

    def _tool_display_bounds(self):
        """현재 Tk 가상 화면 영역을 OpenCV 도구에 전달한다."""
        self.win.update_idletasks()
        return (
            self.win.winfo_vrootx(),
            self.win.winfo_vrooty(),
            self.win.winfo_vrootwidth(),
            self.win.winfo_vrootheight(),
        )

    @staticmethod
    def _field(parent, label, variable, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=8, padx=(0, 12))
        ttk.Entry(parent, textvariable=variable, width=34).grid(row=row, column=1, sticky="ew", pady=8)
        parent.columnconfigure(1, weight=1)

    def _path_field(self, parent, label, variable, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=8, padx=(0, 12))
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=8)
        ttk.Button(parent, text="찾아보기...", command=self._browse_dataset_dir).grid(
            row=row, column=2, sticky="e", padx=(8, 0), pady=8)
        parent.columnconfigure(1, weight=1)

    def _browse_dataset_dir(self):
        current = os.path.expandvars(os.path.expanduser(self.dataset_dir.get().strip()))
        initial = current if current and os.path.isdir(current) else os.getcwd()
        selected = filedialog.askdirectory(
            parent=self.win,
            title="데이터 저장 폴더 선택",
            initialdir=initial,
            mustexist=False,
        )
        if selected:
            self.dataset_dir.set(os.path.normpath(selected))

    @staticmethod
    def _latest_complete_image_pair(dataset: Path):
        """가장 최신의 Thermal/Visual 완성 쌍을 반환한다 (공용 pairs 모듈 위임)."""
        return pairs.latest_complete_pair(dataset)

    def open_roi_editor(self):
        if not self._require_factory_capture_quiescent("ROI를 변경"):
            return
        dataset = Path(self.d.cfg.paths.dataset_dir)
        if not dataset.exists():
            messagebox.showwarning("ROI 설정", "데이터셋 폴더가 없습니다.", parent=self.win)
            return
        pair = self._latest_complete_image_pair(dataset)
        if pair is None:
            messagebox.showwarning(
                "ROI 설정",
                "완성된 열화상·가시광 이미지 쌍이 없습니다.\n"
                "이미지 수집이 완료된 후 다시 시도하세요.",
                parent=self.win,
            )
            return
        thermal, visual = pair
        calibration_path = resolve_runtime_path(self.d.cfg.paths.homography_path)
        if not calibration_path.exists():
            messagebox.showwarning(
                "ROI 설정",
                "캘리브레이션 정보가 없습니다.\n캘리브레이션을 먼저 실행하세요.",
                parent=self.win,
            )
            return
        if not self._begin_tool("ROI 설정"):
            return
        self.d._add_operating_log("설정", "시작", str(visual))
        try:
            from .tk_image_dialogs import show_roi_dialog
            from .roi_api_client import sync_rois

            def save_rois_to_db(entries):
                if not self.d.cfg.backend.enabled:
                    raise RuntimeError(
                        "Backend API 연동이 비활성화되어 있습니다. "
                        "환경설정의 Backend 설정을 확인하세요."
                    )
                result, roi_id_map = sync_rois(
                    self.d.cfg.backend.url,
                    self.d.cfg.identity.camera_id,
                    self.d.cfg.camera.ip,
                    entries,
                    timeout=bounded_backend_timeout(self.d.cfg.backend.timeout_sec),
                    database_camera_id=self.d.cfg.identity.db_camera_id,
                )
                self.d.cfg.identity.db_camera_id = result.camera_id
                # 저장된 ROI ID를 config에 반영
                for entry in entries:
                    name = entry.name
                    if name in roi_id_map:
                        entry.db_roi_id = roi_id_map[name]
                threshold_result = self._sync_thresholds_to_backend(entries)
                self.d._add_operating_log(
                    "DB",
                    "성공",
                    f"camera_id={result.camera_id}, "
                    f"신규 버전 {result.created}개, 변경 없음 {result.unchanged}개 · "
                    f"threshold 생성 {threshold_result.created}개, "
                    f"갱신 {threshold_result.updated}개",
                )

            saved = show_roi_dialog(
                self.win,
                str(thermal),
                str(visual),
                save_handler=save_rois_to_db,
            )
            self.d.cfg = load_config(force_reload=True)
            result_text = "성공"
            self.d._add_operating_log(
                "설정", result_text,
                f"{len(self.d.cfg.roi.rois)}개 영역 저장됨" if saved else "저장 없이 종료",
            )
        except Exception as exc:
            self.d._add_operating_log("설정", "예외 처리", str(exc))
            messagebox.showerror("ROI 설정", str(exc), parent=self.win)
        finally:
            self._end_tool()

    def open_calibration(self):
        dataset = Path(self.d.cfg.paths.dataset_dir)
        pair = self._latest_complete_image_pair(dataset) if dataset.exists() else None
        if pair is None:
            messagebox.showwarning(
                "캘리브레이션",
                "완성된 열화상·가시광 이미지 쌍이 없습니다.\n"
                "이미지 수집이 완료된 후 다시 시도하세요.",
                parent=self.win,
            )
            return
        thermal, visual = pair
        if not self._begin_tool("캘리브레이션"):
            return
        self.d._add_operating_log("캘리브레이션", "시작", thermal.name)
        saved = False
        calibration_window_title = None
        try:
            from .calibration import CALIBRATION_WINDOW_TITLE, run_calibration
            calibration_window_title = CALIBRATION_WINDOW_TITLE
            self._tool_window_titles = (CALIBRATION_WINDOW_TITLE,)
            self._show_tool_guard()
            def save_calibration_to_db(calibration_data):
                if not self.d.cfg.backend.enabled:
                    return
                camera_id = self.d.cfg.identity.db_camera_id
                if camera_id is None:
                    raise RuntimeError("캘리브레이션을 저장할 DB camera_id가 없습니다.")
                response = requests.post(
                    f"{self.d.cfg.backend.url}/api/calibrations",
                    json={"camera_id": camera_id, **calibration_data},
                    timeout=bounded_backend_timeout(self.d.cfg.backend.timeout_sec),
                )
                response.raise_for_status()
                body = response.json()
                if body.get("status") != "created":
                    raise RuntimeError(body.get("error", "캘리브레이션 DB 저장 실패"))

            saved = bool(run_calibration(
                str(thermal),
                str(visual),
                event_pump=self._pump_tool_events,
                display_bounds=self._tool_display_bounds(),
                result_callback=save_calibration_to_db,
            ))
            if saved:
                calibration_path = resolve_runtime_path(self.d.cfg.paths.homography_path)
                self.d._add_operating_log("캘리브레이션", "완료", str(calibration_path))
            else:
                self.d._add_operating_log("캘리브레이션", "종료", "저장 없이 종료")
        except Exception as exc:
            self.d.metrics.exception_count += 1
            self.d._add_operating_log("캘리브레이션", "예외 처리", str(exc))
            messagebox.showerror("캘리브레이션", str(exc), parent=self.win)
            saved = False
        finally:
            if calibration_window_title:
                try:
                    if cv2.getWindowProperty(
                        calibration_window_title,
                        cv2.WND_PROP_VISIBLE,
                    ) >= 0:
                        cv2.destroyWindow(calibration_window_title)
                except cv2.error:
                    pass
            self._end_tool()
        if saved and self.win.winfo_exists() and messagebox.askyesno(
            "ROI 설정",
            "캘리브레이션이 완료되었습니다.\n\n"
            "가시광 이미지에서 ROI 영역을 설정하시겠습니까?\n"
            "(가시광에서 지정한 ROI는 열화상 좌표로 자동 변환됩니다.)",
            parent=self.win,
        ):
            self.win.after_idle(self.open_roi_editor)

    def _require_factory_capture_quiescent(self, action: str) -> bool:
        """Require stopped HTTP/GigE owners before remote policy mutation."""

        active = factory_mode_enabled() and (
            getattr(self.d, "monitoring", False)
            or getattr(self.d, "capture", None) is not None
            or getattr(self.d, "_stopping_capture", None) is not None
            or getattr(self.d, "_gige_reader", None) is not None
            or getattr(self.d, "_stopping_gige_reader", None) is not None
        )
        if not active:
            return True
        # Asset/ROI/threshold writes and local atomic replacement span process
        # boundaries and cannot be one transaction.  Quiescence prevents live
        # analysis from observing a partially changed remote policy.
        messagebox.showerror(
            "촬영 정지 필요",
            f"현장에서 {action} 전에 촬영을 정지하고 이전 CaptureSession과 "
            "GigE reader의 종료가 완료될 때까지 기다리세요.",
            parent=self.win,
        )
        return False

    def save(self):
        try:
            self._save_settings()
        except ConfigValidationError as exc:
            messagebox.showerror(
                "안전 검증 실패",
                f"설정이 현장 운영 조건을 만족하지 않습니다.\n\n{exc}",
                parent=self.win,
            )
        except OSError as exc:
            messagebox.showerror("저장 경로 오류", f"폴더를 만들거나 사용할 수 없습니다.\n{exc}", parent=self.win)
        except ValueError:
            messagebox.showerror("입력 오류", "숫자 설정값을 확인하세요.", parent=self.win)
        except Exception as exc:
            self.d._add_operating_log("DB", "실패", str(exc))
            messagebox.showerror(
                "카메라 정보 DB 저장 실패",
                f"카메라 연결 정보를 저장하지 못했습니다.\n\n{exc}",
                parent=self.win,
            )

    def _save_settings(self):
        """입력값 검증 → Backend 등록 → 로컬 저장 → 촬영 재시작 순서로 저장한다."""
        if not self._require_factory_capture_quiescent("설정을 저장하기"):
            return

        camera_ip = self.ip.get().strip()
        dataset_value = self.dataset_dir.get().strip()
        if not dataset_value:
            messagebox.showerror("입력 오류", "데이터 저장 폴더를 선택하세요.", parent=self.win)
            return

        dataset_path = self._absolute_dataset_path(dataset_value)
        overlay_path = str(Path(dataset_path) / "overlay")

        # Validate a complete candidate before creating folders or writing
        # anything to the backend.  Invalid threshold ordering or a mount
        # root selection must be rejected without side effects.
        candidate = self._build_candidate_config(camera_ip, dataset_path, overlay_path)
        bootstrap_backend = self._needs_backend_bootstrap(candidate)
        if bootstrap_backend and not self._confirm_backend_bootstrap():
            return

        # ``validate_config`` correctly rejects enabled=True without a
        # DB camera ID.  Keep it false through local validation and turn
        # it on only after successful registration below.
        if bootstrap_backend:
            candidate.backend.enabled = False
        validate_config(candidate, collection_mode=True)

        current_dataset_path = self._absolute_dataset_path(self.d.cfg.paths.dataset_dir)
        capture_runtime_changed = (
            camera_ip != self.d.cfg.camera.ip
            or dataset_path != current_dataset_path
        )

        registration = None
        if candidate.backend.enabled or bootstrap_backend:
            registration = self._register_backend_identity(
                candidate,
                camera_ip,
                bootstrap_backend,
            )

        # In development this still restarts capture when its source path
        # changes.  Factory save is accepted only after capture has become
        # quiescent, so the next operator start necessarily uses the fully
        # persisted candidate.
        os.makedirs(dataset_path, exist_ok=True)
        os.makedirs(overlay_path, exist_ok=True)
        save_collection_config(candidate)
        self.d.cfg = candidate
        if bootstrap_backend:
            # The factory start gate intentionally marked monitoring as
            # paused.  A successful, explicitly approved registration is
            # the only path that clears that commissioning pause.
            self.d.capture_paused_by_user = False
            self.d._commissioning_block_announced = False
        self._log_saved_settings(dataset_path, registration)

        if capture_runtime_changed and self.d.capture:
            self._restart_capture_with_saved_settings()

        self.d.apply_saved_settings_immediately()
        self.close()

    @staticmethod
    def _absolute_dataset_path(value: str) -> str:
        """저장 폴더 입력값을 프로젝트 기준 절대 경로 문자열로 바꾼다."""
        path = Path(os.path.expandvars(os.path.expanduser(value)))
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return str(path.resolve(strict=False))

    def _build_candidate_config(self, camera_ip: str, dataset_path: str, overlay_path: str):
        """현재 설정의 복사본에 입력값을 반영한다. 숫자가 아니면 ValueError가 난다."""
        candidate = deepcopy(self.d.cfg)
        candidate.camera.ip = camera_ip
        candidate.paths.dataset_dir = dataset_path
        candidate.paths.overlay_dir = overlay_path
        candidate.roi.baseline_temp = float(self.baseline.get())
        candidate.roi.warning_delta = float(self.warning.get())
        candidate.roi.critical_delta = float(self.critical.get())
        return candidate

    @staticmethod
    def _needs_backend_bootstrap(candidate) -> bool:
        # A generated factory config deliberately starts with Backend
        # persistence disabled and no DB identity.  Commissioning is an
        # explicit operator decision in this dialog: first validate the
        # locally safe candidate with persistence disabled, then register
        # the hierarchy, and only persist enabled=True after the API
        # returns an authoritative camera ID.
        return bool(
            factory_mode_enabled()
            and not candidate.backend.enabled
            and candidate.identity.db_camera_id is None
        )

    def _confirm_backend_bootstrap(self) -> bool:
        return messagebox.askyesno(
            "현장 Backend 등록",
            "이 설비는 아직 Backend에 등록되지 않았습니다.\n\n"
            "계속하면 factory·line·robot·camera 정보를 Backend에 등록하고 "
            "측정값 DB 저장을 활성화합니다. 승인된 현장 정보와 연결 상태를 "
            "확인한 뒤 계속하시겠습니까?",
            parent=self.win,
        )

    def _register_backend_identity(self, candidate, camera_ip: str, bootstrap_backend: bool):
        """factory → line → robot → camera를 Backend에 등록하고 DB ID를 반영한다."""
        from .asset_api_client import register_asset_hierarchy

        identity = candidate.identity
        # DB 스키마의 factory → line → robot → camera 외래키 연결은
        # 측정·알림 저장에 필요하다. 사용자가 입력하거나 화면에서 보는
        # 항목은 제거하고, 기존 값 또는 내부 기본값으로만 유지한다.
        factory_name = identity.factory_name.strip() or "ThermoGuard"
        line_name = identity.line_name.strip() or "기본 라인"
        robot_name = identity.robot_name.strip() or identity.robot_id
        registration = register_asset_hierarchy(
            base_url=candidate.backend.url,
            timeout=bounded_backend_timeout(candidate.backend.timeout_sec),
            factory_name=factory_name,
            line_name=line_name,
            robot_code=identity.robot_id,
            robot_name=robot_name,
            camera_code=identity.camera_id,
            camera_ip=camera_ip,
            capture_mode=candidate.tools.mode,
            normal_interval_sec=candidate.camera.capture_interval_sec,
            warning_interval_sec=candidate.camera.warning_interval_sec,
            factory_id=identity.factory_id,
            line_id=identity.line_id,
            robot_id=identity.db_robot_id,
            camera_id=identity.db_camera_id,
        )

        identity.factory_id = registration.factory_id
        identity.line_id = registration.line_id
        identity.db_robot_id = registration.robot_id
        identity.db_camera_id = registration.camera_id
        if bootstrap_backend:
            candidate.backend.enabled = True
        # Prove the now-complete persisted form satisfies strict
        # startup validation before any local state changes.
        validate_config(candidate, collection_mode=True)

        # This is intentionally before save_config/self.d.cfg/capture
        # restart.  If threshold sync fails, the running capture stays
        # on its prior coherent configuration rather than splitting
        # camera, ROI and DB identities across two settings versions.
        self._sync_thresholds_to_backend(cfg=candidate)
        return registration

    def _log_saved_settings(self, dataset_path: str, registration) -> None:
        if registration is not None:
            self.d._add_operating_log(
                "DB",
                "저장 완료",
                f"카메라 연결 정보 저장 (camera_id={registration.camera_id})",
            )
        else:
            self.d._add_operating_log(
                "DB",
                "보류",
                "Backend 연동이 비활성화되어 로컬 설정만 저장함",
            )
        self.d._add_operating_log("설정", "성공", dataset_path)
        self.d._add_operating_log(
            "설정",
            "성공",
            (
                f"정상 {self.d.cfg.roi.baseline_temp:.1f}°C · "
                f"경고 +{self.d.cfg.roi.warning_delta:.1f}°C · "
                f"위험 +{self.d.cfg.roi.critical_delta:.1f}°C"
            ),
        )

    def _restart_capture_with_saved_settings(self) -> None:
        """카메라 주소나 저장 폴더가 바뀌면 기존 촬영을 멈추고 새 설정으로 다시 시작한다."""
        old_capture = self.d.capture
        self.d.monitoring = False
        self.d.capture = None
        self.d._stop_gige_probe()
        old_capture.request_stop()
        self.d._stopping_capture = old_capture
        self.d.capture_paused_by_user = False
        self.d._wait_for_capture_stop(old_capture, restart=True)

    def _sync_thresholds_to_backend(self, roi_entries=None, *, cfg=None):
        """Synchronize one validated config before making it live locally.

        ``cfg`` allows Settings save to prove backend threshold persistence
        before it writes ``config.json`` or replaces ``self.d.cfg``.  ROI
        editing keeps the default current dashboard config.
        """

        target_cfg = self.d.cfg if cfg is None else cfg
        if not target_cfg.backend.enabled or not target_cfg.identity.db_camera_id:
            raise RuntimeError(
                "Backend 또는 카메라 DB ID가 없어 threshold를 저장할 수 없습니다."
            )

        from .threshold_api_client import sync_threshold_profiles

        entries = target_cfg.roi.rois if roi_entries is None else roi_entries
        roi_ids = [
            (
                entry.get("db_roi_id")
                if isinstance(entry, dict)
                else getattr(entry, "db_roi_id", None)
            )
            for entry in entries
        ]
        roi_ids = [roi_id for roi_id in roi_ids if roi_id is not None]
        if not roi_ids:
            self.d._add_operating_log(
                "DB",
                "시작",
                "저장된 DB ROI ID가 없어 camera-wide threshold를 동기화합니다.",
            )

        result = sync_threshold_profiles(
            base_url=target_cfg.backend.url,
            timeout=bounded_backend_timeout(target_cfg.backend.timeout_sec),
            camera_id=target_cfg.identity.db_camera_id,
            roi_ids=roi_ids,
            baseline_temp=target_cfg.roi.baseline_temp,
            warning_delta=target_cfg.roi.warning_delta,
            critical_delta=target_cfg.roi.critical_delta,
            min_hotspot_size=target_cfg.hotspot.min_size,
            min_hotspot_size_max=target_cfg.hotspot.min_size_max,
            alarm_cooldown_sec=target_cfg.monitoring.alarm_cooldown_sec,
        )
        _file_log.info(
            "backend ROI threshold sync success: camera_id=%s roi_ids=%s "
            "created=%s updated=%s",
            result.camera_id,
            result.roi_ids,
            result.created,
            result.updated,
        )
        self.d._add_operating_log(
            "DB",
            "저장 완료",
            f"ROI {len(result.roi_ids)}개 · 생성 {result.created}개 · "
            f"갱신 {result.updated}개",
        )
        return result
