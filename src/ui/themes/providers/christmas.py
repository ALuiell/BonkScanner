"""Christmas appearance using the native theme lifecycle and visual host contract."""
from PySide6.QtGui import QImageReader
from PySide6.QtSvg import QSvgRenderer

from ui.themes.contracts import AppearanceProvider


ASSETS = frozenset((
    "skeleton", "header-tree", "templates-winter",
    "support-bauble", "top-pine", "premium-frost", "santa-sleigh", "snowball",
))
DEFAULTS = {"frame_ms": 33, "snowflakes": 48, "skeleton_max_width": 340,
            "support_read_seconds": 4}
BOUNDS = {"frame_ms": (25, 100), "snowflakes": (10, 90),
          "skeleton_max_width": (250, 500), "support_read_seconds": (4, 30)}


def validate_options(preset):
    if not ASSETS <= preset.get("assets", {}).keys():
        raise ValueError("Missing required Christmas artwork")
    parameters = preset.get("parameters", {})
    if not isinstance(parameters, dict) or parameters.keys() - DEFAULTS.keys():
        raise ValueError("Invalid Christmas parameters")
    result = {**DEFAULTS, **parameters}
    for name, value in result.items():
        low, high = BOUNDS[name]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"Invalid Christmas parameter: {name}")
    return result


class ChristmasProvider(AppearanceProvider):
    def validate_host(self):
        for name in ("header", "logo", "log_view"):
            if getattr(self.host, name) is None:
                raise ValueError(f"Missing Christmas visual anchor: {name}")
        for name in ASSETS:
            path = self.package.asset(name)
            valid = QSvgRenderer(path).isValid() if path.endswith(".svg") else QImageReader(path).canRead()
            if not valid:
                raise ValueError(f"Invalid Christmas artwork: {name}")

    def prepare(self):
        from ui.themes.providers.christmas_effects.scene import ChristmasDecorations
        from ui.themes.providers.christmas_effects.support import ChristmasFooterIcon

        with self.resources:
            self.decorations = self.resources.own(ChristmasDecorations(self.host, self.package))
            self.footer_icon = self.resources.own(ChristmasFooterIcon(self.decorations.animation, self.package))
            self.footer_height = 36

    def activate(self):
        self.decorations.set_enabled(True)

    def create_support(self, context):
        from ui.themes.providers.christmas_effects.support import ChristmasSupport

        if self.disposed:
            raise RuntimeError("Cannot create a presentation for a disposed Christmas appearance")
        return self.resources.own(ChristmasSupport(
            context, self.decorations.animation, self.package, self.host.log_view.viewport(),
        ))
