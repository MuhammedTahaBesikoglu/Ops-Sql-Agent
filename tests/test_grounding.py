"""Unit tests for the number-grounding check."""

import pytest

from ops_sql_agent.agent.grounding import ungrounded_numbers
from tests.agent_fakes import result


@pytest.mark.parametrize(
    ("answer", "res", "question"),
    [
        ("Toplam 99441 sipariş var.", result(["n"], [[99441]]), ""),
        ("Toplam 99.441 sipariş var.", result(["n"], [[99441]]), ""),  # Turkish thousands
        ("Toplam 99,441 sipariş var.", result(["n"], [[99441]]), ""),  # English thousands
        ("Oran %8,11.", result(["oran"], [[8.11]]), ""),
        ("Oran %8,1.", result(["oran"], [[8.1123]]), ""),  # rounded to 1 decimal
        ("Oran %12,47.", result(["oran"], [[0.1247]]), ""),  # fraction shown as percent
        ("Ortalama 1.234,56 BRL.", result(["avg"], [[1234.56]]), ""),
        ("En çok SP (41746) sipariş verdi.", result(["s", "n"], [["SP", 41746]]), ""),
        ("Ağustos 2018'de 5 sipariş.", result(["n"], [[5]]), "Ağustos 2018"),
        ("2018-08 ayında 320 sipariş.", result(["m", "n"], [["2018-08-01T00:00:00", 320]]), ""),
        ("İlk 3 satıcı listelendi.", result(["s"], [["a"], ["b"], ["c"]]), ""),
    ],
)
def test_grounded_answers(answer: str, res: dict, question: str) -> None:
    assert ungrounded_numbers(answer, res, question) == []


@pytest.mark.parametrize(
    ("answer", "res", "bad"),
    [
        ("Toplam 123456 sipariş var.", result(["n"], [[99441]]), ["123456"]),
        ("Oran %42.", result(["oran"], [[8.11]]), ["42"]),
        ("SP 41746, RJ 13000.", result(["s", "n"], [["SP", 41746]]), ["13000"]),
    ],
)
def test_invented_numbers_are_detected(answer: str, res: dict, bad: list[str]) -> None:
    assert ungrounded_numbers(answer, res) == bad


def test_known_prompt_constants_are_grounded() -> None:
    res = {"columns": ["n"], "rows": [[99441]], "row_count": 1}
    answer = "2016-2018 arasında 99441 sipariş var."
    assert ungrounded_numbers(answer, res) == ["2016", "2018"]
    assert ungrounded_numbers(answer, res, known=[2016, 2017, 2018]) == []


def test_turkish_dates_are_checked_part_by_part() -> None:
    res = {"columns": ["ay"], "rows": [["2018-08-01T00:00:00"]], "row_count": 1}
    assert ungrounded_numbers("01.08.2018 ayında", res) == []
    assert ungrounded_numbers("01.09.2019 ayında", res) == ["01.09.2019"]
