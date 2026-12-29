# Regras de fabricação — JLCPCB

Três perfis `.kicad_dru`, do mais seguro ao mais agressivo:

| Arquivo | Slug | Quando usar |
|---|---|---|
| `jlcpcb-2layer-standard.kicad_dru` | `2layer` | Placa de 2 camadas, 1 oz. Padrão para quase tudo. |
| `jlcpcb-4layer-standard.kicad_dru` | `4layer`, `6layer` | Multicamada (4 e 6). A JLCPCB não publica número próprio para 6. |
| `jlcpcb-limites-absolutos.kicad_dru` | `absoluto` | Só quando o design não couber nos anteriores **e** você aceitar sobretaxa. |

Fontes usadas nas tabelas e nos comentários dos arquivos, lidas em **29/12/2026**:

- **CAP**: [PCB Manufacturing & Assembly Capabilities](https://jlcpcb.com/capabilities/pcb-capabilities)
- **CHG**: [In what cases will there be charged extra?](https://jlcpcb.com/help/article/in-what-cases-will-there-be-charged-extra)

## Como aplicar

No PCB Editor: **File → Board Setup → Design Rules → Custom Rules**, colar o
conteúdo do arquivo. O KiCad grava as regras em `<projeto>.kicad_dru` ao lado
do `.kicad_pcb` — ou seja, o arquivo do projeto é sobrescrito, não linkado.

Pela CLI, para rodar DRC com as regras de um projeto:

```bash
kicad-cli pcb drc --severity-error --exit-code-violations placa.kicad_pcb
```

## A distinção que importa: capacidade ≠ preço de tabela

A JLCPCB publica a **capacidade de processo** (o que a fábrica consegue) e cobra
extra por parte dela. Os perfis padrão ficam no **envelope sem sobretaxa**: onde
há "recomendado" e "mínimo", usam o mínimo que não gera cobrança.

| Condição | Custo extra | Fonte, 29/12/2026 |
|---|---|---|
| Trilha ou espaço 3.0–3.5 mil, multicamada 4–8 camadas | +20% do pedido | CHG |
| Trilha ou espaço 3.0–3.5 mil, 10+ camadas | +30% do pedido | CHG |
| Furo de via de 0.1 ou 0.15 mm, com qualquer diâmetro | cobrado | CAP |
| Furo de via de 0.2 ou 0.25 mm **e** diâmetro < 0.45 mm | cobrado | CAP |

Por isso os perfis padrão travam a via em **0.2 / 0.45 mm**.

## Valores dos perfis

| Regra | 2 camadas | Multicamada | Absoluto | Fonte, 29/12/2026 |
|---|---|---|---|---|
| Trilha/espaço | 0.10 | 0.09 | 0.10 externas / 0.09 internas | CAP; CHG (0.09 mm > 3.5 mil) |
| Furo / diâmetro de via | 0.2 / 0.45 | 0.2 / 0.45 | 0.15 / 0.25 | CAP |
| Anel de via (por lado) | 0.05 | 0.05 | 0.05 | derivado, ver abaixo |
| Anel de pad metalizado (por lado) | 0.18 | 0.15 | 0.18 | CAP |
| Broca | 0.2–6.3 | 0.2–6.3 | 0.15–6.3 | CAP |
| NPTH / castellated, furo mínimo | 0.5 | 0.5 | 0.5 | CAP |
| Furo a furo: vias / pads | 0.2 / 0.45 | 0.2 / 0.45 | sem regra | CAP |
| Furo a trilha: via / NPTH / PTH | 0.2 / 0.2 / 0.28 | 0.2 / 0.2 / 0.28 | sem regra | CAP (PTH: 0.35 recomendado) |
| Furo a cobre interno: via / PTH | — | 0.2 / 0.3 | sem regra | CAP |
| Pad SMD a pad SMD, redes diferentes | 0.15 | 0.15 | sem regra | CAP |
| Pad a trilha | 0.1 | 0.1 | sem regra | CAP (1 oz) |
| Ponte de máscara | 0.10 | 0.10 | sem regra | CAP |
| Silk: linha / altura de texto | 0.15 / 1.0 | 0.15 / 1.0 | 0.15 / 1.0 | CAP |
| Silk a pad | 0.15 | 0.15 | sem regra | CAP |
| Cobre à borda roteada (V-cut: 0.4, sem regra) | 0.2 | 0.2 | 0.2 | CAP |

Valores em mm, cobre de 1 oz.

A CAP não publica distância de furo entre **via e pad**; os perfis não têm regra para isso.

## Outras capacidades (sem regra nos perfis)

| Parâmetro | Valor | Fonte |
|---|---|---|
| Trilha/espaço, 2 oz | 0.16 (2 camadas) / 0.15 (multicamada) | CAP, 29/12/2026 |
| Broca, 1 camada | 0.3–6.3 mm | CAP, 29/12/2026 |
| Furo de via preferencial | 0.2 mm | CAP, 29/12/2026 |
| Via preenchida e tampada | padrão em 6 camadas ou mais | CAP, 29/12/2026 |

## Sobre o anel anular

São duas regras, porque são dois números diferentes (`annular_width` é por lado):

- **Via:** a CAP pede diâmetro 0.1 mm maior que o furo (0.15 preferível), ou seja
  `0.1 / 2 = 0.05 mm` por lado (derivado). O que evita a sobretaxa é o par
  furo/diâmetro (0.2 / 0.45), não o anel: uma via 0.3 / 0.5 tem 0.10 e é isenta.
- **Pad metalizado de componente** (CAP, PTH 1 oz): 2 camadas, recomendado 0.25,
  mínimo absoluto 0.18; multicamada, recomendado 0.20, mínimo absoluto 0.15.
  O perfil absoluto usa 0.18 porque não sabe quantas camadas a placa tem.

## Estrutura das regras

- [KiCad DRC rules for JLCPCB (gist darkxst)](https://gist.github.com/darkxst/f713268e5469645425eed40115fb8b49) — base da estrutura
- [MuratovAS/KiCad-DRC-Rules](https://github.com/MuratovAS/KiCad-DRC-Rules) — regras 4 camadas com PCBs de teste PASS/FAIL
- [labtroll/KiCad-DesignRules](https://github.com/labtroll/KiCad-DesignRules)

**Verificado em:** 29/12/2026. A JLCPCB muda capacidade e tabela de sobretaxa
sem aviso — revalidar antes de um lote grande.
