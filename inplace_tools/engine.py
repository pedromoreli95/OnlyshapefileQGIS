"""Núcleo: processa numa cópia em memória (fora do projeto) e devolve o resultado à camada original.

Threads: `validate` e `apply` rodam na thread principal (mexem na camada do projeto). `analyze`,
`backup` e `write_swap` rodam em segundo plano e só leem `Snap` (retrato da camada seguro para threads).
"""
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from qgis.core import (Qgis, QgsApplication, QgsCoordinateTransform, QgsDataProvider, QgsRasterLayer, QgsFeature, QgsFeatureRequest, QgsField,
                       QgsFields, QgsGeometry, QgsMemoryProviderUtils, QgsProcessingContext,
                       QgsProcessingFeedback, QgsProject,
                       QgsVectorFileWriter, QgsVectorLayer, QgsVectorLayerFeatureSource, QgsVectorLayerUtils,
                       QgsWkbTypes)
from qgis.PyQt.QtCore import QMetaType

HELPER = "__ipt_fid"  # guarda o fid original através do algoritmo


class InPlaceError(Exception):
    pass


def _int64_field(name):
    try:
        return QgsField(name, QMetaType.Type.LongLong)  # QGIS 4
    except TypeError:  # QGIS 3 (testes)
        from qgis.PyQt.QtCore import QVariant
        return QgsField(name, QVariant.LongLong)


def _no_geometry_check():
    try:
        return Qgis.InvalidGeometryCheck.NoCheck
    except AttributeError:  # QGIS < 3.36
        return QgsFeatureRequest.GeometryNoCheck


def safe_name(text):
    return re.sub(r"[^\w-]+", "_", text).strip("_") or "camada"


def source_file(layer):
    """Arquivo da fonte para provedores OGR, senão None (aceita QgsVectorLayer ou Snap)."""
    if layer.providerType() != "ogr":
        return None
    p = Path(layer.source().split("|")[0])
    return p if p.is_file() else None


class Snap:
    """Retrato da camada tirado na thread principal, lido com segurança em segundo plano."""

    def __init__(self, layer):
        self._src = QgsVectorLayerFeatureSource(layer)  # inclui o buffer de edição
        self._name, self._id = layer.name(), layer.id()
        self._fields, self._crs = QgsFields(layer.fields()), layer.crs()
        self._wkb, self._gtype = layer.wkbType(), layer.geometryType()
        self._provider, self._source = layer.providerType(), layer.source()
        self._editable, self._count = layer.isEditable(), layer.featureCount()
        self._selected = layer.selectedFeatureIds()

    def getFeatures(self, request=None):
        return self._src.getFeatures(request or QgsFeatureRequest())

    name = lambda self: self._name
    id = lambda self: self._id
    fields = lambda self: self._fields
    crs = lambda self: self._crs
    wkbType = lambda self: self._wkb
    geometryType = lambda self: self._gtype
    providerType = lambda self: self._provider
    source = lambda self: self._source
    isEditable = lambda self: self._editable
    featureCount = lambda self: self._count
    selectedFeatureIds = lambda self: self._selected


def repair(geom, geom_type):
    """makeValid mantendo só as partes do tipo da camada (sem coleções mistas)."""
    fixed = geom.makeValid()
    fixed.convertGeometryCollectionToSubclass(geom_type)  # não faz nada se não for coleção
    return fixed


def _scope_request(layer, selected_only):
    req = QgsFeatureRequest()
    if selected_only:
        req.setFilterFids(layer.selectedFeatureIds())
    return req


