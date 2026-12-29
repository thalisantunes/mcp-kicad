"""Programas externos opcionais: KiTherm, padne e boardkit.

Nenhum vem com este repositório e nenhum é importado: são instalados pelo usuário
e chamados só por subprocess (KiTherm e padne são GPL-3.0; este projeto é MIT).
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from .errors import (
    CodeExecutionNotAllowed,
    ExternalToolFailed,
    ExternalToolNotFound,
    InvalidPath,
    InvalidPowerFile,
)

THERMAL_TIMEOUT_S = 900
DROP_TIMEOUT_S = 900
BOARDKIT_TIMEOUT_S = 900
_TAIL_CHARS = 2000
_MAX_ITEMS = 200

_HOW_TO_INSTALL = {
    "kitherm": "Instale o KiTherm (GPL-3.0) conforme https://github.com/samerps/KiTherm",
    "padne": "Instale o padne (GPL-3.0) conforme https://github.com/atx/padne",
    "boardkit": "O boardkit é uma ferramenta à parte, não distribuída publicamente: "
    "esta tool só funciona para quem já o tem instalado",
}

# Só referência simples: curinga, vírgula e faixa mudariam várias peças de uma vez.
_REFERENCE = re.compile(r"[A-Za-z]+[0-9]+[A-Za-z0-9_]*")


def find_tool(name: str) -> list[str]:
    """Comando base do programa: `MCP_KICAD_<NOME>` (caminho ou comando) e depois o PATH."""
    variable = f"MCP_KICAD_{name.upper()}"
    override = os.environ.get(variable)
    if override:
        if Path(override).expanduser().is_file():
            command = [str(Path(override).expanduser())]
        else:
            try:
                command = shlex.split(override, posix=os.name != "nt")
            except ValueError:  # aspas desbalanceadas
                command = []
            command = [token.strip('"') for token in command]
    else:
        command = [name]

    found = shutil.which(command[0]) if command else None
    if not found:
        origin = f"{variable}={override!r} não é executável" if override else "não está no PATH"
        raise ExternalToolNotFound(
            f"{name} não encontrado ({origin}). {_HOW_TO_INSTALL[name]}"
            f". Deixe-o no PATH ou aponte {variable}."
        )
    return [os.path.abspath(found), *command[1:]]


def _run(
    name: str,
    command: list[str],
    *,
    timeout_s: int,
    ok: tuple[int, ...] = (0,),
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Roda em sessão própria: no timeout o grupo inteiro morre (há solvers como filhos).

    O cwd é sempre uma pasta vazia nova: com um override `python -m ...`, o cwd entra no
    sys.path, e um .py numa pasta do usuário seria importado. Os argumentos são absolutos.
    """
    with tempfile.TemporaryDirectory(prefix="mcp-kicad-cwd-") as cwd:
        try:
            proc = subprocess.Popen(  # noqa: S603
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,  # o stdin do servidor é o canal JSON-RPC
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                encoding="utf-8",
                errors="replace",
                start_new_session=True,
            )
        except OSError as exc:
            raise ExternalToolNotFound(f"não foi possível executar {command[0]!r}: {exc}") from exc
        try:
            stdout, stderr = proc.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired as exc:
            _kill(proc)
            raise ExternalToolFailed(f"{name} excedeu {timeout_s}s e foi encerrado") from exc
        except BaseException:
            _kill(proc)
            raise
    result = subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
    if proc.returncode not in ok or "Traceback (most recent call last)" in stderr:
        raise _failed(name, result)
    return result


def _failed(name: str, done: subprocess.CompletedProcess[str]) -> ExternalToolFailed:
    tail = (done.stderr or done.stdout).strip()[-_TAIL_CHARS:]
    return ExternalToolFailed(f"{name} falhou ({done.returncode}):\n{tail}")


def _kill(proc: subprocess.Popen) -> None:
    try:
        if hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        proc.kill()
    with contextlib.suppress(subprocess.TimeoutExpired):  # neto segurando o pipe
        proc.communicate(timeout=5)


