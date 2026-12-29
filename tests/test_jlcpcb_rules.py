"""Perfis `.kicad_dru` da JLCPCB: fonte ao lado de cada número e efeito no DRC real."""

from __future__ import annotations

import re

import pytest

from mcp_kicad import kicad_cli
from mcp_kicad.fab import jlcpcb

_SOURCE = re.compile(r"\b(CAP|CHG)\b|derivado", re.IGNORECASE)
_NUMBER = re.compile(r"\(constraint\b|\d\s*mm\b")


def test_6layer_shares_the_multilayer_rules() -> None:
    assert jlcpcb.rules_text("6layer") == jlcpcb.rules_text("4layer")
    assert "4 e 6" in jlcpcb.PROFILES["6layer"].description


@pytest.mark.parametrize("profile", ["2layer", "4layer", "absoluto"])
def test_every_number_has_a_source_next_to_it(profile) -> None:
    lines = jlcpcb.rules_text(profile).splitlines()
    orphans = [
        f"{i + 1}: {line.strip()}"
        for i, line in enumerate(lines)
        if _NUMBER.search(line)
        and not (_SOURCE.search(line) or (i and _SOURCE.search(lines[i - 1])))
    ]
    assert orphans == []


def _uuid(n: int) -> str:
    return f"00000000-0000-0000-0000-{n:012d}"


def _tht(n: int, x: float, size: float) -> str:
    return (
        f'(footprint "T:P" (layer "F.Cu") (uuid "{_uuid(n)}") (at {x} 15)'
        f' (pad "1" thru_hole circle (at 0 0) (size {size} {size}) (drill 0.6)'
        f' (layers "*.Cu" "*.Mask") (uuid "{_uuid(n + 1)}")))'
    )


BOARD = f"""(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal)
  (5 "F.SilkS" user "F.Silkscreen") (1 "F.Mask" user) (25 "Edge.Cuts" user))
 (net 0 "") (net 1 "A") (net 2 "B")
 (gr_rect (start 0 0) (end 40 20) (stroke (width 0.05) (type solid)) (fill no)
  (layer "Edge.Cuts") (uuid "{_uuid(1)}"))
 (via (at 10 10) (size 0.45) (drill 0.2) (layers "F.Cu" "B.Cu") (uuid "{_uuid(2)}"))
 (via (at 30 8) (size 0.5) (drill 0.3) (layers "F.Cu" "B.Cu") (uuid "{_uuid(4)}"))
 (gr_text "small" (at 20 5) (layer "F.SilkS") (uuid "{_uuid(3)}")
  (effects (font (size 0.8 0.8) (thickness 0.1))))
 {_tht(10, 10, 0.92)}
 {_tht(20, 20, 0.98)}
 (footprint "T:S" (layer "F.Cu") (uuid "{_uuid(30)}") (at 30 15)
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A") (uuid "{_uuid(31)}"))
  (pad "2" smd rect (at 1.12 0) (size 1 1) (layers "F.Cu") (net 2 "B") (uuid "{_uuid(32)}")))
 (segment (start 8 15.8) (end 12 15.8) (width 0.2) (layer "F.Cu") (net 1) (uuid "{_uuid(33)}"))
)
"""  # anel dos pads: 0.16 mm (uuid 11) e 0.19 mm (uuid 21); SMD a 0.12 mm (31/32);
# borda do furo do pad 11 a 0.40 mm da trilha 33


