import json
import re
import tempfile
import time
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "data" / "season-2025-2026.json"
API_BASE_URL = "https://www.eqtiming.com/api"
NSF_LIVE_URL = "https://live.nsftiming.no"
NSF_API_BASE_URL = "https://live.api.nsftiming.no/api/livePG"
EVENT_ID = "80385"
EVENT_KEY = f"eqtiming:{EVENT_ID}"
PAGE_LIMIT = 1000
NSF_PAGE_LIMIT = 40
MAX_ATTEMPTS = 3
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
SEASON_START = "2025-07-01"
SEASON_END = "2026-06-30"
NORWEGIAN_SKI_FEDERATION_ID = 32
CROSS_COUNTRY_SPORT_ID = 2
SOUTH_TRONDELAG_REGION_ID = 4732


def event_key(event_id):
    return f"eqtiming:{event_id}"


def race_key(race_id, event_id=EVENT_ID):
    return f"{event_key(event_id)}:{race_id}"


def fetch_json(path, params=None):
    url = f"{API_BASE_URL}{path}"
    if params:
        url = f"{url}?{urlencode(params)}"

    request = Request(
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "xcresults-data-import/1.0",
        },
    )
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.load(response)
            break
        except HTTPError as error:
            if error.code not in RETRYABLE_HTTP_CODES or attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"eTiming returned HTTP {error.code} for {path}"
                ) from error
            try:
                delay = max(0, min(float(error.headers.get("Retry-After")), 30))
            except (TypeError, ValueError):
                delay = 2**attempt
        except URLError as error:
            if attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"Could not reach eTiming for {path}: {error.reason}"
                ) from error
            delay = 2**attempt
        time.sleep(delay)

    if not isinstance(payload, dict):
        raise RuntimeError(f"Expected a JSON object from eTiming for {path}")
    return payload


def post_json(path, payload):
    request = Request(
        f"{API_BASE_URL}{path}",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "xcresults-data-import/1.0",
        },
    )
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
            break
        except HTTPError as error:
            if error.code not in RETRYABLE_HTTP_CODES or attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"eTiming returned HTTP {error.code} for {path}"
                ) from error
            try:
                delay = max(0, min(float(error.headers.get("Retry-After")), 30))
            except (TypeError, ValueError):
                delay = 2**attempt
        except URLError as error:
            if attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"Could not reach eTiming for {path}: {error.reason}"
                ) from error
            delay = 2**attempt
        time.sleep(delay)

    if not isinstance(result, list):
        raise RuntimeError(f"Expected a JSON array from eTiming for {path}")
    return result


def discover_nsf_api_key():
    html_url = f"{NSF_LIVE_URL}/"
    request = Request(
        html_url,
        headers={"User-Agent": "xcresults-data-import/1.0"},
    )
    with urlopen(request, timeout=30) as response:
        html = response.read().decode("utf-8")
    asset_match = re.search(r'<script[^>]+src="([^"]+index-[^"]+\.js)"', html)
    if not asset_match:
        raise RuntimeError("Could not find the NSF-Timing frontend asset")
    asset = asset_match.group(1)
    asset_url = asset if asset.startswith("http") else f"{NSF_LIVE_URL}{asset}"
    request = Request(
        asset_url,
        headers={"User-Agent": "xcresults-data-import/1.0"},
    )
    with urlopen(request, timeout=30) as response:
        asset_javascript = response.read().decode("utf-8")
    key_match = re.search(r'LIVE_API_KEY:"([^"]+)"', asset_javascript)
    if not key_match:
        raise RuntimeError("Could not find the NSF-Timing public API key")
    return key_match.group(1)


def fetch_nsf_json(path, api_key):
    request = Request(
        f"{NSF_API_BASE_URL}{path}",
        headers={
            "Accept": "application/json",
            "X-Api-Key": api_key,
            "User-Agent": "xcresults-data-import/1.0",
        },
    )
    for attempt in range(MAX_ATTEMPTS):
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.load(response)
            break
        except HTTPError as error:
            if error.code not in RETRYABLE_HTTP_CODES or attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"NSF-Timing returned HTTP {error.code} for {path}"
                ) from error
            delay = 2**attempt
        except URLError as error:
            if attempt == MAX_ATTEMPTS - 1:
                raise RuntimeError(
                    f"Could not reach NSF-Timing for {path}: {error.reason}"
                ) from error
            delay = 2**attempt
        time.sleep(delay)
    if not isinstance(payload, (dict, list)):
        raise RuntimeError(f"Unexpected NSF-Timing response from {path}")
    return payload


