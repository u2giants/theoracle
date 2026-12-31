"""Refuse an email, Teams or ClickUp file that is one person's private paper (#2047).

The email's text cannot tell: "attached are your estimates" reads like a
business forecast and carried a personal tax paper. So the file's own content is
checked after it is opened and before any passage is stored. A number shaped
like a social security number refuses the file without asking a model. Anything
else is one choice by the cheap Decisions seat, and an unsure answer refuses.
Business reports pass (owner ruling Q111). A file that shows a password or other
login details is refused the same way. Every sheet of a workbook and every stretch of a
long document is judged by itself, and the file passes only when all of them do: a sheet
with everybody's pay once stood unseen behind a dozen business sheets. Text nobody can
read says nothing about the file, so it is ``UNREADABLE``: never refused, and never passed
either.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any

from brain.read.chunk import SAME_ROW_NOTE

HEAD_CHARS = 3000
TAIL_CHARS = 1000  # a filled-in form often keeps the answers at its end
WINDOW_CHARS = 400
MAX_WINDOWS = 8
MIDDLE_WINDOWS = 4  # rows between the start and the end of a long sheet
PART_CHARS = HEAD_CHARS + TAIL_CHARS  # a stretch of a document, seen as a whole
MAX_PARTS = 250  # about $0.05; a file with more does not pass by itself
BUSINESS = "business"
NOTHING_PERSONAL = "nothing_personal"
KEEP = (BUSINESS, NOTHING_PERSONAL)
IDENTITY = "person_identity"
PAY = "person_pay"
LOGIN = "login_details"
TOO_LONG = "too_long"
CHECKED_ORIGINS = ("email", "teams_chat", "clickup")
PASSED = "passed"
PRIVATE = "private"
UNREADABLE = "unreadable"
KEPT = (PASSED, UNREADABLE)  # every other answer closes the file
VERSION = "7"  # stored with each verdict; raise it when the question changes
BY_HAND = "hand"  # someone looked at the file; no later check replaces it
MIN_LETTERS = 12  # fewer say nothing about the file
MIN_LETTER_SHARE = 0.55  # broken scans are mostly signs
MIN_BROKEN_SIGNS = 8  # a shorter line can be a price or a code

# A carton label read as text, such as "W0000001:00000000001": it looks like a login.
BARCODE = re.compile(r"\s*[A-Z]\d{7}:\d{11,12}\s*")
SSN = re.compile(
    # Not a phone or fax typed one digit short, as in "P - 646-55-0100".
    r"(?<!\bP - )(?<!\bF - )(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"
    r"|(?<![\w*-])(?:X{3}-X{2}|\*{3}-\*{2})-\d{4}(?![\d-])"
    r"|(?:\bssn\b|social\s+security\s+(?:number|no\b|#))[^\n\d]{0,40}"
    r"\d{3}[- ]?\d{2}[- ]?\d{4}(?!\d)",
    re.IGNORECASE,
)
# A line of the monthly expense form that states what its sender is paid (Q126). The
# rest of the form is ordinary expenses, so the model takes it for a business paper.
PAY_LINE = re.compile(
    r"^\|\s*Salary-(?:Licensed|Generic|Books)\s*\|(?:[^|\n]*\|)*?\s*\d[\d.,]*\s*\|",
    re.IGNORECASE | re.MULTILINE,
)
# A system export writes one person's pay as a field, such as "commissionPerc": 1.5.
PAY_FIELD = re.compile(
    r"""["'<]\w*(?:commission|salary|bonus|gross_?pay|net_?pay|pay_?rate|hourly_?rate)\w*"""
    r"""(?:>|["']\s*:)\s*["']?[$¥€]?\s*(?=[\d.,]*[1-9])[.\d]""",
    re.IGNORECASE,
)
# A company's rate is business, so a sign of a staff member must stand in the same record.
_STAFF_FIELD = re.compile(r"""["'<]\w*(?:sales_?(?:person|rep|man)|employee|staff)""", re.IGNORECASE)
RECORD_CHARS = 600
# Words beside which a business paper may still state one person's pay (Q126).
PAY_CUE = re.compile(
    r"\b(?:salary|salaries|payroll|bonus(?:es)?|wages?|commissions?|comm|hourly rate|gross pay|"
    r"\w+(?:commission|salary|bonus)\w*|"
    r"(?:commission|salary|bonus)(?:_|perc|pct|amt|amount|rate|paid|total)\w*|"
    r"net pay|raise|base rate|wire to|services (?:from|for) (?:the )?(?:week|month|date))\b|"
    r"^SHEET NAME: |工资|奖金|薪|佣金|提成",
    re.IGNORECASE | re.MULTILINE,
)
# A pay table can hold only names, dates and amounts; then the sheet's name says what it is.
_PAY_SHEET = re.compile(
    r"employee|staff|payroll|salar|wage|commission|bonus|timesheet", re.IGNORECASE
)
_AMOUNT = re.compile(r"\d[.,]\d|[$¥€]\s?\d|\d{3}")
_MONEY = re.compile(
    r"[-($¥€ ]*\d[\d,]{2,}(?:\.\d+)?\)?|[-($¥€ ]*\d+\.\d+\)?|[-(]*[$¥€] *\d+\)?"
)
# The cells of a table: any figure, with or without a unit, and any words without a digit.
_FIGURE = re.compile(
    r"[^A-Za-z]*\d[^A-Za-z]*(?:/? ?(?:hr|hour|h|day|week|month|usd|each|ea)\.?)?", re.IGNORECASE
)
# A row may hold a line break; the note of a repeated row is a line of its own.
_ROW_START = re.compile(rf"\n(?=\||{re.escape(SAME_ROW_NOTE)})")
_WORDS = re.compile(r"(?=.*[^\W\d_])\D{2,60}", re.DOTALL)
PAY_WINDOW = 300
PAY_BLOCK = 3500
MAX_PAY_BLOCKS = 40  # a raw export can repeat such a word thousands of times
PRIVATE_CUE = re.compile(
    r"social security|\bssn\b|net pay|gross pay|gross wages|pay ?stub|payroll|salary|"
    r"direct deposit|form 1040|\bw-?2\b|schedule k-1|taxpayer|spouse|dependent|"
    r"date of birth|\bdob\b|passport|driver'?s licen[sc]e|patient|diagnosis|physician|"
    r"medical|401 ?\(?k|retirement|beneficiary|participant|rollover|routing n|mortgage|"
    r"borrower|password|passcode|\bpwd\b|passwd|user ?name|log ?in\b|api key|"
    r"contraseña|工资|身份证|护照|密码",
    re.IGNORECASE,
)
# Beside these a number is a person's or a bank's own, in an email as in a paper.
PRIVATE_NUMBER = re.compile(
    rf"{PRIVATE_CUE.pattern}|\btax(?:payer)? ?(?:id|identification|payer)|\b(?:itin|ein)\b|\btin ?(?:number|no\b|#|:|$)|"
    r"\b(?:national |personal )?(?:id|identity|identification) (?:card|number|no\b)|"
    r"\bbank (?:account|acct|a/c|details)|\b(?:account|acct|a/c) ?(?:number|no\b|n[o°]\.|#|:)|"
    r"\brouting\b|\b(?:iban|swift)\b|税号|账号|账户|银行",
    re.IGNORECASE | re.MULTILINE,
)

