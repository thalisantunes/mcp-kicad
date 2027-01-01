# Regras de fabricação — Seeed Studio (Seeed Fusion)

| Arquivo | Quando usar |
|---|---|
| `seeed-2layer.kicad_dru` | Placa de 2 camadas, 1 oz. Padrão. |
| `seeed-4layer.kicad_dru` | Placa de 4 camadas, 1 oz. |

**São perfis de capacidade da fábrica, não de envelope "sem sobretaxa".** A
Seeed não publica tabela de sobretaxas: passar no DRC não garante o preço. Não
há `.kicad_dru` nem plugin oficial da Seeed; estes arquivos foram escritos a
partir das páginas abaixo.

**Rode `validate` ou `pcb_drc` antes de aplicar um perfil.** Custom rules do
KiCad substituem limites mais rígidos de netclass/board (testado: um clearance
de netclass de 3 mm some do DRC depois de aplicar). O KiCad trata teardrop como
trilha: ao repreencher as zonas, ele usa o espaçamento da fábrica, não o da
netclass. O preenchimento das outras zonas não muda.

## Fontes

Todas verificadas em **01/01/2027**.

- **W** — [Wiki: Service for Fusion PCB](https://wiki.seeedstudio.com/Service_for_Fusion_PCB/) (atualizada em 16/09/2026)
- **S** — [Fusion PCB Specification](https://support.seeed.cc/portal/en/kb/articles/fusion-pcb-specification) (atualizada em 04/12/2026)
- **B** — [BOM para pedidos PCBA](https://support.seeed.cc/portal/en/kb/articles/how-do-i-prepare-the-bill-of-materials-bom-file-for-seeed-fusion-pcba-orders)
- **P** — [Arquivo Pick and Place](https://support.seeed.cc/portal/en/kb/articles/how-do-i-export-pcb-pick-and-place-xy-files-for-seeed-fusion-pcba-orders)
- **T** — [Template de BOM](https://statics3.seeedstudio.com/files/20184/2018.xlsx)

`support.seeed.cc` é o portal de suporte da Seeed, linkado pela wiki.

## Números usados nas regras (FR-4, serviço padrão)

| Parâmetro | Valor na regra | Publicado | Fonte | Verificado em |
|---|---|---|---|---|
| Trilha/espaço externo, 1 oz | 0.1016 mm | 4/4 mil | W | 01/01/2027 |
| Largura de trilha interna, 4 camadas (também no perfil 2layer, onde só age se a placa tiver camadas internas) | 0.1524 mm | 6 mil (só largura) | S | 01/01/2027 |
| Furo de via mínimo | 0.2 mm | faixa 0.2–0.5 mm | S | 01/01/2027 |
| Anel anular de via | 0.1 mm | >= 0.1 mm | S | 01/01/2027 |
| Anel anular de PTH | 0.152 mm | >= 0.152 mm | S | 01/01/2027 |
| Furo PTH (só furo redondo) | 0.2–5.8 mm | 0.2–5.8 mm | S, W | 01/01/2027 |
| Furo NPTH mínimo (sem máximo) | 0.2 mm | 0.2–6.3 mm; maior é fresado | S, W | 01/01/2027 |
| Slot metalizado mínimo | 0.65 mm | >= 0.65 mm | S, W | 01/01/2027 |
| Slot não metalizado mínimo | 0.8 mm | >= 0.8 mm | S, W | 01/01/2027 |
| Furo castellated mínimo | 0.5 mm | >= 0.5 mm | S, W | 01/01/2027 |
| Furo a furo, vias | 0.3 mm | 0.3 mm | S | 01/01/2027 |
| Furo a furo, PTH (só entre furos redondos) | 0.45 mm | 0.45 mm | S | 01/01/2027 |
| Cobre à borda roteada | 0.3 mm | >= 0.3 mm | W, S | 01/01/2027 |
| Silk: espessura de texto | 0.1016 mm | >= 0.1016 mm | S, W | 01/01/2027 |
| Silk: altura de texto | 0.5842 mm | >= 0.5842 mm | S, W | 01/01/2027 |
| Silk a pad | 0.1524 mm | >= 0.1524 mm | S | 01/01/2027 |

## Publicado, mas fora das regras

| Item | Valor | Por quê |
|---|---|---|
| Trilha/espaço externo 2 oz / 3 oz | 10/10 e 15/15 mil (W, S) | Os perfis são só de 1 oz. |
| Furo metalizado a trilha | >= 12 mil (S) | A própria Seeed pede para confirmar a referência da medida; e, como aviso, a regra rebaixaria o limite de furo do projeto. |
| Ponte de máscara | S: 3,5 mil (verde); W: 0.10 mm com opção, 0.32 mm sem | As fontes divergem. |
| Tamanho de placa | 10x10 a 500x500 mm (W, S); 1, 2, 4 e 6 camadas (S) | Não é regra de DRC útil aqui. |
| Espessura de linha de silk em desenhos | >= 0.1016 mm | A regra `text_thickness` só cobre texto. |

## O que o DRC destes perfis não cobra

- Via com furo acima de 0.5 mm.
- Distância entre furo de via e furo de PTH.
- Espessura de linha de silk (só a do texto).
- Distância de cobre gráfico (desenhos em camada de cobre) à borda.
- Espaçamento que não envolve trilha em camada externa (pad a pad, via a pad) e
  qualquer espaçamento em camada interna na placa de 4 camadas: fica com a
  netclass.
- Trilha a plano de cobre (zona): fica com a netclass e a zona do projeto.
- Plano de cobre a menos de 0.3 mm da borda: fica com o limite da placa (0.5 mm no
  padrão do KiCad). Nos dois casos, a regra mudaria o preenchimento das zonas.
- Comprimento de slot metalizado (sem máximo publicado) e distância entre furos quando
  um deles é slot (o KiCad só mede entre furos redondos).
- Caixa de texto, tabela e cota na serigrafia perto de pad.
- O que o projeto põe em `ignore` no `.kicad_pro`: continua ignorado, mesmo com regra
  no perfil.

**Reprovação a confirmar:** via térmica de footprint é pad PTH para o KiCad. Com
furo de 0.2 mm e pad de 0.5 mm ela reprova no anel de 0.152 mm, embora a mesma
geometria passe como via. A Seeed não diz qual limite vale: pergunte antes de
pedir.

## Sem fonte

Não há número publicado (ou ele é só de documentação legada), então nada foi
estimado: tabela de sobretaxas e envelope sem sobretaxa; diâmetro mínimo de via;
trilha/espaço em 4 oz; espaçamento interno (S e W publicam só a
largura); camadas internas em placas de 6 camadas; cobre a V-cut; unidades e
separação PTH/NPTH do Excellon; nomes das camadas de paste; nomes de coluna e
rotação do CPL.

## Arquivos do pedido

| Arquivo | O que a Seeed pede | O que o MCP gera |
|---|---|---|
| Gerber (S, W) | RS-274X/X2 em ZIP com a furação; `GTL GBL GL2 GL3 GTS GBS GTO GBO`; contorno `GML` ou `GKO` | `seeed-gerbers.zip`, contorno em `GKO`; internas `GLn` |
| Furação (S, W) | Excellon `.TXT` | `.TXT` com as unidades padrão do `kicad-cli` (mm), PTH e NPTH juntos |
| BOM (B, T) | xlsx/xls/csv; `Designator, MPN/Seeed SKU, Qty, Link`; designators separados por vírgula; colunas A–C sem célula vazia | CSV nesse layout, com cabeçalho; `Qty` por placa |
| CPL (P) | só para SMT; designator, X/Y, rotação e lado, com unidade e origem consistentes | CSV `Designator,Mid X,Mid Y,Rotation,Layer`, só SMT (atributo do footprint), mm, origem absoluta; Mid X/Mid Y é a origem do footprint, não o centro da peça |

Os **nomes de coluna do CPL são escolha nossa** (a Seeed não os publica), e
**nenhuma correção de rotação** é aplicada (a Seeed não publica regra de
rotação): confira a rotação antes de pedir a montagem. Mid X/Mid Y é a origem do
footprint, não o centro da peça: confira conectores e footprints com origem
deslocada. A extensão `GL4`/`GL5` de
placas de 6 camadas segue o padrão de `GL2`/`GL3`, sem fonte própria. Acima de 6
camadas o pacote sai com aviso, porque a Seeed não as publica.

O filtro de SMT segue o atributo do footprint (`--smd-only`): SMD com pads de
furo entra; through-hole e footprint **sem atributo** ficam de fora e aparecem em
`left_out`. Confira se algum deles é SMT. DNP e footprint com *Exclude from position
files* não vão para o CPL nem para `left_out`.

Informe à Seeed que o CPL está em mm e na origem absoluta, e confira fiduciais e
test points na lista.

- **Cabeçalho do BOM:** B diz para não incluir cabeçalhos (`headers`), mas o
  template T traz a linha de cabeçalho. Seguimos o template.
- **Quantidade por painel** não é calculada.
- **Value com aspas** (ex.: `Header 0.1"`) impede o CPL: o `kicad-cli` não as
  escapa no CSV, e a tool para com erro citando a referência.
- **Arquivos soltos** antigos podem continuar em `production/seeed`: envie o
  `seeed-gerbers.zip`, não a pasta.
