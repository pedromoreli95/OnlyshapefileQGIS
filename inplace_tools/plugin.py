from pathlib import Path

from qgis.core import Qgis
from qgis.PyQt.QtGui import QAction, QIcon

MENU = "InPlace Tools"
ICON = str(Path(__file__).parent / "icons" / "plugin.svg")


class InPlaceTools:
    def __init__(self, iface):
        self.iface = iface
        self.actions = []
        self.dialog = None

    def initGui(self):
        win = self.iface.mainWindow()
        main = QAction(QIcon(ICON), "InPlace Tools", win)
        main.triggered.connect(self.open)
        ctx = QAction(QIcon(ICON), "InPlace Tools…", win)
        ctx.triggered.connect(self.open)
        self.iface.addPluginToVectorMenu(MENU, main)
        self.iface.addToolBarIcon(main)
        for kind in (Qgis.LayerType.Vector, Qgis.LayerType.Raster):
            self.iface.addCustomActionForLayerType(ctx, "", kind, True)
        self.actions = [main, ctx]

    def unload(self):
        main, ctx = self.actions
        self.iface.removePluginVectorMenu(MENU, main)
        self.iface.removeToolBarIcon(main)
        self.iface.removeCustomActionForLayerType(ctx)
        if self.dialog:
            self.dialog.close()
            self.dialog.deleteLater()
            self.dialog = None

    def open(self):
        from .dialog import InPlaceDialog
        if self.dialog is None:
            self.dialog = InPlaceDialog(self.iface, self.iface.mainWindow())
        self.dialog.preselect()
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
