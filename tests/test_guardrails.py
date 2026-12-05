import hashlib
import uuid

from lease_redflag_detector.guardrails.pii import mask, tax_number


def test_personal_data_of_each_kind_is_masked_and_counted():
    text = (
        "Орендар Петренко, РНОКПП 3141592650, тел. +380 (50) 386-76-58 або 0994001135, "
        "e-mail o.petrenko@example.com, рахунок UA21 3223 1300 0002 6007 2335 6600 1, "
        "паспорт МК 123456, а директор — паспорт (ID-картка) № 001234567, "
        "запис № 19900101-01234."
    )
    masked, found = mask(text)
    assert masked == (
        "Орендар Петренко, РНОКПП [tax number], тел. [phone] або [phone], "
        "e-mail [email], рахунок UA[IBAN], "
        "паспорт [passport], а директор — паспорт (ID-картка) № [passport], "
        "запис № [record number]."
    )
    assert found == {
        "tax number": 1,
        "phone": 2,
        "email": 1,
        "iban": 1,
        "passport": 2,
        "record number": 1,
    }
    # Masked again, nothing changes and nothing is counted: a text may pass twice.
    assert mask(masked) == (masked, {})


def test_an_id_card_after_a_long_name_of_the_document():
    text = "паспорт громадянина України у формі ID-картки № 001234567"
    assert mask(text) == (text[:-9] + "[passport]", {"passport": 1})


def test_an_iban_written_without_spaces_is_one_iban_not_phones():
    masked, found = mask("UA213223130000026007233566001")
    assert masked == "UA[IBAN]" and found == {"iban": 1}


def test_phones_in_the_ways_people_write_them():
    for phone in (
        "+380503867658",
        "380 50 386 76 58",
        "(050) 386-76-58",
        "+38 (050) 3867658",
        "+380 (50) 386-76-58",
        "050-386-76-58",
    ):
        assert mask(f"дзвоніть {phone}.") == ("дзвоніть [phone].", {"phone": 1}), phone


def test_numbers_of_a_lease_stay_as_they_are():
    for text in (
        "Орендна плата 26 506,98 грн, площа 250 м², з 01.10.2026 на 2 роки 11 місяців.",
        "Договір lease_55572 з ТОВ «РИФ Трейд», код ЄДРПОУ 12345678, п. 4.2, ст. 777.",
        "Інвентарний номер 010000057252/0000, рахунок-фактура № 1234567890.",
        "Індексація не менше 10 %, для якірного орендаря 7 % (протокол 3/2026).",
        "ТОВ 123456 і БЦ «Демо Плаза»",
        "ПП 123456, ДП654321 і АТ № 111222",  # forms of ownership, not passports
        "Аукціон RLE001-UA-20251201-38360 від 09 травня 2024.",
    ):
        assert mask(text) == (text, {})


def test_identifiers_of_hex_digits_are_not_masked():
    # The trace keeps cache keys and ids: about 1 in 130 hashes looked like a tax
    # number or a phone when only digits bounded them.
    for i in range(20000):
        digest = hashlib.sha256(str(i).encode()).hexdigest()
        assert mask(digest) == (digest, {}), digest
        uid = uuid.UUID(int=int(digest[:32], 16)).hex
        assert mask(uid) == (uid, {}), uid
    assert mask("8241649609f88ccd")[1] == {}  # was a tax number
    assert mask("код3141592650")[0] == "код[tax number]"  # typed together, Cyrillic


def test_ten_digits_are_a_tax_number_only_with_the_right_check_digit():
    assert tax_number("3141592650") and tax_number("1234567899")
    assert not tax_number("3141592651") and not tax_number("1234567890")
    assert mask("2718281821")[0] == "[tax number]"
