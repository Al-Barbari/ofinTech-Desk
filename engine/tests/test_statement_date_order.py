"""One date order for a whole bank statement.

04/07/2026 is the 4th of July or the 7th of April, and only a date with a number above 12 says which. The reader
used to decide row by row: in a statement written month first it read 04/19/2026 as the 19th of April and the
04/07/2026 above it as the 4th of July, so every line dated on or before the 12th landed in the wrong month, and a
statement with no such evidence was read day first with nothing said. The three files here are the ones sent with
the report (issue #47); the first row of each is the assertion, because checking only the row that settles the
order would miss it.
"""

from __future__ import annotations

import unittest

from desk_engine.close.statement import date_order, read_statement

from .helpers import Harness
from .test_close import ledger_xlsx

HEAD = "Date,Description,Amount,Balance\n"
FIRST = "04/07/2026,Fictional deposit,25.00,125.00\n"


def read(rows: str, country: str | None = None) -> dict:
    return read_statement((HEAD + rows).encode(), "statement.csv", country)


class DateOrder(unittest.TestCase):
    def test_a_later_row_that_shows_month_first_dates_the_whole_statement(self) -> None:
        got = read(FIRST + "04/19/2026,Fictional fee,-7.00,118.00\n")
        self.assertEqual([x["date"] for x in got["lines"]], ["2026-04-07", "2026-04-19"])
        self.assertEqual((got["first_date"], got["last_date"]), ("2026-04-07", "2026-04-19"))
        self.assertEqual(got["closing"], {"date": "2026-04-19", "amount": 118.0})
        self.assertEqual(round(sum(x["amount"] for x in got["lines"]), 2), 18.0)
        self.assertEqual(got["date_order"], {"order": "MDY", "by": "file",
                                             "rows": {"day_first": 0, "month_first": 1, "either": 1}})

    def test_a_later_row_that_shows_day_first_dates_the_whole_statement(self) -> None:
        got = read(FIRST + "19/07/2026,Fictional fee,-7.00,118.00\n")
        self.assertEqual([x["date"] for x in got["lines"]], ["2026-07-04", "2026-07-19"])
        self.assertEqual(got["closing"], {"date": "2026-07-19", "amount": 118.0})
        self.assertEqual((got["date_order"]["order"], got["date_order"]["by"]), ("DMY", "file"))

    def test_with_no_evidence_the_reader_says_it_could_not_tell(self) -> None:
        got = read(FIRST)
        self.assertEqual(got["lines"][0]["date"], "2026-07-04")           # day first, as before
        self.assertEqual(got["date_order"], {"order": "DMY", "by": "assumed",
                                             "rows": {"day_first": 0, "month_first": 0, "either": 1}})

    def test_with_no_evidence_a_workspace_in_the_united_states_is_read_month_first_and_told_so(self) -> None:
        got = read(FIRST, "US")
        self.assertEqual(got["lines"][0]["date"], "2026-04-07")
        self.assertEqual((got["date_order"]["order"], got["date_order"]["by"]), ("MDY", "country"))
        # the country never overrides the file
        got = read(FIRST + "19/07/2026,Fictional fee,-7.00,118.00\n", "US")
        self.assertEqual([x["date"] for x in got["lines"]], ["2026-07-04", "2026-07-19"])
        self.assertEqual(got["date_order"]["by"], "file")

    def test_a_date_that_reads_one_way_only_is_read_that_way_whatever_the_order(self) -> None:
        # two month-first rows and one day-first row: a file that contradicts itself
        got = read(FIRST + "04/19/2026,Fictional fee,-7.00,118.00\n04/21/2026,Fictional fee,-1.00,117.00\n"
                   "25/04/2026,Fictional fee,-2.00,115.00\n")
        self.assertEqual([x["date"] for x in got["lines"]], ["2026-04-07", "2026-04-19", "2026-04-21", "2026-04-25"])
        self.assertEqual(got["date_order"]["rows"], {"day_first": 1, "month_first": 2, "either": 1})

    def test_dates_that_need_no_order_have_none(self) -> None:
        for rows in ("2026-07-04,Fictional deposit,25.00,125.00\n", "4 Jul 2026,Fictional deposit,25.00,125.00\n",
                     "2026/07/04,Fictional deposit,25.00,125.00\n"):
            got = read(rows, "US")
            self.assertEqual(got["lines"][0]["date"], "2026-07-04")
            self.assertIsNone(got["date_order"])
        self.assertIsNone(date_order(["05/05/2026"]))                     # the same number twice reads one way
        self.assertEqual(date_order(["1.2.26", "13.2.26"])["order"], "DMY")
        self.assertEqual(date_order(["1-2-26", "2-13-26"])["order"], "MDY")

    def test_a_date_that_is_no_day_of_the_calendar_shows_no_order(self) -> None:
        # Reported on issue #47: 31/04/2026 has a 31 and a 4 in it and is a day in neither order. Counted on its
        # numbers it was a vote for day first, which tied with 04/19 and undid the order the file had settled:
        # the first row went back to the 4th of July with the row under it still in April.
        month_first = FIRST + "04/19/2026,Fictional fee,-7.00,118.00\n"
        for country in (None, "US", "GB"):
            got = read(month_first + "31/04/2026,Fictional typo,-1.00,117.00\n", country)
            self.assertEqual([x["date"] for x in got["lines"]], ["2026-04-07", "2026-04-19"], country)
            self.assertEqual(got["date_order"], {"order": "MDY", "by": "file",
                                                 "rows": {"day_first": 0, "month_first": 1, "either": 1}}, country)
        # the same the other way round: the 30th of February is no vote for month first
        got = read(FIRST + "19/07/2026,Fictional fee,-7.00,118.00\n02/30/2026,Fictional typo,-1.00,117.00\n", "US")
        self.assertEqual([x["date"] for x in got["lines"]], ["2026-07-04", "2026-07-19"])
        self.assertEqual((got["date_order"]["order"], got["date_order"]["by"]), ("DMY", "file"))
        # 29 February shows the order in a leap year and nothing in any other
        self.assertEqual(date_order(["04/07/2024", "29/02/2024"])["by"], "file")
        self.assertEqual(date_order(["04/07/2026", "29/02/2026"]),
                         {"order": "DMY", "by": "assumed", "rows": {"day_first": 0, "month_first": 0, "either": 1}})
        self.assertEqual(date_order(["04/07/26", "02/29/26"], "US")["by"], "country")
        self.assertIsNone(date_order(["31/04/2026", "13/13/2026"]))        # nothing in the file is a date

    def test_a_dataset_is_guessed_by_the_same_rule(self) -> None:
        from desk_engine.data.importer import guess_date_order
        self.assertEqual(guess_date_order([["04/07/2026"], ["04/19/2026"], ["31/04/2026"]]), "MDY")
        self.assertEqual(guess_date_order([["04/07/2026"], ["19/07/2026"], ["02/30/2026"]]), "DMY")
        self.assertEqual(guess_date_order([["04/07/2026"], ["31/04/2026"]]), "DMY")     # no evidence: day first