def copy_layer(snap, fix=False, selected_only=False, helper=False):
    """Cópia em memória, nunca registrada no projeto. `helper` guarda o fid original."""
    fields = QgsFields(snap.fields())
    if helper:
        fields.append(_int64_field(HELPER))
    # corrigir pode transformar uma parte em várias: a cópia passa a aceitar multipartes
    wkb = QgsWkbTypes.multiType(snap.wkbType()) if fix else snap.wkbType()
    mem = QgsMemoryProviderUtils.createMemoryLayer(snap.name(), fields, wkb, snap.crs())
    feats = []
    for f in snap.getFeatures(_scope_request(snap, selected_only)):
        nf = QgsFeature(fields)
        g = f.geometry()
        if fix and f.hasGeometry() and not g.isGeosValid():
            g = repair(g, snap.geometryType())
        nf.setGeometry(g)
        nf.setAttributes(f.attributes() + [f.id()] if helper else f.attributes())
        feats.append(nf)
    mem.dataProvider().addFeatures(feats)
    return mem


def count_invalid(layer, request=None):
    return sum(1 for f in layer.getFeatures(request or QgsFeatureRequest())
               if f.hasGeometry() and not f.geometry().isGeosValid())


# ---------------------------------------------------------------- 1. validar (thread principal, rápido)
@dataclass
class Check:
    warnings: list = field(default_factory=list)  # o usuário precisa saber
    notes: list = field(default_factory=list)     # informativo / corrigido automaticamente
    save: bool = False


def validate(layer, op, values, selected_only, save, autofix=True):
    """Levanta InPlaceError se não for seguro seguir."""
    if not layer or not layer.isValid():
        raise InPlaceError("Camada indisponível ou fonte inválida.")
    if layer.readOnly() or not layer.supportsEditing():
        raise InPlaceError("Camada somente leitura ou provedor sem edição.")
    if layer.geometryType() not in op.geoms:
        raise InPlaceError(f"‘{op.label}’ não se aplica a este tipo de geometria.")
    for p in op.params:
        if p.kind == "layer":
            ov = values.get(p.key)
            if ov is None:
                raise InPlaceError(f"Escolha: {p.label}.")
            if ov.id() == layer.id():
                raise InPlaceError("A camada não pode ser a própria sobreposição.")
        if p.kind == "crs" and not values[p.key].isValid():
            raise InPlaceError("SRC de destino inválido.")
    if selected_only and not layer.selectedFeatureCount():
        raise InPlaceError("Nenhuma feição selecionada nesta camada. Selecione feições no mapa "
                           "ou use ‘Camada inteira’.")
    chk = Check(save=save)
    if save and layer.isEditable() and layer.isModified():
        if not autofix:
            raise InPlaceError("Há edições suas pendentes nesta camada; salvar gravaria também essas edições. "
                               "Salve-as ou descarte-as antes, ou desmarque ‘Salvar na fonte’.")
        chk.save = False
        chk.notes.append("A camada já tinha edições suas pendentes: o resultado fica no modo de edição, "
                         "sem salvar, para não gravar as suas edições junto.")
    return chk