QUESTION = (
    "This is text from a file attached to a company email or chat. Oracle may keep papers about "
    "the company's business and must never keep one person's private papers. Say which "
    "kind of paper this is. Judge the paper itself, not a single word in it. If it holds "
    "private details of a named person of one of these kinds, choose that kind even when "
    "the company made the paper."
)
PAY_QUESTION = (
    "Does this text show what one particular person is paid? The person is named, or is "
    "the one the paper is about. Judge only money for a person's own work: salary, wage, "
    "bonus, sales commission or pay for hours."
)
PAY_CRITERIA = {
    PAY: (
        "Yes: an amount of salary, wage, bonus, commission or hourly pay stands next to a "
        "person or belongs to one: a bank transfer to a person marked salary, a line with a "
        "person's name and a payroll cost, a salesperson's own commission report, a bill or "
        "payment marked as one person's commission (also as COMM), a salary line on one "
        "person's expense form or invoice, a bank wire to a private person or to a studio "
        "named with that person, a line or bill for one person's services for a week, a month "
        "or a number of hours, a sheet about employees with their names and an amount for "
        "each pay period, a table of people's names with regular dates or periods and an "
        "amount for each, whatever the table is called."
    ),
    BUSINESS: (
        "No: totals for a company or department, names of ledger accounts, a factory audit "
        "about wage rules or average wages, a handbook, policy or contract that explains how "
        "pay works, a commission or fee for a company, broker or bank, a wire or bill for "
        "goods, freight, royalties or guarantees, a wire to a company, factory, licensor or "
        "brand, or between the company's own accounts, even when a contact's name follows, "
        "sales, orders, items or quotes listed by salesperson, buyer or customer, a list of "
        "contacts, a payroll provider's invoice, or the word stands there without anybody's amount."
    ),
}
# For a few rows out of a long sheet. A yes holds the file until a person has looked at it.
NAMES_CRITERIA = {
    **PAY_CRITERIA,
    PAY: (
        f"{PAY_CRITERIA[PAY]} Also yes: what a freelancer or a one-person company charges, "
        "per hour, month, artwork or project, or amounts beside people's names, first names "
        "too, when you cannot tell what the amounts are for."
    ),
}
CRITERIA: dict[str, str] = {
    BUSINESS: (
        "A paper about the company, its products, customers, suppliers or partners: a "
        "presentation or selection sheet of designs or products, even when every page "
        "repeats a salesperson's name, email and phone; an "
        "order, invoice, packing list, contract, forecast, sales, royalty or audit "
        "report, scorecard, price list, guide, policy, artwork, test report, a company's "
        "tax form or bank details, a payment or wire the company makes to a supplier, an "
        "item list, a business contact list, a job description, or a "
        "company budget with one total line for wages. Also a general guide to a "
        "benefit plan that shows no person's details."
    ),
    NOTHING_PERSONAL: (
        "Text that holds nobody's private details and is too short or too mixed to say "
        "more: words on a picture, product, sign or logo, a slogan, a label, codes, "
        "measurements, file names, a screen of an ordinary website or program."
    ),
    PAY: (
        "Pay of named people: a payroll register, payroll journal, pay stub, salary or "
        "bonus list, wage or hours sheet used to pay people, a commission or pay letter, a "
        "commission report of one salesperson, or one person's expense report that also "
        "lists that person's salary or bonus."
    ),
    # What one freelancer charges is private (owner ruling Q157).
    "person_work_bill": (
        "What one freelancer charges, by the hour, month, artwork or project: a contract with "
        "a contractor, designer or assistant that states the fee or rate, a price quote or list "
        "of one such person, "
        "a bill for one person's own work, or proof that it was paid: an invoice, receipt, "
        "bank wire, transfer or PayPal slip where the one who is paid is a private person, a "
        "freelancer, or a business that carries that person's name, for design work, sales "
        "work, services, hours or a month. Not a bill from or a payment to a factory, "
        "supplier, licensor, shipper, agency, shop, public office or other company, even when a person is named "
        "as its contact."
    ),
    "person_tax": (
        "A person's or a couple's own tax paper: a tax return, tax estimate, W-2, 1099, "
        "W-8BEN or K-1 made out to a person, even when it looks blank, or a letter about a "
        "person's taxes; also a person's mortgage, loan or property tax paper."
    ),
    "person_medical": (
        "A named person's health: a medical form, diagnosis, treatment, health claim, "
        "sick note, disability or leave paper, or a health insurance enrollment."
    ),
    "person_retirement": (
        "A named person's retirement or investment account: an election, distribution, "
        "rollover, loan, balance or beneficiary form, or a list of plan members with "
        "their amounts."
    ),
    "person_employment": (
        "A paper about one employee or job applicant: a performance improvement plan, "
        "warning, review of a named employee, complaint, discipline, termination, leave or "
        "time off record, job offer, employment terms or a resume."
    ),
    IDENTITY: (
        "A paper that proves who a person is, or lists such details: a passport, driver's "
        "license, visa, immigration or work permit form, birth certificate, social security card or background check."
    ),
    "person_bank": (
        "A person's own bank or card details: a direct deposit form, a personal check, or "
        "a personal bank or card statement."
    ),
    LOGIN: (
        "A paper, note or screen that shows an actual password, passcode, access key, "
        "secret code or token, beside or without its user name. Not a login page or guide "
        "that only has empty fields or says a password is needed, and not a bare order, "
        "item, tracking or drawing number."
    ),
    UNREADABLE: (
        "Broken text from a bad scan or font: mostly signs, single letters or letter "
        "salad, so no one could say what the paper is about."
    ),
    "unsure": (
        "The text shows some person's details, amounts or accounts, and it does not make "
        "clear whether it is that person's private paper. A name with only a work email, "
        "phone or fax beside it, as on the pages of a design or product presentation, is "
        "not such a detail."
    ),
}