class OnTheCloseScreen(unittest.TestCase):
    def setUp(self) -> None:
        self.h = Harness()
        self.ws = self.h.setup_workspace()
        self.h.api("POST", f"/api/w/{self.ws}/cost-centres/ledger/upload", files={"file": ("GL.xlsx", ledger_xlsx())})

    def tearDown(self) -> None:
        self.h.close()

    def add(self, rows: str) -> dict:
        run = self.h.api("POST", f"/api/w/{self.ws}/close", json={"month": "2026-09"})
        return self.h.api("POST", f"/api/w/{self.ws}/close/{run['id']}/statement",
                          files={"file": ("sep.csv", (HEAD + rows).encode())})["statement"]

    def test_the_statement_carries_how_its_dates_were_read(self) -> None:
        self.h.engine.db.execute("UPDATE workspaces SET country = 'US' WHERE id = ?", (self.ws,))
        stmt = self.add("09/07/2026,Fictional deposit,25.00,125.00\n")
        self.assertEqual((stmt["first_date"], stmt["date_order"]["order"], stmt["date_order"]["by"]),
                         ("2026-09-07", "MDY", "country"))
        self.h.engine.db.execute("UPDATE workspaces SET country = 'GB' WHERE id = ?", (self.ws,))
        stmt = self.add("09/07/2026,Fictional deposit,25.00,125.00\n09/22/2026,Fictional fee,-7.00,118.00\n")
        self.assertEqual((stmt["first_date"], stmt["last_date"], stmt["date_order"]["by"]),
                         ("2026-09-07", "2026-09-22", "file"))


if __name__ == "__main__":
    unittest.main()