# ---------------------------------------------------------------- 2-3. analisar (segundo plano)
def analyze(snap, op, values, overlays, selected_only, chk, autofix, feedback, step=lambda *a: None):
    """Validar (geometrias) → Processar → Conferir. `overlays`: {chave: Snap}. Devolve o Plan."""
    step("Validar", "running")
    fix_input = False
    if op.id != "fix":
        bad = count_invalid(snap, _scope_request(snap, selected_only))
        if bad and autofix:
            fix_input = True
            chk.notes.append(f"{bad} geometria(s) inválida(s) da camada corrigida(s) automaticamente.")
        elif bad:
            chk.warnings.append(f"{bad} geometria(s) inválida(s) na camada: o resultado pode sair incompleto. "
                                "Ative ‘Corrigir problemas comuns automaticamente’.")
    fix_keys = []
    for key, ov in overlays.items():
        n = count_invalid(ov)
        if n and autofix:
            fix_keys.append(key)
            chk.notes.append(f"{n} geometria(s) inválida(s) em ‘{ov.name()}’ corrigida(s) numa cópia "
                             "(a camada original não é alterada).")
        elif n:
            chk.warnings.append(f"{n} geometria(s) inválida(s) em ‘{ov.name()}’: costuma fazer o algoritmo falhar. "
                                "Ative ‘Corrigir problemas comuns automaticamente’.")
    step("Validar", "warn" if chk.warnings else "ok", chk.warnings + chk.notes or ["Camada pronta para processar."])
    if feedback.isCanceled():
        raise InPlaceError("Cancelado.")

    step("Processar", "running")
    mem = copy_layer(snap, fix_input, selected_only, helper=True)
    fids = [f[HELPER] for f in mem.getFeatures()]
    copies = {k: copy_layer(ov, k in fix_keys) for k, ov in overlays.items()}
    out = process(op, {**values, **copies}, mem, feedback)
    step("Processar", "ok", [f"{len(fids):,} feição(ões) processada(s) por {op.alg}.".replace(",", ".")])

    step("Conferir", "running")
    plan = make_plan(snap, op, values, fids, out, selected_only, autofix)
    plan.save = chk.save
    # as camadas temporárias criadas aqui vão junto com o plano para a thread principal e são liberadas lá
    # (destruir um objeto Qt fora da thread dele causava falhas intermitentes)
    plan.keep = [mem, out, *copies.values()]
    main = QgsApplication.instance().thread()
    for lyr in plan.keep:
        lyr.moveToThread(main)
    step("Conferir", "warn" if plan.warnings else "ok", [plan.summary()] + plan.warnings + plan.notes)
    return plan


def build_params(op, values, mem):
    params = {"INPUT": mem, "OUTPUT": "TEMPORARY_OUTPUT"}
    for p in op.params:
        params[p.key] = values[p.key]
    if op.id == "intersection":
        params["INPUT_FIELDS"] = []  # todos os da camada de entrada
        if not values["OVERLAY_FIELDS"]:
            ov = values["OVERLAY"]
            params["OVERLAY_FIELDS"] = [ov.fields()[0].name()] if ov.fields().count() else []
    return params


def process(op, values, mem, feedback):
    alg = QgsApplication.processingRegistry().createAlgorithmById(op.alg)
    if alg is None:
        raise InPlaceError(f"Algoritmo {op.alg} não encontrado nesta instalação do QGIS.")
    ctx = QgsProcessingContext()
    ctx.setTransformContext(QgsProject.instance().transformContext())
    # sem isso o Processing descartaria geometrias inválidas, e nós as excluiríamos
    ctx.setInvalidGeometryCheck(_no_geometry_check())
    try:
        res, ok = alg.run(build_params(op, values, mem), ctx, feedback)
    except Exception as e:
        res, ok = {}, False
        feedback.reportError(str(e))
    if feedback.isCanceled():
        raise InPlaceError("Cancelado.")
    if not ok:
        err = feedback.textLog().strip().splitlines()[-1:] if hasattr(feedback, "textLog") else []
        msg = err[0].rstrip(". ") if err else "erro desconhecido"
        hint = (" Geralmente é causado por geometrias inválidas: ative ‘Corrigir problemas comuns automaticamente’."
                if re.search(r"(?i)topology|invalid|inválid|geos", msg) else "")
        raise InPlaceError(f"O algoritmo falhou: {msg}.{hint}")
    out = ctx.takeResultLayer(res["OUTPUT"])
    if not isinstance(out, QgsVectorLayer) or not out.isValid():
        raise InPlaceError("O algoritmo não devolveu um resultado válido.")
    return out


