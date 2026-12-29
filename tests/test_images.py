"""SVG do esquemático e render 3D da placa."""

from __future__ import annotations

from pathlib import Path

import pytest

from mcp_kicad import kicad_cli
from mcp_kicad.errors import InvalidInput, InvalidPath, KicadCliFailed

# Contorno de 30 x 20 mm, sem componentes.
BOARD = (
    '(kicad_pcb (version 20241229) (generator "test") (general (thickness 1.6))'
    ' (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))'
    " (gr_rect (start 10 10) (end 40 30) (stroke (width 0.1) (type default)) (fill no)"
    ' (layer "Edge.Cuts") (uuid "00000000-0000-0000-0000-000000000031")))'
)
SHEET = (
    '(kicad_sch (version 20250114) (generator "test")'
    ' (uuid "00000000-0000-0000-0000-000000000001") (paper "A4") (lib_symbols))'
)


@pytest.fixture
def board(tmp_path) -> Path:
    path = tmp_path / "b.kicad_pcb"
    path.write_text(BOARD, encoding="utf-8")
    return path


@pytest.fixture
def sheet(tmp_path) -> Path:
    path = tmp_path / "s.kicad_sch"
    path.write_text(SHEET, encoding="utf-8")
    return path


@pytest.fixture
def calls(monkeypatch) -> list[list[str]]:
    """`run` falso que cria a saída como o kicad-cli faria."""
    seen: list[list[str]] = []

    def fake_run(args, **kwargs):
        seen.append(args)
        out = Path(args[args.index("--output") + 1])
        if args[0] == "sch":
            (out / "s.svg").write_text("<svg/>", encoding="utf-8")
            (out / "s-sub.svg").write_text("<svg/>", encoding="utf-8")
        else:
            out.write_bytes(b"img")
        return kicad_cli.CliResult(0, "", "")

    monkeypatch.setattr(kicad_cli, "run", fake_run)
    return seen


def test_svg_returns_only_files_of_this_run(calls, sheet, tmp_path) -> None:
    out = tmp_path / "svg"
    out.mkdir()
    (out / "old.svg").write_text("x", encoding="utf-8")

    files = kicad_cli.sch_export_svg(sheet, out)

    assert files == [out / "s-sub.svg", out / "s.svg"]
    assert kicad_cli.sch_export_svg(sheet, out) == files  # reexecutar não esvazia a lista
    assert sorted(p.name for p in out.iterdir()) == ["old.svg", "s-sub.svg", "s.svg"]
    assert calls[0][:3] == ["sch", "export", "svg"]


def test_render_args(calls, board, tmp_path) -> None:
    out = tmp_path / "img" / "top.JPG"

    assert kicad_cli.pcb_render(board, out) == out
    assert out.read_bytes() == b"img"
    args = calls[0]
    assert args[:2] == ["pcb", "render"]
    for flag, value in (("--side", "top"), ("--width", "1600"), ("--height", "900")):
        assert args[args.index(flag) + 1] == value
    assert args[args.index("--quality") + 1] == "basic"
    assert "--rotate" not in args and "--perspective" not in args

    kicad_cli.pcb_render(board, out, side="back", quality="high", rotate="-45,0,45")
    args = calls[1]
    assert "--perspective" in args
    assert args[args.index("--rotate") + 1] == "-45,0,45"  # `--rotate=...` o kicad-cli recusa


@pytest.mark.parametrize(
    "kwargs",
    [
        {"side": "up"},
        {"quality": "user"},
        {"width": 0},
        {"height": 8193},
        {"rotate": "1,2"},
        {"rotate": "a,b,c"},
        {"rotate": "--define-var,0,0"},
    ],
)
def test_render_rejects_bad_arguments(calls, board, tmp_path, kwargs) -> None:
    with pytest.raises(InvalidInput):
        kicad_cli.pcb_render(board, tmp_path / "a.png", **kwargs)
    assert calls == []


def test_render_rejects_bad_output_path(calls, board, tmp_path) -> None:
    with pytest.raises(InvalidPath):
        kicad_cli.pcb_render(board, tmp_path / "a.bmp")
    link = tmp_path / "link.png"
    try:
        link.symlink_to(board)
    except OSError:
        pytest.skip("sem permissão para criar symlink")
    with pytest.raises(InvalidPath):
        kicad_cli.pcb_render(board, link)
    assert board.read_text(encoding="utf-8") == BOARD
    assert calls == []


def test_exit_zero_without_file_is_an_error(monkeypatch, board, sheet, tmp_path) -> None:
    monkeypatch.setattr(kicad_cli, "run", lambda args, **kw: kicad_cli.CliResult(0, "", ""))
    stale = tmp_path / "a.png"
    stale.write_bytes(b"velho")

    with pytest.raises(KicadCliFailed):
        kicad_cli.pcb_render(board, stale)
    with pytest.raises(KicadCliFailed):
        kicad_cli.sch_export_svg(sheet, tmp_path / "svg")
    assert stale.read_bytes() == b"velho"


@pytest.mark.integration
@pytest.mark.parametrize("rotate", [None, "-45,0,45"])
def test_render_with_real_kicad(board, tmp_path, rotate) -> None:
    out = kicad_cli.pcb_render(board, tmp_path / "r.png", width=320, height=200, rotate=rotate)

    assert out.read_bytes().startswith(b"\x89PNG\r\n\x1a\n")
    assert board.read_text(encoding="utf-8") == BOARD


@pytest.mark.integration
def test_svg_with_real_kicad(sheet, tmp_path) -> None:
    files = kicad_cli.sch_export_svg(sheet, tmp_path / "svg")

    assert [f.name for f in files] == ["s.svg"]
    assert "<svg" in files[0].read_text(encoding="utf-8")
