"""Consulta de BOM na JLCPCB. Nenhum teste acessa a rede: `parts._post` é substituído."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from mcp_kicad.errors import InvalidInput
from mcp_kicad.fab import parts

HEADER = "Designator,Footprint,Quantity,Value,LCSC Part #\n"


def _item(code: str, **over) -> dict:
    item = {
        "componentCode": code,
        "componentModelEn": "MODEL",
        "componentBrandEn": "BRAND",
        "componentSpecificationEn": "0603",
        "componentLibraryType": "base",
        "preferredComponentFlag": False,
        "stockCount": 1000,
        "minPurchaseNum": 1,
        "componentPrices": [
            {"startNumber": 1, "endNumber": 9, "productPrice": 0.1},
            {"startNumber": 10, "endNumber": -1, "productPrice": 0.05},
        ],
    }
    return {**item, **over}


def _response(*items) -> bytes:
    return json.dumps({"data": {"componentPageInfo": {"list": list(items)}}}).encode()


def _http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(parts.API_URL, status, "erro", {}, io.BytesIO(b""))


class FakeApi:
    """`responses[code]`: bytes, exceção, ou lista consumida a cada pedido."""

    def __init__(self) -> None:
        self.responses: dict = {}
        self.calls: list[str] = []
        self.sleeps: list[float] = []

    def post(self, body: bytes) -> bytes:
        code = json.loads(body)["keyword"]
        self.calls.append(code)
        answer = self.responses.get(code, _response(_item(code)))
        if isinstance(answer, list):
            answer = answer.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
def api(tmp_path, monkeypatch) -> FakeApi:
    fake = FakeApi()
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(parts, "_post", fake.post)
    monkeypatch.setattr(parts.time, "sleep", fake.sleeps.append)
    return fake


@pytest.fixture
def bom(tmp_path):
    def write(*rows: str):
        path = tmp_path / "bom.csv"
        path.write_text(HEADER + "".join(f"{r}\n" for r in rows), encoding="utf-8")
        return path

    return write


def test_prices_stock_types_and_totals(api, bom) -> None:
    api.responses["C2"] = _response(
        _item("C20"), _item("C2", componentLibraryType="expand", stockCount=3)
    )
    api.responses["C3"] = _response(
        _item("C3", componentLibraryType="expand", preferredComponentFlag=True)
    )
    path = bom(
        '"R1,R2",R_0603,2,10k,C1',
        "U1,SOT-23,1,IC,C2",
        "D1,SOD,1,D,C3",
        "R3,R_0603,1,10k,C1",
        "J1,Conn,1,J,",
        "X1,X,1,X,abc",
    )

    result = parts.check_bom(path, boards=5)

    by_code = {p["lcsc"]: p for p in result["parts"]}
    assert by_code["C1"]["needed"] == 15
    assert by_code["C1"]["designators"] == ["R1", "R2", "R3"]
    assert by_code["C1"]["unit_price_usd"] == 0.05
    assert by_code["C1"]["line_total_usd"] == 0.75
    assert by_code["C1"]["type"] == "Basic"
    assert by_code["C1"]["enough"] is True
    assert by_code["C1"]["checked_at"]
    assert by_code["C2"]["unit_price_usd"] == 0.1
    assert (by_code["C2"]["stock"], by_code["C2"]["enough"]) == (3, False)
    assert by_code["C2"]["type"] == "Extended"
    assert by_code["C3"]["type"] == "Preferred"
    assert result["total_usd"] == 1.75
    assert result["counts"] == {"Basic": 1, "Preferred": 1, "Extended": 1}
    assert [m["designators"] for m in result["missing_lcsc"]] == [["J1"]]
    assert [i["lcsc"] for i in result["invalid"]] == ["abc"]
    assert result["errors"] == result["not_found"] == []
    assert "jlcpcb.com" in result["source"]
    assert api.calls == ["C1", "C2", "C3"]
    assert api.sleeps == [parts.PAUSE_S] * 2


@pytest.mark.parametrize(
    "payload",
    [
        {"data": {"componentPageInfo": None}},
        {"data": {"componentPageInfo": {"list": None}}},
        {"data": {"componentPageInfo": {"list": [_item("C10")]}}},
    ],
)
def test_not_found(api, bom, payload) -> None:
    api.responses["C1"] = json.dumps(payload).encode()

    result = parts.check_bom(bom("R1,R,1,1k,C1"))

    assert result["not_found"] == ["C1"]
    assert result["parts"] == []


@pytest.mark.parametrize(
    "body",
    [
        b"<html>",
        b"[]",
        b'{"data": null}',
        _response({"componentCode": "C1"}),
        _response(_item("C1", componentPrices=[{}])),
        _response(_item("C1", stockCount="muito")),
    ],
)
def test_unexpected_format_is_a_project_error(api, bom, body) -> None:
    api.responses["C1"] = body

    result = parts.check_bom(bom("R1,R,1,1k,C1", "R2,R,1,2k,C2"))

    assert result["errors"][0]["lcsc"] == "C1"
    assert result["errors"][0]["error"].startswith("[MK-FAB-005]")
    assert [p["lcsc"] for p in result["parts"]] == ["C2"]


@pytest.mark.parametrize(
    "failure", [_http_error(429), _http_error(503), TimeoutError(), urllib.error.URLError("x")]
)
def test_retries_with_growing_wait(api, bom, failure) -> None:
    api.responses["C1"] = [failure, failure, _response(_item("C1"))]

    result = parts.check_bom(bom("R1,R,1,1k,C1"))

    assert [p["lcsc"] for p in result["parts"]] == ["C1"]
    assert len(api.calls) == 3
    assert api.sleeps == sorted(api.sleeps) and api.sleeps[0] < api.sleeps[1]


def test_gives_up_after_three_retries_and_4xx_does_not_retry(api, bom) -> None:
    api.responses["C1"] = _http_error(500)
    api.responses["C2"] = _http_error(400)

    result = parts.check_bom(bom("R1,R,1,1k,C1", "R2,R,1,1k,C2"))

    assert api.calls == ["C1"] * 4 + ["C2"]
    assert [e["lcsc"] for e in result["errors"]] == ["C1", "C2"]


def test_stops_after_three_consecutive_network_failures(api, bom) -> None:
    for code in ("C1", "C2", "C3"):
        api.responses[code] = _http_error(403)

    result = parts.check_bom(bom(*(f"R{n},R,1,1k,C{n}" for n in range(1, 6))))

    assert api.calls == ["C1", "C2", "C3"]
    assert [e["lcsc"] for e in result["errors"]] == ["C1", "C2", "C3", "C4", "C5"]
    assert "não consultado" in result["errors"][-1]["error"]


def test_cache_hit_refresh_expiry_and_corruption(api, bom, monkeypatch, tmp_path) -> None:
    path = bom("R1,R,1,1k,C1")
    first = parts.check_bom(path)
    cached = tmp_path / "cache" / "mcp-kicad" / "parts" / "C1.json"
    assert cached.is_file()
    assert list(cached.parent.iterdir()) == [cached]

    assert parts.check_bom(path)["parts"] == first["parts"]
    assert len(api.calls) == 1
    parts.check_bom(path, refresh=True)
    assert len(api.calls) == 2

    cached.write_text("{quebrado", encoding="utf-8")
    assert parts.check_bom(path)["parts"]
    assert len(api.calls) == 3

    now = parts.time.time()
    monkeypatch.setattr(parts.time, "time", lambda: now + parts.TTL_S + 1)
    parts.check_bom(path)
    assert len(api.calls) == 4


def test_post_sends_only_the_code_and_a_generic_user_agent(monkeypatch) -> None:
    seen = {}

    def fake_urlopen(request, timeout):
        seen.update(request=request, timeout=timeout)
        return io.BytesIO(b"{}")

    monkeypatch.setattr(parts.urllib.request, "urlopen", fake_urlopen)

    assert parts._post(b'{"keyword":"C1"}') == b"{}"
    request = seen["request"]
    assert request.full_url == parts.API_URL
    assert request.get_method() == "POST"
    assert dict(request.header_items()) == {
        "Content-type": "application/json",
        "User-agent": "mcp-kicad",
    }


def test_bad_input(api, bom, tmp_path) -> None:
    with pytest.raises(InvalidInput, match="boards"):
        parts.check_bom(bom("R1,R,1,1k,C1"), boards=0)
    with pytest.raises(InvalidInput, match="linha 2"):
        parts.check_bom(bom("R1,R,dois,1k,C1"))
    other = tmp_path / "o.csv"
    other.write_text("a,b\n1,2\n", encoding="utf-8")
    with pytest.raises(InvalidInput, match="coluna"):
        parts.check_bom(other)
    assert api.calls == []


@pytest.mark.parametrize("status", [500, 429, None])
def test_error_code_in_the_body_is_a_failure_not_not_found(api, bom, status) -> None:
    api.responses["C1"] = json.dumps({"code": status, "data": None}).encode()

    result = parts.check_bom(bom("R1,R,1,1k,C1"))

    assert result["not_found"] == []
    assert [e["lcsc"] for e in result["errors"]] == ["C1"]
    assert result["complete"] is False


def test_code_200_in_the_body_is_accepted(api, bom) -> None:
    api.responses["C1"] = json.dumps({"code": 200, **json.loads(_response(_item("C1")))}).encode()

    assert [p["lcsc"] for p in parts.check_bom(bom("R1,R,1,1k,C1"))["parts"]] == ["C1"]


def test_not_found_is_not_cached(api, bom) -> None:
    api.responses["C1"] = _response()
    path = bom("R1,R,1,1k,C1")

    parts.check_bom(path)
    parts.check_bom(path)

    assert api.calls == ["C1", "C1"]


def test_unwritable_cache_does_not_fail_the_query(api, bom, monkeypatch, tmp_path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("XDG_CACHE_HOME", str(blocker))

    result = parts.check_bom(bom("R1,R,1,1k,C1"))

    assert [p["lcsc"] for p in result["parts"]] == ["C1"]


@pytest.mark.parametrize("checked", ["9999999999", "Infinity", "-Infinity", "NaN"])
def test_cache_with_impossible_date_is_ignored(api, bom, tmp_path, checked) -> None:
    folder = tmp_path / "cache" / "mcp-kicad" / "parts"
    folder.mkdir(parents=True)
    item = json.dumps(_item("C1"))
    (folder / "C1.json").write_text(f'{{"checked_at": {checked}, "item": {item}}}')

    parts.check_bom(bom("R1,R,1,1k,C1"))

    assert api.calls == ["C1"]


@pytest.mark.parametrize("quantity", ["0", "-2"])
def test_quantity_below_one(api, bom, quantity) -> None:
    with pytest.raises(InvalidInput, match="linha 2"):
        parts.check_bom(bom(f"R1,R,{quantity},1k,C1"))


def test_row_without_code_does_not_need_quantity(api, bom) -> None:
    result = parts.check_bom(bom("J1,Conn,,J,"))

    assert [m["designators"] for m in result["missing_lcsc"]] == [["J1"]]
    assert result["complete"] is True


@pytest.fixture
def clock(monkeypatch):
    """Relógio falso: cada pedido à API leva `clock[1]` segundos."""
    state = [0.0, 20.0]
    monkeypatch.setattr(parts.time, "monotonic", lambda: state[0])
    return state


def _slow(api, monkeypatch, clock) -> None:
    def post(body: bytes) -> bytes:
        clock[0] += clock[1]
        return api.post(body)

    monkeypatch.setattr(parts, "_post", post)


def test_deadline_leaves_pending_and_next_call_resumes(api, bom, monkeypatch, clock) -> None:
    parts.check_bom(bom("R5,R,1,1k,C5"))
    api.calls.clear()
    _slow(api, monkeypatch, clock)
    path = bom(*(f"R{n},R,1,1k,C{n}" for n in range(1, 6)))

    first = parts.check_bom(path)

    assert api.calls == ["C1", "C2", "C3"]  # 0 s, 20 s, 40 s
    assert first["pending"] == ["C4"]
    assert first["complete"] is False
    assert [p["lcsc"] for p in first["parts"]] == ["C1", "C2", "C3", "C5"]

    second = parts.check_bom(path)

    assert api.calls == ["C1", "C2", "C3", "C4"]
    assert second["pending"] == []
    assert second["complete"] is True


def test_no_retry_after_the_deadline(api, bom, monkeypatch, clock) -> None:
    clock[1] = 30.0
    api.responses["C1"] = _http_error(500)
    _slow(api, monkeypatch, clock)

    result = parts.check_bom(bom("R1,R,1,1k,C1", "R2,R,1,1k,C2"))

    assert api.calls == ["C1", "C1"]
    assert [e["lcsc"] for e in result["errors"]] == ["C1"]
    assert result["pending"] == ["C2"]
