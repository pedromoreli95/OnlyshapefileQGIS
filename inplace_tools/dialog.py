"""Janela do InPlace Tools: escolher operação → camadas → parâmetros → conferir/aplicar."""
import re
import traceback
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from qgis.core import (Qgis, QgsApplication, QgsMessageLog, QgsProcessingFeedback, QgsProject,
                       QgsSettings, QgsVectorLayer)
from qgis.gui import (QgsCheckableComboBox, QgsDoubleSpinBox, QgsFileWidget, QgsFilterLineEdit, QgsMapLayerComboBox,
                      QgsProjectionSelectionWidget)
from qgis.PyQt.QtCore import QSize, Qt
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (QApplication, QButtonGroup, QStyledItemDelegate, QCheckBox, QComboBox, QDialog, QFormLayout,
                                 QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                                 QListWidgetItem, QMessageBox, QPushButton, QRadioButton, QSizePolicy,
                                 QSpinBox, QToolButton, QVBoxLayout, QWidget)

from . import engine
from .operations import OPS, PREDICATES, THEME_ICONS, PG, LN, PT

ICONS = Path(__file__).parent / "icons"
TAG = "InPlace Tools"
STEPS = ("Validar", "Processar", "Conferir", "Backup", "Aplicar")
GEOM_NAME = {PT: "pontos", LN: "linhas", PG: "polígonos"}

QSS = """
* { font-family: Arial; font-size: 9pt; color: #000000; }
QDialog { background: #ffffff; }
QLabel#hint { font-size: 8pt; }
QLabel#sec { font-size: 10pt; font-weight: bold; }
QLabel#num { background: #e4e6e9; border-radius: 10px; font-weight: bold; }
QFrame#card { background: #f5f6f7; border: 1px solid #e1e3e6; border-radius: 10px; }
QFrame#card QLabel { background: transparent; }

QToolButton#op { background: #ffffff; border: 1px solid #dcdfe3; border-radius: 8px; padding: 6px 2px 4px 2px; min-height: 46px; }
QToolButton#op:hover { background: #fafafa; border-color: #a9aeb5; }
QToolButton#op:checked { background: #e4e6e9; border: 1px solid #6b7280; font-weight: bold; }

QListWidget { background: #ffffff; border: 1px solid #d4d7dc; border-radius: 6px; padding: 3px; outline: 0; }
QListWidget::item { padding: 3px 4px; border-radius: 4px; }
QListWidget::item:hover { background: #f3f4f6; }
QListWidget::item:selected { background: #e4e6e9; }

QLineEdit, QComboBox, QAbstractSpinBox {
    background: #ffffff; border: 1px solid #d4d7dc; border-radius: 6px;
    min-height: 24px; padding: 0 8px; selection-background-color: #d4d7dc; selection-color: #000000; }
QLineEdit:focus, QComboBox:focus, QAbstractSpinBox:focus { border-color: #6b7280; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow { image: url(@ICONS@/chev_down.svg); width: 10px; height: 10px; }
QComboBox QAbstractItemView { background: #ffffff; border: 1px solid #d4d7dc; selection-background-color: #e4e6e9; }
QAbstractSpinBox { padding-right: 22px; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button {
    subcontrol-origin: border; width: 20px; border: none; background: transparent; }
QAbstractSpinBox::up-button { subcontrol-position: top right; }
QAbstractSpinBox::down-button { subcontrol-position: bottom right; }
QAbstractSpinBox::up-arrow { image: url(@ICONS@/chev_up.svg); width: 9px; height: 9px; }
QAbstractSpinBox::down-arrow { image: url(@ICONS@/chev_down.svg); width: 9px; height: 9px; }

QPushButton { background: #ffffff; border: 1px solid #cfd3d8; border-radius: 7px; padding: 0 16px; min-height: 30px; }
QPushButton:hover { background: #f3f4f6; }
QPushButton#primary { background: #e4e6e9; border: 1px solid #6b7280; font-weight: bold; }
QPushButton#primary:hover { background: #d9dce0; }
QPushButton:disabled { background: #f5f6f7; border-color: #e5e7eb; }
QToolButton { background: #ffffff; border: 1px solid #d4d7dc; border-radius: 6px; min-height: 24px; min-width: 24px; }
QToolButton:hover { background: #f3f4f6; }
QProgressBar { border: none; background: #eceef0; border-radius: 2px; max-height: 4px; }
QProgressBar::chunk { background: #6b7280; border-radius: 2px; }
""".replace("@ICONS@", ICONS.as_posix())


