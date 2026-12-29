#!/usr/bin/env python3
"""Generator GTFS-Static dla Kolejki Pleszewskiej (linia 317), źródło: shortlines.pl.

Użycie:
    python generator.py              # generuj zawsze
    python generator.py --if-needed  # tryb dla GitHub Actions
Tylko biblioteka standardowa (Python 3.9+).
"""
import argparse
import csv
import io
import json
import logging
import re
import sys
import time
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

BASE = Path(__file__).resolve().parent
log = logging.getLogger("skpl317")

MONTHS = {m: i for i, m in enumerate(
    "stycznia lutego marca kwietnia maja czerwca lipca sierpnia września "
    "października listopada grudnia".split(), 1)}
MONTHS.update({m: i for i, m in enumerate(
    "i ii iii iv v vi vii viii ix x xi xii".split(), 1)})
# dłuższe nazwy najpierw, żeby "xii" nie zostało odczytane jako "x"
MONTH_RE = r"(?:%s)\b" % "|".join(sorted(MONTHS, key=len, reverse=True))
WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
# rdzenie nazw dni w różnych przypadkach
DAY_STEMS = [r"poniedział\w*", r"wtor\w*", r"śr[oó]d\w*", r"czwart\w*",
             r"piąt\w*", r"sob[oó]t\w*", r"niedziel\w*"]
TERM_KEY = r"(?:\[\w+\]|\([A-Za-z0-9]{1,3}\))"
TIME_RE = re.compile(r"^(\d{1,2})[:.](\d{2})$")


class ParseError(Exception):
    """Strona ma format, którego generator nie rozumie."""


# ---------------------------------------------------------------- HTTP i HTML