def discover_nsf_events(api_key):
    discovered = {}
    intervals = [(date.fromisoformat(SEASON_START), date.fromisoformat(SEASON_END))]
    while intervals:
        start, end = intervals.pop()
        params = urlencode(
            {
                "FromDate": start.isoformat(),
                "ToDate": end.isoformat(),
                "order": "asc",
            }
        )
        races = fetch_nsf_json(f"/GetRaces?{params}", api_key)
        if not isinstance(races, list):
            raise RuntimeError("NSF-Timing race discovery returned an unexpected response")
        if len(races) >= NSF_PAGE_LIMIT:
            if start == end:
                raise RuntimeError(
                    f"NSF-Timing returned {len(races)} races for {start}; "
                    "the response may be incomplete"
                )
            midpoint = start + (end - start) // 2
            intervals.extend(
                [(midpoint + timedelta(days=1), end), (start, midpoint)]
            )
            continue

        for race in races:
            race_id = race.get("Id")
            if race_id is None or race.get("RaceVisible") is False:
                continue
            if race.get("Federation") not in (
                None,
                "Norges Skiforbund Langrenn",
            ):
                continue
            race_date = race.get("RaceDateOnly")
            if isinstance(race_date, str) and SEASON_START <= race_date <= SEASON_END:
                discovered[str(race_id)] = race

    return sorted(
        discovered.values(),
        key=lambda race: (
            race.get("RaceDateOnly") or "",
            str(race.get("Id") or ""),
        ),
    )


def discover_eqtiming_events():
    discovered = {}
    start = date.fromisoformat(SEASON_START)
    end = date.fromisoformat(SEASON_END)
    cursor = start

    while cursor <= end:
        month_end = date(
            cursor.year,
            cursor.month,
            monthrange(cursor.year, cursor.month)[1],
        )
        chunk_end = min(month_end, end)
        print(
            f"Discovering eTiming events {cursor.isoformat()} to {chunk_end.isoformat()}",
            flush=True,
        )
        summaries = post_json(
            "/events/search",
            {
                "dateFrom": cursor.isoformat(),
                "dateTo": chunk_end.isoformat(),
                "federationIds": [NORWEGIAN_SKI_FEDERATION_ID],
                "sportIds": [CROSS_COUNTRY_SPORT_ID],
                "regionIds": [SOUTH_TRONDELAG_REGION_ID],
            },
        )
        for summary in summaries:
            event_id = summary.get("Id")
            if event_id is None:
                continue
            if summary.get("Published") is False:
                continue
            event_id = str(event_id)
            discovered[event_id] = summary

        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)

    return sorted(discovered.values(), key=lambda item: (item.get("Date") or "", item.get("Id") or 0))


def fetch_items(path, params=None):
    query = dict(params or {})
    query.update({"startAt": 0, "limit": PAGE_LIMIT})
    payload = fetch_json(path, query)
    items = payload.get("Items")
    total_count = payload.get("TotalCount")

    if not isinstance(items, list) or not isinstance(total_count, int):
        raise RuntimeError(f"Unexpected paginated response from eTiming for {path}")

    if total_count == 0:
        return items

    all_items = list(items)
    start_at = len(items)
    while len(all_items) < total_count:
        query["startAt"] = start_at
        payload = fetch_json(path, query)
        page_items = payload.get("Items")
        page_total = payload.get("TotalCount")
        if not isinstance(page_items, list) or not isinstance(page_total, int):
            raise RuntimeError(
                f"Unexpected paginated response from eTiming for {path}"
            )
        if not page_items:
            break
        all_items.extend(page_items)
        start_at += len(page_items)

    if len(all_items) != total_count:
        raise RuntimeError(
            f"Incomplete eTiming response for {path}: "
            f"received {len(all_items)} of {total_count}"
        )
    return all_items


def distance_in_meters(name):
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*km\b", name or "", re.IGNORECASE)
    if not match:
        return None
    return int(Decimal(match.group(1).replace(",", ".")) * 1000)


