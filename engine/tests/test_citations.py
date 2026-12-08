import unittest

from desk_engine.agent.citations import check, dates, passages

SEARCH = "\n\n".join([
    "[1] msa.pdf, page 2\nPayment terms: invoices are payable within 45 days of receipt.",
    "[2] msa.pdf, page 1\nMaster services agreement between Harbour Logistics and Northwind Freight.",
    "[3] msa.pdf, page 4\nThe leverage covenant is 3.5x net debt to EBITDA, tested on 31 March 2026.",
    "[4] policy.docx\nHotels may cost at most 180 per night.",
    "[5] policy.docx\nExpenses above 1,000 need approval.",
    "[6] msa.pdf, page 3\nThe agreement runs for 36 months.",
])


class TestCitations(unittest.TestCase):
    def setUp(self) -> None:
        self.passages = passages([SEARCH])

    def test_search_results_split_into_numbered_passages(self) -> None:
        self.assertEqual(sorted(self.passages), [1, 2, 3, 4, 5, 6])
        self.assertIn("3.5x", self.passages[3][0])

    def test_a_right_citation_passes(self) -> None:
        self.assertEqual(check("The leverage covenant is 3.5x [3]. Invoices are due in 45 days [1].", self.passages), [])

    def test_a_figure_cited_to_the_wrong_passage_names_the_passage_that_holds_it(self) -> None:
        self.assertEqual(check("The leverage covenant is 3.5x [1].", self.passages),
                         [{"problem": "not_in_passage", "figure": "3.5x", "cited": [1], "found_in": 3}])

    def test_a_figure_in_no_passage_is_flagged_without_a_source(self) -> None:
        issues = check("The covenant is 4.25x [3].", self.passages)
        self.assertEqual([(i["figure"], i["found_in"]) for i in issues], [("4.25x", None)])

    def test_a_citation_past_the_last_passage_is_flagged_once(self) -> None:
        self.assertEqual(check("Hotels cost 180 a night [9]. Meals are extra [9].", self.passages),
                         [{"problem": "no_such_passage", "citation": 9}])

    def test_an_answer_without_citations_is_unaffected(self) -> None:
        self.assertEqual(check("The covenant is 4.25x and runs for 99 months.", self.passages), [])

    def test_a_sentence_citing_several_passages_holds_if_any_has_the_figure(self) -> None:
        self.assertEqual(check("Hotels cost 180 a night [1, 4].", self.passages), [])
        self.assertEqual(check("Hotels cost 180 a night. [1][4]", self.passages), [])

    def test_dates_are_held_to_the_passage_in_any_common_format(self) -> None:
        self.assertEqual(check("It is tested on 2026-03-31 [3].", self.passages), [])
        self.assertEqual(check("It is tested on March 31, 2026 [3].", self.passages), [])
        issues = check("It is tested on 30 June 2026 [3].", self.passages)
        self.assertEqual([i["figure"] for i in issues], ["30 June 2026"])
        self.assertEqual(dates("03/04/2026")[0][1], frozenset({"2026-04-03", "2026-03-04"}))

    def test_exempt_figures_need_not_be_in_the_passage(self) -> None:
        answer = "Hotels cost 180 a night [4], so 900 for five nights."
        self.assertEqual(check(answer, self.passages, exempt={"900"}), [])

    def test_with_no_search_every_citation_is_missing(self) -> None:
        self.assertEqual(check("Hotels cost 180 a night [1].", {}), [{"problem": "no_such_passage", "citation": 1}])


if __name__ == "__main__":
    unittest.main()
