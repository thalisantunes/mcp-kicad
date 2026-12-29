"""Leitor de `.kicad_pcb`, serigrafia de footprint e os avisos de fabricação (sempre P3)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from mcp_kicad.errors import McpKicadError
from mcp_kicad.validate import checks as ck
from mcp_kicad.validate.snapshot import Snapshot


def _uuid(n: int) -> str:
    return f"00000000-0000-0000-0000-{n:012d}"


def _pcb(body: str) -> str:
    return f"""(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal)
  (5 "F.SilkS" user "F.Silkscreen") (1 "F.Mask" user) (25 "Edge.Cuts" user))
 (net 0 "")
 (gr_rect (start 0 0) (end 40 20) (stroke (width 0.05) (type solid)) (fill no)
  (layer "Edge.Cuts") (uuid "{_uuid(1)}"))
 {body}
)
"""


def _line(kind: str, n: int, start: str, end: str) -> str:
    return (
        f"({kind} (start {start}) (end {end}) (stroke (width 0.15) (type solid))"
        f' (layer "F.SilkS") (uuid "{_uuid(n)}"))'
    )


SILK = _pcb(
    f'(footprint "T:X" (layer "F.Cu") (uuid "{_uuid(4)}") (at 30 10)'
    f" {_line('fp_line', 6, '-2 0', '2 0')}"
    f' (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (uuid "{_uuid(7)}")))'
    f" {_line('gr_line', 8, '28 10.5', '32 10.5')}"
)


@pytest.fixture
def make_ctx(tmp_path):
    snaps = []

    def make(board: str) -> ck.Context:
        src = tmp_path / "p"
        src.mkdir()
        (src / "d.kicad_pro").write_text("{}")
        (src / "d.kicad_pcb").write_text(board, encoding="utf-8")
        snaps.append(Snapshot.create(src))
        return ck.Context(snaps[-1], snaps[-1].root / "d.kicad_pro", tmp_path / "run")

    yield make
    for snap in snaps:
        snap.cleanup()


# --- serigrafia e texto ------------------------------------------------------


def _violation(kind: str, *uuids: int, severity: str = "warning") -> dict:
    items = [{"uuid": _uuid(n), "description": "x"} for n in uuids]
    return {"type": kind, "severity": severity, "description": f"{kind} {uuids}", "items": items}


def test_footprint_silk_is_p3_and_board_silk_is_not(make_ctx) -> None:
    ctx = make_ctx(SILK)
    ctx.shared["drc"] = {
        "violations": [
            _violation("silk_over_copper", 6, 7),  # silk do footprint
            _violation("silk_over_copper", 8, 7),  # silk solta sobre pad do footprint
            _violation("silk_overlap", 6, 8),  # um lado é da placa
            _violation("silk_edge_clearance", 1, 6, severity="error"),
            _violation("clearance", 6, 7),  # outro tipo não muda
        ]
    }
    assert [f.severity for f in ck.pcb_drc(ctx).findings] == ["P3", "P1", "P1", "P3", "P1"]


def test_fab_rules_demotes_footprint_silk_and_small_text(make_ctx, monkeypatch) -> None:
    ctx = make_ctx(SILK)
    ctx.shared["drc"] = {"violations": []}
    fab = {
        "violations": [
            _violation("silk_overlap", 6),
            _violation("text_height", 8),
            _violation("text_thickness", 8, severity="error"),
            _violation("track_width", 8),
        ]
    }
    monkeypatch.setattr(ck.kicad_cli, "drc_report", lambda *a, **k: fab)
    assert [f.severity for f in ck.fab_rules(ctx).findings] == ["P3", "P3", "P3", "P1"]


@pytest.mark.integration
def test_footprint_silk_on_real_drc(make_ctx) -> None:
    findings = ck.pcb_drc(make_ctx(SILK)).findings
    silk = [f for f in findings if f.rule == "silk_over_copper"]
    assert sorted(f.severity for f in silk) == ["P1", "P3"]


# --- pcb.thermal_holes -------------------------------------------------------


def _pad(kind: str, at: str, size: str, extra: str = "") -> str:
    layers = '"*.Cu"' if kind == "thru_hole" else '"F.Cu" "F.Mask"'
    shape = "circle" if kind == "thru_hole" else "rect"
    return f'(pad "1" {kind} {shape} (at {at}) (size {size}) {extra} (layers {layers}))'


def _footprint(ref: str, angle: int, *pads: str) -> str:
    return (
        f'(footprint "T:{ref}" (layer "F.Cu") (at 10 10 {angle})'
        f' (property "Reference" "{ref}" (at 0 0 0) (layer "F.SilkS")) {" ".join(pads)})'
    )


def _hole(at: str, drill: str = "0.3") -> str:
    return _pad("thru_hole", at, "0.6 0.6", f"(drill {drill})")


def test_thermal_holes_one_finding_per_footprint_respecting_rotation(make_ctx) -> None:
    body = "".join(
        [
            # pad girado junto com o footprint: continua 4 x 1 no quadro local
            _footprint("U1", 90, _pad("smd", "0 0 90", "4 1"),
                       _hole("1.5 0 90"), _hole("-1.5 0 90"), _hole("0 1.5 90")),
            # pad a 90 graus do footprint: no quadro local fica 1 x 4
            _footprint("U2", 0, _pad("smd", "0 0 90", "4 1"), _hole("0 1.5"), _hole("1.5 0")),
            _footprint("U3", 0, _pad("smd", "0 0", "4 4"), _hole("0 0", "0.6")),  # furo grande
            _footprint("J1", 0, _hole("0 0")),  # sem pad SMD
        ]
    )  # fmt: skip
    findings = ck.pcb_thermal_holes(make_ctx(_pcb(body))).findings
    assert [(f.severity, f.confidence, f.locator["refs"]) for f in findings] == [
        ("P3", "medium", ["U1"]),
        ("P3", "medium", ["U2"]),
    ]
    assert findings[0].title.startswith("U1: 2 furo") and findings[1].title.startswith("U2: 1 ")


def test_truncated_board_is_an_error_not_a_clean_result(make_ctx) -> None:
    ctx = make_ctx(_pcb(_footprint("U1", 0, _hole("0 0")))[:-10])

    with pytest.raises(McpKicadError):
        ck.pcb_thermal_holes(ctx)


def test_thermal_holes_suggests_filled_and_capped_via(make_ctx) -> None:
    body = _footprint("U1", 0, _pad("smd", "0 0", "4 4"), _hole("0 0"))

    finding = ck.pcb_thermal_holes(make_ctx(_pcb(body))).findings[0]

    assert "preenchida e tampada" in finding.suggested_action
    assert "the via finish option does not apply to pads" in finding.detail
    assert "All through-hole" not in finding.detail


# --- pcb.copper_balance ------------------------------------------------------


def _zone(layer: str, width: float, filled: bool = True) -> str:
    pts = f"(pts (xy 0 0) (xy {width} 0) (xy {width} 20) (xy 0 20))"
    fill = f'(filled_polygon (layer "{layer}") {pts})' if filled else ""
    return f'(zone (net 0) (layer "{layer}") (polygon {pts}) {fill})'


@pytest.fixture
def fake_stats(monkeypatch):
    def install(area: str | None) -> None:
        def run(args, **kw):
            assert args[:3] == ["pcb", "export", "stats"]
            board = {} if area is None else {"area": area}
            Path(args[args.index("--output") + 1]).write_text(json.dumps({"board": board}))
            return ck.kicad_cli.CliResult(0, "", "")

        monkeypatch.setattr(ck.kicad_cli, "run", run)

    return install


def test_copper_balance_flags_the_poor_inner_layer(make_ctx, fake_stats) -> None:
    fake_stats("800.00 mm²")
    body = _zone("F.Cu", 30) + _zone("In1.Cu", 4) + _zone("In2.Cu", 30) + _zone("B.Cu", 30)
    # trilha de 20 mm x 1 mm = 2,5 % a mais na In1
    body += '(segment (start 0 0) (end 20 0) (width 1) (layer "In1.Cu") (net 0))'
    out = ck.pcb_copper_balance(make_ctx(_pcb(body)))
    assert [(f.severity, f.locator["layer"]) for f in out.findings] == [("P3", "In1.Cu")]
    assert out.data["copper_pct"] == {"F.Cu": 75.0, "In1.Cu": 12.5, "In2.Cu": 75.0, "B.Cu": 75.0}
    assert "heurística" in out.findings[0].detail


@pytest.mark.parametrize(
    ("area", "filled", "note"),
    [("800.00 mm²", False, "preenchimento"), (None, True, "área")],
)
def test_copper_balance_does_not_accuse_without_data(
    make_ctx, fake_stats, area, filled, note
) -> None:
    fake_stats(area)
    body = _zone("F.Cu", 30) + _zone("In1.Cu", 4, filled) + _zone("B.Cu", 30)
    out = ck.pcb_copper_balance(make_ctx(_pcb(body)))
    assert out.findings == [] and note in out.data["note"]


@pytest.mark.integration
def test_copper_balance_on_real_stats(make_ctx) -> None:
    body = _zone("F.Cu", 30) + _zone("In1.Cu", 4) + _zone("In2.Cu", 30) + _zone("B.Cu", 30)
    out = ck.pcb_copper_balance(make_ctx(_pcb(body)))
    assert [f.locator["layer"] for f in out.findings] == ["In1.Cu"]
