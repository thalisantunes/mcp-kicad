"""Conferência de ligações: netlist do KiCad contra um CSV `ref,pin,net`."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_kicad import kicad_cli, netlist
from mcp_kicad.errors import InvalidInput


def _comp(ref: str, pins: int = 4) -> str:
    numbers = "".join(f'(pin (num "{n}"))' for n in range(1, pins + 1))
    return f'(comp (ref "{ref}") (value "x") (units (unit (name "A") (pins {numbers}))))'


def _net(code: int, name: str, *nodes: str) -> str:
    body = "".join(
        '(node (ref "{}") (pin "{}") (pintype "passive"))'.format(*n.split(".")) for n in nodes
    )
    return f'(net (code "{code}") (name "{name}") (class "Default") {body})'


# Recorte no formato que o kicad-cli 10 grava.
NETLIST = (
    '(export (version "E") (design (source "a \\"b\\" (c).kicad_sch"))'
    f"(components {_comp('U1')}{_comp('R1', 2)}{_comp('R2', 2)})"
    "(nets "
    + _net(1, "/GND", "U1.1", "R1.2")
    + _net(2, "/sensor/SDA", "U1.2", "R1.1")
    + _net(3, "/sensor/SCL", "U1.3", "R2.1")
    + _net(4, "unconnected-(U1-Pad4)", "U1.4")
    + _net(5, "/a/EN", "R2.2")
    + "))"
)


@pytest.fixture
def check(tmp_path, monkeypatch):
    """`run(csv, netlist=NETLIST)` com a exportação do kicad-cli substituída."""
    state = {"netlist": NETLIST}

    def fake_export(sch, out):
        Path(out).write_text(state["netlist"], encoding="utf-8")
        state["out"] = Path(out)
        return Path(out)

    monkeypatch.setattr(kicad_cli, "sch_export_netlist", fake_export)

    def run(text: str, netlist_text: str = NETLIST, encoding: str = "utf-8"):
        state["netlist"] = netlist_text
        csv_path = tmp_path / "expected.csv"
        csv_path.write_text(text, encoding=encoding)
        return netlist.check_connections("x.kicad_sch", csv_path)

    run.state = state
    return run


def test_all_matching_with_bom_and_short_names(check) -> None:
    result = check(
        "ref,pin,net\nU1,1,GND\nU1,2,SDA\nU1,3,/sensor/SCL\nU1,4,\n", encoding="utf-8-sig"
    )

    assert result["ok"] is True
    assert result["checked"] == 4
    assert result["missing"] == result["wrong"] == result["extra"] == []
    assert not check.state["out"].parent.exists()  # temporário some no fim


def test_missing_pin_unconnected_pin_and_unknown_ref(check) -> None:
    result = check("ref,pin,net\nU1,4,GND\nU1,9,GND\nU9,1,GND\nU9,2,\n")

    assert result["ok"] is False
    assert [(m["ref"], m["pin"]) for m in result["missing"]] == [
        ("U1", "4"),
        ("U1", "9"),
        ("U9", "1"),
        ("U9", "2"),
    ]
    assert result["totals"]["missing"] == 4


def test_wrong_and_swapped(check) -> None:
    result = check("ref,pin,net\nU1,2,SCL\nU1,3,SDA\nU1,1,VCC\nR1,2,\n")

    wrong = {(w["ref"], w["pin"]): w for w in result["wrong"]}
    assert result["ok"] is False
    assert wrong["U1", "2"]["found"] == "/sensor/SDA"
    assert wrong["U1", "2"]["swapped_with"] == "U1.3"
    assert wrong["U1", "3"]["swapped_with"] == "U1.2"
    assert "swapped_with" not in wrong["U1", "1"]
    assert wrong["R1", "2"] == {"ref": "R1", "pin": "2", "expected": "", "found": "/GND"}


def test_extra_only_for_cited_refs_and_does_not_fail(check) -> None:
    result = check("ref,pin,net\nR1,1,SDA\n")

    assert result["ok"] is True
    assert result["extra"] == [{"ref": "R1", "pin": "2", "net": "/GND"}]


def test_short_name_shared_by_two_nets_is_ambiguous(check) -> None:
    text = NETLIST.replace("/sensor/SCL", "/b/SDA")

    result = check("ref,pin,net\nU1,2,SDA\n", text)

    assert result["ok"] is False
    assert result["wrong"][0]["ambiguous"] == ["/b/SDA", "/sensor/SDA"]


def test_exact_name_wins_over_hierarchical_one(check) -> None:
    text = NETLIST.replace("/sensor/SCL", "SDA")

    result = check("ref,pin,net\nU1,3,SDA\nU1,2,SDA\n", text)

    assert [(w["pin"], w["found"]) for w in result["wrong"]] == [("2", "/sensor/SDA")]


def test_pin_number_on_two_nets_is_wrong(check) -> None:
    text = NETLIST.replace('(node (ref "R2") (pin "1")', '(node (ref "U1") (pin "1")')

    result = check("ref,pin,net\nU1,1,GND\n", text)

    assert result["ok"] is False
    assert result["wrong"] == [
        {"ref": "U1", "pin": "1", "expected": "GND", "found": "/GND, /sensor/SCL"}
    ]


def test_loose_twin_pin_does_not_hide_the_connected_one(check) -> None:
    text = NETLIST.replace('(node (ref "U1") (pin "4")', '(node (ref "U1") (pin "1")')

    result = check("ref,pin,net\nU1,1,GND\n", text)

    assert result["ok"] is True, result


@pytest.mark.parametrize("expected", ["SDA/MOSI", "/sensor/SDA{slash}MOSI"])
def test_slash_inside_a_label_name(check, expected) -> None:
    text = NETLIST.replace("/sensor/SDA", "/sensor/SDA{slash}MOSI")

    result = check(f"ref,pin,net\nU1,2,{expected}\n", text)

    assert result["ok"] is True, result


def test_lists_are_capped_at_50(check) -> None:
    result = check("ref,pin,net\n" + "".join(f"U9,{n},GND\n" for n in range(60)))

    assert len(result["missing"]) == 50
    assert result["totals"]["missing"] == 60


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("", "vazio"),
        ("ref,pin,net\n", "vazio"),
        ("ref,pino,net\nU1,1,GND\n", "linha 1"),
        ("ref,pin,net\nU1,1,GND\nU1,,GND\n", "linha 3"),
        ("ref,pin,net\nU1,1\n", "linha 2"),
        ("ref,pin,net\nU1,1,GND\nU1,1,VCC\n", "linha 3"),
    ],
)
def test_bad_csv(check, text, fragment) -> None:
    with pytest.raises(InvalidInput, match=fragment):
        check(text)


def test_identical_repeated_row_is_accepted(check) -> None:
    assert check("ref,pin,net\nU1,1,GND\nU1,1,GND\n")["checked"] == 1


def _schematic() -> str:
    """Dois resistores genéricos ligados por rótulos: R1.1 e R2.1 em SDA, R1.2 em GND."""
    root = "00000000-0000-0000-0000-000000000001"

    def pin(number, y):
        angle = 270 if y > 0 else 90
        return (
            f"(pin passive line (at 0 {y} {angle}) (length 1.27)"
            f' (name "~") (number "{number}"))'
        )

    def symbol(ref, x, uid):
        return (
            f'(symbol (lib_id "T:P2") (at {x} 50.8 0) (unit 1) (uuid "{uid}")'
            f' (property "Reference" "{ref}" (at {x} 45 0))'
            f' (property "Value" "R" (at {x} 56 0))'
            f' (instances (project "t" (path "/{root}" (reference "{ref}") (unit 1)))))'
        )

    def label(name, x, y, uid):
        return f'(label "{name}" (at {x} {y} 0) (uuid "{uid}"))'

    uid = "00000000-0000-0000-0000-0000000000{}".format
    return (
        f'(kicad_sch (version 20250114) (generator "test") (uuid "{root}") (paper "A4")'
        f' (lib_symbols (symbol "T:P2" (symbol "P2_1_1" {pin(1, 3.81)} {pin(2, -3.81)})))'
        + symbol("R1", 50.8, uid(11))
        + symbol("R2", 76.2, uid(12))
        + label("SDA", 50.8, 46.99, uid(21))
        + label("SDA", 76.2, 46.99, uid(22))
        + label("GND", 50.8, 54.61, uid(23))
        + ")"
    )


@pytest.mark.integration
def test_check_connections_with_real_kicad(tmp_path) -> None:
    sch = tmp_path / "t.kicad_sch"
    sch.write_text(_schematic(), encoding="utf-8")
    expected = tmp_path / "e.csv"
    expected.write_text("ref,pin,net\nR1,1,SDA\nR1,2,GND\nR2,1,SDA\nR2,2,\n", encoding="utf-8")

    result = netlist.check_connections(sch, expected)

    assert result["ok"] is True, result
    assert result["extra"] == []
