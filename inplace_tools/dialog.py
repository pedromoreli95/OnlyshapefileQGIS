"""Janela do InPlace Tools: escolher operação → camadas → parâmetros → conferir/aplicar."""
import traceback
from pathlib import Path

from qgis.core import (Qgis, QgsApplication, QgsMessageLog, QgsProcessingFeedback, QgsProject,
                       QgsSettings, QgsVectorLayer)
from qgis.gui import (QgsCheckableComboBox, QgsDoubleSpinBox, QgsFileWidget, QgsMapLayerComboBox,
                      QgsProjectionSelectionWidget)
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFormLayout,
                                 QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                                 QListWidgetItem, QMessageBox, QProgressBar, QPushButton, QRadioButton, QSizePolicy,
                                 QSpinBox, QToolButton, QVBoxLayout, QWidget)

from . import engine
from .operations import OPS, PREDICATES, PG, LN, PT

ICONS = Path(__file__).parent / "icons"
TAG = "InPlace Tools"
STEPS = ("Validar", "Processar", "Conferir", "Backup", "Aplicar")
GEOM_NAME = {PT: "pontos", LN: "linhas", PG: "polígonos"}

QSS = """
QDialog { background: #ffffff; color: #374151; }
QLabel#title { font-size: 13pt; font-weight: 600; color: #1f2937; }
QLabel#sub, QLabel#hint { color: #6b7280; }
QLabel#sec { font-weight: 600; color: #4b5563; padding-top: 2px; }
QLabel#num { background: #4b5563; color: #fff; border-radius: 9px; font-weight: 600; }
QFrame#card { background: #f6f7f9; border: 1px solid #e6e8eb; border-radius: 10px; }
QToolButton#op { background: #ffffff; border: 1px solid #e3e5e8; border-radius: 8px;
                 padding: 5px 2px; color: #4b5563; }
QToolButton#op:hover { border-color: #b9bec5; }
QToolButton#op:checked { background: #e7e9ec; border: 1px solid #8f959d; color: #111827; font-weight: 600; }
QListWidget { background: #ffffff; border: 1px solid #e3e5e8; border-radius: 8px; padding: 2px; }
QListWidget::item { padding: 2px; }
QPushButton { background: #ffffff; border: 1px solid #d3d6db; border-radius: 7px; padding: 6px 14px; }
QPushButton:hover { background: #f3f4f6; }
QPushButton#primary { background: #4b5563; color: #ffffff; border-color: #4b5563; font-weight: 600; }
QPushButton#primary:hover { background: #374151; }
QPushButton:disabled { color: #a3a8af; background: #f3f4f6; border-color: #e5e7eb; }
QProgressBar { border: none; background: #e9ebee; border-radius: 2px; max-height: 4px; }
QProgressBar::chunk { background: #6b7280; border-radius: 2px; }
"""


def icon(name):
    return QIcon(str(ICONS / f"{name}.svg"))


def pix(state, size):
    return icon(f"st_{state}").pixmap(QSize(size, size))


def _filters(geoms):
    lf = getattr(Qgis, "LayerFilter", None)
    if lf is None:  # QGIS < 3.34
        from qgis.core import QgsMapLayerProxyModel
        lf = QgsMapLayerProxyModel.Filter
    m = {PT: lf.PointLayer, LN: lf.LineLayer, PG: lf.PolygonLayer}
    out = m[geoms[0]]
    for g in geoms[1:]:
        out = out | m[g]
    return out


