"""Perfil de fabricação Seeed Studio (Seeed Fusion).

Resolve os `.kicad_dru` de rules/seeed/, aplica no projeto e monta pacote, BOM e
CPL. Números, formatos e o que não tem fonte: rules/seeed/README.md.
"""

from __future__ import annotations

import csv
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from .. import kicad_cli
from ..errors import InvalidPath, ProfileNotFound
from . import jlcpcb

PROFILES: dict[str, jlcpcb.Profile] = {
    "2layer": jlcpcb.Profile(
        "2layer",
        "seeed-2layer.kicad_dru",
        "2 camadas, 1 oz. Capacidade da fábrica (a Seeed não publica sobretaxas).",
    ),
    "4layer": jlcpcb.Profile(
        "4layer",
        "seeed-4layer.kicad_dru",
        "4 camadas, 1 oz: trilha mín. 0.1524 mm interna e 0.1016 mm externa. Capacidade.",
    ),
}

DEFAULT_PROFILE = "2layer"


def _rules_dir() -> Path:
    """Diretório das regras, funcionando instalado ou rodando do repo."""
    packaged = Path(__file__).parent.parent / "_rules" / "seeed"
    if packaged.is_dir():
        return packaged
    from_repo = Path(__file__).parents[3] / "rules" / "seeed"
    if from_repo.is_dir():
        return from_repo
    raise ProfileNotFound("diretório de regras não encontrado (nem empacotado, nem no repo)")


def list_profiles() -> list[dict[str, str]]:
    return [
        {"slug": p.slug, "description": p.description, "default": str(p.slug == DEFAULT_PROFILE)}
        for p in PROFILES.values()
    ]


def rules_text(profile: str = DEFAULT_PROFILE) -> str:
    if profile not in PROFILES:
        known = ", ".join(PROFILES)
        raise ProfileNotFound(f"perfil '{profile}' desconhecido. Disponíveis: {known}")
    path = _rules_dir() / PROFILES[profile].filename
    if not path.is_file():
        raise ProfileNotFound(f"arquivo de regras ausente: {path}")
    return path.read_text(encoding="utf-8")


APPLY_WARNING = (
    "as custom rules substituem limites mais rígidos de netclass/board do projeto (eles deixam "
    "de ser cobrados pelo DRC, e o teardrop passa a ser preenchido com o espaçamento da "
    "fábrica): rode validate ou pcb_drc antes de aplicar."
)