class PrivatePaperError(RuntimeError):
    """The file is one person's private paper. The message is its kind."""


class PrivateCheckUnavailableError(RuntimeError):
    """The cheap model gave no answer, so nothing may be stored yet."""


def excerpt(texts: list[str]) -> str:
    """The start, the places that use a private paper's words, some of the middle, the end."""
    text = "\n".join(texts)
    places: list[int] = []
    for match in PRIVATE_CUE.finditer(text, HEAD_CHARS):
        if len(places) == MAX_WINDOWS:
            break
        if not places or match.start() >= places[-1] + WINDOW_CHARS:
            places.append(match.start() - WINDOW_CHARS // 2)
    step = (len(text) - PART_CHARS) // (MIDDLE_WINDOWS + 1)
    if step > WINDOW_CHARS:
        places += [HEAD_CHARS + step * n for n in range(1, MIDDLE_WINDOWS + 1)]
    parts, end = [text[:HEAD_CHARS]], HEAD_CHARS
    for place in sorted(places):
        if place + WINDOW_CHARS <= end:
            continue
        start = max(end, place)
        end = place + WINDOW_CHARS
        parts.append(text[start:end])
    parts.append(text[max(end, len(text) - TAIL_CHARS) :])
    return "\n[...]\n".join(parts)


def without_broken_signs(text: str) -> str:
    """The text without the invisible signs a broken PDF font leaves for letters."""
    return "".join(
        " " if unicodedata.category(c)[0] == "C" and c != "\n" else c for c in text
    )


def _broken(line: str) -> bool:
    signs = [c for c in line if not c.isspace() and c not in "|-_.*#~="]
    return len(signs) >= MIN_BROKEN_SIGNS and (
        sum(c.isalnum() for c in signs) < MIN_LETTER_SHARE * len(signs)
    )


def without_broken_lines(text: str) -> str:
    """The text without lines that a broken PDF font turned into signs. Table rows stay."""
    return "\n".join(
        line for line in text.split("\n") if line.lstrip().startswith("|") or not _broken(line)
    )


def _letters(texts: list[str]) -> int:
    return sum(c.isalnum() for t in texts for c in t)


def readable(texts: list[str]) -> bool:
    """Whether there is enough real text to judge the file by."""
    signs = [c for t in texts for c in t if not c.isspace() and c not in "|-_.*#"]
    letters = _letters(texts)
    return letters >= MIN_LETTERS and letters >= MIN_LETTER_SHARE * len(signs)


def pay_blocks(texts: list[str], name: str = "") -> list[str]:
    """The places that speak of pay and hold an amount, joined into a few blocks."""
    places: list[str] = []
    title = name.replace("_", " ")
    if texts and PAY_CUE.search(title):
        places.append(f"FILE NAME: {title}\n{texts[0][: PAY_WINDOW * 2]}")
    for text in texts:
        end = 0
        for match in PAY_CUE.finditer(text):
            if match.end() <= end:
                continue
            start = max(end, match.start() - PAY_WINDOW)
            end = min(len(text), match.end() + PAY_WINDOW)
            places.append(text[start:end])
    blocks: list[str] = []
    for place in dict.fromkeys(places):
        if not _AMOUNT.search(place):
            continue
        if blocks and len(blocks[-1]) + len(place) <= PAY_BLOCK:
            blocks[-1] += f"\n[...]\n{place}"
        else:
            blocks.append(place)
    return blocks[:MAX_PAY_BLOCKS]


def pay_in_a_record(text: str) -> bool:
    """Whether a system export states a staff member's pay as a field that is not zero."""
    return any(
        _STAFF_FIELD.search(text[max(0, m.start() - RECORD_CHARS) : m.end() + RECORD_CHARS])
        for m in PAY_FIELD.finditer(text)
    )


def verdict(texts: list[str], name: str = "") -> str:
    """``PASSED``, ``UNREADABLE``, or the kind of private paper."""
    if any(SSN.search(t) for t in texts):
        return IDENTITY
    if any(PAY_LINE.search(t) for t in texts):
        return PAY
    if pay_in_a_record("\n".join(texts)):
        return PAY
    if not any(re.search(r"\w", t) for t in texts):
        return UNREADABLE
    if all(BARCODE.fullmatch(t) for t in texts):
        return PASSED
    shown = excerpt(texts)
    choice = _ask(shown, CRITERIA)
    # Half a page of broken text hides what the readable half says. The second question
    # can close the file and never open it.
    whole = [without_broken_lines(t) for t in texts]
    if choice in (*KEEP, UNREADABLE) and whole != texts and readable(whole):
        again = _ask(excerpt(whole), CRITERIA)
        if again not in (*KEEP, UNREADABLE):
            return again
    clean = [without_broken_signs(t) for t in texts]
    if choice == UNREADABLE and readable(clean):
        # Enough text to ask once more. Scrambled private papers come out as nothing
        # personal here, so that answer still says nothing about the file (#2047).
        choice = _ask(
            excerpt(clean), {k: v for k, v in CRITERIA.items() if k != UNREADABLE}
        )
        if choice == NOTHING_PERSONAL:
            return UNREADABLE
    if choice not in KEEP:
        return choice
    # A business paper as a whole can still have a line with one person's pay.
    # A table of names, dates and amounts can be pay without any word that says so.
    # Sometimes only the file's name says whose payments they are.
    title = f"FILE NAME: {name.replace('_', ' ')}\n" if name else ""
    tables = [title + shown] if re.search(r"^\|", shown, re.MULTILINE) else []
    blocks = pay_blocks(texts, name) + tables
    if any(_ask(b, PAY_CRITERIA, PAY_QUESTION) == PAY for b in blocks):
        return PAY
    return PASSED if readable(clean if choice == BUSINESS else texts) else UNREADABLE


def _ask(text: str, criteria: dict[str, str], instructions: str = QUESTION) -> str:
    from brain.config import get_settings  # noqa: PLC0415
    from brain.decisions import post_decision  # noqa: PLC0415
    from brain.intake.passwords import PASSWORD_REMOVED  # noqa: PLC0415

    question: dict[str, Any] = {
        "type": "choice",
        "instructions": instructions,
        "criteria": criteria,
    }
    # A password already cut out is not one the file still shows.
    text = text.replace(PASSWORD_REMOVED, "[...]")
    answer = post_decision(
        f"FILE TEXT:\n{text}",
        {"paper": question},
        settings=get_settings(),
        error_cls=PrivateCheckUnavailableError,
        label="private paper check",
    )
    choice = str(((answer.get("answers") or {}).get("paper") or {}).get("choice") or "")
    if choice not in criteria:
        raise PrivateCheckUnavailableError(
            "the private paper check gave no usable answer"
        )
    return choice


def split_papers(passages: Iterable[tuple[str, dict[str, Any]]]) -> list[list[str]]:
    """The parts to judge: each file of a ZIP, each sheet, each stretch of a long text."""
    papers: dict[tuple[Any, str, int], list[str]] = {}
    stretch: dict[Any, tuple[int, int]] = {}  # its number and length so far, per file
    for text, locator in passages:
        sheet = str(locator.get("sheet") or "")
        if _PAY_SHEET.search(sheet):
            text = f"SHEET NAME: {sheet}\n{text}"
        member = locator.get("archive_member")
        title = str(member or "").replace("_", " ")
        if not sheet and "range" in locator:
            sheet = "table"  # a CSV file is one sheet without a name
        if title and (sheet or PAY_CUE.search(title)):
            text = f"FILE NAME: {title}\n{text}"  # it can say whose payments a table lists
        number, length = stretch.get(member, (0, 0))
        if not sheet and length + len(text) > PART_CHARS:
            number, length = number + 1, 0
        stretch[member] = number, length + len(text) + 1
        papers.setdefault((member, sheet, 0 if sheet else number), []).append(text)
    return list(papers.values())


def staff_rows(papers: list[list[str]], names: set[str]) -> int:
    """Rows of long sheets where a cell is a staff member's name beside an amount.

    The model sees only some places of a long sheet, so pay without a pay word can stand
    unseen between them. Sales sheets have such rows too: they are listed, not refused.
    """
    rows = 0
    for texts in papers:
        if sum(map(len, texts)) <= PART_CHARS:
            continue
        lines = {line for text in texts for line in text.split("\n") if line.startswith("|")}
        for line in lines:
            cells = [cell.strip() for cell in line.strip("| ").split("|")]
            rows += any(c.casefold() in names for c in cells) and any(
                _MONEY.fullmatch(c) for c in cells
            )
    return rows


def named_amounts(texts: list[str]) -> list[str]:
    """The rows of a long sheet that show every different name beside a figure.

    Whoever is named: a first name, a freelancer, a customer. Each table gives its headings
    and first rows, and then one row for every new name, wherever it stands in the sheet.
    """
    if sum(map(len, texts)) <= PART_CHARS:
        return []  # the model saw all of it
    rows: list[str] = []
    heads: list[str] = []
    seen: set[tuple[Any, ...]] = set()
    in_table, first, last = False, 0, None
    for line in (row for text in texts for row in _ROW_START.split(text)):
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        words = {(c.casefold(), n) for n, c in enumerate(cells) if _WORDS.fullmatch(c)}
        if not any(_FIGURE.fullmatch(c) for c in cells):
            if words:
                heads = [*([] if in_table else heads[-2:]), line]
                in_table = False
            continue
        in_table = True
        head = tuple(heads)
        if head not in seen:
            seen.add(head)
            first = 3
        new = {(head, *word) for word in words} - seen
        if first or new:
            first = max(0, first - 1)
            seen |= new
            rows += [] if head == last else heads
            last = head
            rows.append(line)
    return rows


def may_hide_pay(papers: list[list[str]], name: str = "") -> bool:
    """Whether the names and figures of any long sheet are, or could be, somebody's pay."""
    blocks: list[str] = []
    for texts in papers:
        block = ""
        for row in [*named_amounts(texts), ""]:
            if block and (not row or len(block) + len(row) > PAY_BLOCK):
                blocks.append(block)
                block = ""
            block += row and f"{row}\n"
    if len(blocks) > MAX_PARTS:
        return True  # nobody saw the rest
    title = f"FILE NAME: {name.replace('_', ' ')}\n"
    return any(_ask(title + b, NAMES_CRITERIA, PAY_QUESTION) == PAY for b in blocks)


def verdict_on(papers: list[list[str]], name: str = "") -> str:
    """One verdict for the file: a private part closes it, and it passes only as a whole."""
    if len(papers) > MAX_PARTS:
        return TOO_LONG
    found: set[str] = set()
    for texts in papers:
        checked = verdict(texts, name)
        if checked not in KEPT:
            return checked
        # A page or sheet with almost no words says nothing against the others.
        if checked == PASSED or _letters(texts) >= MIN_LETTERS:
            found.add(checked)
    return PASSED if found == {PASSED} else UNREADABLE


def check_new_text(source_id: str, papers: list[list[str]]) -> str:
    """The verdict on text just read; a file a person passed is not judged again."""
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT file_check, file_check_version, original_filename FROM cmap.source "
            "WHERE id = %s::uuid",
            (source_id,),
        ).fetchone()
    if row and row[:2] == (PASSED, BY_HAND):
        return PASSED
    return verdict_on(papers, (row and row[2]) or "")


