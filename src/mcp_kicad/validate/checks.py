"""Checks builtin do grafo padrão. Roteamento (ADR 0002): arquivo → kicad_cli, no snapshot."""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .. import kicad_cli
from ..errors import KicadCliNotFound
from ..fab import jlcpcb
from . import board
from .finding import Finding, from_kicad
from .snapshot import Snapshot

MIN_KICAD_MAJOR = 10

_SILK_TYPES = frozenset({"silk_overlap", "silk_over_copper", "silk_edge_clearance"})
_TEXT_TYPES = frozenset({"text_height", "text_thickness"})

THERMAL_HOLE_MAX_MM = 0.5
_VIA_COVERING_URL = "https://jlcpcb.com/help/article/pcb-via-covering"
# Heurística NOSSA de empenamento, não é limite publicado pela fábrica.
COPPER_POOR_PCT = 30.0
COPPER_RICH_PCT = 60.0


@dataclass
class CheckOutput:
    findings: list[Finding] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Context:
    """O que um check enxerga: só caminhos DENTRO do snapshot e a pasta de saída do run."""

    snapshot: Snapshot
    project: Path  # .kicad_pro no snapshot
    run_dir: Path
    config: dict[str, Any] = field(default_factory=dict)
    results: dict[str, Any] = field(default_factory=dict)  # CheckResult já concluídos
    shared: dict[str, Any] = field(default_factory=dict)

    @property
    def sch(self) -> Path:
        return self.project.with_suffix(".kicad_sch")

    @property
    def pcb(self) -> Path:
        return self.project.with_suffix(".kicad_pcb")

    @property
    def fab_profile(self) -> str:
        return self.config.get("fab_profile", jlcpcb.DEFAULT_PROFILE)

    def check_dir(self, check_id: str) -> Path:
        d = self.run_dir / "checks" / check_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def drc_report(self) -> dict[str, Any]:
        """DRC completo (com paridade) do snapshot; roda uma vez e é compartilhado."""
        if "drc" not in self.shared:
            out = self.check_dir("pcb.drc") / "drc.json"
            self.shared["drc"] = kicad_cli.drc_report(self.pcb, out, parity=self.sch.is_file())
        return self.shared["drc"]

    def board_tree(self) -> list:
        """`.kicad_pcb` do snapshot, lido uma vez."""
        if "board" not in self.shared:
            self.shared["board"] = board.parse(self.pcb.read_text(encoding="utf-8"))
        return self.shared["board"]

    def is_footprint_silk(self, violation: dict[str, Any]) -> bool:
        """Violação de serigrafia em que todo item de silk é de footprint (biblioteca).

        Decide pelo uuid no arquivo: a descrição do item muda com o idioma do KiCad.
        """
        if violation.get("type") not in _SILK_TYPES:
            return False
        if "silk_owners" not in self.shared:
            self.shared["silk_owners"] = board.silk_owners(self.board_tree())
        owners = self.shared["silk_owners"]
        silk = [owners[u] for i in violation.get("items", []) if (u := i.get("uuid")) in owners]
        return bool(silk) and all(silk)


CheckFn = Callable[[Context], CheckOutput]


def _findings(
    check_id: str, violations: list[dict], *, warning_as: str, sheet=None, is_minor=None
) -> list[Finding]:
    """`is_minor(violação)` rebaixa o achado para P3 (nunca reprova)."""
    found: list[Finding] = []
    for i, v in enumerate(violations, 1):
        finding = from_kicad(check_id, i, v, warning_as=warning_as, sheet=sheet)
        if finding is None:
            continue
        if is_minor and is_minor(v):
            finding.severity = "P3"
        found.append(finding)
    return found


# --- S0 --------------------------------------------------------------------


def intake_tools(ctx: Context) -> CheckOutput:
    mk = lambda title, action: Finding(  # noqa: E731
        "intake.tools/001", "P0", title, rule="kicad-cli", suggested_action=action
    )
    try:
        version = kicad_cli.version()
    except KicadCliNotFound as exc:
        return CheckOutput([mk("kicad-cli não encontrado", str(exc))])
    ctx.shared["kicad_version"] = version
    match = re.match(r"(\d+)\.", version)
    if not match or int(match.group(1)) < MIN_KICAD_MAJOR:
        return CheckOutput(
            [
                mk(
                    f"KiCad {version!r} é anterior ao {MIN_KICAD_MAJOR}",
                    "Instalar KiCad 10 ou mais novo",
                )
            ],
            {"kicad_cli": version},
        )
    return CheckOutput(data={"kicad_cli": version})