class StepBoard(QFrame):
    """Grade compacta: linha ‘Geral’ (um ícone por etapa) + uma linha por camada."""

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(10, 8, 10, 8)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(3)
        self.general = []
        for c, name in enumerate(STEPS, start=1):
            box = QVBoxLayout()
            box.setSpacing(1)
            ic = QLabel()
            ic.setPixmap(pix("pending", 22))
            ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            tx = QLabel(name)
            tx.setObjectName("hint")
            tx.setAlignment(Qt.AlignmentFlag.AlignCenter)
            box.addWidget(ic)
            box.addWidget(tx)
            self.grid.addLayout(box, 0, c)
            self.general.append(ic)
        geral = QLabel("Geral")
        geral.setObjectName("sec")
        self.grid.addWidget(geral, 0, 0)
        for c in range(1, len(STEPS) + 1):
            self.grid.setColumnMinimumWidth(c, 62)
        self.grid.setColumnMinimumWidth(0, 130)
        self.grid.setColumnStretch(len(STEPS) + 1, 1)
        foot = QHBoxLayout()
        self.overall = QLabel()
        self.status = QLabel("Pronto. Use ‘Conferir’ para ver o resultado antes de aplicar.")
        self.status.setWordWrap(True)
        foot.addWidget(self.overall)
        foot.addWidget(self.status, 1)
        self.foot = foot
        self.grid.addLayout(foot, 99, 0, 1, len(STEPS) + 2)
        self.overall.setPixmap(pix("pending", 24))
        self.rows = []

    def reset(self, names):
        for row in self.rows:
            for w in row["widgets"]:
                self.grid.removeWidget(w)
                w.deleteLater()
        self.rows = []
        for r, name in enumerate(names, start=1):
            lbl = QLabel(name)
            lbl.setMaximumWidth(140)
            lbl.setToolTip(name)
            lbl.setText(lbl.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 130))
            self.grid.addWidget(lbl, r, 0)
            icons = []
            for c in range(len(STEPS)):
                ic = QLabel()
                ic.setPixmap(pix("pending", 15))
                ic.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self.grid.addWidget(ic, r, c + 1)
                icons.append(ic)
            info = QLabel("")
            info.setObjectName("hint")
            self.grid.addWidget(info, r, len(STEPS) + 1)
            self.rows.append({"states": ["pending"] * len(STEPS), "icons": icons, "info": info,
                              "widgets": [lbl, *icons, info]})
        self._refresh_general()
        self.set_overall("pending", "")

    def set(self, row, step, state, tip=""):
        r = self.rows[row]
        i = STEPS.index(step)
        r["states"][i] = state
        r["icons"][i].setPixmap(pix(state, 15))
        r["icons"][i].setToolTip(tip)
        self._refresh_general()
        QApplication.processEvents()

    def info(self, row, text, tip=""):
        self.rows[row]["info"].setText(text)
        self.rows[row]["info"].setToolTip(tip)

    def _refresh_general(self):
        for i, ic in enumerate(self.general):
            states = [r["states"][i] for r in self.rows]
            for s in ("error", "running", "warn"):
                if s in states:
                    break
            else:
                s = ("skip" if states and all(x == "skip" for x in states) else
                     "ok" if states and all(x in ("ok", "skip") for x in states) else "pending")
            ic.setPixmap(pix(s, 22))

    def set_overall(self, state, text):
        self.overall.setPixmap(pix(state, 24))
        self.status.setText(text)


class InPlaceDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.feedback = None
        self.param_widgets = {}
        self.setWindowTitle("InPlace Tools")
        self.setWindowIcon(icon("plugin"))
        self.setStyleSheet(QSS)
        self.setMinimumWidth(640)
        root = QVBoxLayout(self)
        root.setSpacing(8)

        # cabeçalho
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(icon("plugin").pixmap(QSize(34, 34)))
        titles = QVBoxLayout()
        titles.setSpacing(0)
        t = QLabel("InPlace Tools")
        t.setObjectName("title")
        s = QLabel("Processa direto na camada — sem criar camadas novas no projeto.")
        s.setObjectName("sub")
        s.setWordWrap(True)
        titles.addWidget(t)
        titles.addWidget(s)
        head.addWidget(logo)
        head.addLayout(titles, 1)
        root.addLayout(head)

        # 1. operação
        root.addLayout(self._section(1, "Operação"))
        grid = QGridLayout()
        grid.setSpacing(5)
        self.op_group = QButtonGroup(self)
        for i, op in enumerate(OPS):
            b = QToolButton()
            b.setObjectName("op")
            b.setText(op.label)
            b.setIcon(icon(op.id))
            b.setIconSize(QSize(24, 24))
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setMinimumSize(QSize(96, 58))
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setToolTip(op.hint)
            self.op_group.addButton(b, i)
            grid.addWidget(b, i // 6, i % 6)
        root.addLayout(grid)
        self.op_hint = QLabel()
        self.op_hint.setObjectName("hint")
        root.addWidget(self.op_hint)

        # 2. camadas
        root.addLayout(self._section(2, "Camadas a modificar",
                                     "marque várias para usar a mesma máscara"))
        self.layers = QListWidget()
        self.layers.setFixedHeight(92)
        self.layers.setIconSize(QSize(16, 16))
        root.addWidget(self.layers)

        # 3. parâmetros
        root.addLayout(self._section(3, "Parâmetros"))
        self.param_card = QFrame()
        self.param_card.setObjectName("card")
        self.form = QFormLayout(self.param_card)
        self.form.setContentsMargins(10, 8, 10, 8)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        root.addWidget(self.param_card)

        # 4. abrangência e segurança
        root.addLayout(self._section(4, "Abrangência e segurança"))
        card = QFrame()
        card.setObjectName("card")
        cg = QGridLayout(card)
        cg.setContentsMargins(10, 8, 10, 8)
        self.rb_all = QRadioButton("Camada inteira")
        self.rb_sel = QRadioButton("Só feições selecionadas")
        self.rb_all.setChecked(True)
        cg.addWidget(self.rb_all, 0, 0)
        cg.addWidget(self.rb_sel, 0, 1)
        settings = QgsSettings()
        self.cb_backup = QCheckBox("Backup antes de aplicar em")
        self.cb_backup.setChecked(settings.value("inplace_tools/backup", True, type=bool))
        self.backup_dir = QgsFileWidget()
        self.backup_dir.setStorageMode(QgsFileWidget.StorageMode.GetDirectory)
        self.backup_dir.setFilePath(settings.value(
            "inplace_tools/backup_dir", str(Path(QgsApplication.qgisSettingsDirPath()) / "inplace_backups")))
        cg.addWidget(self.cb_backup, 1, 0)
        cg.addWidget(self.backup_dir, 1, 1)
        self.cb_save = QCheckBox("Salvar na fonte ao concluir")
        self.cb_save.setToolTip("Desmarcado: o resultado fica no modo de edição para revisar, salvar ou desfazer (Ctrl+Z).")
        cg.addWidget(self.cb_save, 2, 0, 1, 2)
        root.addWidget(card)

        # progresso
        self.board = StepBoard()
        root.addWidget(self.board)
        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        root.addWidget(self.progress)

        # botões
        btns = QHBoxLayout()
        self.btn_close = QPushButton("Fechar")
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_check = QPushButton("Conferir")
        self.btn_apply = QPushButton("Aplicar na camada original")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.setToolTip("Os dados da(s) camada(s) marcada(s) serão modificados.")
        self.btn_cancel.setEnabled(False)
        btns.addWidget(self.btn_close)
        btns.addStretch(1)
        for b in (self.btn_cancel, self.btn_check, self.btn_apply):
            btns.addWidget(b)
        root.addLayout(btns)

        self.btn_close.clicked.connect(self.close)
        self.btn_cancel.clicked.connect(lambda: self.feedback and self.feedback.cancel())
        self.btn_check.clicked.connect(lambda: self.run(apply=False))
        self.btn_apply.clicked.connect(lambda: self.run(apply=True))
        self.op_group.idClicked.connect(self.on_op)
        self.layers.itemChanged.connect(self.on_layers_changed)
        QgsProject.instance().layersAdded.connect(self.fill_layers)
        QgsProject.instance().layersRemoved.connect(self.fill_layers)

        self.op_group.button(0).setChecked(True)
        self.fill_layers()
        self.on_op(0)

    def _section(self, n, text, hint=""):
        row = QHBoxLayout()
        num = QLabel(str(n))
        num.setObjectName("num")
        num.setFixedSize(18, 18)
        num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(text)
        lbl.setObjectName("sec")
        row.addWidget(num)
        row.addWidget(lbl)
        if hint:
            h = QLabel("· " + hint)
            h.setObjectName("hint")
            row.addWidget(h)
        row.addStretch(1)
        return row

    # ------------------------------------------------------------ estado
    @property
    def op(self):
        return OPS[self.op_group.checkedId()]

    def checked_layers(self):
        out = []
        for i in range(self.layers.count()):
            it = self.layers.item(i)
            if it.checkState() == Qt.CheckState.Checked and it.flags() & Qt.ItemFlag.ItemIsEnabled:
                lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
                if lyr:
                    out.append(lyr)
        return out

    def preselect(self):
        """Marca as camadas selecionadas no painel (ou a ativa)."""
        chosen = {l.id() for l in self.iface.layerTreeView().selectedLayers() if isinstance(l, QgsVectorLayer)}
        active = self.iface.activeLayer()
        if not chosen and isinstance(active, QgsVectorLayer):
            chosen = {active.id()}
        self.fill_layers(checked=chosen)

    def fill_layers(self, *_, checked=None):
        if checked is None:
            checked = {l.id() for l in self.checked_layers()}
        self.layers.blockSignals(True)
        self.layers.clear()
        root = QgsProject.instance().layerTreeRoot()
        for node in root.findLayers():  # ordem do painel
            lyr = node.layer()
            if not isinstance(lyr, QgsVectorLayer) or not lyr.isSpatial():
                continue
            it = QListWidgetItem(lyr.name())
            it.setData(Qt.ItemDataRole.UserRole, lyr.id())
            it.setIcon(QgsApplication.getThemeIcon(
                {PT: "/mIconPointLayer.svg", LN: "/mIconLineLayer.svg", PG: "/mIconPolygonLayer.svg"}
                .get(lyr.geometryType(), "/mIconGeometryCollectionLayer.svg")))
            it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            it.setCheckState(Qt.CheckState.Checked if lyr.id() in checked else Qt.CheckState.Unchecked)
            self.layers.addItem(it)
        self.layers.blockSignals(False)
        self.update_compat()

    def update_compat(self):
        if self.op_group.checkedId() < 0:
            return
        excluded = {w.currentLayer().id() for w in self.param_widgets.values()
                    if isinstance(w, QgsMapLayerComboBox) and w.currentLayer()}
        for i in range(self.layers.count()):
            it = self.layers.item(i)
            lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
            ok = lyr and lyr.geometryType() in self.op.geoms and lyr.id() not in excluded
            flags = it.flags()
            it.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if ok else flags & ~Qt.ItemFlag.ItemIsEnabled)
            it.setToolTip("" if ok else ("É a camada de sobreposição." if lyr and lyr.id() in excluded
                                         else f"‘{self.op.label}’ não se aplica a {GEOM_NAME.get(lyr.geometryType(), 'esta geometria') if lyr else ''}."))

    def on_op(self, idx):
        op = OPS[idx]
        self.op_hint.setText(op.hint)
        self.rb_sel.setEnabled(not op.whole_layer)
        if op.whole_layer:
            self.rb_all.setChecked(True)
        while self.form.rowCount():
            self.form.removeRow(0)
        self.param_widgets = {}
        for p in op.params:
            w = self._make_widget(p)
            self.param_widgets[p.key] = w
            self.form.addRow(p.label, w)
        if not op.params:
            self.form.addRow(QLabel("Sem parâmetros."))
        self.refresh_field_lists()
        self.update_compat()
        if hasattr(self, "board"):
            self.board.reset([])
            self.board.set_overall("pending", "Pronto. Use ‘Conferir’ para ver o resultado antes de aplicar.")

    def _make_widget(self, p):
        if p.kind == "layer":
            w = QgsMapLayerComboBox()
            w.setFilters(_filters(p.geoms))
            w.setExceptedLayerList(self.checked_layers())
            w.layerChanged.connect(self.refresh_field_lists)
            w.layerChanged.connect(self.update_compat)
            return w
        if p.kind in ("fields", "overlay_fields", "predicates"):
            w = QgsCheckableComboBox()
            w.setDefaultText("(nenhum)")
            if p.kind == "predicates":
                for i, name in enumerate(PREDICATES):
                    w.addItemWithCheckState(name, Qt.CheckState.Checked if i in p.default else Qt.CheckState.Unchecked, i)
            return w
        if p.kind == "double":
            w = QgsDoubleSpinBox()
            w.setDecimals(4)
            w.setRange(p.vmin, p.vmax)
            w.setValue(p.default)
            w.setClearValue(p.default)
            return w
        if p.kind == "int":
            w = QSpinBox()
            w.setRange(int(p.vmin), int(p.vmax))
            w.setValue(p.default)
            return w
        if p.kind == "enum":
            w = QComboBox()
            w.addItems(p.choices)
            w.setCurrentIndex(p.default)
            return w
        if p.kind == "bool":
            w = QCheckBox()
            w.setChecked(p.default)
            return w
        if p.kind == "crs":
            w = QgsProjectionSelectionWidget()
            w.setCrs(QgsProject.instance().crs())
            return w
        w = QLineEdit(p.default or "")
        return w

    def on_layers_changed(self, *_):
        for w in self.param_widgets.values():
            if isinstance(w, QgsMapLayerComboBox):
                w.setExceptedLayerList(self.checked_layers())
        self.refresh_field_lists()

    def refresh_field_lists(self, *_):
        for p in self.op.params:
            w = self.param_widgets.get(p.key)
            if p.kind == "fields":
                lyrs = self.checked_layers()
                names = [n for n in lyrs[0].fields().names() if all(l.fields().indexOf(n) >= 0 for l in lyrs[1:])] if lyrs else []
            elif p.kind == "overlay_fields":
                ov = next((x.currentLayer() for x in self.param_widgets.values() if isinstance(x, QgsMapLayerComboBox)), None)
                names = ov.fields().names() if ov else []
            else:
                continue
            keep = set(w.checkedItems())
            w.clear()
            for n in names:
                w.addItemWithCheckState(n, Qt.CheckState.Checked if n in keep else Qt.CheckState.Unchecked, n)

    def values(self):
        vals = {}
        for p in self.op.params:
            w = self.param_widgets[p.key]
            vals[p.key] = {
                "layer": lambda: w.currentLayer(),
                "fields": lambda: list(w.checkedItems()),
                "overlay_fields": lambda: list(w.checkedItems()),
                "predicates": lambda: [int(x) for x in w.checkedItemsData()] or [0],
                "double": lambda: w.value(),
                "int": lambda: w.value(),
                "enum": lambda: w.currentIndex(),
                "bool": lambda: w.isChecked(),
                "crs": lambda: w.crs(),
                "text": lambda: w.text(),
            }[p.kind]()
        return vals

    # ------------------------------------------------------------ execução
    def _busy(self, busy):
        for w in (self.btn_check, self.btn_apply, self.btn_close, self.layers, self.param_card):
            w.setEnabled(not busy)
        for b in self.op_group.buttons():
            b.setEnabled(not busy)
        self.btn_cancel.setEnabled(busy)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor) if busy else QApplication.restoreOverrideCursor()

    def run(self, apply):
        layers = self.checked_layers()
        if not layers:
            self.iface.messageBar().pushMessage(TAG, "Marque ao menos uma camada a modificar.", Qgis.MessageLevel.Warning, 4)
            return
        op, vals = self.op, self.values()
        selected_only, save = self.rb_sel.isChecked(), self.cb_save.isChecked()
        s = QgsSettings()
        s.setValue("inplace_tools/backup", self.cb_backup.isChecked())
        s.setValue("inplace_tools/backup_dir", self.backup_dir.filePath())

        self.board.reset([l.name() for l in layers])
        self.board.set_overall("running", f"{op.label}: processando {len(layers)} camada(s)…")
        self._busy(True)
        self.feedback = QgsProcessingFeedback()
        self.feedback.progressChanged.connect(lambda v: (self.progress.setValue(int(v)), QApplication.processEvents()))
        plans = {}
        try:
            # ponytail: roda na thread da interface (o Cancelar funciona entre etapas/progresso); QgsTask se travar em bases enormes
            for row, lyr in enumerate(layers):
                plans[row] = self._dry_run(row, lyr, op, vals, selected_only, save)
            if apply:
                self._apply_all(layers, plans, op, save)
            else:
                for row in plans:
                    for st in ("Backup", "Aplicar"):
                        self.board.set(row, st, "skip")
        finally:
            self._busy(False)
            self.progress.setValue(0)
        self._finish(layers, plans, apply)

    def _step(self, row, step, fn):
        self.board.set(row, step, "running")
        try:
            return fn()
        except Exception as e:
            msg = str(e) if isinstance(e, engine.InPlaceError) else f"Erro inesperado: {e}"
            if not isinstance(e, engine.InPlaceError):
                QgsMessageLog.logMessage(traceback.format_exc(), TAG, Qgis.MessageLevel.Critical)
            self.board.set(row, step, "error", msg)
            self.board.info(row, msg, msg)
            for st in STEPS[STEPS.index(step) + 1:]:
                self.board.set(row, st, "skip")
            raise _Stop

    def _dry_run(self, row, lyr, op, vals, selected_only, save):
        try:
            warns = self._step(row, "Validar", lambda: engine.validate(lyr, op, vals, selected_only, save))
            self.board.set(row, "Validar", "warn" if warns else "ok", "\n".join(warns))
            out, fids = self._step(row, "Processar", lambda: self._process(lyr, op, vals, selected_only))
            self.board.set(row, "Processar", "ok")
            plan = self._step(row, "Conferir", lambda: engine.make_plan(lyr, op, vals, fids, out, selected_only))
            plan.warnings = warns + plan.warnings
            self.board.set(row, "Conferir", "warn" if plan.warnings or plan.risky else "ok", "\n".join(plan.warnings))
            self.board.info(row, plan.summary(), "\n".join(plan.warnings))
            return plan
        except _Stop:
            return None

    def _process(self, lyr, op, vals, selected_only):
        mem, fids = engine.prepare(lyr, selected_only)
        return engine.process(op, vals, mem, self.feedback), fids

    def _apply_all(self, layers, plans, op, save):
        ready = {r: p for r, p in plans.items() if p}
        if not ready:
            return
        if save or any(p.risky for p in ready.values()):
            text = ("As seguintes alterações serão aplicadas nas camadas originais:\n\n" + "\n".join(
                f"• {layers[r].name()}: {p.summary()}" + "".join(f"\n    ⚠ {w}" for w in p.warnings)
                for r, p in ready.items()))
            if save:
                text += "\n\nAs alterações serão GRAVADAS na fonte de dados."
            if QMessageBox.question(self, "Confirmar aplicação", text) != QMessageBox.StandardButton.Yes:
                for r in ready:
                    self.board.set(r, "Backup", "skip")
                    self.board.set(r, "Aplicar", "skip", "Cancelado pelo usuário.")
                return
        for r, plan in ready.items():
            lyr = layers[r]
            try:
                if self.cb_backup.isChecked():
                    path = self._step(r, "Backup", lambda: engine.backup(lyr, self.backup_dir.filePath()))
                    self.board.set(r, "Backup", "ok", path)
                    QgsMessageLog.logMessage(f"Backup de {lyr.name()}: {path}", TAG, Qgis.MessageLevel.Info)
                else:
                    self.board.set(r, "Backup", "skip", "Backup desativado.")
                msg = self._step(r, "Aplicar", lambda: engine.apply(lyr, plan, op.label, save))
                self.board.set(r, "Aplicar", "ok", msg)
                self.board.info(r, plan.summary(), msg)
            except _Stop:
                pass

    def _finish(self, layers, plans, apply):
        states = [row["states"] for row in self.board.rows]
        errors = sum("error" in s for s in states)
        warns = sum("warn" in s for s in states)
        n = len(layers)
        if apply:
            done = sum(s[-1] == "ok" for s in states)
            text = f"{done} de {n} camada(s) atualizada(s)."
            if done and not self.cb_save.isChecked():
                text += " Revise e salve no modo de edição."
        else:
            text = f"Conferência de {n} camada(s) concluída. Nada foi alterado."
        if errors:
            text += f" {errors} com erro (passe o mouse no ícone vermelho)."
        state = "error" if errors == n else "warn" if errors or (warns and not apply) else "ok"
        self.board.set_overall(state, text)
        level = {"ok": Qgis.MessageLevel.Success, "warn": Qgis.MessageLevel.Warning,
                 "error": Qgis.MessageLevel.Critical}[state]
        self.iface.messageBar().pushMessage(TAG, text, level, 6)

    def closeEvent(self, e):
        if self.feedback:
            self.feedback.cancel()
        super().closeEvent(e)


class _Stop(Exception):
    pass
