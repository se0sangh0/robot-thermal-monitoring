"""Dashboard and helper tools.

Keep GUI imports lazy so non-UI tools can be used without importing Tk.
"""

__all__ = ["ProductDashboard", "dashboard_main"]


def __getattr__(name):
    if name in __all__:
        from ..ui.product_dashboard import ProductDashboard, main
        if name == "ProductDashboard":
            return ProductDashboard
        return main
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