def fetch(url, attempts=3):
    req = urllib.request.Request(url, headers={
        "User-Agent": "pawlinski-gtfs/1.0 (+https://github.com/pawlinski07/pawlinski-gtfs)"})
    for i in range(1, attempts + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.read().decode(resp.headers.get_content_charset() or "utf-8")
        except OSError as e:
            if i == attempts:
                raise
            log.warning("Błąd pobierania %s (%s), ponawiam", url, e)
            time.sleep(5 * i)


def clean(text):
    return " ".join(text.split())


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        href = dict(attrs).get("href")
        if tag == "a" and href:
            self.links.append(href)


class PageParser(HTMLParser):
    """Zbiera tabele (lista wierszy z komórkami) i linie tekstu spoza tabel."""
    BLOCKS = {"p", "div", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "figure",
              "figcaption", "article", "section"}

    def __init__(self):
        super().__init__()
        self.tables, self.buf, self.row, self.cell, self.skip = [], [], None, None, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "table":
            self.tables.append([])
        elif tag == "tr" and self.tables:
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
        elif tag == "br":
            (self.cell if self.cell is not None else self.buf).append(
                " " if self.cell is not None else "\n")
        elif tag in self.BLOCKS and self.cell is None:
            self.buf.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1
        elif tag in ("td", "th") and self.cell is not None:
            self.row.append(clean("".join(self.cell)))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.tables[-1].append(self.row)
            self.row = None
        elif tag in self.BLOCKS and self.cell is None:
            self.buf.append("\n")

    def handle_data(self, data):
        if not self.skip:
            (self.cell if self.cell is not None else self.buf).append(data)

    @property
    def lines(self):
        return [x for x in map(clean, "".join(self.buf).split("\n")) if x]


# ---------------------------------------------------------------- daty

def easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = divmod(b, 4)
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month, day = divmod(h + m - 7 * n + 114, 31)
    return date(year, month, day + 1)


def holidays(year):
    fixed = [(1, 1), (1, 6), (5, 1), (5, 3), (8, 15), (11, 1), (11, 11), (12, 25), (12, 26)]
    if year >= 2025:
        fixed.append((12, 24))
    e = easter(year)
    return {date(year, m, d) for m, d in fixed} | {
        e, e + timedelta(1), e + timedelta(49), e + timedelta(60)}


def days_between(start, end):
    for n in range((end - start).days + 1):
        yield start + timedelta(n)


def parse_validity(text, default_days):
    day = r"(\d{1,2})\s+(%s)(?:\s+(\d{4}))?(?:\s*r\.)?" % MONTH_RE
    m = re.search(r"obowiązuj\w*\s+od\s+(?:dnia\s+)?%s(?:\s+do\s+(?:dnia\s+)?%s)?" % (day, day),
                  text, re.I)
    if not m:
        raise ParseError("nie znaleziono okresu obowiązywania rozkładu")
    d1, m1, y1, d2, m2, y2 = m.groups()
    m1 = MONTHS[m1.lower()]
    if d2:
        m2 = MONTHS[m2.lower()]
        if not (y1 or y2):
            raise ParseError("brak roku w okresie obowiązywania")
        y1 = int(y1) if y1 else int(y2) - ((m1, int(d1)) > (m2, int(d2)))
        y2 = int(y2) if y2 else y1 + ((m2, int(d2)) < (m1, int(d1)))
        return date(y1, m1, int(d1)), date(y2, m2, int(d2))
    if not y1:
        raise ParseError("brak roku w dacie początku rozkładu")
    start = date(int(y1), m1, int(d1))
    log.warning("Brak daty końca rozkładu od %s, przyjmuję %d dni", start, default_days)
    return start, start + timedelta(default_days)


def parse_exceptions(text, start, end):
    """'24-27 XII (...), 31 XII 2026, 1 I' -> zbiór dat mieszczących się w okresie."""
    text = re.sub(r"\([^)]*\)", " ", text.lower())
    result = set()
    if re.search(r"\bświąt\b|\bświęta\b", text):
        for y in range(start.year, end.year + 1):
            result |= holidays(y)
        text = re.sub(r"(?:dni\s+)?\bświ(?:ąt|ęta)\b(?:\s+ustawowo\s+wolnych)?", " ", text)

    def resolve(d, month, year):
        years = [int(year)] if year else range(start.year, end.year + 1)
        for y in years:
            try:
                if start <= date(y, month, d) <= end:
                    return date(y, month, d)
            except ValueError:
                pass
        return date(int(year) if year else start.year, month, d)

    def cross_month(m):
        a = resolve(int(m[1]), MONTHS[m[2]], m[3])
        b = resolve(int(m[4]), MONTHS[m[5]], m[6])
        if b < a:
            raise ParseError("niejasny zakres dat: " + m[0])
        result.update(days_between(a, b))
        return " "

    one = r"(\d{1,2})\s+(%s)(?:\s+(\d{4}))?(?:\s*r\.)?" % MONTH_RE
    text = re.sub(one + r"\s*[-–]\s*" + one, cross_month, text)

    def same_month(m):
        month, year = MONTHS[m[2]], m[3]
        for part in re.split(r",|\bi\b|\boraz\b", m[1]):
            nums = [int(x) for x in re.findall(r"\d+", part)]
            if nums:
                result.update(days_between(resolve(nums[0], month, year),
                                           resolve(nums[-1], month, year)))
        return " "

    days = r"(\d{1,2}(?:\s*(?:-|–|,|\bi\b|\boraz\b)\s*\d{1,2})*)"
    text = re.sub(days + r"\s+(%s)(?:\s+(\d{4}))?(?:\s*r\.)?" % MONTH_RE, same_month, text)
    if re.sub(r"\b(?:i|oraz|w|dniach|dnia)\b|[\s,.;:\-–]", "", text):
        raise ParseError("nierozpoznane wyjątki w kalendarzu: " + clean(text))
    return {d for d in result if start <= d <= end}


def parse_term(description, start, end):
    """Opis terminu -> (flagi pon.-niedz., daty usunięte, daty dodane)."""
    parts = re.split(r"\b(?:oprócz|z wyjątkiem)\b\s*:?", description.lower(), maxsplit=1)
    main = parts[0]
    flags = [0] * 7

    def index(word):
        return next(i for i, stem in enumerate(DAY_STEMS) if re.fullmatch(stem, word))

    any_day = "(%s)" % "|".join(DAY_STEMS)
    if "codziennie" in main:
        flags = [1] * 7
    if "dni robocze" in main:
        flags[:5] = [1] * 5

    def day_range(m):
        a, b = index(m[1]), index(m[2])
        flags[a:b + 1] = [1] * (b - a + 1)
        return " "

    rest = re.sub(r"od\s+%s\s+do\s+%s" % (any_day, any_day), day_range, main)
    for word in re.findall(r"\w+", rest):
        for i, stem in enumerate(DAY_STEMS):
            if re.fullmatch(stem, word):
                flags[i] = 1
    on_holidays = bool(re.search(r"\bświęta\b", main))
    if not any(flags) and not on_holidays:
        raise ParseError("nierozpoznany termin kursowania: " + description)

    removed = parse_exceptions(parts[1], start, end) if len(parts) > 1 else set()
    added = set()
    if on_holidays:
        for y in range(start.year, end.year + 1):
            added |= {d for d in holidays(y)
                      if start <= d <= end and not flags[d.weekday()]}
    removed = {d for d in removed if flags[d.weekday()]}
    return flags, removed, added - removed


def parse_legend(lines):
    legend, key = {}, None
    for line in lines:
        m = re.match(r"^(%s)\s*[-–—]\s*(.+)$" % TERM_KEY, line)
        if m:
            key = m[1]
            legend[key] = m[2]
        elif key and line[0] in "0123456789(" and legend[key].rstrip().endswith((",", ":")):
            legend[key] += " " + line
        else:
            key = None
    return legend


# ---------------------------------------------------------------- rozkład

def normalize(name):
    return clean(re.sub(r"\(n/ż\)", "", name)).casefold()


def parse_timetable(html, url, cfg):
    page = PageParser()
    page.feed(html)
    start, end = parse_validity(" ".join(page.lines), cfg["default_validity_days"])
    legend = parse_legend(page.lines)
    stops = {normalize(n): s["stop_id"]
             for s in cfg["stops"] for n in [s["stop_name"], *s["aliases"]]}
    trips = []
    for table in page.tables:
        rows = {r[0].casefold(): r[1:] for r in table if r}
        numbers, terms = rows.get("nr pociągu"), rows.get("termin kursowania")
        if not numbers or not terms:
            continue  # np. tabela maksymalnych czasów oczekiwania
        stop_rows = []
        for row in table:
            if not row or not any(TIME_RE.match(c) for c in row[1:]):
                continue
            if normalize(row[0]) not in stops:
                raise ParseError("nieznany przystanek: %r (dodaj alias w config.json)" % row[0])
            stop_rows.append((stops[normalize(row[0])], "n/ż" in row[0], row[1:]))
        if len(stop_rows) < 2:
            raise ParseError("tabela rozkładu bez przystanków")
        direction = next((d for d in cfg["directions"]
                          if d["first_stop_id"] == stop_rows[0][0]), None)
        if direction is None:
            raise ParseError("nieznany kierunek, początek: " + stop_rows[0][0])
        for col, number in enumerate(numbers):
            times, previous = [], 0
            for stop_id, on_request, cells in stop_rows:
                cell = cells[col] if col < len(cells) else ""
                m = TIME_RE.match(cell)
                if not m:
                    if cell.strip(" |-–—<>"):
                        raise ParseError("nierozpoznana godzina: %r" % cell)
                    continue
                minutes = int(m[1]) * 60 + int(m[2])
                while minutes < previous:
                    minutes += 24 * 60  # kurs przez północ
                previous = minutes
                times.append((stop_id, on_request, minutes))
            if not times:
                continue  # pusta kolumna rozdzielająca
            term = terms[col].replace(" ", "") if col < len(terms) else ""
            if not number or term not in legend:
                raise ParseError("pociąg %r: brak numeru lub objaśnienia %r" % (number, term))
            trips.append({"number": number, "term": term, "direction": direction, "times": times})
    if {t["direction"]["direction_id"] for t in trips} != {0, 1}:
        raise ParseError("oczekiwano kursów w obu kierunkach")
    if len({t["number"] for t in trips}) != len(trips):
        raise ParseError("powtórzone numery pociągów")
    services = {k: parse_term(legend[k], start, end) for k in {t["term"] for t in trips}}
    return {"url": url, "start": start, "end": end, "trips": trips, "services": services}


def find_links(cfg):
    parser = LinkParser()
    parser.feed(fetch(cfg["homepage_url"]))
    links = [urljoin(cfg["homepage_url"], h) for h in parser.links]
    return list(dict.fromkeys(u for u in links if cfg["link_pattern"] in u.lower()))


def load_timetables(cfg, today):
    """Rozkłady ze strony głównej + zapamiętane, jeszcze ważne, które z niej zniknęły."""
    links = find_links(cfg)
    if not links:
        raise ParseError("brak linku do rozkładu linii 317 na stronie głównej")
    timetables = []
    for url in links:
        log.info("Pobieram %s", url)
        timetables.append(parse_timetable(fetch(url), url, cfg))

    state_path = BASE / cfg["state_file"]
    if state_path.exists():
        for old in json.loads(state_path.read_text(encoding="utf-8"))["timetables"]:
            if old["url"] in links or date.fromisoformat(old["end"]) < today:
                continue
            try:
                timetables.append(parse_timetable(fetch(old["url"]), old["url"], cfg))
            except (OSError, ParseError) as e:
                log.warning("Nie udało się odczytać poprzedniego rozkładu %s: %s", old["url"], e)

    timetables.sort(key=lambda t: t["start"])
    # nowszy rozkład zastępuje starszy od dnia swojego wejścia w życie
    for older, newer in zip(timetables, timetables[1:]):
        if older["start"] == newer["start"]:
            raise ParseError("dwa rozkłady od %s: %s, %s"
                             % (older["start"], older["url"], newer["url"]))
        older["end"] = min(older["end"], newer["start"] - timedelta(1))
    valid = [t for t in timetables if t["end"] >= today]
    if not valid:
        log.warning("Wszystkie rozkłady na stronie są już nieaktualne, używam ostatniego")
        valid = timetables[-1:]
    return valid


# ---------------------------------------------------------------- GTFS

def ymd(d):
    return d.strftime("%Y%m%d")


def gtfs_time(minutes):
    return "%02d:%02d:00" % divmod(minutes, 60)


def build_tables(cfg, timetables, now):
    names = {s["stop_id"]: s["stop_name"] for s in cfg["stops"]}
    calendar, calendar_dates, trips, stop_times = [], [], [], []
    for tt in timetables:
        service_ids = {}
        for term, (flags, removed, added) in sorted(tt["services"].items()):
            # przycięcie starszego rozkładu może zostawić daty spoza okresu
            removed = {d for d in removed if d <= tt["end"]}
            added = {d for d in added if d <= tt["end"]}
            sid = "%s_%s" % (ymd(tt["start"]), re.sub(r"\W", "", term))
            service_ids[term] = sid
            calendar.append({"service_id": sid, **dict(zip(WEEKDAYS, flags)),
                             "start_date": ymd(tt["start"]), "end_date": ymd(tt["end"])})
            calendar_dates += [{"service_id": sid, "date": ymd(d), "exception_type": kind}
                               for kind, dates in ((2, removed), (1, added))
                               for d in sorted(dates)]
        for trip in sorted(tt["trips"], key=lambda t: t["times"][0][2]):
            trip_id = "317_%s_%s" % (ymd(tt["start"]), trip["number"])
            direction = trip["direction"]
            trips.append({"route_id": cfg["route"]["route_id"],
                          "service_id": service_ids[trip["term"]], "trip_id": trip_id,
                          "trip_headsign": names[trip["times"][-1][0]],
                          "trip_short_name": trip["number"],
                          "direction_id": direction["direction_id"],
                          "shape_id": direction["shape_id"]})
            for seq, (stop_id, on_request, minutes) in enumerate(trip["times"], 1):
                kind = 3 if on_request else 0  # 3 = na żądanie, zgłoszone obsłudze
                stop_times.append({"trip_id": trip_id, "arrival_time": gtfs_time(minutes),
                                   "departure_time": gtfs_time(minutes), "stop_id": stop_id,
                                   "stop_sequence": seq, "pickup_type": kind,
                                   "drop_off_type": kind})
    f = cfg["feed"]
    feed = {"feed_lang": f["feed_lang"], "feed_version": now.strftime("%Y%m%d%H%M%S"),
            "feed_start_date": ymd(min(t["start"] for t in timetables)),
            "feed_end_date": ymd(max(t["end"] for t in timetables)),
            "feed_publisher_url": f["feed_publisher_url"],
            "feed_contact_url": f["feed_contact_url"],
            "feed_publisher_name": f["feed_publisher_name"]}
    tables = {
        "agency.txt": [cfg["agency"]],
        "feed_info.txt": [feed],
        "routes.txt": [cfg["route"]],
        "stops.txt": [{k: v for k, v in s.items() if k != "aliases"} for s in cfg["stops"]],
        "shapes.txt": [{"shape_id": sid, "shape_pt_lat": lat, "shape_pt_lon": lon,
                        "shape_pt_sequence": i}
                       for sid, pts in cfg["shapes"].items()
                       for i, (lat, lon) in enumerate(pts, 1)],
        "calendar.txt": calendar,
        "calendar_dates.txt": calendar_dates,
        "trips.txt": trips,
        "stop_times.txt": stop_times,
    }
    return {name: rows for name, rows in tables.items() if rows}


def write_zip(path, tables):
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, rows in tables.items():
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)
            z.writestr(name, buf.getvalue())
    tmp.replace(path)  # nie zostawiaj uszkodzonego ZIP-a po błędzie


