"""Bank statements for the close: read a statement file and match it to the ledger's bank lines.

Matching is by amount (to the cent) and date (within five days, nearest first). What is left is the reconciliation:

* in the ledger, not yet on the statement: cheques and transfers not cleared, deposits in transit;
* on the statement, not in the ledger: bank charges, interest, receipts nobody recorded.

With the statement's closing balance:  statement + ledger-only items = ledger balance + statement-only items.
Whatever does not agree is shown as the unexplained difference.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ..costcentres.rules import norm
from ..errors import Invalid
from .compute import r2

DATE_WORDS = ["date", "value date", "posting date", "transaction date", "booking date", "تاريخ", "التاريخ",
              "تاريخ القيد", "تاريخ العملية", "fecha", "fecha valor", "date operation", "date valeur", "date de valeur"]
DESC_WORDS = ["description", "details", "narrative", "narration", "memo", "reference", "particulars", "transaction",
              "البيان", "الوصف", "التفاصيل", "المرجع", "concepto", "descripcion", "detalle", "libelle", "libelle operation"]
# One column for both sides, which is how a statement writes the amount when the sign is carried in the figure
# ("1,234.00-", "1,234.00 CR") rather than in the column. Only the joined headings belong here: a column headed
# plainly "Debit" is one side of a pair and is read below, and a reader that took that for the amount would
# halve every statement in the world.
AMOUNT_WORDS = ["amount", "net amount", "المبلغ", "القيمة", "importe", "montant",
                "credit/debit", "debit/credit", "credit / debit", "debit / credit",
                "مدين/دائن", "دائن/مدين", "مدين / دائن", "دائن / مدين",
                "debe/haber", "haber/debe", "debit/credit euros"]
OUT_WORDS = ["debit", "debits", "withdrawal", "withdrawals", "money out", "paid out", "payments", "مدين", "سحب",
             "مسحوبات", "cargo", "cargos", "retiros", "debit euros"]
IN_WORDS = ["credit", "credits", "deposit", "deposits", "money in", "paid in", "receipts", "دائن", "ايداع", "ايداعات",
            "abono", "abonos", "ingresos", "credit euros"]
BALANCE_WORDS = ["balance", "running balance", "running bal", "closing balance", "الرصيد", "saldo", "solde"]

FEE_WORDS = [norm(w) for w in ("fee", "fees", "charge", "charges", "commission", "service charge", "bank charge",
                               "رسوم", "عمولة", "عمولات", "comision", "comisiones", "frais", "commission")]
INTEREST_WORDS = [norm(w) for w in ("interest", "فوائد", "فائدة", "intereses", "interets")]
BANK_CHARGE_ACCOUNT = [norm(w) for w in ("bank charge", "bank charges", "bank fee", "bank fees", "رسوم بنكية",
                                         "عمولات بنكية", "مصاريف بنكية", "comisiones bancarias", "gastos bancarios",
                                         "frais bancaires")]
INTEREST_INCOME_ACCOUNT = [norm(w) for w in ("interest income", "interest received", "ايرادات فوائد", "ايراد فوائد",
                                             "ingresos por intereses", "produits financiers", "interets recus")]
MATCH_DAYS = 5
#: Where a statement is written month first. Used only when no date in the file shows the order.
MONTH_FIRST_COUNTRIES = {"US"}


def date_order(cells: list[Any], country: str | None = None) -> dict[str, Any] | None:
    """The one order a statement's numeric dates are read in, and what it rests on.

    ``by`` is "file" when a date in the file shows the order (19/07 or 07/19), "country" when none does and the
    workspace is in a country that writes the month first, and "assumed" when none does and the day is taken first
    as before. ``either`` counts the dates that read both ways: when ``by`` is not "file" those are the dates the
    reader could not tell, and the caller is told rather than left with one reading picked in silence. None when
    the file has no date of this kind (2026-07-04, 4 Jul 2026 and a spreadsheet's own dates need no order).

    A date shows the order when it is a day of the calendar read one way and none read the other. 31/04/2026 is a
    day in neither (April has thirty), so it shows nothing: counted on its two numbers it was a vote for day
    first, and one mistyped row in a month-first statement undid the order the other rows had settled.
    """
    from ..data.importer import date_readings

    day_first = month_first = either = 0
    for cell in cells:
        day, month = date_readings(cell) or (None, None)
        if day and not month:
            day_first += 1
        elif month and not day:
            month_first += 1
        elif day and month and day != month:
            either += 1
    if not (day_first or month_first or either):
        return None
    rows = {"day_first": day_first, "month_first": month_first, "either": either}
    if day_first != month_first:
        # Both kinds in one file is a file that contradicts itself: the dates that read one way only are read
        # that way, and the rest follow the larger number.
        return {"order": "MDY" if month_first > day_first else "DMY", "by": "file", "rows": rows}
    if (country or "").upper() in MONTH_FIRST_COUNTRIES:
        return {"order": "MDY", "by": "country", "rows": rows}
    return {"order": "DMY", "by": "assumed", "rows": rows}


def _col(header: list[str], words: list[str]) -> int | None:
    names = [norm(h) for h in header]
    for i, n in enumerate(names):          # exact header first
        if n in words:
            return i
    for i, n in enumerate(names):
        if n and any(n.startswith(w) or f" {w}" in f" {n}" for w in words):
            return i
    return None


def read_statement(data: bytes, filename: str, country: str | None = None) -> dict[str, Any]:
    """Statement lines (date, description, amount with money in positive) and the closing balance if the file has a
    balance column. Raises Invalid naming what is missing.

    Dates written as numbers (04/07/2026) are read in one order for the whole statement, settled by ``date_order``
    from the date column; ``country`` is the workspace's, and decides only when the file shows nothing."""
    from ..data.importer import parse_date, parse_number, read_workbook

    words = {"date": [norm(w) for w in DATE_WORDS], "desc": [norm(w) for w in DESC_WORDS],
             "amount": [norm(w) for w in AMOUNT_WORDS], "out": [norm(w) for w in OUT_WORDS],
             "in": [norm(w) for w in IN_WORDS], "balance": [norm(w) for w in BALANCE_WORDS]}
    for table in read_workbook(data, filename):
        for hi, row in enumerate(table.raw[:30]):
            header = [str(v or "").strip() for v in row]
            c_date = _col(header, words["date"])
            if c_date is None:
                continue
            c_amt, c_out, c_in = _col(header, words["amount"]), _col(header, words["out"]), _col(header, words["in"])
            if c_amt is None and (c_out is None or c_in is None):
                continue
            c_desc, c_bal = _col(header, words["desc"]), _col(header, words["balance"])
            lines: list[dict[str, Any]] = []
            # One order for the statement, not one per row. Read row by row, 04/07/2026 was the 4th of July and
            # the 04/19/2026 under it the 19th of April: two calendars in one file, and every line dated on or
            # before the 12th of a month-first statement landed in the wrong month.
            order = date_order([r[c_date] for r in table.raw[hi + 1:] if len(r) > c_date], country)
            for n, raw in enumerate(table.raw[hi + 1:], start=hi + 2):
                raw = list(raw) + [None] * len(header)
                d = None
                if raw[c_date] not in (None, ""):
                    # A date that cannot be read in the statement's order (19/07 in a month-first file) has only
                    # one reading, and gets it.
                    d = (parse_date(raw[c_date], order["order"]) if order else None) or parse_date(raw[c_date])
                if isinstance(d, date) and d.year < 1800:
                    # 1447-05-03 is a Hijri date, which the general reader is happy to read as the year 1447. A
                    # month is reconciled and closed in this calendar, so the line is left out rather than dated
                    # eight hundred years ago.
                    d = None
                if not isinstance(d, date):
                    continue
                if c_amt is not None:
                    amount = parse_number(raw[c_amt])
                else:
                    out_v, in_v = parse_number(raw[c_out]) or 0.0, parse_number(raw[c_in]) or 0.0
                    amount = (in_v or 0.0) - abs(out_v or 0.0) if (out_v or in_v) else None
                if amount is None or abs(amount) < 0.005:
                    continue
                bal = parse_number(raw[c_bal]) if c_bal is not None else None
                lines.append({"id": f"s{n}", "row": n, "date": d.isoformat(), "amount": r2(amount),
                              "description": str(raw[c_desc]).strip()[:200] if c_desc is not None and raw[c_desc] not in (None, "") else "",
                              "balance": r2(bal) if bal is not None else None})
            if not lines:
                continue
            closing = None
            if c_bal is not None and any(x["balance"] is not None for x in lines):
                ascending = lines[0]["date"] <= lines[-1]["date"]
                ordered = lines if ascending else list(reversed(lines))
                last = [x for x in ordered if x["balance"] is not None][-1]
                closing = {"date": last["date"], "amount": last["balance"]}
            return {"sheet": table.name, "header_row": hi + 1, "lines": lines, "closing": closing,
                    "first_date": min(x["date"] for x in lines), "last_date": max(x["date"] for x in lines),
                    "date_order": order}
    raise Invalid("No bank statement table was found: the file needs a date column and either an amount column or "
                  "money-in and money-out columns, under a header row.", code="not_a_statement")


def _days(a: str, b: str) -> int:
    return abs((date.fromisoformat(a) - date.fromisoformat(b)).days)


def _match(stmt: list[dict[str, Any]], book: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """Pairs under the rule (same amount to the cent, dates at most MATCH_DAYS apart), as many as the rule allows.

    Each statement line, in date order, tries its candidates nearest date first; when the one it wants is taken, the
    line holding it looks for another (an augmenting path). Taking the nearest line greedily could leave a later
    statement line with nothing although a full pairing existed, and report two false exceptions."""
    cands = {s["id"]: sorted((b for b in book if abs(b["amount"] - s["amount"]) < 0.005
                              and _days(b["date"], s["date"]) <= MATCH_DAYS),
                             key=lambda b: (_days(b["date"], s["date"]), b["date"])) for s in stmt}
    owner: dict[str, dict[str, Any]] = {}          # ledger id -> statement line

    def place(start: dict[str, Any]) -> None:
        # depth-first search for an augmenting path, without recursion (many equal amounts make long chains)
        seen: set[str] = set()
        stack = [(start, iter(cands[start["id"]]))]
        via: list[dict[str, Any]] = []             # the ledger line taken at each level of the stack
        while stack:
            s, options = stack[-1]
            for b in options:
                if b["id"] in seen:
                    continue
                seen.add(b["id"])
                if b["id"] not in owner:
                    owner[b["id"]] = s
                    for (level, _), taken in zip(stack[:-1], via, strict=True):
                        owner[taken["id"]] = level
                    return
                via.append(b)
                stack.append((owner[b["id"]], iter(cands[owner[b["id"]]["id"]])))
                break
            else:
                stack.pop()
                if via:
                    via.pop()

    for s in stmt:
        place(s)
    by_id = {b["id"]: b for b in book}
    pairs = [(s, by_id[bid]) for bid, s in owner.items()]
    return sorted(pairs, key=lambda p: (p[0]["date"], p[0]["id"]))


def reconcile(statement: dict[str, Any], ledger_lines: list[dict[str, Any]], *, month: str, month_end: str,
              account: dict[str, Any], book_balance: float, closing_balance: float | None) -> dict[str, Any]:
    """Match the month's statement lines to the month's ledger lines on the bank account and reconcile."""
    stmt = [x for x in statement["lines"] if x["date"][:7] == month]
    book = [{"id": f"l{ln['row']}", "date": ln["date"], "amount": r2(ln["debit"] - ln["credit"]), "entry": ln["entry"],
             "description": ln.get("description") or "", "party": ln.get("party")}
            for ln in ledger_lines if ln["date"][:7] == month and abs(ln["debit"] - ln["credit"]) > 0.005]
    free = {b["id"]: b for b in book}
    matched = []
    for s, best in _match(sorted(stmt, key=lambda x: x["date"]), book):
        del free[best["id"]]
        matched.append({"statement": s, "ledger": best})
    matched_ids = {m["statement"]["id"] for m in matched}
    stmt_only = [s for s in stmt if s["id"] not in matched_ids]
    ledger_only = sorted(free.values(), key=lambda b: b["date"])
    for b in ledger_only:
        b["age_days"] = _days(b["date"], month_end)
    closing = closing_balance
    if closing is None and statement.get("closing") and statement["closing"]["date"][:7] == month:
        closing = statement["closing"]["amount"]
    out: dict[str, Any] = {
        "account": account, "statement_lines": len(stmt), "ledger_lines": len(book), "matched": len(matched),
        "matched_pairs": matched[:500], "statement_only": stmt_only, "ledger_only": ledger_only,
        "statement_in": r2(sum(s["amount"] for s in stmt if s["amount"] > 0)),
        "statement_out": r2(-sum(s["amount"] for s in stmt if s["amount"] < 0)),
        "book_balance": r2(book_balance), "closing_balance": r2(closing) if closing is not None else None,
        "ledger_only_total": r2(sum(b["amount"] for b in ledger_only)),
        "statement_only_total": r2(sum(s["amount"] for s in stmt_only)),
    }
    if closing is not None:
        adjusted_bank = closing + out["ledger_only_total"]
        adjusted_book = book_balance + out["statement_only_total"]
        out["adjusted_bank"] = r2(adjusted_bank)
        out["adjusted_book"] = r2(adjusted_book)
        out["difference"] = r2(adjusted_bank - adjusted_book)
    else:
        out["difference"] = None
    return out


def statement_proposals(rec: dict[str, Any], accts: Any, month_end: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Entries for bank charges and interest that are on the statement only, and review items for the rest."""
    account = rec["account"]
    bank_line = {"account_code": account["code"], "account": account["name"], "account_class": "Bank"}
    fee_acc = accts.find(BANK_CHARGE_ACCOUNT, classes={"Expense", "Other expense"})
    int_acc = accts.find(INTEREST_INCOME_ACCOUNT, classes={"Income", "Other income"})
    entries, review = [], []
    for s in rec["statement_only"]:
        text = f" {norm(s['description'])} "
        amt = abs(s["amount"])
        evidence = [{"date": s["date"], "entry": f"statement row {s['row']}", "description": s["description"],
                     "debit": 0.0, "credit": 0.0, "amount": s["amount"]}]
        if s["amount"] < 0 and any(w in text for w in FEE_WORDS):
            acc = fee_acc or {"code": None, "name": "Bank charges", "class": "Expense"}
            entries.append({"key": f"bank_fee:{s['date']}:{s['amount']}:{norm(s['description'])[:40]}",
                            "kind": "bank_fee", "amount": r2(amt), "date": s["date"], "description": s["description"],
                            "title": f"Bank charge {s['date']}: {s['description'] or 'no description'}",
                            "reason": f"On the bank statement ({s['date']}, {s['amount']:,.2f}) and not in the ledger.",
                            "method": "The statement line, charged to bank charges.",
                            "lines": [{"account_code": acc["code"], "account": acc["name"], "account_class": acc["class"],
                                       "debit": r2(amt), "credit": 0.0}, {**bank_line, "debit": 0.0, "credit": r2(amt)}],
                            "warning": None if fee_acc else "“Bank charges” is not in this ledger's chart of accounts; "
                                                            "choose the account you use before importing the journal.",
                            "evidence": evidence})
        elif s["amount"] > 0 and any(w in text for w in INTEREST_WORDS):
            acc = int_acc or {"code": None, "name": "Interest income", "class": "Other income"}
            entries.append({"key": f"bank_interest:{s['date']}:{s['amount']}:{norm(s['description'])[:40]}",
                            "kind": "bank_interest", "amount": r2(amt), "date": s["date"], "description": s["description"],
                            "title": f"Interest received {s['date']}: {s['description'] or 'no description'}",
                            "reason": f"On the bank statement ({s['date']}, {s['amount']:,.2f}) and not in the ledger.",
                            "method": "The statement line, credited to interest income.",
                            "lines": [{**bank_line, "debit": r2(amt), "credit": 0.0},
                                      {"account_code": acc["code"], "account": acc["name"], "account_class": acc["class"],
                                       "debit": 0.0, "credit": r2(amt)}],
                            "warning": None if int_acc else "“Interest income” is not in this ledger's chart of "
                                                            "accounts; choose the account you use before importing.",
                            "evidence": evidence})
        else:
            review.append({"key": f"bank_unknown:{s['date']}:{s['amount']}:{norm(s['description'])[:40]}",
                           "kind": "bank_unknown", "amount": s["amount"], "date": s["date"], "description": s["description"],
                           "title": f"On the statement, not in the ledger: {s['date']} {s['description'] or ''} "
                                    f"{s['amount']:,.2f}".replace("  ", " "),
                           "reason": ("Money in that nobody recorded: find the invoice it pays, or record it."
                                      if s["amount"] > 0 else
                                      "Money out that nobody recorded: find the bill or the transfer, or record it."),
                           "evidence": evidence})
    return entries, review
