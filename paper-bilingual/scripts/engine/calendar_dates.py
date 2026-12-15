"""Calendar-aware protection, including PDF text such as '9March2023'."""

from collections import Counter
from datetime import date
import re

MONTH_NAMES = (
    "January February March April May June July August September October November December".split()
)
MONTHS = {
    label.casefold(): index
    for index, name in enumerate(MONTH_NAMES, 1)
    for label in (name, name[:3])
}
MONTHS["sept"] = 9
MONTH_PATTERN = "(?:" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")(?![A-Za-z])"
ENGLISH_DATE = re.compile(
    r"(?<!\d)(?:(?P<day>\d{1,2})(?:st|nd|rd|th)?\s*(?P<month>"
    + MONTH_PATTERN
    + r")\.?\s*,?\s*(?P<year>\d{4})"
    r"|(?P<month_first>"
    + MONTH_PATTERN
    + r")\.?\s*(?P<day_first>\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(?P<year_first>\d{4}))(?!\d)",
    re.I,
)
CHINESE_DATE = re.compile(r"(?<!\d)(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
ISO_DATE = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")


# Month precision is distinct from day precision. A shared year applies to
# every month in a phrase such as "May and April 2019".
EN_MONTH = MONTH_PATTERN + r"\.?"
EN_MONTH_YEAR = re.compile(
    r"(?<![A-Za-z])(?P<months>"
    + EN_MONTH
    + r"(?:\s+and\s+"
    + EN_MONTH
    + r")*)\s+(?P<month_year>\d{4})(?!\d)",
    re.I,
)
ZH_MONTHS = "一 二 三 四 五 六 七 八 九 十 十一 十二".split()
ZH_MONTH = r"(?:1[0-2]|0?[1-9]|十一|十二|[一二三四五六七八九十])\s*月"
ZH_MONTH_YEAR = re.compile(
    r"(?<!\d)(?P<month_year>\d{4})\s*年\s*(?P<months>"
    + ZH_MONTH
    + r"(?:\s*[和、及与]\s*"
    + ZH_MONTH
    + r")*)"
)
EN_DATES = re.compile(ENGLISH_DATE.pattern + "|" + EN_MONTH_YEAR.pattern, re.I)
ZH_DATES = re.compile(CHINESE_DATE.pattern + "|" + ZH_MONTH_YEAR.pattern)


def month_values(match):
    text = match["months"]
    if "月" in text:
        values = [word.removesuffix("月").strip() for word in re.findall(ZH_MONTH, text)]
        return [int(word) if word.isdigit() else ZH_MONTHS.index(word) + 1 for word in values]
    return [
        MONTHS[word.casefold()]
        for word in re.findall(r"[a-zA-Z]+", text)
        if word.casefold() != "and"
    ]


def month_year_chinese(match):
    return match["month_year"] + "年" + "和".join(f"{m}月" for m in month_values(match))


def english_value(match):
    fields = match.groupdict()
    return date(
        int(fields.get("year") or fields["year_first"]),
        MONTHS[(fields.get("month") or fields["month_first"]).casefold()],
        int(fields.get("day") or fields["day_first"]),
    )


def chinese(value):
    return f"{value.year}年{value.month}月{value.day}日"


def normalize_dates(text):
    def replace(match):
        if match["month_year"]:
            return month_year_chinese(match)
        try:
            return chinese(english_value(match))
        except ValueError:
            return match.group()

    return ZH_DATES.sub(
        lambda m: month_year_chinese(m) if m["month_year"] else m[0], EN_DATES.sub(replace, text)
    )


def calendar_values(text):
    values = []
    for match in EN_DATES.finditer(text):
        if match["month_year"]:
            values.extend(f"{match['month_year']}-{m:02}" for m in month_values(match))
            continue
        try:
            values.append(english_value(match).isoformat())
        except ValueError:
            pass
    for pattern in (ZH_DATES, ISO_DATE):
        for match in pattern.finditer(text):
            if pattern is ZH_DATES and match["month_year"]:
                values.extend(f"{match['month_year']}-{m:02}" for m in month_values(match))
                continue
            try:
                values.append(date(*map(int, match.groups()[:3])).isoformat())
            except ValueError:
                pass
    return Counter(values)
