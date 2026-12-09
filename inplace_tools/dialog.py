"""Janela do InPlace Tools: escolher operação → camadas → parâmetros → conferir/aplicar."""
import re
import traceback
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

from qgis.core import (Qgis, QgsApplication, QgsMessageLog, QgsProject, QgsRasterLayer, QgsRenderContext,
                       QgsSettings, QgsSymbolLayerUtils, QgsVectorLayer)
from qgis.gui import (QgsCheckableComboBox, QgsDoubleSpinBox, QgsFileWidget, QgsFilterLineEdit, QgsMapLayerComboBox,
                      QgsProjectionSelectionWidget)
from qgis.PyQt.QtCore import QEvent, QSize, Qt, pyqtSignal
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import (QButtonGroup, QStyledItemDelegate, QCheckBox, QComboBox, QDialog, QFormLayout,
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
QMessageBox { background: #ffffff; }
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


def layer_icon(lyr):
    """Símbolo da camada (cores atuais da simbologia), como no painel de camadas; genérico se não houver."""
    if isinstance(lyr, QgsRasterLayer):
        return QgsApplication.getThemeIcon("/mIconRasterLayer.svg")
    r = lyr.renderer()
    symbols = r.symbols(QgsRenderContext()) if r else []
    if symbols:
        return QgsSymbolLayerUtils.symbolPreviewIcon(symbols[0], QSize(16, 16))
    return QgsApplication.getThemeIcon({PT: "/mIconPointLayer.svg", LN: "/mIconLineLayer.svg",
                                        PG: "/mIconPolygonLayer.svg"}.get(lyr.geometryType(),
                                                                          "/mIconGeometryCollectionLayer.svg"))


def is_target(lyr):
    """Camadas que o plugin pode modificar: vetoriais com geometria e rasters."""
    return isinstance(lyr, QgsRasterLayer) or (isinstance(lyr, QgsVectorLayer) and lyr.isSpatial())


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


STATE_LABEL = {"ok": "Concluído", "warn": "Atenção", "error": "Erro", "skip": "Não executado",
               "pending": "Aguardando", "running": "Em andamento"}
VCENTER = Qt.AlignmentFlag.AlignVCenter


class ClickLabel(QLabel):
    clicked = pyqtSignal()

    def __init__(self, text="", align=Qt.AlignmentFlag.AlignCenter):
        super().__init__(text)
        self.setAlignment(align)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, e):
        self.clicked.emit()
        super().mouseReleaseEvent(e)


def details_dialog(parent, title, state, lines):
    d = QDialog(parent)
    d.setWindowTitle(title)
    v = QVBoxLayout(d)
    v.setContentsMargins(16, 14, 16, 14)
    v.setSpacing(10)
    head = QHBoxLayout()
    head.setSpacing(10)
    ic = QLabel()
    ic.setPixmap(pix(state, 28))
    t = QLabel(f"<b>{title}</b><br>{STATE_LABEL[state]}")
    t.setAlignment(Qt.AlignmentFlag.AlignLeft | VCENTER)
    head.addWidget(ic, 0, VCENTER)
    head.addWidget(t, 1)
    v.addLayout(head)
    card = QFrame()
    card.setObjectName("card")
    c = QVBoxLayout(card)
    c.setContentsMargins(12, 10, 12, 10)
    body = QLabel("\n\n".join(lines) if lines else "Sem detalhes.")
    body.setWordWrap(True)
    body.setFixedWidth(400)  # largura fixa: a altura do texto quebrado sai certa
    body.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
    c.addWidget(body)
    v.addWidget(card)
    body.ensurePolished()  # aplica a fonte do estilo antes de medir o texto
    body.setMinimumHeight(body.heightForWidth(400))
    v.setSizeConstraint(QVBoxLayout.SizeConstraint.SetFixedSize)
    ok = QPushButton("OK")
    ok.clicked.connect(d.accept)
    v.addWidget(ok, 0, Qt.AlignmentFlag.AlignRight)
    return d


def show_details(parent, title, state, lines):
    details_dialog(parent, title, state, lines).exec()


class StepBoard(QFrame):
    """Grade compacta: linha ‘Geral’ (um ícone por etapa) + uma linha por camada. Todo ícone é clicável."""

    def __init__(self):
        super().__init__()
        self.setObjectName("card")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)  # nunca maior que o conteúdo
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(12, 10, 12, 10)
        self.grid.setHorizontalSpacing(6)
        self.grid.setVerticalSpacing(2)
        self.general = []
        for c, name in enumerate(STEPS, start=1):
            box = QVBoxLayout()
            box.setSpacing(1)
            ic = ClickLabel()
            ic.setFixedHeight(26)
            ic.setPixmap(pix("pending", 22))
            ic.setToolTip("Clique para ver os detalhes")
            ic.clicked.connect(lambda i=c - 1: self.show_step(i))
            tx = QLabel(name)
            tx.setObjectName("hint")
            tx.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
            box.addWidget(ic)
            box.addWidget(tx)
            self.grid.addLayout(box, 0, c)
            self.general.append(ic)
        geral = QLabel("Geral")
        geral.setObjectName("sec")
        geral.setAlignment(Qt.AlignmentFlag.AlignLeft | VCENTER)
        self.grid.addWidget(geral, 0, 0)
        for c in range(1, len(STEPS) + 1):
            self.grid.setColumnMinimumWidth(c, 58)
        self.grid.setColumnMinimumWidth(0, 120)
        self.grid.setColumnMinimumWidth(len(STEPS) + 1, 130)
        self.grid.setColumnStretch(len(STEPS) + 1, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setAlignment(Qt.AlignmentFlag.AlignLeft | VCENTER)
        self.grid.addWidget(self.status, 99, 0, 1, len(STEPS) + 2)
        self.rows = []
        self.on_row = None  # callback(linha, estado)

    def reset(self, names):
        for r, row in enumerate(self.rows, start=1):
            self.grid.setRowMinimumHeight(r, 0)
            for w in row["widgets"]:
                self.grid.removeWidget(w)
                w.hide()
                w.deleteLater()
        self.rows = []
        for r, name in enumerate(names, start=1):
            lbl = ClickLabel(align=Qt.AlignmentFlag.AlignLeft | VCENTER)
            lbl.setText(lbl.fontMetrics().elidedText(name, Qt.TextElideMode.ElideRight, 118))
            lbl.setToolTip(name)
            lbl.clicked.connect(lambda i=r - 1: self.show_layer(i))
            self.grid.addWidget(lbl, r, 0)
            self.grid.setRowMinimumHeight(r, 22)
            icons = []
            for c in range(len(STEPS)):
                ic = ClickLabel()
                ic.setPixmap(pix("pending", 15))
                ic.clicked.connect(lambda i=r - 1, j=c: self.show_cell(i, j))
                self.grid.addWidget(ic, r, c + 1)
                icons.append(ic)
            info = ClickLabel(align=Qt.AlignmentFlag.AlignLeft | VCENTER)
            info.setObjectName("hint")
            info.clicked.connect(lambda i=r - 1: self.show_layer(i))
            self.grid.addWidget(info, r, len(STEPS) + 1)
            self.rows.append({"name": name, "states": ["pending"] * len(STEPS), "lines": [[] for _ in STEPS],
                              "icons": icons, "info": info, "widgets": [lbl, *icons, info]})
        self._refresh_general()
        self.set_status("")
        self.grid.invalidate()
        self.updateGeometry()  # avisa a janela que o painel mudou de altura

    def set(self, row, step, state, lines=None):
        r = self.rows[row]
        i = STEPS.index(step)
        r["states"][i] = state
        if lines is not None or state != "running":
            r["lines"][i] = list(lines or [])
        r["icons"][i].setPixmap(pix(state, 15))
        r["icons"][i].setToolTip(STATE_LABEL[state] + " · clique para ver os detalhes")
        self._refresh_general()
        if self.on_row:
            st = r["states"]
            self.on_row(row, "ok" if st[-1] == "ok" else aggregate(st))

    def info(self, row, text):
        self.rows[row]["info"].setText(text)

    def _refresh_general(self):
        for i, ic in enumerate(self.general):
            ic.setPixmap(pix(aggregate([r["states"][i] for r in self.rows]), 22))

    def set_status(self, text):
        self.status.setText(text)
        self.status.setVisible(bool(text))
        self.updateGeometry()

    # --- pop-ups
    def show_cell(self, row, i):
        r = self.rows[row]
        show_details(self, f"{r['name']} · {STEPS[i]}", r["states"][i], r["lines"][i])

    def show_layer(self, row):
        r = self.rows[row]
        lines = [f"{STEPS[i]}: {STATE_LABEL[st]}" + "".join(f"\n   • {l}" for l in r["lines"][i])
                 for i, st in enumerate(r["states"])]
        show_details(self, r["name"], aggregate(r["states"]) if r["states"][-1] != "ok" else "ok", lines)

    def show_step(self, i):
        if not self.rows:
            return show_details(self, STEPS[i], "pending", ["Clique em ‘Aplicar na camada original’ para começar."])
        lines = [f"{r['name']}: {STATE_LABEL[r['states'][i]]}" + "".join(f"\n   • {l}" for l in r["lines"][i])
                 for r in self.rows]
        show_details(self, f"Geral · {STEPS[i]}", aggregate([r["states"][i] for r in self.rows]), lines)


class InPlaceDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.task = None
        self.param_widgets = {}
        self.setWindowTitle("InPlace Tools")
        self.setWindowIcon(icon("plugin"))
        self.setStyleSheet(QSS)
        self.setMinimumWidth(680)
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
            b.setMinimumWidth(86)
            b.setFixedHeight(58)
            b.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)  # colunas iguais
            self.op_group.addButton(b, i)
            grid.addWidget(b, i // 7, i % 7)
        for c in range(7):
            grid.setColumnStretch(c, 1)
        root.addLayout(grid)
        self.op_hint = QLabel()
        self.op_hint.setObjectName("hint")
        root.addWidget(self.op_hint)

        # 2. camadas
        root.addLayout(self._section(2, "Camadas a modificar"))
        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.layer_search = search_box()
        self.layer_search.textChanged.connect(self.apply_layer_search)
        self.cb_only_checked = QCheckBox("Só marcadas")
        self.cb_only_checked.toggled.connect(self.apply_layer_search)
        bar.addWidget(self.layer_search, 1)
        bar.addWidget(self.cb_only_checked)
        root.addLayout(bar)
        self.layers = QListWidget()
        self.layers.setFixedHeight(100)
        self.layers.setIconSize(QSize(16, 16))
        self.layers.setItemDelegate(StateDelegate(self.layers))
        self.layers.viewport().installEventFilter(self)  # clique no ícone de estado abre o pop-up
        self.layer_state = {}  # id da camada -> (estado, dica)
        self._watched = set()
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
        self.cb_autofix = QCheckBox("Corrigir problemas comuns automaticamente")
        self.cb_autofix.setChecked(settings.value("inplace_tools/autofix", True, type=bool))
        self.cb_autofix.setToolTip("Geometrias inválidas na camada, na máscara (numa cópia) e no resultado; "
                                   "edições pendentes ao salvar.")
        cg.addWidget(self.cb_autofix, 3, 0, 1, 2)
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
        self.btn_apply = QPushButton("Aplicar na camada original")
        self.btn_apply.setObjectName("primary")
        self.btn_apply.setToolTip("Os dados da(s) camada(s) marcada(s) serão modificados.")
        self.btn_cancel.hide()
        btns.addWidget(self.btn_close)
        btns.addStretch(1)
        for b in (self.btn_cancel, self.btn_apply):
            btns.addWidget(b)
        root.addLayout(btns)

        self.btn_close.clicked.connect(self.close)
        self.btn_cancel.clicked.connect(lambda: self.task and self.task.cancel())
        self.btn_apply.clicked.connect(self.run)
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

    def _layer_state_changed(self, row, state):
        lid = self.run_ids[row]
        self.layer_state[lid] = (state, "")
        it = self._item(lid)
        if it:
            self.layers.blockSignals(True)
            it.setData(STATE_ROLE, state)
            self.layers.blockSignals(False)

    def _on_layer_changed(self, *_):
        lyr = self.sender()
        it = self._item(lyr.id()) if isinstance(lyr, (QgsVectorLayer, QgsRasterLayer)) else None
        if it:
            self.layers.blockSignals(True)
            it.setIcon(layer_icon(lyr))
            self.layers.blockSignals(False)
            self.update_compat()  # refaz o texto (nome novo)
            self.apply_layer_search()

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
        lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | VCENTER)
        lbl.setFixedHeight(20)
        row.addWidget(num, 0, VCENTER)
        row.addWidget(lbl, 0, VCENTER)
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
        chosen = {l.id() for l in self.iface.layerTreeView().selectedLayers() if is_target(l)}
        active = self.iface.activeLayer()
        if not chosen and is_target(active):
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
            if not is_target(lyr):
                continue
            it = QListWidgetItem(lyr.name())
            it.setData(Qt.ItemDataRole.UserRole, lyr.id())
            it.setIcon(layer_icon(lyr))
            if lyr.id() not in self._watched:  # atualiza na hora se a simbologia ou o nome mudarem
                self._watched.add(lyr.id())
                lyr.rendererChanged.connect(self._on_layer_changed)
                lyr.styleChanged.connect(self._on_layer_changed)
                lyr.nameChanged.connect(self._on_layer_changed)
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
            if self.cb_only_checked.isChecked():
                it.setHidden(not checked)
            else:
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
            raster = isinstance(lyr, QgsRasterLayer)
            fits = bool(self.op.raster_alg) if raster else bool(lyr) and lyr.geometryType() in self.op.geoms
            ok = fits and lyr.id() not in excluded
            flags = it.flags()
            it.setFlags(flags | Qt.ItemFlag.ItemIsEnabled if ok else flags & ~Qt.ItemFlag.ItemIsEnabled)
            why = "" if ok else ("camada de sobreposição" if lyr and lyr.id() in excluded
                                 else "não se aplica a raster" if raster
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
            self.adjustSize()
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
        if self.cb_only_checked.isChecked():
            self.apply_layer_search()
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
                lyrs = [l for l in self.checked_layers() if isinstance(l, QgsVectorLayer)]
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

    # ------------------------------------------------------------ cliques na lista
    def eventFilter(self, obj, e):
        if obj is self.layers.viewport() and e.type() == QEvent.Type.MouseButtonRelease:
            idx = self.layers.indexAt(e.pos())
            lid = idx.data(Qt.ItemDataRole.UserRole) if idx.isValid() else None
            if idx.data(STATE_ROLE) and e.pos().x() >= self.layers.visualRect(idx).right() - 26 and lid in self.run_ids:
                self.board.show_layer(self.run_ids.index(lid))
                return True
        return super().eventFilter(obj, e)

    # ------------------------------------------------------------ execução (segundo plano)
    def _busy(self, busy):
        for w in (self.btn_apply, self.btn_close, self.layers, self.param_card):
            w.setEnabled(not busy)
        for b in self.op_group.buttons():
            b.setEnabled(not busy)
        self.btn_cancel.setVisible(busy)

    def _fail(self, row, step, msg):
        self.board.set(row, step, "error", [msg])
        self.board.info(row, msg)
        for st in STEPS[STEPS.index(step) + 1:]:
            self.board.set(row, st, "skip", ["Não executado por causa do erro anterior."])

    def run(self):
        """Faz tudo sozinho: valida, processa, confere, corrige, faz backup e aplica."""
        layers = self.checked_layers()
        if not layers:
            self.board.reset([])
            self.board.set_status("Marque ao menos uma camada a modificar.")
            return
        op, vals = self.op, self.values()
        selected_only, save, autofix = self.rb_sel.isChecked(), self.cb_save.isChecked(), self.cb_autofix.isChecked()
        s = QgsSettings()
        s.setValue("inplace_tools/backup", self.cb_backup.isChecked())
        s.setValue("inplace_tools/backup_dir", self.backup_dir.filePath())
        s.setValue("inplace_tools/autofix", autofix)

        self._clear_states()
        self.run_ids = [l.id() for l in layers]
        self.board.reset([l.name() for l in layers])
        self.adjustSize()
        self.ctx = {"layers": layers, "op": op, "plans": {}, "snaps": {}}

        # thread principal: checagens rápidas e retratos seguros das camadas
        jobs = []
        overlays = {p.key: engine.Snap(vals[p.key]) for p in op.params if p.kind == "layer" and vals.get(p.key)}
        for row, lyr in enumerate(layers):
            raster = isinstance(lyr, QgsRasterLayer)
            try:
                chk = engine.validate_raster(lyr, op, vals) if raster else \
                    engine.validate(lyr, op, vals, selected_only, save, autofix)
            except engine.InPlaceError as e:
                self._fail(row, "Validar", str(e))
                continue
            snap = engine.RasterSnap(lyr) if raster else engine.Snap(lyr)
            self.ctx["snaps"][row] = snap
            jobs.append((row, snap, chk))

        def work(task):
            for row, snap, chk in jobs:
                if task.isCanceled():
                    break
                cur = ["Validar"]

                def step(name, state, lines=None, row=row):
                    cur[0] = name
                    task.stepped.emit(row, name, state, lines)
                try:
                    if isinstance(snap, engine.RasterSnap):
                        plan = engine.analyze_raster(snap, op, vals, overlays, chk, autofix, task.feedback, step)
                    else:
                        plan = engine.analyze(snap, op, vals, overlays, selected_only, chk, autofix,
                                              task.feedback, step)
                    self.ctx["plans"][row] = plan
                except Exception as e:
                    msg = str(e) if isinstance(e, engine.InPlaceError) else f"Erro inesperado: {e}"
                    if not isinstance(e, engine.InPlaceError):
                        QgsMessageLog.logMessage(traceback.format_exc(), TAG, Qgis.MessageLevel.Critical)
                    task.stepped.emit(row, cur[0], "error", [msg])

        self._start(f"InPlace: {op.label}", work, self._analysis_done)

    def _start(self, label, fn, done):
        self._busy(True)
        self.board.set_status(f"{self.ctx['op'].label}: processando em segundo plano…")
        self.task = engine.Worker(label, fn, done)
        self.task.stepped.connect(self._on_step)
        self.task.progressChanged.connect(
            lambda v: self.board.set_status(f"{self.ctx['op'].label}: processando em segundo plano… {int(v)}%"))
        QgsApplication.taskManager().addTask(self.task)

    def _end_task(self):
        self.task = None
        self._busy(False)

    def _on_step(self, row, step, state, lines):
        if state == "error":
            self._fail(row, step, (lines or ["Erro."])[0])
            return
        self.board.set(row, step, state, lines)
        plan = self.ctx["plans"].get(row)
        if step == "Conferir" and state != "running" and plan:
            self.board.info(row, plan.summary())

    def _analysis_done(self, task, ok):
        if task.error:
            QgsMessageLog.logMessage(task.error, TAG, Qgis.MessageLevel.Critical)
        self._end_task()
        plans = self.ctx["plans"]
        for row, plan in plans.items():  # o resumo também é setado aqui (o sinal pode chegar antes do plano)
            self.board.info(row, plan.summary())
        canceled = not ok and not task.error
        for row in range(len(self.ctx["layers"])):
            if row not in plans and "error" not in self.board.rows[row]["states"]:
                for st in STEPS:
                    if self.board.rows[row]["states"][STEPS.index(st)] in ("pending", "running"):
                        self.board.set(row, st, "skip", ["Cancelado." if canceled else "Não executado."])
        if canceled:
            for row in plans:
                for st in ("Backup", "Aplicar"):
                    self.board.set(row, st, "skip", ["Cancelado."])
            self._discard_rasters()
            return self._finish()
        self._confirm_and_backup()

    def _confirm_and_backup(self):
        layers, plans = self.ctx["layers"], self.ctx["plans"]
        if not plans:
            return self._finish()
        if any(p.save or p.risky for p in plans.values()):
            text = "As seguintes alterações serão aplicadas nas camadas originais:\n\n" + "\n".join(
                f"• {layers[r].name()}: {p.summary()}" + "".join(f"\n    ⚠ {w}" for w in p.warnings)
                for r, p in plans.items())
            if any(p.save for p in plans.values()):
                text += "\n\nAs alterações serão GRAVADAS na fonte de dados."
            if QMessageBox.question(self, "Confirmar aplicação", text) != QMessageBox.StandardButton.Yes:
                for r in plans:
                    self.board.set(r, "Backup", "skip", ["Cancelado por você."])
                    self.board.set(r, "Aplicar", "skip", ["Cancelado por você."])
                self._discard_rasters()
                return self._finish()
        do_backup, folder = self.cb_backup.isChecked(), self.backup_dir.filePath()
        jobs = [(r, self.ctx["snaps"][r], p) for r, p in plans.items()]

        def work(task):
            for row, snap, plan in jobs:
                if task.isCanceled():
                    break
                cur = "Backup"
                try:
                    if plan.mode == "raster":
                        task.stepped.emit(row, "Backup", "ok", [f"O raster original não é alterado e fica como "
                                                                f"backup: {snap.path}"])
                    elif do_backup:
                        task.stepped.emit(row, "Backup", "running", None)
                        path = engine.backup(snap, folder)
                        task.stepped.emit(row, "Backup", "ok", [f"Backup salvo em: {path}"])
                    else:
                        task.stepped.emit(row, "Backup", "skip", ["Backup desativado."])
                    if plan.mode == "swap":
                        cur = "Aplicar"
                        task.stepped.emit(row, "Aplicar", "running", None)
                        engine.write_swap(snap, plan)
                    plan.ready = True
                except Exception as e:
                    task.stepped.emit(row, cur, "error", [str(e)])

        self._start(f"InPlace: backup de {len(jobs)} camada(s)", work, self._apply_main)

    def _apply_main(self, task, ok):
        """Aplicar mexe no buffer de edição: tem que ser na thread principal."""
        if task.error:
            QgsMessageLog.logMessage(task.error, TAG, Qgis.MessageLevel.Critical)
        self._end_task()
        layers, op = self.ctx["layers"], self.ctx["op"]
        for row, plan in self.ctx["plans"].items():
            if not plan.ready:
                if self.board.rows[row]["states"][-1] in ("pending", "running"):
                    self.board.set(row, "Aplicar", "skip", ["Cancelado."])
                if plan.mode == "raster":
                    engine.discard_raster(plan)
                continue
            lyr = QgsProject.instance().mapLayer(layers[row].id())
            try:
                if lyr is None:
                    raise engine.InPlaceError("A camada foi removida do projeto durante o processamento.")
                self.board.set(row, "Aplicar", "running")
                msg = engine.apply_raster(lyr, plan) if plan.mode == "raster" else engine.apply(lyr, plan, op.label)
                self.board.set(row, "Aplicar", "ok", [msg])
            except Exception as e:
                if not isinstance(e, engine.InPlaceError):
                    QgsMessageLog.logMessage(traceback.format_exc(), TAG, Qgis.MessageLevel.Critical)
                self._fail(row, "Aplicar", str(e))
                if plan.mode == "raster":
                    engine.discard_raster(plan)
        self._finish()

    def _discard_rasters(self):
        for plan in self.ctx["plans"].values():
            if plan.mode == "raster":
                engine.discard_raster(plan)

    def _finish(self):
        states = [row["states"] for row in self.board.rows]
        errors = sum("error" in st for st in states)
        done = sum(st[-1] == "ok" for st in states)
        text = f"{done} de {len(states)} camada(s) atualizada(s)."
        if done and not all(p.save for p in self.ctx["plans"].values()):
            text += " Revise e salve no modo de edição."
        if errors:
            text += f" {errors} com erro: clique no ícone vermelho."
        self.board.set_status(text)
        self.adjustSize()

    def closeEvent(self, e):
        if getattr(self, "task", None):
            self.task.cancel()
        super().closeEvent(e)
