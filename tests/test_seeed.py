"""Perfil Seeed Fusion (fab/seeed.py) e regras em rules/seeed/.

Os unitários trocam o kicad-cli por geradores falsos. Os `integration` usam o
kicad-cli real: os exports sobre os demos e as regras sobre placas mínimas.
"""

from __future__ import annotations

import csv
import json
import re
import zipfile
from pathlib import Path

import pytest

from mcp_kicad import kicad_cli
from mcp_kicad.errors import KicadCliFailed, ProfileNotFound
from mcp_kicad.fab import seeed
from mcp_kicad.validate import checks as ck
from mcp_kicad.validate.config import load_project_config

# --- Regras e validate -------------------------------------------------------


def test_profiles_are_listed_and_readable() -> None:
    assert [p["slug"] for p in seeed.list_profiles()] == ["2layer", "4layer"]
    for slug in seeed.PROFILES:
        assert seeed.rules_text(slug).startswith("(version 1)")
    with pytest.raises(ProfileNotFound):
        seeed.rules_text("absoluto")


def test_validate_accepts_seeed_profiles_and_uses_their_rules(tmp_path) -> None:
    (tmp_path / ".mcp-kicad").mkdir()
    (tmp_path / ".mcp-kicad" / "validate.json").write_text(
        json.dumps({"fab_profile": "seeed-4layer"})
    )
    assert load_project_config(tmp_path)["fab_profile"] == "seeed-4layer"
    assert ck.fab_rules_text("seeed-4layer") == seeed.rules_text("4layer")
    assert ck.fab_rules_text("4layer").count("JLC") > 0


def test_apply_rules_backs_up_the_original_once(tmp_path) -> None:
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    (tmp_path / "board.kicad_dru").write_text("ORIGINAL")

    seeed.apply_rules(board)
    result = seeed.apply_rules(board, "4layer")

    assert (tmp_path / "board.kicad_dru.bak").read_text() == "ORIGINAL"
    assert (tmp_path / "board.kicad_dru").read_text() == seeed.rules_text("4layer")
    assert result["backup_preexistente"] is True
    assert "netclass" in result["warning"]


# --- Pacote, BOM e CPL com kicad-cli falso ------------------------------------

_LAYERS = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Silkscreen",
           "B.Silkscreen", "Edge.Cuts"]  # fmt: skip
_PROTEL = ["gtl", "g1", "g2", "gbl", "gts", "gbs", "gto", "gbo", "gm1"]

_SEEED_COMMON = [".GL2", ".GL3", ".GTS", ".GBS", ".GTO", ".GBO", ".GKO", ".TXT"]


def _fake_exports(monkeypatch, exts: list[str]) -> None:
    def gerbers(pcb, outdir, **kwargs):
        for ext in [*exts, "gbrjob"]:
            (Path(outdir) / f"board-layer.{ext}").write_text(ext)

    def drill(pcb, outdir):
        (Path(outdir) / "board.drl").write_text("M48")

    monkeypatch.setattr(seeed.jlcpcb, "fab_layers", lambda pcb: _LAYERS)
    monkeypatch.setattr(seeed.kicad_cli, "pcb_export_gerbers", gerbers)
    monkeypatch.setattr(seeed.kicad_cli, "pcb_export_drill", drill)


def _board(tmp_path: Path) -> Path:
    board = tmp_path / "board.kicad_pcb"
    board.write_text("(kicad_pcb)")
    return board


def test_package_renames_to_seeed_extensions_and_keeps_the_jlc_zip(tmp_path, monkeypatch) -> None:
    _fake_exports(monkeypatch, _PROTEL)
    (tmp_path / "production").mkdir()
    (tmp_path / "production" / "gerbers.zip").write_text("JLC")

    result = seeed.export_fab_package(_board(tmp_path))

    assert result["zip"] == str(tmp_path / "production" / "seeed" / "seeed-gerbers.zip")
    with zipfile.ZipFile(result["zip"]) as zf:
        extensions = sorted(Path(n).suffix for n in zf.namelist())
    assert extensions == sorted([*_SEEED_COMMON, ".GBL", ".GTL"])
    assert "warning" not in result
    assert (tmp_path / "production" / "gerbers.zip").read_text() == "JLC"
    assert seeed.export_fab_package(tmp_path / "board.kicad_pcb")["files"] == "10"


