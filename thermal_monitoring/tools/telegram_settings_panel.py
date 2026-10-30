"""환경설정 '알림 전송 설정' 탭: Telegram 로그인과 알림 전송 켜기/끄기."""

from __future__ import annotations

import threading
from typing import Optional

import tkinter as tk
from tkinter import messagebox, ttk

from .dashboard_theme import COLORS

HELP_TEXT_COLOR = "#59636d"


def _notifier():
    # 기존 환경설정 창과 같이 탭을 열 때 notifier를 불러온다.
    from ..analysis import notifier

    return notifier


class TelegramSettingsPanel:
    """Telegram Bot 로그인 창, 연결 상태 표시와 전송 토글 버튼을 관리한다."""

    def __init__(self, parent, *, dialog_window: tk.Toplevel, dashboard):
        self.win = dialog_window
        self.d = dashboard
        settings = _notifier().get_settings()
        self.login_running = False
        self.login_window: Optional[tk.Toplevel] = None
        self.token = tk.StringVar(value=settings["bot_token"])
        self.chat_id = tk.StringVar(value=settings["chat_id"])
        self._build(parent)
        self.refresh_controls()

    def _build(self, parent):
        ttk.Label(
            parent,
            text="Telegram 알림",
            font=("맑은 고딕", 13, "bold"),
        ).pack(anchor="w", pady=(0, 5))
        ttk.Label(
            parent,
            text="위험(Critical) 알람 발생 시 등록된 Telegram 채팅으로 알림을 전송합니다.",
            foreground=HELP_TEXT_COLOR,
        ).pack(anchor="w", pady=(0, 14))

        state_box = ttk.LabelFrame(parent, text="연결 상태", padding=16)
        state_box.pack(fill="x")
        self.status_label = ttk.Label(
            state_box,
            font=("맑은 고딕", 11, "bold"),
        )
        self.status_label.pack(anchor="w")

        controls = ttk.Frame(state_box)
        controls.pack(fill="x", pady=(14, 0))
        self.login_button = ttk.Button(
            controls,
            text="로그인",
            style="Action.TButton",
            command=self.open_login_window,
        )
        self.login_button.pack(side="left", padx=(0, 6))
        self.logout_button = ttk.Button(
            controls,
            text="로그아웃",
            command=self.logout,
        )
        self.logout_button.pack(side="left")
        self.toggle_button = tk.Button(
            controls,
            command=self.toggle_delivery,
            relief="flat",
            bd=0,
            padx=18,
            pady=9,
            cursor="hand2",
            font=("맑은 고딕", 10, "bold"),
        )
        self.toggle_button.pack(side="right")
        ttk.Label(
            parent,
            text="로그인을 누르면 별도 창에서 Bot Token과 Chat ID를 입력할 수 있습니다.\n"
                 "로그인 정보는 이 PC의 보호된 dashboard 환경 파일에만 저장되며 Git에는 업로드되지 않습니다.",
            foreground=HELP_TEXT_COLOR,
            justify="left",
        ).pack(anchor="w", pady=(12, 0))

    # ── 로그인 창 ─────────────────────────────────────────────

    def open_login_window(self):
        if self.login_window:
            try:
                if self.login_window.winfo_exists():
                    self.login_window.deiconify()
                    self.login_window.lift()
                    self.login_window.focus_force()
                    return
            except tk.TclError:
                pass
            self.login_window = None

        win = tk.Toplevel(self.win, name="telegram_login")
        win.title("Telegram 로그인")
        win.geometry("500x285")
        win.resizable(False, False)
        win.transient(self.win)
        win.grab_set()
        win.protocol("WM_DELETE_WINDOW", self.close_login_window)
        self.login_window = win
        self.login_button.configure(style="Active.Action.TButton")

        content = ttk.Frame(win, padding=20)
        content.pack(fill="both", expand=True)
        ttk.Label(
            content,
            text="Telegram Bot 연결",
            font=("맑은 고딕", 13, "bold"),
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 4))
        ttk.Label(
            content,
            text="BotFather에서 발급받은 Token과 알림을 받을 Chat ID를 입력하세요.",
            foreground=HELP_TEXT_COLOR,
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 14))
        ttk.Label(content, text="Bot Token", width=12).grid(
            row=2, column=0, sticky="w", padx=(0, 10), pady=7,
        )
        self.token_entry = ttk.Entry(
            content,
            textvariable=self.token,
            show="●",
        )
        self.token_entry.grid(row=2, column=1, sticky="ew", pady=7)
        ttk.Label(content, text="Chat ID", width=12).grid(
            row=3, column=0, sticky="w", padx=(0, 10), pady=7,
        )
        ttk.Entry(content, textvariable=self.chat_id).grid(
            row=3, column=1, sticky="ew", pady=7,
        )
        content.columnconfigure(1, weight=1)

        self.login_status_label = ttk.Label(
            content,
            text="",
            foreground=COLORS["orange"],
        )
        self.login_status_label.grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(8, 4),
        )
        buttons = ttk.Frame(content)
        buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(6, 0))
        ttk.Button(
            buttons,
            text="취소",
            command=self.close_login_window,
        ).pack(side="right", padx=(6, 0))
        self.login_submit_button = ttk.Button(
            buttons,
            text="로그인",
            style="Action.TButton",
            command=self.login,
        )
        self.login_submit_button.pack(side="right")
        self.token_entry.focus_set()

    def close_login_window(self):
        if self.login_running:
            return
        win = self.login_window
        self.login_window = None
        self.login_button.configure(style="Action.TButton")
        if win:
            try:
                if win.winfo_exists():
                    win.grab_release()
                    win.destroy()
            except tk.TclError:
                pass

    def close_for_dialog(self) -> bool:
        """환경설정 창을 닫기 전에 호출한다. 연결 확인 중이면 False를 반환한다."""
        if self.login_window:
            if self.login_running:
                return False
            self.close_login_window()
        return True

    def _login_window_exists(self) -> bool:
        return bool(self.login_window and self.login_window.winfo_exists())

    # ── 상태 표시 ─────────────────────────────────────────────

    def refresh_controls(self):
        settings = _notifier().get_settings()
        configured = settings["configured"]
        enabled = settings["enabled"] and configured
        if not configured:
            status_text = "● 미로그인"
            status_color = COLORS["red"]
        elif enabled:
            status_text = "● 연결됨 · 알림 전송 활성화"
            status_color = COLORS["green"]
        else:
            status_text = "● 연결됨 · 알림 전송 비활성화"
            status_color = COLORS["orange"]
        self.status_label.configure(text=status_text, foreground=status_color)

        if enabled:
            self.toggle_button.configure(
                text="알림 전송 비활성화",
                bg=COLORS["green"],
                fg="white",
                activebackground=COLORS["green"],
                activeforeground="white",
            )
        else:
            self.toggle_button.configure(
                text="알림 전송 활성화",
                bg="#c9ced3",
                fg="#20252a",
                activebackground="#b8bec4",
                activeforeground="#20252a",
            )
        if configured:
            control_state = "normal"
        else:
            control_state = "disabled"
        self.toggle_button.configure(state=control_state)
        self.logout_button.configure(state=control_state)

    # ── 로그인 / 로그아웃 / 전송 토글 ─────────────────────────

    def login(self):
        if self.login_running:
            return
        token = self.token.get().strip()
        chat_id = self.chat_id.get().strip()
        if not token or not chat_id:
            messagebox.showwarning(
                "Telegram 로그인",
                "Bot Token과 Chat ID를 모두 입력하세요.",
                parent=self.login_window or self.win,
            )
            return

        self.login_running = True
        self.login_submit_button.configure(
            text="연결 확인 중...",
            state="disabled",
        )
        self.login_status_label.configure(
            text="Telegram 서버와 연결을 확인하고 있습니다.",
            foreground=COLORS["orange"],
        )

        def work():
            result = _notifier().test_connection(token, chat_id)
            # Worker threads must not inspect a Tk widget or call ``after``:
            # the dashboard may be closing while a network request returns.
            self.d._post_to_ui(
                lambda: self._finish_login(token, chat_id, result),
            )

        threading.Thread(target=work, daemon=True).start()

    def _finish_login(self, token, chat_id, result):
        self.login_running = False
        if self._login_window_exists():
            self.login_submit_button.configure(text="로그인", state="normal")
        connected, detail = result
        if connected:
            _notifier().configure(token, chat_id, enabled=False, persist=True)
            self.d._add_operating_log("Telegram", "성공", detail)
            self.refresh_controls()
            self.close_login_window()
            messagebox.showinfo(
                "Telegram 로그인",
                f"{detail}\n\n알림 전송 버튼을 활성화하면 위험(Critical) 알림을 받을 수 있습니다.",
                parent=self.win,
            )
            return
        if self._login_window_exists():
            self.login_status_label.configure(
                text=detail,
                foreground=COLORS["red"],
            )
        self.d._add_operating_log("Telegram", "실패", detail)

    def logout(self):
        if not messagebox.askyesno(
            "Telegram 로그아웃",
            "저장된 Bot Token과 Chat ID를 이 PC에서 삭제하시겠습니까?",
            parent=self.win,
        ):
            return
        _notifier().logout(persist=True)
        self.token.set("")
        self.chat_id.set("")
        self.d._add_operating_log("Telegram", "성공", "로컬 로그인 정보 삭제")
        self.refresh_controls()

    def toggle_delivery(self):
        notifier = _notifier()
        settings = notifier.get_settings()
        try:
            notifier.set_enabled(not settings["enabled"], persist=True)
        except RuntimeError as exc:
            messagebox.showwarning("알림 전송 설정", str(exc), parent=self.win)
            return
        self.d._add_operating_log(
            "Telegram",
            "성공",
            "자동 위험(Critical) 알림 전송",
        )
        self.refresh_controls()
