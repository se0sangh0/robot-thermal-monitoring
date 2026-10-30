"""대시보드 공통 색상과 ttk 스타일."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


COLORS = {
    "navy": "#101820",
    "blue": "#2475d0",
    "green": "#22b14c",
    "orange": "#f2a313",
    "red": "#ef3f3f",
    "bg": "#0d1115",
    "card": "#151b20",
    "line": "#35404a",
    "text": "#f0f4f7",
    "muted": "#a9b4bd",
    "dark": "#090d11",
    "panel": "#11171c",
}


def configure_dashboard_style() -> None:
    """대시보드와 환경설정 창이 함께 쓰는 ttk 스타일을 등록한다."""
    style = ttk.Style()
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure(
        "Treeview",
        rowheight=28,
        font=("맑은 고딕", 10),
        background=COLORS["card"],
        fieldbackground=COLORS["card"],
        foreground=COLORS["text"],
    )
    style.configure("Treeview.Heading", font=("맑은 고딕", 10, "bold"))
    style.configure("Action.TButton", font=("맑은 고딕", 10, "bold"), padding=8)
    style.configure(
        "Active.Action.TButton",
        font=("맑은 고딕", 10, "bold"),
        padding=8,
        background=COLORS["blue"],
        foreground="white",
    )
    style.map(
        "Active.Action.TButton",
        background=[("active", COLORS["blue"]), ("pressed", COLORS["blue"])],
        foreground=[("active", "white"), ("pressed", "white")],
    )
    style.configure(
        "Active.TButton",
        background=COLORS["blue"],
        foreground="white",
    )
    style.map(
        "Active.TButton",
        background=[("active", COLORS["blue"]), ("pressed", COLORS["blue"])],
        foreground=[("active", "white"), ("pressed", "white")],
    )
    style.configure("Side.TButton", font=("맑은 고딕", 11, "bold"), padding=11)
