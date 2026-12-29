"""Estoque e preço, na JLCPCB, dos códigos LCSC de um BOM.

Usa a API de busca que o site jlcpcb.com chama, pública e sem login, mas NÃO
documentada: pode mudar ou sair do ar sem aviso. Só um POST por código, sem carrinho,
pedido ou envio de arquivo, e nada que identifique o usuário.
"""

from __future__ import annotations

import contextlib
import csv
import http.client
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..errors import InvalidInput, InvalidPath, PartsApiError

API_URL = (
    "https://jlcpcb.com/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
)
SOURCE = (
    "https://jlcpcb.com/parts (API não documentada). Estoque e preço mudam: valem só "
    "para o momento de `checked_at`."
)
PAUSE_S = 0.5  # pedidos em paralelo ou muito juntos respondem 429
RETRIES = 3
TTL_S = 24 * 3600
DEADLINE_S = 45  # por chamada: o cliente MCP desiste de uma tool que demora demais
_TIMEOUT_S = 10
_MAX_CONSECUTIVE_FAILURES = 3
_CODE = re.compile(r"C[0-9]+")
_COLUMNS = ["Designator", "Quantity", "LCSC Part #"]


def _post(body: bytes) -> bytes:
    request = urllib.request.Request(  # noqa: S310
        API_URL,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "mcp-kicad"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as resp:  # noqa: S310
        return resp.read()


def _request(code: str, deadline: float) -> bytes:
    """Resposta crua da busca. Repete em 429, 5xx e falha de rede, com espera crescente.

    Não repete se a espera passaria de `deadline` (`time.monotonic`).
    """
    body = json.dumps({"keyword": code, "currentPage": 1, "pageSize": 5}).encode()
    for attempt in range(RETRIES + 1):
        try:
            return _post(body)
        except urllib.error.HTTPError as exc:
            failure: Exception = exc
            if exc.code != 429 and exc.code < 500:
                break
        except (OSError, http.client.HTTPException) as exc:  # URLError e timeout são OSError
            failure = exc
        if attempt == RETRIES or time.monotonic() + 2**attempt >= deadline:
            break
        time.sleep(2**attempt)
    raise PartsApiError(f"falha ao consultar {code}: {failure}")


def _find(code: str, raw: bytes) -> dict[str, Any] | None:
    """O item com `componentCode` exatamente igual (a busca é por texto), ou None."""
    try:
        data = json.loads(raw)
        if "code" in data and data["code"] != 200:  # erro da API com HTTP 200
            raise PartsApiError(f"a API respondeu code {data['code']!r} para {code}")
        page = data["data"]["componentPageInfo"]
        items = (page or {}).get("list") or []
        item = next((i for i in items if i["componentCode"] == code), None)
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PartsApiError(f"resposta em formato inesperado para {code}: {exc!r}") from exc
    if item is not None:
        _normalize(code, item)  # valida antes de ir para o cache
    return item


def _normalize(code: str, item: dict[str, Any]) -> dict[str, Any]:
    try:
        library = item["componentLibraryType"]
        if library == "base":
            kind = "Basic"
        elif item.get("preferredComponentFlag"):
            kind = "Preferred"
        elif library == "expand":
            kind = "Extended"
        else:
            raise ValueError(f"componentLibraryType {library!r}")
        return {
            "lcsc": code,
            "model": item.get("componentModelEn"),
            "brand": item.get("componentBrandEn"),
            "package": item.get("componentSpecificationEn"),
            "type": kind,
            "stock": int(item["stockCount"]),
            "min_purchase": item.get("minPurchaseNum"),
            "prices": sorted(
                (int(p["startNumber"]), float(p["productPrice"]))
                for p in item.get("componentPrices") or []
            ),
        }
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise PartsApiError(f"resposta em formato inesperado para {code}: {exc!r}") from exc


def _cache_dir() -> Path:
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".cache"
    return root / "mcp-kicad" / "parts"


def _read_cache(code: str) -> tuple[float, dict[str, Any]] | None:
    """(quando, item) se houver cache válido e dentro do prazo; senão None."""
    try:
        data = json.loads((_cache_dir() / f"{code}.json").read_text(encoding="utf-8"))
        checked, item = float(data["checked_at"]), data["item"]
        _normalize(code, item)
    except (OSError, ValueError, KeyError, TypeError, PartsApiError):
        return None
    return (checked, item) if 0 <= time.time() - checked < TTL_S else None


def _write_cache(code: str, checked: float, item: dict[str, Any]) -> None:
    folder = _cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"checked_at": checked, "item": item}, f)
        os.replace(tmp, folder / f"{code}.json")
    finally:
        Path(tmp).unlink(missing_ok=True)


