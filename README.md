# Kolej Pleszewska – GTFS

GTFS Static generator for line 317 (SKPL): Pleszew Miasto – Kowalew (Pleszew Wąsk.).

**Download the feed:** https://github.com/pawlinski07/KolejPleszewskaGTFS/raw/refs/heads/main/SKPL_317.zip

## Usage

Requires Python 3.9+, with no additional libraries (on Windows the `tzdata` package may be needed).

```bash
python generator.py              # always generate
python generator.py --if-needed  # generate only when needed
```

The `--config PATH` option selects a different configuration file. Settings (URLs, stops, shapes, agency and route data) are in `config.json`.

### GitHub Actions

The `.github/workflows/skpl317.yml` workflow runs daily at 04:17 UTC, after changes to the generator, configuration or workflow, and on manual dispatch. It commits changes to `SKPL_317.zip` and `state.json` to the repository. To rebuild the feed after changing the code or configuration, run the workflow manually with the `force` option.

In `--if-needed` mode:

1. If the ZIP file is missing or corrupted, the generator creates it.
2. If the feed is still valid for more than 14 days (`check_days_before_end`), nothing happens.
3. Otherwise it looks for a new timetable and generates the feed only once it finds one.

## Data retrieval

1. All links containing `pleszew-miasto-kowalew` (`link_pattern`) are taken from https://shortlines.pl/, so upcoming timetables are included.
2. Still valid timetables that have disappeared from the home page are read from the URLs saved in `state.json`.
3. A failed download is retried (3 attempts in total).

## Parsing

The parser reads the Polish-language timetable pages.

- **Validity period:** from the text “obowiązujący od … do …” (“valid from … to …”). If there is no end date, 90 days are assumed (`default_validity_days`).
- **Trips:** from tables with the rows “nr pociągu” (train number) and “termin kursowania” (operating days). The table of waiting times for connections is skipped.
- **Operating days:** from the legend (e.g. `[1]`, `(D)`): days of the week, public holidays and excluded dates.
- **Stops:** matched by name or alias. “n/ż” marks a request stop.
- **Overlapping periods:** a newer timetable replaces the older one from its effective date.

An unrecognised stop, time or operating-days description stops the generation, and the existing ZIP file remains unchanged.

## Output

`SKPL_317.zip` contains: `agency.txt`, `feed_info.txt`, `routes.txt`, `stops.txt`, `shapes.txt`, `trips.txt`, `stop_times.txt`, `calendar.txt` and, if there are exceptions, `calendar_dates.txt`.

`state.json` stores the URLs and validity periods of the timetables used.

## License

The generator and the generated GTFS feed are released under the MIT License (see [LICENSE](LICENSE)).