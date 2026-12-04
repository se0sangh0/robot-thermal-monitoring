"""Exercise the same Pillow-to-Tk pixel transfer used by the dashboard icons."""

import tkinter as tk

from PIL import Image, ImageTk, __version__ as pillow_version


def check_imagetk():
    root = tk.Tk()
    try:
        root.withdraw()
        tcl_version = root.tk.call("info", "patchlevel")
        tk_version = root.tk.call("package", "provide", "Tk")
        print(f"Tcl {tcl_version}, Tk {tk_version}, Pillow {pillow_version}", flush=True)

        rgb = (19, 91, 173)
        tile = Image.new("RGBA", (1, 1), (*rgb, 255))
        photo = ImageTk.PhotoImage(tile, master=root)
        actual = root.tk.call(str(photo), "get", 0, 0)
        if actual != rgb:
            raise RuntimeError(f"ImageTk pixel mismatch: expected {rgb}, got {actual!r}")
        print(f"ImageTk pixel readback: {actual}")
    finally:
        root.destroy()


if __name__ == "__main__":
    check_imagetk()
