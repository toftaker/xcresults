import json
import re
import tempfile
import time
from calendar import monthrange
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[1]
DATA_PATH = ROOT / "data" / "season-2025-2026.json"
API_BASE_URL = "https://www.eqtiming.com/api"
EVENT_ID = "80385"
EVENT_KEY = f"eqtiming:{EVENT_ID}"
PAGE_LIMIT = 1000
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


def main():
    data = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    source_event_summaries = discover_eqtiming_events()
    print(
        f"Found {len(source_event_summaries)} eTiming events in the 2025/2026 season",
        flush=True,
    )
    race_count, result_count = update_dataset(data, source_event_summaries)
    write_json_atomically(DATA_PATH, data)
    print(
        f"Updated {result_count} results across {race_count} eTiming races in "
        f"{DATA_PATH.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
