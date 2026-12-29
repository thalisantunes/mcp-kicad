# Correção de rotação de footprint no CPL (JLCPCB)

O `kicad-cli pcb export pos` grava no CPL a rotação do footprint como ela
está no `.kicad_pcb`. A JLCPCB (assim como outras montadoras que herdam a
mesma convenção) espera outro ângulo para vários encapsulamentos — SOT-23,
DFN, QFN, SOP... — porque a orientação "0°" da pegada JLCPCB nem sempre bate
com a orientação "0°" do footprint padrão do KiCad. Sem correção, a máquina
de pick-and-place gira o componente errado e a solda sai invertida (pino 1
no lugar do pino oposto, por exemplo).

## De onde vem a tabela

A lógica é uma **porta de ideia**, não uma cópia de código, do
[`matthewlai/JLCKicadTools`](https://github.com/matthewlai/JLCKicadTools)
(usado internamente pelo [`kicad-jlcpcb-tools`](https://github.com/Bouni/kicad-jlcpcb-tools)),
arquivo `jlc_kicad_tools/cpl_rotations_db.csv`, no commit `500a9ff`.

Esse arquivo é **GPL-3.0**. O `mcp-kicad` é MIT, então o CSV **não é
embarcado no repo** — embarcar violaria a licença do projeto. Em vez disso:

- `rotations.fetch_table()` (tool `jlcpcb_fetch_rotations`) baixa o CSV
  direto do GitHub, **fixo nesse commit** (hash completo em
  `rotations.TABLE_COMMIT`, não em `master`: um commit futuro do projeto de
  origem mudaria o CPL sem aviso), com `urllib.request` (stdlib, sem
  dependência nova) e grava em `$XDG_CACHE_HOME/mcp-kicad/cpl_rotations_db.csv`,
  com fallback `~/.cache/mcp-kicad/` quando `XDG_CACHE_HOME` não está definida.
- `rotations.load_table()` só lê esse cache. Se não existir, o erro
  `MK-FAB-002` (`RotationTableUnavailable`) pede para rodar o fetch antes.
- O CSV baixado **nunca é commitado**. Se aparecer dentro do repo, é bug —
  ele deveria estar só no cache do usuário.

A lógica de matching (`find_correction`) e a matemática de correção
(`corrected_rotation`), em `src/mcp_kicad/fab/rotations.py`, foram escritas
do zero para este projeto.

## A matemática, na ordem exata das operações

Para cada linha do CPL, com `rot` = ângulo cru do `kicad-cli` e `side` ∈
{top, bottom}:

1. **Espelha para bottom, se for o caso**: `rot = (180 - rot) % 360`.
2. **Aplica a correção da tabela, se houve match**: `rot = (rot +
   correction.rotation) % 360`.
3. **Normaliza para `[0, 360)`**, sempre — com ou sem correção, com ou sem
   flip de bottom.

A ordem importa: espelhar depois de corrigir dá um resultado diferente de
corrigir depois de espelhar, porque a correção da tabela é definida em
relação à orientação do footprint como desenhado (before qualquer
espelhamento de montagem).

### Matching contra a tabela

`find_correction(footprint, table)` testa em dois passes:

1. **Ancorado**: cada padrão da tabela é testado como `re.search(f"(?:{padrão})$", footprint)` — o footprint precisa **terminar** exatamente onde o padrão termina. Isso favorece naturalmente a entrada mais específica: `^SOT-23-5$` bate com "SOT-23-5", mas `^SOT-23` sozinho (sem `$` no próprio padrão) só bate aqui se o footprint for literalmente "SOT-23".
2. **Cru** (fallback, só roda se o passe 1 não achou nada): `re.search(padrão, footprint)` sem âncora de fim — pega o caso comum de prefixo/substring, como `^SOT-23` casando com "SOT-23-5".

A primeira entrada que casar em cada passe vence — não acumula correções de
múltiplas linhas. Um padrão com regex inválido é ignorado (não derruba o
matching das demais linhas).

**Regressão verificada:** `^DFN-` (com hífen) **não** casa com
`DFN2510A-10_...` — falta o hífen logo após "DFN". É fácil escrever esse
matching errado com substring simples e aplicar correção onde não deveria.

## Duas armadilhas do `kicad-cli` já verificadas contra o KiCad 10.0.5

Verificadas manualmente antes de escrever este código — não redescobrir:

1. **O `kicad-cli` já inverte o eixo Y.** Exemplo real: footprint C503 em
   `at=(84.61, 74.47)` no `.kicad_pcb`, saída do CLI `PosX=84.61,
   PosY=-74.47` — o `y` do board com o sinal trocado, que é o sinal dos
   Gerbers. **Não reaplique nenhuma transformação de Y por cima disso.**
   Fazer isso monta a placa espelhada.
2. **O `kicad-cli` NÃO espelha o ângulo do bottom.** Ele exporta o ângulo
   cru do footprint, como gravado no `.kicad_pcb`, mesmo para componentes em
   `B.Cu`. A transformação de bottom (passo 1 da matemática acima) é
   responsabilidade deste módulo, não do `kicad-cli`.

## Origem das coordenadas do pacote de fabricação

Gerber, drill e CPL saem na **mesma origem, a absoluta**: Gerber e drill são o
padrão do `kicad-cli`, e o CPL é gerado **sem** `--use-drill-file-origin`. A aux
origin do board é ignorada de propósito.

O motivo é o quadro de coordenadas ser um só dentro do pacote. Antes, o CPL
saía na aux origin e os Gerbers na absoluta; num board com aux origin diferente
de zero, como o `CM5_MINIMA_3` (`(78.15, 81.35)`), o `Mid X`/`Mid Y` do C503
valia `(6.46, 6.88)` enquanto o contorno do Gerber ia de X 76 a 135: o CPL caía
fora da placa do próprio pacote. Em board sem aux origin os dois quadros
coincidem, e por isso o erro não aparecia em testes simples.

Consequência: o `Mid Y` sai com o sinal do Gerber, negativo para componentes
abaixo da origem da página (C503: `Mid X=84.61, Mid Y=-74.47`).

## Valores conferidos contra o board real (`CM5_MINIMA_3`)

| Designator | Package | Side | Rot cru | Correção | Rot final |
|---|---|---|---:|---:|---:|
| U405 | SOT-23-5 | top | 180 | −90 | 90 |
| U701 | SOT-23-6 | top | 180 | −90 | 90 |
| U602 | SOT-353_SC-70-5 | top | 180 | +180 | 0 |
| U702 | DFN-8-1EP_2x2mm... | top | −90 | +270 | 180 |
| D401/D402 | DFN2510A-10... | top | 180 | nenhuma (`^DFN-` não casa) | 180 |
| D403 | DFN2510A-10... | **bottom** | 0 | nenhuma | 180 (só flip de bottom) |

## Posição: centro dos pads soldados

O `kicad-cli` entrega a **origem do footprint**, que em conectores, barras de
pinos e footprints customizados pode ficar longe do corpo. `export_cpl` grava em
`Mid X`/`Mid Y` o **centro da caixa formada pelos centros dos pads soldados**
(caixa medida nos eixos do footprint e depois girada com ele, então o ponto no
corpo não muda com a rotação):

- pad soldado = tem camada de cobre (`*.Cu`). Ficam fora:
  - `np_thru_hole` e abertura só de pasta;
  - `thru_hole` sem anel (`size` menor ou igual ao `drill` nos dois eixos), como
    pino-guia plástico;
  - `thru_hole` sem nenhuma camada `*.Mask` (coberto pela máscara), como via
    térmica do footprint. Pad SMD sem máscara continua contando;
- footprint sem pad soldado mantém a origem, sem aviso;
- footprint com pad `custom` soldado mantém a origem e vem um `warning` com os
  designators: o `at` desse pad é a âncora, não o centro do cobre. Confira esses
  na prévia;
- o footprint é achado por referência **e** origem (tolerância de 0,01 mm), para
  referência repetida não confundir; se não for achado, a posição do `kicad-cli`
  fica e o retorno vem com `warning`;
- diferença abaixo de 0,01 mm não conta; os 50 maiores saem em
  `position_adjusted` (`mid_original`, `mid_corrigido`, `deslocamento_mm`), do
  maior para o menor, e `position_adjusted_total` conta todos;
- o `Mid Y` continua com o sinal do Gerber.

A geometria vem do `.kicad_pcb`, lido só para leitura (sem SWIG) pelo mesmo
leitor que o `validate` usa (`src/mcp_kicad/board.py`).

**Fontes.** A JLCPCB só diz "The X/Y coordinate of the component centroid"
([Pick & Place File](https://jlcpcb.com/help/article/pick-place-file-for-pcb-assembly),
lida em 29/12/2026), sem definir centro de quê. A
[PR 876 do `kicad-jlcpcb-tools`](https://github.com/Bouni/kicad-jlcpcb-tools/pull/876)
mediu a biblioteca da fábrica: "99.9% have their origin within 0.05 mm of the
center of the box spanned by their pad centers" (85.215 encapsulamentos). É
evidência de terceiros, não regra publicada.

Não há medida nossa que prove a regra: por isso a prévia da montagem continua
sendo a conferência final.

**Limite conhecido.** Via térmica aberta na máscara conta como pad. Em 15
footprints Molex da biblioteca do KiCad (Mini-Fit Sr e Sabre), a variante com
vias térmicas sai de 0,13 a 1,05 mm fora do ponto da variante sem elas.

Confira a prévia da montagem no site antes de pedir.

### Offset da tabela: lido, mas nunca aplicado

Algumas entradas do CSV de origem trazem, além da rotação, um offset X/Y.

`rotations.Correction` carrega `offset_x`/`offset_y` e `load_table()` os lê
normalmente, mas **`export_cpl` nunca os aplica em `Mid X`/`Mid Y`** — é
decisão deliberada: a posição gravada já é o centro dos pads, e somar o offset
poderia contar o mesmo deslocamento duas vezes. Não há confirmação da convenção
com que esses offsets foram calibrados, e deslocar um componente com base em
palpite é pior do que não deslocar.

Quando um footprint casa com uma entrada da tabela que tem offset
diferente de zero, `export_cpl` ainda aplica a correção de **rotação**
normalmente, mas marca a entrada correspondente em `corrections_applied`
com `offset_pendente: {offset_x, offset_y}` e o retorno vem com `warning`
nomeando os designators afetados — para deixar explícito que, para eles, só
a rotação foi corrigida e a posição (o centro dos pads) precisa de conferência
manual antes da montagem.
