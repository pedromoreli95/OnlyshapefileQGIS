# InPlace Tools — geoprocessamento direto na camada (QGIS 4 / Qt6)

Aplica recorte, dissolver, buffer etc. **na própria camada do projeto**: mesmo ID, mesma simbologia,
rótulos e layouts. Nenhuma camada nova aparece no painel. Várias camadas de uma vez com a mesma máscara.

![Janela](docs/janela.png) ![Detalhes de uma camada](docs/detalhes.png)

## Instalação
1. Baixe `inplace_tools.zip` (raiz deste repositório).
2. QGIS → *Complementos › Gerenciar e instalar complementos › Instalar a partir do ZIP*.
3. Abra pelo ícone na barra, por *Vetor › InPlace Tools* ou clicando com o botão direito numa camada vetorial.

Gerar o ZIP a partir do código: `git archive -o inplace_tools.zip HEAD inplace_tools/`

## Uso
1. **Operação** — clique num dos 12 blocos.
2. **Camadas a modificar** — marque uma ou várias (as selecionadas no painel já vêm marcadas). A busca
   acha nomes exatos ou parecidos (ignora acentos e maiúsculas, aceita palavras soltas e pequenos erros
   de digitação); camadas marcadas continuam sempre à vista. “Só marcadas” esconde o resto. Camadas incompatíveis aparecem em itálico
   com o motivo; a camada de máscara nunca é modificada. O ícone à direita de cada camada mostra o
   estado dela em tempo real.
3. **Parâmetros** — só os da operação escolhida; cada camada de máscara/sobreposição tem sua busca.
4. **Abrangência e segurança** — camada inteira ou só feições selecionadas; backup; salvar na fonte;
   corrigir problemas comuns automaticamente (ligado por padrão).
5. **Aplicar na camada original** faz tudo sozinho: valida, processa, confere, corrige o que for preciso,
   faz o backup e aplica. Só pede confirmação se houver exclusões, resultado vazio, mudança estrutural
   ou gravação na fonte.

O painel de etapas mostra **Validar › Processar › Conferir › Backup › Aplicar**: um ícone geral por etapa
(linha *Geral*) e um por camada, mais uma linha de status com o percentual durante o processamento.
Verde = ok, amarelo = aviso, vermelho = erro, cinza = não executada. **Clique em qualquer ícone** (ou no
nome da camada) para abrir os detalhes: o que aconteceu, o que foi corrigido, onde ficou o backup. Os
ícones das operações são os nativos do QGIS.

Todo o processamento roda **em segundo plano** (aparece na barra de tarefas do QGIS e pode ser
cancelado); o QGIS continua utilizável. Só o passo final de aplicar no buffer de edição roda na thread
principal, como o QGIS exige.

### Correção automática de problemas comuns
| Problema | O que a ferramenta faz |
|---|---|
| Geometria inválida na camada | Corrige antes de processar (o resultado aplicado já sai válido) |
| Geometria inválida na máscara/sobreposição | Corrige numa cópia; a camada original não é alterada |
| Geometria inválida no resultado | Corrige antes de aplicar |
| “Salvar na fonte” com edições suas pendentes | Não salva: deixa no modo de edição, para não gravar suas edições junto |

Desligando a opção, esses casos viram avisos (amarelo) ou erro com a explicação.

## Operações
| Operação | Algoritmo nativo | Geometrias |
|---|---|---|
| Recortar | `native:clip` | todas |
| Diferença | `native:difference` | todas |
| Interseção (opcional: incorporar campos com prefixo) | `native:intersection` | todas |
| Extrair por localização | `native:extractbylocation` | todas |
| Dissolver (por campos ou tudo) | `native:dissolve` | todas |
| Buffer | `native:buffer` | todas |
| Simplificar | `native:simplifygeometries` | linhas, polígonos |
| Suavizar | `native:smoothgeometry` | linhas, polígonos |
| Corrigir geometrias | `native:fixgeometries` | todas |
| Reprojetar | `native:reprojectlayer` | todas (camada inteira) |
| Remover duplicadas | `native:deleteduplicategeometries` | todas |
| Dividir com linhas | `native:splitwithlines` | linhas, polígonos |

### Raster
| Operação | Algoritmo | Observação |
|---|---|---|
| Recortar pela máscara | `gdal:cliprasterbymasklayer` | a mesma máscara pode recortar vetores e rasters juntos |
| Reprojetar | `gdal:warpreproject` | SRC de destino |
| Reamostrar | `gdal:warpreproject` | nova resolução + método |
| Preencher vazios | `gdal:fillnodata` | só raster de uma banda |

O raster original **não é alterado**: o resultado é um GeoTIFF novo ao lado dele
(`<nome>_<operação>_<data>.tif`) e a camada passa a apontar para ele com o **mesmo ID e a mesma
simbologia** — o arquivo original serve de backup. Se o raster não tem NODATA, o recorte define um
(0 ou -9999) para a área fora da máscara não virar valor real; máscara que não cobre o raster é recusada.

## Como funciona
- O algoritmo roda numa **cópia em memória**, nunca registrada no projeto, levando o `fid` original num
  campo auxiliar. O resultado volta para a camada como alteração/exclusão/inclusão de feições
  **no buffer de edição**, num único comando (Ctrl+Z desfaz). Feições preservam seus IDs sempre que
  existe correspondência; feições novas (divisão, multipartes) recebem chave primária nova.
- Por padrão o resultado **fica no modo de edição** para você revisar e salvar. Com “Salvar na fonte”,
  o plugin grava — e se recusa a fazê-lo se a camada já tinha edições suas pendentes.
- **Mudança estrutural** (buffer de pontos/linhas, reprojeção): a fonte original não é tocada; o
  resultado é gravado num GeoPackage novo ao lado dela (`<nome>_<data>.gpkg`) e a camada passa a apontar
  para ele com o **mesmo ID** (layouts, temas e legendas continuam ligados). Em camadas de memória, os
  dados são trocados no próprio provedor.
- **Backup** (padrão: ligado, pasta configurável): Shapefile → copia todos os arquivos auxiliares;
  GeoPackage/PostGIS/memória → exporta só aquela tabela para um `.gpkg` (nunca copia o banco inteiro).
- Geometrias inválidas **não** são descartadas silenciosamente (o Processing faria isso por padrão);
  elas são processadas e contadas nos avisos.

## Limitações conhecidas
- Raster: só arquivos locais lidos pelo GDAL (WMS, PostGIS raster etc. são recusados).
- Mudança estrutural só em OGR (arquivo) e memória; em PostGIS é recusada com aviso.
- Reprojetar e mudanças de tipo de geometria exigem camada inteira e fora do modo de edição.
- Em camada de parte única, resultados multipartes viram várias feições (há aviso).
- Simbologia baseada em regras/campos pode precisar de ajuste após mudança de geometria ou dissolver.
- Aplicar o resultado no buffer de edição roda na thread principal (exigência do QGIS); em camadas com
  centenas de milhares de feições essa etapa final pode levar alguns segundos.
- Operações de atributos (renomear campos, calculadora etc.) não foram incluídas: o QGIS já as faz
  direto na camada.

## Testes
`python3 tests/test_engine.py` (precisa do PyQGIS) cria dados descartáveis e confere: mesmo ID e mesma
quantidade de camadas no projeto, igualdade com o algoritmo nativo, outra tabela do mesmo GeoPackage
intacta, backup com arquivos auxiliares, desfazer, múltiplas camadas, só selecionadas, divisão com PK
nova, interseção com campos, troca de fonte em buffer de pontos e reprojeção, recusas e resultado vazio.