@pytest.mark.integration
@pytest.mark.parametrize(
    ("profile", "bad_rings"),
    [("2layer", {_uuid(11)}), ("4layer", set()), ("absoluto", {_uuid(11)})],
)
def test_profile_on_real_drc(tmp_path, profile, bad_rings) -> None:
    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(BOARD, encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text(jlcpcb.rules_text(profile), encoding="utf-8")

    report = kicad_cli.drc_report(pcb, tmp_path / "drc.json", parity=False)

    found = {(v["type"], i["uuid"]) for v in report["violations"] for i in v["items"]}
    assert {u for kind, u in found if kind == "annular_width"} == bad_rings
    assert not [k for k, u in found if u == _uuid(2) and ("drill" in k or "diameter" in k)]
    assert {("text_height", _uuid(3)), ("text_thickness", _uuid(3))} <= found
    assert not [k for k, u in found if u == _uuid(33) and k == "hole_clearance"]
    if profile != "absoluto":  # condição por Pad_Type precisa casar no KiCad real
        assert ("clearance", _uuid(31)) in found


@pytest.mark.integration
def test_pth_hole_to_track_rule_matches_on_real_drc(tmp_path) -> None:
    # furo a 0.27 mm da trilha (cobre a 0.11 mm do cobre): só a regra de furo acusa
    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(BOARD.replace("15.8) (end 12 15.8)", "15.67) (end 12 15.67)"), encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text(jlcpcb.rules_text("2layer"), encoding="utf-8")

    report = kicad_cli.drc_report(pcb, tmp_path / "drc.json", parity=False)

    hits = [v for v in report["violations"] if v["type"] == "hole_clearance"]
    assert any("PTH" in v["description"] for v in hits), hits


# Pad metalizado: cobre 1.7 mm (ou `pad`), furo 1.2 mm, em (10, 10). Pad SMD de 1 mm em (30, 10).
def _pair_board(extra: str, pad: float = 1.7) -> str:
    return f"""(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")
 (general (thickness 1.6))
 (layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal)
  (1 "F.Mask" user) (25 "Edge.Cuts" user))
 (net 0 "") (net 1 "A") (net 2 "B")
 (gr_rect (start 0 0) (end 40 20) (stroke (width 0.05) (type solid)) (fill no)
  (layer "Edge.Cuts") (uuid "{_uuid(1)}"))
 (footprint "T:P" (layer "F.Cu") (uuid "{_uuid(2)}") (at 10 10)
  (pad "1" thru_hole circle (at 0 0) (size {pad} {pad}) (drill 1.2)
   (layers "*.Cu" "*.Mask") (net 1 "A") (uuid "{_uuid(3)}")))
 (footprint "T:S" (layer "F.Cu") (uuid "{_uuid(4)}") (at 30 10)
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "A") (uuid "{_uuid(5)}")))
 {extra}
)
"""


def _via(x: float) -> str:
    return (
        f'(via (at {x} 10) (size 0.5) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2)'
        f' (uuid "{_uuid(6)}"))'
    )


def _track(y: float, layer: str) -> str:
    return (
        f'(segment (start 5 {y}) (end 35 {y}) (width 0.2) (layer "{layer}") (net 2)'
        f' (uuid "{_uuid(7)}"))'
    )


def _violations(tmp_path, profile: str, board: str, kind: str) -> list[str]:
    """Descrições de `kind` que citam uma regra do perfil ou a netclass."""
    pcb = tmp_path / "t.kicad_pcb"
    pcb.write_text(board, encoding="utf-8")
    pcb.with_suffix(".kicad_dru").write_text(jlcpcb.rules_text(profile), encoding="utf-8")
    report = kicad_cli.drc_report(pcb, tmp_path / "drc.json", parity=False)
    return [v["description"] for v in report["violations"] if v["type"] == kind]


@pytest.mark.integration
def test_pth_inner_rule_does_not_measure_the_neighbour_via_hole(tmp_path) -> None:
    # hole_clearance vale nos dois sentidos do par: 0.30 é do furo do PAD, 0.20 é do furo da VIA.
    # Furo do pad ao cobre da via: 0.40 e 0.33 mm, sempre acima de 0.30.
    far = _violations(tmp_path, "4layer", _pair_board(_via(11.25)), "hole_clearance")
    near = _violations(tmp_path, "4layer", _pair_board(_via(11.18)), "hole_clearance")

    assert not [d for d in far if "JLC" in d], "furo da via a 0.25 mm do cobre do pad"
    assert [d for d in near if "JLC" in d], "furo da via a 0.18 mm do cobre do pad"
    assert not [d for d in near if "PTH a cobre interno" in d]


@pytest.mark.integration
@pytest.mark.parametrize(("gap", "fails"), [(0.35, False), (0.29, True)])
def test_pth_hole_to_inner_track_still_needs_030(tmp_path, gap, fails) -> None:
    board = _pair_board(_track(10 + 0.6 + gap + 0.1, "In1.Cu"), pad=1.5)
    found = _violations(tmp_path, "4layer", board, "hole_clearance")
    assert bool([d for d in found if "PTH a cobre interno" in d]) is fails


@pytest.mark.integration
@pytest.mark.parametrize("profile", ["2layer", "4layer"])
def test_pad_to_track_rule_covers_smd_and_not_via(tmp_path, profile) -> None:
    # a 0.15 mm: o pad SMD usa o 0.10 do perfil; a via continua na netclass (0.20 por padrão)
    track = _track(10.75, "F.Cu")
    smd = _pair_board(track.replace("start 5", "start 20"))
    via = _pair_board(track.replace("end 35", "end 25") + _via(20).replace("20 10)", "20 10.25)"))
    assert _violations(tmp_path, profile, smd, "clearance") == []
    assert not [d for d in _violations(tmp_path, profile, via, "clearance") if "JLC" in d]


@pytest.mark.integration
@pytest.mark.parametrize("profile", ["2layer", "4layer", "absoluto"])
def test_hole_above_drill_range_is_routed_not_rejected(tmp_path, profile) -> None:
    hole = (
        f'(footprint "T:H" (layer "F.Cu") (uuid "{_uuid(8)}") (at 20 10)'
        f' (pad "" np_thru_hole circle (at 0 0) (size 7 7) (drill 7) (layers "*.Cu" "*.Mask")'
        f' (uuid "{_uuid(9)}")))'
    )
    assert _violations(tmp_path, profile, _pair_board(hole), "drill_out_of_range") == []