def _file(path: str | Path, suffix: str | None = None) -> Path:
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise InvalidPath(f"arquivo não encontrado: {p}")
    if suffix and p.suffix != suffix:
        raise InvalidPath(f"esperado {suffix}, recebido {p.suffix}: {p}")
    return p


def _directory(path: str | Path) -> Path:
    p = Path(path).expanduser().resolve()
    if not p.is_dir():
        raise InvalidPath(f"diretório não encontrado: {p}")
    return p


def _output_dir(outdir: str | Path) -> Path:
    p = Path(outdir).expanduser().resolve()
    if p.exists() and not p.is_dir():
        raise InvalidPath(f"a saída precisa ser um diretório: {p}")
    p.mkdir(parents=True, exist_ok=True)
    return p


@contextlib.contextmanager
def _work_dir(prefix: str, outdir: str | Path | None) -> Iterator[Path]:
    """Pasta nova para uma execução. Só sobrevive se deu certo e o usuário passou `outdir`."""
    parent = None if outdir is None else _output_dir(outdir)
    work = Path(tempfile.mkdtemp(prefix=prefix, dir=parent))
    done = False
    try:
        yield work
        done = True
    finally:
        if not done or parent is None:
            shutil.rmtree(work, ignore_errors=True)


def _boardkit_env() -> dict[str, str] | None:
    """O kicad-cli fixado por `MCP_KICAD_CLI` chega ao boardkit por `KICAD_CLI`."""
    override = os.environ.get("MCP_KICAD_CLI")
    if override and Path(override).expanduser().is_file():
        return {**os.environ, "KICAD_CLI": str(Path(override).expanduser().resolve())}
    return None


# --- Calor (KiTherm) -------------------------------------------------------


def _read_powers(path: Path) -> dict[str, float]:
    """`{"U1": 1.0}` ou `{"U1": {"W": 1.0}}` para `{"U1": 1.0}`."""

    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        keys = [key for key, _ in pairs]
        repeated = sorted({key for key in keys if keys.count(key) > 1})
        if repeated:
            raise InvalidPowerFile(f"{path}: chave repetida: {', '.join(repeated)}")
        return dict(pairs)

    try:
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidPowerFile(f"{path} não é um JSON válido: {exc}") from exc
    if not isinstance(data, dict) or not data:
        raise InvalidPowerFile(f'{path}: esperado um objeto como {{"U1": 1.0}}')
    powers = {}
    for ref, value in data.items():
        watts = value.get("W") if isinstance(value, dict) else value
        if not _REFERENCE.fullmatch(ref):
            raise InvalidPowerFile(f"{path}: referência inválida {ref!r}")
        if (
            isinstance(watts, bool)
            or not isinstance(watts, int | float)
            or not math.isfinite(watts)
            or watts < 0
        ):
            raise InvalidPowerFile(f"{path}: potência de {ref} precisa ser um número >= 0 (W)")
        powers[ref] = float(watts)
    return powers


def thermal_sim(
    pcb: str | Path, power_file: str | Path, outdir: str | Path | None = None
) -> dict[str, Any]:
    board = _file(pcb, ".kicad_pcb")
    powers = _read_powers(_file(power_file, ".json"))
    base = find_tool("kitherm")
    # Pasta nova a cada chamada: o KiTherm grava ao lado da placa, e nada do usuário
    # (inclusive um .thermal.json editado) pode ser sobrescrito.
    with _work_dir("kitherm-", outdir) as work:
        copy = work / board.name
        shutil.copyfile(board, copy)
        project = copy.with_suffix(".thermal.json")

        def call(*args: str) -> str:
            return _run("kitherm", [*base, *args], timeout_s=THERMAL_TIMEOUT_S).stdout

        call("init", str(copy))
        for ref, watts in powers.items():
            call("sources", str(project), "add", ref, "--power", str(watts))
        output = call("run", str(project), "--json", "--quiet")
        result = _thermal_report(output, powers)
        report_path = work / "report.json"
        report_path.write_text(output, encoding="utf-8")

    kept = outdir is not None
    result["report_path"] = str(report_path) if kept else None
    result["project_path"] = str(project) if kept else None
    result["warning"] = (
        "Simulado com as condições de contorno padrão de um projeto novo do KiTherm, que "
        "podem não representar a montagem real. A placa é simulada numa cópia, sem os "
        "modelos 3D com caminho relativo ao projeto: o KiTherm estima o tamanho dessas peças."
    )
    return result


