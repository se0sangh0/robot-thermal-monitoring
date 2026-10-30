"""현장 관리자용 상품형 열화상 모니터링 대시보드."""

from __future__ import annotations

import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

import cv2
import tkinter as tk
from PIL import Image, ImageTk
from tkinter import messagebox, ttk

from ..analysis.roi import RoiResult
from ..analysis.threshold import MonitorState, Status
from ..capture.capture import CaptureSession
from ..config import factory_mode_enabled, load_config
from ..data import pairs
from ..data.metadata import run_metadata
from ..data.pairs import latest_analysis_pair
from ..logger import get_logger
from ..runtime_lock import (
    DashboardAlreadyRunningError,
    DashboardInstanceLock,
    DashboardLockConfigurationError,
    dashboard_runtime_scope,
    default_lock_path,
    development_lock_path,
)
from .critical_alert_popup import show_critical_popup
from .dashboard_analysis import analyze_capture_pair, visual_required_for_quality
from .dashboard_api_client import (
    acknowledge_alert,
    fetch_alerts,
    fetch_temperature_trend,
    merge_temperature_points,
    post_operation_log,
    probe_camera,
)
from .dashboard_charts import (
    clear_trend_tooltip,
    draw_status_gauge,
    draw_temperature_trend,
    show_trend_tooltip,
)
from .dashboard_events import (
    PENDING_ACTION,
    alert_table_row,
    events_within_hours,
    filter_events_by_action,
    find_event,
    is_event_busy,
    link_backend_alert,
    make_local_event,
    mark_event_acknowledged,
    merge_backend_alerts,
    pending_events,
    period_label_for_hours,
)
from .dashboard_metrics import (
    RuntimeMetrics,
    classify_api_error_message,
    connection_stability_text,
    operating_log_summary_text,
)
from .dashboard_theme import COLORS, configure_dashboard_style
from .settings_dialog import SettingsDialog
from .telegram_dispatcher import TelegramDispatcher

_file_log = get_logger("tools.dashboard")

# Legacy PySpin support is deliberately lazy and is not imported by the
# supported HTTP REST + ExifTool dashboard path.  Keeping the symbol allows a
# separately qualified legacy caller to opt in without making PySpin a factory
# startup dependency.
GigeTemperatureReader = None

try:
    RESAMPLE_LANCZOS = Image.Resampling.LANCZOS
except AttributeError:  # Pillow < 9.1 compatibility on older Ubuntu systems
    RESAMPLE_LANCZOS = Image.LANCZOS



