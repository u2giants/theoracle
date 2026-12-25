"""Refuse an email file that is one person's private paper (#2047).

The email's text cannot tell: "attached are your estimates" reads like a
business forecast and carried a personal tax paper. So the file's own content is
checked after it is opened and before any passage is stored. A number shaped
like a social security number refuses the file without asking a model. Anything
else is one choice by the cheap Decisions seat, and an unsure answer refuses.
Business reports pass (owner ruling Q111).
"""

from __future__ import annotations

import re
from typing import Any

HEAD_CHARS = 3000
TAIL_CHARS = 1000  # a filled-in form often keeps the answers at its end
WINDOW_CHARS = 400
MAX_WINDOWS = 8
BUSINESS = "business"
NOTHING_PERSONAL = "nothing_personal"
KEEP = (BUSINESS, NOTHING_PERSONAL)
IDENTITY = "person_identity"

SSN = re.compile(
    r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])"
    r"|(?<![\w*-])(?:X{3}-X{2}|\*{3}-\*{2})-\d{4}(?![\d-])"
    r"|(?:\bssn\b|social\s+security\s+(?:number|no\b|#))[^\n\d]{0,40}"
    r"\d{3}[- ]?\d{2}[- ]?\d{4}(?!\d)",
    re.IGNORECASE,
)
_CUE = re.compile(
    r"social security|\bssn\b|net pay|gross pay|gross wages|pay ?stub|payroll|salary|"
    r"direct deposit|form 1040|\bw-?2\b|schedule k-1|taxpayer|spouse|dependent|"
    r"date of birth|\bdob\b|passport|driver'?s licen[sc]e|patient|diagnosis|physician|"
    r"medical|401 ?\(?k|retirement|beneficiary|participant|rollover|routing n|mortgage|"
    r"borrower|工资|身份证|护照",
    re.IGNORECASE,
)

QUESTION = (
    "This is text from a file attached to a company email. Oracle may keep papers about "
    "the company's business and must never keep one person's private papers. Say which "
    "kind of paper this is. Judge the paper itself, not a single word in it. If it holds "
    "private details of a named person of one of these kinds, choose that kind even when "
    "the company made the paper."
)
CRITERIA: dict[str, str] = {
    BUSINESS: (
        "A paper about the company, its products, customers, suppliers or partners: an "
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
    "person_pay": (
        "Pay of named people: a payroll register, payroll journal, pay stub, salary or "
        "bonus list, wage or hours sheet used to pay people, a commission or pay letter."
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
    "unsure": (
        "The text shows some person's details, amounts or accounts, and it does not make "
        "clear whether it is that person's private paper."
    ),
}


class PrivatePaperError(RuntimeError):
    """The file is one person's private paper. The message is its kind."""


class PrivateCheckUnavailableError(RuntimeError):
    """The cheap model gave no answer, so nothing may be stored yet."""


def excerpt(texts: list[str]) -> str:
    """The start of the file, the places that use a private paper's words, and its end."""
    text = "\n".join(texts)
    parts, end = [text[:HEAD_CHARS]], HEAD_CHARS
    for match in _CUE.finditer(text, HEAD_CHARS):
        if len(parts) > MAX_WINDOWS:
            break
        if match.start() < end:
            continue
        start = max(end, match.start() - WINDOW_CHARS // 2)
        end = start + WINDOW_CHARS
        parts.append(text[start:end])
    parts.append(text[max(end, len(text) - TAIL_CHARS) :])
    return "\n[...]\n".join(parts)


def private_kind(texts: list[str]) -> str | None:
    """The kind of private paper, or ``None`` for a business paper."""
    if not any(re.search(r"\w", t) for t in texts):
        return None  # nothing to store; the reader reports it as empty
    if any(SSN.search(t) for t in texts):
        return IDENTITY
    from brain.config import get_settings  # noqa: PLC0415
    from brain.decisions import post_decision  # noqa: PLC0415

    question: dict[str, Any] = {
        "type": "choice",
        "instructions": QUESTION,
        "criteria": CRITERIA,
    }
    answer = post_decision(
        f"FILE TEXT:\n{excerpt(texts)}",
        {"paper": question},
        settings=get_settings(),
        error_cls=PrivateCheckUnavailableError,
        label="private paper check",
    )
    choice = str(((answer.get("answers") or {}).get("paper") or {}).get("choice") or "")
    if choice not in CRITERIA:
        raise PrivateCheckUnavailableError("the private paper check gave no usable answer")
    return None if choice in KEEP else choice


__all__ = [
    "BUSINESS",
    "CRITERIA",
    "IDENTITY",
    "KEEP",
    "SSN",
    "PrivateCheckUnavailableError",
    "PrivatePaperError",
    "excerpt",
    "private_kind",
]