def normalize_nsf_results(bootstrap, result_race_key):
    race = bootstrap.get("Race") or {}
    athletes = bootstrap.get("Athletes") or []
    times = bootstrap.get("Times") or {}
    classes = race.get("Class") or {}
    athlete_levels = bootstrap.get("AthleteLevels") or []

    class_id_by_athlete = {}
    for athlete_level in athlete_levels:
        athlete_id = athlete_level.get("AthleteID")
        class_id = athlete_level.get("ClassID")
        if athlete_id is not None and class_id is not None:
            class_id_by_athlete[str(athlete_id)] = str(class_id)

    athlete_by_id = {
        str(athlete.get("ID")): athlete
        for athlete in athletes
        if athlete.get("ID") is not None
    }
    if len(athlete_by_id) != len([
        athlete for athlete in athletes if athlete.get("ID") is not None
    ]):
        raise ValueError("Duplicate NSF-Timing athlete IDs")

    final_rows_by_athlete = {}
    for level_id, ipos_times in times.items():
        if not isinstance(ipos_times, dict):
            continue
        numeric_ipos = [
            (int(ipos), rows)
            for ipos, rows in ipos_times.items()
            if str(ipos).isdigit() and isinstance(rows, list)
        ]
        if not numeric_ipos:
            continue
        max_ipos = max(ipos for ipos, _ in numeric_ipos)
        for ipos, rows in numeric_ipos:
            if ipos != max_ipos:
                continue
            for row in rows:
                athlete_id = row.get("AthleteID")
                if athlete_id is None:
                    continue
                athlete_id = str(athlete_id)
                final_rows_by_athlete.setdefault(athlete_id, row)

    normalized = []
    for athlete_id, row in final_rows_by_athlete.items():
        athlete = athlete_by_id.get(athlete_id)
        if athlete is None:
            raise ValueError(
                f"No NSF-Timing athlete matches result ID {athlete_id}"
            )

        class_id = str(row.get("ClassID") or "")
        class_id = class_id_by_athlete.get(athlete_id, class_id)
        category = None
        for class_key, class_record in classes.items():
            record_id = str(class_record.get("ClassID") or "")
            if class_id in (
                str(class_key),
                record_id,
                record_id + "_" + str(race.get("Id") or ""),
            ):
                category = class_record.get("Name")
                if category and class_record.get("FreeTextDistance"):
                    category = f"{category} - {class_record['FreeTextDistance']}"
                break

        bib = row.get("Startno")
        if bib is not None and type(bib) is not int:
            raise ValueError(f"Invalid NSF-Timing bib for athlete {athlete_id}")

        elapsed_ms = row.get("RunTimeMS")
        if elapsed_ms is not None and (
            type(elapsed_ms) is not int or elapsed_ms < 0
        ):
            raise ValueError(
                f"Invalid NSF-Timing elapsed time for athlete {athlete_id}"
            )
        time_ms = elapsed_ms if elapsed_ms and elapsed_ms > 0 else None

        place = row.get("RankClass")
        if place is not None and type(place) is not int:
            raise ValueError(
                f"Invalid NSF-Timing category placing for athlete {athlete_id}"
            )
        if place is not None and place < 1:
            place = None

        name = athlete.get("FormatedName")
        if not name:
            name = " ".join(
                value
                for value in (
                    athlete.get("FirstName"),
                    athlete.get("LastName"),
                )
                if value
            ) or None

        status = "finished" if time_ms is not None else "unknown"
        if row.get("TimeStatus") in ("DNF", "DNS", "DSQ"):
            status = {
                "DNF": "dnf",
                "DNS": "dns",
                "DSQ": "dsq",
            }[row["TimeStatus"]]

        normalized.append(
            {
                "id": f"{result_race_key}:{athlete_id}",
                "sourceParticipantId": athlete_id,
                "sourceCategoryId": class_id or None,
                "bib": bib,
                "category": category,
                "athlete": {
                    "name": name,
                    "club": athlete.get("Club") or None,
                },
                "place": place,
                "timeMs": time_ms,
                "status": status,
            }
        )

    normalized.sort(
        key=lambda result: (
            result["place"] is None,
            result["place"] or 0,
            result["bib"] if result["bib"] is not None else 0,
        )
    )
    return normalized