def apply_rules(pcb: str | Path, profile: str = DEFAULT_PROFILE) -> dict[str, Any]:
    """Escreve o perfil como `<projeto>.kicad_dru`, com o mesmo backup do jlcpcb.apply_rules.

    Custom rules substituem limites mais rígidos de netclass/board (ex.: netclass
    de 3 mm some do DRC): rode validate ou pcb_drc ANTES de aplicar.
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    text = rules_text(profile)  # valida o perfil antes de mexer em qualquer arquivo
    target = board.with_suffix(".kicad_dru")
    result: dict[str, Any] = {"rules_file": str(target), "warning": APPLY_WARNING}
    if target.is_file():
        backup = target.with_suffix(".kicad_dru.bak")
        result["backup"] = str(backup)
        result["backup_preexistente"] = backup.exists()
        if not backup.exists():
            shutil.copy2(target, backup)

    target.write_text(text, encoding="utf-8")
    return result


ZIP_NAME = "seeed-gerbers.zip"

# Extensão Protel do kicad-cli -> extensão que a Seeed pede.
_EXTENSIONS = {
    ".gtl": ".GTL",
    ".gbl": ".GBL",
    ".gts": ".GTS",
    ".gbs": ".GBS",
    ".gto": ".GTO",
    ".gbo": ".GBO",
    ".gm1": ".GKO",
    ".drl": ".TXT",
}


def _seeed_extension(suffix: str) -> str | None:
    """None para o que não vai no zip (ex.: o .gbrjob)."""
    inner = re.fullmatch(r"\.g(\d+)", suffix)
    if inner:  # o kicad-cli numera In1 como .g1; para a Seeed é a camada 2 (GL2)
        return f".GL{int(inner.group(1)) + 1}"
    return _EXTENSIONS.get(suffix)


def _layer_extension(layer: str) -> str:
    inner = re.fullmatch(r"In(\d+)\.Cu", layer)
    if inner:
        return f".GL{int(inner.group(1)) + 1}"
    return {
        "F.Cu": ".GTL",
        "B.Cu": ".GBL",
        "F.Mask": ".GTS",
        "B.Mask": ".GBS",
        "F.Silkscreen": ".GTO",
        "B.Silkscreen": ".GBO",
        "Edge.Cuts": ".GKO",
    }[layer]


def export_fab_package(pcb: str | Path, outdir: str | Path | None = None) -> dict[str, str]:
    """Gerber + Excellon com as extensões da Seeed, zipados em `seeed-gerbers.zip`.

    Padrão: `<projeto>/production/seeed`, separado do pacote da JLCPCB. Mesma
    origem absoluta do CPL. Pode rodar de novo: o zip só é trocado se a
    execução terminar bem.
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    dest = Path(outdir).expanduser().resolve() if outdir else board.parent / "production" / "seeed"
    dest.mkdir(parents=True, exist_ok=True)
    layers = jlcpcb.fab_layers(board)
    archive = dest / ZIP_NAME

    with tempfile.TemporaryDirectory(prefix=".fab-", dir=dest) as tmp:
        work = Path(tmp)
        kicad_cli.pcb_export_gerbers(board, work, layers=layers)
        kicad_cli.pcb_export_drill(board, work)

        produced: list[Path] = []
        for path in sorted(work.iterdir()):
            extension = _seeed_extension(path.suffix.lower())
            if extension:
                produced.append(path.rename(path.with_suffix(extension)))
        if not produced:
            raise InvalidPath(f"nenhum Gerber/drill gerado em {dest}")

        partial = archive.with_name(archive.name + ".tmp")
        try:
            with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED) as zf:
                for member in produced:
                    zf.write(member, arcname=member.name)
            os.replace(partial, archive)
        finally:
            partial.unlink(missing_ok=True)

        for member in produced:
            os.replace(member, dest / member.name)

    extensions = {p.suffix for p in produced}
    missing = [layer for layer in layers if _layer_extension(layer) not in extensions]
    if ".TXT" not in extensions:
        missing.append("furação")

    result = {
        "zip": str(archive),
        "directory": str(dest),
        "layers_requested": ", ".join(layers),
        "files": str(len(produced)),
    }
    warnings = []
    if missing:
        warnings.append("sem arquivo no pacote para: " + ", ".join(missing))
    if sum(layer.endswith(".Cu") for layer in layers) > 6:
        warnings.append("a Seeed publica 1, 2, 4 e 6 camadas: confirme esta placa antes de pedir")
    if warnings:
        result["warning"] = "; ".join(warnings)
    return result


# --- BOM / CPL ---------------------------------------------------------------

# Campos do esquemático que viram "MPN/Seeed SKU": a primeira não-vazia, nesta ordem.
MPN_FIELDS = [
    "Seeed SKU",
    "MPN",
    "Mpn",
    "mpn",
    "Manufacturer_Part_Number",
    "Manufacturer Part Number",
]

BOM_HEADER = ["Designator", "MPN/Seeed SKU", "Qty", "Link"]


def export_bom(sch: str | Path, out_csv: str | Path) -> dict[str, Any]:
    """BOM CSV no layout do template da Seeed: Designator, MPN/Seeed SKU, Qty, Link.

    DNP fica de fora. Agrupa só quando Value, Footprint, todos os campos de
    código e o Link são iguais. `missing_mpn` conta LINHAS sem código.
    """
    schematic = Path(sch).expanduser().resolve()
    if not schematic.is_file() or schematic.suffix != ".kicad_sch":
        raise InvalidPath(f".kicad_sch não encontrado: {schematic}")

    dest = Path(out_csv).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = jlcpcb._raw_sibling(dest)

    kicad_cli.sch_export_bom_fields(
        schematic,
        raw,
        fields=",".join(["Reference", "QUANTITY", "Value", "Footprint", *MPN_FIELDS, "Link"]),
        group_by=",".join(["Value", "Footprint", *MPN_FIELDS, "Link"]),
        exclude_dnp=True,
        ref_range_delimiter="",
    )

    try:
        with raw.open(newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            jlcpcb._require_columns(
                reader.fieldnames,
                ["Reference", "QUANTITY", *MPN_FIELDS, "Link"],
                source="seeed_export_bom",
            )
            rows = list(reader)
    finally:
        raw.unlink(missing_ok=True)

    out_rows = [
        {
            "Designator": row["Reference"],
            "MPN/Seeed SKU": next((v for f in MPN_FIELDS if (v := row[f].strip())), ""),
            "Qty": row["QUANTITY"],
            "Link": row["Link"].strip(),
        }
        for row in rows
    ]
    uncoded = [row["Designator"] for row in out_rows if not row["MPN/Seeed SKU"]]
    missing = len(uncoded)

    with dest.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=BOM_HEADER)
        writer.writeheader()
        writer.writerows(out_rows)

    result: dict[str, Any] = {"path": str(dest), "rows": len(out_rows), "missing_mpn": missing}
    if missing:
        result["warning"] = (
            f"{missing} linha(s) sem MPN/Seeed SKU — a Seeed não aceita célula vazia nas "
            f"colunas Designator, MPN/Seeed SKU e Qty. Preencha um destes campos: "
            f"{', '.join(MPN_FIELDS)}. Sem código: {'; '.join(uncoded)}. Test points e "
            "fiduciais devem ser marcados como 'Exclude from BOM'."
        )
    return result