def intake_files(ctx: Context) -> CheckOutput:
    missing = [p for p in (ctx.project, ctx.sch, ctx.pcb) if not p.is_file()]
    findings = [
        Finding(
            f"intake.files/{i:03d}",
            "P0",
            f"arquivo ausente: {p.name}",
            rule="project-files",
            suggested_action=f"Criar ou restaurar {p.name} ao lado do .kicad_pro",
        )
        for i, p in enumerate(missing, 1)
    ]
    return CheckOutput(findings)


# --- S1 / S2 ---------------------------------------------------------------


def sch_erc(ctx: Context) -> CheckOutput:
    out = ctx.check_dir("sch.erc") / "erc.json"
    report = kicad_cli.erc_report(ctx.sch, out)
    findings: list[Finding] = []
    for sheet in report.get("sheets", []):
        findings += _findings(
            "sch.erc", sheet.get("violations", []), warning_as="P2", sheet=sheet.get("path")
        )
    for i, f in enumerate(findings, 1):  # numeração contínua entre folhas
        f.id = f"sch.erc/{i:03d}"
    return CheckOutput(findings)


def pcb_drc(ctx: Context) -> CheckOutput:
    report = ctx.drc_report()
    violations = [*report.get("violations", []), *report.get("unconnected_items", [])]
    return CheckOutput(
        _findings("pcb.drc", violations, warning_as="P1", is_minor=ctx.is_footprint_silk)
    )


def pcb_parity(ctx: Context) -> CheckOutput:
    if not ctx.sch.is_file():
        return CheckOutput(data={"note": "sem .kicad_sch: paridade não avaliada"})
    report = ctx.drc_report()
    return CheckOutput(_findings("pcb.parity", report.get("schematic_parity", []), warning_as="P1"))


# --- S3 / S4 ---------------------------------------------------------------


def _key(v: dict[str, Any]) -> tuple:
    """Identidade de uma violação: tipo, severidade, texto e TODOS os itens (uuid e posição)."""
    items = sorted(
        (str(i.get("uuid")), str((i.get("pos") or {}).get("x")), str((i.get("pos") or {}).get("y")))
        for i in v.get("items", [])
    )
    return (v.get("type"), v.get("severity"), v.get("description"), tuple(items))


def fab_rules(ctx: Context) -> CheckOutput:
    """DRC com o perfil JLCPCB numa CÓPIA do snapshot; só conta o que o perfil acrescenta.

    O perfil é ANEXADO ao `.kicad_dru` do projeto (sem o segundo `(version 1)`), então as regras
    do projeto continuam valendo e o diff contra o baseline mostra só o que o perfil acrescenta.
    """
    clone = ctx.snapshot.clone("fab-rules")
    pcb = clone / ctx.pcb.relative_to(ctx.snapshot.root)
    dru, rules = pcb.with_suffix(".kicad_dru"), jlcpcb.rules_text(ctx.fab_profile)
    if dru.is_file():
        rules = re.sub(r"(?m)^\s*\(version\s+\d+\)", "", rules)
        rules = dru.read_text(encoding="utf-8") + "\n" + rules
    dru.write_text(rules, encoding="utf-8")
    out = ctx.check_dir("fab.rules") / "drc.json"
    report = kicad_cli.drc_report(pcb, out, parity=False)
    baseline = ctx.drc_report()
    known = Counter(
        _key(v) for v in [*baseline.get("violations", []), *baseline.get("unconnected_items", [])]
    )
    new = []
    for v in report.get("violations", []):  # multiconjunto: duplicata extra também é nova
        if known[key := _key(v)] > 0:
            known[key] -= 1
        else:
            new.append(v)
    def minor(v: dict[str, Any]) -> bool:
        return v.get("type") in _TEXT_TYPES or ctx.is_footprint_silk(v)

    return CheckOutput(
        _findings("fab.rules", new, warning_as="P1", is_minor=minor),
        {"fab_profile": ctx.fab_profile},
    )


def pcb_thermal_holes(ctx: Context) -> CheckOutput:
    holes = board.thermal_holes(ctx.board_tree(), THERMAL_HOLE_MAX_MM)
    findings = [
        Finding(
            f"pcb.thermal_holes/{i:03d}",
            "P3",
            f"{ref}: {count} furo(s) metalizado(s) <= 0,5 mm dentro de pad SMD",
            detail=(
                "Pad com furo não recebe o acabamento de via: \"the via finish option does not "
                f"apply to pads\" ({_VIA_COVERING_URL}, 29/12/2026). O furo pode ficar aberto "
                "e drenar a solda."
            ),
            locator={"refs": [ref], "x_mm": x, "y_mm": y},
            rule="thermal-holes",
            suggested_action=(
                "Usar via preenchida e tampada (epóxi ou cobre) no lugar do pad com furo: "
                "padrão da JLCPCB só em 6 camadas ou mais; abaixo disso, pedir."
            ),
            confidence="medium",
        )
        for i, (ref, count, (x, y)) in enumerate(holes, 1)
    ]
    return CheckOutput(findings)


