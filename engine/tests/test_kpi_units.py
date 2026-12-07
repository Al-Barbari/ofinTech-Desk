"""KPI formulas carry units: a formula must give the unit its KPI declares (issue #53)."""

from __future__ import annotations

import unittest

from desk_engine.analysis.formula import parse
from desk_engine.analysis.kpis import CATALOG, UNIT_EXCEPTIONS, declared_units, definitions
from desk_engine.analysis.units import show, unit_issue

from .helpers import Harness
from .test_financial_analysis import ledger_lines

BUILT_IN = {k["id"]: parse(k["formula"]) for k in CATALOG}
DECLARED = declared_units(definitions({}))


def issue(text: str, unit: str) -> str | None:
    return unit_issue(parse(text), unit, BUILT_IN, DECLARED)


class Rules(unittest.TestCase):
    def test_every_standard_kpi_checks_except_the_listed_exceptions(self) -> None:
        failing = {k["id"] for k in CATALOG if unit_issue(BUILT_IN[k["id"]], k["unit"], BUILT_IN)}
        self.assertEqual(failing, set(UNIT_EXCEPTIONS))

    def test_a_balance_over_a_flow_times_a_number_of_days_is_days(self) -> None:
        self.assertIsNone(issue("receivables / SUMN(revenue, 3) * 91.25", "days"))
        self.assertIsNone(issue("cash / IFPOS(SUMN(burn, 3) / 3)", "months"))

    def test_money_divided_by_money_is_a_ratio_not_days(self) -> None:
        self.assertEqual(issue("gross_profit / revenue", "days"),
                         "“gross_profit / revenue” gives a ratio, not days.")
        self.assertIsNone(issue("gross_profit / revenue", "percent"))

    def test_a_balance_added_to_a_flow_is_reported_with_both_parts(self) -> None:
        message = issue("cash + SUMN(revenue, 3)", "money")
        self.assertIn("money held at a date (cash)", message)
        self.assertIn("money over a period (SUMN(revenue, 3))", message)

    def test_flows_over_different_periods_are_reported(self) -> None:
        message = issue("SUMN(ocf, 3) + SUMN(icf, 12)", "money")
        self.assertIn("a flow over 3 months", message)
        self.assertIn("a flow over 12 months", message)
        self.assertIsNone(issue("SUMN(ocf, 3) + SUMN(icf, 3)", "money"))

    def test_money_plus_a_ratio_is_an_error(self) -> None:
        self.assertIn("with a ratio (gross_profit / revenue)", issue("revenue + gross_profit / revenue", "money"))

    def test_a_number_added_or_compared_takes_the_unit_of_the_rest(self) -> None:
        self.assertIsNone(issue("MIN(cash / IFPOS(SUMN(burn, 3) / 3), 24)", "months"))
        self.assertIsNone(issue("dso - 30", "days"))
        self.assertIsNone(issue("revenue - 10000", "money"))
        self.assertIsNone(issue("MAX(1, 2)", "ratio"))
        # Multiplied, a number is still a plain number: money times 2 is not days.
        self.assertIn("gives money over a period", issue("revenue * 2", "days"))

    def test_a_standard_exception_brings_its_declared_unit(self) -> None:
        self.assertEqual(set(DECLARED), set(UNIT_EXCEPTIONS))
        self.assertIsNone(issue("collection_rate * 100", "ratio"))
        self.assertIsNone(issue("net_debt_to_ebitda / 2", "ratio"))
        self.assertIn("gives a ratio", issue("net_debt_to_ebitda", "days"))

    def test_a_changed_exception_is_read_from_its_formula(self) -> None:
        changed = declared_units(definitions({"net_debt_to_ebitda": {"formula": "net_debt / SUMN(ebitda, 3)"}}))
        self.assertNotIn("net_debt_to_ebitda", changed)
        self.assertIn("collection_rate", changed)

    def test_a_profit_over_a_balance_is_a_return_shown_as_a_percent(self) -> None:
        self.assertIsNone(issue("SUMN(net_profit, 12) / AVGBAL(equity)", "percent"))

    def test_a_kpi_named_in_a_formula_brings_its_own_unit(self) -> None:
        self.assertIsNone(issue("dso + dio - dpo", "days"))
        self.assertIn("gives a time", issue("dso", "money"))

    def test_minus_and_zero_take_the_unit_of_what_they_are_used_with(self) -> None:
        self.assertIsNone(issue("-cash", "money"))
        self.assertIsNone(issue("MAX(0, SUMN(ocf, 3))", "money"))

    def test_a_number_kpi_is_not_checked(self) -> None:
        self.assertIsNone(issue("cash + SUMN(revenue, 3)", "number"))

    def test_the_part_named_reads_back_as_the_same_formula(self) -> None:
        for node in BUILT_IN.values():
            self.assertEqual(parse(show(node)), node)


