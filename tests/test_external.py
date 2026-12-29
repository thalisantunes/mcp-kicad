"""Testes de src/mcp_kicad/external.py com programas falsos (scripts em tmp_path).

Nenhum KiTherm, padne ou boardkit de verdade é chamado.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from mcp_kicad import external
from mcp_kicad.errors import (
    CodeExecutionNotAllowed,
    ExternalToolFailed,
    ExternalToolNotFound,
    InvalidPath,
    InvalidPowerFile,
)

# Cada falso anota os argumentos em <script>.log antes de rodar o corpo do teste.
_HEADER = """#!{python}
import json, sys, time
from pathlib import Path
with open(__file__ + ".log", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
args = sys.argv[1:]
"""

_KITHERM = """
state = Path(__file__ + ".state")
if args[0] == "sources":
    with state.open("a") as f:
        f.write(json.dumps([args[3], float(args[5])]) + "\\n")
if args[0] == "run":
    temps = {"U1": 40.0, "U2": 61.5}
    added = [json.loads(line) for line in state.read_text().splitlines()]
    print(json.dumps({"T_ref_C": 25.0, "notes": ["n"], "sources": [
        {"ref": r, "power_W": w, "T_max_C": temps[r]} for r, w in added]}))
"""

_PADNE = """
if args[0] == "paraview":
    piece = '<Piece><PointData><DataArray Name="voltage">{}</DataArray></PointData></Piece>'
    body = piece.format("3.3 3.29 3.295") + piece.format("0 0")
    xml = f"<VTKFile><UnstructuredGrid>{body}</UnstructuredGrid></VTKFile>"
    Path(args[2]).mkdir(exist_ok=True)
    Path(args[2], "F.Cu.vtu").write_text(xml)
"""

# Mesmas opções da CLI real: flag desconhecida sai com 2, como no argparse dela.
_BOARDKIT = """
import argparse, os
ap = argparse.ArgumentParser(allow_abbrev=False)
sub = ap.add_subparsers(dest="action", required=True)
web = sub.add_parser("web3d", allow_abbrev=False)
web.add_argument("placa")
web.add_argument("--saida", required=True)
for flag in ("--funcoes", "--blocos", "--erro", "--kicad", "--node-modules"):
    web.add_argument(flag)
web.add_argument("--step", action="store_true")
for name in ("desenhar", "conferir-desenho"):
    p = sub.add_parser(name, allow_abbrev=False)
    p.add_argument("pasta")
    p.add_argument("blocos", nargs="*")
    for flag in ("--desenho", "--saida", "--simbolos", "--footprints", "--lib"):
        p.add_argument(flag)
    if name == "conferir-desenho":
        p.add_argument("--kicad-cli")
ns = ap.parse_args(args)
Path(__file__ + ".env").write_text(os.environ.get("KICAD_CLI", ""))
if ns.action == "web3d":
    Path(ns.saida, "index.html").write_text("x")
    print("resumo")
elif ns.action == "desenhar":
    for b in ns.blocos:
        Path(ns.saida, b + ".kicad_sch").write_text("x")
else:
    for b in ns.blocos:
        print(f"bloco {b}: REPROVADA")
    sys.exit(1)
"""


@pytest.fixture(autouse=True)
def _no_real_tools(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    for name in ("MCP_KICAD_KITHERM", "MCP_KICAD_PADNE", "MCP_KICAD_BOARDKIT", "MCP_KICAD_CLI"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """`fake(nome, corpo)`: cria o script, aponta MCP_KICAD_<NOME> e devolve `chamadas()`."""

    def make(name: str, body: str):
        script = tmp_path / f"fake-{name}"
        script.write_text(_HEADER.format(python=sys.executable) + body, encoding="utf-8")
        script.chmod(0o755)
        monkeypatch.setenv(f"MCP_KICAD_{name.upper()}", str(script))
        log = Path(f"{script}.log")
        return lambda: [json.loads(line) for line in log.read_text().splitlines()]

    return make


def _touch(path: Path, text: str = "x") -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


@pytest.fixture
def inputs(tmp_path):
    base = tmp_path / "proj"
    _touch(base / "blocos" / "fonte.json", "{}")
    _touch(base / "desenho" / "fonte.py", "")
    return {
        "pcb": _touch(base / "minha_placa.kicad_pcb"),
        "pro": _touch(base / "minha_placa.kicad_pro"),
        "powers": _touch(base / "potencias.json", '{"U1": 1.0, "U2": {"W": 2}}'),
        "blocks": str(base / "blocos"),
        "layout": str(base / "desenho"),
        "out": str(tmp_path / "out"),
    }


def _call(tool: str, inputs: dict[str, str]):
    return {
        "thermal": lambda: external.thermal_sim(inputs["pcb"], inputs["powers"], inputs["out"]),
        "drop": lambda: external.voltage_drop(inputs["pro"], inputs["out"]),
        "web3d": lambda: external.export_web3d(inputs["pcb"], inputs["out"]),
        "draw": lambda: external.draw_schematic(inputs["blocks"], inputs["layout"], True),
    }[tool]()


_TOOLS = [("thermal", "kitherm"), ("drop", "padne"), ("web3d", "boardkit"), ("draw", "boardkit")]


@pytest.mark.parametrize(("tool", "program"), _TOOLS)
def test_missing_program_says_how_to_install(tool, program, inputs) -> None:
    with pytest.raises(ExternalToolNotFound) as exc_info:
        _call(tool, inputs)

    message = str(exc_info.value)
    assert "[MK-EXT-001]" in message
    assert f"MCP_KICAD_{program.upper()}" in message
    assert "Instale" in message or "não distribuída publicamente" in message


@pytest.mark.parametrize(("tool", "program"), _TOOLS)
def test_timeout_is_reported(tool, program, inputs, fake, monkeypatch) -> None:
    fake(program, "time.sleep(30)\n")
    for name in ("THERMAL_TIMEOUT_S", "DROP_TIMEOUT_S", "BOARDKIT_TIMEOUT_S"):
        monkeypatch.setattr(external, name, 1)

    with pytest.raises(ExternalToolFailed, match="excedeu 1s"):
        _call(tool, inputs)


@pytest.mark.parametrize(("tool", "key"), [("thermal", "pcb"), ("drop", "pro"), ("web3d", "pcb")])
def test_missing_or_wrong_input_is_rejected(tool, key, inputs, tmp_path) -> None:
    with pytest.raises(InvalidPath, match="não encontrado"):
        _call(tool, {**inputs, key: str(tmp_path / "nada")})
    with pytest.raises(InvalidPath, match="esperado"):
        _call(tool, {**inputs, key: inputs["powers"]})


def test_draw_rejects_bad_folder_and_unknown_block(inputs, tmp_path) -> None:
    with pytest.raises(InvalidPath, match="diretório não encontrado"):
        external.draw_schematic(tmp_path / "nada", inputs["layout"], True)
    with pytest.raises(InvalidPath, match="diretório não encontrado"):
        external.draw_schematic(inputs["blocks"], tmp_path / "nada", True)
    with pytest.raises(InvalidPath, match="bloco não encontrado"):
        external.draw_schematic(inputs["blocks"], inputs["layout"], True, blocks=["--saida"])


@pytest.mark.parametrize(
    "content",
    [
        "nada",
        "[]",
        '{"-x": 1}',
        '{"U1": -1}',
        '{"U1": "1"}',
        '{"U*": 1}',
        '{"U1,U2": 1}',
        '{"U1-U4": 1}',
        '{"U": 1}',
        '{"U1": 1, "U1": 2}',
    ],
)
def test_thermal_rejects_bad_power_file(content, inputs) -> None:
    _touch(Path(inputs["powers"]), content)

    with pytest.raises(InvalidPowerFile):
        _call("thermal", inputs)


@pytest.fixture
def scratch(tmp_path, monkeypatch) -> Path:
    """Temporário do sistema isolado, para conferir o que sobra nele."""
    folder = tmp_path / "scratch"
    folder.mkdir()
    monkeypatch.setattr(external.tempfile, "tempdir", str(folder))
    return folder


def test_thermal_builds_arguments_and_reads_the_report(inputs, fake, scratch) -> None:
    calls = fake("kitherm", _KITHERM)

    result = _call("thermal", inputs)

    project = result["project_path"]
    init, first, second, run = calls()
    assert init == ["init", project.removesuffix(".thermal.json") + ".kicad_pcb"]
    assert first == ["sources", project, "add", "U1", "--power", "1.0"]
    assert second == ["sources", project, "add", "U2", "--power", "2.0"]
    assert run == ["run", project, "--json", "--quiet"]
    assert (result["hottest_ref"], result["max_temperature_C"]) == ("U2", 61.5)
    assert "modelos 3D" in result["warning"]
    assert Path(result["report_path"]).is_file()
    assert Path(result["report_path"]).parent.parent == Path(inputs["out"])
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize(
    ("tool", "program", "body"),
    [
        ("thermal", "kitherm", _KITHERM),
        ("drop", "padne", _PADNE),
    ],
)
def test_without_outdir_nothing_is_left_behind(tool, program, body, inputs, fake, scratch) -> None:
    fake(program, body)

    result = _call(tool, {**inputs, "out": None})

    assert list(scratch.iterdir()) == []
    assert result.get("report_path") is None and result.get("vtu_dir") is None


@pytest.mark.parametrize("outdir", [True, False])
@pytest.mark.parametrize(("tool", "program"), [("thermal", "kitherm"), ("drop", "padne")])
def test_failure_removes_the_work_folder(tool, program, outdir, inputs, fake, scratch) -> None:
    fake(program, "sys.exit(3)\n")

    with pytest.raises(ExternalToolFailed):
        _call(tool, inputs if outdir else {**inputs, "out": None})

    assert list(scratch.iterdir()) == []
    assert not outdir or list(Path(inputs["out"]).iterdir()) == []


@pytest.mark.parametrize(
    "sources",
    [
        '[{"ref": "U1", "power_W": 1.0, "T_max_C": 30}]',
        '[{"ref": "U1", "power_W": 1.0, "T_max_C": 30},'
        ' {"ref": "U2", "power_W": 0.5, "T_max_C": 30}]',
    ],
)
def test_thermal_rejects_a_report_without_the_requested_powers(sources, inputs, fake) -> None:
    fake("kitherm", f"if args[0] == 'run':\n    print('{{\"sources\": ' + {sources!r} + '}}')\n")

    with pytest.raises(ExternalToolFailed, match="não simulou o que foi pedido: U2"):
        _call("thermal", inputs)


def test_thermal_unexpected_report_is_an_error(inputs, fake) -> None:
    fake("kitherm", "print('sem json')\n")

    with pytest.raises(ExternalToolFailed, match="fora do formato"):
        _call("thermal", inputs)


def test_drop_builds_arguments_and_reads_the_layers(inputs, fake, tmp_path) -> None:
    calls = fake("padne", _PADNE)
    directives = _touch(tmp_path / "cargas.txt")

    result = external.voltage_drop(inputs["pro"], inputs["out"], directives)

    solve, paraview = calls()
    assert solve == ["solve", inputs["pro"], result["solution_path"], "-D", directives]
    assert paraview == ["paraview", result["solution_path"], result["vtu_dir"]]
    assert result["worst_layer"] == "F.Cu"
    assert result["max_drop_mV"] == pytest.approx(10.0)
    assert result["layers"][0]["piece_count"] == 1


def test_drop_limits_the_pieces(inputs, fake, monkeypatch) -> None:
    monkeypatch.setattr(external, "_MAX_ITEMS", 1)
    fake("padne", _PADNE.replace('piece.format("0 0")', 'piece.format("1 1.001")'))

    layer = _call("drop", inputs)["layers"][0]

    assert layer["piece_count"] == 2
    assert [round(p["drop_mV"]) for p in layer["pieces"]] == [10]


def test_program_failure_carries_stderr(inputs, fake) -> None:
    fake("padne", "print('sem fonte', file=sys.stderr)\nsys.exit(3)\n")

    with pytest.raises(ExternalToolFailed, match="sem fonte"):
        _call("drop", inputs)


def test_web3d_lists_only_new_files_and_passes_kicad_cli_by_env(
    inputs, fake, tmp_path, monkeypatch
) -> None:
    calls = fake("boardkit", _BOARDKIT)
    cli = _touch(tmp_path / "kicad-cli")
    monkeypatch.setenv("MCP_KICAD_CLI", cli)
    _touch(Path(inputs["out"]) / "antigo.txt")

    result = _call("web3d", inputs)

    assert calls() == [["web3d", inputs["pcb"], "--saida", inputs["out"]]]
    assert Path(tmp_path / "fake-boardkit.env").read_text() == cli
    assert (result["files"], result["file_count"]) == (["index.html"], 1)
    assert result["output"] == "resumo"


def test_draw_runs_both_actions_and_reports_the_check(inputs, fake, tmp_path, monkeypatch) -> None:
    calls = fake("boardkit", _BOARDKIT)
    monkeypatch.setenv("MCP_KICAD_CLI", _touch(tmp_path / "kicad-cli"))
    sheets = Path(inputs["blocks"]).parent / "esquematico"

    result = _call("draw", inputs)

    draw, check = calls()
    assert draw == [
        "desenhar",
        inputs["blocks"],
        "fonte",
        "--saida",
        str(sheets),
        "--desenho",
        inputs["layout"],
    ]
    assert check == ["conferir-desenho", *draw[1:]]
    assert result["ok"] is False
    assert result["schematics"] == [str(sheets / "fonte.kicad_sch")]
    assert "REPROVADA" in result["check_output"]


@pytest.mark.parametrize("consent", [False, None, "true", 1])
def test_draw_requires_explicit_consent(consent, inputs, fake) -> None:
    fake("boardkit", _BOARDKIT)

    with pytest.raises(CodeExecutionNotAllowed, match="SÃO EXECUTADOS"):
        external.draw_schematic(inputs["blocks"], inputs["layout"], consent)

    assert not (Path(inputs["blocks"]).parent / "esquematico").exists()


def test_draw_requires_layout_dir_and_consent_in_the_signature(inputs) -> None:
    with pytest.raises(TypeError):
        external.draw_schematic(inputs["blocks"])


@pytest.mark.parametrize(
    "body",
    [
        "sys.exit(1)\n",  # desenhar falha com folha antiga na pasta
        "if args[0] != 'desenhar':\n    print('No module named x', file=sys.stderr)\n"
        "    sys.exit(1)\n",  # conferir sai 1 sem veredito
    ],
)
def test_draw_failure_is_an_error_not_a_result(body, inputs, fake) -> None:
    calls = fake("boardkit", body)
    _touch(Path(inputs["blocks"]).parent / "esquematico" / "fonte.kicad_sch")

    with pytest.raises(ExternalToolFailed):
        _call("draw", inputs)

    assert len(calls()) == (1 if body == "sys.exit(1)\n" else 2)


def test_program_runs_in_an_empty_temporary_folder(inputs, fake) -> None:
    fake("padne", "import os\nsys.exit(f'cwd={os.getcwd()} n={len(os.listdir())}')\n")

    with pytest.raises(ExternalToolFailed, match=r"mcp-kicad-cwd-\S+ n=0"):
        _call("drop", inputs)


def test_override_accepts_a_command_with_arguments(monkeypatch) -> None:
    monkeypatch.setenv("MCP_KICAD_KITHERM", f"{sys.executable} -m kitherm")

    assert external.find_tool("kitherm") == [sys.executable, "-m", "kitherm"]