def pcb_copper_balance(ctx: Context) -> CheckOutput:
    """Camada interna pobre em cobre entre vizinhas ricas (30/60 %: heurística nossa)."""
    tree = ctx.board_tree()
    order = board.copper_order(tree)
    if len(order) < 3:
        return CheckOutput(data={"note": "sem camada interna"})
    areas, unfilled = board.copper_areas(tree)
    if unfilled:
        note = f"{unfilled} zona(s) sem preenchimento salvo: cobre não avaliado"
        return CheckOutput(data={"note": note})
    out = ctx.check_dir("pcb.copper_balance") / "stats.json"
    args = ["pcb", "export", "stats", "--format", "json", "--output", str(out), str(ctx.pcb)]
    kicad_cli.run(args)
    stats = json.loads(out.read_text(encoding="utf-8")).get("board", {})
    match = re.match(r"\s*([\d.]+)\s*mm", str(stats.get("area", "")))
    total = float(match.group(1)) if match else 0.0
    if total <= 0:
        return CheckOutput(data={"note": "área da placa indisponível: cobre não avaliado"})
    pct = {layer: round(min(100.0, 100 * areas[layer] / total), 1) for layer in order}
    poor = [
        layer
        for above, layer, below in zip(order, order[1:], order[2:], strict=False)
        if pct[layer] < COPPER_POOR_PCT and min(pct[above], pct[below]) > COPPER_RICH_PCT
    ]
    findings = [
        Finding(
            f"pcb.copper_balance/{i:03d}",
            "P3",
            f"{layer} com {pct[layer]} % de cobre entre camadas cheias",
            detail=(
                f"Menos de {COPPER_POOR_PCT:.0f} % com as vizinhas acima de "
                f"{COPPER_RICH_PCT:.0f} %: risco de empenamento. Os limites são heurística deste "
                "projeto, NÃO um limite publicado pela fábrica, e o cobre é aproximado (zonas "
                "preenchidas + trilhas)."
            ),
            locator={"layer": layer},
            rule="copper-balance",
            suggested_action="Avaliar um plano ou preenchimento de cobre nessa camada.",
            confidence="low",
        )
        for i, layer in enumerate(poor, 1)
    ]
    return CheckOutput(findings, {"copper_pct": pct})


_GERBER_EXT = {
    "F.Cu": ".gtl", "B.Cu": ".gbl", "F.Mask": ".gts", "B.Mask": ".gbs",
    "F.Silkscreen": ".gto", "B.Silkscreen": ".gbo", "Edge.Cuts": ".gm1",
}  # fmt: skip


def _expected_ext(layer: str) -> str:
    inner = re.fullmatch(r"In(\d+)\.Cu", layer)
    return f".g{inner.group(1)}" if inner else _GERBER_EXT[layer]


def fab_gerbers(ctx: Context) -> CheckOutput:
    outdir = ctx.check_dir("fab.gerbers") / "gerbers"
    layers = jlcpcb.fab_layers(ctx.pcb)
    kicad_cli.pcb_export_gerbers(ctx.pcb, outdir, layers=layers)
    kicad_cli.pcb_export_drill(ctx.pcb, outdir)
    present = {p.suffix.lower() for p in outdir.iterdir()}
    missing = [
        (f"camada {layer} sem Gerber ({_expected_ext(layer)})", layer)
        for layer in layers
        if _expected_ext(layer) not in present
    ]
    if ".drl" not in present:
        missing.append(("nenhum arquivo de furação (.drl)", "drill"))
    findings = [
        Finding(
            f"fab.gerbers/{i:03d}",
            "P0",
            title,
            locator={"layer": layer},
            rule="fab-outputs",
            suggested_action="Verificar a camada/furos no PCB Editor e exportar de novo",
        )
        for i, (title, layer) in enumerate(missing, 1)
    ]
    return CheckOutput(
        findings, {"layers": layers, "files": sorted(p.name for p in outdir.iterdir())}
    )


BUILTIN: dict[str, CheckFn] = {
    "intake.tools": intake_tools,
    "intake.files": intake_files,
    "sch.erc": sch_erc,
    "pcb.drc": pcb_drc,
    "pcb.parity": pcb_parity,
    "pcb.thermal_holes": pcb_thermal_holes,
    "pcb.copper_balance": pcb_copper_balance,
    "fab.rules": fab_rules,
    "fab.gerbers": fab_gerbers,
}
