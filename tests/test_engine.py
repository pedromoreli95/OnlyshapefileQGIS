"""Teste headless do núcleo: python3 tests/test_engine.py (precisa do PyQGIS instalado).

Cria dados descartáveis numa pasta temporária, aplica as operações pelo engine e compara
com o algoritmo nativo equivalente.
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsFeature, QgsField, QgsGeometry,
                       QgsProcessingFeedback, QgsProject, QgsVectorFileWriter, QgsVectorLayer)
from qgis.PyQt.QtCore import QVariant

app = QgsApplication([], False)
app.initQgis()
sys.path.append("/usr/share/qgis/python/plugins")
import processing  # noqa: E402
from processing.core.Processing import Processing  # noqa: E402
Processing.initialize()

from inplace_tools import engine  # noqa: E402
from inplace_tools.operations import OPS  # noqa: E402

OP = {o.id: o for o in OPS}
TMP = Path(tempfile.mkdtemp())
P = QgsProject.instance()


def mem(wkt_type, geoms, name, crs="EPSG:31983"):
    lyr = QgsVectorLayer(f"{wkt_type}?crs={crs}&field=nome:string&field=cod:integer", name, "memory")
    feats = []
    for i, g in enumerate(geoms):
        f = QgsFeature(lyr.fields())
        f.setGeometry(QgsGeometry.fromWkt(g))
        f.setAttributes([f"f{i}", i % 2])
        feats.append(f)
    lyr.dataProvider().addFeatures(feats)
    return lyr


def save(lyr, path, table=None, driver="GPKG"):
    o = QgsVectorFileWriter.SaveVectorOptions()
    o.driverName = driver
    if table:
        o.layerName = table
        o.actionOnExistingFile = QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteLayer if Path(path).exists() \
            else QgsVectorFileWriter.ActionOnExistingFile.CreateOrOverwriteFile
    err = QgsVectorFileWriter.writeAsVectorFormatV3(lyr, str(path), P.transformContext(), o)
    assert err[0] == QgsVectorFileWriter.WriterError.NoError, err


SQUARES = [f"POLYGON(({x} 0,{x+10} 0,{x+10} 10,{x} 10,{x} 0))" for x in (0, 20, 40)]
MASK = mem("Polygon", ["POLYGON((5 -5,25 -5,25 15,5 15,5 -5))"], "mascara")
P.addMapLayer(MASK)


def run(lyr, op_id, values=None, selected=False, save_=True, backup=True, autofix=True):
    op = OP[op_id]
    values = values or {}
    chk = engine.validate(lyr, op, values, selected, save_, autofix)
    overlays = {p.key: engine.Snap(values[p.key]) for p in op.params if p.kind == "layer"}
    snap = engine.Snap(lyr)
    plan = engine.analyze(snap, op, values, overlays, selected, chk, autofix, QgsProcessingFeedback())
    bk = engine.backup(snap, TMP / "bk") if backup else None
    engine.write_swap(snap, plan)
    msg = engine.apply(lyr, plan, op.label)
    return plan, bk, msg


def count_ok(lyr):
    return lyr.featureCount() == 1 and not next(lyr.getFeatures()).geometry().isGeosValid()  # intacta


def area(lyr):
    return round(sum(f.geometry().area() for f in lyr.getFeatures()), 6)


# --- GeoPackage com duas tabelas: só a alvo muda
gpkg = TMP / "base.gpkg"
save(mem("Polygon", SQUARES, "v"), gpkg, "vegetacao")
save(mem("Polygon", SQUARES, "o"), gpkg, "outra")
veg = QgsVectorLayer(f"{gpkg}|layername=vegetacao", "Vegetação", "ogr")
P.addMapLayer(veg)
lid, nlayers = veg.id(), len(P.mapLayers())
native = processing.run("native:clip", {"INPUT": veg, "OVERLAY": MASK, "OUTPUT": "memory:"})["OUTPUT"]
plan, bk, _ = run(veg, "clip", {"OVERLAY": MASK})
assert veg.id() == lid and len(P.mapLayers()) == nlayers, "camada trocada/adicionada"
assert not veg.isEditable(), "deveria ter gravado"
re = QgsVectorLayer(f"{gpkg}|layername=vegetacao", "x", "ogr")
assert re.featureCount() == native.featureCount() == 2 and area(re) == area(native) == 100, (re.featureCount(), area(re))
assert QgsVectorLayer(f"{gpkg}|layername=outra", "x", "ogr").featureCount() == 3, "outra tabela mudou"
assert MASK.featureCount() == 1 and Path(bk).exists() and QgsVectorLayer(bk, "b", "ogr").featureCount() == 3
print("ok  clip gpkg (2 tabelas, backup, mesmo ID)")

# --- Shapefile, sem salvar: fica no buffer de edição e o Ctrl+Z desfaz
shp = TMP / "veg.shp"
save(mem("Polygon", SQUARES, "v"), shp, driver="ESRI Shapefile")
vs = QgsVectorLayer(str(shp), "veg shp", "ogr")
P.addMapLayer(vs)
plan, bk, _ = run(vs, "clip", {"OVERLAY": MASK}, save_=False)
assert vs.isEditable() and vs.featureCount() == 2 and len(plan.deletes) == 1
assert sorted(p.name for p in Path(bk).iterdir())[:3] == ["veg.cpg", "veg.dbf", "veg.prj"], list(Path(bk).iterdir())
vs.undoStack().undo()
assert vs.featureCount() == 3 and area(vs) == 300, "undo não restaurou"
vs.rollBack()
print("ok  clip shp sem salvar + undo + backup com arquivos auxiliares")

# --- várias camadas, mesma máscara; só selecionadas
a = mem("Polygon", SQUARES, "a"); b = mem("Polygon", SQUARES, "b")
P.addMapLayers([a, b])
b.selectByIds([1])
run(a, "clip", {"OVERLAY": MASK})
run(b, "clip", {"OVERLAY": MASK}, selected=True)
assert a.featureCount() == 2 and b.featureCount() == 3 and area(b) == 250, (b.featureCount(), area(b))
print("ok  múltiplas camadas + só selecionadas")

# --- dividir: aumenta feições e copia atributos sem repetir PK
lines = mem("LineString", ["LINESTRING(5 -1,5 11)"], "corte")
P.addMapLayer(lines)
g2 = TMP / "split.gpkg"
save(mem("Polygon", SQUARES, "s"), g2, "s")
sp = QgsVectorLayer(f"{g2}|layername=s", "split", "ogr")
P.addMapLayer(sp)
run(sp, "split", {"LINES": lines})
fids = [f.id() for f in sp.getFeatures()]
assert sp.featureCount() == 4 and len(set(fids)) == 4 and sorted(f["nome"] for f in sp.getFeatures()).count("f0") == 2
print("ok  dividir (+1 feição, PK nova, atributos copiados)")

# --- dissolver por campo
d = mem("MultiPolygon", SQUARES, "d")
P.addMapLayer(d)
run(d, "dissolve", {"FIELD": ["cod"], "SEPARATE_DISJOINT": False})
assert d.featureCount() == 2 and area(d) == 300
d1 = mem("Polygon", SQUARES, "d1")
P.addMapLayer(d1)
plan, *_ = run(d1, "dissolve", {"FIELD": ["cod"], "SEPARATE_DISJOINT": False})
assert d1.featureCount() == 3 and any("multipartes" in w for w in plan.notes)
print("ok  dissolver")

# --- interseção incorporando campos
i = mem("Polygon", SQUARES, "i")
P.addMapLayer(i)
plan, *_ = run(i, "intersection", {"OVERLAY": MASK, "OVERLAY_FIELDS": ["nome"], "OVERLAY_FIELDS_PREFIX": "m_"})
assert i.fields().indexOf("m_nome") >= 0 and i.featureCount() == 2 and {f["m_nome"] for f in i.getFeatures()} == {"f0"}
print("ok  interseção com campos")

# --- extrair por localização / diferença / remover duplicadas
e = mem("Polygon", SQUARES, "e"); P.addMapLayer(e)
run(e, "extract", {"INTERSECT": MASK, "PREDICATE": [0]})
assert e.featureCount() == 2
df = mem("Polygon", SQUARES, "df"); P.addMapLayer(df)
run(df, "difference", {"OVERLAY": MASK})
assert df.featureCount() == 3 and area(df) == 200, area(df)
dd = mem("Polygon", SQUARES + SQUARES[:1], "dd"); P.addMapLayer(dd)
run(dd, "dedup")
assert dd.featureCount() == 3
print("ok  extrair, diferença, duplicadas")

# --- simplificar/suavizar/corrigir não excluem
bow = mem("Polygon", ["POLYGON((0 0,10 10,10 0,0 10,0 0))"] + SQUARES[:1], "bow"); P.addMapLayer(bow)
plan, *_ = run(bow, "fix", {"METHOD": 1})
assert bow.featureCount() >= 2 and all(f.geometry().isGeosValid() for f in bow.getFeatures())
sm = mem("LineString", ["LINESTRING(0 0,5 5,10 0,15 5)"], "sm"); P.addMapLayer(sm)
run(sm, "smooth", {"ITERATIONS": 2, "OFFSET": 0.25, "MAX_ANGLE": 180.0})
assert sm.featureCount() == 1 and sm.getFeature(1).geometry().constGet().numPoints() > 4
print("ok  corrigir, suavizar")

# --- buffer de pontos em shp: muda geometria -> nova fonte, mesmo ID
pts_shp = TMP / "pts.shp"
save(mem("Point", ["POINT(0 0)", "POINT(50 50)"], "p"), pts_shp, driver="ESRI Shapefile")
pts = QgsVectorLayer(str(pts_shp), "Pontos", "ogr"); P.addMapLayer(pts)
pid = pts.id()
plan, bk, msg = run(pts, "buffer", {"DISTANCE": 5.0, "SEGMENTS": 8, "END_CAP_STYLE": 0, "JOIN_STYLE": 0, "DISSOLVE": False})
assert plan.mode == "swap" and pts.id() == pid and pts.geometryType() == 2 and pts.featureCount() == 2
assert pts.fields().indexOf(engine.HELPER) < 0 and QgsVectorLayer(str(pts_shp), "x", "ogr").featureCount() == 2
print("ok  buffer de pontos (troca de fonte, original intacto):", msg)

# --- reprojetar camada de memória
rp = mem("Polygon", SQUARES, "rp"); P.addMapLayer(rp)
rid = rp.id()
run(rp, "reproject", {"TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:4326")})
assert rp.id() == rid and rp.crs().authid() == "EPSG:4326" and rp.featureCount() == 3 and rp.fields().count() == 2
print("ok  reprojetar memória")

# --- recusas
try:
    run(sp, "clip", {"OVERLAY": sp}); raise SystemExit("deveria recusar sobreposição = alvo")
except engine.InPlaceError:
    pass
sp.startEditing(); sp.changeAttributeValue(next(sp.getFeatures()).id(), 1, "editado")
try:
    run(sp, "clip", {"OVERLAY": MASK}, autofix=False); raise SystemExit("deveria recusar salvar com edição pendente")
except engine.InPlaceError:
    pass
plan, *_ = run(sp, "clip", {"OVERLAY": MASK})  # com correção automática: aplica sem salvar
assert sp.isEditable() and sp.isModified() and not plan.save
sp.rollBack()
empty = mem("Polygon", ["POLYGON((100 100,110 100,110 110,100 110,100 100))"], "vazio"); P.addMapLayer(empty)
chk = engine.validate(empty, OP["clip"], {"OVERLAY": MASK}, False, False)
plan = engine.analyze(engine.Snap(empty), OP["clip"], {"OVERLAY": MASK}, {"OVERLAY": engine.Snap(MASK)},
                      False, chk, True, QgsProcessingFeedback())
assert plan.total_after == 0 and plan.risky and any("VAZIA" in w for w in plan.warnings)
print("ok  recusas e aviso de resultado vazio")

# --- correção automática: máscara e camada com geometria inválida (laço/"gravata")
bow_mask = mem("Polygon", ["POLYGON((5 -5,25 15,25 -5,5 15,5 -5))"], "mascara invalida"); P.addMapLayer(bow_mask)
bad = mem("Polygon", ["POLYGON((0 0,10 10,10 0,0 10,0 0))"] + SQUARES[1:], "bad"); P.addMapLayer(bad)
plan, *_ = run(bad, "clip", {"OVERLAY": bow_mask})
assert all(f.geometry().isGeosValid() for f in bad.getFeatures()) and count_ok(bow_mask)
bad2 = mem("Polygon", ["POLYGON((0 0,10 10,10 0,0 10,0 0))"] + SQUARES[1:], "bad2"); P.addMapLayer(bad2)
chk = engine.validate(bad2, OP["clip"], {"OVERLAY": bow_mask}, False, False, autofix=False)
try:
    engine.analyze(engine.Snap(bad2), OP["clip"], {"OVERLAY": bow_mask}, {"OVERLAY": engine.Snap(bow_mask)},
                   False, chk, False, QgsProcessingFeedback())
    raise SystemExit("sem correção o GEOS deveria falhar")
except engine.InPlaceError as e:
    assert "Corrigir problemas comuns" in str(e), e
assert len(chk.warnings) == 2, chk.warnings  # sem correção: avisa sobre a camada e a máscara
print("ok  correção automática de geometrias inválidas (máscara original intacta)")

# --- RASTER: o resultado vai para um GeoTIFF novo; a camada aponta para ele (mesmo ID e simbologia)
import numpy as np  # noqa: E402
from osgeo import gdal, osr  # noqa: E402
from qgis.core import QgsRasterLayer, QgsSingleBandGrayRenderer  # noqa: E402
gdal.UseExceptions()


def make_tif(path, bands=1, nodata_hole=False):
    ds = gdal.GetDriverByName("GTiff").Create(str(path), 100, 80, bands, gdal.GDT_Float32)
    ds.SetGeoTransform((0, 1, 0, 80, 0, -1))
    srs = osr.SpatialReference(); srs.ImportFromEPSG(31983); ds.SetProjection(srs.ExportToWkt())
    for b in range(1, bands + 1):
        arr = np.arange(8000, dtype="float32").reshape(80, 100)
        if nodata_hole:
            arr[30:40, 30:40] = -1
            ds.GetRasterBand(b).SetNoDataValue(-1)
        ds.GetRasterBand(b).WriteArray(arr)
    ds = None
    return QgsRasterLayer(str(path), path.stem, "gdal")


def run_raster(lyr, op_id, values=None):
    op, values = OP[op_id], values or {}
    chk = engine.validate_raster(lyr, op, values)
    overlays = {p.key: engine.Snap(values[p.key]) for p in op.params if p.kind == "layer"}
    plan = engine.analyze_raster(engine.RasterSnap(lyr), op, values, overlays, chk, True, QgsProcessingFeedback())
    return plan, engine.apply_raster(lyr, plan)


dem = make_tif(TMP / "dem.tif"); P.addMapLayer(dem)
dem.setRenderer(QgsSingleBandGrayRenderer(dem.dataProvider(), 1))
rid, nl = dem.id(), len(P.mapLayers())
tri = mem("Polygon", ["POLYGON((10 10,60 10,10 60,10 10))"], "triangulo"); P.addMapLayer(tri)
plan, msg = run_raster(dem, "clip", {"OVERLAY": tri})
assert dem.id() == rid and len(P.mapLayers()) == nl + 1 and dem.width() == 50 and dem.height() == 50, (dem.width(), dem.height())
assert isinstance(dem.renderer(), QgsSingleBandGrayRenderer), "simbologia perdida"
assert dem.dataProvider().sourceNoDataValue(1) == -9999 and any("sem dados" in n for n in plan.notes)
assert (TMP / "dem.tif").exists() and dem.source() != str(TMP / "dem.tif"), "original deveria ficar intacto"
print("ok  raster: recortar por máscara (mesmo ID, simbologia, nodata definido, original intacto)")

dem2 = make_tif(TMP / "dem2.tif"); P.addMapLayer(dem2)
run_raster(dem2, "reproject", {"TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:4326")})
assert dem2.crs().authid() == "EPSG:4326" and dem2.isValid()
run_raster(dem2, "resample", {"TARGET_RESOLUTION": 0.00002, "RESAMPLING": 1})
assert dem2.isValid() and abs(dem2.rasterUnitsPerPixelX() - 0.00002) < 1e-9, dem2.rasterUnitsPerPixelX()
hole = make_tif(TMP / "hole.tif", nodata_hole=True); P.addMapLayer(hole)
run_raster(hole, "fillnodata", {"DISTANCE": 10, "ITERATIONS": 0})
arr = gdal.Open(hole.source()).ReadAsArray()
assert (arr[30:40, 30:40] != -1).all(), "buraco não preenchido"
print("ok  raster: reprojetar, reamostrar, preencher vazios")

longe = mem("Polygon", ["POLYGON((500 500,600 500,600 600,500 500))"], "longe"); P.addMapLayer(longe)
rgb = make_tif(TMP / "rgb.tif", bands=3); P.addMapLayer(rgb)
for lyr, op_id, vals, txt in ((dem2, "clip", {"OVERLAY": longe}, "não cobre"),
                              (rgb, "fillnodata", {"DISTANCE": 10, "ITERATIONS": 0}, "uma banda"),
                              (dem2, "dissolve", {}, "não se aplica")):
    try:
        run_raster(lyr, op_id, vals); raise SystemExit(f"deveria recusar: {txt}")
    except engine.InPlaceError as e:
        assert txt in str(e), e
print("ok  raster: recusas (máscara fora, multibanda, operação só vetorial)")

# --- busca de camadas por nome exato ou parecido
from inplace_tools.dialog import name_matches  # noqa: E402
assert name_matches("", "Qualquer")
assert name_matches("vegetacao", "Vegetação nativa")          # sem acento/maiúscula
assert name_matches("lim mun", "Limite municipal 2024")      # palavras soltas
assert name_matches("vejetação", "Vegetação")                # erro de digitação
assert name_matches("Lotes", "Lotes")                        # exato
assert not name_matches("hidro", "Vegetação")
assert not name_matches("lotes rua", "Lotes")
print("ok  busca de camadas")
print("TODOS OS TESTES PASSARAM —", TMP)