class ProductDashboard:
    REFRESH_SECONDS = 30
    REFRESH_FAST_SECONDS = 5    # Warning/Critical 상태일 때 분석 간격
    TREND_HISTORY_DAYS = 7
    TREND_API_LIMIT = 150000
    TREND_DRAW_POINTS = 1000
    GIGE_READY_TIMEOUT_SEC = 10.0
    HISTORY_PERIODS = {
        "1시간": 1,
        "1일": 24,
        "3일": 72,
        "7일": 168,
    }

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("로봇 열화상 모니터링")
        self.root.geometry("1440x900")
        self.root.minsize(1180, 760)
        self.root.configure(bg=COLORS["bg"])

        # This installation is used for supervised data collection.  Preserve
        # the historical permissive loader so the current site config can open
        # the GUI even when it does not satisfy factory commissioning policy.
        self.cfg = load_config(force_reload=True)
        self.lifecycle = "running"  # running -> closing -> closed
        self.monitoring = False
        self.capture_paused_by_user = False
        self._commissioning_block_announced = False
        self.capture: Optional[CaptureSession] = None
        self._stopping_capture: Optional[CaptureSession] = None
        self._restart_after_capture_stop = False
        self.timer_id: Optional[str] = None
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._ui_dispatch_timer: Optional[str] = None
        self.processed: set[str] = set()
        self.state = MonitorState(
            alarm_cooldown=float(self.cfg.monitoring.alarm_cooldown_sec)
        )
        self.metrics = RuntimeMetrics()
        self.latest_result: Optional[RoiResult] = None
        self.latest_status = Status.NORMAL          # 표시용(raw) 이전 상태
        self.latest_alarm_status = Status.NORMAL    # 팝업용(클러스터 판정) 이전 상태
        self.critical_popup: Optional[tk.Toplevel] = None
        self.last_update: Optional[datetime] = None
        self.visual_photo = None
        self.thermal_photo = None
        self._visual_source = None
        self._thermal_source = None
        self._image_render_ids = {"visual": None, "thermal": None}
        self.events: list[dict] = []
        self.alert_window: Optional[tk.Toplevel] = None
        self.alert_tree: Optional[ttk.Treeview] = None
        self.alert_filter_var: Optional[tk.StringVar] = None
        self.alert_period_var: Optional[tk.StringVar] = None
        self.alert_history_hours = 168
        self.alert_range_label: Optional[ttk.Label] = None
        self.operating_logs: list[tuple[str, str, str, str]] = []
        self.operating_log_window: Optional[tk.Toplevel] = None
        self.operating_log_summary_label: Optional[ttk.Label] = None
        self.operating_log_tree: Optional[ttk.Treeview] = None
        self._operating_log_opening = False
        self.settings_dialog: Optional[SettingsDialog] = None
        self.temperature_history: list[tuple[datetime, float]] = []
        self.trend_period_var = tk.StringVar(value="7일")
        self.trend_history_hours = 168
        self._last_history_capture: Optional[datetime] = None
        self._last_alert_capture: Optional[datetime] = None
        self.telegram = TelegramDispatcher(self)
        self._trend_hover_points: list[tuple[float, float, datetime, float]] = []
        # 최근 화면 품질을 기준으로 정상률을 계산한다. 누적 전체 기준보다
        # 현재 발생한 영상 이상이 즉시 수치에 반영된다.
        self._image_quality_window: list[bool] = []
        self._connection_ok: Optional[bool] = None
        self._connection_check_running = False
        self._resume_after_connection_check = False
        self._connection_retry_timer: Optional[str] = None
        self._connection_retry_attempt = 0
        self._last_quality_capture_id: Optional[str] = None
        self._latest_pair_quality_ok = False
        self._latest_pair_fresh = False
        self._last_successful_capture_at: Optional[datetime] = None
        self._capture_started_at: Optional[datetime] = None
        self._capture_stale_announced = False

        # GigE 5초 프로브
        self._gige_reader: Optional[GigeTemperatureReader] = None
        # A reader that timed out during shutdown retains its SDK ownership
        # until its own worker has left GetNextImage and completed cleanup.
        self._stopping_gige_reader: Optional[GigeTemperatureReader] = None
        self._gige_probe_timer: Optional[str] = None
        self._gige_stop_wait_timer: Optional[str] = None
        self._gige_ready_timer: Optional[str] = None
        self._gige_ready_deadline: Optional[float] = None
        self._gige_failure_announced = False

        self._analysis_executor = ThreadPoolExecutor(max_workers=1)
        # Slow storage scans and backend calls must never queue ahead of live
        # image analysis and critical alarm evaluation.
        self._maintenance_executor = ThreadPoolExecutor(max_workers=1)
        self._analysis_running = False
        self._analysis_pending = False
        self._analysis_generation = 0
        self._manual_capture_running = False

        self._last_integrity_check = 0.0
        self._last_metadata_update = 0.0
        self._last_cleanup_check = 0.0
        self._last_backend_sync = 0.0

        configure_dashboard_style()
        self._build_ui()
        self._ui_dispatch_timer = self.root.after(50, self._drain_ui_queue)
        self._set_system_state("확인 중", COLORS["orange"])
        self._check_connection_async()
        self._schedule_refresh(1000)

    # ── Tk thread handoff ─────────────────────────────────────

    def _post_to_ui(self, callback: Callable[[], None]) -> bool:
        """Queue worker results for execution only by the Tk main thread.

        Calling ``root.after`` directly from worker threads races Tk teardown.
        A queue lets shutdown discard pending callbacks without a worker ever
        touching the destroyed interpreter.
        """
        if getattr(self, "lifecycle", None) != "running":
            return False
        ui_queue = getattr(self, "_ui_queue", None)
        if ui_queue is None:
            return False
        ui_queue.put(callback)
        return True

    def _drain_ui_queue(self) -> None:
        self._ui_dispatch_timer = None
        if self.lifecycle != "running":
            return
        for _ in range(100):
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception:
                _file_log.exception("dashboard UI callback failed")
        if self.lifecycle == "running":
            try:
                self._ui_dispatch_timer = self.root.after(50, self._drain_ui_queue)
            except tk.TclError:
                self.lifecycle = "closed"

    def _discard_ui_callbacks(self) -> None:
        while True:
            try:
                self._ui_queue.get_nowait()
            except queue.Empty:
                return

    def _build_ui(self):
        self._build_header()
        body = tk.Frame(self.root, bg=COLORS["bg"])
        body.pack(fill="both", expand=True, padx=10, pady=10)
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=3, minsize=150)
        body.grid_rowconfigure(3, weight=7, minsize=190)
        self.dashboard_body = body

        self._build_toolbar(body)

        images = tk.Frame(body, bg=COLORS["bg"])
        images.grid(row=1, column=0, sticky="nsew", pady=(8, 6))
        images.grid_columnconfigure(0, weight=1, uniform="image_columns")
        images.grid_columnconfigure(1, weight=1, uniform="image_columns")
        images.grid_rowconfigure(0, weight=1)
        self._build_images(images)

        carousel = tk.Frame(body, bg=COLORS["bg"])
        carousel.grid(row=3, column=0, sticky="nsew")
        carousel.grid_columnconfigure(0, weight=1)
        carousel.grid_rowconfigure(0, weight=1)
        self.carousel_container = carousel
        self.carousel_pages = []
        page = tk.Frame(carousel, bg=COLORS["bg"])
        page.grid(row=0, column=0, sticky="nsew")
        self.carousel_pages.append(page)
        self._build_trend_panel(page)
        self._build_carousel_navigation(body)
        self.carousel_expanded = False
        self._set_carousel_expanded(False)
        self._update_carousel_navigation()

    def _build_header(self):
        header = tk.Frame(self.root, bg=COLORS["navy"], height=82,
                          highlightbackground=COLORS["line"], highlightthickness=1)
        header.pack(fill="x")
        header.pack_propagate(False)
        left = tk.Frame(header, bg=COLORS["navy"])
        left.pack(side="left", padx=24, pady=11)
        tk.Label(left, text="로봇 열화상 모니터링", bg=COLORS["navy"], fg="white",
                 font=("맑은 고딕", 20, "bold")).pack(anchor="w")

        right = tk.Frame(header, bg=COLORS["navy"])
        right.pack(side="right", padx=22, pady=16)
        self.header_state = tk.Label(right, text="● 확인 중", bg=COLORS["navy"], fg="#ffd166",
                                     font=("맑은 고딕", 11, "bold"))
        self.header_state.pack(anchor="e")
        self.header_time = tk.Label(right, text="마지막 갱신 —", bg=COLORS["navy"], fg="#c7d6e5",
                                    font=("맑은 고딕", 10))
        self.header_time.pack(side="left", padx=(0, 14), pady=(5, 0))
        self.header_refresh_interval = tk.Label(
            right, text=f"{self.REFRESH_SECONDS}초마다 자동 갱신",
            bg=COLORS["navy"], fg="#c7d6e5", font=("맑은 고딕", 10),
        )
        self.header_refresh_interval.pack(side="left", pady=(5, 0))
        self.header_stability = tk.Label(right, text="API 연결 안정성 —", bg=COLORS["navy"],
                                         fg=COLORS["muted"], font=("맑은 고딕", 10, "bold"))
        self.header_stability.pack(side="left", padx=(14, 0), pady=(5, 0))

    def _build_toolbar(self, parent):
        toolbar = tk.Frame(parent, bg=COLORS["panel"],
                           highlightbackground=COLORS["line"], highlightthickness=1)
        toolbar.grid(row=0, column=0, sticky="ew")
        tk.Label(toolbar, text="모니터링 제어", bg=COLORS["panel"], fg=COLORS["text"],
                 font=("맑은 고딕", 11, "bold")).pack(side="left", padx=14)
        controls = tk.Frame(toolbar, bg=COLORS["panel"])
        controls.pack(side="right", padx=8, pady=7)
        self.capture_toggle_button = ttk.Button(controls, text="▶  촬영 시작", style="Action.TButton",
                                                command=self.toggle_capture)
        self.capture_toggle_button.pack(side="left", padx=3)
        self.refresh_button = ttk.Button(controls, text="↻  새로고침", style="Action.TButton",
                                         command=self.capture_and_refresh)
        self.refresh_button.pack(side="left", padx=3)
        self.operating_log_button = ttk.Button(
            controls, text="▤  운영 로그", style="Action.TButton",
            command=self.open_operating_log,
        )
        self.operating_log_button.pack(side="left", padx=3)
        self.settings_button = ttk.Button(
            controls, text="⚙  환경설정", style="Action.TButton",
            command=self.open_settings,
        )
        self.settings_button.pack(side="left", padx=3)

    def _build_carousel_navigation(self, parent):
        navigation = tk.Frame(parent, bg=COLORS["bg"])
        navigation.grid(row=2, column=0, sticky="ew", pady=(2, 6))
        self.alert_history_button = tk.Button(
            navigation,
            text="미확인 알림  0건",
            command=self.open_alert_history,
            bg=COLORS["panel"], fg=COLORS["muted"],
            activebackground=COLORS["blue"], activeforeground="white",
            relief="flat", bd=0, padx=22, pady=9,
            font=("맑은 고딕", 10, "bold"), cursor="hand2",
        )
        self.alert_history_button.pack(side="left", padx=(0, 5))
        self.trend_toggle_button = tk.Button(
            navigation,
            text="온도 추이",
            command=self._toggle_temperature_trend,
            bg=COLORS["panel"], fg=COLORS["muted"],
            activebackground=COLORS["blue"], activeforeground="white",
            relief="flat", bd=0, padx=22, pady=9,
            font=("맑은 고딕", 10, "bold"), cursor="hand2",
        )
        self.trend_toggle_button.pack(side="left", padx=(0, 5))

    def _toggle_temperature_trend(self):
        self._set_carousel_expanded(not self.carousel_expanded)
        self._update_carousel_navigation()
        if self.carousel_expanded:
            if self.cfg.backend.enabled:
                self._maintenance_executor.submit(self._sync_temperature_history)
            self.root.after_idle(self._draw_temperature_trend)

    def _on_trend_period_changed(self, _event=None):
        label = self.trend_period_var.get()
        self.trend_history_hours = self.HISTORY_PERIODS.get(label, 168)
        self.trend_title_label.configure(text="최근 전체온도추이")
        self._draw_temperature_trend()
        if self.cfg.backend.enabled:
            self._maintenance_executor.submit(self._sync_temperature_history)

    def _set_carousel_expanded(self, expanded):
        self.carousel_expanded = expanded
        if expanded:
            self.carousel_container.grid()
            self.dashboard_body.grid_rowconfigure(1, weight=3, minsize=150)
            self.dashboard_body.grid_rowconfigure(3, weight=7, minsize=190)
        else:
            self.carousel_container.grid_remove()
            self.dashboard_body.grid_rowconfigure(1, weight=1, minsize=420)
            self.dashboard_body.grid_rowconfigure(3, weight=0, minsize=0)
        self.root.after_idle(self._redraw_dashboard_content)

    def _update_carousel_navigation(self):
        self.trend_toggle_button.configure(
            bg=COLORS["blue"] if self.carousel_expanded else COLORS["panel"],
            fg="white" if self.carousel_expanded else COLORS["muted"],
            relief="sunken" if self.carousel_expanded else "flat",
        )

    def _redraw_dashboard_content(self):
        self._schedule_dashboard_image_render("visual")
        self._schedule_dashboard_image_render("thermal")
        if not self.carousel_expanded:
            return
        self.root.after_idle(self._draw_status_gauge)
        self.root.after_idle(self._draw_temperature_trend)

    def _image_panel(self, parent, title):
        frame = tk.Frame(parent, bg=COLORS["card"], highlightbackground=COLORS["line"], highlightthickness=1)
        head = tk.Frame(frame, bg=COLORS["card"])
        head.pack(fill="x", padx=12, pady=8)
        tk.Label(head, text=title, bg=COLORS["card"], fg=COLORS["text"],
                 font=("맑은 고딕", 12, "bold")).pack(side="left")
        stamp = tk.Label(head, text="촬영 시각 —", bg=COLORS["card"], fg=COLORS["muted"], font=("맑은 고딕", 9))
        stamp.pack(side="right")
        image = tk.Canvas(
            frame,
            bg=COLORS["dark"],
            highlightthickness=0,
            width=1,
            height=1,
        )
        image.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        return frame, image, stamp

    def _build_images(self, parent):
        left, self.visual_label, self.visual_stamp = self._image_panel(parent, "가시광 이미지")
        right, self.thermal_label, self.thermal_stamp = self._image_panel(parent, "열화상 이미지")
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6), pady=(0, 5))
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0), pady=(0, 5))
        self.visual_label.bind(
            "<Configure>",
            lambda _event: self._schedule_dashboard_image_render("visual"),
        )
        self.thermal_label.bind(
            "<Configure>",
            lambda _event: self._schedule_dashboard_image_render("thermal"),
        )
        self.root.after_idle(lambda: self._schedule_dashboard_image_render("visual"))
        self.root.after_idle(lambda: self._schedule_dashboard_image_render("thermal"))

    def _build_trend_panel(self, parent):
        panel = tk.Frame(parent, bg=COLORS["card"], highlightbackground=COLORS["line"], highlightthickness=1)
        panel.pack(fill="both", expand=True)
        head = tk.Frame(panel, bg=COLORS["card"])
        head.pack(fill="x", padx=14, pady=(10, 4))
        self.trend_title_label = tk.Label(
            head,
            text="최근 전체온도추이",
            bg=COLORS["card"],
            fg=COLORS["text"],
            font=("맑은 고딕", 12, "bold"),
        )
        self.trend_title_label.pack(side="left")
        trend_period_box = ttk.Combobox(
            head,
            textvariable=self.trend_period_var,
            values=tuple(self.HISTORY_PERIODS),
            state="readonly",
            width=8,
        )
        trend_period_box.pack(side="left", padx=(14, 0))
        trend_period_box.bind("<<ComboboxSelected>>", self._on_trend_period_changed)
        self.trend_status_label = tk.Label(head, text="현재 상태: 확인 중", bg=COLORS["card"],
                                           fg=COLORS["orange"], font=("맑은 고딕", 10, "bold"))
        self.trend_status_label.pack(side="right")
        values = tk.Frame(panel, bg=COLORS["card"])
        values.pack(fill="x", padx=14)
        self.trend_max_label = tk.Label(values, text="최대 온도 -- °C", bg=COLORS["card"],
                                        fg=COLORS["text"], font=("맑은 고딕", 16, "bold"))
        self.trend_max_label.pack(side="left")
        self.trend_delta_label = tk.Label(values, text="기준 대비 -- °C", bg=COLORS["card"],
                                          fg=COLORS["muted"], font=("맑은 고딕", 10))
        self.trend_delta_label.pack(side="left", padx=16)
        self.trend_roi_label = tk.Label(values, text="최대 온도 ROI —", bg=COLORS["card"],
                                        fg=COLORS["muted"], font=("맑은 고딕", 10))
        self.trend_roi_label.pack(side="right")
        charts = tk.Frame(panel, bg=COLORS["card"])
        charts.pack(fill="both", expand=True, padx=12, pady=(8, 12))
        self.status_gauge_canvas = tk.Canvas(
            charts,
            bg=COLORS["dark"],
            highlightthickness=0,
            width=300,
            height=230,
        )
        self.status_gauge_canvas.pack(side="left", fill="y", padx=(0, 8))
        self.status_gauge_canvas.bind(
            "<Configure>",
            lambda _event: self._draw_status_gauge(),
        )
        self.trend_canvas = tk.Canvas(charts, bg=COLORS["dark"], highlightthickness=0, height=230)
        self.trend_canvas.pack(side="left", fill="both", expand=True)
        self.trend_canvas.bind("<Configure>", lambda _e: self._draw_temperature_trend())
        self.trend_canvas.bind("<Motion>", self._show_trend_hover)
        self.trend_canvas.bind("<Leave>", lambda _e: self._clear_trend_hover())

    def _render_alert_cards(self):
        """Update the alert button and the optional seven-day history popup."""
        recent = events_within_hours(self.events, self.alert_history_hours)
        pending = pending_events(recent)
        if hasattr(self, "alert_history_button"):
            self.alert_history_button.configure(text=f"미확인 알림  {len(pending)}건")

        tree = self.alert_tree
        if tree is None:
            return

        for item in tree.get_children():
            tree.delete(item)
        if self.alert_filter_var is not None:
            selected_filter = self.alert_filter_var.get()
        else:
            selected_filter = "미확인"

        for event in filter_events_by_action(recent, selected_filter):
            values, tag = alert_table_row(event)
            tree.insert(
                "",
                "end",
                iid=str(event["id"]),
                values=values,
                tags=(tag,),
            )

    def open_alert_history(self):
        """Open a non-modal popup with a selectable one-hour to seven-day range."""
        if self._focus_existing_alert_window():
            return

        win = tk.Toplevel(self.root, name="alert_history")
        win.title("알림 이력")
        win.geometry("900x560")
        win.minsize(760, 420)
        win.transient(self.root)
        self.alert_window = win
        self.alert_history_button.configure(
            bg=COLORS["blue"], fg="white", relief="sunken",
        )
        win.protocol("WM_DELETE_WINDOW", lambda: self._close_alert_history(win))

        current_period = period_label_for_hours(
            self.HISTORY_PERIODS,
            self.alert_history_hours,
        )
        self._build_alert_toolbar(win, current_period)
        self.alert_tree = self._build_alert_table(win)
        self._build_alert_footer(win, current_period)

        self._render_alert_cards()
        self._refresh_alert_history()

    def _focus_existing_alert_window(self) -> bool:
        """이미 열린 알림 이력 창이 있으면 앞으로 가져오고 True를 반환한다."""
        if not self.alert_window:
            return False
        try:
            if self.alert_window.winfo_exists():
                self.alert_window.deiconify()
                self.alert_window.lift()
                self.alert_window.focus_force()
                self._refresh_alert_history()
                return True
        except tk.TclError:
            pass
        self.alert_window = None
        self.alert_tree = None
        return False

    def _close_alert_history(self, win: tk.Toplevel) -> None:
        self.alert_window = None
        self.alert_tree = None
        self.alert_filter_var = None
        self.alert_period_var = None
        self.alert_range_label = None
        self.alert_history_button.configure(
            bg=COLORS["panel"], fg=COLORS["muted"], relief="flat",
        )
        win.destroy()

    def _build_alert_toolbar(self, win: tk.Toplevel, current_period: str) -> None:
        """제목, 기간·상태 선택 상자와 새로고침 버튼을 만든다."""
        toolbar = ttk.Frame(win, padding=(12, 12, 12, 6))
        toolbar.pack(fill="x")
        ttk.Label(
            toolbar,
            text="알림 이력",
            font=("맑은 고딕", 14, "bold"),
        ).pack(side="left")
        ttk.Label(toolbar, text="기간").pack(side="left", padx=(24, 6))
        self.alert_period_var = tk.StringVar(value=current_period)
        period_box = ttk.Combobox(
            toolbar,
            textvariable=self.alert_period_var,
            values=tuple(self.HISTORY_PERIODS),
            state="readonly",
            width=8,
        )
        period_box.pack(side="left")
        period_box.bind("<<ComboboxSelected>>", self._on_alert_period_changed)
        ttk.Label(toolbar, text="상태").pack(side="left", padx=(24, 6))
        self.alert_filter_var = tk.StringVar(value="미확인")
        filter_box = ttk.Combobox(
            toolbar,
            textvariable=self.alert_filter_var,
            values=("미확인", "확인 완료", "전체"),
            state="readonly",
            width=12,
        )
        filter_box.pack(side="left")
        filter_box.bind("<<ComboboxSelected>>", lambda _event: self._render_alert_cards())
        ttk.Button(
            toolbar,
            text="새로고침",
            command=self._refresh_alert_history,
        ).pack(side="right")

    @staticmethod
    def _build_alert_table(win: tk.Toplevel) -> ttk.Treeview:
        table_frame = ttk.Frame(win, padding=(12, 6))
        table_frame.pack(fill="both", expand=True)
        columns = ("time", "roi", "temp", "severity", "action")
        tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        for key, label, width in (
            ("time", "발생 시각", 180),
            ("roi", "ROI", 150),
            ("temp", "최대 온도", 110),
            ("severity", "상태", 90),
            ("action", "확인 상태", 120),
        ):
            tree.heading(key, text=label)
            tree.column(key, width=width, anchor="center")
        tree.tag_configure("critical", foreground=COLORS["red"])
        tree.tag_configure("warning", foreground=COLORS["orange"])
        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        return tree

    def _build_alert_footer(self, win: tk.Toplevel, current_period: str) -> None:
        footer = ttk.Frame(win, padding=(12, 6, 12, 12))
        footer.pack(fill="x")
        self.alert_range_label = ttk.Label(
            footer,
            text=f"조회 범위: 현재 시각 기준 최근 {current_period}",
            foreground=COLORS["muted"],
        )
        self.alert_range_label.pack(side="left")
        ttk.Button(
            footer,
            text="선택 알림 확인 처리",
            style="Action.TButton",
            command=self._acknowledge_selected_alert,
        ).pack(side="right")

    def _on_alert_period_changed(self, _event=None):
        if self.alert_period_var is None:
            return
        label = self.alert_period_var.get()
        self.alert_history_hours = self.HISTORY_PERIODS.get(label, 168)
        if self.alert_range_label is not None:
            self.alert_range_label.configure(
                text=f"조회 범위: 현재 시각 기준 최근 {label}"
            )
        self._render_alert_cards()
        self._refresh_alert_history()

    def _refresh_alert_history(self):
        if self.cfg.backend.enabled:
            self._maintenance_executor.submit(self._sync_events_from_backend)
        else:
            self._render_alert_cards()

    def _acknowledge_selected_alert(self):
        tree = self.alert_tree
        if tree is None or not tree.selection():
            messagebox.showinfo(
                "알림 확인",
                "확인 처리할 알림을 선택하세요.",
                parent=self.alert_window or self.root,
            )
            return
        self._acknowledge_event(tree.selection()[0])

    def _acknowledge_event(self, event_id: str):
        event = find_event(self.events, event_id)
        if event is None:
            return
        if is_event_busy(event):
            return
        if event.get("backend_id") and self.cfg.backend.enabled:
            event["ack_pending"] = True
            self._add_operating_log(
                "알림",
                "처리 중",
                f"{event['asset']} · {event['temp']:.1f}°C",
            )
            self._render_alert_cards()
            self._acknowledge_event_backend(event)
            return
        mark_event_acknowledged(event)
        self._add_operating_log("알림", "성공", f"{event['asset']} · {event['temp']:.1f}°C")
        self._render_alert_cards()

    def _draw_temperature_trend(self):
        cutoff = datetime.now() - timedelta(hours=self.trend_history_hours)
        selected_history = [
            point for point in self.temperature_history
            if point[0] >= cutoff
        ]
        baseline = self.cfg.roi.baseline_temp
        self._trend_hover_points = draw_temperature_trend(
            self.trend_canvas,
            selected_history,
            baseline=baseline,
            warning_temp=baseline + self.cfg.roi.warning_delta,
            critical_temp=baseline + self.cfg.roi.critical_delta,
            max_points=self.TREND_DRAW_POINTS,
        )

    def _draw_status_gauge(self):
        """Draw the latest NORMAL/WARNING/CRITICAL state as a semicircle gauge."""
        latest_temp = None
        if self.temperature_history:
            latest_temp = self.temperature_history[-1][1]
        draw_status_gauge(self.status_gauge_canvas, self.latest_status, latest_temp)

    def _show_trend_hover(self, event):
        show_trend_tooltip(
            self.trend_canvas,
            self._trend_hover_points,
            event.x,
            event.y,
        )

    def _clear_trend_hover(self):
        if hasattr(self, "trend_canvas"):
            clear_trend_tooltip(self.trend_canvas)

    def _set_system_state(self, text, color):
        self.header_state.configure(text=f"● {text}", fg=color)

    def _check_connection_async(self, resume_on_success=False):
        capture = getattr(self, "capture", None)
        if capture is not None and capture.running:
            # CaptureSession owns every camera request while active.  A second
            # dashboard GET here amplifies a camera-busy failure into a storm.
            return
        self._resume_after_connection_check |= bool(resume_on_success)
        if self._connection_check_running or self.lifecycle != "running":
            return
        self._connection_check_running = True
        self.metrics.connection_attempts += 1

        def work():
            result = probe_camera(self.cfg.camera.ip)
            # HTTP 오류 응답은 예외가 아니므로 요청 자체가 실패한 경우만 센다.
            if result["error_kind"] in ("timeout", "connection", "other"):
                self.metrics.exception_count += 1
            if result["ok"]:
                self.metrics.connection_successes += 1
            self._post_to_ui(lambda: self._connection_result(result))

        threading.Thread(target=work, daemon=True).start()

    def _schedule_connection_retry(self) -> None:
        """Retry an unavailable camera with bounded backoff unless user-paused."""
        if (
            self.lifecycle != "running"
            or self.capture_paused_by_user
            or self._connection_retry_timer is not None
        ):
            return
        self._connection_retry_attempt = min(self._connection_retry_attempt + 1, 6)
        delay_ms = min(60_000, 1_000 * (2 ** self._connection_retry_attempt))
        self._connection_retry_timer = self.root.after(
            delay_ms,
            self._run_connection_retry,
        )

    def _run_connection_retry(self) -> None:
        self._connection_retry_timer = None
        if self.lifecycle == "running" and not self.capture_paused_by_user:
            self._check_connection_async()

    def _cancel_connection_retry(self) -> None:
        if self._connection_retry_timer:
            try:
                self.root.after_cancel(self._connection_retry_timer)
            except tk.TclError:
                pass
            self._connection_retry_timer = None

    def _connection_result(self, result):
        self._connection_check_running = False
        resume_on_success = self._resume_after_connection_check
        self._resume_after_connection_check = False
        ok = bool(result["ok"])
        self._connection_ok = ok
        self._record_api_result(
            ok,
            status_code=result.get("status_code"),
            error_kind=result.get("error_kind"),
        )
        if ok:
            self._cancel_connection_retry()
            self._connection_retry_attempt = 0
            self._add_operating_log("연결", "성공", f"카메라 {self.cfg.camera.ip} 응답 확인")
            if resume_on_success:
                self.capture_paused_by_user = False
            if self.capture_paused_by_user:
                self._set_system_state("촬영 정지", COLORS["orange"])
            else:
                self._set_system_state("정상 운영 중", COLORS["green"])
            if not self.monitoring and not self.capture_paused_by_user:
                self.start_monitoring()
        else:
            self._set_system_state("연결 없음", COLORS["red"])
            detail = (
                f"HTTP {result['status_code']}" if result.get("status_code")
                else result.get("error_kind") or "응답 없음"
            )
            self._add_operating_log("연결", "실패", f"카메라 {self.cfg.camera.ip} · {detail}")
            self.capture_toggle_button.configure(text="▶  촬영 시작", state="normal")
            self._schedule_connection_retry()
        self._update_connection_stability_display()
        self._update_metric_text()

    def start_monitoring(self):
        if self.monitoring or self.lifecycle != "running":
            return
        if self._stopping_capture is not None:
            self._restart_after_capture_stop = True
            self.capture_toggle_button.configure(
                text="이전 촬영 종료 대기...",
                state="disabled",
            )
            return
        self.capture_paused_by_user = False
        self._restart_after_capture_stop = False
        self._cancel_connection_retry()

        self._start_capture_session()

    def _start_capture_session(self) -> None:
        """Start HTTP capture only after every required safety input is ready."""

        if self.monitoring or self.lifecycle != "running":
            return
        self.monitoring = True
        self.capture_toggle_button.configure(text="■  촬영 정지", state="normal")

        probe_state = {"elevated": False}

        def _probe_callback(max_temp: float) -> bool:
            threshold = (
                float(self.cfg.roi.baseline_temp)
                + float(self.cfg.roi.warning_delta)
            )
            elevated = max_temp >= threshold
            if elevated and not probe_state["elevated"]:
                self._post_to_ui(
                    lambda temp=max_temp, limit=threshold: (
                        self._add_operating_log(
                            "HTTP 프로브",
                            "경고",
                            f"{temp:.1f}°C (threshold {limit:.1f}°C) - 즉시 전체 촬영",
                        ),
                        self._schedule_refresh(100),
                    )
                )
            probe_state["elevated"] = elevated
            return elevated

        def _status_callback(state: str, detail: str) -> None:
            self._post_to_ui(
                lambda current=state, message=detail: self._handle_capture_status(
                    current,
                    message,
                )
            )

        self.capture = CaptureSession(
            cam_ip=self.cfg.camera.ip, mode=self.cfg.tools.mode,
            interval=float(self.cfg.camera.capture_interval_sec),
            probe_interval=float(self.cfg.camera.warning_interval_sec),
            save_dir=self.cfg.paths.dataset_dir, log_callback=self._capture_log,
            probe_callback=_probe_callback,
            status_callback=_status_callback,
            cfg=self.cfg,
        )
        self.capture.start()
        self._capture_started_at = datetime.now()
        self._capture_stale_announced = False

    def toggle_capture(self):
        """현장 사용자가 촬영만 정지하거나 다시 시작할 수 있게 한다."""
        if self.monitoring:
            self.stop_monitoring()
        else:
            self._set_system_state("연결 확인 중", COLORS["orange"])
            self.capture_toggle_button.configure(text="연결 확인 중...", state="disabled")
            self._add_operating_log("캡처", "시작", "촬영 시작 전 카메라 응답 확인")
            self._check_connection_async(resume_on_success=True)

    def stop_monitoring(self):
        if (
            not self.monitoring
            and self._stopping_capture is None
            and self._gige_reader is None
            and self._stopping_gige_reader is None
            and self._gige_ready_timer is None
        ):
            return
        self.capture_paused_by_user = True
        self._cancel_connection_retry()
        self.monitoring = False
        self._stop_gige_probe()
        capture = self.capture
        self.capture = None
        if capture:
            capture.request_stop()
            self._stopping_capture = capture
            self._wait_for_capture_stop(capture, restart=False)
        self.capture_toggle_button.configure(text="▶  촬영 시작")
        self._set_system_state("촬영 정지", COLORS["orange"])
        self._add_operating_log("캡처", "성공", "사용자가 촬영을 정지함")

    def _wait_for_capture_stop(self, capture: CaptureSession, *, restart: bool) -> None:
        """Poll a stop request without blocking Tk, then optionally restart.

        Camera HTTP requests can take up to ten seconds.  Starting a replacement
        before the old thread leaves would create concurrent camera traffic.
        """
        if self.lifecycle != "running":
            return
        if capture.wait_stopped(timeout=0):
            if self._stopping_capture is capture:
                self._stopping_capture = None
            should_restart = restart or self._restart_after_capture_stop
            self._restart_after_capture_stop = False
            if should_restart and not self.capture_paused_by_user:
                self.capture_toggle_button.configure(text="▶  촬영 시작", state="normal")
                self.start_monitoring()
            elif self.lifecycle == "running":
                self.capture_toggle_button.configure(text="▶  촬영 시작", state="normal")
            return
        try:
            self.root.after(100, lambda: self._wait_for_capture_stop(capture, restart=restart))
        except tk.TclError:
            pass

    def _capture_log(self, message: str):
        self._post_to_ui(lambda: self._handle_capture_log(message))

    def _handle_capture_log(self, message: str):
        """Handle capture-thread messages from the Tk main thread only."""
        if self.lifecycle != "running":
            return
        if "saved" in message:
            self.metrics.capture_attempts += 1
            self.metrics.capture_successes += 1
            self._last_successful_capture_at = datetime.now()
            self._capture_stale_announced = False
            self._add_operating_log("캡처", "성공", message)
            self._record_api_result(True)
        elif any(word in message.lower() for word in ("error", "timeout", "http", "connection")):
            self.metrics.capture_attempts += 1
            self.metrics.exception_count += 1
            self._add_operating_log("캡처", "실패", message)
            self._record_api_message(message)
        self._update_connection_stability_display()
        self._update_metric_text()

    def _handle_capture_status(self, state: str, detail: str) -> None:
        """Reflect CaptureSession state without issuing another camera GET."""
        if self.lifecycle != "running":
            return
        if state == "disconnected":
            self._connection_ok = False
            self._set_system_state("연결 없음", COLORS["red"])
            self._add_operating_log("카메라", "실패", detail)
        elif state in {"degraded", "backoff"}:
            self._set_system_state("카메라 응답 대기", COLORS["orange"])
            self._add_operating_log("카메라", "경고", detail)
        elif state == "recovered":
            self._connection_ok = True
            self._set_system_state("정상 운영 중", COLORS["green"])
            self._add_operating_log("카메라", "복구", detail)

    # ── GigE 5초 프로브 ─────────────────────────────────────

    def _start_gige_probe(self) -> bool:
        """Legacy opt-in PySpin reader; not called by the dashboard runtime."""
        if not self.cfg.camera.gige_enabled:
            return True
        if self._gige_reader is not None:
            return True
        if self._stopping_gige_reader is not None:
            # Never create another PySpin session until the previous worker
            # has released its SDK resources.
            self._wait_for_gige_stop(self._stopping_gige_reader)
            return False
        try:
            reader_factory = GigeTemperatureReader
            if reader_factory is None:
                from ..capture.gige_backend import GigeTemperatureReader as reader_factory
            reader = reader_factory(device_index=self.cfg.camera.gige_device_index)
            if not reader.start():
                return False
        except Exception as exc:
            _file_log.error("required GigE reader initialization failed (%s)", type(exc).__name__)
            return False
        self._gige_reader = reader
        self._add_operating_log("GigE", "시작", "온도 프레임 수신 대기")
        return True

    def _wait_for_required_gige_ready(self) -> None:
        """Poll GigE readiness without blocking Tk or starting HTTP capture."""

        self._gige_ready_timer = None
        if self.lifecycle != "running":
            return
        reader = self._gige_reader
        if reader is None or reader.stopped:
            self._fail_closed_gige("GigE 온도 프로브가 준비 전에 종료되었습니다.")
            return
        temperature = reader.read_temperature()
        if reader.connected and temperature is not None:
            self._gige_ready_deadline = None
            self._gige_failure_announced = False
            self._add_operating_log(
                "GigE", "성공", f"필수 온도 프로브 준비 완료 ({temperature:.1f}°C)"
            )
            self._start_capture_session()
            return
        deadline = self._gige_ready_deadline or time.monotonic()
        if time.monotonic() >= deadline:
            self._fail_closed_gige(
                f"{self.GIGE_READY_TIMEOUT_SEC:.0f}초 안에 GigE 온도 프레임을 받지 못했습니다."
            )
            return
        try:
            self._gige_ready_timer = self.root.after(
                100,
                self._wait_for_required_gige_ready,
            )
        except tk.TclError:
            pass

    def _fail_closed_gige(self, reason: str) -> None:
        """Stop all collection when the configured factory GigE input is lost."""

        self._gige_ready_deadline = None
        if getattr(self, "_gige_ready_timer", None):
            try:
                self.root.after_cancel(self._gige_ready_timer)
            except tk.TclError:
                pass
            self._gige_ready_timer = None
        self.capture_paused_by_user = True
        self.monitoring = False
        self._restart_after_capture_stop = False
        self._cancel_connection_retry()
        self._stop_gige_probe()
        capture, self.capture = self.capture, None
        if capture is not None:
            capture.request_stop()
            self._stopping_capture = capture
            self._wait_for_capture_stop(capture, restart=False)
        self.capture_toggle_button.configure(text="GigE 점검 필요", state="normal")
        self._set_system_state("GigE 필수 프로브 장애 · 수집 정지", COLORS["red"])
        self._add_operating_log("GigE", "차단", reason)
        if not self._gige_failure_announced:
            self._gige_failure_announced = True
            messagebox.showerror(
                "GigE 필수 프로브 장애",
                f"{reason}\n\nHTTP 촬영을 포함한 모든 수집을 안전 정지했습니다.",
                parent=self.root,
            )

    def _start_gige_timer(self):
        """5초 GigE 프로브 타이머를 시작한다. 이미 실행 중이면 무시."""
        if self._gige_probe_timer is not None:
            return
        self._schedule_gige_probe()

    def _stop_gige_timer(self):
        """5초 GigE 프로브 타이머만 중지한다. 리더는 유지."""
        if self._gige_probe_timer:
            self.root.after_cancel(self._gige_probe_timer)
            self._gige_probe_timer = None

    def _schedule_gige_probe(self):
        """5000ms 후 다음 GigE 프로브를 예약한다."""
        if self.lifecycle != "running":
            return
        self._gige_probe_timer = self.root.after(5000, self._run_gige_probe)

    def _run_gige_probe(self):
        """5초마다 GigE 온도를 확인하고 임계 초과 시 경고 모드로 전환한다."""
        if not self.monitoring or self._gige_reader is None:
            self._gige_probe_timer = None
            return
        reader = self._gige_reader
        if factory_mode_enabled() and (
            reader.stopped or not reader.connected
        ):
            self._gige_probe_timer = None
            self._fail_closed_gige("운영 중 GigE 온도 프레임이 중단되었습니다.")
            return
        temp = reader.read_temperature()
        if factory_mode_enabled() and temp is None:
            self._gige_probe_timer = None
            self._fail_closed_gige("운영 중 GigE 온도값을 읽을 수 없습니다.")
            return
        if temp is not None:
            threshold = self.cfg.roi.baseline_temp + self.cfg.roi.warning_delta
            capture = self.capture
            if temp >= threshold:
                if capture:
                    capture.set_warning_mode(True)
                self._schedule_refresh(100)
                self._add_operating_log(
                    "GigE", "성공", f"{temp:.1f}°C (threshold {threshold:.1f}°C) - 분석 가속"
                )
            else:
                if capture:
                    capture.set_warning_mode(False)
        if self.monitoring:
            self._schedule_gige_probe()

    def _stop_gige_probe(self):
        """Request GigE shutdown without releasing SDK objects from Tk's thread."""
        if getattr(self, "_gige_ready_timer", None):
            try:
                self.root.after_cancel(self._gige_ready_timer)
            except tk.TclError:
                pass
            self._gige_ready_timer = None
        self._gige_ready_deadline = None
        self._stop_gige_timer()
        reader, self._gige_reader = self._gige_reader, None
        if reader is not None:
            reader.request_stop()
            self._stopping_gige_reader = reader
            self._wait_for_gige_stop(reader)

    def _wait_for_gige_stop(self, reader: GigeTemperatureReader) -> None:
        """Poll a GigE stop without freezing the dashboard UI.

        ``GigeTemperatureReader`` performs PySpin cleanup in its acquisition
        worker's finally block.  Holding the reader here prevents an immediate
        replacement reader from racing that teardown after a timeout.
        """
        self._gige_stop_wait_timer = None
        if reader.wait_stopped(timeout=0):
            if self._stopping_gige_reader is reader:
                self._stopping_gige_reader = None
            if self.lifecycle == "running":
                self._add_operating_log("GigE", "성공", "온도 프로브 정지")
                if self.monitoring and self._gige_reader is None:
                    self._start_gige_probe()
            return
        if self.lifecycle != "running":
            return
        try:
            self._gige_stop_wait_timer = self.root.after(
                100,
                lambda: self._wait_for_gige_stop(reader),
            )
        except tk.TclError:
            pass

    def _record_api_result(self, success, status_code=None, error_kind=None):
        self.metrics.record_api_result(
            success,
            status_code=status_code,
            error_kind=error_kind,
        )

    def _record_api_message(self, message):
        status_code, error_kind = classify_api_error_message(message)
        self._record_api_result(False, status_code=status_code, error_kind=error_kind)

    def _update_connection_stability_display(self):
        rate = self.metrics.api_success_rate()
        if rate is None:
            self.header_stability.configure(text="API 연결 안정성 —", fg=COLORS["muted"])
            return
        if rate >= 99.0:
            color = COLORS["green"]
        elif rate >= 90.0:
            color = COLORS["orange"]
        else:
            color = COLORS["red"]
        self.header_stability.configure(
            text=connection_stability_text(self.metrics, rate),
            fg=color,
        )

    def _schedule_refresh(self, delay_ms=None):
        if self.lifecycle != "running":
            return
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
        self.timer_id = self.root.after(delay_ms or self.REFRESH_SECONDS * 1000, self.refresh_now)

    def refresh_now(self):
        """자동 타이머용: 저장된 최신 촬영 결과를 다시 분석한다."""
        if self.lifecycle != "running":
            return
        self.timer_id = None
        self._run_maintenance()
        self._schedule_analysis()
        self._update_capture_freshness()
        self._update_metric_text()
        # 환경설정에서 지정한 화면 갱신 주기를 상태와 관계없이 적용한다.
        self._schedule_refresh(self.REFRESH_SECONDS * 1000)

    def _update_capture_freshness(self) -> None:
        """Do not display an old Normal frame as live production data."""
        if not self.monitoring or self.capture_paused_by_user:
            return
        reference = self._last_successful_capture_at or self._capture_started_at
        if reference is None:
            return
        stale_after = max(
            self.REFRESH_SECONDS * 2,
            float(self.cfg.camera.capture_interval_sec) * 2,
        ) + 10.0
        age = (datetime.now() - reference).total_seconds()
        if age > stale_after:
            self._set_system_state("데이터 지연", COLORS["red"])
            if not self._capture_stale_announced:
                self._capture_stale_announced = True
                self._add_operating_log(
                    "캡처",
                    "경고",
                    f"마지막 유효 캡처 후 {age:.0f}초 경과 · 데이터가 최신이 아닙니다",
                )

    def _run_maintenance(self):
        """Run only non-destructive, best-effort backend synchronisation.

        Dataset repair, metadata rebuilding and retention deletion are manual
        maintenance tasks.  They must never be queued from an unattended GUI
        refresh cycle on a factory line.
        """
        now = time.time()

        if now - self._last_backend_sync >= 30 and self.cfg.backend.enabled:
            self._last_backend_sync = now
            self._maintenance_executor.submit(self._sync_events_from_backend)
            self._maintenance_executor.submit(self._sync_temperature_history)

    def _queue_metadata_update(self) -> None:
        """Append metadata for newly radiometrically decoded captures.

        This is intentionally separate from broad integrity repair and all
        retention deletion.  The single maintenance worker serializes CSV
        appends without delaying camera I/O or live analysis.
        """
        self._maintenance_executor.submit(
            self._run_metadata_update,
            self.cfg.paths.dataset_dir,
        )

    @staticmethod
    def _run_metadata_update(save_dir: str) -> None:
        try:
            result = run_metadata(save_dir=save_dir, log_callback=None)
            if result.new > 0:
                _file_log.info("dashboard metadata: %d new records", result.new)
        except Exception as exc:
            _file_log.warning("dashboard metadata update error: %s", exc)

    def capture_and_refresh(self):
        """버튼 클릭 시 새 Thermal/Visual을 촬영하고 그 결과로 화면을 갱신한다."""
        if self.lifecycle != "running" or self._manual_capture_running:
            return
        capture = self.capture
        if not self.monitoring or capture is None or not capture.running:
            messagebox.showinfo(
                "새로고침",
                "촬영이 정지되어 있습니다. 촬영 시작 후 다시 시도하세요.",
                parent=self.root,
            )
            return

        if self.timer_id:
            self.root.after_cancel(self.timer_id)
            self.timer_id = None
        self._manual_capture_running = True
        self.refresh_button.configure(text="촬영 중...", state="disabled")
        self._add_operating_log("캡처", "시작", "새로고침 버튼으로 즉시 촬영 요청")
        self._analysis_executor.submit(self._run_capture_refresh_worker, capture)

    def _run_capture_refresh_worker(self, capture: CaptureSession):
        try:
            thermal_path, visual_path = capture.capture_both_once()
            if not thermal_path:
                raise RuntimeError("새 열화상 이미지를 촬영하지 못했습니다.")
            if self.cfg.tools.mode == "both" and not visual_path:
                raise RuntimeError("새 가시광 이미지를 촬영하지 못했습니다.")

            thermal = Path(thermal_path)
            visual = Path(visual_path) if visual_path else None
            npy = pairs.ensure_npy(thermal)
            pair = {"base": thermal.stem, "thermal": thermal, "visual": visual, "npy": npy}
            result = self._process_pair_to_dict(pair)
            self._post_to_ui(lambda: self._apply_capture_refresh_result(result))
        except Exception as exc:
            message = str(exc)
            self._post_to_ui(lambda msg=message: self._handle_capture_refresh_error(msg))

    def _apply_capture_refresh_result(self, result: dict):
        try:
            self._add_operating_log(
                "캡처", "완료", f"{result['base']} 촬영 및 화면 갱신 완료"
            )
            self._apply_analysis_result(result, self._analysis_generation)
        finally:
            self._finish_capture_refresh()

    def _handle_capture_refresh_error(self, message: str):
        try:
            self._add_operating_log("캡처", "실패", message)
            self._handle_analysis_error(message, self._analysis_generation)
            messagebox.showerror("새로고침 실패", message, parent=self.root)
        finally:
            self._finish_capture_refresh()

    def _finish_capture_refresh(self):
        self._manual_capture_running = False
        if self.lifecycle != "running":
            return
        self.refresh_button.configure(text="↻  새로고침", state="normal")
        self._schedule_refresh(self.REFRESH_SECONDS * 1000)

    def _schedule_analysis(self):
        if self._analysis_running:
            self._analysis_pending = True
            return
        self._analysis_running = True
        self._analysis_pending = False
        gen = self._analysis_generation + 1
        self._analysis_generation = gen
        self._analysis_executor.submit(self._run_analysis_worker, gen)

    def _run_analysis_worker(self, generation: int):
        try:
            pair = self._latest_pair()
            if not pair:
                self._post_to_ui(lambda: self._finish_analysis(generation))
                return
            result = self._process_pair_to_dict(pair)
            self._post_to_ui(lambda: self._apply_analysis_result(result, generation))
        except Exception as exc:
            message = str(exc)
            self._post_to_ui(
                lambda msg=message: self._handle_analysis_error(msg, generation),
            )

    def _handle_analysis_error(self, message: str, generation: int):
        """Worker 오류를 Tk 메인 스레드에서 로그와 화면에 반영한다."""
        if self.lifecycle != "running":
            self._finish_analysis(generation)
            return
        self.metrics.exception_count += 1
        self._add_operating_log("분석", "실패", message)
        self._append_event("Error", 0.0, f"분석 예외: {message}")
        self._update_metric_text()
        self._finish_analysis(generation)

    def _latest_pair(self):
        """Return the newest thermal, visual and NPY paths for analysis."""
        capture = self.capture
        thermal_only_warning = bool(
            capture is not None and capture.warning_mode
        )
        return latest_analysis_pair(
            self.cfg.paths.dataset_dir,
            visual_mode=(
                self.cfg.tools.mode == "both"
                and not thermal_only_warning
            ),
        )

    def _visual_required_for_quality(self, visual_img) -> bool:
        """Require visual frames except during the intentional thermal-only warning mode."""
        capture = self.capture
        warning_mode = capture is not None and capture.warning_mode
        return visual_required_for_quality(self.cfg.tools.mode, visual_img, warning_mode)

    def _process_pair_to_dict(self, pair: dict) -> dict:
        return analyze_capture_pair(
            pair,
            cfg=self.cfg,
            state=self.state,
            visual_required=self._visual_required_for_quality,
        )

    def _apply_analysis_result(self, result: dict, generation: int):
        if self.lifecycle != "running":
            self._finish_analysis(generation)
            return
        if generation < self._analysis_generation:
            return

        status = result["status"]
        alarm_status = result.get("alarm_status", status)
        previous = self.latest_status
        captured_at = result.get("captured_at") or datetime.now()
        quality_ok = bool(result.get("image_quality_ok", False))
        if quality_ok:
            if self._should_show_critical_popup(self.latest_alarm_status, alarm_status):
                self._show_critical_popup(result, captured_at)
            self.latest_alarm_status = alarm_status
        capture_id = str(result.get("base", ""))
        capture_age = self._update_pair_freshness(captured_at)
        is_new_capture = self._register_capture_id(capture_id, quality_ok, captured_at)
        self.state.status = status
        self._record_status_event(result, status, previous, quality_ok, captured_at)

        # 새로 촬영된 이미지일 때만 백엔드 DB에 측정값을 기록한다.
        if (
            is_new_capture
            and self._latest_pair_fresh
            and quality_ok
            and self.cfg.backend.enabled
        ):
            self._post_measurement_to_backend(result)

        if is_new_capture and self._latest_pair_fresh:
            self._queue_metadata_update()

        self.telegram.maybe_dispatch(
            result,
            quality_ok,
            captured_at,
        )

        self._show_analysis_images(result, quality_ok)
        self._record_image_quality(result, capture_id, capture_age, is_new_capture, quality_ok)
        self.latest_status = status
        self.last_update = datetime.now()
        self.metrics.analysis_ok += 1
        self._add_operating_log(
            "분석",
            "성공",
            f"{result['base']} · {status.value} · Max {result['max_temp']:.1f}°C",
        )
        self._update_values_with_result(result)
        self._finish_analysis(generation)

    def _update_pair_freshness(self, captured_at: datetime) -> float:
        """촬영 후 경과 시간(초)을 반환하고 화면 갱신에 쓸 만큼 최신인지 기록한다."""
        freshness_limit = max(
            self.REFRESH_SECONDS * 2,
            float(self.cfg.camera.capture_interval_sec) * 2,
        ) + 5.0
        capture_age = max(0.0, (datetime.now() - captured_at).total_seconds())
        self._latest_pair_fresh = capture_age <= freshness_limit
        return capture_age

    def _register_capture_id(
        self,
        capture_id: str,
        quality_ok: bool,
        captured_at: datetime,
    ) -> bool:
        """처음 분석하는 촬영본이면 품질 결과를 기록하고 True를 반환한다."""
        is_new_capture = bool(capture_id) and capture_id != self._last_quality_capture_id
        if is_new_capture:
            self._last_quality_capture_id = capture_id
            self._latest_pair_quality_ok = quality_ok
            if quality_ok:
                self._last_successful_capture_at = captured_at
        return is_new_capture

    def _record_status_event(
        self,
        result: dict,
        status: Status,
        previous: Status,
        quality_ok: bool,
        captured_at: datetime,
    ) -> None:
        """이상 상태면 알림 이벤트를 추가하고, 정상으로 돌아오면 운영 로그를 남긴다."""
        if (
            quality_ok
            and status != Status.NORMAL
            and captured_at != self._last_alert_capture
        ):
            self.metrics.anomaly_today += 1
            local_event = self._append_event(
                status.value,
                result.get("overall_max_temp", result["max_temp"]),
                PENDING_ACTION,
                result.get("overall_max_roi_name", "ROI-01"),
                event_time=captured_at,
            )
            result["_local_event_id"] = local_event["id"]
            self._last_alert_capture = captured_at
        elif status == Status.NORMAL and previous != Status.NORMAL:
            self._add_operating_log("분석", "성공", "정상 복귀")

    def _post_measurement_to_backend(self, result: dict) -> None:
        """측정값 저장을 백그라운드로 보내고, 연결 중인 알림을 처리 중으로 표시한다."""
        result["_backend_posted_event"] = threading.Event()
        local_event_id = result.get("_local_event_id")
        if local_event_id:
            local_event = find_event(self.events, local_event_id)
            if local_event is not None:
                local_event["backend_pending"] = True
                self._render_alert_cards()
        threading.Thread(
            target=self.telegram.post_measurement, args=(result,), daemon=True
        ).start()

    def _show_analysis_images(self, result: dict, quality_ok: bool) -> None:
        # 두 영상은 검증을 통과한 한 쌍일 때만 동시에 교체한다.
        # 갱신하면 캡처 저장 시차나 잘못된 파일 쌍 때문에 좌우 영상이
        # 뒤바뀌어 보일 수 있으므로, 이상 프레임은 표시하지 않고 직전의
        # 정상 화면을 유지한다.
        if quality_ok:
            if result["visual_img"] is not None:
                self._show_image(self.visual_label, result["visual_img"], "visual")
            self._show_image(self.thermal_label, result["overlay"], "thermal")
        else:
            if self.visual_photo is None:
                self._show_image(self.visual_label, None, "visual")
            if self.thermal_photo is None:
                self._show_image(self.thermal_label, None, "thermal")

    def _record_image_quality(
        self,
        result: dict,
        capture_id: str,
        capture_age: float,
        is_new_capture: bool,
        quality_ok: bool,
    ) -> None:
        # 같은 디스크 파일을 30초마다 재분석해도 품질 표본은 한 번만 집계한다.
        # 오래된 파일은 현재 정상률의 근거로 사용하지 않는다.
        if is_new_capture and self._latest_pair_fresh:
            self.metrics.image_quality_checks += 1
            if quality_ok:
                self.metrics.image_quality_successes += 1
            else:
                self._add_operating_log(
                    "분석", "실패", result.get("image_quality_reason", "영상 확인 필요")
                )
            self._image_quality_window.append(quality_ok)
            del self._image_quality_window[:-20]
            projection_warning = result.get("visual_projection_warning")
            if quality_ok and projection_warning:
                self._add_operating_log(
                    "캘리브레이션", "경고", f"가시광 ROI 숨김 · {projection_warning}",
                )
        elif is_new_capture:
            self._add_operating_log(
                "분석", "실패",
                f"{capture_id} · 촬영 후 {capture_age:.0f}초 경과",
            )

    @staticmethod
    def _should_show_critical_popup(previous: Status, current: Status) -> bool:
        """위험 상태로 새로 진입할 때만 팝업을 허용한다."""
        return previous != Status.CRITICAL and current == Status.CRITICAL

    def _show_critical_popup(self, result: dict, captured_at: datetime) -> None:
        """Show one non-blocking local popup for a new Critical transition."""
        if self.lifecycle != "running":
            return
        try:
            if self.critical_popup is not None and self.critical_popup.winfo_exists():
                self.critical_popup.lift()
                self.critical_popup.focus_force()
                return
        except tk.TclError:
            self.critical_popup = None

        current_temp = float(result.get("overall_max_temp", result.get("max_temp", 0.0)))
        critical_temp = float(self.cfg.roi.baseline_temp + self.cfg.roi.critical_delta)
        roi_name = result.get("overall_max_roi_name") or result.get("roi_name") or "ROI"
        self.critical_popup = show_critical_popup(
            self.root,
            roi_name=roi_name,
            current_temp=current_temp,
            critical_temp=critical_temp,
            captured_at=captured_at,
            on_closed=self._forget_critical_popup,
        )
        self._add_operating_log(
            "위험 팝업", "표시", f"{roi_name} · {current_temp:.1f}°C",
        )

    def _forget_critical_popup(self) -> None:
        self.critical_popup = None

    def _update_values_with_result(self, result: dict):
        s = result["status"]
        korean = {Status.NORMAL: "정상", Status.WARNING: "경고", Status.CRITICAL: "위험"}[s]
        color = {Status.NORMAL: COLORS["green"], Status.WARNING: COLORS["orange"], Status.CRITICAL: COLORS["red"]}[s]
        self._update_connection_stability_display()
        overall_max = result.get("overall_max_temp", result["max_temp"])
        overall_roi = result.get("overall_max_roi_name", "ROI-01")
        delta = overall_max - self.cfg.roi.baseline_temp
        self.trend_status_label.configure(text=f"현재 상태: {korean}", fg=color)
        self.trend_max_label.configure(text=f"최대 온도 {overall_max:.1f} °C", fg=color)
        self.trend_delta_label.configure(text=f"정상 기준 대비 {delta:+.1f} °C")
        self.trend_roi_label.configure(text=f"최대 온도 ROI {overall_roi}")
        captured_at = result.get("captured_at") or self.last_update
        self._append_temperature_history(captured_at, overall_max)
        self._draw_status_gauge()
        self._draw_temperature_trend()
        self._update_image_stamps(result, captured_at)
        self.header_time.configure(text=self.last_update.strftime("마지막 갱신 %H:%M:%S"))

    def _append_temperature_history(self, captured_at: datetime, temperature) -> None:
        """새 촬영본의 최고 온도를 추이에 추가하고 보관 기간이 지난 점은 버린다."""
        if captured_at == self._last_history_capture:
            return
        self.temperature_history.append((captured_at, float(temperature)))
        cutoff = datetime.now() - timedelta(days=self.TREND_HISTORY_DAYS)
        self.temperature_history = [
            point for point in self.temperature_history
            if point[0] >= cutoff
        ]
        self._last_history_capture = captured_at

    def _update_image_stamps(self, result: dict, captured_at: datetime) -> None:
        if result.get("image_quality_ok", False):
            stamp = captured_at.strftime("촬영 시각 %Y-%m-%d %H:%M:%S")
            self.thermal_stamp.configure(text=stamp)
            if result.get("thermal_only_mode", False):
                self.visual_stamp.configure(text="과열 모드 · 가시광 촬영 생략")
            elif result.get("visual_projection_warning"):
                self.visual_stamp.configure(
                    text=f"ROI 숨김 · {result['visual_projection_warning']}",
                    fg=COLORS["orange"],
                )
            else:
                self.visual_stamp.configure(text=f"{stamp} · ROI 투영", fg=COLORS["muted"])
        else:
            issue = result.get("image_quality_reason", "영상 종류 확인 필요")
            hold_text = f"갱신 보류 · {issue}"
            self.visual_stamp.configure(text=hold_text)
            self.thermal_stamp.configure(text=hold_text)

    def _finish_analysis(self, generation: int):
        self._analysis_running = False
        if self._analysis_pending:
            self._schedule_analysis()

    def _draw_visible_roi(self, img, roi):
        x1, y1, x2, y2 = roi
        h, w = img.shape[:2]
        sx, sy = w / 640.0, h / 480.0
        cv2.rectangle(img, (int(x1*sx), int(y1*sy)), (int(x2*sx), int(y2*sy)), (0, 255, 0), max(2, w//700))
        cv2.putText(img, "ROI-01", (int(x1*sx), max(25, int(y1*sy)-8)),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0,255,0), 2)

    def _show_image(self, _canvas, image, kind):
        source_name = "_thermal_source" if kind == "thermal" else "_visual_source"
        setattr(self, source_name, image.copy() if image is not None else None)
        self._schedule_dashboard_image_render(kind)

    def _schedule_dashboard_image_render(self, kind):
        previous = self._image_render_ids.get(kind)
        if previous:
            try:
                self.root.after_cancel(previous)
            except tk.TclError:
                pass
        self._image_render_ids[kind] = self.root.after(
            40,
            lambda selected=kind: self._render_dashboard_image(selected),
        )

    def _render_dashboard_image(self, kind):
        self._image_render_ids[kind] = None
        canvas = self.thermal_label if kind == "thermal" else self.visual_label
        source = self._thermal_source if kind == "thermal" else self._visual_source
        width = max(1, canvas.winfo_width())
        height = max(1, canvas.winfo_height())
        canvas.delete("all")
        if source is None:
            waiting_text = (
                "열화상 이미지 수신 대기 중"
                if kind == "thermal"
                else "가시광 이미지 수신 대기 중"
            )
            canvas.create_text(
                width // 2,
                height // 2,
                text=waiting_text,
                fill="#9aa9b6",
                font=("맑은 고딕", 11),
            )
            if kind == "thermal":
                self.thermal_photo = None
            else:
                self.visual_photo = None
            return

        rgb = cv2.cvtColor(source, cv2.COLOR_BGR2RGB)
        pil = Image.fromarray(rgb)
        pil.thumbnail((width, height), RESAMPLE_LANCZOS)
        photo = ImageTk.PhotoImage(pil)
        canvas.create_image(width // 2, height // 2, image=photo, anchor="center")
        if kind == "thermal":
            self.thermal_photo = photo
        else:
            self.visual_photo = photo

    def _append_event(self, state, temp, action, roi_name="ROI-01", event_time=None):
        event = make_local_event(state, temp, action, roi_name, event_time)
        self.events.insert(0, event)
        self._render_alert_cards()
        return event

    def _link_backend_alert(self, local_event_id: str, alert_id) -> None:
        """Finish backend linking and attach an alert ID when one was created."""
        if link_backend_alert(self.events, local_event_id, alert_id):
            self._render_alert_cards()

    def acknowledge_selected(self):
        self.open_alert_history()

    def show_all_events(self):
        self.open_alert_history()

    def _update_metric_text_async(self):
        self._post_to_ui(self._update_metric_text)

    def _update_metric_text(self):
        if not hasattr(self, "metric_label"):
            return
        m = self.metrics
        self.metric_label.configure(text=(
            f"카메라 연결 {m.rate(m.connection_successes,m.connection_attempts):.1f}%   ·   "
            f"캡처 성공 {m.rate(m.capture_successes,m.capture_attempts):.1f}%   ·   "
            f"분석 정상 완료 {m.analysis_ok}회   ·   예외 처리 {m.exception_count}회"))

    def _operating_log_summary_text(self) -> str:
        return operating_log_summary_text(self.metrics, self.lifecycle)

    def _clear_operating_log_references(self, window=None) -> None:
        if window is not None and getattr(self, "operating_log_window", None) is not window:
            return
        self.operating_log_window = None
        self.operating_log_summary_label = None
        self.operating_log_tree = None

    def _close_operating_log(self) -> None:
        win = getattr(self, "operating_log_window", None)
        self._clear_operating_log_references(win)
        try:
            self.operating_log_button.configure(style="Action.TButton")
        except (AttributeError, tk.TclError):
            pass
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass

    def _refresh_operating_log_ui(
        self,
        row: tuple[str, str, str, str] | None = None,
    ) -> None:
        """Push one persisted log row and current metrics into the open popup."""
        if threading.current_thread() is not threading.main_thread():
            self._post_to_ui(lambda current=row: self._refresh_operating_log_ui(current))
            return
        win = getattr(self, "operating_log_window", None)
        label = getattr(self, "operating_log_summary_label", None)
        tree = getattr(self, "operating_log_tree", None)
        if win is None or label is None or tree is None:
            return
        try:
            if not win.winfo_exists():
                self._clear_operating_log_references(win)
                return
            label.configure(text=self._operating_log_summary_text())
            if row is None:
                children = tree.get_children()
                if children:
                    tree.delete(*children)
                for existing_row in self.operating_logs:
                    tree.insert("", "end", values=existing_row)
            else:
                tree.insert("", 0, values=row)
            children = tree.get_children()
            if len(children) > 1000:
                tree.delete(*children[1000:])
        except tk.TclError:
            self._clear_operating_log_references(win)

    def open_operating_log(self):
        if self._operating_log_opening:
            return
        if self._focus_existing_operating_log():
            return

        self._operating_log_opening = True
        try:
            win = tk.Toplevel(self.root, name="operating_log")
            win.title("운영 로그")
            win.geometry("920x520")
            win.transient(self.root)
            self.operating_log_window = win
            self.operating_log_button.configure(style="Active.Action.TButton")
        finally:
            self._operating_log_opening = False

        win.protocol("WM_DELETE_WINDOW", self._close_operating_log)
        self._build_operating_log_content(win)
        self._refresh_operating_log_ui()

    def _focus_existing_operating_log(self) -> bool:
        """운영 로그 창이 이미 있으면 앞으로 가져오고 True를 반환한다."""
        if self.operating_log_window:
            try:
                if self.operating_log_window.winfo_exists():
                    self.operating_log_button.configure(style="Active.Action.TButton")
                    self.operating_log_window.deiconify()
                    self.operating_log_window.lift()
                    self.operating_log_window.focus_force()
                    return True
            except tk.TclError:
                pass
            self._clear_operating_log_references(self.operating_log_window)

        # 참조가 유실되더라도 같은 이름의 Tk 창이 남아 있으면 새로 만들지 않는다.
        try:
            existing = self.root.nametowidget(".operating_log")
            if existing.winfo_exists():
                self.operating_log_window = existing
                self.operating_log_button.configure(style="Active.Action.TButton")
                existing.deiconify()
                existing.lift()
                existing.focus_force()
                return True
        except (KeyError, tk.TclError):
            pass
        return False

    def _build_operating_log_content(self, win: tk.Toplevel) -> None:
        """운영 지표 요약과 시간순 기록 표를 만든다."""
        summary = ttk.LabelFrame(win, text="운영 지표", padding=10)
        summary.pack(fill="x", padx=12, pady=(12, 6))
        summary_label = ttk.Label(
            summary,
            text=self._operating_log_summary_text(),
            font=("맑은 고딕", 10, "bold"),
        )
        summary_label.pack(anchor="w")
        self.operating_log_summary_label = summary_label

        frame = ttk.LabelFrame(win, text="시간순 기록", padding=8)
        frame.pack(fill="both", expand=True, padx=12, pady=(6, 12))
        columns = ("time", "category", "result", "detail")
        tree = ttk.Treeview(frame, columns=columns, show="headings")
        for key, label, width in (
            ("time", "시각", 155),
            ("category", "구분", 90),
            ("result", "결과", 100),
            ("detail", "상세 내용", 510),
        ):
            if key == "detail":
                anchor = "w"
            else:
                anchor = "center"
            tree.heading(key, text=label)
            tree.column(key, width=width, anchor=anchor)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.operating_log_tree = tree

    def _add_operating_log(self, category: str, result: str, detail: str):
        row = (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), category, result, detail)
        self.operating_logs.insert(0, row)
        del self.operating_logs[1000:]
        _file_log.info("[%s] %s | %s", category, result, detail)
        if threading.current_thread() is threading.main_thread():
            self._refresh_operating_log_ui(row)
        else:
            self._post_to_ui(
                lambda current=row: self._refresh_operating_log_ui(current)
            )
        if self.cfg.backend.enabled:
            threading.Thread(
                target=post_operation_log,
                args=(self.cfg.backend, category, result, detail),
                daemon=True,
            ).start()

    def _sync_temperature_history(self):
        """Load the selected period and join it to live in-memory readings."""
        if not self.cfg.backend.enabled:
            return
        try:
            points = fetch_temperature_trend(
                self.cfg.backend,
                self.trend_history_hours,
                self.TREND_API_LIMIT,
            )
            if points is None:
                return
            if threading.current_thread() is threading.main_thread():
                self._merge_temperature_history(points)
            else:
                self._post_to_ui(
                    lambda rows=points: self._merge_temperature_history(rows),
                )
        except Exception as exc:
            _file_log.warning("backend temperature trend sync failed: %s", exc)

    def _merge_temperature_history(self, points: list[dict]) -> None:
        cutoff = datetime.now() - timedelta(days=self.TREND_HISTORY_DAYS)
        self.temperature_history = merge_temperature_points(
            self.temperature_history,
            points,
            cutoff,
        )
        if self.temperature_history:
            self._last_history_capture = self.temperature_history[-1][0]
        self._draw_status_gauge()
        self._draw_temperature_trend()

    def _sync_events_from_backend(self):
        """GET /api/alerts 로 영구 알람 이벤트 목록을 가져와 self.events와 병합."""
        if not self.cfg.backend.enabled:
            return
        try:
            alerts = fetch_alerts(self.cfg.backend, self.alert_history_hours)
            if alerts is None:
                return
            if threading.current_thread() is threading.main_thread():
                self._merge_backend_alerts(alerts)
            else:
                self._post_to_ui(lambda rows=alerts: self._merge_backend_alerts(rows))
        except Exception as exc:
            _file_log.warning("backend alert sync failed: %s", exc)

    def _merge_backend_alerts(self, alerts: list[dict]) -> None:
        merge_backend_alerts(self.events, alerts)
        self._render_alert_cards()

    def _acknowledge_event_backend(self, event: dict):
        """이벤트 확인 처리 → PATCH /api/alerts/{id} 호출."""
        backend_id = event.get("backend_id")
        if not backend_id or not self.cfg.backend.enabled:
            return
        event_id = event["id"]

        def work():
            success, acknowledged_at, detail = acknowledge_alert(
                self.cfg.backend,
                backend_id,
            )
            self._post_to_ui(
                lambda: self._finish_backend_ack(
                    event_id,
                    success,
                    acknowledged_at,
                    detail,
                ),
            )

        threading.Thread(target=work, daemon=True).start()

    def _finish_backend_ack(
        self,
        event_id: str,
        success: bool,
        acknowledged_at,
        detail: str,
    ) -> None:
        event = find_event(self.events, event_id)
        if event is None:
            return
        event["ack_pending"] = False
        if success:
            mark_event_acknowledged(event, acknowledged_at)
            self._add_operating_log(
                "알림",
                "성공",
                f"{event['asset']} · {event['temp']:.1f}°C",
            )
        else:
            self._add_operating_log(
                "알림",
                "실패",
                detail or f"alert_id={event.get('backend_id')}",
            )
        self._render_alert_cards()

    # ── Shutdown ─────────────────────────────────────────────────

    def open_settings(self):
        if self.settings_dialog:
            try:
                if self.settings_dialog.win.winfo_exists():
                    self.settings_button.configure(style="Active.Action.TButton")
                    self.settings_dialog.win.deiconify()
                    self.settings_dialog.win.lift()
                    self.settings_dialog.win.focus_force()
                    return
            except tk.TclError:
                pass
            self.settings_dialog = None
        self.settings_dialog = SettingsDialog(self)
        self.settings_button.configure(style="Active.Action.TButton")

    def apply_saved_settings_immediately(self):
        """Apply saved thresholds and runtime settings without waiting for the timer."""
        self._draw_status_gauge()
        self._draw_temperature_trend()
        self._schedule_refresh(self.REFRESH_SECONDS * 1000)
        self._schedule_analysis()
        self._check_connection_async()

    def on_close(self):
        if self.lifecycle != "running":
            return
        self.lifecycle = "closing"
        self._add_operating_log("프로그램", "시작", "running → closing")
        self._set_system_state("종료 중", COLORS["orange"])
        if self.timer_id:
            self.root.after_cancel(self.timer_id)
            self.timer_id = None
        self._cancel_connection_retry()
        if self._ui_dispatch_timer:
            try:
                self.root.after_cancel(self._ui_dispatch_timer)
            except tk.TclError:
                pass
            self._ui_dispatch_timer = None
        self._discard_ui_callbacks()
        self._stop_gige_probe()
        if self._gige_stop_wait_timer:
            try:
                self.root.after_cancel(self._gige_stop_wait_timer)
            except tk.TclError:
                pass
            self._gige_stop_wait_timer = None
        gige_reader = self._stopping_gige_reader
        capture = self.capture or self._stopping_capture
        self.capture = None
        self.monitoring = False
        if capture is not None:
            capture.request_stop()
        # Cancel queued disk/backend work.  Active requests are daemon workers,
        # but no longer get access to the Tk interpreter through the UI queue.
        self._analysis_executor.shutdown(wait=False, cancel_futures=True)
        self._maintenance_executor.shutdown(wait=False, cancel_futures=True)

        def finish_close() -> None:
            if capture is not None and not capture.wait_stopped(timeout=0):
                try:
                    self.root.after(100, finish_close)
                except tk.TclError:
                    pass
                return
            if gige_reader is not None and not gige_reader.wait_stopped(timeout=0):
                try:
                    self.root.after(100, finish_close)
                except tk.TclError:
                    pass
                return
            if self._stopping_gige_reader is gige_reader:
                self._stopping_gige_reader = None
            self.lifecycle = "closed"
            _file_log.info("dashboard lifecycle closing → closed")
            try:
                self.root.destroy()
            except tk.TclError:
                pass

        finish_close()


STARTUP_ERROR_TITLE = "ThermoGuard 대시보드"


def _dashboard_lock_path() -> Path:
    """Return the single-instance lock for this launch.

    Factory installs share the root-provisioned host lock.  A development
    checkout has no ``/run/thermoguard``, so it uses a per-account lock.
    """
    if factory_mode_enabled():
        return default_lock_path()
    return development_lock_path()


def _show_startup_error(message: str) -> None:
    """Tell the operator why no dashboard window opened."""
    print(message, file=sys.stderr)
    try:
        root = tk.Tk()
    except tk.TclError:
        return
    root.withdraw()
    messagebox.showwarning(STARTUP_ERROR_TITLE, message, parent=root)
    root.destroy()


def _run_dashboard() -> None:
    # The runtime scope lives inside the instance lock, so in factory mode
    # CaptureSession only accepts camera I/O from the dashboard holding it.
    with dashboard_runtime_scope():
        root = tk.Tk()
        app = ProductDashboard(root)
        root.protocol("WM_DELETE_WINDOW", app.on_close)
        try:
            root.mainloop()
        finally:
            if getattr(app, "lifecycle", "closed") == "running":
                app.on_close()


def main() -> int:
    """Run the dashboard unless another instance already holds the lock."""
    lock = DashboardInstanceLock(_dashboard_lock_path())
    try:
        lock.acquire()
    except DashboardAlreadyRunningError as exc:
        _file_log.warning("dashboard start refused: %s", exc)
        _show_startup_error(
            "대시보드가 이미 실행 중입니다.\n"
            "새로 실행하지 말고 이미 열려 있는 대시보드 창을 사용하세요."
        )
        return 1
    except DashboardLockConfigurationError as exc:
        _file_log.error("dashboard lock unavailable: %s", exc)
        _show_startup_error(
            "중복 실행 방지 잠금을 준비하지 못해 대시보드를 시작하지 않았습니다.\n\n"
            f"{exc}"
        )
        return 1
    try:
        _run_dashboard()
    finally:
        lock.release()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
