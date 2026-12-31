#!/usr/bin/env python3
"""Extract transaction date/time from receipt OCR without inventing a timezone."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

WEEKDAYS = {name: number for number, name in enumerate(('mon','tue','wed','thu','fri','sat','sun'))}
WEEKDAY_RE = re.compile(r"\b(?:Mon(?:day)?|Tue(?:sday)?|Wed(?:nesday)?|Thu(?:rsday)?|Fri(?:day)?|Sat(?:urday)?|Sun(?:day)?)\b", re.I)

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

MONTH_NAME_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\s+(\d{1,2})(?:,\s*|\s+)(20\d{2})(?:(?:,\s*|\s+)(\d{1,2}):(\d{2})(?::(\d{2}))?(?:\s*([AP]\.?\s*M\.?))?)?\b",
    re.I,
)
YMD_RE = re.compile(r"(?<!\d)(20\d{2})\s*[-/.]\s*(\d{1,2})\s*[-/.]\s*(\d{1,2})(?:[ T-]+(\d{1,2})\s*:\s*(\d{2})(?:\s*:\s*(\d{2}))?)?(?!\d)")
MDY_RE = re.compile(
    r"(?<![\d.$])(\d{1,2})\s*[-/.]\s*(\d{1,2})\s*"
    r"(?:[-/.]\s*|[,;]\s*['’]?\s*)['’]?(20\d{2}|\d{2})"
    r"(?:\s+(\d{1,2})\s*:\s*(\d{2})(?:\s*:\s*(\d{2}))?(?:\s*([AP]\.?\s*M\.?))?)?(?!\d)", re.I
)
YMD2_RE = re.compile(
    r"\b(\d{2})/\s*(\d{1,2})(?:\s*[,']\s*/?\s*[,']?\s*|\s*/\s*[,']?\s*|\s+)"
    r"(\d{1,2})(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\b"
)


def _iso(year: int, month: int, day: int, hour: int = 0, minute: int = 0, second: int = 0, has_time: bool = False) -> Optional[str]:
    try:
        value = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    return value.isoformat(timespec="seconds") if has_time else value.date().isoformat()


def _hour_12_to_24(hour: int, ampm: Optional[str]) -> int:
    if not ampm:
        return hour
    if hour < 1 or hour > 12:
        return hour
    if re.sub(r'[^A-Z]', '', ampm.upper()) == "AM":
        return 0 if hour == 12 else hour
    return 12 if hour == 12 else hour + 12


# Date purpose is independent of merchant, source filename and document ID.
# Explicit purchase/invoice dates outrank service completion; payment dates are
# a fallback. Print, delivery, policy and other document metadata are excluded.
DATE_PURPOSE_RE = re.compile(r"""
    (?P<transaction>\b(?:(?:transaction|purchase|sale|invoice|order)\s+date(?:/time)?
        |date\s+of\s+(?:purchase|sale|invoice|order)|purchased\s+on)\b)
  | (?P<completion>\b(?:(?:work|service)\s+completed|(?:completion|service)\s+date)\b)
  | (?P<payment>\b(?:payment\s+date|cashier\s+date|date\s+paid|paid\s+on|date(?:/?time)?(?=\s*[:;]?\s*(?:\d|$)))\b)
  | (?P<metadata>\b(?:(?:date|time)\s*(?:printed|reprinted|generated|downloaded|exported)
        |(?:print(?:ed)?|reprint(?:ed)?|generated|downloaded|exported)(?:\s*(?:date|time|on|at)|(?=\s*[:#0-9])|(?=\s*$))
        |due(?:\s+date)?|delivery(?:\s+date)?|shipped(?:\s+on)?|ship\s+date
        |date\s+promised|promised(?:\s+(?:date|on))?
        |effective|polic(?:y|ies)|expires?|expiry|expiration|clearance|warranty
        |respond\s+by
        |(?:contest|promotion|offer)\s+(?:ends?|closes?|ending|deadline)|vehicle\s+received)\b)
""", re.I | re.X | re.M)
DAY_MONTH_NAME_RE = re.compile(
    r"\b(\d{1,2})[- ](Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)[- ,]+(20\d{2})"
    r"(?:\s+(\d{1,2}):(\d{2})(?::(\d{2}))?)?\b", re.I)
EMBEDDED_YMD_RE = re.compile(r"(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])")


def allows_filename_date(text: str) -> bool:
    """Do not mask missing/conflicting labeled dates with a filename guess."""
    return DATE_PURPOSE_RE.search(text) is None and not transaction_datetime_evidence(text)


def _checkout_time_rank(lines, index):
    """Identify printed checkout/payment roles from bounded POS context."""
    line=lines[index]
    before='\n'.join(lines[max(0,index-3):index])
    after='\n'.join(lines[index+1:index+4])
    if (re.search(r'\btransaction\s*[:#]?\s*\d+',before+'\n'+line,re.I)
            and re.search(r'\b(?:register|caisse)\b',after,re.I)):
        return 0
    if not re.search(r'\d{1,2}:\d{2}',line):
        return None
    numeric_pos=bool(re.match(r'^\s*(?:\d+\s+){3}(?=\d{1,2}[/.-])',line))
    if ((re.search(r'\b(?:register|caisse)\b',before,re.I)
         and re.search(r'\b(?:ticket|cashier|salesperson)\b',after,re.I))
            or (re.search(r'\blane\s*\d',line,re.I)
                and re.search(r'\b(?:inv|invoice|trs|transaction)\s*#',after,re.I))
            or (numeric_pos and re.search(r'\b(?:sale\s+cashier|customer\s+copy)\b',after,re.I))):
        return 0
    if ((re.search(r'\bapproved\b.*\b(?:purchase|sale)\b',before,re.I)
         and re.search(r'\bamount\s*[:;]?\s*(?:CAD\s*)?\$?\s*\d+[.,]\d{2}',before,re.I))
            or (re.search(r'\bapplication\s+label\b',before,re.I)
                and re.match(r'\s*approved\b',after,re.I))):
        return 2
    return None


def _purpose_segments(text):
    pending = None
    promotion = False
    ranks = {'transaction': 0, 'completion': 1, 'payment': 2, 'metadata': -1}
    # Browser print headers pair a leading timestamp with a URL/page footer.
    # This is document creation metadata, even when the word "printed" is absent.
    browser_print = bool(re.search(r'https?://[^\n]+(?:\s+\d+\s*/\s*\d+)?', text, re.I))
    print_header = re.compile(
        r"^\s*\d{1,2}/\d{1,2}/(?:\d{4}|\d{2}),\s*\d{1,2}:\d{2}\s*[AP]M(?:\s+.*)?$", re.I,
    )
    lines = text.splitlines()
    email_dates=set()
    if all(re.search(r'^'+label+r':',text,re.I|re.M) for label in ('From','Subject','To')):
        started=False
        for index,row in enumerate(lines[:16]):
            if re.match(r'^(?:From|Subject|To|Date):',row,re.I):
                started=True
                if re.match(r'^Date:',row,re.I):email_dates.add(index)
            elif started and row.strip() and not re.fullmatch(r'[^\s@]+@[^\s@]+',row.strip()):
                break
    consumed_labels = set()
    for line_number, line in enumerate(lines):
        if line_number in email_dates:
            continue
        if line_number in consumed_labels:
            continue
        if browser_print and print_header.fullmatch(line):
            continue
        if not line.strip():
            continue
        labels = list(DATE_PURPOSE_RE.finditer(line))
        checkout_rank = _checkout_time_rank(lines, line_number)
        # Contest terms span several OCR rows; a damaged "ends" on a later
        # row must not turn the closing date into an unlabeled purchase date.
        if re.search(r'\b(?:contest|sweepstakes)\b', line, re.I) and re.search(
                r'\b(?:rules?|website|prizes?|enter|entry|ends?|closes?)\b', line, re.I):
            promotion = True
        if promotion:
            pos_labels=set(re.findall(r'\b(ST|OP|TE|TR)\s*#\s*\d+',line,re.I))
            if (any(label.lastgroup in {'transaction', 'completion', 'payment'} for label in labels)
                    or len({value.upper() for value in pos_labels})>=3):
                promotion = False
            else:
                pending = None
                continue
        # Column OCR can emit a date-only value immediately before its label.
        # Require an entire date row and an adjacent label-only row; never
        # borrow a purpose across arbitrary receipt text or a numeric ID.
        if not labels and pending is None and line_number + 1 < len(lines) and any(
                pattern.fullmatch(line.strip()) for pattern in
                (MONTH_NAME_RE, YMD_RE, MDY_RE, YMD2_RE, DAY_MONTH_NAME_RE)):
            following = lines[line_number + 1]
            next_labels = list(DATE_PURPOSE_RE.finditer(following))
            if len(next_labels) == 1:
                label = next_labels[0]
                if not following[:label.start()].strip() and not following[label.end():].strip(' :;#\t'):
                    yield ranks[label.lastgroup], line_number, line
                    consumed_labels.add(line_number + 1)
                    pending = None
                    continue
        if not labels:
            yield pending if pending is not None else (checkout_rank if checkout_rank is not None else 3), line_number, line
            pending = pending if pending == -1 and re.fullmatch(r'[A-Z]{1,3}|\d{1,3}',line.strip()) else None
            continue
        pending = None
        yield 3, line_number, line[:labels[0].start()]
        for i, label in enumerate(labels):
            value = line[label.end():labels[i+1].start() if i+1 < len(labels) else len(line)]
            rank = ranks[label.lastgroup]
            if label.lastgroup == 'payment' and checkout_rank == 0:
                rank = 0
            yield rank, line_number, value
            if i == len(labels)-1 and not re.sub(r'^(?:on|at)\b','',value.strip(' :#=-\t'),flags=re.I).strip(' :#=-\t'):
                pending = rank


def _date_candidates(text, *, labeled=False):
    full_date_spans = []
    for m in MONTH_NAME_RE.finditer(text):
        hour = _hour_12_to_24(int(m.group(4) or 0), m.group(7))
        value = _iso(int(m.group(3)), MONTHS[m.group(1)[:3].lower()], int(m.group(2)),
                     hour, int(m.group(5) or 0), int(m.group(6) or 0), has_time=m.group(4) is not None)
        if value:
            yield 0, m.start(), value
    for m in YMD_RE.finditer(text):
        value = _iso(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                     int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0), m.group(4) is not None)
        if value:
            full_date_spans.append(m.span())
            yield 1, m.start(), value
    for m in MDY_RE.finditer(text):
        if any(start < m.end() and m.start() < end for start,end in full_date_spans):
            continue
        first = text[m.end(1):m.start(2)].strip()
        second = text[m.end(2):m.start(3)].strip().strip("'’").strip()
        if second in {'-', '/', '.'} and first != second:
            continue
        year = int(m.group(3))
        value = _iso(year + 2000 if year < 100 else year, int(m.group(1)), int(m.group(2)),
                     _hour_12_to_24(int(m.group(4) or 0), m.group(7)), int(m.group(5) or 0), int(m.group(6) or 0), m.group(4) is not None)
        values = [value] if value else []
        # A day greater than twelve establishes day-first order. Hyphenated
        # dates with both fields <=12 are genuinely ambiguous: retain both
        # readings rather than silently choosing a month. Existing slash-MDY
        # inputs keep their convention unless that ordering is impossible.
        if (value is None and (len(m.group(3))==4 or m.group(7))) or first == second == '-':
            day_first = _iso(year + 2000 if year < 100 else year, int(m.group(2)), int(m.group(1)),
                _hour_12_to_24(int(m.group(4) or 0), m.group(7)), int(m.group(5) or 0), int(m.group(6) or 0), m.group(4) is not None)
            if day_first and day_first not in values:
                values.append(day_first)
        if values:
            full_date_spans.append(m.span())
        for reading in values:
            yield 2, m.start(), reading
    if labeled or re.search(r'date|time|operator|approved|acct|card|reference|transaction', text, re.I):
        for m in YMD2_RE.finditer(text):
            if any(start < m.end() and m.start() < end for start, end in full_date_spans):
                continue
            value = _iso(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)),
                         int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0), m.group(4) is not None)
            if value:
                yield 3, m.start(), value
    for m in DAY_MONTH_NAME_RE.finditer(text):
        value = _iso(int(m.group(3)), MONTHS[m.group(2)[:3].lower()], int(m.group(1)),
                     int(m.group(4) or 0), int(m.group(5) or 0), int(m.group(6) or 0), m.group(4) is not None)
        if value:
            yield 4, m.start(), value
    for digits in re.finditer(r'\d{14,}', text):
        for m in EMBEDDED_YMD_RE.finditer(digits.group()):
            value = _iso(*(int(m.group(i)) for i in (1, 2, 3)))
            if value:
                yield 5, digits.start()+m.start(), value


def _with_labeled_time(value: str, line_number: int, lines: list[str], *, time_sources=None, time_details=None) -> str:
    """Join a date to an explicit time on its own or an adjacent time-only row."""
    if 'T' in value:
        return value
    label = r'(?:auth(?:orization)?\s+)?(?:time(?:/heure)?|heure(?:/time)?)'
    clock = r'(\d{1,2}):\s*(\d{2})(?::\s*(\d{2}))?\s*([AP]\.?\s*M\.?)?'
    time_re = re.compile(r'\b'+label+r'\s*[:;]*\s*'+clock+r'\b', re.I)
    clock_re = re.compile(clock, re.I)
    label_re = re.compile(label+r'\s*[:;]*', re.I)
    register_re = re.compile(r'^\s*(?:register|caisse)(?:/(?:register|caisse))?\s*[:;]', re.I)
    readings={}
    # Terminal OCR can place response/auth rows between DATE and TIME. Cross
    # only recognized terminal rows, with a four-row bound in each direction.
    indexes = [line_number]
    for direction in (1, -1):
        for distance in range(1, 5):
            index = line_number + direction * distance
            if not 0 <= index < len(lines):
                break
            row = lines[index].strip()
            if time_re.fullmatch(row) or (register_re.search(row) and time_re.search(row)):
                indexes.append(index)
                break
            if label_re.fullmatch(row) and index+1<len(lines):
                match=clock_re.fullmatch(lines[index+1].strip())
                if match:
                    readings[index]=(match,[index+1,index+2])
                    indexes.append(index)
                    break
            if not re.fullmatch(r'(?:RESP(?:ONSE)?\b.*|AUTH\b.*|APPR(?:OVAL)?\b.*|RF|\d{1,6}|(?:Register|Caisse)(?:/(?:Register|Caisse))?\s*[:;]\s*\d+|Transaction\s+Type\s*:\s*(?:Sale|Purchase|Refund))?', row, re.I):
                break
    for index in indexes:
        if not 0 <= index < len(lines):
            continue
        line = lines[index].strip()
        if any(m.lastgroup == 'metadata' for m in DATE_PURPOSE_RE.finditer(line)):
            continue
        if index in readings:
            match,source_lines=readings[index]
        else:
            match = time_re.search(line) if index == line_number or register_re.search(line) else time_re.fullmatch(line)
            source_lines=[index+1]
        if match:
            timestamp = _iso(int(value[:4]), int(value[5:7]), int(value[8:10]),
                             _hour_12_to_24(int(match[1]), match[4]), int(match[2]), int(match[3] or 0), True)
            if timestamp:
                if time_sources is not None:
                    time_sources.extend(source_lines)
                if time_details is not None and match[4]:
                    time_details['meridiem']=re.sub(r'[^A-Z]','',match[4].upper())
                return timestamp
    return value


def extract_transaction_datetime(text: str) -> Optional[str]:
    """Choose dates by their purpose, never by print order or a merchant rule.

    Conflicting dates at the strongest explicit purpose remain unknown. The
    original text is untouched, retaining print/receipt/completion provenance.
    """
    candidates = transaction_datetime_evidence(text)
    if not candidates:
        return None
    rank = min(c['purpose_rank'] for c in candidates)
    choices = [c for c in candidates if c['purpose_rank'] == rank]
    positions = {}
    for candidate in choices:
        positions.setdefault((candidate['line_number'],candidate['position']),set()).add(candidate['value'][:10])
    if any(len(values) > 1 for values in positions.values()):
        return None
    if rank < 3 and len({c['value'][:10] for c in choices}) > 1:
        return None
    return min(choices, key=lambda c: (c['format_rank'], c['line_number'], c['position']))['value']


def _checkout_table_rows(lines):
    """Bound a POS terminal/transaction/store/operator table, including column OCR.

    Only numeric/date/clock rows may follow the four ordered headers. An
    unrelated text row ends the block; ambiguous dates or clocks are not joined.
    """
    header = re.compile(r'\bTerm\b[\s=—–:-]+Tran\b[\s=—–:-]+Store\b[\s=—–:-]+Oper\b\s*[:;]?', re.I)
    clock = re.compile(r'(?:\d+\s+)*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*')
    result = {}
    for start, line in enumerate(lines):
        if not re.match(r'^\s*Term\b', line, re.I):
            continue
        for end in range(start, min(start+4, len(lines))):
            joined = '\n'.join(lines[start:end+1])
            match = header.match(joined.strip())
            if not match:
                continue
            rows = [(end, joined.strip()[match.end():].strip())]
            for index in range(end+1, min(end+7, len(lines))):
                value = lines[index].strip()
                if not value or not re.fullmatch(r'[\d\s/.:—–~-]+', value):
                    break
                rows.append((index, value))
            dates = [(index, value) for index, value in rows
                     if any(True for _ in _date_candidates(value, labeled=True))]
            clocks = [(index, clock.fullmatch(value)) for index, value in rows if clock.fullmatch(value)]
            if len(dates) == 1:
                result[dates[0][0]] = clocks if len(clocks) == 1 else []
            break
    # A closing register block can print its date/clock below TERMINAL ID and
    # above merchant tax registration. A later standalone timestamp has no
    # such role. Keep the two printed roles distinct rather than using order.
    registration=re.compile(r'\b(?:GST|HST)(?:\s*/\s*(?:GST|HST))?\s*#?\s*(?:\d[ .-]*){9}RT\s*\d{4}',re.I)
    for index in range(1,len(lines)):
        if not re.match(r'^\s*TERMINAL\s+[I1lT]D\b',lines[index-1],re.I):
            continue
        row=lines[index].strip()
        if not any(pattern.fullmatch(row) for pattern in (YMD_RE,MDY_RE,YMD2_RE)):
            continue
        if not any(registration.search(line) for line in lines[index+1:index+4]):
            continue
        following=clock.fullmatch(lines[index+1].strip()) if index+1<len(lines) else None
        result[index]=[(index+1,following)] if following else []
    return result


def transaction_datetime_evidence(text: str) -> list[dict]:
    """Expose purpose-ranked original readings for cross-pass field decisions."""
    candidates = []
    lines = text.splitlines()
    checkout_rows = _checkout_table_rows(lines)
    for rank, line_number, segment in _purpose_segments(text):
        if rank < 0:
            continue
        for fmt, position, value in _date_candidates(segment, labeled=rank < 3):
            patterns = {0: (MONTH_NAME_RE, 3), 1: (YMD_RE, 1), 2: (MDY_RE, 3),
                        3: (YMD2_RE, 1), 4: (DAY_MONTH_NAME_RE, 3)}
            pattern, year_group = patterns.get(fmt, (None, None))
            match = pattern.match(segment, position) if pattern else None
            time_sources=[]
            time_details={}
            timestamp=_with_labeled_time(value,line_number,lines,time_sources=time_sources,time_details=time_details)
            if line_number in checkout_rows:
                rank = 0
                if 'T' not in timestamp and checkout_rows[line_number]:
                    clock_line, clock = checkout_rows[line_number][0]
                    joined = _iso(int(value[:4]), int(value[5:7]), int(value[8:10]),
                                  int(clock[1]), int(clock[2]), int(clock[3] or 0), True)
                    if joined:
                        timestamp = joined
                        time_sources.append(clock_line+1)
            candidates.append(dict(purpose_rank=rank, format_rank=fmt, line_number=line_number + 1,
                position=position, value=timestamp,
                year_digits=len(match[year_group]) if match else None))
            if time_sources:
                candidates[-1]['time_line_numbers']=time_sources
            if time_details:
                candidates[-1].update(time_details)
            elif fmt in (0,2) and match and match[7]:
                candidates[-1]['meridiem']=re.sub(r'[^A-Z]','',match[7].upper())
            weekdays = {WEEKDAYS[m.group()[:3].lower()] for m in WEEKDAY_RE.finditer(lines[line_number])}
            if len(weekdays) == 1:
                candidates[-1]['printed_weekday'] = next(iter(weekdays))
    # A split POS header may lose its date row while retaining a complete
    # clock. Pair it only with a unique calendar date actually printed elsewhere
    # in this same original page/pass, never with a filename or another pass.
    dates={c['value'][:10] for c in candidates}
    if len(dates)==1:
        clock_re=re.compile(r'(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AP]\.?\s*M\.?)?',re.I)
        for index,line in enumerate(lines):
            clock=clock_re.fullmatch(line.strip())
            if (not clock or not clock[4] or index+1>=len(lines)
                    or not re.match(r'\s*SALE\s+CASHIER\b',lines[index+1],re.I)
                    or not any(re.fullmatch(r'\s*\d+\s+\d+\s+\d+\s*',row)
                               for row in lines[max(0,index-3):index])):
                continue
            original=next(c for c in candidates if c['value'][:10] in dates)
            day=original['value'][:10]
            stamp=_iso(int(day[:4]),int(day[5:7]),int(day[8:10]),
                       _hour_12_to_24(int(clock[1]),clock[4]),int(clock[2]),int(clock[3] or 0),True)
            if stamp:
                candidates.append({**original,'value':stamp,'purpose_rank':0,
                    'meridiem':re.sub('[^A-Z]','',clock[4].upper()),
                    'time_line_numbers':[index+1],
                    'association':'checkout_clock_with_unique_printed_date'})
    return candidates


def date_part(value: Optional[str]) -> Optional[str]:
    return value[:10] if value else None