def record_check(source_id: str, checked: str | None) -> None:
    """Keep what the check said; ``None`` (nothing to read) means not checked."""
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.source SET file_check = %s, file_check_version = %s, "
            "file_check_at = now() WHERE id = %s::uuid "
            "AND file_check_version IS DISTINCT FROM %s",
            (checked, VERSION if checked else None, source_id, BY_HAND),
        )
        conn.commit()


def stored_verdict(
    source_id: str, seen: Callable[[list[list[str]]], None] | None = None
) -> str | None:
    """The verdict on a file already stored; ``None`` when it has no passages.

    ``seen`` gets the parts of the file before they are judged.
    """
    from brain.db import get_pool  # noqa: PLC0415
    from brain.intake.screen import contains_secret  # noqa: PLC0415

    with get_pool().connection() as conn:
        rows = conn.execute(
            "SELECT c.text, c.locator, s.original_filename "
            "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
            "WHERE c.source_id = %s::uuid ORDER BY c.ordinal",
            (source_id,),
        ).fetchall()
    if not rows:
        return None
    if any(contains_secret(row[0], None) for row in rows):
        return LOGIN  # refused without showing the password to a model
    papers = split_papers(row[:2] for row in rows)
    if seen is not None:
        seen(papers)
    return verdict_on(papers, rows[0][2] or "")