def test_package_warns_about_a_layer_without_file(tmp_path, monkeypatch) -> None:
    _fake_exports(monkeypatch, [e for e in _PROTEL if e != "gm1"])

    result = seeed.export_fab_package(_board(tmp_path))

    assert "Edge.Cuts" in result["warning"]


def test_package_warns_above_six_copper_layers(tmp_path, monkeypatch) -> None:
    _fake_exports(monkeypatch, [*_PROTEL, "g3", "g4", "g5", "g6"])
    layers = [*_LAYERS, "In3.Cu", "In4.Cu", "In5.Cu", "In6.Cu"]
    monkeypatch.setattr(seeed.jlcpcb, "fab_layers", lambda pcb: layers)

    result = seeed.export_fab_package(_board(tmp_path))

    assert result["warning"].startswith("a Seeed publica 1, 2, 4 e 6 camadas")


def test_package_failure_keeps_the_previous_zip(tmp_path, monkeypatch) -> None:
    _fake_exports(monkeypatch, _PROTEL)
    archive = Path(seeed.export_fab_package(_board(tmp_path))["zip"])
    good = archive.read_bytes()

    def boom(pcb, outdir):
        raise KicadCliFailed("boom", returncode=1)

    monkeypatch.setattr(seeed.kicad_cli, "pcb_export_drill", boom)
    with pytest.raises(KicadCliFailed):
        seeed.export_fab_package(tmp_path / "board.kicad_pcb")

    assert archive.read_bytes() == good


