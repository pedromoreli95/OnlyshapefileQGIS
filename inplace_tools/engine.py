"""Núcleo: processa numa cópia em memória (fora do projeto) e devolve o resultado à camada original."""
import re
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from qgis.core import (Qgis, QgsDataProvider, QgsFeature, QgsFeatureRequest, QgsField, QgsFields,
                       QgsGeometry, QgsMemoryProviderUtils, QgsProcessingContext, QgsProcessingUtils,
                       QgsProject, QgsVectorFileWriter, QgsVectorLayer, QgsVectorLayerUtils, QgsWkbTypes)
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
    """Arquivo da fonte para provedores OGR, senão None."""
    if layer.providerType() != "ogr":
        return None
    p = Path(layer.source().split("|")[0])
    return p if p.is_file() else None


# ---------------------------------------------------------------- 1. validar
def validate(layer, op, values, selected_only, save):
    """Levanta InPlaceError se não for seguro seguir; devolve avisos."""
    if not layer or not layer.isValid():
        raise InPlaceError("Camada indisponível ou fonte inválida.")
    if layer.readOnly() or not layer.supportsEditing():
        raise InPlaceError("Camada somente leitura / provedor sem edição.")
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
        raise InPlaceError("Nenhuma feição selecionada.")
    if save and layer.isEditable() and layer.isModified():
        raise InPlaceError("Há edições pendentes suas nesta camada; salve-as ou descarte-as antes "
                           "(ou desmarque ‘Salvar na fonte’).")
    warns = []
    bad = sum(1 for f in layer.getFeatures(_scope_request(layer, selected_only))
              if f.hasGeometry() and not f.geometry().isGeosValid())
    if bad and op.id != "fix":
        warns.append(f"{bad} geometria(s) inválida(s) na entrada — considere ‘Corrigir’ antes.")
    return warns


def _scope_request(layer, selected_only):
    req = QgsFeatureRequest()
    if selected_only:
        req.setFilterFids(layer.selectedFeatureIds())
    return req


# ---------------------------------------------------------------- 2. processar
def prepare(layer, selected_only):
    """Cópia em memória (nunca registrada no projeto) com o fid original num campo auxiliar."""
    fields = QgsFields(layer.fields())
    fields.append(_int64_field(HELPER))
    mem = QgsMemoryProviderUtils.createMemoryLayer("ipt_input", fields, layer.wkbType(), layer.crs())
    feats = []
    for f in layer.getFeatures(_scope_request(layer, selected_only)):
        nf = QgsFeature(fields)
        nf.setGeometry(f.geometry())
        nf.setAttributes(f.attributes() + [f.id()])
        feats.append(nf)
    mem.dataProvider().addFeatures(feats)
    return mem, [f[HELPER] for f in feats]


def build_params(op, values, mem):
    params = {"INPUT": mem, "OUTPUT": "TEMPORARY_OUTPUT"}
    for p in op.params:
        params[p.key] = values[p.key]
    if op.id == "intersection":
        params["INPUT_FIELDS"] = []  # todos os da camada de entrada
        if not values["OVERLAY_FIELDS"]:
            params["OVERLAY_FIELDS"] = [values["OVERLAY"].fields()[0].name()] if values["OVERLAY"].fields().count() else []
    return params


def process(op, values, mem, feedback):
    import processing
    ctx = QgsProcessingContext()
    ctx.setProject(QgsProject.instance())
    # sem isso o Processing descartaria geometrias inválidas, e nós as excluiríamos
    ctx.setInvalidGeometryCheck(_no_geometry_check())
    res = processing.run(op.alg, build_params(op, values, mem), feedback=feedback, context=ctx)
    out = res["OUTPUT"]
    if isinstance(out, str):
        out = QgsProcessingUtils.mapLayerFromString(out, ctx) or ctx.takeResultLayer(out)
    if not isinstance(out, QgsVectorLayer) or not out.isValid():
        raise InPlaceError("O algoritmo não devolveu um resultado válido.")
    if feedback.isCanceled():
        raise InPlaceError("Cancelado.")
    return out


# ---------------------------------------------------------------- 3. conferir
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
    warnings: list = field(default_factory=list)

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