def settle(source_id: str, checked: str) -> None:
    """Store a verdict on a file that already has passages, closing a private one."""
    from brain.db import get_pool  # noqa: PLC0415
    from brain.intake.message_files import withhold_private_paper  # noqa: PLC0415

    if checked in KEPT:
        record_check(source_id, checked)
        return
    with get_pool().connection() as conn:
        withhold_private_paper(conn, source_id, checked)
        conn.commit()


def closed_as_private(source_id: str) -> bool:
    """Whether to leave a source alone; a file read before the check existed is checked now.

    Any source that is not open to everyone is left alone: the Map is shared. Its
    passages are read, so it does not stay "extracting", which would queue it every hour.
    """
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        scope = conn.execute(
            "SELECT visibility_scope FROM cmap.source WHERE id = %s::uuid", (source_id,)
        ).fetchone()
        if scope is not None and scope[0] != "workspace":
            conn.execute(
                "UPDATE cmap.source SET read_state = 'read' WHERE id = %s::uuid "
                "AND read_state = 'extracting'",
                (source_id,),
            )
            conn.commit()
            return True
        row = conn.execute(
            "SELECT file_check, quarantine_reason FROM cmap.source WHERE id = %s::uuid "
            "AND origin = ANY(%s) AND provider_item_type = 'attachment'",
            (source_id, list(CHECKED_ORIGINS)),
        ).fetchone()
    if row is None:
        return False
    if row[0] == PRIVATE or row[1] == "private_paper":
        return True
    checked = stored_verdict(source_id) if row[0] is None else None
    if checked is None:
        return False
    settle(source_id, checked)
    return checked not in KEPT


__all__ = [
    "BUSINESS",
    "BY_HAND",
    "CHECKED_ORIGINS",
    "CRITERIA",
    "IDENTITY",
    "KEEP",
    "KEPT",
    "LOGIN",
    "PASSED",
    "PAY",
    "SSN",
    "UNREADABLE",
    "VERSION",
    "PrivateCheckUnavailableError",
    "PrivatePaperError",
    "check_new_text",
    "closed_as_private",
    "excerpt",
    "readable",
    "record_check",
    "settle",
    "split_papers",
    "stored_verdict",
    "verdict",
    "verdict_on",
]