@dataclass
class Plan:
    mode: str                      # "edit" (buffer de edição) | "swap" (nova fonte, mesmo ID)
    total_before: int = 0
    scope: int = 0
    changes: dict = field(default_factory=dict)   # fid -> (geom, {campo: valor})
    deletes: list = field(default_factory=list)
    adds: list = field(default_factory=list)      # (fid de origem, geom, {campo: valor})
    new_fields: list = field(default_factory=list)
    result: QgsVectorLayer = None
    swap_uri: str = ""
    save: bool = False
    ready: bool = False            # backup/gravação concluídos: pode aplicar
    keep: list = field(default_factory=list)  # camadas temporárias mantidas vivas até o fim
    warnings: list = field(default_factory=list)
    notes: list = field(default_factory=list)

    @property
    def total_after(self):
        if self.mode == "swap":
            return self.result.featureCount()
        return self.total_before - len(self.deletes) + len(self.adds)

    @property
    def risky(self):
        return self.mode == "swap" or bool(self.deletes) or self.total_after == 0

    def summary(self):
        n = lambda v: f"{v:,}".replace(",", ".")
        diff = self.total_after - self.total_before
        s = f"{n(self.total_before)} → {n(self.total_after)}"
        if diff:
            s += f" ({'+' if diff > 0 else '−'}{n(abs(diff))})"
        if self.new_fields:
            s += f" · +{len(self.new_fields)} campo(s)"
        if self.mode == "swap":
            s += " · nova fonte"
        return s


def make_plan(layer, op, values, scope_fids, out, selected_only, autofix=True):
    plan = Plan("edit", total_before=layer.featureCount(), scope=len(scope_fids))
    same_type = out.geometryType() == layer.geometryType()
    same_crs = out.crs() == layer.crs()
    if not (same_type and same_crs):
        plan.mode, plan.result = "swap", out
        if selected_only:
            raise InPlaceError("Esta operação muda o tipo de geometria/SRC: use ‘Camada inteira’.")
        if layer.providerType() not in ("ogr", "memory") or (layer.providerType() == "ogr" and not source_file(layer)):
            raise InPlaceError(f"Mudança estrutural não suportada no provedor ‘{layer.providerType()}’.")
        if layer.isEditable():
            raise InPlaceError("Encerre a edição da camada antes de uma mudança estrutural.")
        what = [] if same_type else [f"geometria {QgsWkbTypes.displayString(out.wkbType())}"]
        what += [] if same_crs else [f"SRC {out.crs().authid()}"]
        plan.warnings.append("Mudança estrutural (" + ", ".join(what) + "): a fonte será substituída por um "
                             "GeoPackage novo e o ID da camada é mantido; a simbologia pode precisar de ajuste.")
        _count_bad(plan, (f.geometry() for f in out.getFeatures()))
        return plan

    layer_names = set(layer.fields().names())
    plan.new_fields = [f for f in out.fields() if f.name() not in layer_names and f.name() != HELPER]
    if op.id == "intersection" and not values["OVERLAY_FIELDS"]:
        plan.new_fields = []  # usuário não pediu campos
    new_names = [f.name() for f in plan.new_fields]

    pieces = defaultdict(list)
    incompatible = exploded = repaired = 0
    for f in out.getFeatures():
        attrs = {n: f[n] for n in new_names}
        g = f.geometry()
        if g.isNull():
            pieces[f[HELPER]].append((QgsGeometry(), attrs))
            continue
        if autofix and not g.isEmpty() and not g.isGeosValid():
            g = repair(g, layer.geometryType())
            repaired += 1
        parts = g.coerceToType(layer.wkbType()) if QgsWkbTypes.geometryType(g.wkbType()) == layer.geometryType() else []
        if not parts:
            incompatible += 1
        exploded += len(parts) > 1
        pieces[f[HELPER]].extend((p, attrs) for p in parts)

    kept = 0
    for fid in scope_fids:
        got = pieces.get(fid)
        if not got:
            if op.may_delete and fid not in pieces:
                plan.deletes.append(fid)
            else:
                kept += 1
            continue
        plan.changes[fid] = got[0]
        plan.adds += [(fid, g, a) for g, a in got[1:]]
    if repaired:
        plan.notes.append(f"{repaired} geometria(s) inválida(s) do resultado corrigida(s) automaticamente.")
    if plan.deletes:
        plan.notes.append(f"{len(plan.deletes):,} feição(ões) será(ão) excluída(s): ficaram fora do resultado."
                          .replace(",", "."))
    if exploded:
        plan.notes.append(f"{exploded} resultado(s) multipartes viraram várias feições (a camada é de parte única).")
    if incompatible:
        plan.warnings.append(f"{incompatible} resultado(s) com geometria incompatível com a camada foram ignorados.")
    if kept:
        plan.warnings.append(f"{kept} feição(ões) sem resultado foram mantidas como estavam.")
    _count_bad(plan, (g for g, _ in plan.changes.values()))
    if plan.total_after == 0:
        plan.warnings.append("O resultado deixa a camada VAZIA.")
    return plan


