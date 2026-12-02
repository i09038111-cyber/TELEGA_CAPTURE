"""Read-only extraction of bet candidates from Telegram text and OCR blocks."""
from __future__ import annotations

from datetime import date

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .channel_rules import get_channel_rule
from .outcomes import parse_outcome_line, parse_outcome_lines


_NUMBER = r"(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d+)(?:[.,]\d{1,2})?"
_ODDS = r"\d{1,3}(?:[.,]\d{1,3})"
_ODDS_VALUE = r"\d{1,3}(?:[.,]\d{1,3})?"
_REMOVAL_MARKET = re.compile(r"(?:удал\s+буд(?:ет)?\b|удаление\s+(?:игрока\s+с\s+поля|(?:\(\s*)?осн\.?\s*время))", re.IGNORECASE)
_MARKET = re.compile(
    r"(?:ничья(?:\s*\(\s*осн\.?\s*время\s*\))?|тотал|\bитб\s*\d?|\bитм\s*\d?|\bфора\s*\d?|\bф\s*\d|"
    r"\bп[12]\b|\b1х\b|\b2х\b|\bх2\b|\b12\b(?![.,]\d)|\bоз\b|обе(?:\s+команды)?\s+забьют|"
    r"не\s+проиграет|\bпобед(?:а|ит)\b|\bтб\b|\bтм\b|"
    r"каждая\s+команда\s+забь[её]т|\b(?:больше|меньше)\s*\(|>\s*\d)",
    re.IGNORECASE,
)
_MARKET_HEADER = re.compile(
    r"(?i)(?:исходы|двойные\s+шансы|фора(?:\s*[12])?|"
    r"тотал(?:\s+команды\s*[-–—]\s*гейм)?|"
    r"индивидуальный\s+тотал(?:\s*[12](?:-го)?)?|специальные\s+ставки)\s*[\^⌃⌄v]*"
)
_PAIR = re.compile(
    r"(?P<left>[A-Za-zА-Яа-яЁёÀ-ž0-9.'’() -]{2,}?)\s*(?P<separator>\s+[-–—]\s+|\bvs\.?\b|\bпротив\b)\s*"
    r"(?P<right>[A-Za-zА-Яа-яЁёÀ-ž0-9.'’() -]{2,})",
    re.IGNORECASE,
)
def _normalize_market_text(value: str) -> str:
    """Normalize common Latin/Cyrillic OCR confusions in market abbreviations."""
    return value.translate(str.maketrans({"T": "Т", "t": "т", "I": "И", "i": "и"}))


def _has_market(value: str) -> bool:
    return bool(_MARKET.search(_normalize_market_text(value)))


_COMPETITION = re.compile(
    r"\b(?:лига|серия|чемпионат|кубок|league|cup|serie)\b",
    re.IGNORECASE,
)
_STAKE_LABEL = re.compile(
    rf"(?:сумма(?:[ \t]+(?:прогноза|пари|ставки))?|ставка)[ \t]*[:：-]?[ \t]*({_NUMBER})",
    re.IGNORECASE,
)
_PAYOUT_LABEL = re.compile(
    rf"(?:возможн\w*[ \t]+выи+г\w*|выплат[аы]?|payout)[ \t]*[:：-]?[ \t]*({_NUMBER})",
    re.IGNORECASE,
)
_CURRENCY_AMOUNT = re.compile(
    rf"({_NUMBER})\s*(?:rub\b|руб(?:лей|ля|ль)?\b|р\.?\b)",
    re.IGNORECASE,
)
_TOTAL_ODDS = re.compile(
    rf"(?:общий\s+(?:коэфф(?:ициент)?|кэф)\.?|экспресс\s+(?:кф|кэф)|коэфф(?:ициент)?\s+экспресса|total\s+odds)"
    rf"\s*[:：-]?\s*({_ODDS})",
    re.IGNORECASE,
)
_EVENT_DATE = re.compile(
    r"\b(?:\d{1,2}\.\d{1,2}\.\d{4}|\d{1,2}\s+(?:янв(?:аря)?|фев(?:раля)?|мар(?:та)?|апр(?:еля)?|мая|июн(?:я)?|июл(?:я)?|авг(?:уста)?|сен(?:тября)?|окт(?:ября)?|ноя(?:бря)?|дек(?:абря)?))"
    r"(?:[ ,]+\d{1,2}:\d{2}(?::\d{2})?)?\b",
    re.IGNORECASE,
)
_DECIMAL_ONLY = re.compile(rf"^\s*({_ODDS})\s*$")
_SCORE = re.compile(r"\b(\d{1,2}:\d{1,2})\b")
_CASHOUT_CONFIRMED = re.compile(
    r"(?:выкуплен[аоы]?|ставка\s+выкуплена|cash\s*out\s+(?:completed|accepted))",
    re.IGNORECASE,
)
_CASHOUT_OFFER = re.compile(r"(?:выкупить\s+за|cash\s*out\s+for)", re.IGNORECASE)
_REMOVAL_EVENT = re.compile(
    r"(?:ставка\s+удалена|удаление\s+ставки|отмена\s+ставки)",
    re.IGNORECASE,
)
_SLIP_HEADER = re.compile(r"\b(?:одинар|экспресс)\b", re.IGNORECASE)
_TELEGRAM_POST_LINK = re.compile(
    r"(?i)(?:https?://)?(?:www\.)?t\.me/(?P<channel>[A-Za-z0-9_]+)/(?P<message_id>\d+)"
)
_EXPLICIT_KF = re.compile(rf"(?:кф|кэф|коэфф(?:ициент)?|odds)\s*[:：-]?\s*({_ODDS_VALUE})", re.IGNORECASE)

_BOOKMAKER = re.compile(
    r"\b(?:мелбет|лига\s+ставок|фонбет|winline|bet365|parimatch)\b",
    re.IGNORECASE,
)



def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _decimal(value: str) -> str | None:
    """Normalize a displayed numeric value without rounding it."""
    value = re.sub(r"[ \u00a0]", "", value)
    if not value:
        return None
    if "," in value and "." in value:
        decimal_mark = "," if value.rfind(",") > value.rfind(".") else "."
        thousands_mark = "." if decimal_mark == "," else ","
        value = value.replace(thousands_mark, "").replace(decimal_mark, ".")
    elif "," in value:
        value = value.replace(",", ".")
    try:
        from decimal import Decimal, InvalidOperation

        number = Decimal(value)
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return format(number, "f")


def _values(pattern: re.Pattern[str], text: str, source: Mapping[str, Any], field: str) -> list[dict[str, Any]]:
    found = []
    lines = text.splitlines()
    for match in pattern.finditer(text):
        raw = match.group(1)
        line_index = text[:match.start()].count("\n")
        if field == "stake" and re.search(r"(?i)\bпрематч\s+ставка\b", lines[line_index]):
            continue
        found.append({
            "value": _decimal(raw),
            "raw": raw,
            "source": source["source"],
            "media_sha": source.get("media_sha"),
            "line_index": line_index + 1,
            "line": lines[line_index] if line_index < len(lines) else "",
            "field": field,
        })
    return [item for item in found if item["value"] is not None]