def export_cpl(pcb: str | Path, out_csv: str | Path) -> dict[str, Any]:
    """CPL `Designator,Mid X,Mid Y,Rotation,Layer`, mm, na origem absoluta dos Gerbers.

    Só SMT: a Seeed usa o arquivo de posição apenas para SMT. Vale o atributo do
    footprint (`--smd-only`), então um SMD com pads de furo (thermal vias, pino-guia)
    entra. `left_out` lista through-hole e footprints SEM atributo, que podem ser
    SMT; DNP e Exclude from position files não são listados. A rotação sai crua do
    footprint: a Seeed não publica regra de correção. Mid X/Mid Y é a origem do
    footprint, não o centro da peça: confira conectores e footprints com origem
    deslocada.
    """
    board = Path(pcb).expanduser().resolve()
    if not board.is_file() or board.suffix != ".kicad_pcb":
        raise InvalidPath(f".kicad_pcb não encontrado: {board}")

    dest = Path(out_csv).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    raw = jlcpcb._raw_sibling(dest)

    def positions(*, smd_only: bool) -> list[dict[str, str]]:
        kicad_cli.pcb_export_pos(board, raw, exclude_dnp=True, smd_only=smd_only)
        try:
            with raw.open(newline="", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                jlcpcb._require_columns(
                    reader.fieldnames, jlcpcb._CPL_REQUIRED_COLUMNS, source="seeed_export_cpl"
                )
                return list(reader)
        finally:
            raw.unlink(missing_ok=True)

    def part_key(row: dict[str, str]) -> tuple[str, ...]:
        # Ref sozinho não identifica a peça: há placas com dois "REF**".
        return (row["Ref"], row["PosX"], row["PosY"], row["Side"])

    rows = positions(smd_only=True)
    kept = {part_key(row) for row in rows}
    left_out = [
        row["Ref"] or f"(sem referência em X {row['PosX']} Y {row['PosY']})"
        for row in positions(smd_only=False)
        if part_key(row) not in kept
    ]

    def number(row: dict[str, str], column: str) -> float:
        return jlcpcb._parse_float(
            row[column], designator=row["Ref"], column=column, source="seeed_export_cpl"
        )

    out_rows = [
        {
            "Designator": row["Ref"],
            "Mid X": f"{number(row, 'PosX'):.4f}",
            "Mid Y": f"{number(row, 'PosY'):.4f}",
            "Rotation": f"{number(row, 'Rot'):.2f}",
            "Layer": row["Side"].strip().lower(),
        }
        for row in rows
    ]

    with dest.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["Designator", "Mid X", "Mid Y", "Rotation", "Layer"])
        writer.writeheader()
        writer.writerows(out_rows)

    warning = (
        "nenhuma correção de rotação aplicada (a Seeed não publica regra): confira a "
        "rotação de cada componente antes de pedir a montagem. Confira fiduciais e test "
        "points na lista e informe à Seeed que a unidade é mm e a origem é a absoluta. "
        "Mid X/Mid Y é a origem do footprint, não o centro da peça: confira conectores e "
        "footprints com origem deslocada."
    )
    if left_out:
        warning += (
            f" Ficaram fora (arquivo só para SMT): {', '.join(left_out)}. Confira se algum "
            "é SMT: footprint sem atributo também fica de fora."
        )
    return {"path": str(dest), "rows": len(out_rows), "left_out": left_out, "warning": warning}
