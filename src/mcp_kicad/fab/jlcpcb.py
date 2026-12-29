"""Perfil de fabricação JLCPCB.

Resolve os `.kicad_dru` de rules/jlcpcb/, aplica no projeto e monta o pacote
de fabricação. Números e tabela de sobretaxa: rules/jlcpcb/README.md.
"""

from __future__ import annotations

import csv
import math
import os
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import board as pcb_file
from .. import kicad_cli
from ..errors import (
    InvalidPath,
    ProfileNotFound,
    RotationTableInvalid,
    RotationTableUnavailable,
    UnexpectedCliOutput,
)
from . import rotations


@dataclass(frozen=True, slots=True)
class Profile:
    slug: str
    filename: str
    description: str


PROFILES: dict[str, Profile] = {
    "2layer": Profile(
        "2layer",
        "jlcpcb-2layer-standard.kicad_dru",
        "2 camadas, 1 oz, dentro do envelope sem sobretaxa. Padrão para quase tudo.",
    ),
    "4layer": Profile(
        "4layer",
        "jlcpcb-4layer-standard.kicad_dru",
        "Multicamada (4 e 6), 1 oz: trilha/espaço 0.09 mm. Sem sobretaxa.",
    ),
    "6layer": Profile(
        "6layer",
        "jlcpcb-4layer-standard.kicad_dru",
        "Multicamada (4 e 6): a JLCPCB não publica número próprio para 6; mesmo arquivo do 4layer.",
    ),
    "absoluto": Profile(
        "absoluto",
        "jlcpcb-limites-absolutos.kicad_dru",
        "Limites físicos da fábrica. COM SOBRETAXA — só quando não couber nos outros.",
    ),
}

DEFAULT_PROFILE = "2layer"


def _rules_dir() -> Path:
    """Diretório das regras, funcionando instalado ou rodando do repo."""
    packaged = Path(__file__).parent.parent / "_rules" / "jlcpcb"
    if packaged.is_dir():
        return packaged
    # Rodando direto do checkout: src/mcp_kicad/fab/ -> ../../../rules/jlcpcb
    from_repo = Path(__file__).parents[3] / "rules" / "jlcpcb"
    if from_repo.is_dir():
        return from_repo
    raise ProfileNotFound(
        "diretório de regras não encontrado (nem empacotado, nem no repo)"
    )


def list_profiles() -> list[dict[str, str]]:
    return [
        {"slug": p.slug, "description": p.description, "default": str(p.slug == DEFAULT_PROFILE)}
        for p in PROFILES.values()
    ]


def rules_text(profile: str = DEFAULT_PROFILE) -> str:
    if profile not in PROFILES:
        raise ProfileNotFound(
            f"perfil '{profile}' desconhecido. Disponíveis: {', '.join(PROFILES)}"
        )
    path = _rules_dir() / PROFILES[profile].filename
    if not path.is_file():
        raise ProfileNotFound(f"arquivo de regras ausente: {path}")
    return path.read_text(encoding="utf-8")