def icon(name):
    return QIcon(str(ICONS / f"{name}.svg"))


def op_icon(op):
    """Ícone nativo do QGIS: o do algoritmo na Caixa de Ferramentas, ou do tema quando ele só tem o genérico."""
    if op.id in THEME_ICONS:
        return QgsApplication.getThemeIcon(THEME_ICONS[op.id])
    alg = QgsApplication.processingRegistry().algorithmById(op.alg)
    return alg.icon() if alg else QgsApplication.getThemeIcon("/processingAlgorithm.svg")


def aggregate(states):
    for s in ("error", "running", "warn"):
        if s in states:
            return s
    return ("skip" if states and all(x == "skip" for x in states) else
            "ok" if states and all(x in ("ok", "skip") for x in states) else "pending")


STATE_ROLE = Qt.ItemDataRole.UserRole + 1


class StateDelegate(QStyledItemDelegate):
    """Desenha o ícone de estado da camada à direita do nome, na lista da etapa 2."""

    def paint(self, painter, option, index):
        super().paint(painter, option, index)
        state = index.data(STATE_ROLE)
        if state:
            r = option.rect
            painter.drawPixmap(r.right() - 22, r.center().y() - 8, pix(state, 16))


def _norm(text):
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c))


def name_matches(query, name):
    """Cada palavra da busca precisa aparecer no nome (sem acento/maiúscula) ou ser parecida com uma palavra dele."""
    name = _norm(name)
    words = re.findall(r"\w+", name)
    for q in _norm(query).split():
        if q not in name and not any(SequenceMatcher(None, q, w).ratio() >= 0.75 for w in words):
            return False
    return True