def make_plan(layer, op, values, scope_fids, out, selected_only):
    plan = Plan("edit", total_before=layer.featureCount(), scope=len(scope_fids))
    same_type = out.geometryType() == layer.geometryType()
    same_crs = out.crs() == layer.crs()
    if not (same_type and same_crs):
        plan.mode, plan.result = "swap", out
        if selected_only:
            raise InPlaceError("Esta operação muda o tipo de geometria/SRC: use a camada inteira.")
        if layer.providerType() not in ("ogr", "memory") or (layer.providerType() == "ogr" and not source_file(layer)):
            raise InPlaceError(f"Mudança estrutural não suportada no provedor ‘{layer.providerType()}’.")
        if layer.isEditable():
            raise InPlaceError("Encerre a edição da camada antes de uma mudança estrutural.")
        what = [] if same_type else [f"geometria {QgsWkbTypes.displayString(out.wkbType())}"]
        what += [] if same_crs else [f"SRC {out.crs().authid()}"]
        plan.warnings.append("Mudança estrutural (" + ", ".join(what) + "): a fonte será substituída, "
                             "o ID da camada é mantido; simbologia pode precisar de ajuste.")
        _count_bad(plan, (f.geometry() for f in out.getFeatures()))
        return plan

    layer_names = set(layer.fields().names())
    plan.new_fields = [f for f in out.fields() if f.name() not in layer_names and f.name() != HELPER]
    if op.id == "intersection" and not values["OVERLAY_FIELDS"]:
        plan.new_fields = []  # usuário não pediu campos
    new_names = [f.name() for f in plan.new_fields]

    pieces = defaultdict(list)
    incompatible = exploded = 0
    for f in out.getFeatures():
        attrs = {n: f[n] for n in new_names}
        g = f.geometry()
        if g.isNull():
            pieces[f[HELPER]].append((QgsGeometry(), attrs))
            continue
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
    if incompatible:
        plan.warnings.append(f"{incompatible} resultado(s) com geometria incompatível com a camada foram ignorados.")
    if exploded:
        plan.warnings.append(f"{exploded} resultado(s) multipartes viraram várias feições (a camada é de parte única).")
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


# ---------------------------------------------------------------- 4. backup
def backup(layer, folder):
    """Cópia da fonte como está gravada (sem o buffer de edição). Devolve o caminho."""
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base = Path(folder) / f"{ts}_{safe_name(layer.name())}"
    base.parent.mkdir(parents=True, exist_ok=True)
    src = source_file(layer)
    if src and src.suffix.lower() == ".shp":
        base.mkdir()
        for p in src.parent.glob(src.stem + ".*"):  # .shp .shx .dbf .prj .cpg .qix ...
            shutil.copy2(p, base / p.name)
        return str(base)
    # GPKG, PostGIS, memória...: exporta só esta tabela, nunca o banco inteiro
    stored = layer if layer.providerType() == "memory" else QgsVectorLayer(layer.source(), "bk", layer.providerType())
    dest = base.with_suffix(".gpkg")
    _write_gpkg(stored, dest, safe_name(layer.name()))
    return str(dest)


def _write_gpkg(layer, dest, table, attributes=None):
    opts = QgsVectorFileWriter.SaveVectorOptions()
    opts.driverName = "GPKG"
    opts.layerName = table
    if attributes is not None:
        opts.attributes = attributes
    res = QgsVectorFileWriter.writeAsVectorFormatV3(layer, str(dest), QgsProject.instance().transformContext(), opts)
    if res[0] != QgsVectorFileWriter.WriterError.NoError:
        raise InPlaceError(f"Falha ao gravar {dest}: {res[1]}")


# ---------------------------------------------------------------- 5. aplicar
def apply(layer, plan, label, save):
    if plan.mode == "swap":
        return _apply_swap(layer, plan)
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
    if not save:
        return "Alterações no modo de edição — revise e salve (ou Ctrl+Z para desfazer)."
    if not layer.commitChanges():
        errors = "; ".join(layer.commitErrors())
        layer.rollBack()
        raise InPlaceError(f"A fonte recusou a gravação; nada foi salvo. {errors}")
    if layer.featureCount() != plan.total_after:
        raise InPlaceError("Gravado, mas a contagem final não confere — restaure pelo backup.")
    return "Gravado na fonte."


def _apply_swap(layer, plan):
    """Troca a fonte mantendo o mesmo objeto de camada (ID, nome, posição, layouts)."""
    out = plan.result
    keep = [i for i, f in enumerate(out.fields()) if f.name() != HELPER]
    name = layer.name()
    if layer.providerType() == "memory":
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
        src = source_file(layer)
        table = safe_name(name)
        dest = src.parent / f"{src.stem}_{datetime.now():%Y%m%d_%H%M%S}.gpkg"
        _write_gpkg(out, dest, table, keep)
        layer.setDataSource(f"{dest}|layername={table}", name, "ogr", QgsDataProvider.ProviderOptions())
    if not layer.isValid() or layer.featureCount() != out.featureCount() or layer.crs() != out.crs():
        raise InPlaceError("A nova fonte não confere com o resultado. A fonte original não foi alterada.")
    layer.triggerRepaint()
    return f"Fonte substituída por {dest} (original intacto)."