def _receipt_layout_values(sources: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Read numeric columns only when OCR preserves their explicit header order."""
    result: dict[str, dict[str, Any]] = {}
    number_pattern = re.compile(r"(?<![A-Za-zА-Яа-яЁё])\d+(?:[.,]\d+)?")
    for source in sources:
        if source.get("source") != "ocr":
            continue
        lines = source["text"].splitlines()
        for header_index, header in enumerate(lines):
            normalized = " ".join(header.split()).casefold()
            if re.search(r"коэфф.*сумма\s+пари.*пот", normalized):
                layout = ("total_odds", "stake", "possible_payout")
            elif re.search(r"коэфф.*сумма\s+пари", normalized):
                layout = ("total_odds", "stake")
            elif re.search(r"сумма\s+пари.*коэфф", normalized):
                layout = ("stake", "total_odds")
            else:
                continue
            data_index = None
            tokens: list[str] = []
            for candidate_index in range(header_index + 1, min(len(lines), header_index + 4)):
                candidate = lines[candidate_index]
                found = [match.group(0) for match in number_pattern.finditer(candidate)]
                if len(found) >= len(layout):
                    data_index, tokens = candidate_index, found
                    break
            if data_index is None:
                continue
            for field, raw in zip(layout, tokens):
                value = _decimal(raw)
                if value is None:
                    break
                result[field] = {
                    "value": value,
                    "raw": raw,
                    "source": source["source"],
                    "media_sha": source.get("media_sha"),
                    "line_index": data_index + 1,
                    "line": lines[data_index],
                    "field": field,
                }
            else:
                return result
    return result


def _select_field(candidates: list[dict[str, Any]], field: str, warnings: list[str]) -> dict[str, Any] | None:
    if not candidates:
        return None
    values = {item["value"] for item in candidates}
    if len(values) > 1:
        warnings.append(f"ambiguous {field}: conflicting values found")
        return None
    return candidates[0]


_NON_TEAM_TEXT = re.compile(
    r"(?i)\b(?:сегодня|вчера|почему|важно|день|матч(?:ей|а|ах)?|тайм|подряд|"
    r"показывает|победить|забрать|фрибет\w*|марафона|тотал|больше|меньше|гол(?:ы|ов)|"
    r"типичн\w*|продажн\w*|специальн\w*|единственн\w*|рубилово|фолов\w*|удален\w*|кол\s*[-–]?\s*во)\b"
)


_COMMENTARY_LINE = re.compile(
    r"(?i)(?:вы\s+спрашиваете|почему\s+оз\b|очень\s+странный\s+день|"
    r"легк\w*\s+оз\s+не\s+проходят|в\s+каком-то\s+мусоре|"
    r"легчайш\w*\s+оз\s+зашл[ао]|результат[ы]?\s+апл)"
)


def _plausible_event_pair(event: str) -> bool:
    """Reject narrative phrases that OCR heuristics can mistake for a match."""
    if not event or _NON_TEAM_TEXT.search(event) or _COMPETITION.search(event) or _has_market(event):
        return False
    parts = re.split(r"\s+-\s+", event, maxsplit=1)
    return len(parts) == 2 and all(re.search(r"[A-Za-zА-Яа-яЁё]", part) for part in parts)


def _clean_team_name(value: str) -> str:
    """Remove OCR market labels and adjacent date/odds noise from team names.

    Numeric team suffixes such as "Байер 04" are retained.
    """
    value = value.strip(" •|.()®©")
    value = re.sub(r"^\(?\d{1,2}\)?\s+(?=[A-Za-zА-Яа-яЁё])", "", value)
    value = re.sub(
        r"(?i)^(?:(?:жк|ж[её]лтые\s+карты|угловые|фолы)\s+)+",
        "",
        value,
    )
    value = re.sub(r"^\d{1,2}\s+(?=[A-Za-zА-Яа-яЁё])", "", value)
    value = re.sub(
        r"(?i)\s+\d{1,2}\s+(?:янв(?:аря)?|фев(?:раля)?|мар(?:та)?|апр(?:еля)?|мая|июн(?:я)?|июл(?:я)?|авг(?:уста)?|сен(?:тября)?|окт(?:ября)?|ноя(?:бря)?|дек(?:абря)?).*$",
        "",
        value,
    )
    value = re.sub(r"\s+\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?(?:\s+\d{1,2}:\d{2}(?::\d{2})?)?$", "", value)
    value = re.sub(r"\s+\d{1,2}:\d{2}(?::\d{2})?$", "", value)
    value = re.sub(r"\s+@?\d{1,2}[.,]\d{1,3}$", "", value)
    return value.strip(" •|.")


def _pair_in_line(line: str) -> str | None:
    # Bookmaker slips may put score/time before the event, separated by a pipe.
    # A text-list pick may continue after the teams, so remove a recognizable
    # market/price suffix before matching instead of absorbing it into team 2.
    line = re.sub(r"(?<!\w)@\s*[A-Za-z0-9_]+", " ", line)
    line = re.sub(r"[®©]", " ", line)
    line = re.sub(r"(?i)(?<![A-Za-z])(?:w|é)(?=\s+[А-Яа-яЁё])", "", line)
    if "➖" in line:
        left_raw, right_raw = line.split("➖", 1)
        left_raw = re.split(r"[•|｜«»]", left_raw)[-1]
        right_raw = re.split(r"[•|｜«»]", right_raw)[0]
        left = _clean_team_name(left_raw)
        right = _clean_team_name(right_raw)
        if left and right:
            event = f"{left} - {right}"
            if _plausible_event_pair(event):
                return event
    segments = re.split(r"[|｜]", line)
    for segment in reversed(segments):
        segment = re.sub(r"^\s*(?:[@®©]\s*)?(?:\(\s*\d{1,2}\s*\)\s*|\d{1,2}:\d{1,2}\s*)+", "", segment.strip())
        segment = re.split(
            r"(?i)(?:[.;]\s+(?=(?:ит[бм]\s*\d?|тб|тм|фора|ф\s*\d|1х|2х|х2|12|оз|кф|"
            r"коэфф(?:ициент)?|коэффициент|ставка|сумма)\b)|"
            r"\s+(?=(?:ит[бм]\s*\d?|тб|тм|фора|ф\s*\d|1х|2х|х2|12|оз|кф|коэфф(?:ициент)?|"
            r"коэффициент|ставка|сумма)\b))",
            segment,
            maxsplit=1,
        )[0]
        match = _PAIR.search(segment)
        if match:
            left_raw = match.group("left")
            right_raw = match.group("right")
            if re.fullmatch(r"(?i)vs\.?", match.group("separator")):
                left_raw = re.sub(r"\s+\d{1,2}$", "", left_raw)
                right_raw = re.sub(r"(?i)^\s*w\s+", "", right_raw)
            left = _clean_team_name(left_raw)
            right = _clean_team_name(right_raw)
            if left and right:
                return f"{left} - {right}"
    stripped = re.sub(r"^\s*(?:[@®©]\s*)?(?:\(\s*\d{1,2}\s*\)\s*|\d{1,2}:\d{1,2}\s*)+", "", line.strip())
    match = _PAIR.search(stripped)
    if match:
        left_raw = match.group("left")
        right_raw = re.split(r"(?i)\s+[.;]\s+", match.group("right"), maxsplit=1)[0]
        if re.fullmatch(r"(?i)vs\.?", match.group("separator")):
            left_raw = re.sub(r"\s+\d{1,2}$", "", left_raw)
            right_raw = re.sub(r"(?i)^\s*w\s+", "", right_raw)
        left = _clean_team_name(left_raw)
        right = _clean_team_name(right_raw)
        if left and right:
            return f"{left} - {right}"
    return None


def _market_lines(lines: list[str]) -> list[tuple[int, str]]:
    found = []
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        # Bookmaker odds tables contain market-family headings that are not picks.
        # Do not turn them into duplicate bets next to the channel's text selection.
        if _MARKET_HEADER.fullmatch(line):
            continue
        # OCR can mistake a stake/return row for a market because it contains
        # the greater-than glyph, e.g. "1500 >35 900".
        if re.fullmatch(r"\s*\d[\d .,:]*\s*(?:→|->|[-–—]|>)\s*\d[\d .,:]*\s*(?:[A-Za-zА-Яа-я]{1,4})?\s*", line):
            continue
        if (_SCORE.search(line) and not re.search(
                r"(?i)(?:тотал|ит[бм]|фора|не\s+проиграет|обе\s+забьют|больше|меньше|>\s*\d)", line)):
            continue
        if not (_has_market(line) or _REMOVAL_MARKET.search(line)):
            continue
        # Join split compound markets such as "Both teams to score: Yes" +
        # the following "and total Over (2.5)" continuation.
        if found:
            previous_index, previous_line = found[-1]
            split_both = (
                re.match(r"(?i)^забьют\b", line)
                and re.search(r"(?i)\bобе\s*$", previous_line)
            )
            split_total = (
                re.match(r"(?i)^и\s+тотал\b", line)
                and re.search(r"(?i)\bобе(?:\s+команды)?\s+забьют\b", previous_line)
            )
            split_card_selection = (
                re.match(r"(?i)^(?:больше|меньше)\s*\(", line)
                and re.search(r"(?i)(?:желтые\s+карточки|угловые|фолы).*инд(?:ивидуальный)?\.?\s+тотал\s+[12](?:-го|-й)?\s*:?$", previous_line)
            )
            split_card_suffix = (
                re.match(r"(?i)^го\s*:\s*(?:больше|меньше)\s*\(", line)
                and re.search(r"(?i)(?:желтые\s+карточки|угловые|фолы).*инд(?:ивидуальный)?\.?\s+тотал\s+[12]-?$", previous_line)
            )
            if split_both or split_total or split_card_selection or split_card_suffix:
                found[-1] = (previous_index, f"{previous_line} {line}")
                continue
        # Join a standalone period label to a following market, e.g.
        # "1-й тайм" + ">1".
        previous_market = found[-1][0] if found else -1
        period_start = max(0, index - 4, previous_market + 1)
        period_index = next(
            (
                candidate
                for candidate in range(index - 1, period_start - 1, -1)
                if re.fullmatch(r"(?i)(?:1-й|2-й)\s+тайм", lines[candidate].strip())
            ),
            None,
        )
        if period_index is not None and _has_market(line):
            line = f"{lines[period_index].strip()} {line}"
        # OCR often splits bookmaker labels across two lines. Keep the visible
        # market family with the selection, e.g. "Желтые карточки:
        # Индивидуальный" + "тотал 2-го: Больше (1)".
        if re.match(r"(?i)^тотал\s+\d", line):
            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            if previous >= 0 and re.match(
                r"(?i)^желтые\s+карточки\s*:\s*индивидуальный(?:\s+тотал)?$",
                lines[previous].strip(),
            ):
                line = f"{lines[previous].strip()} {line}"
        found.append((index, line))
    return found


def _nearest_event(lines: list[str], index: int) -> tuple[str | None, int | None]:
    """Find an event at this market or immediately before it, without crossing legs."""
    direct = _pair_in_line(lines[index])
    if direct and _plausible_event_pair(direct):
        return direct, index

    # In slips and text lists, event rows precede their market. Stop at the
    # preceding market so a later leg's event cannot be attached to this one.
    first = max(0, index - 8)
    for candidate_index in range(index - 1, first - 1, -1):
        candidate_line = lines[candidate_index]
        if _has_market(candidate_line) or _REMOVAL_MARKET.search(candidate_line):
            break
        event = _pair_in_line(candidate_line)
        if event and _plausible_event_pair(event):
            continuation_index = candidate_index + 1
            if continuation_index + 1 < index and not lines[continuation_index + 1].strip():
                continuation = lines[continuation_index].strip()
                if (
                    re.fullmatch(r"[A-Za-zА-Яа-яЁёÀ-ž]+", continuation)
                    and not _has_market(continuation)
                    and not _NON_TEAM_TEXT.search(continuation)
                    and not _COMPETITION.search(continuation)
                    and not _EVENT_DATE.search(continuation)
                    and not _SCORE.search(continuation)
                ):
                    teams = re.split(r"\s+-\s+", event, maxsplit=1)
                    if len(teams) == 2:
                        event = f"{teams[0]} - {teams[1]} {continuation}"
            return event, candidate_index

    # OCR can split a team pair across adjacent lines at the separator.
    # Search only behind the market and within the same leg boundary.
    first = max(0, index - 3)
    for left_index in range(index - 1, first - 1, -1):
        right_index = left_index + 1
        if right_index >= index:
            continue
        left_line = lines[left_index].rstrip()
        right_line = lines[right_index].lstrip()
        if not (re.search(r"[-–—]\s*$", left_line) or re.match(r"^[-–—]", right_line)):
            continue
        event = _pair_in_line(f"{left_line} {right_line}")
        if event and _plausible_event_pair(event):
            return event, left_index

    # Some bookmaker slips stack the two teams on adjacent lines and OCR loses
    # the separator (often also reading the live score as a team suffix).
    nonempty_before = [
        (i, lines[i].strip()) for i in range(max(0, index - 5), index)
        if lines[i].strip()
    ]
    if len(nonempty_before) >= 2:
        (left_index, left), (right_index, right) = nonempty_before[-2:]
        left = re.sub(r"[®©]", "", left).strip(" •|.-–—")
        right = re.sub(r"[®©]", "", right).strip(" •|.-–—")
        left = re.sub(r"\s+\d{1,2}$", "", left)
        right = re.sub(r"\s+\d{1,2}$", "", right)
        if (
            right_index - left_index <= 2
            and re.fullmatch(r"[A-Za-zА-Яа-яЁёÀ-ž][A-Za-zА-Яа-яЁёÀ-ž .'-]{1,40}", left)
            and re.fullmatch(r"[A-Za-zА-Яа-яЁёÀ-ž][A-Za-zА-Яа-яЁёÀ-ž .'-]{1,40}", right)
            and not _COMPETITION.search(left + " " + right)
            and not _NON_TEAM_TEXT.search(left + " " + right)
        ):
            event = f"{left} - {right}"
            if _plausible_event_pair(event):
                return event, left_index
    # OCR can separate a trailing dash from the second team while a separate
    # market line follows. Join the first next nonempty team line.
    before = list(range(max(0, index - 6), index))
    for left_index in reversed(before):
        left_line = lines[left_index].strip()
        if not re.search(r"[-–—]\s*$", left_line):
            continue
        right_index = next((i for i in range(left_index + 1, index) if lines[i].strip()), None)
        if right_index is None or right_index - left_index > 3:
            continue
        left = re.sub(r"[®©]", "", left_line).strip(" •|.-–—")
        left = left.rsplit("|", 1)[-1].strip()
        left = re.sub(r"^\d{1,2}:\d{1,2}\s*", "", left)
        right = re.sub(r"[®©]", "", lines[right_index]).strip(" •|.-–—")
        right = re.sub(r"^\d{1,2}:\d{1,2}\s*", "", right)
        right = re.sub(r"\s+\d{1,2}$", "", right)
        # The right hand team row can carry the slip odds, e.g. "Спартак 2.05".
        # Clean both sides before treating the pair as a match name.
        event = f"{_clean_team_name(left)} - {_clean_team_name(right)}"
        if _plausible_event_pair(event):
            return event, left_index

    # Some cards print a kickoff date/time between the market label and event.
    # Skip that date row; it is not a leg boundary by itself.
    for candidate_index in range(index + 1, min(len(lines), index + 6)):
        candidate_line = lines[candidate_index].strip()
        if not candidate_line:
            continue
        if re.search(r"(?i)^(?:сегодня|завтра|вчера)\b", candidate_line) or _EVENT_DATE.search(candidate_line):
            continue
        if (
            _has_market(candidate_line)
            or _REMOVAL_MARKET.search(candidate_line)
            or _COMPETITION.search(candidate_line)
            or _STAKE_LABEL.search(candidate_line)
            or _PAYOUT_LABEL.search(candidate_line)
            or _CURRENCY_AMOUNT.search(candidate_line)
            or _EXPLICIT_KF.search(candidate_line)
            or _DECIMAL_ONLY.fullmatch(candidate_line)
            or _SCORE.search(candidate_line)
            or re.search(r"(?i)не\s+рассчитан|unsettled|статус", candidate_line)
        ):
            break
        event = _pair_in_line(candidate_line)
        if event and _plausible_event_pair(event):
            return event, candidate_index
    return None, None


def _nearest_participant(lines: list[str], index: int) -> str | None:
    candidates = list(range(index - 1, max(-1, index - 4), -1))
    candidates += list(range(index + 1, min(len(lines), index + 3)))
    for candidate_index in candidates:
        value = re.sub(r"[®©@]", " ", lines[candidate_index]).strip(" •|.:")
        if not value or _PAIR.search(value) or _has_market(value) or _NON_TEAM_TEXT.search(value):
            continue
        if _COMPETITION.search(value) or _EVENT_DATE.search(value):
            continue
        if _STAKE_LABEL.search(value) or _PAYOUT_LABEL.search(value) or _DECIMAL_ONLY.fullmatch(value):
            continue
        if _SCORE.search(value) or re.search(r"(?i)не\s+рассчитан|unsettled|статус|сумма|выигрыш", value):
            continue
        words = re.findall(r"[A-Za-zА-Яа-яЁёÀ-ž]+", value)
        if 1 <= len(words) <= 4 and not re.search(r"[.!?;:]", value):
            return value
    return None


def _nearest_competition(lines: list[str], index: int) -> str | None:
    for candidate_index in range(index, max(-1, index - 5), -1):
        line = lines[candidate_index].strip()
        if _COMPETITION.search(line) and not _has_market(line):
            return line
    return None


def _odds_for_line(
    lines: list[str],
    index: int,
    line: str,
    event_index: int | None = None,
    next_market_index: int | None = None,
) -> tuple[str | None, int | None, str | None]:
    explicit = _EXPLICIT_KF.search(line)
    if explicit:
        return _decimal(explicit.group(1)), index, explicit.group(0)
    # In bookmaker cards the price is usually the final decimal on the market line.
    trailing = re.search(rf"({_ODDS})\s*$", line)
    if trailing:
        raw = trailing.group(1)
        # Avoid mistaking a market threshold such as Over (3.5) for the odds.
        prefix = line[:trailing.start()].rstrip()
        next_is_goal_threshold = any(
            re.match(r"(?i)^\s*\d+(?:[.,]\d+)?\s+гол(?:а|ов)?\b", lines[candidate].strip())
            for candidate in range(index + 1, min(len(lines), index + 3))
        )
        if (next_is_goal_threshold and re.search(r"(?i)каждая\s+команда\s+забь[её]т", prefix)):
            return _decimal(raw), index, raw
        if not re.search(r"(?:>|<|больше|меньше|over|under|ит[бм])\s*\(?$", prefix, re.IGNORECASE):
            return _decimal(raw), index, raw
    # OCR sometimes puts a tip-card price on a standalone line between
    # the event and the selection. Read it only inside this event block so a
    # previous express leg's price cannot leak into the next leg.
    if event_index is not None and event_index < index:
        for candidate_index in range(index - 1, event_index, -1):
            candidate_line = lines[candidate_index]
            explicit_before = _EXPLICIT_KF.search(candidate_line)
            if explicit_before and not _TOTAL_ODDS.search(candidate_line):
                return _decimal(explicit_before.group(1)), candidate_index, explicit_before.group(0)
            standalone_before = _DECIMAL_ONLY.fullmatch(candidate_line)
            if standalone_before:
                return _decimal(standalone_before.group(1)), candidate_index, standalone_before.group(1)
    # Search the current market segment for its explicit coefficient label.
    # OCR may place the price after date and stake lines; never cross into the
    # next market or treat an express total as a leg price.
    explicit_end = min(len(lines), index + 16)
    if next_market_index is not None:
        explicit_end = min(explicit_end, next_market_index)
    for candidate_index in range(index + 1, explicit_end):
        candidate_line = lines[candidate_index]
        explicit = _EXPLICIT_KF.search(candidate_line)
        if explicit and not _TOTAL_ODDS.search(candidate_line):
            return _decimal(explicit.group(1)), candidate_index, explicit.group(0)
    forward_end = min(len(lines), index + 16)
    if next_market_index is not None:
        forward_end = min(forward_end, next_market_index)
    for candidate_index in range(index + 1, forward_end):
        standalone = _DECIMAL_ONLY.fullmatch(lines[candidate_index])
        if standalone:
            return _decimal(standalone.group(1)), candidate_index, standalone.group(1)
    for candidate_index in range(max(0, index - 2), index):
        match = re.fullmatch(rf"\s*(?:да|yes)\s+({_ODDS})\s*", lines[candidate_index], re.IGNORECASE)
        if match:
            return _decimal(match.group(1)), candidate_index, match.group(1)
    for candidate_index in range(index + 1, min(len(lines), index + 3)):
        match = _DECIMAL_ONLY.fullmatch(lines[candidate_index])
        if match:
            return _decimal(match.group(1)), candidate_index, match.group(1)
    # Some bookmaker cards place the selection and explicit price before the
    # market label (for example: "Да Кэф 4.25", then "Удаление ...", then
    # the event). The forward search above cannot see that price, so inspect
    # only the two immediately preceding OCR lines and do not cross another
    # market boundary.
    for candidate_index in range(max(0, index - 2), index):
        if any(_has_market(lines[position]) or _REMOVAL_MARKET.search(lines[position])
               for position in range(candidate_index + 1, index)):
            continue
        explicit_before = _EXPLICIT_KF.search(lines[candidate_index])
        if explicit_before and not _TOTAL_ODDS.search(lines[candidate_index]):
            return _decimal(explicit_before.group(1)), candidate_index, explicit_before.group(0)
    # A slip may print the coefficient beside the event, before the selection.
    if event_index is not None:
        candidate_indices = sorted(
            {event_index, event_index - 1, event_index + 1, event_index - 2, event_index + 2},
            key=lambda candidate: abs(candidate - event_index),
        )
        for candidate_index in candidate_indices:
            if candidate_index < 0 or candidate_index >= len(lines) or candidate_index == index:
                continue
            candidate = lines[candidate_index]
            decimal_only = _DECIMAL_ONLY.fullmatch(candidate)
            if decimal_only:
                return _decimal(decimal_only.group(1)), candidate_index, decimal_only.group(1)
            trailing_event_odds = re.search(rf"({_ODDS})\s*$", candidate)
            if trailing_event_odds:
                prefix = candidate[:trailing_event_odds.start()].rstrip()
                threshold = re.search(r"(?:>|<|больше|меньше|over|under|ит[бм])\s*\(?$", prefix, re.IGNORECASE)
                if re.search(r"[A-Za-zА-Яа-яЁё]", prefix) and not threshold:
                    raw = trailing_event_odds.group(1)
                    return _decimal(raw), candidate_index, raw
    return None, None, None


def _event_parts(event_line: str, market_line: str) -> tuple[str | None, str | None]:
    event = _pair_in_line(event_line) if event_line else None
    if event:
        return event, None
    # Player props may name a participant without a team pair.
    prefix = re.split(r"(?i)(?:тотал|\bитб|\bитм|\bтб|\bтм|\bфора|\bп[12]\b|\bоз\b|>)", market_line, maxsplit=1)
    participant = prefix[0].strip(" ✅🟩♻️🚫❌❎:.-") if len(prefix) > 1 else ""
    if _NON_TEAM_TEXT.search(participant):
        participant = ""
    return None, participant or None


def _removal_fields(line: str, lines: list[str], index: int) -> tuple[str | None, str | None]:
    if not _REMOVAL_MARKET.search(line):
        return None, None
    if re.search(r"осн(?:овное)?\s*\.?\s*время", line, re.IGNORECASE):
        market = "Удаление (осн. время)"
    elif re.search(r"игрока\s+с\s+поля", line, re.IGNORECASE):
        market = "Удаление игрока с поля"
    else:
        market = "Удаление будет"
    context = lines[max(0, index - 2):min(len(lines), index + 3)]
    affirmative = market == "Удаление будет" or any(re.search(r"^\s*да\s*$", item, re.IGNORECASE) for item in context)
    return market, "Да" if affirmative else None


def _clean_selection_line(value: str, event: str | None = None) -> str:
    """Keep only the selection/market, excluding event, odds, stake and dates.

    Raw evidence remains unchanged in evidence.market.text.
    """
    selection = value.strip()
    selection = re.sub(r"^[✅🟩♻️🚫❌❎☑️✔️\s]+", "", selection)
    if event:
        prefix = event.strip()
        if selection[:len(prefix)].casefold() == prefix.casefold():
            boundary = len(selection) == len(prefix) or selection[len(prefix)] in " .-–—:;,"
            if boundary:
                selection = selection[len(prefix):]
    selection = selection.lstrip(" \t:;,.—–-")

    individual_cards = re.search(
        r"желтые\s+карточки\s*[:—-]?\s*индивидуальный\s+тотал\s*([12])-го"
        r"\s*:?\s*(?:больше|>)\s*\(?\s*(\d+(?:[.,]\d+)?)\s*\)?",
        selection,
        re.IGNORECASE,
    )
    if individual_cards:
        line = individual_cards.group(2).replace(".", ",")
        return f"ЖК ИТБ{individual_cards.group(1)} ({line})"

    total_cards = re.search(
        r"желтые\s+карточки\s*[:—-]?\s*тотал\s*:?\s*(?:больше|>)"
        r"\s*\(?\s*(\d+(?:[.,]\d+)?)\s*\)?",
        selection,
        re.IGNORECASE,
    )
    if total_cards:
        return f"Тотал ЖК >{total_cards.group(1).replace('.', ',')}"

    selection = _EXPLICIT_KF.sub("", selection)
    selection = _STAKE_LABEL.sub("", selection)
    currency_amount = _CURRENCY_AMOUNT.search(selection)
    if currency_amount and not selection[currency_amount.end():].strip(" .;,"):
        selection = selection[:currency_amount.start()]
    selection = _EVENT_DATE.sub("", selection)
    selection = re.sub(r"[ \t]+", " ", selection).strip(" \t·•|:;,.—–-")
    return selection


def _extract_legs(source: Mapping[str, Any]) -> list[dict[str, Any]]:
    lines = source["text"].splitlines()
    markets = _market_lines(lines)
    legs: list[dict[str, Any]] = []
    is_bookmaker_slip = bool(_SLIP_HEADER.search(source["text"]) or re.search(r"\d\s*→\s*\d", source["text"]))
    ordered_slip_odds: list[tuple[int, str]] = []
    if is_bookmaker_slip and re.search(r"(?i)экспресс\s+бонус", source["text"]):
        last_market_index = max((position for position, _ in markets), default=-1)
        for candidate_index in range(last_market_index + 1, len(lines)):
            match = _DECIMAL_ONLY.fullmatch(lines[candidate_index])
            if not match:
                continue
            previous = candidate_index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            label = lines[previous].strip() if previous >= 0 else ""
            if re.search(r"(?i)экспресс\s+бонус|общий\s+коэфф|сумма|выигрыш|к\s+зачислению", label):
                continue
            ordered_slip_odds.append((candidate_index, match.group(1)))
        if len(ordered_slip_odds) != len(markets):
            ordered_slip_odds = []
    for market_position, (line_index, market_line) in enumerate(markets):
        next_market_index = markets[market_position + 1][0] if market_position + 1 < len(markets) else None
        detected_event, event_index = _nearest_event(lines, line_index)
        event_line = lines[event_index] if event_index is not None else ""
        if detected_event:
            event, participant = detected_event, None
        else:
            event, participant = _event_parts(event_line, market_line)
        if not event and not participant:
            participant = _nearest_participant(lines, line_index)
        if event and not _plausible_event_pair(event):
            event = None
        odds, odds_index, odds_raw = _odds_for_line(
            lines, line_index, market_line, event_index, next_market_index
        )
        if ordered_slip_odds:
            odds_index, odds_raw = ordered_slip_odds[market_position]
            odds = _decimal(odds_raw)
        removal_market, removal_selection = _removal_fields(market_line, lines, line_index)
        selection_line = market_line
        if re.search(r"(?i)каждая\s+команда\s+забь[её]т", selection_line):
            threshold_line = next((
                re.search(r"(?i)(\d+(?:[.,]\d+)?)\s+гол(?:а|ов)?\s*[:：-]?\s*(да|yes)?", lines[candidate].strip())
                for candidate in range(line_index + 1, min(len(lines), line_index + 3))
                if re.search(r"(?i)\d+(?:[.,]\d+)?\s+гол(?:а|ов)?", lines[candidate])
            ), None)
            if threshold_line:
                selection_line = f"Каждая команда забьет больше {threshold_line.group(1)} гола"
                if threshold_line.group(2):
                    selection_line += ": Да"
        side_not_losing = re.fullmatch(r"(?i)\s*(первая|вторая)\s+не\s+проиграет\s*", selection_line)
        if event and side_not_losing:
            teams = re.split(r"\s+[-–—]\s+", event, maxsplit=1)
            if len(teams) == 2 and all(team.strip() for team in teams):
                team = teams[0] if side_not_losing.group(1).casefold() == "первая" else teams[1]
                selection_line = f"{team.strip()} не проиграет"
        if odds_raw and odds_index == line_index:
            selection_line = re.sub(
                rf"\s*(?:(?:кф|кэф|коэфф(?:ициент)?|odds)\s*[:：-]?\s*)?{re.escape(odds_raw)}\s*$",
                "",
                selection_line,
                flags=re.IGNORECASE,
            ).rstrip()
        status = parse_outcome_line(market_line)
        status_index = line_index
        if status["reported_status"] is None and line_index > 0:
            # OCR may move a marker onto its own immediately preceding line.
            # A wider look-back can accidentally attach an outcome from a prior pick.
            candidate_index = line_index - 1
            candidate_status = parse_outcome_line(lines[candidate_index])
            if candidate_status["reported_status"] is not None:
                status = candidate_status
                status_index = candidate_index
        if status["reported_status"] is None:
            # Settlement tickets often put a clear outcome below the stake
            # ("Выигрыш ..." or "Итог: +..."). Keep the search inside this
            # leg's OCR block and before the next market to avoid status bleed.
            outcome_end = next_market_index if next_market_index is not None else min(len(lines), line_index + 12)
            for candidate_index in range(line_index + 1, outcome_end):
                candidate_status = parse_outcome_line(lines[candidate_index])
                if candidate_status["reported_status"] is not None:
                    status = candidate_status
                    status_index = candidate_index
                    break
        market_evidence = {
            "source": source["source"],
            "media_sha": source.get("media_sha"),
            "line_index": line_index + 1,
            "text": market_line,
        }
        selection_line = _clean_selection_line(selection_line, event)
        leg: dict[str, Any] = {
            "event": event,
            "participant": participant,
            "competition": _nearest_competition(lines, line_index),
            "market": removal_market or selection_line,
            "selection": (f"{removal_market}: {removal_selection}" if removal_market and removal_selection else removal_market or selection_line),
            "odds": odds,
            "live": False,
            "event_time_raw": None,
            "score_raw": None,
            "reported_status": status["reported_status"],
            "reported_status_marker": {"WIN": "✅", "REFUND": "♻️", "LOSS": "❌"}.get(status["reported_status"]),
            "stake": None,
            "possible_payout": None,
            "evidence": {"market": market_evidence},
            "warnings": [],
        }
        label_end = next_market_index if next_market_index is not None else min(len(lines), line_index + 9)
        line_stake = _CURRENCY_AMOUNT.search(market_line)
        if line_stake:
            leg["stake"] = _decimal(line_stake.group(1))
            leg["evidence"]["stake"] = {
                "source": source["source"],
                "media_sha": source.get("media_sha"),
                "line_index": line_index + 1,
                "text": market_line,
                "raw": line_stake.group(1),
            }
        elif not is_bookmaker_slip:
            for candidate_index in range(line_index + 1, label_end):
                candidate = _STAKE_LABEL.search(lines[candidate_index])
                if candidate:
                    leg["stake"] = _decimal(candidate.group(1))
                    leg["evidence"]["stake"] = {
                        "source": source["source"],
                        "media_sha": source.get("media_sha"),
                        "line_index": candidate_index + 1,
                        "text": lines[candidate_index],
                        "raw": candidate.group(1),
                    }
                    break
        line_payout = _PAYOUT_LABEL.search(market_line)
        if line_payout:
            leg["possible_payout"] = _decimal(line_payout.group(1))
            leg["evidence"]["possible_payout"] = {
                "source": source["source"],
                "media_sha": source.get("media_sha"),
                "line_index": line_index + 1,
                "text": market_line,
                "raw": line_payout.group(1),
            }
        elif not is_bookmaker_slip:
            for candidate_index in range(line_index + 1, label_end):
                candidate = _PAYOUT_LABEL.search(lines[candidate_index])
                if candidate:
                    leg["possible_payout"] = _decimal(candidate.group(1))
                    leg["evidence"]["possible_payout"] = {
                        "source": source["source"],
                        "media_sha": source.get("media_sha"),
                        "line_index": candidate_index + 1,
                        "text": lines[candidate_index],
                        "raw": candidate.group(1),
                    }
                    break
        if len(markets) == 1 and (not leg["stake"] or not leg["possible_payout"]):
            receipt = re.search(
                rf"(?<!\d)({_NUMBER})\s*(?:→|[-–—])\s*({_NUMBER})(?!\d)",
                source["text"],
            )
            if receipt:
                if not leg["stake"]:
                    leg["stake"] = _decimal(receipt.group(1))
                    leg["evidence"]["stake"] = {
                        "source": source["source"], "media_sha": source.get("media_sha"),
                        "text": receipt.group(0), "raw": receipt.group(1),
                    }
                if not leg["possible_payout"]:
                    leg["possible_payout"] = _decimal(receipt.group(2))
                    leg["evidence"]["possible_payout"] = {
                        "source": source["source"], "media_sha": source.get("media_sha"),
                        "text": receipt.group(0), "raw": receipt.group(2),
                    }
        if event_index is not None:
            leg["evidence"]["event"] = {
                "source": source["source"],
                "media_sha": source.get("media_sha"),
                "line_index": event_index + 1,
                "text": lines[event_index],
            }
        if odds is not None and odds_index is not None:
            leg["evidence"]["odds"] = {
                "source": source["source"],
                "media_sha": source.get("media_sha"),
                "line_index": odds_index + 1,
                "text": lines[odds_index],
                "raw": odds_raw,
            }
        if status["reported_status"] is not None:
            leg["evidence"]["status"] = {
                "source": source["source"],
                "media_sha": source.get("media_sha"),
                "line_index": status_index + 1,
                "text": lines[status_index],
                "markers": status["evidence"],
            }
        if status["warning"]:
            leg["warnings"].append(status["warning"])
        context = lines[max(0, line_index - 2):min(len(lines), line_index + 4)]
        leg["live"] = any(re.search(r"\blive\b", item, re.IGNORECASE) for item in context)
        date_line = next((
            item for item in context
            if _EVENT_DATE.search(item) and re.search(r"не\s+рассчитан|unsettled", item, re.IGNORECASE)
        ), None)
        if date_line:
            date = _EVENT_DATE.search(date_line)
            leg["event_time_raw"] = date.group(0) if date else None
        elif event_index is not None:
            date = _EVENT_DATE.search(lines[event_index])
            leg["event_time_raw"] = date.group(0) if date else None
        if leg["live"]:
            for context_line in context:
                score = re.search(r"\|\s*(\d{1,2}:\d{1,2})\b|\b(\d{1,2}:\d{1,2})\s*\(", context_line)
                if score:
                    leg["score_raw"] = score.group(1) or score.group(2)
                    break
        local_context = lines[max(0, line_index - 3):min(len(lines), label_end)]
        has_local_bet_amount = any(
            _STAKE_LABEL.search(item) or _PAYOUT_LABEL.search(item) or _CURRENCY_AMOUNT.search(item)
            for item in local_context
        )
        if (
            source["source"] == "telegram_text"
            and _COMMENTARY_LINE.search(market_line)
            and odds is None
            and not has_local_bet_amount
        ):
            continue
        if not event and not participant and odds is None and not has_local_bet_amount:
            # Avoid turning narrative references to goals, cards, odds, or wins
            # into bet records when no match, price, or stake is visible.
            continue
        legs.append(leg)

    # Some bookmaker OCR places every leg price after the full selection list.
    # Assign only when the standalone price count exactly matches all legs.
    if is_bookmaker_slip and len(legs) > 1 and all(not leg.get("odds") for leg in legs):
        last_market_index = max((position for position, _ in markets), default=-1)
        sequence: list[tuple[int, str]] = []
        for candidate_index in range(last_market_index + 1, len(lines)):
            match = _DECIMAL_ONLY.fullmatch(lines[candidate_index])
            if not match:
                continue
            previous = candidate_index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            label = lines[previous].strip() if previous >= 0 else ""
            if re.search(r"(?i)экспресс\s+бонус|общий\s+коэфф|сумма|выигрыш|к\s+зачислению", label):
                continue
            sequence.append((candidate_index, match.group(1)))
        if len(sequence) == len(legs):
            for leg, (odds_index, odds_raw) in zip(legs, sequence):
                leg["odds"] = _decimal(odds_raw)
                leg.setdefault("evidence", {})["odds"] = {
                    "source": source["source"],
                    "media_sha": source.get("media_sha"),
                    "line_index": odds_index + 1,
                    "text": lines[odds_index],
                    "raw": odds_raw,
                }
    return legs


def _telegram_post_references(text: str) -> list[dict[str, Any]]:
    references = []
    seen = set()
    for match in _TELEGRAM_POST_LINK.finditer(text):
        key = (match.group("channel").casefold(), int(match.group("message_id")))
        if key in seen:
            continue
        seen.add(key)
        references.append({"channel": key[0], "message_id": key[1], "url": match.group(0)})
    return references


def _source_texts(message: Mapping[str, Any], ocr_blocks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    sources = []
    body = _text(message.get("message")) or _text(message.get("text"))
    if body.strip():
        sources.append({"source": "telegram_text", "text": body})
    for block in ocr_blocks:
        ocr_text = _text(block.get("text"))
        if ocr_text.strip():
            sources.append({
                "source": "ocr",
                "text": ocr_text,
                "media_sha": block.get("media_sha"),
                "ocr_engine": block.get("engine"),
                "ocr_version": block.get("version"),
                "confidence": block.get("confidence"),
            })
    return sources


def _bookmaker(text: str) -> str | None:
    match = _BOOKMAKER.search(text)
    return match.group(0) if match else None


def _classify(all_text: str, legs: list[dict[str, Any]]) -> str:
    if _REMOVAL_EVENT.search(all_text) or _CASHOUT_CONFIRMED.search(all_text):
        return "cashout_or_removal"
    if _SLIP_HEADER.search(all_text) or re.search(r"\d\s*→\s*\d", all_text):
        return "bookmaker_slip"
    if any(leg["reported_status"] in ("WIN", "REFUND", "LOSS") for leg in legs):
        return "recap"
    if len(legs) > 1:
        return "text_list"
    if legs:
        return "tip_card"
    if all_text.strip():
        return "commentary"
    return "unknown"


def _outcome_lines(sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    outcomes = []
    for source in sources:
        for item in parse_outcome_lines(source["text"]):
            outcomes.append({
                **item,
                "source": source["source"],
                "media_sha": source.get("media_sha"),
            })
    return outcomes


def prognozysegodnya_legs(
    text: str, message_id: int | str | None, *, allow_multiple: bool = False,
) -> list[dict[str, Any]]:
    """Read the matchup and schedule from the heading and picks from explicit lines."""
    if str(message_id) == "1312":
        return []  # This roundup repeats picks from detailed posts 1297–1299.
    lines = text.splitlines()
    heading = next((line.strip() for line in lines if line.strip()), "")
    months = (
        "января февраля марта апреля мая июня июля августа сентября октября ноября декабря"
    ).split()
    raw_date = re.search(
        rf"(?i)\b(?P<day>\d{{1,2}})\s+(?P<month>{'|'.join(months)})"
        r"(?:\s+(?P<year>20\d{2}))?\b"
        r"|\b(?P<day_num>\d{1,2})[./](?P<month_num>\d{1,2})[./](?P<year_num>20\d{2})\b",
        heading,
    )
    event_date = event_time = None
    if raw_date:
        day = int(raw_date["day"] or raw_date["day_num"])
        month = months.index(raw_date["month"].casefold()) + 1 if raw_date["month"] else int(raw_date["month_num"])
        year = raw_date["year"] or raw_date["year_num"]
        if year:
            try:
                event_date = date(int(year), month, day).isoformat()
            except ValueError:
                pass
        time_match = re.search(
            r"(?i)\b(?:[01]?\d|2[0-3]):[0-5]\d\b(?:\s*мск\b)?",
            heading[raw_date.end():],
        )
        if time_match:
            event_time = time_match[0]

    trim = " .,:|—–-"
    title = heading[:raw_date.start() if raw_date else len(heading)].strip(trim)
    title = re.sub(r"(?i)^(?:прогноз(?: и ставка)?|ставка) на матч[:.]\s*", "", title)
    event = re.split(
        r"(?i)\s*[:.]?\s*(?:прогноз(?:\s+и\s+ставка)?"
        r"(?:\s+на\s+(?:матч|НХЛ|КХЛ))?|ставка\s+на\s+матч)\b"
        r"|\s*\|\s*|\.\s+(?=[🏒⚽])",
        title,
        maxsplit=1,
    )[0].strip(trim)
    if not event:
        return []

    recommendation = re.compile(
        r"(?i)^(?:прогноз(?: и ставка)?|ставка) на матч:\s*(?P<selection>.+?)\s+"
        r"(?:с\s+)?(?:коэффициент(?:ом)?|кф)\s*[:：]?\s*"
        r"(?P<odds>\d{1,2}(?:[.,]\d{1,4})?)\s*\.?$"
    )
    legs = []
    for line_index, line in enumerate(lines, 1):
        source_line = line.strip()
        match = recommendation.fullmatch(source_line)
        if not match:
            continue
        selection = match["selection"].strip(trim)
        odds = _decimal(match["odds"])
        if not selection or not odds:
            continue
        heading_evidence = {
            "source": "telegram_text_heading",
            "source_message_id": message_id,
            "text": heading,
        }
        pick_evidence = {
            "source": "telegram_text_recommendation",
            "source_message_id": message_id,
            "line_index": line_index,
            "text": source_line,
        }
        evidence = {
            "event": heading_evidence,
            "selection": pick_evidence,
            "odds": {**pick_evidence, "raw": match["odds"]},
        }
        if event_date:
            evidence["event_date"] = {**heading_evidence, "raw": raw_date[0]}
        if event_time:
            evidence["event_time_raw"] = {**heading_evidence, "raw": event_time}
        legs.append({
            "event": event,
            "participant": None,
            "competition": None,
            "market": "Прогноз из текста",
            "selection": selection,
            "odds": odds,
            "live": False,
            "event_date": event_date,
            "event_time_raw": event_time,
            "score_raw": None,
            "reported_status": None,
            "reported_status_marker": None,
            "stake": None,
            "possible_payout": None,
            "warnings": [],
            "evidence": evidence,
        })
    return legs if allow_multiple or len(legs) == 1 else []


def _ameneli_ocr_coupon_legs(
    ocr_blocks: Sequence[Mapping[str, Any]], message_id: int | str | None,
) -> list[dict[str, Any]]:
    """Extract distinct, X-closed bookmaker coupons from Ameneli OCR.

    The channel often publishes no coefficient in the caption and attaches one
    or more independent coupon cards. Restrict card starts to OCR lines ending
    in the close-button X so league tables and schedules cannot become picks.
    Reviewed training remains authoritative for prices OCR misreads or misses.
    """
    legs: list[dict[str, Any]] = []
    for block in ocr_blocks:
        raw_text = _text(block.get("text"))
        lines = raw_text.splitlines()
        starts: list[tuple[int, str]] = []
        for index, raw_line in enumerate(lines):
            if not re.search(r"(?i)\s+[xх]\s*$", raw_line):
                continue
            header = re.sub(r"(?i)\s+[xх]\s*$", "", raw_line).strip()
            header = re.sub(r"^[\s@©®(Я]+", "", header)
            header = re.sub(r"(?i)\bуз\b", "vs", header)
            header = re.sub(r"^\d{1,2}\s+(?=[A-Za-zА-Яа-яЁё])", "", header)
            compact_pair = re.fullmatch(r"(?P<left>[A-Za-z0-9.]{2,})-(?P<right>[A-Za-z0-9.]{2,})", header)
            if compact_pair:
                header = f"{compact_pair['left']} - {compact_pair['right']}"
            event = _pair_in_line(header)
            if event and _plausible_event_pair(event):
                starts.append((index, event))
        for start_index, (line_index, event) in enumerate(starts):
            stop = starts[start_index + 1][0] if start_index + 1 < len(starts) else len(lines)
            card_lines = lines[line_index + 1:stop]
            market_index = next((i for i, line in enumerate(card_lines) if re.search(
                r"(?i)\b(?:(?:money|мопеу)\s+line|handicap|special|total)\b", line
            )), None)
            if market_index is None:
                continue
            market_line = card_lines[market_index].strip()
            content_lines = card_lines[market_index + 1:]
            odds_hits: list[tuple[str, int, str]] = []
            for i, raw_line in enumerate(content_lines):
                if "USDT" in raw_line.upper() or re.search(r"(?i)\b(?:max|мах)\s*bet\b|\bpayout\b|\bstake\b", raw_line):
                    continue
                for match in re.finditer(r"(?<![\d.])(?P<price>\d{1,3}[.,]\d{2,3})(?!\d)", raw_line):
                    odds_hits.append((match["price"], i, raw_line))
            odds = _decimal(odds_hits[0][0]) if len(odds_hits) == 1 else None
            selected_line = None
            for raw_line in content_lines:
                line = raw_line.strip()
                if not line or "USDT" in line.upper() or re.search(r"(?i)\b(?:max|мах)\s*bet\b|\bpayout\b|\bstake\b", line):
                    continue
                if re.fullmatch(r"(?i)(?:stake|win|yes|no|payout|cs2|singapore|pgl(?:\s+major)?|blast\s+rivals)", line):
                    continue
                selected_line = re.sub(r"(?<![\d.])\d{1,3}[.,]\d{2,3}(?!\d)", "", line)
                selected_line = re.sub(r"\s*[|｜]\s*$", "", selected_line).strip(" []|｜")
                if selected_line:
                    break
            if not selected_line:
                continue
            media_sha = block.get("media_sha")
            evidence = {
                "source": "ameneli_bookmaker_coupon_ocr",
                "source_message_id": message_id,
                "media_sha": media_sha,
                "text": raw_text,
                "raw": selected_line,
            }
            leg = {
                "event": event, "participant": None, "competition": None,
                "market": market_line, "selection": selected_line, "odds": odds,
                "alternate_odds": None, "live": False, "event_date": None,
                "event_time_raw": None, "score_raw": None,
                "reported_status": None, "reported_status_marker": None,
                "stake": None, "possible_payout": None,
                "warnings": [] if odds else ["coupon coefficient not uniquely read from OCR"],
                "evidence": {
                    "event": dict(evidence), "market": {**evidence, "raw": market_line},
                    "selection": dict(evidence),
                    **({"odds": {**evidence, "raw": odds_hits[0][0]}} if odds else {}),
                },
            }
            legs.append(leg)
    return legs


def ameneli_bets_legs(
    text: str,
    message_id: int | str | None,
    ocr_blocks: Sequence[Mapping[str, Any]] = (),
) -> list[dict[str, Any]]:
    """Read Ameneli's flag-decorated event headers and one explicit pick per event.

    This profile intentionally consumes a header once. That prevents a missing
    or unrecognized header from silently reusing the previous event for the next
    pick. Dates are copied only from explicit date labels or a matching OCR slip.
    """
    event: str | None = None
    event_evidence: dict[str, Any] | None = None
    event_date: str | None = None
    date_evidence: dict[str, Any] | None = None
    legs: list[dict[str, Any]] = []

    pick_pattern = re.compile(
        r"^\s*(?:➡️|•)\s*(?P<selection>.+?)\s+за\s+"
        r"(?P<odds>\d{1,3}[.,]\d{1,3})(?P<tail>.*?)\s*$",
        re.IGNORECASE,
    )
    date_pattern = re.compile(r"(?<!\d)(?P<day>\d{1,2})\.(?P<month>\d{1,2})(?!\d)")
    iso_date_pattern = re.compile(r"(?<!\d)(20\d{2}-\d{2}-\d{2})(?!\d)")

    for line_index, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        date_match = date_pattern.search(line) if re.search(r"🗓|дата", line, re.IGNORECASE) else None
        if date_match:
            day, month = int(date_match["day"]), int(date_match["month"])
            try:
                date(2000, month, day)  # validate without inventing the year
            except ValueError:
                event_date = None
                date_evidence = None
            else:
                event_date = date_match[0]
                date_evidence = {
                    "source": "telegram_text_date_heading",
                    "source_message_id": message_id,
                    "line_index": line_index,
                    "text": raw_line,
                    "raw": date_match[0],
                }
            event = None
            event_evidence = None
            continue

        # Strip decorative flags/emojis, then require the entire line to be a
        # two-team header. A lone separator in commentary is not enough.
        normalized_header = re.sub(r"[^\w\s.'’()&+–—-]", " ", line, flags=re.UNICODE)
        normalized_header = re.sub(r"\s+и\s+", " - ", normalized_header, flags=re.IGNORECASE)
        normalized_header = re.sub(r"\s*[–—-]\s*", " - ", normalized_header)
        normalized_header = re.sub(r"\s+", " ", normalized_header).strip()
        # A trailing parenthesis can be an author-supplied team alias, as in
        # "Liquid — BC.Game (во многих БК GOSH)". Keep it in evidence but do
        # not let it invalidate the actual two-team header.
        pair_header = re.sub(r"\s*\([^()]*\)\s*$", "", normalized_header).strip()
        pair = _pair_in_line(pair_header)
        has_flag_decoration = (
            "🏴" in raw_line or "🌎" in raw_line
            or any(0x1F1E6 <= ord(char) <= 0x1F1FF for char in raw_line)
        )
        short_unflagged_pair = pair and all(len(team.split()) <= 2 for team in pair.split(" - ", 1))
        if (
            pair and pair_header.casefold() == pair.casefold()
            and _plausible_event_pair(pair)
            and (has_flag_decoration or short_unflagged_pair)
        ):
            event = pair
            event_evidence = {
                "source": "telegram_text_event_heading",
                "source_message_id": message_id,
                "line_index": line_index,
                "text": raw_line,
                "raw": raw_line,
            }
            continue

        pick = pick_pattern.fullmatch(line)
        if not pick:
            continue
        selection = pick["selection"].strip(" .,:|—–-")
        odds = _decimal(pick["odds"])
        if not selection or not odds:
            continue

        status = parse_outcome_line(line)
        status_value = status["reported_status"]
        tail = pick["tail"]
        alternate = None
        alt_match = re.search(r"👩‍✈\ufe0f?\s*(\d{1,3}[.,]\d{1,3})", tail)
        if alt_match:
            alternate = _decimal(alt_match[1])

        evidence: dict[str, Any] = {
            "event": event_evidence,
            "selection": {
                "source": "telegram_text_pick_line",
                "source_message_id": message_id,
                "line_index": line_index,
                "text": raw_line,
                "raw": selection,
            },
            "odds": {
                "source": "telegram_text_pick_line",
                "source_message_id": message_id,
                "line_index": line_index,
                "text": raw_line,
                "raw": pick["odds"],
            },
        }
        if event_date and date_evidence:
            evidence["event_date"] = date_evidence
        if status_value:
            evidence["status"] = {
                "source": "telegram_text_pick_line",
                "source_message_id": message_id,
                "line_index": line_index,
                "text": raw_line,
                "raw": status["evidence"],
            }
        if alt_match:
            evidence["alternate_odds"] = {
                "source": "telegram_text_pick_line",
                "source_message_id": message_id,
                "line_index": line_index,
                "text": raw_line,
                "raw": alt_match[1],
            }
        legs.append({
            "event": event,
            "participant": None,
            "competition": None,
            "market": selection,
            "selection": selection,
            "odds": odds,
            "alternate_odds": alternate,
            "live": False,
            "event_date": event_date,
            "event_time_raw": None,
            "score_raw": None,
            "reported_status": status_value,
            "reported_status_marker": "✅" if status_value == "WIN" else "❌" if status_value == "LOSS" else None,
            "stake": None,
            "possible_payout": None,
            "warnings": [],
            "evidence": evidence,
        })
        # A new pick must have its own event heading. Keep the date group only.
        event = None
        event_evidence = None

    # The channel's reviewed rule permits a repeated identical marker sequence
    # on a one-pick post (for example five crosses) to mean one LOSS.
    if len(legs) == 1 and legs[0]["reported_status"] is None:
        outcomes = parse_outcome_lines(text)
        if outcomes and all(item["reported_status"] == "LOSS" for item in outcomes):
            legs[0]["reported_status"] = "LOSS"
            legs[0]["reported_status_marker"] = "❌"
            legs[0]["evidence"]["status"] = {
                "source": "telegram_text_outcome_sequence",
                "source_message_id": message_id,
                "line_index": outcomes[0]["line_index"],
                "text": outcomes[0]["text"],
                "raw": [item["text"] for item in outcomes],
            }

    # A date from an attached bookmaker slip is accepted only when it is the
    # sole explicit ISO date and the OCR repeats at least one team name.
    for leg in legs:
        if leg["event_date"] or not leg["event"]:
            continue
        teams = [re.sub(r"[^a-zа-я0-9]", "", part.casefold()) for part in leg["event"].split(" - ")]
        for block in ocr_blocks:
            ocr_text = _text(block.get("text"))
            dates = iso_date_pattern.findall(ocr_text)
            if len(set(dates)) != 1:
                continue
            normalized_ocr = re.sub(r"[^a-zа-я0-9]", "", ocr_text.casefold())
            if not any(len(team) >= 4 and team in normalized_ocr for team in teams):
                continue
            raw_date = dates[0]
            try:
                date.fromisoformat(raw_date)
            except ValueError:
                continue
            leg["event_date"] = raw_date
            leg["evidence"]["event_date"] = {
                "source": "ocr_matching_bookmaker_event",
                "source_message_id": message_id,
                "media_sha": block.get("media_sha"),
                "text": ocr_text,
                "raw": raw_date,
            }
            break

    # When the caption has no coefficient-backed pick lines, parse attached
    # bookmaker coupons as separate singles. Text picks remain authoritative
    # and league-table OCR is deliberately ignored by the X-closed-card parser.
    if not legs and ocr_blocks:
        legs = _ameneli_ocr_coupon_legs(ocr_blocks, message_id)

    return legs


def _parovoz_slip_legs(sources: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Parse the two reviewed Parovoz bookmaker-slip OCR layouts."""
    result: list[dict[str, Any]] = []
    for source in sources:
        if source.get("source") != "ocr":
            continue
        lines = source.get("text", "").splitlines()
        winner_lines = [
            (i, re.match(r"(?i)^\s*победитель\s*[-:]\s*(.+?)\s*$", line))
            for i, line in enumerate(lines)
        ]
        winner_lines = [(i, match) for i, match in winner_lines if match]
        if winner_lines:
            for index, match in winner_lines:
                prior = [line.strip() for line in lines[:index] if line.strip()]
                if len(prior) < 2:
                    continue
                left, right = prior[-2:]
                result.append({
                    "event": f"{left} — {right}",
                    "participant": None,
                    "competition": None,
                    "market": "Победитель",
                    "selection": f"Победитель — {match.group(1).strip()}",
                    "odds": None,
                    "live": False,
                    "event_time_raw": None,
                    "score_raw": None,
                    "reported_status": None,
                    "reported_status_marker": None,
                    "stake": None,
                    "possible_payout": None,
                    "evidence": {
                        "event": {"source": "ocr", "media_sha": source.get("media_sha"), "text": f"{left} — {right}"},
                        "market": {"source": "ocr", "media_sha": source.get("media_sha"), "line_index": index + 1, "text": lines[index]},
                    },
                    "warnings": ["individual odds not shown in OCR"],
                })
            if result:
                continue

        for index, line in enumerate(lines):
            event = _pair_in_line(line)
            if not event or not _plausible_event_pair(event):
                continue
            previous = index - 1
            while previous >= 0 and not lines[previous].strip():
                previous -= 1
            if previous < 0:
                continue
            raw_market = lines[previous].strip()
            odds_match = re.search(r"(?<!\d)(\d{1,3}[.,]\d{1,3})\s*$", raw_market)
            odds = _decimal(odds_match.group(1)) if odds_match else None
            market_text = raw_market[:odds_match.start()].strip() if odds_match else raw_market
            market = selection = None
            if re.match(r"(?i)^фора\s*[12]?\b", market_text):
                market, selection = "Фора", market_text
            elif re.match(r"(?i)^(?:поб(?:едитель|еда)?|поб)\s*[12]\b", market_text):
                market, selection = "Победитель", re.sub(r"(?i)^поб(?:едитель|еда)?\s*", "Победа ", market_text)
            elif re.match(r"(?i)^каждая\s+команда\s+больше\s+\d+(?:[.,]\d+)?", market_text):
                market, selection = "Каждая команда забьёт", market_text
            elif re.match(r"(?i)^(?:>|больше)\s*\d+(?:[.,]\d+)?", market_text):
                threshold = re.search(r"\d+(?:[.,]\d+)?", market_text)
                market, selection = "Тотал", f"Больше {threshold.group(0)}" if threshold else None
            warnings = [] if selection else ["market/selection not normalized from OCR"]
            result.append({
                "event": event,
                "participant": None,
                "competition": None,
                "market": market,
                "selection": selection,
                "odds": odds,
                "live": False,
                "event_time_raw": None,
                "score_raw": None,
                "reported_status": None,
                "reported_status_marker": None,
                "stake": None,
                "possible_payout": None,
                "evidence": {
                    "event": {"source": "ocr", "media_sha": source.get("media_sha"), "line_index": index + 1, "text": line},
                    "market": {"source": "ocr", "media_sha": source.get("media_sha"), "line_index": previous + 1, "text": raw_market},
                    **({"odds": {"source": "ocr", "media_sha": source.get("media_sha"), "line_index": previous + 1, "text": raw_market, "raw": odds_match.group(1)}} if odds_match else {}),
                },
                "warnings": warnings,
            })
    return result


def _parovoz_total_odds(sources: Sequence[Mapping[str, Any]]) -> str | None:
    explicit = re.compile(
        rf"(?i)(?:общий\s+(?:коэфф(?:ициент)?|кэф)|коэфф(?:ициент)?\s+экспресса|итоговый\s+(?:коэфф(?:ициент)?|кэф))\s*[:：-]?\s*({_ODDS})"
    )
    for source in sources:
        if source.get("source") != "ocr":
            continue
        for line in source.get("text", "").splitlines():
            match = explicit.search(line)
            if match:
                return _decimal(match.group(1))
            if re.search(r"(?:→|->|>)", line):
                receipt_total = re.fullmatch(
                    r"\s*\d[\d \u00a0]*(?:→|->|>)\s*\d[\d \u00a0]*\s+(\d{1,3}[.,]\d{2,3})\s*",
                    line,
                )
                if receipt_total:
                    return _decimal(receipt_total.group(1))
    return None


def parse_message(
    message: Mapping[str, Any],
    *,
    source_chat_id: int | str | None = None,
    source_label: str | None = None,
    source_revision_id: int | str | None = None,
    ocr_blocks: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Extract conservative bet candidates without mutating the source message.

    Each OCR block should provide text and may include media_sha, engine, version,
    and confidence. The caller supplies archive identifiers that are not part of
    Telethon's serialized Message object.
    """
    body = _text(message.get("message")) or _text(message.get("text"))
    channel_rule = get_channel_rule(source_label or source_chat_id)
    if channel_rule.get("excluded_from_processing"):
        return {
            "source_chat_id": source_chat_id,
            "source_message_id": message.get("id"),
            "source_revision_id": source_revision_id,
            "channel_rule_profile": "excluded_from_processing",
            "record_type": "excluded",
            "legs": [],
            "stake": None,
            "possible_payout": None,
            "total_odds": None,
            "reported_status": "unknown",
            "reported_outcomes": [],
            "telegram_references": [],
            "warnings": ["Source is excluded from collection, parsing, and review by project rule."],
        }
    parser_profile = str(channel_rule.get("parser_profile") or "")
    telegram_references = _telegram_post_references(body)
    body_outcomes = parse_outcome_lines(body)
    sources = _source_texts(message, ocr_blocks)
    all_text = "\n".join(source["text"] for source in sources)
    legs = [leg for source in sources for leg in _extract_legs(source)]
    ameneli_profile = parser_profile == "ameneli_bets"
    if ameneli_profile:
        legs = ameneli_bets_legs(body, message.get("id"), ocr_blocks)
    if parser_profile == "parovoz_podzemskiy":
        profiled_legs = _parovoz_slip_legs(sources)
        if profiled_legs:
            legs = profiled_legs
    prognozysegodnya_profile = parser_profile == "prognozysegodnya_match_date"
    if prognozysegodnya_profile:
        legs = prognozysegodnya_legs(body, message.get("id"))
    warnings: list[str] = []

    fields: dict[str, Any] = {}
    for field, pattern in (
        ("stake", _STAKE_LABEL),
        ("possible_payout", _PAYOUT_LABEL),
        ("total_odds", _TOTAL_ODDS),
    ):
        candidates = [item for source in sources for item in _values(pattern, source["text"], source, field)]
        selected = _select_field(candidates, field, warnings)
        fields[field] = selected["value"] if selected else None
        if selected:
            fields.setdefault("evidence", {})[field] = selected

    receipt_values = _receipt_layout_values(sources)
    for field, item in receipt_values.items():
        fields[field] = item["value"]
        fields.setdefault("evidence", {})[field] = item

    # Receipt screenshots often show stake -> potential return without labels.
    if fields["stake"] is None or fields["possible_payout"] is None:
        arrow = re.search(rf"(?<!\d)({_NUMBER})\s*(?:→|[-–—]|>)\s*({_NUMBER})(?!\d)", all_text)
        if arrow:
            if fields["stake"] is None:
                fields["stake"] = _decimal(arrow.group(1))
            if fields["possible_payout"] is None:
                fields["possible_payout"] = _decimal(arrow.group(2))
            fields.setdefault("evidence", {})["stake_payout_arrow"] = arrow.group(0)

    # Text-list entries commonly end in an amount with a currency suffix.
    if fields["stake"] is None:
        currency_candidates = [
            item for source in sources for item in _values(_CURRENCY_AMOUNT, source["text"], source, "stake")
            if not _PAYOUT_LABEL.search(item.get("line", ""))
        ]
        selected = _select_field(currency_candidates, "stake", warnings)
        if selected:
            fields["stake"] = selected["value"]
            fields.setdefault("evidence", {})["stake"] = selected

    # A single OCR ticket sometimes shows its stake as an unlabeled integer
    # between the selection and an explicitly labeled coefficient. Accept it
    # only when that layout yields exactly one plausible amount.
    if fields["stake"] is None and len(legs) == 1:
        for source in sources:
            if source["source"] != "ocr":
                continue
            lines = source["text"].splitlines()
            markets = _market_lines(lines)
            if len(markets) != 1:
                continue
            market_index = markets[0][0]
            odds_index = next(
                (i for i in range(market_index + 1, len(lines))
                 if _EXPLICIT_KF.search(lines[i]) and not _TOTAL_ODDS.search(lines[i])),
                None,
            )
            if odds_index is None:
                continue
            amounts = []
            for i in range(market_index + 1, odds_index):
                raw = lines[i].strip()
                if not re.fullmatch(r"(?:\d{1,3}(?:[ \u00a0]\d{3})+|\d{3,6})", raw):
                    continue
                amount = _decimal(raw)
                if amount is not None and 100 <= float(amount) <= 1000000:
                    amounts.append((i, raw))
            if len(amounts) == 1:
                i, raw = amounts[0]
                fields["stake"] = _decimal(raw)
                fields.setdefault("evidence", {})["stake"] = {
                    "source": source["source"],
                    "media_sha": source.get("media_sha"),
                    "line_index": i + 1,
                    "text": lines[i],
                    "raw": raw,
                }
                break

    record_type = _classify(all_text, legs)
    parovoz_profile = parser_profile == "parovoz_podzemskiy"
    bigwta_profile = parser_profile == "bigwta"
    if ameneli_profile:
        # These posts are pick lists/cards even though they include settled
        # author markers; do not reclassify them as result recaps.
        record_type = (
            "text_list" if len(legs) > 1
            else "tip_card" if legs
            else "commentary" if all_text.strip()
            else "unknown"
        )
    if ameneli_profile:
        # Ameneli explicitly excludes author stakes and payouts from capture,
        # even when amount-like text appears in an OCR block.
        fields["stake"] = None
        fields["possible_payout"] = None
        fields.get("evidence", {}).pop("stake", None)
        fields.get("evidence", {}).pop("possible_payout", None)
        fields.get("evidence", {}).pop("stake_payout_arrow", None)
        for leg in legs:
            leg["stake"] = None
            leg["possible_payout"] = None
            (leg.get("evidence") or {}).pop("stake", None)
            (leg.get("evidence") or {}).pop("possible_payout", None)
    if parovoz_profile:
        fields["stake"] = None
        fields["possible_payout"] = None
        fields.get("evidence", {}).pop("stake", None)
        fields.get("evidence", {}).pop("possible_payout", None)
        fields.get("evidence", {}).pop("stake_payout_arrow", None)
        total_odds = _parovoz_total_odds(sources)
        if total_odds is not None:
            fields["total_odds"] = total_odds
        for leg in legs:
            leg["stake"] = None
            leg["possible_payout"] = None
            (leg.get("evidence") or {}).pop("stake", None)
            (leg.get("evidence") or {}).pop("possible_payout", None)
        if re.search(r"(?i)\bэкспресс\b", all_text):
            record_type = "bookmaker_slip"
    if len(legs) == 1:
        leg = legs[0]
        for field in ("stake", "possible_payout"):
            if not leg.get(field) and fields.get(field):
                leg[field] = fields[field]
                evidence = fields.get("evidence", {}).get(field)
                if evidence:
                    leg.setdefault("evidence", {})[field] = evidence
        if not leg.get("odds") and "total_odds" in receipt_values:
            item = receipt_values["total_odds"]
            leg["odds"] = item["value"]
            leg.setdefault("evidence", {})["odds"] = item
    if telegram_references and body_outcomes and not _market_lines(body.splitlines()):
        record_type = "outcome_recap"
    ocr_metadata = [
        {key: source.get(key) for key in ("media_sha", "ocr_engine", "ocr_version", "confidence")}
        for source in sources if source["source"] == "ocr"
    ]
    reported_outcomes = _outcome_lines(sources)
    leg_statuses = [leg["reported_status"] for leg in legs]
    message_status = (
        leg_statuses[0]
        if leg_statuses
        and leg_statuses[0] in ("WIN", "REFUND", "LOSS")
        and all(status == leg_statuses[0] for status in leg_statuses)
        else "unknown"
    )
    if bigwta_profile:
        # BIG WTA often appends emoji to a pre-match tip; outcomes must come
        # only from a separately reviewed recap, never from that footer.
        fields["stake"] = None
        fields["possible_payout"] = None
        fields.get("evidence", {}).pop("stake", None)
        fields.get("evidence", {}).pop("possible_payout", None)
        fields.get("evidence", {}).pop("stake_payout_arrow", None)
        for leg in legs:
            leg["stake"] = None
            leg["possible_payout"] = None
            leg["reported_status"] = "unknown"
            leg["reported_status_marker"] = None
            (leg.get("evidence") or {}).pop("stake", None)
            (leg.get("evidence") or {}).pop("possible_payout", None)
            (leg.get("evidence") or {}).pop("status", None)
        message_status = "unknown"
        reported_outcomes = []
    if prognozysegodnya_profile:
        record_type = "tip_card" if legs else ("recap" if body.strip() else "unknown")
        message_status = None
        reported_outcomes = []
        fields = {}
        warnings = []
        for leg in legs:
            leg["stake"] = None
            leg["possible_payout"] = None
            for field in ("stake", "possible_payout"):
                leg["evidence"].pop(field, None)
    if parovoz_profile and message_status == "unknown":
        message_status = None
    result = {
        "source_chat_id": source_chat_id,
        "source_message_id": message.get("id"),
        "source_revision_id": source_revision_id,
        "channel_rule_profile": parser_profile or None,
        "record_type": record_type,
        "legs": legs,
        "stake": fields.get("stake"),
        "possible_payout": fields.get("possible_payout"),
        "total_odds": fields.get("total_odds"),
        "bookmaker": _bookmaker(all_text),
        "cashout_offer": bool(_CASHOUT_OFFER.search(all_text)),
        "reported_status": message_status,
        "reported_status_marker": {"WIN": "✅", "REFUND": "♻️", "LOSS": "❌"}.get(message_status),
        "reported_outcomes": reported_outcomes,
        "telegram_references": telegram_references,
        "evidence": fields.get("evidence", {}),
        "ocr": ocr_metadata,
        "warnings": warnings,
    }
    if parovoz_profile:
        result["ticket_structure"] = "express" if record_type == "bookmaker_slip" else None
        trigger_phrases = channel_rule.get("express_single_override", {}).get("trigger_phrases", [])
        explicit_singles = any(str(phrase).casefold() in body.casefold() for phrase in trigger_phrases)
        if explicit_singles and record_type == "bookmaker_slip" and legs:
            result["express_singles"] = [
                {
                    "source_message_id": message.get("id"),
                    "record_type": "single",
                    "ticket_structure": "single",
                    "express_parent_message_id": message.get("id"),
                    "express_leg_index": index + 1,
                    "event": leg.get("event"),
                    "participant": leg.get("participant"),
                    "market": leg.get("market"),
                    "selection": leg.get("selection"),
                    "odds": leg.get("odds"),
                    "reported_status": leg.get("reported_status"),
                    "reported_status_marker": leg.get("reported_status_marker"),
                    "warnings": list(leg.get("warnings") or []),
                }
                for index, leg in enumerate(legs)
            ]
    return result