def _thermal_report(output: str, powers: dict[str, float]) -> dict[str, Any]:
    """Resumo do JSON do KiTherm, conferindo que cada potência pedida entrou."""
    try:
        report = json.loads(output)
        sources = sorted(
            (
                {"ref": s["ref"], "power_W": s["power_W"], "max_temperature_C": s["T_max_C"]}
                for s in report["sources"]
            ),
            key=lambda s: s["max_temperature_C"],
            reverse=True,
        )
        hottest = sources[0]
        used = {s["ref"]: float(s["power_W"]) for s in sources}
    except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise ExternalToolFailed(
            f"relatório do KiTherm fora do formato esperado ({type(exc).__name__}: {exc}):\n"
            f"{output.strip()[-_TAIL_CHARS:]}"
        ) from exc
    # o relatório arredonda para 4 casas
    wrong = [
        f"{ref} (pedido {watts} W, relatório {used.get(ref, 'sem a referência')})"
        for ref, watts in powers.items()
        if ref not in used or not math.isclose(used[ref], watts, abs_tol=1e-4)
    ]
    if wrong:
        raise ExternalToolFailed(f"o KiTherm não simulou o que foi pedido: {'; '.join(wrong[:20])}")
    return {
        "max_temperature_C": hottest["max_temperature_C"],
        "hottest_ref": hottest["ref"],
        "sources": sources,
        "reference_temperature_C": report.get("T_ref_C"),
        "power_in_W": report.get("power_in_W"),
        "heat_out_W": report.get("heat_out_W"),
        "notes": report.get("notes", []),
    }


# --- Queda de tensão (padne) -----------------------------------------------


def _read_vtu(path: Path) -> list[dict[str, float]]:
    """Faixa de tensão de cada pedaço de cobre em que há queda."""
    pieces = []
    for piece in ET.parse(path).getroot().iter("Piece"):  # noqa: S314
        for array in piece.iter("DataArray"):
            if array.get("Name") != "voltage":
                continue
            values = [float(token) for token in (array.text or "").split()]
            if values and max(values) - min(values) > 1e-9:
                low, high = min(values), max(values)
                pieces.append({"min_V": low, "max_V": high, "drop_mV": (high - low) * 1e3})
    return pieces


def voltage_drop(
    project: str | Path,
    outdir: str | Path | None = None,
    directives: str | Path | None = None,
) -> dict[str, Any]:
    kicad_pro = _file(project, ".kicad_pro")
    extra = ["-D", str(_file(directives))] if directives else []
    base = find_tool("padne")
    with _work_dir("padne-", outdir) as work:
        solution = work / "solution.padne"
        vtu = work / "vtu"
        for args in (
            ["solve", str(kicad_pro), str(solution), *extra],
            ["paraview", str(solution), str(vtu)],
        ):
            _run("padne", [*base, *args], timeout_s=DROP_TIMEOUT_S)
        layers = _read_layers(vtu)

    worst = max(layers, key=lambda x: x["max_drop_mV"], default=None)
    kept = outdir is not None
    result: dict[str, Any] = {
        "layers": layers,
        "max_drop_mV": worst["max_drop_mV"] if worst else None,
        "worst_layer": worst["layer"] if worst else None,
        "solution_path": str(solution) if kept else None,
        "vtu_dir": str(vtu) if kept else None,
    }
    if not layers:
        result["warning"] = "Nenhuma queda calculada: confira as diretivas !padne (fonte e carga)."
    return result