def apply_rules(pcb: str | Path, profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Escreve o perfil como `<projeto>.kicad_dru` ao lado do `.kicad_pcb`.

    O KiCad lê custom rules de um único arquivo por projeto, com esse nome
    exato — não há como linkar. Portanto isto **sobrescreve** regras customizadas
    que já existam no projeto. O original vai para `.kicad_dru.bak` na primeira
    vez; se o `.bak` já existe ele é preservado (senão a 2ª chamada perderia as
    regras do usuário) e o retorno traz `backup_preexistente: True`.
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    text = rules_text(profile)  # valida o perfil antes de mexer em qualquer arquivo
    target = board.with_suffix(".kicad_dru")
    result: dict[str, Any] = {"rules_file": str(target)}
    if target.is_file():
        backup = target.with_suffix(".kicad_dru.bak")
        result["backup"] = str(backup)
        result["backup_preexistente"] = backup.exists()
        if not backup.exists():
            shutil.copy2(target, backup)

    target.write_text(text, encoding="utf-8")
    return result


# Camadas não-cobre que a fábrica precisa. Paste fica fora: serve para stencil
# de montagem, não para fabricação da placa, e a JLC gera a partir do CPL.
NON_COPPER_LAYERS = [
    "F.Mask",
    "B.Mask",
    "F.Silkscreen",
    "B.Silkscreen",
    "Edge.Cuts",
]


def fab_layers(pcb: str | Path) -> list[str]:
    """Lista de camadas que vão para a JLCPCB, derivada do stackup do board.

    Cobre (quantas houver) + máscara + silk + contorno. Sem Fab, Courtyard ou
    User.* — a fábrica não usa e o F.Fab de um board denso passa de 300 KB.
    """
    return [*kicad_cli.copper_layers(pcb), *NON_COPPER_LAYERS]


def export_fab_package(
    pcb: str | Path,
    outdir: str | Path | None = None,
    *,
    zip_name: str = "gerbers.zip",
) -> dict[str, str]:
    """Gera Gerber + Excellon e empacota no zip que a JLCPCB aceita no upload.

    Não gera BOM/CPL: isso exige o esquemático e a resolução de códigos LCSC,
    que é responsabilidade separada (ver README, seção Roadmap).

    Gerber e drill saem em origem absoluta, a mesma do CPL (jlcpcb_export_cpl).
    Pode ser executado de novo no mesmo diretório: o export vai para um
    subdiretório novo e vazio, o zip leva só o que esta execução gerou e
    substitui o anterior de uma vez (uma falha no meio mantém o zip bom).
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    dest = Path(outdir).expanduser().resolve() if outdir else board.parent / "production"
    dest.mkdir(parents=True, exist_ok=True)

    layers = fab_layers(board)

    archive = dest / zip_name
    # Empacota pelo que ESTA execução criou, não por extensão (filtrar por sufixo
    # descarta cobre/máscara/silk quando a extensão Protel está ativa) e nem por
    # "nomes novos" (na 2ª execução os nomes se repetem e o zip sairia vazio).
    # Um subdiretório novo garante que só há arquivos desta execução.
    with tempfile.TemporaryDirectory(prefix=".fab-", dir=dest) as tmp:
        work = Path(tmp)
        kicad_cli.pcb_export_gerbers(board, work, layers=layers, protel_ext=False)
        kicad_cli.pcb_export_drill(board, work)
        produced = sorted(p for p in work.iterdir() if p.is_file())
        if not produced:
            raise InvalidPath(f"nenhum Gerber/drill gerado em {dest}")

        partial = archive.with_name(archive.name + ".tmp")
        try:
            # A JLCPCB quer os arquivos na raiz do zip, sem diretório intermediário.
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as zf:
                for member in produced:
                    zf.write(member, arcname=member.name)
            os.replace(partial, archive)
        finally:
            partial.unlink(missing_ok=True)

        for member in produced:  # os arquivos soltos continuam em `dest`, como antes
            os.replace(member, dest / member.name)

    missing = [
        layer
        for layer in layers
        # O nome do arquivo usa o apelido do usuário quando existe, então a
        # checagem é por camada canônica achatada (F.Cu -> F_Cu).
        if not any(layer.replace(".", "_") in p.name for p in produced)
    ]

    result = {
        "zip": str(archive),
        "directory": str(dest),
        "layers_requested": ", ".join(layers),
        "files": str(len(produced)),
    }
    if missing:
        # Camada renomeada no board sai com o apelido no nome do arquivo, então
        # isto é aviso, não erro: confira antes de enviar para a fábrica.
        result["warning"] = (
            "camadas sem arquivo correspondente pelo nome canônico: "
            + ", ".join(missing)
            + ". Podem ter saído com apelido do board — verifique a lista."
        )
    return result


# --- BOM / CPL ---------------------------------------------------------------

# Nomes de campo LCSC que aparecem em bibliotecas diferentes. Consolidados na
# primeira não-vazia, nesta ordem, numa única coluna "LCSC Part #" do CSV
# final — a JLCPCB só entende uma coluna de código.
LCSC_FIELDS = ["LCSC", "LCSC Part #", "LCSC#", "JLCPCB Part #"]


def _raw_sibling(dest: Path) -> Path:
    """Caminho temporário para a saída crua do kicad-cli, ao lado do CSV final."""
    return dest.with_name(dest.stem + ".raw" + dest.suffix)


def _consolidate_lcsc(row: dict[str, str]) -> str:
    """Primeira coluna não-vazia entre LCSC_FIELDS, nessa ordem."""
    for field in LCSC_FIELDS:
        value = (row.get(field) or "").strip()
        if value:
            return value
    return ""


_BOM_REQUIRED_COLUMNS = ["Reference", "Footprint", "QUANTITY", "Value"]
_CPL_REQUIRED_COLUMNS = ["Ref", "Package", "Side", "Rot", "PosX", "PosY"]


def _require_columns(fieldnames: list[str] | None, required: list[str], *, source: str) -> None:
    """Confere que o CSV do kicad-cli tem as colunas que o parsing espera.

    Uma versão futura do kicad-cli renomeando/removendo coluna vira erro
    MK-FAB-004 explícito aqui — não KeyError cru vazando do csv.DictReader
    pro cliente MCP.
    """
    present = set(fieldnames or [])
    missing = [col for col in required if col not in present]
    if missing:
        raise UnexpectedCliOutput(
            f"{source}: coluna(s) esperada(s) ausente(s) na saída do kicad-cli: "
            f"{', '.join(missing)}. Colunas recebidas: {sorted(present)}."
        )


def _parse_float(value: str, *, designator: str, column: str, source: str) -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise UnexpectedCliOutput(
            f"{source}: {designator}, coluna '{column}' não é numérica "
            f"({value!r}) na saída do kicad-cli."
        ) from exc


def export_bom(sch: str | Path, out_csv: str | Path) -> dict[str, Any]:
    """Gera BOM no layout que a JLCPCB aceita no upload de SMT assembly.

    Colunas de saída: `Designator,Footprint,Quantity,Value,LCSC Part #`. O
    código LCSC é consolidado a partir de LCSC_FIELDS — bibliotecas diferentes
    usam nomes de campo diferentes para o mesmo dado, e a JLCPCB só entende
    uma coluna. Componentes só são agrupados quando Value, Footprint e LCSC
    são iguais: códigos diferentes nunca se juntam. Itens com o mesmo Value e
    Footprint SEM nenhum desses campos preenchido compartilham uma linha (separada
    dos que têm código), com "LCSC Part #" vazio. `missing_lcsc` no retorno conta
    essas LINHAS, não componentes.
    """
    schematic = Path(sch).expanduser().resolve()
    if not schematic.is_file() or schematic.suffix != ".kicad_sch":
        raise InvalidPath(f".kicad_sch não encontrado: {schematic}")

    dest = Path(out_csv).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = _raw_sibling(dest)

    fields = ["Reference", "Footprint", "QUANTITY", "Value", *LCSC_FIELDS]
    # Agrupar também pelo LCSC: só por Value+Footprint o kicad-cli junta códigos
    # diferentes na mesma célula ("C15850,C99999") e esconde o item sem código
    # dentro do grupo. Assim os itens sem LCSC ficam numa linha separada da dos que
    # têm código, e essa linha entra em missing_lcsc.
    kicad_cli.sch_export_bom_fields(
        schematic,
        raw,
        fields=",".join(fields),
        group_by=",".join(["Value", "Footprint", *LCSC_FIELDS]),
        exclude_dnp=True,
        ref_range_delimiter="",
    )

    try:
        with raw.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            _require_columns(reader.fieldnames, _BOM_REQUIRED_COLUMNS, source="jlcpcb_export_bom")
            rows = list(reader)
    finally:
        raw.unlink(missing_ok=True)

    missing_lcsc = 0
    out_rows: list[dict[str, str]] = []
    for row in rows:
        lcsc = _consolidate_lcsc(row)
        if not lcsc:
            missing_lcsc += 1
        out_rows.append(
            {
                "Designator": row.get("Reference", ""),
                "Footprint": row.get("Footprint", ""),
                "Quantity": row.get("QUANTITY", ""),
                "Value": row.get("Value", ""),
                "LCSC Part #": lcsc,
            }
        )

    header = ["Designator", "Footprint", "Quantity", "Value", "LCSC Part #"]
    with dest.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(out_rows)

    result: dict[str, Any] = {
        "path": str(dest),
        "rows": len(out_rows),
        "missing_lcsc": missing_lcsc,
    }
    if missing_lcsc:
        result["warning"] = (
            f"{missing_lcsc} linha(s) sem código LCSC — a JLCPCB exige LCSC "
            "Part # para SMT assembly."
        )
    return result


_ADJUSTED_LIMIT = 50


def _find_placement(
    placements: list[tuple[str, tuple[float, float], tuple[float, float] | None, bool]],
    designator: str,
    pos_x: float,
    pos_y: float,
) -> tuple[tuple[float, float] | None, bool] | None:
    """(centro no quadro do CPL ou `None`, tem pad custom); `None` se não achou o footprint.

    Casa por referência E origem (o board tem Y para baixo, o pos sai invertido): referência
    repetida não pode confundir.
    """
    for reference, (x, y), centre, custom in placements:
        if reference == designator and math.dist((x, -y), (pos_x, pos_y)) <= 0.01:
            return None if centre is None else (centre[0], -centre[1]), custom
    return None


def export_cpl(pcb: str | Path, out_csv: str | Path) -> dict[str, Any]:
    """Gera CPL (posições de montagem) no centro dos pads, com a rotação da JLCPCB corrigida.

    Colunas de saída: `Designator,Mid X,Mid Y,Rotation,Layer`, em origem
    ABSOLUTA, a mesma dos Gerbers e do drill do pacote (jlcpcb_export_fab_package).
    `Mid X`/`Mid Y` são o centro da caixa formada pelos centros dos pads soldados (ver
    board.soldered_centre), lidos do `.kicad_pcb`, e não a origem do footprint que o
    `kicad-cli` entrega. Não contam NPTH, abertura só de pasta, furo sem anel (pino-guia) e
    furo coberto pela máscara (via térmica). Footprint sem pad soldado mantém a origem. Com
    pad `custom` soldado também mantém, e vem um `warning` com os designators. Se não for
    achado no arquivo (referência + origem), mantém a posição do `kicad-cli` e vem `warning`.
    `position_adjusted` traz os 50 maiores deslocamentos (de 0,01 mm para cima), do maior para
    o menor; `position_adjusted_total` conta todos.

    A correção de rotação depende da tabela baixada por rotations.fetch_table() (tool
    jlcpcb_fetch_rotations). Se ela não estiver em cache, o CPL ainda é
    gerado — sem NENHUMA correção — mas o retorno vem com `warning` explícito:
    silêncio aqui vira placa montada com componentes girados errado.

    A tabela também traz offset X/Y para algumas linhas. **O offset NÃO é
    aplicado** — só a rotação. Motivo: a posição gravada é o centro dos pads,
    e somar o offset poderia contar o mesmo deslocamento duas vezes (ver
    docs/rotacoes-cpl.md). Quando um footprint casa com uma correção que tem offset,
    o designator entra em `corrections_applied` com `offset_pendente`
    preenchido, e o retorno vem com `warning` nomeando quem precisa de
    conferência manual de posição antes da montagem.

    `corrections_applied` no retorno lista, por designator, a rotação crua do
    kicad-cli e a rotação final gravada no CSV — é o antes/depois para
    auditoria antes de enviar para a fábrica.
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    dest = Path(out_csv).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = _raw_sibling(dest)

    kicad_cli.pcb_export_pos(board, raw, exclude_dnp=True)

    table: list[rotations.Correction] = []
    warnings: list[str] = []
    try:
        table = rotations.load_table()
    except (RotationTableUnavailable, RotationTableInvalid) as exc:
        warnings.append(
            "nenhuma correção de rotação aplicada — tabela indisponível "
            f"({exc}). Rode jlcpcb_fetch_rotations e gere o CPL de novo antes "
            "de enviar para montagem."
        )

    try:
        with raw.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            _require_columns(reader.fieldnames, _CPL_REQUIRED_COLUMNS, source="jlcpcb_export_cpl")
            rows = list(reader)
    finally:
        raw.unlink(missing_ok=True)

    placements = list(
        pcb_file.placements(pcb_file.parse(board.read_text(encoding="utf-8")))
    )
    applied: list[dict[str, Any]] = []
    adjusted: list[dict[str, Any]] = []
    not_found: list[str] = []
    custom_pads: list[str] = []
    offset_pending: list[str] = []
    out_rows: list[dict[str, str]] = []
    for row in rows:
        designator = row["Ref"]
        # Package no pos file já vem sem prefixo de lib, diferente do
        # Footprint do BOM — corta no ":" mesmo assim, por segurança.
        package = row["Package"].split(":", 1)[-1]
        side = row["Side"].strip().lower()
        rot_original = _parse_float(
            row["Rot"], designator=designator, column="Rot", source="jlcpcb_export_cpl"
        )
        pos_x = _parse_float(
            row["PosX"], designator=designator, column="PosX", source="jlcpcb_export_cpl"
        )
        pos_y = _parse_float(
            row["PosY"], designator=designator, column="PosY", source="jlcpcb_export_cpl"
        )

        match = _find_placement(placements, designator, pos_x, pos_y)
        centre, custom = match or (None, False)
        if match is None:
            not_found.append(designator)
        elif custom:
            custom_pads.append(designator)
        if centre is not None:
            shift = math.dist((pos_x, pos_y), centre)
            if shift >= 0.01:
                adjusted.append(
                    {
                        "designator": designator,
                        "mid_original": [round(pos_x, 4), round(pos_y, 4)],
                        "mid_corrigido": [round(centre[0], 4), round(centre[1], 4)],
                        "deslocamento_mm": round(shift, 4),
                    }
                )
                pos_x, pos_y = centre

        correction = rotations.find_correction(package, table) if table else None
        rot_corrected = rotations.corrected_rotation(rot_original, side, correction)

        if correction is not None:
            entry: dict[str, Any] = {
                "designator": designator,
                "package": package,
                "rotation_original": rot_original,
                "rotation_corrigida": rot_corrected,
            }
            if correction.offset_x != 0 or correction.offset_y != 0:
                entry["offset_pendente"] = {
                    "offset_x": correction.offset_x,
                    "offset_y": correction.offset_y,
                }
                offset_pending.append(designator)
            applied.append(entry)

        out_rows.append(
            {
                "Designator": designator,
                "Mid X": f"{pos_x:.4f}",
                "Mid Y": f"{pos_y:.4f}",
                "Rotation": f"{rot_corrected:.2f}",
                "Layer": side,
            }
        )

    if not_found:
        warnings.append(
            "footprint não encontrado no .kicad_pcb (referência + origem) para "
            + ", ".join(not_found)
            + " — Mid X/Mid Y ficou como o kicad-cli informou. Confira antes de "
            "mandar para montagem."
        )

    if custom_pads:
        warnings.append(
            "pad custom (o `at` dele não é o centro do cobre) em "
            + ", ".join(custom_pads)
            + " — Mid X/Mid Y é a origem do footprint. Confira na prévia da montagem "
            "antes de pedir."
        )

    if offset_pending:
        warnings.append(
            "offset de posição da tabela NÃO foi aplicado para "
            + ", ".join(offset_pending)
            + " — só a rotação foi corrigida. Somar o offset ao centro dos pads "
            "poderia contar duas vezes. Confira na prévia da montagem antes de pedir "
            "(ver docs/rotacoes-cpl.md)."
        )

    header = ["Designator", "Mid X", "Mid Y", "Rotation", "Layer"]
    with dest.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=header)
        writer.writeheader()
        writer.writerows(out_rows)

    result: dict[str, Any] = {
        "path": str(dest),
        "rows": len(out_rows),
        "corrections_applied": applied,
        "position_adjusted": sorted(adjusted, key=lambda e: -e["deslocamento_mm"])[
            :_ADJUSTED_LIMIT
        ],
        "position_adjusted_total": len(adjusted),
    }
    if warnings:
        result["warning"] = " ".join(warnings)
    return result