def test_bom_layout_field_precedence_and_missing_count(tmp_path, monkeypatch) -> None:
    schematic = tmp_path / "a.kicad_sch"
    schematic.write_text("x")
    seen: dict = {}

    def fake(sch, out, **kwargs):
        seen.update(kwargs)
        names = kwargs["fields"].split(",")
        rows = [
            {"Reference": "R1,R2", "QUANTITY": "2", "Seeed SKU": "SKU1", "MPN": "M1",
             "Link": "http://x"},
            {"Reference": "C1", "QUANTITY": "1", "Manufacturer Part Number": " M3 "},
            {"Reference": "U1", "QUANTITY": "1"},
            {"Reference": "J1", "QUANTITY": "1", "mpn": "M4"},
        ]  # fmt: skip
        with open(out, "w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=names)
            writer.writeheader()
            writer.writerows(rows)

    monkeypatch.setattr(seeed.kicad_cli, "sch_export_bom_fields", fake)
    result = seeed.export_bom(schematic, tmp_path / "bom.csv")

    assert (tmp_path / "bom.csv").read_text().splitlines() == [
        "Designator,MPN/Seeed SKU,Qty,Link",
        '"R1,R2",SKU1,2,http://x',
        "C1,M3,1,",
        "U1,,1,",
        "J1,M4,1,",
    ]
    assert result["rows"] == 4 and result["missing_mpn"] == 1
    assert "U1" in result["warning"] and "Exclude from BOM" in result["warning"]
    assert seen["exclude_dnp"] is True and seen["ref_range_delimiter"] == ""
    for field in (*seeed.MPN_FIELDS, "Link"):
        assert field in seen["group_by"].split(",")


def test_cpl_keeps_raw_rotation_and_warns(tmp_path, monkeypatch) -> None:
    seen: dict = {}

    def fake(pcb, out, **kwargs):
        seen[kwargs["smd_only"]] = kwargs
        rows = "Ref,Val,Package,PosX,PosY,Rot,Side\nU1,x,SOT-23,1,-2,90,bottom\n"
        if not kwargs["smd_only"]:
            # U1 repetido: through-hole com o mesmo Ref, em outra posição
            rows += "J1,x,HDR,3,-4,0,top\nU1,x,HDR,7,-8,0,top\n,x,HDR,9,-9,0,top\n"
        Path(out).write_text(rows)

    monkeypatch.setattr(seeed.kicad_cli, "pcb_export_pos", fake)
    result = seeed.export_cpl(_board(tmp_path), tmp_path / "cpl.csv")

    assert (tmp_path / "cpl.csv").read_text().splitlines() == [
        "Designator,Mid X,Mid Y,Rotation,Layer",
        "U1,1.0000,-2.0000,90.00,bottom",
    ]
    assert "rotação" in result["warning"] and "fiduciais" in result["warning"]
    assert seen[True] == {"exclude_dnp": True, "smd_only": True}
    assert seen[False] == {"exclude_dnp": True, "smd_only": False}
    assert result["left_out"] == ["J1", "U1", "(sem referência em X 9 Y -9)"]
    assert "J1, U1" in result["warning"]
    assert "origem do footprint" in result["warning"]


def _part(ref: str, x: int, attr: str, pads: str) -> str:
    attr_text = f"(attr {attr})" if attr else ""
    return f"""(footprint "t:{ref}" (layer "F.Cu") (at {x} 20)
      (property "Reference" "{ref}" (at 0 0) (layer "F.SilkS")) {attr_text} {pads})"""


@pytest.mark.integration
def test_real_cpl_follows_the_footprint_attribute(tmp_path) -> None:
    smd = '(pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask"))'
    tht = '(pad "2" thru_hole circle (at 2 0) (size 1.4 1.4) (drill 0.8) (layers "*.Cu"))'
    npth = '(pad "" np_thru_hole circle (at 2 0) (size 1 1) (drill 1) (layers "*.Cu"))'
    board = tmp_path / "t.kicad_pcb"
    items = "".join(
        [
            _part("U1", 5, "smd", smd),
            _part("U2", 15, "smd", smd + tht),
            _part("J1", 25, "smd", smd + npth),
            _part("J2", 35, "through_hole", tht),
            _part("X1", 45, "", smd),
        ]
    )
    _write_board(board, items, inner=False)

    result = seeed.export_cpl(board, tmp_path / "cpl.csv")

    with (tmp_path / "cpl.csv").open(newline="") as f:
        assert sorted(r["Designator"] for r in csv.DictReader(f)) == ["J1", "U1", "U2"]
    assert sorted(result["left_out"]) == ["J2", "X1"]


@pytest.mark.integration
def test_real_bom_reads_the_lowercase_mpn_field(demo_project, tmp_path) -> None:
    project = demo_project("cm5_minima")
    sheet = project / "PCIe-M2.kicad_sch"
    text = sheet.read_text(encoding="utf-8")
    old = '(property "LCSC" "C15850"'
    assert old in text
    sheet.write_text(text.replace(old, '(property "mpn" "ABC-1"', 1), encoding="utf-8")

    seeed.export_bom(project / "CM5_MINIMA_3.kicad_sch", tmp_path / "bom.csv")

    with (tmp_path / "bom.csv").open(newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["MPN/Seeed SKU"] == "ABC-1"]
    assert len(rows) == 1 and rows[0]["Qty"] == "1"


# --- kicad-cli real: exports --------------------------------------------------


@pytest.mark.integration
def test_real_package_bom_and_cpl(demo_project, tmp_path) -> None:
    project = demo_project("cm5_minima")  # 6 camadas

    package = seeed.export_fab_package(project / "CM5_MINIMA_3.kicad_pcb")
    bom = seeed.export_bom(project / "CM5_MINIMA_3.kicad_sch", tmp_path / "bom.csv")
    cpl = seeed.export_cpl(project / "CM5_MINIMA_3.kicad_pcb", tmp_path / "cpl.csv")

    with zipfile.ZipFile(package["zip"]) as zf:
        extensions = sorted(Path(n).suffix for n in zf.namelist())
    assert extensions == sorted([*_SEEED_COMMON, ".GL4", ".GL5", ".GBL", ".GTL"])
    assert "warning" not in package
    assert bom["rows"] > 0 and cpl["rows"] > 0


# --- kicad-cli real: cada regra reprova o que deve e só isso ------------------

_INNER = '(4 "In1.Cu" signal) (6 "In2.Cu" signal)'


def _write_board(
    path: Path, items: str, *, inner: bool, silk: tuple[str, str] = ("F.Silkscreen", "B.Silkscreen")
) -> None:
    path.write_text(
        f"""(kicad_pcb (version 20241229) (generator "pcbnew") (generator_version "9.0")
  (general (thickness 1.6))
  (paper "A4")
  (layers (0 "F.Cu" signal) {_INNER if inner else ""} (2 "B.Cu" signal)
    (9 "F.Adhes" user) (13 "F.Paste" user) (5 "F.SilkS" user "{silk[0]}")
    (7 "B.SilkS" user "{silk[1]}") (1 "F.Mask" user) (3 "B.Mask" user) (25 "Edge.Cuts" user))
  (setup)
  (net 0 "") (net 1 "A") (net 2 "B")
  (gr_rect (start 0 0) (end 60 60) (stroke (width 0.05) (type default)) (fill no)
    (layer "Edge.Cuts"))
  {items}
)""",
        encoding="utf-8",
    )


def _track(y: float, width: float, net: int = 1, layer: str = "F.Cu") -> str:
    return (
        f'(segment (start 10 {y}) (end 20 {y}) (width {width}) (layer "{layer}") (net {net}))'
    )


def _via(x: float, y: float, size: float, drill: float, net: int = 1) -> str:
    return f'(via (at {x} {y}) (size {size}) (drill {drill}) (layers "F.Cu" "B.Cu") (net {net}))'


def _pad(x: float, size: float, drill: float, *, kind="thru_hole", net=1, extra="") -> str:
    net_text = f'(net {net} "{"AB"[net - 1]}")' if kind != "np_thru_hole" else ""
    number = '""' if kind == "np_thru_hole" else '"1"'
    return f"""(footprint "t:p" (layer "F.Cu") (at {x} 30)
      (pad {number} {kind} circle (at 0 0) (size {size} {size}) (drill {drill})
        (layers "*.Cu" "*.Mask") {extra} {net_text}))"""


def _slot(x: float, w: float, h: float, *, plated: bool = True) -> str:
    kind, number = ("thru_hole", '"1"') if plated else ("np_thru_hole", '""')
    net = '(net 1 "A")' if plated else ""
    grow = 0.6 if plated else 0
    return f"""(footprint "t:sl" (layer "F.Cu") (at {x} 30)
      (pad {number} {kind} oval (at 0 0) (size {w + grow} {h + grow}) (drill oval {w} {h})
        (layers "*.Cu" "*.Mask") {net}))"""


def _text(height: float, thickness: float) -> str:
    return f"""(gr_text "X" (at 40 10) (layer "F.SilkS")
      (effects (font (size {height} {height}) (thickness {thickness}))))"""


def _silk_by_pad(gap: float) -> str:
    # pad SMD de 1x1 em (30, 40) e linha de silk de 0.12 mm a `gap` da borda dele
    y = 40 - 0.5 - gap - 0.06
    return f"""(footprint "t:s" (layer "F.Cu") (at 30 40)
      (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Mask") (net 1 "A")))
      (gr_line (start 29 {y:.4f}) (end 31 {y:.4f}) (stroke (width 0.12) (type default))
        (layer "F.SilkS"))"""


_CASTELLATED = "(property pad_prop_castellated)"

# (id, regra esperada, itens que violam, itens no limite permitido)
_CASES = [
    ("track", "largura mínima de trilha", _track(10, 0.095), _track(10, 0.1016)),
    ("space", "espaçamento mínimo de trilha",
     _track(10, 0.2) + _track(10.295, 0.2, net=2), _track(10, 0.2) + _track(10.302, 0.2, net=2)),
    ("via-drill", "furo mínimo de via", _via(30, 10, 0.5, 0.15), _via(30, 10, 0.4, 0.2)),
    ("via-ring", "anel anular mínimo de via", _via(30, 10, 0.39, 0.2), _via(30, 10, 0.4, 0.2)),
    ("pth-ring", "anel anular mínimo de PTH", _pad(10, 1.28, 1.0), _pad(10, 1.304, 1.0)),
    ("pth-max", "furo PTH", _pad(10, 6.4, 5.9), _pad(10, 6.3, 5.8)),
    ("npth-min", "furo mínimo NPTH",
     _pad(10, 0.15, 0.15, kind="np_thru_hole"), _pad(10, 8, 8, kind="np_thru_hole")),
    ("castellated", "furo mínimo castellated",
     _pad(10, 1.0, 0.45, extra=_CASTELLATED), _pad(10, 1.0, 0.5, extra=_CASTELLATED)),
    # o aceito é longo: slot metalizado não tem comprimento máximo
    ("slot-pth", "slot metalizado", _slot(10, 0.6, 2), _slot(10, 0.65, 6.5)),
    ("slot-npth", "slot não metalizado",
     _slot(10, 0.75, 2, plated=False), _slot(10, 0.8, 2, plated=False)),
    ("via-via", "furo a furo entre vias",
     _via(30, 10, 0.4, 0.2) + _via(30.49, 10, 0.4, 0.2),
     _via(30, 10, 0.4, 0.2) + _via(30.51, 10, 0.4, 0.2)),
    ("pth-pth", "furo a furo entre PTH",
     _pad(10, 1.4, 1.0) + _pad(11.44, 1.4, 1.0), _pad(10, 1.4, 1.0) + _pad(11.46, 1.4, 1.0)),
    ("text-thick", "texto mínimo de silkscreen", _text(1, 0.09), _text(1, 0.1016)),
    ("text-height", "texto mínimo de silkscreen", _text(0.55, 0.11), _text(0.5842, 0.11)),
    ("silk-pad", "silkscreen a pad", _silk_by_pad(0.14), _silk_by_pad(0.16)),
    ("edge", "cobre ao contorno", _track(0.38, 0.2), _track(0.41, 0.2)),
]  # fmt: skip


def _violations(tmp_path: Path, profile: str, items: str, *, inner: bool, **board_kw) -> list[str]:
    """Descrições das violações que citam uma regra Seeed (o resto é default do KiCad)."""
    board = tmp_path / "t.kicad_pcb"
    _write_board(board, items, inner=inner, **board_kw)
    seeed.apply_rules(board, profile)
    report = kicad_cli.drc_report(board, tmp_path / "drc.json", parity=False)
    return [v["description"] for v in report["violations"] if "Seeed" in v["description"]]


@pytest.mark.integration
@pytest.mark.parametrize("profile,inner", [("2layer", False), ("4layer", True)])
@pytest.mark.parametrize("rule,bad,good", [c[1:] for c in _CASES], ids=[c[0] for c in _CASES])
def test_rule_rejects_the_violation_and_accepts_the_limit(
    tmp_path, profile, inner, rule, bad, good
) -> None:
    found = _violations(tmp_path, profile, bad, inner=inner)
    assert any(rule in d for d in found), found
    assert _violations(tmp_path, profile, good, inner=inner) == []


@pytest.mark.integration
@pytest.mark.parametrize("profile", ["2layer", "4layer"])
def test_inner_layers_have_their_own_minimum(tmp_path, profile) -> None:
    def check(items: str) -> list[str]:
        return _violations(tmp_path, profile, items, inner=True)

    assert any("(internas)" in d for d in check(_track(10, 0.14, layer="In1.Cu")))
    assert check(_track(10, 0.1524, layer="In1.Cu")) == []
    assert check(_track(10, 0.11)) == []  # externa: 0.11 passa
    # espaçamento interno não é publicado: nenhuma regra Seeed
    spaced = _track(10, 0.2, layer="In2.Cu") + _track(10.34, 0.2, net=2, layer="In2.Cu")
    assert check(spaced) == []


@pytest.mark.integration
@pytest.mark.parametrize("profile", ["2layer", "4layer"])
def test_renamed_silkscreens_keep_the_profile_loaded(tmp_path, profile) -> None:
    found = _violations(
        tmp_path,
        profile,
        _track(10, 0.095) + _text(1, 0.09),
        inner=False,
        silk=("Silk Top", "Silk Bottom"),
    )
    assert any("largura mínima de trilha" in d for d in found), found
    assert any("texto mínimo de silkscreen" in d for d in found), found


@pytest.mark.integration
@pytest.mark.parametrize("profile", ["2layer", "4layer"])
def test_refill_draws_the_same_zones_with_the_profile(tmp_path, profile) -> None:
    zone = """(zone (net 1) (net_name "A") (layer "F.Cu") (hatch edge 0.5)
      (connect_pads (clearance 0.5)) (min_thickness 0.25)
      (fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))
      (polygon (pts (xy 0 0) (xy 60 0) (xy 60 60) (xy 0 60))))"""
    board = tmp_path / "t.kicad_pcb"
    # o slot NPTH oblongo dentro da zona é o par que a regra de borda alcançaria
    items = _pad(30, 2, 1) + _track(10, 0.2, net=2) + _slot(45, 1.5, 4, plated=False) + zone

    def fill(rules: str) -> list[str]:
        _write_board(board, items, inner=False)
        board.with_suffix(".kicad_dru").write_text(rules, encoding="utf-8")
        kicad_cli.run(
            ["pcb", "drc", "--refill-zones", "--save-board", "-o", str(tmp_path / "fill.rpt")]
            + [str(board)]
        )
        text = board.read_text(encoding="utf-8")
        return re.findall(r"\(filled_polygon.*?\n\t\t\)", text, re.S)

    plain = fill("(version 1)\n")
    assert plain
    assert fill(seeed.rules_text(profile)) == plain
