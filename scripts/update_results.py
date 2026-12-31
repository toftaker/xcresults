import json
import re
import tempfile
import time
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


def race_key(race_id):
    return f"{EVENT_KEY}:{race_id}"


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


def fetch_items(path, params=None):
    query = dict(params or {})
    query.update({"startAt": 0, "limit": PAGE_LIMIT})
    payload = fetch_json(path, query)
    items = payload.get("Items")
    total_count = payload.get("TotalCount")

    if not isinstance(items, list) or not isinstance(total_count, int):
        raise RuntimeError(f"Unexpected paginated response from eTiming for {path}")
    if len(items) != total_count:
        raise RuntimeError(
            f"Incomplete eTiming response for {path}: received {len(items)} of {total_count}"
        )
    return items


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

        normalized.append(
            {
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
        )

    if len({result["id"] for result in normalized}) != len(normalized):
        raise ValueError("Duplicate normalized result IDs")
    return normalized


def make_race_record(source_race, results, previous_race=None):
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
        "id": race_key(source_race_id),
        "sourceRaceId": source_race_id,
        "sourceUrl": (
            f"{API_BASE_URL}/events/{EVENT_ID}/races/"
            f"{source_race_id}/results/overall"
        ),
        "name": name,
        "distanceMeters": distance_meters,
        "dataStatus": "complete",
        "notes": notes,
        "results": results,
    }


def update_dataset(data):
    event = next((item for item in data["events"] if item.get("id") == EVENT_KEY), None)
    if event is None:
        raise ValueError(f"Dataset does not contain event {EVENT_KEY}")

    source_event = fetch_json(f"/events/{EVENT_ID}")
    source_categories = source_event.get("Categories")
    if not isinstance(source_categories, list):
        raise RuntimeError("eTiming event response is missing Categories")
    source_races = source_event.get("Races")
    if not isinstance(source_races, list):
        raise RuntimeError("eTiming event response is missing Races")
    categories = {
        str(category["ID"]): category["Name"]
        for category in source_categories
        if category.get("ID") is not None and category.get("Name")
    }

    if source_event.get("Name"):
        event["name"] = source_event["Name"]
    venue = source_event.get("Venue")
    if isinstance(venue, dict):
        event["location"] = {
            "name": venue.get("Name"),
            "countryCode": venue.get("Country"),
        }

    previous_races = {
        race["sourceRaceId"]: race
        for race in event.get("races", [])
        if race.get("sourceRaceId")
    }
    refreshed_races = []
    total_results = 0
    for source_race in source_races:
        source_race_id = source_race.get("ID")
        category_ids = source_race.get("CategoryIDs") or []
        if source_race.get("IsPublic") is False or not category_ids:
            continue
        if source_race_id is None:
            raise RuntimeError("eTiming race is missing its source ID")
        source_race_id = str(source_race_id)
        allowed_category_ids = {str(category_id) for category_id in category_ids}
        print(
            f"Refreshing eTiming race {source_race.get('Name') or source_race_id}",
            flush=True,
        )

        result_path = f"/events/{EVENT_ID}/races/{source_race_id}/results/overall"
        rows = fetch_items(result_path)
        if not rows:
            raise RuntimeError(
                f"eTiming returned no results for race {source_race_id}; "
                "keeping the existing dataset"
            )
        if any(str(row.get("CategoryID")) not in allowed_category_ids for row in rows):
            raise RuntimeError(
                f"eTiming returned an unexpected category for race {source_race_id}"
            )

        contestants = fetch_items(
            f"/events/{EVENT_ID}/contestants",
            {"raceId": source_race_id},
        )
        results = normalize_results(
            rows,
            contestants,
            categories,
            race_key(source_race_id),
        )
        if len(results) != len(rows):
            raise RuntimeError(
                f"Could not normalize every result for race {source_race_id}"
            )

        refreshed_races.append(
            make_race_record(
                source_race,
                results,
                previous_races.get(source_race_id),
            )
        )
        total_results += len(results)

    if not refreshed_races:
        raise RuntimeError("eTiming returned no categorized races; keeping the existing dataset")

    refreshed_races.sort(
        key=lambda race: (
            race["distanceMeters"] is None,
            race["distanceMeters"] or 0,
            race["name"] or "",
        )
    )
    event["races"] = refreshed_races
    return len(refreshed_races), total_results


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
    race_count, result_count = update_dataset(data)
    write_json_atomically(DATA_PATH, data)
    print(
        f"Updated {result_count} results across {race_count} eTiming races in "
        f"{DATA_PATH.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