def normalize_results(rows, contestants, categories, result_race_key):
    people_by_id = {}
    for person in contestants:
        participant_id = person.get("ID")
        if participant_id is None:
            raise ValueError("Participant record is missing its source ID")
        key = str(participant_id)
        if key in people_by_id:
            raise ValueError(f"Duplicate eTiming participant ID: {key}")
        people_by_id[key] = person

    normalized = []
    for row in rows:
        participant_id = row.get("ContestantID")
        if participant_id is None:
            raise ValueError("Result record is missing ContestantID")
        participant_id = str(participant_id)
        person = people_by_id.get(participant_id)
        if person is None:
            raise ValueError(f"No participant matches result ID {participant_id}")

        bib = row.get("Bib") if row.get("Bib") is not None else row.get("BibFull")
        if bib is not None and type(bib) is not int:
            raise ValueError(f"Invalid bib for participant {participant_id}")
        person_bibs = {str(value) for value in (person.get("Bibs") or [])}
        if bib is not None and str(bib) not in person_bibs:
            raise ValueError(f"Bib mismatch for participant {participant_id}")

        category_id = row.get("CategoryID")
        category_id = str(category_id) if category_id is not None else None
        category = categories.get(category_id)
        if category is None:
            raise ValueError(f"No category matches source category ID {category_id}")

        time_info = row.get("Time") or {}
        elapsed_ms = time_info.get("ElapsedTime")
        if elapsed_ms is not None and (type(elapsed_ms) is not int or elapsed_ms < 0):
            raise ValueError(f"Invalid elapsed time for participant {participant_id}")
        time_ms = elapsed_ms if elapsed_ms and elapsed_ms > 0 else None

        rank_info = row.get("Rank") or {}
        place = rank_info.get("RankCategory")
        if place is not None and type(place) is not int:
            raise ValueError(f"Invalid category placing for participant {participant_id}")
        if place is not None and place < 1:
            place = None

        name = person.get("FullnameFormatted")
        if not name:
            name = " ".join(
                value for value in (person.get("FirstName"), person.get("LastName")) if value
            ) or None
        club = person.get("ClubTeamFormatted") or person.get("ClubFreetext") or None

        result = {
                "id": f"{result_race_key}:{participant_id}",
                "sourceParticipantId": participant_id,
                "sourceCategoryId": category_id,
                "bib": bib,
                "category": category,
                "athlete": {"name": name, "club": club},
                "place": place,
                "timeMs": time_ms,
                "status": "finished" if time_ms is not None else "unknown",
            }
        if not any(existing["id"] == result["id"] for existing in normalized):
            normalized.append(result)
    return normalized


def make_race_record(source_race, results, event_id=EVENT_ID, previous_race=None):
    source_race_id = str(source_race["ID"])
    name = source_race.get("Name") or (previous_race or {}).get("name")
    distance_meters = distance_in_meters(name)
    if distance_meters is None:
        distance_meters = (previous_race or {}).get("distanceMeters")

    notes = [f"Alle {len(results)} resultatlinjene fra kilden er med."]
    if all(result["place"] is None for result in results):
        notes.append("Kilden oppgir ikke plassering for disse klassene.")
    missing_times = sum(result["timeMs"] is None for result in results)
    if missing_times:
        notes.append(f"{missing_times} resultatlinje(r) mangler gyldig sluttid.")

    return {
        "id": race_key(source_race_id, event_id),
        "sourceRaceId": source_race_id,
        "sourceUrl": (
            f"{API_BASE_URL}/events/{event_id}/races/"
            f"{source_race_id}/results/overall"
        ),
        "name": name,
        "distanceMeters": distance_meters,
        "dataStatus": "complete",
        "notes": notes,
        "results": results,
    }


