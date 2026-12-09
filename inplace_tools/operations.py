"""Catálogo de operações: cada uma é um algoritmo nativo do QGIS + seus parâmetros."""
from dataclasses import dataclass, field

from qgis.core import Qgis

PT, LN, PG = Qgis.GeometryType.Point, Qgis.GeometryType.Line, Qgis.GeometryType.Polygon
ALL = (PT, LN, PG)


@dataclass
class Param:
    kind: str          # layer | fields | overlay_fields | predicates | double | int | enum | bool | crs | text
    key: str           # nome do parâmetro no algoritmo
    label: str
    default: object = None
    geoms: tuple = ALL  # para kind=layer: tipos aceitos
    choices: tuple = ()  # para kind=enum
    vmin: float = 0
    vmax: float = 1e9


@dataclass
class Op:
    id: str
    label: str
    alg: str
    hint: str
    geoms: tuple = ALL
    params: list = field(default_factory=list)
    may_delete: bool = False   # feições sem resultado são excluídas (senão: mantidas e avisadas)
    whole_layer: bool = False  # não aceita "somente selecionadas"


def overlay(key="OVERLAY", label="Camada de sobreposição", geoms=ALL):
    return Param("layer", key, label, geoms=geoms)


OPS = [
    Op("clip", "Recortar", "native:clip",
       "Mantém só as partes das feições dentro da máscara.",
       params=[overlay(label="Camada de recorte", geoms=(PG,))], may_delete=True),
    Op("difference", "Diferença", "native:difference",
       "Remove das feições as partes que coincidem com a sobreposição.",
       params=[overlay()], may_delete=True),
    Op("intersection", "Interseção", "native:intersection",
       "Mantém só as partes coincidentes com a sobreposição.",
       params=[overlay(),
               Param("overlay_fields", "OVERLAY_FIELDS", "Campos a incorporar"),
               Param("text", "OVERLAY_FIELDS_PREFIX", "Prefixo dos campos", "")],
       may_delete=True),
    Op("extract", "Extrair", "native:extractbylocation",
       "Mantém só as feições com a relação espacial escolhida.",
       params=[overlay("INTERSECT", "Camada de referência"),
               Param("predicates", "PREDICATE", "Relação espacial", [0])],
       may_delete=True),
    Op("dissolve", "Dissolver", "native:dissolve",
       "Une geometrias com os mesmos valores nos campos escolhidos.",
       params=[Param("fields", "FIELD", "Agrupar por (vazio = tudo)"),
               Param("bool", "SEPARATE_DISJOINT", "Manter partes separadas", False)],
       may_delete=True),
    Op("buffer", "Buffer", "native:buffer",
       "Substitui as geometrias por zonas de influência.",
       params=[Param("double", "DISTANCE", "Distância (unid. da camada)", 10.0, vmin=-1e9),
               Param("int", "SEGMENTS", "Segmentos", 5, vmin=1, vmax=100),
               Param("enum", "END_CAP_STYLE", "Extremidades", 0, choices=("Arredondada", "Plana", "Quadrada")),
               Param("enum", "JOIN_STYLE", "Junções", 0, choices=("Arredondada", "Esquadrada", "Chanfrada")),
               Param("bool", "DISSOLVE", "Dissolver resultado", False)],
       may_delete=True),
    Op("simplify", "Simplificar", "native:simplifygeometries",
       "Reduz a quantidade de vértices.", geoms=(LN, PG),
       params=[Param("enum", "METHOD", "Método", 0,
                     choices=("Distância (Douglas-Peucker)", "Grade (snap)", "Área (Visvalingam)")),
               Param("double", "TOLERANCE", "Tolerância", 1.0)]),
    Op("smooth", "Suavizar", "native:smoothgeometry",
       "Reduz a angularidade de linhas e polígonos.", geoms=(LN, PG),
       params=[Param("int", "ITERATIONS", "Iterações", 1, vmin=1, vmax=10),
               Param("double", "OFFSET", "Deslocamento", 0.25, vmax=0.5),
               Param("double", "MAX_ANGLE", "Ângulo máximo", 180.0, vmax=180)]),
    Op("fix", "Corrigir", "native:fixgeometries",
       "Corrige geometrias inválidas.",
       params=[Param("enum", "METHOD", "Método", 1, choices=("Linework", "Estrutura"))]),
    Op("reproject", "Reprojetar", "native:reprojectlayer",
       "Transforma as coordenadas para outro SRC (altera a fonte de dados).",
       params=[Param("crs", "TARGET_CRS", "SRC de destino")], whole_layer=True),
    Op("dedup", "Duplicadas", "native:deleteduplicategeometries",
       "Exclui feições com geometria idêntica a outra (mantém a primeira).", may_delete=True),
    Op("split", "Dividir", "native:splitwithlines",
       "Divide as feições usando linhas de corte.", geoms=(LN, PG),
       params=[overlay("LINES", "Linhas de corte", geoms=(LN,))]),
]

PREDICATES = ("intersecta", "contém", "disjunto", "igual", "toca", "sobrepõe", "está dentro", "cruza")

# Ícones do tema do QGIS para algoritmos que só têm o ícone genérico do Processing
THEME_ICONS = {
    "extract": "/algorithms/mAlgorithmSelectLocation.svg",
    "smooth": "/mActionDigitizeWithCurve.svg",
    "fix": "/algorithms/mAlgorithmCheckGeometry.svg",
    "reproject": "/mActionSetProjection.svg",
    "dedup": "/mActionDuplicateFeature.svg",
    "split": "/mActionSplitFeatures.svg",
}
