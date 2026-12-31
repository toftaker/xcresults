const app = document.querySelector("#results-app");
const eventList = document.querySelector("#event-list");
const eventCount = document.querySelector("#event-count");
const eventKicker = document.querySelector("#event-kicker");
const eventName = document.querySelector("#selected-event-name");
const eventLocation = document.querySelector("#event-location");
const providerBadge = document.querySelector("#provider-badge");
const filters = document.querySelector("#filters");
const raceFilter = document.querySelector("#race-filter");
const raceSelect = document.querySelector("#race-select");
const categorySelect = document.querySelector("#category-select");
const resultCount = document.querySelector("#result-count");
const resultContent = document.querySelector("#result-content");
const loadError = document.querySelector("#load-error");

let events = [];
let selectedEvent;
let selectedRace;

const providerNames = {
  eqtiming: "eTiming",
  "nsf-timing": "NSF-Timing",
};

function formatDate(date) {
  if (!date) return "Dato ikke oppgitt";
  return new Date(`${date}T12:00:00`).toLocaleDateString("nb-NO", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

function formatTime(timeMs) {
  if (!Number.isFinite(timeMs)) return "—";
  const minutes = Math.floor(timeMs / 60_000);
  const seconds = (timeMs % 60_000) / 1_000;
  const precision = timeMs % 1_000 === 0 ? 0 : 1;
  return `${minutes}:${seconds.toFixed(precision).padStart(2, "0")}`;
}

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function eventTitle(event) {
  const sourceId = event.source.eventId ?? event.races?.[0]?.sourceRaceId ?? event.id;
  return event.name || `Renn ${sourceId}`;
}

function eventPlace(event) {
  return event.location?.name || "Sted ikke oppgitt";
}

function renderEventList() {
  eventList.replaceChildren();
  eventCount.textContent = String(events.length);

  for (const event of events) {
    const button = makeElement("button", "event-card");
    button.type = "button";
    button.setAttribute("aria-pressed", String(event.id === selectedEvent?.id));

    const top = makeElement("span", "event-card-top");
    top.append(
      makeElement("span", "provider-label", providerNames[event.source.provider] ?? event.source.provider),
      makeElement("span", "event-card-date", formatDate(event.date)),
    );
    button.append(top);
    button.append(makeElement("span", "event-card-title", eventTitle(event)));
    button.append(makeElement("span", "event-card-location", eventPlace(event)));
    button.addEventListener("click", () => selectEvent(event));
    eventList.append(button);
  }
}

function renderRaceOptions(races) {
  raceSelect.replaceChildren();
  for (const race of races) {
    const option = document.createElement("option");
    option.value = race.id;
    option.textContent = race.name || `Renn ${race.sourceRaceId}`;
    raceSelect.append(option);
  }

  raceFilter.hidden = races.length < 2;
  raceSelect.value = selectedRace?.id ?? "";
}

function selectEvent(event) {
  selectedEvent = event;
  const races = Array.isArray(event.races) ? event.races : [];
  selectedRace = races[0];
  renderEventList();
  renderRaceOptions(races);
  renderSelectedRace();
}

function selectRace(raceId) {
  selectedRace = selectedEvent?.races.find((race) => race.id === raceId);
  renderSelectedRace();
}

function categoryName(result) {
  return result.category || "Ukjent klasse";
}

function renderCategoryOptions(results) {
  categorySelect.replaceChildren();
  const categories = [...new Set(results.map(categoryName))]
    .sort((a, b) => a.localeCompare(b, "nb", { numeric: true }));

  if (categories.length === 0) {
    const option = document.createElement("option");
    option.value = "";
    option.textContent = "Ingen klasser tilgjengelig";
    categorySelect.append(option);
    categorySelect.disabled = true;
    return categories;
  }

  categorySelect.disabled = false;
  for (const category of categories) {
    const option = document.createElement("option");
    option.value = category;
    option.textContent = category;
    categorySelect.append(option);
  }

  if (!categories.includes(categorySelect.value)) {
    categorySelect.value = categories[0];
  }
  return categories;
}

function renderResultTable(results) {
  const category = categorySelect.value;
  const categoryResults = results
    .filter((result) => categoryName(result) === category)
    .sort((a, b) => {
      const placeA = a.place ?? Number.MAX_SAFE_INTEGER;
      const placeB = b.place ?? Number.MAX_SAFE_INTEGER;
      return placeA - placeB || (a.bib ?? Number.MAX_SAFE_INTEGER) - (b.bib ?? Number.MAX_SAFE_INTEGER);
    });

  resultCount.textContent = `${categoryResults.length} ${categoryResults.length === 1 ? "resultat" : "resultater"}`;

  if (categoryResults.length === 0) {
    resultContent.replaceChildren(
      makeEmptyState("Ingen resultater", "Det finnes ingen resultater i denne aldersklassen ennå."),
    );
    return;
  }

  const table = makeElement("table", "result-table");
  const head = document.createElement("thead");
  const headerRow = document.createElement("tr");
  for (const label of ["Plass", "Startnr.", "Utøver", "Klubb", "Tid"]) {
    headerRow.append(makeElement("th", "", label));
  }
  head.append(headerRow);

  const body = document.createElement("tbody");
  for (const result of categoryResults) {
    const row = document.createElement("tr");
    row.append(makeElement("td", "place-cell", result.place == null ? "—" : String(result.place)));
    row.append(makeElement("td", "bib-cell", result.bib == null ? "—" : String(result.bib)));
    row.append(makeElement("td", "athlete-cell", result.athlete?.name || "Navn ikke oppgitt"));
    row.append(makeElement("td", "", result.athlete?.club || "—"));
    row.append(makeElement("td", "time-cell", result.timeMs == null ? statusLabel(result.status) : formatTime(result.timeMs)));
    body.append(row);
  }

  table.append(head, body);
  const wrapper = makeElement("div", "result-table-wrap");
  wrapper.append(table);
  resultContent.replaceChildren(wrapper);
}

function statusLabel(status) {
  const labels = {
    dnf: "Brutt",
    dns: "Startet ikke",
    dsq: "Diskvalifisert",
    unknown: "Ukjent",
    finished: "Fullført",
  };
  return labels[status] || "—";
}

function makeEmptyState(title, message) {
  const state = makeElement("div", "empty-state");
  state.append(makeElement("strong", "", title));
  state.append(makeElement("p", "", message));
  return state;
}

function renderSelectedRace() {
  if (!selectedEvent || !selectedRace) {
    eventName.textContent = "Ingen renn å vise";
    eventKicker.textContent = "";
    eventLocation.textContent = "";
    providerBadge.hidden = true;
    filters.hidden = true;
    resultContent.replaceChildren(makeEmptyState("Ingen eksempelrenn", "Det er ingen renn i datasettet."));
    return;
  }

  const provider = providerNames[selectedEvent.source.provider] ?? selectedEvent.source.provider;
  const results = Array.isArray(selectedRace.results) ? selectedRace.results : [];
  const races = selectedEvent.races;
  eventName.textContent = eventTitle(selectedEvent);
  eventKicker.textContent = `${formatDate(selectedEvent.date)} · ${selectedRace.name || `Renn ${selectedRace.sourceRaceId}`}`;
  eventLocation.textContent = eventPlace(selectedEvent);
  providerBadge.textContent = provider;
  providerBadge.hidden = false;
  filters.hidden = false;

  renderCategoryOptions(results);
  if (races.length > 1) {
    raceSelect.value = selectedRace.id;
  }

  resultContent.replaceChildren();
  if (selectedRace.dataStatus === "source-only" || results.length === 0) {
    resultCount.textContent = "";
    resultContent.append(
      makeEmptyState(
        "Resultatlisten er ikke klar",
        "Kilden er registrert, men resultatene er ikke normalisert ennå. Plassering og tid vises først når rådataene er tolket.",
      ),
    );
    return;
  }

  if (selectedRace.dataStatus === "partial") {
    const notice = makeElement(
      "div",
      "result-notice",
      "Dette er et begrenset eksempelutvalg, ikke en komplett resultatliste fra kilden.",
    );
    notice.setAttribute("role", "note");
    resultContent.append(notice);
  }

  renderResultTable(results);
}

raceSelect.addEventListener("change", (event) => selectRace(event.target.value));
categorySelect.addEventListener("change", () => {
  if (selectedRace) renderResultTable(selectedRace.results);
});

async function loadData() {
  try {
    const response = await fetch(new URL("./data/season-2025-2026.json", import.meta.url));
    if (!response.ok) {
      throw new Error(`Datafilen svarte med HTTP ${response.status}`);
    }

    const data = await response.json();
    if (!Array.isArray(data.events)) {
      throw new Error("Datafilen mangler en liste med arrangementer");
    }

    events = data.events;
    app.setAttribute("aria-busy", "false");
    if (events.length === 0) {
      renderSelectedRace();
      return;
    }
    selectEvent(events[0]);
  } catch (error) {
    console.error("Kunne ikke laste resultatdata.", error);
    loadError.textContent = "Resultatdataene kunne ikke lastes. Prøv å laste siden på nytt.";
    loadError.hidden = false;
    app.setAttribute("aria-busy", "false");
    eventList.replaceChildren();
    resultContent.replaceChildren();
    eventName.textContent = "Kunne ikke laste resultater";
  }
}

loadData();