def read_feed_dates(path):
    """(feed_end_date, najpóźniejszy start_date) z istniejącego ZIP-a."""
    with zipfile.ZipFile(path) as z:
        def rows(name):
            return list(csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig"))))

        def day(value):
            return datetime.strptime(value, "%Y%m%d").date()

        return (day(rows("feed_info.txt")[0]["feed_end_date"]),
                max(day(r["start_date"]) for r in rows("calendar.txt")))


# ---------------------------------------------------------------- main

def run(cfg, if_needed, now):
    today = now.date()
    output = BASE / cfg["output"]
    current = None
    if if_needed and output.exists():
        try:
            current = read_feed_dates(output)
        except (KeyError, ValueError, IndexError, zipfile.BadZipFile) as e:
            log.warning("Uszkodzony %s (%s), generuję od nowa", output.name, e)
    if current:
        left = (current[0] - today).days
        if left > cfg["check_days_before_end"]:
            log.info("Feed ważny do %s (%d dni), nic do roboty", current[0], left)
            return False

    timetables = load_timetables(cfg, today)
    if current and not any(t["end"] > current[0] or t["start"] > current[1]
                           for t in timetables):
        log.info("Nowego rozkładu jeszcze nie ma, sprawdzę przy kolejnym uruchomieniu")
        if current[0] < today:
            log.warning("Feed wygasł %s!", current[0])
        return False

    write_zip(output, build_tables(cfg, timetables, now))
    state = {"timetables": [{"url": t["url"], "start": t["start"].isoformat(),
                             "end": t["end"].isoformat()} for t in timetables]}
    (BASE / cfg["state_file"]).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    for t in timetables:
        log.info("Rozkład %s – %s: %d kursów", t["start"], t["end"], len(t["trips"]))
    log.info("Zapisano %s", output.name)
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--if-needed", action="store_true",
                    help="generuj tylko gdy brak ZIP-a albo jest już nowy rozkład")
    ap.add_argument("--config", default=BASE / "config.json", type=Path)
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    cfg = json.loads(args.config.read_text(encoding="utf-8"))
    try:
        run(cfg, args.if_needed, datetime.now(ZoneInfo(cfg["timezone"])))
    except (ParseError, OSError) as e:
        log.error("%s", e)
        sys.exit(1)


if __name__ == "__main__":
    main()