def update_dataset(data, source_event_summaries=None):
    previous_eqtiming_events = {
        str(
            item.get("source", {}).get("eventId")
            or (item.get("id") or "").removeprefix("eqtiming:")
        ): item
        for item in data["events"]
        if (
            item.get("source", {}).get("provider") == "eqtiming"
            or str(item.get("id") or "").startswith("eqtiming:")
        )
        and (
            item.get("source", {}).get("eventId")
            or str(item.get("id") or "").startswith("eqtiming:")
        )
    }

    if source_event_summaries is None:
        source_event_summaries = [{"Id": int(EVENT_ID), "Date": "2025-12-27"}]

    refreshed_events = []
    total_races = 0
    total_results = 0
    for summary in source_event_summaries:
        event_id = str(summary["Id"])
        source_event = fetch_json(f"/events/{event_id}")
        source_categories = source_event.get("Categories")
        if not isinstance(source_categories, list):
            raise RuntimeError(
                f"eTiming event {event_id} response is missing Categories"
            )
        source_races = source_event.get("Races")
        if not isinstance(source_races, list):
            raise RuntimeError(f"eTiming event {event_id} response is missing Races")
        categories = {
            str(category["ID"]): category["Name"]
            for category in source_categories
            if category.get("ID") is not None and category.get("Name")
        }

        previous_event = previous_eqtiming_events.get(event_id)
        previous_races = {
            race["sourceRaceId"]: race
            for race in (previous_event or {}).get("races", [])
            if race.get("sourceRaceId")
        }
        refreshed_races = []
        contestants = None
        for source_race in source_races:
            source_race_id = source_race.get("ID")
            category_ids = source_race.get("CategoryIDs") or []
            if source_race.get("IsPublic") is False or not category_ids:
                continue
            if source_race_id is None:
                raise RuntimeError(
                    f"eTiming race is missing its source ID in event {event_id}"
                )
            source_race_id = str(source_race_id)
            allowed_category_ids = {str(category_id) for category_id in category_ids}
            print(
                f"Refreshing eTiming event {event_id} race "
                f"{source_race.get('Name') or source_race_id}",
                flush=True,
            )

            result_path = f"/events/{event_id}/races/{source_race_id}/results/overall"
            rows = fetch_items(result_path)
            if not rows:
                results = []
            else:
                if any(
                    str(row.get("CategoryID")) not in allowed_category_ids
                    for row in rows
                ):
                    raise RuntimeError(
                        f"eTiming returned an unexpected category for race "
                        f"{source_race_id} in event {event_id}"
                    )

                if contestants is None:
                    contestants = fetch_items(f"/events/{event_id}/contestants")
                results = normalize_results(
                    rows,
                    contestants,
                    categories,
                    race_key(source_race_id, event_id),
                )
                unique_participant_ids = {
                    str(row.get("ContestantID"))
                    for row in rows
                    if row.get("ContestantID") is not None
                }
                normalized_participant_ids = {
                    result["sourceParticipantId"] for result in results
                }
                if normalized_participant_ids != unique_participant_ids:
                    raise RuntimeError(
                        f"Could not normalize every participant for race "
                        f"{source_race_id} in event {event_id}"
                    )

            race_record = make_race_record(
                source_race,
                results,
                event_id,
                previous_races.get(source_race_id),
            )
            if not rows:
                race_record["dataStatus"] = "source-only"
                race_record["notes"] = [
                    "Kilden oppgir foreløpig ingen resultatlinjer for dette løpet."
                ]
            refreshed_races.append(race_record)
            total_results += len(results)

        if not refreshed_races:
            continue

        refreshed_races.sort(
            key=lambda race: (
                race["distanceMeters"] is None,
                race["distanceMeters"] or 0,
                race["name"] or "",
            )
        )
        date_value = summary.get("Date")
        if isinstance(date_value, str):
            date_value = date_value[:10]
        source_event_date = source_event.get("EventDate")
        if isinstance(source_event_date, str):
            date_value = source_event_date[:10]

        venue = source_event.get("Venue")
        location = None
        if isinstance(venue, dict):
            location = {
                "name": venue.get("Name"),
                "countryCode": venue.get("Country"),
            }

        refreshed_events.append(
            {
                "id": event_key(event_id),
                "source": {
                    "provider": "eqtiming",
                    "eventId": event_id,
                    "url": f"{API_BASE_URL}/events/{event_id}",
                },
                "name": source_event.get("Name") or summary.get("Name"),
                "date": date_value,
                "location": location,
                "races": refreshed_races,
            }
        )
        total_races += len(refreshed_races)

    if not refreshed_events:
        raise RuntimeError(
            "eTiming returned no public categorized events; keeping the existing dataset"
        )

    refreshed_events.sort(
        key=lambda event: (
            event["date"] or "",
            event["name"] or "",
        )
    )
    data["events"] = refreshed_events + [
        event
        for event in data["events"]
        if (
            event.get("source", {}).get("provider") != "eqtiming"
            and not str(event.get("id") or "").startswith("eqtiming:")
        )
    ]
    return total_races, total_results


def write_json_atomically(path, data):
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
        delete=False,
    ) as temporary:
        json.dump(data, temporary, ensure_ascii=False, indent=2)
        temporary.write("\n")
        temporary_path = Path(temporary.name)

    try:
        temporary_path.replace(path)
    finally:
        temporary_path.unlink(missing_ok=True)