def _read_bom(bom_csv: str | Path) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """(código → quantidade e designators) e as linhas sem código."""
    source = Path(bom_csv).expanduser().resolve()
    if not source.is_file():
        raise InvalidPath(f"arquivo não encontrado: {source}")
    codes: dict[str, dict[str, Any]] = {}
    without: list[dict[str, Any]] = []
    try:
        with source.open(newline="", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            absent = [c for c in _COLUMNS if c not in (reader.fieldnames or [])]
            if absent:
                raise InvalidInput(f"BOM sem a(s) coluna(s) {', '.join(absent)}: {source}")
            for row in reader:
                designators = [d.strip() for d in (row["Designator"] or "").split(",") if d.strip()]
                code = (row["LCSC Part #"] or "").strip()
                if not code:
                    without.append(
                        {
                            "line": reader.line_num,
                            "designators": designators,
                            "value": row.get("Value"),
                            "footprint": row.get("Footprint"),
                        }
                    )
                    continue
                try:
                    quantity = int(row["Quantity"])
                except (TypeError, ValueError) as exc:
                    raise InvalidInput(
                        f"linha {reader.line_num}: Quantity não é inteiro: {row['Quantity']!r}"
                    ) from exc
                if quantity < 1:
                    raise InvalidInput(
                        f"linha {reader.line_num}: Quantity deve ser >= 1: {quantity}"
                    )
                entry = codes.setdefault(code, {"quantity": 0, "designators": []})
                entry["quantity"] += quantity
                entry["designators"] += designators
    except (UnicodeDecodeError, csv.Error) as exc:
        raise InvalidInput(f"CSV ilegível ({source}): {exc}") from exc
    return codes, without


def check_bom(bom_csv: str | Path, boards: int = 1, refresh: bool = False) -> dict[str, Any]:
    """Estoque e preço de cada código LCSC do BOM, para `boards` placas."""
    if boards < 1:
        raise InvalidInput(f"boards deve ser >= 1, recebido {boards}")
    codes, without = _read_bom(bom_csv)

    parts: list[dict[str, Any]] = []
    not_found: list[str] = []
    invalid: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    pending: list[str] = []
    failures = 0
    asked = False
    deadline = time.monotonic() + DEADLINE_S
    for code, entry in codes.items():
        if not _CODE.fullmatch(code):  # o código vira nome de arquivo e vai para a rede
            invalid.append({"lcsc": code, "designators": entry["designators"]})
            continue
        cached = None if refresh else _read_cache(code)
        if cached:
            checked, item = cached
        else:
            if asked and failures < _MAX_CONSECUTIVE_FAILURES and time.monotonic() < deadline:
                time.sleep(PAUSE_S)
            if time.monotonic() >= deadline:
                pending.append(code)
                continue
            if failures >= _MAX_CONSECUTIVE_FAILURES:
                errors.append(
                    {
                        "lcsc": code,
                        "designators": entry["designators"],
                        "error": f"não consultado: {failures} falhas de rede seguidas",
                    }
                )
                continue
            asked = True
            try:
                try:
                    raw = _request(code, deadline)
                except PartsApiError:
                    failures += 1
                    raise
                failures = 0
                item = _find(code, raw)
            except PartsApiError as exc:
                errors.append(
                    {"lcsc": code, "designators": entry["designators"], "error": str(exc)}
                )
                continue
            if item is None:  # não vai para o cache
                not_found.append(code)
                continue
            checked = time.time()
            with contextlib.suppress(OSError):  # o cache é só otimização
                _write_cache(code, checked, item)

        part = _normalize(code, item)
        needed = entry["quantity"] * boards
        unit = None
        for start, price in part.pop("prices"):
            if unit is None or start <= needed:  # abaixo do mínimo vale a primeira faixa
                unit = price
        parts.append(
            {
                **part,
                "needed": needed,
                "enough": part["stock"] >= needed,
                "unit_price_usd": unit,
                "line_total_usd": None if unit is None else round(unit * needed, 4),
                "designators": entry["designators"],
                "checked_at": datetime.fromtimestamp(checked, UTC).isoformat(
                    timespec="seconds"
                ),
            }
        )

    return {
        "parts": parts,
        "missing_lcsc": without,
        "not_found": not_found,
        "invalid": invalid,
        "errors": errors,
        "pending": pending,
        "complete": not pending and not errors,
        "total_usd": round(sum(p["line_total_usd"] or 0 for p in parts), 4),
        "counts": {
            kind: sum(p["type"] == kind for p in parts)
            for kind in ("Basic", "Preferred", "Extended")
        },
        "source": SOURCE,
    }
