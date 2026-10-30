"""위험(Critical) 상태로 새로 진입했을 때 띄우는 비차단 팝업."""

from __future__ import annotations

from datetime import datetime
from typing import Callable

import tkinter as tk
from tkinter import ttk

POPUP_BACKGROUND = "#2a1010"


def show_critical_popup(
    root: tk.Misc,
    *,
    roi_name: str,
    current_temp: float,
    critical_temp: float,
    captured_at: datetime,
    on_closed: Callable[[], None],
) -> tk.Toplevel:
    """팝업을 메인 창 가운데 위쪽에 띄우고 창 객체를 반환한다.

    ``on_closed``는 사용자가 팝업을 닫을 때 창을 파괴하기 전에 호출된다.
    """
    win = tk.Toplevel(root)
    win.title("위험 온도 감지")
    win.configure(bg=POPUP_BACKGROUND)
    win.resizable(False, False)
    win.transient(root)
    win.attributes("-topmost", True)

    def close_popup():
        on_closed()
        try:
            win.destroy()
        except tk.TclError:
            pass

    win.protocol("WM_DELETE_WINDOW", close_popup)
    container = tk.Frame(win, bg=POPUP_BACKGROUND, padx=28, pady=24)
    container.pack(fill="both", expand=True)
    tk.Label(
        container,
        text="⚠  위험 온도 감지",
        bg=POPUP_BACKGROUND,
        fg="#ff5a5a",
        font=("맑은 고딕", 18, "bold"),
    ).pack(anchor="w")
    tk.Label(
        container,
        text=f"{roi_name}의 온도가 위험 수준에 도달했습니다.",
        bg=POPUP_BACKGROUND,
        fg="white",
        font=("맑은 고딕", 12, "bold"),
    ).pack(anchor="w", pady=(14, 12))
    details = (
        f"현재 최고온도   {current_temp:.1f}°C\n"
        f"위험 기준온도   {critical_temp:.1f}°C\n"
        f"감지 시각       {captured_at:%Y-%m-%d %H:%M:%S}"
    )
    tk.Label(
        container,
        text=details,
        justify="left",
        anchor="w",
        bg=POPUP_BACKGROUND,
        fg="#f3dddd",
        font=("맑은 고딕", 11),
    ).pack(fill="x", pady=(0, 18))
    ttk.Button(container, text="확인", command=close_popup).pack(fill="x")

    win.update_idletasks()
    x = root.winfo_rootx() + (root.winfo_width() - win.winfo_width()) // 2
    y = root.winfo_rooty() + (root.winfo_height() - win.winfo_height()) // 3
    win.geometry(f"+{max(0, x)}+{max(0, y)}")
    win.lift()
    win.focus_force()
    try:
        root.bell()
    except tk.TclError:
        pass
    return win
