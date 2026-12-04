from datetime import date

import pytest

from duco.briefing.words import date_spoken, ordinal_in_words, rupees_in_words_indian, year_spoken


@pytest.mark.parametrize("paise,expected", [
    (38_700_000, "three lakh eighty-seven thousand rupees"),
    (420_000, "four thousand two hundred rupees"),
    (0, "zero rupees"),
    (100, "one rupee"),
    (850_000, "eight thousand five hundred rupees"),
    (45_000_000, "four lakh fifty thousand rupees"),
    (1_234_567_800, "one crore twenty-three lakh forty-five thousand six hundred seventy-eight rupees"),
    (2_150, "twenty-one rupees and fifty paise"),
    (-420_000, "minus four thousand two hundred rupees"),
])
def test_rupees_in_words_indian(paise, expected):
    assert rupees_in_words_indian(paise) == expected


def test_ordinals_dates_years():
    assert ordinal_in_words(15) == "fifteenth"
    assert ordinal_in_words(21) == "twenty-first"
    assert ordinal_in_words(30) == "thirtieth"
    assert date_spoken(date(2026, 12, 15)) == "the fifteenth of December"
    assert year_spoken(2027) == "twenty twenty-seven"
