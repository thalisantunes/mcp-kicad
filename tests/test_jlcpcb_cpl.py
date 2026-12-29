"""Testes de src/mcp_kicad/fab/jlcpcb.py — export_cpl.

`kicad_cli.pcb_export_pos` e `rotations.load_table` são monkeypatched: os
testes não chamam o kicad-cli real nem tocam rede, só exercitam o
pós-processamento (matching de correção, offset, validação de coluna).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_kicad.errors import RotationTableUnavailable, UnexpectedCliOutput
from mcp_kicad.fab import jlcpcb
from mcp_kicad.fab.rotations import Correction


def _footprint(ref: str, at: str, pads: str = "", layer: str = "F.Cu") -> str:
    return f'(footprint "T:X" (layer "{layer}") (at {at}) (property "Reference" "{ref}") {pads})'


def _pad(at: str, kind: str = "smd", layers: str = '"F.Cu" "F.Mask"') -> str:
    return f'(pad "1" {kind} rect (at {at}) (size 1 1) (layers {layers}))'


def _make_board(tmp_path: Path, *footprints: str) -> Path:
    board = tmp_path / "board.kicad_pcb"
    board.write_text(f"(kicad_pcb {' '.join(footprints)})", encoding="utf-8")
    return board


def _fake_pcb_export_pos(csv_text: str):
    def _fn(pcb, out_csv, *, exclude_dnp=True):
        Path(out_csv).write_text(csv_text, encoding="utf-8")
        return Path(out_csv)

    return _fn


def test_export_cpl_applies_rotation_without_offset(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("U1", "1 -2"))
    raw_csv = 'Ref,Val,Package,PosX,PosY,Rot,Side\n"U1","x","SOT-23-5",1.0,2.0,180.000000,top\n'
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw_csv))
    monkeypatch.setattr(
        jlcpcb.rotations, "load_table", lambda: [Correction(pattern="^SOT-23", rotation=100)]
    )

    result = jlcpcb.export_cpl(board, tmp_path / "cpl.csv")

    assert result["rows"] == 1
    assert "warning" not in result
    [entry] = result["corrections_applied"]
    assert entry["designator"] == "U1"
    assert entry["rotation_original"] == 180.0
    assert entry["rotation_corrigida"] == 280.0  # 180 + 100, top (sem flip)
    assert "offset_pendente" not in entry

    out_text = (tmp_path / "cpl.csv").read_text(encoding="utf-8")
    assert "U1" in out_text
    assert "280.00" in out_text
    # o CSV cru intermediário não deve sobrar
    assert not (tmp_path / "cpl.raw.csv").exists()


def test_export_cpl_offset_correction_marked_pending_and_warns(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("J1", "1 -2"))
    raw_csv = (
        'Ref,Val,Package,PosX,PosY,Rot,Side\n'
        '"J1","x","TESTOFFSET_2x2mm",1.0,2.0,0.000000,top\n'
    )
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw_csv))
    monkeypatch.setattr(
        jlcpcb.rotations,
        "load_table",
        lambda: [Correction(pattern="^TESTOFFSET", rotation=50, offset_x=1.5, offset_y=0.0)],
    )

    result = jlcpcb.export_cpl(board, tmp_path / "cpl.csv")

    [entry] = result["corrections_applied"]
    assert entry["designator"] == "J1"
    assert entry["rotation_corrigida"] == 50.0
    assert entry["offset_pendente"] == {"offset_x": 1.5, "offset_y": 0.0}

    assert "warning" in result
    assert "J1" in result["warning"]
    assert "offset" in result["warning"].lower()

    # posição gravada NÃO leva o offset — só PosX/PosY crus do kicad-cli
    out_text = (tmp_path / "cpl.csv").read_text(encoding="utf-8")
    assert "1.0000,2.0000" in out_text


def test_export_cpl_table_unavailable_still_generates_with_warning(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("U1", "1 -2"))
    raw_csv = 'Ref,Val,Package,PosX,PosY,Rot,Side\n"U1","x","SOT-23-5",1.0,2.0,180.000000,top\n'
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw_csv))

    def _raise():
        raise RotationTableUnavailable("cache ausente")

    monkeypatch.setattr(jlcpcb.rotations, "load_table", lambda: _raise())

    result = jlcpcb.export_cpl(board, tmp_path / "cpl.csv")

    assert result["rows"] == 1
    assert result["corrections_applied"] == []
    assert "warning" in result
    assert "tabela indisponível" in result["warning"]


def test_export_cpl_missing_column_raises_unexpected_cli_output(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("U1", "1 -2"))
    # kicad-cli hipotético que removeu a coluna Rot
    raw_csv = 'Ref,Val,Package,PosX,PosY,Side\n"U1","x","SOT-23-5",1.0,2.0,top\n'
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw_csv))
    monkeypatch.setattr(jlcpcb.rotations, "load_table", lambda: [])

    with pytest.raises(UnexpectedCliOutput) as exc_info:
        jlcpcb.export_cpl(board, tmp_path / "cpl.csv")

    assert "Rot" in str(exc_info.value)


def test_export_cpl_non_numeric_rot_raises_unexpected_cli_output(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("U1", "1 -2"))
    raw_csv = 'Ref,Val,Package,PosX,PosY,Rot,Side\n"U1","x","SOT-23-5",1.0,2.0,not-a-number,top\n'
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw_csv))
    monkeypatch.setattr(
        jlcpcb.rotations, "load_table", lambda: [Correction(pattern="^SOT-23", rotation=100)]
    )

    with pytest.raises(UnexpectedCliOutput) as exc_info:
        jlcpcb.export_cpl(board, tmp_path / "cpl.csv")

    assert "U1" in str(exc_info.value)
    assert "Rot" in str(exc_info.value)


# --- Mid X/Mid Y no centro dos pads soldados ---------------------------------

_HEADER_1X4 = "".join(_pad(f"0 {y}", "thru_hole", '"*.Cu" "*.Mask"') for y in (0, 2.54, 5.08, 7.62))


def _export(tmp_path, monkeypatch, board: Path, *lines: str):
    """`lines` são linhas do pos: `ref,PosX,PosY,side`. Devolve (retorno, linhas do CPL)."""
    raw = "Ref,Val,Package,PosX,PosY,Rot,Side\n"
    for line in lines:
        ref, x, y, side = line.split(",")
        raw += f"{ref},x,P,{x},{y},0,{side}\n"
    monkeypatch.setattr(jlcpcb.kicad_cli, "pcb_export_pos", _fake_pcb_export_pos(raw))
    monkeypatch.setattr(jlcpcb.rotations, "load_table", lambda: [])
    result = jlcpcb.export_cpl(board, tmp_path / "cpl.csv")
    text = (tmp_path / "cpl.csv").read_text(encoding="utf-8")
    return result, [tuple(row.split(",")[:3]) for row in text.splitlines()[1:]]


def test_export_cpl_uses_pad_centre_for_header_with_origin_on_pin_1(tmp_path, monkeypatch) -> None:
    board = _make_board(
        tmp_path,
        _footprint("J1", "10 20", _HEADER_1X4),
        _footprint("J2", "50 20 90", _HEADER_1X4),
    )

    result, rows = _export(tmp_path, monkeypatch, board, "J1,10,-20,top", "J2,50,-20,top")

    assert rows == [("J1", "10.0000", "-23.8100"), ("J2", "53.8100", "-20.0000")]
    assert result["position_adjusted"][0] == {
        "designator": "J1",
        "mid_original": [10.0, -20.0],
        "mid_corrigido": [10.0, -23.81],
        "deslocamento_mm": 3.81,
    }
    assert "warning" not in result


def test_export_cpl_sorts_adjustments_and_skips_tiny_ones(tmp_path, monkeypatch) -> None:
    board = _make_board(
        tmp_path,
        _footprint("R1", "1 1", _pad("-1 0") + _pad("1.01 0")),  # 0,005 mm: não conta
        _footprint("R2", "5 1", _pad("0 0") + _pad("2 0")),
        _footprint("R3", "9 1", _pad("0 0") + _pad("6 0")),
    )

    result, rows = _export(
        tmp_path, monkeypatch, board, "R1,1,-1,top", "R2,5,-1,top", "R3,9,-1,top"
    )

    assert [e["designator"] for e in result["position_adjusted"]] == ["R3", "R2"]
    assert rows[0] == ("R1", "1.0000", "-1.0000")


def test_export_cpl_ignores_paste_only_pads_and_npth(tmp_path, monkeypatch) -> None:
    pads = (
        _pad("0 0")
        + _pad("2 0")
        + _pad("20 20", layers='"F.Paste"')
        + _pad("-10 0", "np_thru_hole", '"*.Cu" "*.Mask"')
    )
    board = _make_board(tmp_path, _footprint("U1", "10 10", pads))

    _, rows = _export(tmp_path, monkeypatch, board, "U1,10,-10,top")

    assert rows == [("U1", "11.0000", "-10.0000")]


def test_export_cpl_footprint_without_soldered_pad_keeps_origin(tmp_path, monkeypatch) -> None:
    hole = _pad("3 0", "np_thru_hole", '"*.Cu"')
    board = _make_board(tmp_path, _footprint("H1", "10 10", hole))

    result, rows = _export(tmp_path, monkeypatch, board, "H1,10,-10,top")

    assert rows == [("H1", "10.0000", "-10.0000")]
    assert result["position_adjusted"] == []
    assert "warning" not in result


def test_export_cpl_repeated_reference_is_matched_by_origin(tmp_path, monkeypatch) -> None:
    board = _make_board(
        tmp_path,
        _footprint("REF**", "10 10", _pad("0 0") + _pad("2 0")),
        _footprint("REF**", "30 10", _pad("0 0") + _pad("8 0")),
    )

    _, rows = _export(tmp_path, monkeypatch, board, "REF**,30,-10,top", "REF**,10,-10,top")

    assert [r[1] for r in rows] == ["34.0000", "11.0000"]


def test_export_cpl_bottom_side_uses_stored_local_coordinates(tmp_path, monkeypatch) -> None:
    pads = "".join(_pad(at, layers='"B.Cu" "B.Mask"') for at in ("0 0", "4 0", "4 -3"))
    board = _make_board(tmp_path, _footprint("Q1", "30 40 90", pads, layer="B.Cu"))

    _, rows = _export(tmp_path, monkeypatch, board, "Q1,30,-40,bottom")

    assert rows == [("Q1", "28.5000", "-38.0000")]


def test_export_cpl_footprint_not_found_keeps_position_and_warns(tmp_path, monkeypatch) -> None:
    board = _make_board(tmp_path, _footprint("U1", "10 10", _pad("5 0")))

    result, rows = _export(tmp_path, monkeypatch, board, "U1,10.5,-10,top")

    assert rows == [("U1", "10.5000", "-10.0000")]
    assert result["position_adjusted"] == []
    assert "U1" in result["warning"]


def _thru(at: str, size: str, drill: str, layers: str = '"*.Cu" "*.Mask"') -> str:
    return f'(pad "1" thru_hole oval (at {at}) (size {size}) (drill {drill}) (layers {layers}))'


@pytest.mark.parametrize("size,drill", [("1.8 1.8", "1.8"), ("1 2", "oval 1.2 2")])
def test_export_cpl_ignores_guide_pin_without_ring(tmp_path, monkeypatch, size, drill) -> None:
    pads = _pad("-2 0") + _pad("2 0") + _thru("-30 -20", size, drill)
    board = _make_board(tmp_path, _footprint("BT1", "10 10", pads))

    result, rows = _export(tmp_path, monkeypatch, board, "BT1,10,-10,top")

    assert rows == [("BT1", "10.0000", "-10.0000")]
    assert result["position_adjusted"] == []


def test_export_cpl_counts_oval_slot_with_ring(tmp_path, monkeypatch) -> None:
    pads = _pad("0 0") + _thru("4 0", "1 3", "oval 0.6 3")  # anel só num eixo ainda solda
    board = _make_board(tmp_path, _footprint("J1", "10 10", pads))

    _, rows = _export(tmp_path, monkeypatch, board, "J1,10,-10,top")

    assert rows == [("J1", "12.0000", "-10.0000")]


def test_export_cpl_ignores_covered_thermal_via_but_not_maskless_smd(tmp_path, monkeypatch) -> None:
    pads = (
        _pad("0 0")
        + _pad("4 0", layers='"F.Cu"')
        + _thru("20 0", "0.5 0.5", "0.2", '"*.Cu"')
    )
    board = _make_board(tmp_path, _footprint("U1", "10 10", pads))

    _, rows = _export(tmp_path, monkeypatch, board, "U1,10,-10,top")

    assert rows == [("U1", "12.0000", "-10.0000")]


def test_export_cpl_custom_pad_keeps_origin_and_warns(tmp_path, monkeypatch) -> None:
    custom = '(pad "2" smd custom (at 3 0) (size 1 1) (layers "F.Cu" "F.Mask"))'
    board = _make_board(
        tmp_path,
        _footprint("Q1", "10 10", _pad("0 0") + custom),
        _footprint("H1", "30 10"),  # sem pad soldado: não avisa
    )

    result, rows = _export(tmp_path, monkeypatch, board, "Q1,10,-10,top", "H1,30,-10,top")

    assert rows[0] == ("Q1", "10.0000", "-10.0000")
    assert result["position_adjusted"] == []
    assert "custom" in result["warning"] and "origem" in result["warning"]
    assert "Q1" in result["warning"] and "H1" not in result["warning"]


def test_export_cpl_lists_only_the_50_largest_adjustments(tmp_path, monkeypatch) -> None:
    footprints = [
        _footprint(f"R{i}", f"{i * 100} 10", _pad("0 0") + _pad(f"{i} 0")) for i in range(1, 61)
    ]
    board = _make_board(tmp_path, *footprints)

    result, _ = _export(
        tmp_path, monkeypatch, board, *[f"R{i},{i * 100},-10,top" for i in range(1, 61)]
    )

    assert result["position_adjusted_total"] == 60
    assert [e["designator"] for e in result["position_adjusted"]] == [
        f"R{i}" for i in range(60, 10, -1)
    ]


def test_export_cpl_reads_fp_text_reference_and_slash(tmp_path, monkeypatch) -> None:
    footprint = (
        '(footprint "T:X" (layer "F.Cu") (at 10 10)'
        ' (fp_text reference "A{slash}1" (at 0 0)) ' + _pad("4 0") + ")"
    )
    board = _make_board(tmp_path, footprint)

    result, rows = _export(tmp_path, monkeypatch, board, "A/1,10,-10,top")

    assert rows == [("A/1", "14.0000", "-10.0000")]
    assert "warning" not in result