class Saving(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness()
        self.ws = self.h.setup_workspace()
        conn = self.h.api("POST", f"/api/w/{self.ws}/connections/custom", json={"label": "ERP", "mode": "push"})
        r = self.h.client.post("/api/ingest/v1/accounting/journal-lines", json={"lines": ledger_lines()},
                               headers={"authorization": f"Bearer {conn['ingest_key']}"})
        self.assertEqual(r.status_code, 200, r.text)

    def tearDown(self) -> None:
        self.h.close()

    def put(self, kid: str, body: dict, expect: int = 200) -> dict:
        return self.h.api("PUT", f"/api/w/{self.ws}/analysis/kpis/{kid}", json=body, expect=expect)

    def cards(self) -> dict[str, dict]:
        return {k["id"]: k for k in self.h.api("GET", f"/api/w/{self.ws}/analysis")["kpis"]}

    def test_a_custom_kpi_on_a_standard_exception_or_with_a_cap_is_saved(self) -> None:
        self.put("lev_half", {"name": "Half leverage", "unit": "ratio", "formula": "net_debt_to_ebitda / 2"})
        self.put("runway_cap", {"name": "Runway, capped", "unit": "months",
                                "formula": "MIN(cash / IFPOS(SUMN(burn, 3) / 3), 24)"})
        cards = self.cards()
        self.assertIsNone(cards["lev_half"]["unit_issue"])
        self.assertIsNone(cards["runway_cap"]["unit_issue"])

    def test_a_custom_kpi_whose_formula_does_not_give_its_unit_is_refused(self) -> None:
        refused = self.put("rent_days", {"name": "Rent days", "unit": "days", "formula": "opex / revenue"}, 422)
        self.assertEqual(refused["error"], "bad_unit")
        self.assertIn("“opex / revenue” gives a ratio, not days.", refused["message"])
        self.put("rent_ratio", {"name": "Rent to revenue", "unit": "percent", "formula": "opex / revenue"})
        self.put("rent_ratio", {"unit": "money"}, 422)
        self.assertEqual(self.cards()["rent_ratio"]["unit"], "percent")

    def test_a_saved_formula_that_fails_the_check_is_flagged_and_still_computed(self) -> None:
        self.put("gross_margin", {"formula": "SUMN(gross_profit, 3)"})
        card = self.cards()["gross_margin"]
        self.assertIsNotNone(card["value"])
        self.assertEqual(card["unit_issue"], "“SUMN(gross_profit, 3)” gives money over a period, not a percent.")
        detail = self.h.api("GET", f"/api/w/{self.ws}/analysis/kpis/gross_margin")
        self.assertEqual(detail["unit_issue"], card["unit_issue"])

    def test_the_standard_scorecard_has_no_flags(self) -> None:
        self.assertEqual({k: c["unit_issue"] for k, c in self.cards().items() if c["unit_issue"]}, {})


if __name__ == "__main__":
    unittest.main()
