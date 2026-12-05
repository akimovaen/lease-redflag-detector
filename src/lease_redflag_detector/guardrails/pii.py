"""Personal data in live text: what a user types, before the model and the trace see it.

The leases and letters of the corpus were pseudonymized when they were ingested
(`rag/clean.py`, tolerant of OCR noise, so it takes any ten digits for a tax number).
A question, a follow-up or a note of the lawyer is typed by hand and reaches the
model as it is; these rules are stricter, so that amounts, dates and numbers of
leases stay readable:

- a phone: a Ukrainian number, +380 or 0 and nine digits, spaces, dashes and
  brackets between the groups; so any ten digits that begin with 0 are a phone;
- an individual tax number (РНОКПП): ten digits whose check digit is right, so that
  nine in ten other numbers of ten digits are left alone;
- an e-mail address;
- an IBAN of a Ukrainian bank: UA and 27 digits, in groups or not;
- a passport: a booklet ("МК 123456"), unless its two letters are a form of
  ownership ("ПП 123456"), or the nine digits of an ID card after the word
  "паспорт" or "ID-картка";
- the record number of the demographic register (УНЗР, "19900101-01234"), printed
  on an ID card, with the date of birth in it.

Not masked: foreign phones, phones written with dots or without the 0 ("38 50 …"),
since wider rules would take amounts and numbers of documents; digits joined to a
Latin letter, which belong to identifiers such as the hashes in a trace; the names of
people, which no rule tells from the names of companies or streets (see
`docs/improvements.md`). Company codes (ЄДРПОУ, eight digits) are not personal data
and stay. The masks are typed and cannot be reversed, as in the corpus: the agent
needs none of these values, since the registry is searched by lease, tenant and
address. Masking a masked text again changes nothing and counts nothing.
"""

import re
from collections import Counter

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
IBAN = re.compile(r"(?<!\w)UA\d{2}(?:\s?\d){25}(?!\d)", re.IGNORECASE)
# Digits next to a Latin letter belong to an identifier (a hash, a uuid), not a
# phone or a tax number; next to a Cyrillic one they may be typed together:
# "код3141592650".
NOT_ID = r"(?![A-Za-z\d])"
# The operator code in brackets with the 0 or after it: "(050)", "+380 (50)".
PHONE = re.compile(
    r"(?<![\w+])(?:\+?38[\s-]?)?\(?0\s?\(?\d{2}\)?[\s-]?\d{3}[\s-]?\d{2}[\s-]?\d{2}"
    + NOT_ID
)
# Two capital Cyrillic letters and six digits: the old booklet. The letters stand
# alone, so "ТОВ 123456" is not one, and are not a form of ownership of two letters
# (a booklet of such a series is then missed).
FORMS = ("АТ", "ДП", "КП", "ПП", "СП", "ПТ", "КТ", "ФО", "ГО", "БФ")
BOOKLET = re.compile(
    rf"(?<!\w)(?!{'|'.join(FORMS)})[А-ЯІЇЄҐ]{{2}}\s?№?\s?\d{{6}}(?!\d)"
)
ID_CARD = re.compile(r"(?i)\b((?:паспорт|id[\s-]?картк)\w*[^\d\n]{0,30}?)\d{9}(?!\d)")
# Not inside an identifier of a Prozorro auction: "RLE001-UA-20251201-38360".
RECORD = re.compile(r"(?<![\w-])\d{8}-\d{5}(?!\d)")
TEN_DIGITS = re.compile(r"(?<![A-Za-z\d])\d{10}" + NOT_ID)
TAX_WEIGHTS = (-1, 5, 7, 9, 4, 6, 10, 5, 7)


def tax_number(digits: str) -> bool:
    """Whether ten digits are an individual tax number: the last is the check digit."""
    total = sum(w * int(d) for w, d in zip(TAX_WEIGHTS, digits[:9], strict=True))
    return total % 11 % 10 == int(digits[9])


def mask(text: str) -> tuple[str, Counter[str]]:
    """The text with personal data replaced by typed masks, and how many of each kind.

    Longer and more specific patterns go first, so that the digits of an IBAN are
    never taken for a phone.
    """
    found: Counter[str] = Counter()

    def sub(kind: str, pattern: re.Pattern, replacement, text: str) -> str:
        def replace(m: re.Match) -> str:
            found[kind] += 1
            return replacement(m) if callable(replacement) else replacement

        return pattern.sub(replace, text)

    text = sub("email", EMAIL, "[email]", text)
    text = sub("iban", IBAN, "UA[IBAN]", text)
    text = sub("passport", ID_CARD, lambda m: m.group(1) + "[passport]", text)
    text = sub("passport", BOOKLET, "[passport]", text)
    text = sub("record number", RECORD, "[record number]", text)
    text = sub("phone", PHONE, "[phone]", text)

    def tax(m: re.Match) -> str:
        if not tax_number(m.group()):
            return m.group()
        found["tax number"] += 1
        return "[tax number]"

    text = TEN_DIGITS.sub(tax, text)
    return text, found