def _read_layers(vtu: Path) -> list[dict[str, Any]]:
    files = sorted(vtu.glob("*.vtu"))
    if not files:
        raise ExternalToolFailed("o padne não gerou nenhum arquivo .vtu")
    layers = []
    for path in files:
        try:
            pieces = _read_vtu(path)
        except (ET.ParseError, ValueError) as exc:
            raise ExternalToolFailed(f"não foi possível ler {path.name}: {exc}") from exc
        if pieces:
            pieces.sort(key=lambda p: p["drop_mV"], reverse=True)
            layers.append(
                {
                    "layer": path.stem,
                    "max_drop_mV": pieces[0]["drop_mV"],
                    "piece_count": len(pieces),
                    "pieces": pieces[:_MAX_ITEMS],
                }
            )
    return layers


# --- boardkit --------------------------------------------------------------


def _snapshot(folder: Path) -> dict[str, int]:
    return {p.name: p.stat().st_mtime_ns for p in folder.iterdir() if p.is_file()}


def export_web3d(pcb: str | Path, outdir: str | Path) -> dict[str, Any]:
    board = _file(pcb, ".kicad_pcb")
    base = find_tool("boardkit")
    dest = _output_dir(outdir)
    before = _snapshot(dest)
    command = [*base, "web3d", str(board), "--saida", str(dest)]
    done = _run("boardkit", command, timeout_s=BOARDKIT_TIMEOUT_S, env=_boardkit_env())
    files = sorted(n for n, stamp in _snapshot(dest).items() if before.get(n) != stamp)
    return {
        "outdir": str(dest),
        "files": files[:_MAX_ITEMS],
        "file_count": len(files),
        "output": done.stdout.strip()[-_TAIL_CHARS:],
    }


def draw_schematic(
    blocks_dir: str | Path,
    layout_dir: str | Path,
    allow_code_execution: bool,
    blocks: list[str] | None = None,
    outdir: str | Path | None = None,
) -> dict[str, Any]:
    """`boardkit desenhar` seguido de `boardkit conferir-desenho` com as mesmas pastas."""
    if allow_code_execution is not True:
        raise CodeExecutionNotAllowed(
            "os arquivos de posição de layout_dir são .py e SÃO EXECUTADOS pelo boardkit, "
            "com as permissões do seu usuário. Só se você confia nessa pasta, chame de novo "
            "com allow_code_execution=true."
        )
    source = _directory(blocks_dir)
    layout = _directory(layout_dir)
    available = sorted(p.stem for p in source.glob("*.json"))
    if not available:
        raise InvalidPath(f"nenhum bloco .json em: {source}")
    names = blocks or available
    for name in names:
        if name not in available or name.startswith("-"):
            raise InvalidPath(f"bloco não encontrado em {source}: {name!r}")

    base = find_tool("boardkit")
    dest = _output_dir(outdir if outdir is not None else source.parent / "esquematico")
    args = [str(source), *names, "--saida", str(dest), "--desenho", str(layout)]

    def call(action: str, ok: tuple[int, ...]) -> subprocess.CompletedProcess[str]:
        return _run(
            "boardkit",
            [*base, action, *args],
            timeout_s=BOARDKIT_TIMEOUT_S,
            ok=ok,
            env=_boardkit_env(),
        )

    drawn = call("desenhar", (0,))
    # 1 = bloco reprovado, mas só se cada bloco pedido recebeu um veredito.
    checked = call("conferir-desenho", (0, 1))
    judged = set(re.findall(r"^bloco (.+): (?:aprovada|REPROVADA)$", checked.stdout, re.M))
    if not judged >= set(names):
        raise _failed("boardkit conferir-desenho", checked)

    def text(done: subprocess.CompletedProcess[str]) -> str:
        return (done.stdout + done.stderr).strip()[-_TAIL_CHARS * 2 :]

    return {
        "ok": checked.returncode == 0,
        "schematics": [
            str(dest / f"{name}.kicad_sch")
            for name in names
            if (dest / f"{name}.kicad_sch").is_file()
        ],
        "draw_output": text(drawn),
        "check_output": text(checked),
    }
