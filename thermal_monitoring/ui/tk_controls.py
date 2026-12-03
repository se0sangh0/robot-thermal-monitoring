"""대시보드와 이미지 대화상자의 공통 컨트롤."""

from math import ceil, cos, pi, sin
from tkinter import font as tkfont, ttk

from PIL import Image, ImageDraw, ImageTk


BUTTON_FONT = ("맑은 고딕", 10, "bold")
STATUS_FONT = ("맑은 고딕", 11, "bold")
ALERT_TITLE_FONT = ("맑은 고딕", 18, "bold")
BUTTON_PADDING = (10, 6)
BUTTON_GAP = 6
ICON_GAP = "3p"


def _icon_mask(shape):
    """96×96 마스크에서 도형을 그린 뒤 실제 글자 크기로 축소한다."""
    mask = Image.new("L", (96, 96))
    draw = ImageDraw.Draw(mask)
    if shape == "start":
        draw.polygon([(12, 0), (91, 48), (12, 95)], fill=255)
    elif shape == "stop":
        draw.rectangle((1, 0, 94, 95), fill=255)
    elif shape == "status":
        draw.ellipse((0, 0, 95, 95), fill=255)
    elif shape == "refresh":
        draw.arc((1, 0, 93, 95), 35, 320, fill=255, width=15)
        draw.polygon([(57, 35), (92, 39), (90, 4)], fill=255)
    elif shape == "log":
        draw.rounded_rectangle((3, 0, 92, 95), radius=7, outline=255, width=10)
        for y in (25, 47, 69):
            draw.line((23, y, 72, y), fill=255, width=8)
    elif shape == "settings":
        teeth = []
        for tooth in range(8):
            for offset, radius in ((-.5, 34), (-.24, 47), (.24, 47), (.5, 34)):
                angle = (tooth + offset) * pi / 4
                teeth.append((47.5 + radius * cos(angle), 47.5 + radius * sin(angle)))
        draw.polygon(teeth, fill=255)
        draw.ellipse((31, 31, 64, 64), fill=0)
    elif shape == "warning":
        draw.polygon([(48, 0), (95, 95), (0, 95)], fill=255)
        draw.line((48, 31, 48, 60), fill=0, width=11)
        draw.ellipse((42, 70, 54, 82), fill=0)
    else:
        raise ValueError(shape)
    return mask


def icon_image(widget, shape, font, color):
    """위젯이 살아 있는 동안 해당 글꼴·배율·전경색의 이미지를 보관한다."""
    if not hasattr(widget, "_icon_images"):
        widget._icon_images = {}
    key = (shape, str(font), str(color), widget.tk.call("tk", "scaling"))
    if key not in widget._icon_images:
        face = tkfont.Font(root=widget, font=font)
        points = face.actual("size")
        em = ceil(widget.winfo_fpixels(f"{points}p")) if points > 0 else -points
        ascent = face.metrics("ascent")
        size = max(1, min(ascent, em))
        # Tk는 이미지와 행 상자의 중앙을 맞춘다. 한글의 잉크 중심은 그보다 조금 아래다.
        top = max(0, min(ascent - size, round(widget.winfo_fpixels("2p"))))
        alpha = Image.new("L", (size, size + top))
        resample = getattr(Image, "Resampling", Image).LANCZOS
        alpha.paste(_icon_mask(shape).resize((size, size), resample), (0, top))
        rgb = tuple(channel // 257 for channel in widget.winfo_rgb(color))
        icon = Image.new("RGBA", alpha.size, rgb)
        icon.putalpha(alpha)
        widget._icon_images[key] = ImageTk.PhotoImage(icon, master=widget)
    return widget._icon_images[key]


def action_images(parent, shape):
    """ttk가 버튼 상태에 맞춰 글자와 같은 색의 아이콘을 선택한다."""
    style = ttk.Style(parent)
    style_name = "Action.TButton"
    font = style.lookup(style_name, "font")
    normal = style.lookup(style_name, "foreground")
    images = [icon_image(parent, shape, font, normal)]
    for state in ("disabled", "selected", "pressed", "active"):
        color = style.lookup(style_name, "foreground", (state,))
        if color != normal:
            images.extend((state, icon_image(parent, shape, font, color)))
    return tuple(images)


def icon_label(parent, **options):
    ttk.Style(parent).configure("Icon.TLabel", space=ICON_GAP)
    return ttk.Label(parent, style="Icon.TLabel", compound="left", **options)


def grid_button_row(parent, buttons):
    """같은 줄의 버튼은 가장 긴 문구를 기준으로 폭과 높이를 맞춘다."""
    for column, button in enumerate(buttons):
        parent.columnconfigure(column, weight=1, uniform="buttons")
        button.grid(row=0, column=column, sticky="nsew", padx=BUTTON_GAP // 2)


def wrap_to_width(label):
    """가로로 늘어나는 라벨 안에서 문구를 줄바꿈한다."""
    label.configure(wraplength=320)
    label.bind("<Configure>", lambda event: label.configure(wraplength=max(1, event.width - 4)))