def _count_bad(plan, geoms):
    empty = bad = 0
    for g in geoms:
        if g.isNull() or g.isEmpty():
            empty += 1
        elif not g.isGeosValid():
            bad += 1
    if empty:
        plan.warnings.append(f"{empty} geometria(s) vazia(s) no resultado.")
    if bad:
        plan.warnings.append(f"{bad} geometria(s) inválida(s) no resultado.")


# ---------------------------------------------------------------- 4. backup (segundo plano)
def backup(snap, folder):
    """Cópia da fonte como está gravada (sem o buffer de edição). Devolve o caminho."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = Path(folder) / f"{ts}_{safe_name(snap.name())}"
    base.parent.mkdir(parents=True, exist_ok=True)
    src = source_file(snap)
    if src and src.suffix.lower() == ".shp":
        base.mkdir()
        for p in src.parent.glob(src.stem + ".*"):  # .shp .shx .dbf .prj .cpg .qix ...
            shutil.copy2(p, base / p.name)
        return str(base)
    # GPKG, PostGIS, memória...: exporta só esta tabela, nunca o banco inteiro
    stored = copy_layer(snap) if snap.providerType() == "memory" else \
        QgsVectorLayer(snap.source(), "bk", snap.providerType())
    dest = base.with_suffix(".gpkg")
    _write_gpkg(stored, dest, safe_name(snap.name()))
    return str(dest)


def write_swap(snap, plan):
    """Mudança estrutural em arquivo: grava o resultado num GeoPackage novo ao lado da fonte."""
    if plan.mode != "swap" or snap.providerType() != "ogr":
        return
    src, table = source_file(snap), safe_name(snap.name())
    dest = src.parent / f"{src.stem}_{datetime.now():%Y%m%d_%H%M%S}.gpkg"
    keep = [i for i, f in enumerate(plan.result.fields()) if f.name() != HELPER]
    _write_gpkg(plan.result, dest, table, keep)
    plan.swap_uri = f"{dest}|layername={table}"


def _write_gpkg(layer, dest, table, attributes=None):
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = table
    if attributes is not None:
        opts.attributes = attributes
    res = QgsVectorFileWriter.writeAsVectorFormatV3(layer, str(dest), QgsProject.instance().transformContext(), opts)
    if res[0] != QgsVectorFileWriter.WriterError.NoError:
        raise InPlaceError(f"Falha ao gravar {dest}: {res[1]}")


# ---------------------------------------------------------------- 5. aplicar (thread principal)
def apply(layer, plan, label):
    if plan.mode == "swap":
        return _apply_swap(layer, plan)
    if layer.featureCount() != plan.total_before:
        raise InPlaceError("A camada mudou durante o processamento. Confira de novo antes de aplicar.")
    was_editing = layer.isEditable()
    if not was_editing and not layer.startEditing():
        raise InPlaceError("Não foi possível iniciar a edição da camada.")
    layer.beginEditCommand(f"InPlace: {label}")
    try:
        for f in plan.new_fields:
            if not layer.addAttribute(QgsField(f)):
                raise InPlaceError(f"Não foi possível criar o campo {f.name()}.")
        idx = {n: layer.fields().indexOf(n) for n in (f.name() for f in plan.new_fields)}
        for fid, (geom, attrs) in plan.changes.items():
            if not layer.changeGeometry(fid, geom):
                raise InPlaceError(f"Falha ao alterar a geometria da feição {fid}.")
            for n, v in attrs.items():
                layer.changeAttributeValue(fid, idx[n], v)
        if plan.deletes and not layer.deleteFeatures(plan.deletes):
            raise InPlaceError("Falha ao excluir feições.")
        pk = set(layer.primaryKeyAttributes())
        new = []
        for fid, geom, attrs in plan.adds:
            base = layer.getFeature(fid).attributes()
            amap = {i: v for i, v in enumerate(base) if i not in pk}
            amap.update({idx[n]: v for n, v in attrs.items()})
            new.append(QgsVectorLayerUtils.createFeature(layer, geom, amap))
        if new and not layer.addFeatures(new):
            raise InPlaceError("Falha ao inserir as novas feições.")
        layer.endEditCommand()
    except Exception:
        layer.destroyEditCommand()  # desfaz só o que fizemos
        if not was_editing:
            layer.rollBack()
        raise
    if layer.featureCount() != plan.total_after:
        raise InPlaceError(f"Conferência falhou: {layer.featureCount()} feições, esperado {plan.total_after}. "
                           "Use Ctrl+Z na camada para desfazer.")
    if not plan.save:
        return "Alterações no modo de edição: revise e salve, ou Ctrl+Z para desfazer."
    if not layer.commitChanges():
        errors = "; ".join(layer.commitErrors())
        layer.rollBack()
        raise InPlaceError(f"A fonte recusou a gravação; nada foi salvo. {errors}")
    if layer.featureCount() != plan.total_after:
        raise InPlaceError("Gravado, mas a contagem final não confere: restaure pelo backup.")
    return "Gravado na fonte."


def _apply_swap(layer, plan):
    """Troca a fonte mantendo o mesmo objeto de camada (ID, nome, posição, layouts)."""
    out = plan.result
    name = layer.name()
    if layer.providerType() == "memory":
        keep = [i for i, f in enumerate(out.fields()) if f.name() != HELPER]
        crs = out.crs().authid() or "wkt:" + out.crs().toWkt()
        layer.setDataSource(f"{QgsWkbTypes.displayString(out.wkbType())}?crs={crs}", name, "memory",
                            QgsDataProvider.ProviderOptions())
        dp = layer.dataProvider()
        dp.addAttributes([out.fields()[i] for i in keep])
        layer.updateFields()
        feats = []
        for f in out.getFeatures():
            nf = QgsFeature(layer.fields())
            nf.setGeometry(f.geometry())
            nf.setAttributes([f.attributes()[i] for i in keep])
            feats.append(nf)
        dp.addFeatures(feats)
        layer.updateExtents()
        dest = "memória"
    else:
        if not plan.swap_uri:
            raise InPlaceError("O GeoPackage do resultado não foi gravado.")
        layer.setDataSource(plan.swap_uri, name, "ogr", QgsDataProvider.ProviderOptions())
        dest = plan.swap_uri.split("|")[0]
    if not layer.isValid() or layer.featureCount() != out.featureCount() or layer.crs() != out.crs():
        raise InPlaceError("A nova fonte não confere com o resultado. A fonte original não foi alterada.")
    layer.triggerRepaint()
    return f"Fonte substituída por {dest} (original intacto)."


# ---------------------------------------------------------------- raster
# Raster não tem buffer de edição: o resultado vai para um GeoTIFF novo ao lado do original e a camada
# passa a apontar para ele (mesmo ID e simbologia). O original fica intacto e serve de backup.
class RasterSnap:
    """Dados do raster lidos na thread principal; o arquivo em si é lido pelo GDAL em segundo plano."""

    def __init__(self, layer):
        dp = layer.dataProvider()
        self.id, self.name, self.crs = layer.id(), layer.name(), layer.crs()
        self.path = layer.source()
        self.extent, self.width, self.height, self.bands = layer.extent(), layer.width(), layer.height(), layer.bandCount()
        self.nodata = dp.sourceNoDataValue(1) if dp.sourceHasNoDataValue(1) else None
        self.byte = dp.dataType(1) == Qgis.DataType.Byte


def validate_raster(layer, op, values):
    if not layer or not layer.isValid():
        raise InPlaceError("Raster indisponível ou fonte inválida.")
    if not op.raster_alg:
        raise InPlaceError(f"‘{op.label}’ não se aplica a raster.")
    if layer.providerType() != "gdal" or not Path(layer.source()).is_file():
        raise InPlaceError("Só rasters em arquivo local (GeoTIFF etc.) podem ser modificados.")
    for p in op.params:
        if p.kind == "layer" and values.get(p.key) is None:
            raise InPlaceError(f"Escolha: {p.label}.")
        if p.kind == "crs" and not values[p.key].isValid():
            raise InPlaceError("SRC de destino inválido.")
    if op.id == "fillnodata" and layer.bandCount() > 1:
        raise InPlaceError("‘Preencher vazios’ funciona em rasters de uma banda; este tem "
                           f"{layer.bandCount()}.")
    return Check()


@dataclass
class RasterPlan:
    path: str
    before: str
    after: str = ""
    mode: str = "raster"
    save: bool = True
    ready: bool = False
    warnings: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    keep: list = field(default_factory=list)
    risky = True  # troca a fonte: sempre pede confirmação

    def summary(self):
        return f"{self.before} → {self.after} · nova fonte"


def analyze_raster(snap, op, values, overlays, chk, autofix, feedback, step=lambda *a: None):
    step("Validar", "running")
    copies = {}
    for key, ov in overlays.items():
        n = count_invalid(ov)
        if n and not autofix:
            chk.warnings.append(f"{n} geometria(s) inválida(s) em ‘{ov.name()}’: o recorte pode falhar. "
                                "Ative ‘Corrigir problemas comuns automaticamente’.")
        elif n:
            chk.notes.append(f"{n} geometria(s) inválida(s) em ‘{ov.name()}’ corrigida(s) numa cópia.")
        copies[key] = copy_layer(ov, bool(n) and autofix)
        ext = QgsCoordinateTransform(copies[key].crs(), snap.crs, QgsProject.instance().transformContext()) \
            .transformBoundingBox(copies[key].extent())
        if not ext.intersects(snap.extent):
            raise InPlaceError(f"‘{ov.name()}’ não cobre este raster: o resultado ficaria vazio.")
    step("Validar", "warn" if chk.warnings else "ok", chk.warnings + chk.notes or ["Raster pronto para processar."])

    step("Processar", "running")
    src = Path(snap.path)
    dest = src.parent / f"{src.stem}_{op.id}_{datetime.now():%Y%m%d_%H%M%S}.tif"
    params = {"INPUT": snap.path, "OUTPUT": str(dest)}
    if op.id == "clip":
        params.update(MASK=copies["OVERLAY"], CROP_TO_CUTLINE=True, KEEP_RESOLUTION=True)
        if snap.nodata is None:  # sem isso, fora da máscara viraria 0, que parece dado real
            nodata = 0 if snap.byte else -9999
            params["NODATA"] = nodata
            chk.notes.append(f"O raster não tinha valor ‘sem dados’: fora da máscara foi marcado como {nodata}.")
    elif op.id == "reproject":
        params.update(TARGET_CRS=values["TARGET_CRS"], RESAMPLING=0)
    elif op.id == "resample":
        from .operations import RESAMPLING_GDAL
        params.update(TARGET_RESOLUTION=values["TARGET_RESOLUTION"], RESAMPLING=RESAMPLING_GDAL[values["RESAMPLING"]])
    elif op.id == "fillnodata":
        params.update(BAND=1, DISTANCE=values["DISTANCE"], ITERATIONS=values["ITERATIONS"])
    alg = QgsApplication.processingRegistry().createAlgorithmById(op.raster_alg)
    if alg is None:
        raise InPlaceError(f"Algoritmo {op.raster_alg} não encontrado (provedor GDAL do Processing desativado?).")
    ctx = QgsProcessingContext()
    ctx.setTransformContext(QgsProject.instance().transformContext())
    try:
        _, ok = alg.run(params, ctx, feedback)
    except Exception as e:
        ok = False
        feedback.reportError(str(e))
    if feedback.isCanceled() or not ok or not dest.is_file():
        dest.unlink(missing_ok=True)
        if feedback.isCanceled():
            raise InPlaceError("Cancelado.")
        err = feedback.textLog().strip().splitlines()[-1:]
        raise InPlaceError(f"O GDAL falhou: {err[0] if err else 'erro desconhecido'}")
    step("Processar", "ok", [f"Resultado gravado em: {dest}"])

    step("Conferir", "running")
    out = QgsRasterLayer(str(dest), "conferência", "gdal")
    if not out.isValid():
        dest.unlink(missing_ok=True)
        raise InPlaceError("O GeoTIFF gerado não abre.")
    plan = RasterPlan(str(dest), before=f"{snap.width}×{snap.height} px", after=f"{out.width()}×{out.height()} px")
    plan.notes = chk.notes + [f"O original não é alterado e fica como backup: {snap.path}"]
    plan.warnings = list(chk.warnings)
    if out.bandCount() != snap.bands:
        plan.warnings.append(f"Bandas: {snap.bands} → {out.bandCount()}; a simbologia pode precisar de ajuste.")
    if out.width() * out.height() == 0:
        plan.warnings.append("O resultado ficou vazio.")
    plan.keep = list(copies.values())
    del out  # libera o arquivo antes de a camada passar a usá-lo
    main = QgsApplication.instance().thread()
    for lyr in plan.keep:
        lyr.moveToThread(main)
    step("Conferir", "warn" if plan.warnings else "ok", [plan.summary()] + plan.warnings + plan.notes)
    return plan


def apply_raster(layer, plan):
    """Thread principal: aponta a camada para o novo arquivo (mesmo ID, simbologia mantida)."""
    old, renderer = layer.source(), layer.renderer().clone() if layer.renderer() else None
    bands = layer.bandCount()
    layer.setDataSource(plan.path, layer.name(), "gdal", QgsDataProvider.ProviderOptions())
    if not layer.isValid():
        layer.setDataSource(old, layer.name(), "gdal", QgsDataProvider.ProviderOptions())
        raise InPlaceError("O novo raster não abriu; a camada voltou para o arquivo original.")
    if renderer and layer.bandCount() == bands and type(layer.renderer()) is not type(renderer):
        layer.setRenderer(renderer)  # garante a simbologia anterior
    layer.triggerRepaint()
    return f"Camada aponta para {plan.path}. Original intacto em {old}."


def discard_raster(plan):
    """Apaga o resultado quando o usuário cancela a aplicação."""
    Path(plan.path).unlink(missing_ok=True)


# ---------------------------------------------------------------- tarefa em segundo plano
from qgis.core import QgsTask  # noqa: E402
from qgis.PyQt.QtCore import pyqtSignal  # noqa: E402


class Worker(QgsTask):
    """Roda `fn(task)` fora da thread principal; aparece na barra de tarefas do QGIS e pode ser cancelada."""
    stepped = pyqtSignal(int, str, str, object)  # linha, etapa, estado, linhas de texto

    def __init__(self, label, fn, on_done):
        super().__init__(label, QgsTask.Flag.CanCancel)
        self.fn, self.on_done = fn, on_done
        self.feedback = QgsProcessingFeedback()
        self.feedback.progressChanged.connect(self.setProgress)
        self.error = None

    def run(self):
        try:
            self.fn(self)
            return not self.isCanceled()
        except Exception:
            import traceback
            self.error = traceback.format_exc()
            return False

    def cancel(self):
        self.feedback.cancel()
        super().cancel()

    def finished(self, ok):
        try:
            self.on_done(self, ok)
        except RuntimeError:  # janela já destruída (plugin descarregado)
            pass