def search_box():
    w = QgsFilterLineEdit()
    w.setPlaceholderText("Buscar camada…")
    w.setShowSearchIcon(True)
    return w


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
        self.grid.setContentsMargins(12, 10, 12, 10)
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
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.grid.addWidget(self.status, 99, 0, 1, len(STEPS) + 2)
        self.rows = []
        self.on_row = None  # callback(linha, estado, dica)

    def reset(self, names):
        for row in self.rows:
            for w in row["widgets"]:
                self.grid.removeWidget(w)
                w.hide()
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
        self.status.setText("")

    def set(self, row, step, state, tip=""):
        r = self.rows[row]
        i = STEPS.index(step)
        r["states"][i] = state
        r["icons"][i].setPixmap(pix(state, 15))
        r["icons"][i].setToolTip(tip)
        self._refresh_general()
        if self.on_row:
            st = r["states"]
            self.on_row(row, "ok" if st[-1] == "ok" else aggregate(st), tip)
        QApplication.processEvents()

    def info(self, row, text, tip=""):
        self.rows[row]["info"].setText(text)
        self.rows[row]["info"].setToolTip(tip)

    def _refresh_general(self):
        for i, ic in enumerate(self.general):
            ic.setPixmap(pix(aggregate([r["states"][i] for r in self.rows]), 22))

    def set_status(self, text):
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
        root.setContentsMargins(16, 14, 16, 14)

        # 1. operação
        root.addLayout(self._section(1, "Operação"))
        grid = QGridLayout()
        grid.setSpacing(6)
        self.op_group = QButtonGroup(self)
        for i, op in enumerate(OPS):
            b = QToolButton()
            b.setObjectName("op")
            b.setText(op.label)
            b.setIcon(op_icon(op))
            b.setIconSize(QSize(24, 24))
            b.setCheckable(True)
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setMinimumWidth(96)
            b.setFixedHeight(58)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.op_group.addButton(b, i)
            grid.addWidget(b, i // 6, i % 6)
        root.addLayout(grid)
        self.op_hint = QLabel()
        self.op_hint.setObjectName("hint")
        root.addWidget(self.op_hint)

        # 2. camadas
        root.addLayout(self._section(2, "Camadas a modificar"))
        self.layer_search = search_box()
        self.layer_search.textChanged.connect(self.apply_layer_search)
        root.addWidget(self.layer_search)
        self.layers = QListWidget()
        self.layers.setFixedHeight(100)
        self.layers.setIconSize(QSize(16, 16))
        self.layers.setItemDelegate(StateDelegate(self.layers))
        self.layer_state = {}  # id da camada -> (estado, dica)
        root.addWidget(self.layers)

        # 3. parâmetros
        root.addLayout(self._section(3, "Parâmetros"))
        self.param_card = QFrame()
        self.param_card.setObjectName("card")
        self.form = QFormLayout(self.param_card)
        self.form.setContentsMargins(12, 10, 12, 10)
        self.form.setHorizontalSpacing(12)
        self.form.setVerticalSpacing(8)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        root.addWidget(self.param_card)

        # 4. abrangência e segurança
        root.addLayout(self._section(4, "Abrangência e segurança"))
        card = QFrame()
        card.setObjectName("card")
        cg = QGridLayout(card)
        cg.setContentsMargins(12, 10, 12, 10)
        cg.setHorizontalSpacing(12)
        cg.setVerticalSpacing(8)
        cg.setColumnStretch(1, 1)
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
        self.board.on_row = self._layer_state_changed
        self.run_ids = []
        root.addWidget(self.board)

        root.addStretch(1)
        # botões
        btns = QHBoxLayout()
        self.btn_close = QPushButton("Fechar")
        self.btn_cancel = QPushButton("Cancelar")
        self.btn_check = QPushButton("Conferir")
        self.btn_apply = QPushButton("Aplicar na camada original")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.setToolTip("Os dados da(s) camada(s) marcada(s) serão modificados.")
        self.btn_cancel.hide()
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

    def _item(self, layer_id):
        for i in range(self.layers.count()):
            if self.layers.item(i).data(Qt.ItemDataRole.UserRole) == layer_id:
                return self.layers.item(i)
        return None

    def _layer_state_changed(self, row, state, tip):
        lid = self.run_ids[row]
        self.layer_state[lid] = (state, tip)
        it = self._item(lid)
        if it:
            self.layers.blockSignals(True)
            it.setData(STATE_ROLE, state)
            self.layers.blockSignals(False)

    def _clear_states(self):
        self.layer_state = {}
        self.layers.blockSignals(True)
        for i in range(self.layers.count()):
            self.layers.item(i).setData(STATE_ROLE, None)
        self.layers.blockSignals(False)

    def _section(self, n, text):
        row = QHBoxLayout()
        num = QLabel(str(n))
        num.setObjectName("num")
        num.setFixedSize(20, 20)
        num.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl = QLabel(text)
        lbl.setObjectName("sec")
        row.addWidget(num)
        row.addWidget(lbl)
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
            if lyr.id() in self.layer_state:
                it.setData(STATE_ROLE, self.layer_state[lyr.id()][0])
            self.layers.addItem(it)
        self.layers.blockSignals(False)
        self.update_compat()
        self.apply_layer_search()

    def apply_layer_search(self, *_):
        q = self.layer_search.text()
        for i in range(self.layers.count()):
            it = self.layers.item(i)
            lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
            # marcadas ficam sempre à vista: nada é processado escondido
            checked = it.checkState() == Qt.CheckState.Checked
            it.setHidden(bool(lyr) and not checked and not name_matches(q, lyr.name()))

    def update_compat(self):
        if self.op_group.checkedId() < 0:
            return
        excluded = {w.currentLayer().id() for w in self.param_widgets.values()
                    if isinstance(w, QgsMapLayerComboBox) and w.currentLayer()}
        self.layers.blockSignals(True)
        for i in range(self.layers.count()):
            it = self.layers.item(i)
            lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
            ok = lyr and lyr.geometryType() in self.op.geoms and lyr.id() not in excluded
            flags = it.flags()
            it.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if ok else flags & ~Qt.ItemFlag.ItemIsEnabled)
            why = "" if ok else ("camada de sobreposição" if lyr and lyr.id() in excluded
                                 else f"não se aplica a {GEOM_NAME.get(lyr.geometryType(), 'esta geometria')}" if lyr else "")
            it.setText(lyr.name() + (f"   — {why}" if why else "") if lyr else it.text())
            font = it.font()
            font.setItalic(not ok)
            it.setFont(font)
        self.layers.blockSignals(False)
        self.layers.viewport().update()

    def on_op(self, idx):
        op = OPS[idx]
        self.op_hint.setText(op.hint)
        self.rb_sel.setEnabled(not op.whole_layer)
        if op.whole_layer:
            self.rb_all.setChecked(True)
        while self.form.rowCount():
            self.form.removeRow(0)
        self.param_widgets = {}
        self.param_search = {}
        for p in op.params:
            w = self._make_widget(p)
            self.param_widgets[p.key] = w
            if p.kind == "layer":
                box = QWidget()
                h = QHBoxLayout(box)
                h.setContentsMargins(0, 0, 0, 0)
                h.setSpacing(6)
                f = search_box()
                f.setFixedWidth(170)
                f.textChanged.connect(self.update_overlay_lists)
                self.param_search[p.key] = f
                h.addWidget(w, 1)
                h.addWidget(f)
                self.form.addRow(p.label, box)
            else:
                self.form.addRow(p.label, w)
        if not op.params:
            self.form.addRow(QLabel("Sem parâmetros."))
        self.update_overlay_lists()
        self.refresh_field_lists()
        self.update_compat()
        if hasattr(self, "board"):
            self.board.reset([])
            self._clear_states()
            self.board.set_status("")

    def _make_widget(self, p):
        if p.kind == "layer":
            w = QgsMapLayerComboBox()
            w.setFilters(_filters(p.geoms))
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
        self.update_overlay_lists()
        self.refresh_field_lists()

    def update_overlay_lists(self, *_):
        """Some das listas de sobreposição: as camadas marcadas para modificar e as que não batem com a busca."""
        targets = self.checked_layers()
        for key, f in self.param_search.items():
            q = f.text()
            hidden = targets + [l for l in QgsProject.instance().mapLayers().values() if not name_matches(q, l.name())]
            self.param_widgets[key].setExceptedLayerList(hidden)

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
        self.btn_cancel.setVisible(busy)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor) if busy else QApplication.restoreOverrideCursor()

    def run(self, apply):
        layers = self.checked_layers()
        if not layers:
            self.board.reset([])
            self.board.set_status("Marque ao menos uma camada a modificar.")
            return
        op, vals = self.op, self.values()
        selected_only, save = self.rb_sel.isChecked(), self.cb_save.isChecked()
        s = QgsSettings()
        s.setValue("inplace_tools/backup", self.cb_backup.isChecked())
        s.setValue("inplace_tools/backup_dir", self.backup_dir.filePath())

        self._clear_states()
        self.run_ids = [l.id() for l in layers]
        self.board.reset([l.name() for l in layers])
        self.adjustSize()
        self.board.set_status(f"{op.label}: processando…")
        self._busy(True)
        self.feedback = QgsProcessingFeedback()
        self.feedback.progressChanged.connect(
            lambda v: (self.board.set_status(f"{op.label}: processando… {int(v)}%"), QApplication.processEvents()))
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
        errors = sum("error" in st for st in states)
        if apply:
            done = sum(st[-1] == "ok" for st in states)
            text = f"{done} de {len(layers)} camada(s) atualizada(s)."
            if done and not self.cb_save.isChecked():
                text += " Revise e salve no modo de edição."
        else:
            text = "Conferência concluída. Nada foi alterado."
        if errors:
            text += f" {errors} com erro."
        self.board.set_status(text)

    def closeEvent(self, e):
        if self.feedback:
            self.feedback.cancel()
        super().closeEvent(e)


class _Stop(Exception):
    pass