def update_nsf_dataset(data, api_key, source_races=None):
    if source_races is None:
        source_races = discover_nsf_events(api_key)

    refreshed_events = []
    total_races = 0
    total_results = 0
    for summary in source_races:
        race_id = str(summary["Id"])
        print(
            f"Refreshing NSF-Timing race {summary.get('Name') or race_id}",
            flush=True,
        )
        bootstrap = fetch_nsf_json(f"/GetRaceBootstrap/{race_id}", api_key)
        race = bootstrap.get("Race") or {}

        athlete_regions = {
            str(athlete.get("Region") or "")
            for athlete in (bootstrap.get("Athletes") or [])
            if athlete.get("Region")
        }
        is_south_trondelag = any(
            "trøndelag" in region.lower() or "trondelag" in region.lower()
            for region in athlete_regions
        )
        organizer = str(race.get("Organizer") or summary.get("Organizer") or "")
        place = str(race.get("Place") or summary.get("Place") or "")
        known_south_trondelag = any(
            token in f"{organizer} {place}".lower()
            for token in (
                "byåsen",
                "byasen",
                "selbu",
                "meråker",
                "meraker",
                "orkdal",
                "strindheim",
                "melhus",
                "rinkebys",
                "osmarka",
                "lierne",
                "leksvik",
                "vinne",
                "nidelv",
                "utleira",
                "trondheim",
            )
        )
        if not is_south_trondelag and not known_south_trondelag:
            continue

        name = race.get("Name") or summary.get("Name")
        distance_meters = distance_in_meters(name)
        classes = race.get("Class") or {}
        if distance_meters is None:
            for class_record in classes.values():
                distance_meters = distance_in_meters(
                    class_record.get("FreeTextDistance")
                )
                if distance_meters is not None:
                    break

        results = normalize_nsf_results(
            bootstrap,
            f"nsf-timing:{race_id}",
        )
        race_record = {
            "id": f"nsf-timing:{race_id}",
            "sourceRaceId": race_id,
            "sourceUrl": (
                f"{NSF_API_BASE_URL}/GetRaceBootstrap/{race_id}"
            ),
            "name": name,
            "distanceMeters": distance_meters,
            "dataStatus": "complete" if results else "source-only",
            "notes": (
                [f"Alle {len(results)} normaliserte resultatlinjene fra kilden er med."]
                if results
                else ["Kilden oppgir foreløpig ingen normaliserte resultater."]
            ),
            "results": results,
        }
        event = {
            "id": f"nsf-timing:{race_id}",
            "source": {
                "provider": "nsf-timing",
                "eventId": race_id,
                "url": NSF_LIVE_URL,
            },
            "name": name,
            "date": race.get("RaceDateOnly") or summary.get("RaceDateOnly"),
            "location": {
                "name": race.get("Place") or summary.get("Place"),
                "countryCode": race.get("Nation") or summary.get("Nation"),
            },
            "races": [race_record],
        }
        refreshed_events.append(event)
        total_races += 1
        total_results += len(results)

    if not refreshed_events:
        return 0, 0

    refreshed_events.sort(
        key=lambda event: (
            event["date"] or "",
            event["name"] or "",
        )
    )
    data["events"] = [
        event
        for event in data["events"]
        if event.get("source", {}).get("provider") != "nsf-timing"
        and not str(event.get("id") or "").startswith("nsf-timing:")
    ] + refreshed_events
    return total_races, total_results


def main():
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))

    source_event_summaries = discover_eqtiming_events()
    print(
        f"Found {len(source_event_summaries)} eTiming events in the 2025/2026 season",
        flush=True,
    )
    eq_race_count, eq_result_count = update_dataset(
        data,
        source_event_summaries,
    )

    nsf_api_key = discover_nsf_api_key()
    nsf_event_summaries = discover_nsf_events(nsf_api_key)
    print(
        f"Found {len(nsf_event_summaries)} NSF-Timing races in the 2025/2026 season",
        flush=True,
    )
    nsf_race_count, nsf_result_count = update_nsf_dataset(
        data,
        nsf_api_key,
        nsf_event_summaries,
    )

    write_json_atomically(DATA_PATH, data)
    print(
        f"Updated {eq_result_count} eTiming results across "
        f"{eq_race_count} races and {nsf_result_count} NSF-Timing results "
        f"across {nsf_race_count} races in {DATA_PATH.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
