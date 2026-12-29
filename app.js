const STORAGE_KEY = "paper-radar-profile-v2";
const LEGACY_KEY = "paper-radar-profile-v1";
const DAY = 864e5;

function readStoredJson(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key) || "null") ?? fallback; }
  catch { localStorage.removeItem(key); return fallback; }
}

const legacy = readStoredJson(LEGACY_KEY, null);
const state = {
  profile: readStoredJson(STORAGE_KEY, null) || {
    cvText: legacy?.cvText || "",
    interests: legacy?.interests || "",
    excluded: legacy?.excluded || "",
    favoriteJournals: []
  },
  saved: new Set(readStoredJson("paper-radar-saved", [])),
  journals: [],
  papers: [],
  generatedAt: null,
  latestByJournal: {},
  journalStatus: {},
  journalErrors: {}
};

const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
const escapeHtml = (value = "") => String(value).replace(/[&<>"']/g, character => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;"
}[character]));
const clean = value => String(value || "").toLowerCase().replace(/[^a-z0-9+ -]/g, " ").replace(/\s+/g, " ").trim();
const normalizeTitle = value => clean(value).replace(/\bthe\b/g, "").replace(/\s+/g, " ").trim();
const journalId = journal => journal?.id || normalizeTitle(journal?.title || journal?.display_name || "").replace(/\s+/g, "-");
const formatDate = value => value ? new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(value)) : "Not checked";
const safeUrl = value => {
  try { const url = new URL(value); return url.protocol === "https:" ? url.href : "#"; }
  catch { return "#"; }
};
const paperKey = paper => String(paper?.id || paper?.doi || paper?.url || "");

function paperPreview(paper, { compact = false } = {}) {
  const imageUrl = safeUrl(paper.image_url);
  const publisherUrl = safeUrl(paper.url);
  const label = compact ? "Paper preview" : "Graphical abstract / article preview";
  const fallback = `<span class="paper-preview-fallback" aria-hidden="true"><i></i><strong>Preview</strong><small>not available</small></span>`;
  return `<a class="paper-preview${compact ? " compact" : ""}" href="${escapeHtml(publisherUrl)}" target="_blank" rel="noopener noreferrer" aria-label="Open ${escapeHtml(paper.title)} on the publisher website">${imageUrl === "#" ? fallback : `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(label)} for ${escapeHtml(paper.title)}" loading="lazy" decoding="async" referrerpolicy="no-referrer" /><span class="paper-preview-label">${escapeHtml(label)}</span>${fallback}`}</a>`;
}

function bindPreviewFallbacks(container = document) {
  container.querySelectorAll(".paper-preview img").forEach(image => {
    const hideFallback = () => image.closest(".paper-preview")?.classList.add("image-loaded");
    if (image.complete && image.naturalWidth) hideFallback();
    image.addEventListener("load", hideFallback, { once: true });
    image.addEventListener("error", () => image.remove(), { once: true });
  });
}

const stopWords = new Set(["the", "and", "for", "with", "from", "into", "using", "use", "based", "study", "studies", "effect", "effects", "development", "design", "analysis", "novel", "approach", "applications", "application", "research", "system", "systems", "method", "methods", "results", "their", "our", "this", "that", "are", "was", "were", "have", "has", "its", "can", "may", "university", "engineering", "mechanical", "present", "student", "grade", "author", "publications", "experience", "skills"]);
const conceptFamilies = [
  { label: "micro/millirobots", specificity: 4, standalone: true, terms: ["microrobot", "microrobots", "micro robot", "micro robots", "microrobotic", "millirobot", "millirobots", "milli robot", "milli robots", "microbot", "micromachine", "micromachines", "microswimmer", "microswimmers", "untethered robot", "untethered microrobot", "microroller", "micro roller"] },
  { label: "medical soft robotics", specificity: 4, standalone: true, terms: ["medical soft robot", "medical soft robots", "surgical soft robot", "soft robotic catheter", "soft robotic implant", "vascular robot", "vascular tunneling machine", "tunneling machine", "robotic surgery"] },
  { label: "soft robotics", specificity: 3, standalone: true, terms: ["soft robot", "soft robots", "soft robotic", "hydrogel robot", "continuum robot", "shape morphing robot", "shape-morphing robot", "bioinspired robot", "liquid crystal elastomer robot"] },
  { label: "drug delivery", specificity: 3, standalone: true, terms: ["drug delivery", "drug-delivery", "targeted delivery", "controlled release", "on demand release", "on-demand release", "therapeutic delivery", "cargo delivery", "drug carrier"] },
  { label: "microfluidics", specificity: 3, standalone: true, terms: ["microfluidic", "microfluidics", "lab on a chip", "lab-on-a-chip", "droplet microfluidic", "droplet microfluidics", "flow focusing", "microchannel", "microchannels", "organ on a chip", "organ-on-a-chip", "microphysiological system", "acoustofluidic", "optofluidic"] },
  { label: "diagnostics", specificity: 2, standalone: true, terms: ["diagnostic", "diagnostics", "biosensor", "point of care", "point-of-care", "diagnostic assay", "liquid biopsy", "biomarker detection", "microfluidic detection"] },
  { label: "dropletronics", specificity: 4, standalone: true, terms: ["dropletronic", "dropletronics", "droplet electronic", "droplet electronics", "droplet circuit", "fluidic circuit", "fluidic logic", "liquid droplet logic", "droplet network"] },
  { label: "hydrogels", specificity: 1, standalone: false, broad: true, terms: ["hydrogel", "hydrogels", "alginate", "biogel", "soft biomaterial", "injectable gel"] },
  { label: "magnetic actuation", specificity: 3, standalone: true, terms: ["magnetic actuation", "magnetically actuated", "magnetic robot", "magnetic microrobot", "rotating magnetic field", "janus microrobot"] },
  { label: "ultrasound/acoustics", specificity: 3, standalone: true, terms: ["ultrasound", "ultrasonic", "acoustic actuation", "acoustically actuated", "focused ultrasound", "acoustic streaming", "acoustofluidic", "acoustofluidics"] },
  { label: "neuromodulation", specificity: 4, standalone: true, terms: ["neuromodulation", "neurostimulation", "neural stimulation", "nerve stimulation", "peripheral nerve stimulation", "bioelectronic medicine"] },
  { label: "piezoelectric materials", specificity: 2, standalone: true, terms: ["piezoelectric", "piezoelectricity", "barium titanate", "batio3", "piezoelectric nanoparticle"] },
  { label: "iontronics", specificity: 3, standalone: true, terms: ["iontronic", "iontronics", "ionotronic", "ionotronics", "ionic device", "ionic transistor", "ionic sensor", "ionic actuator", "ion transport"] },
  { label: "particle/cell separation", specificity: 3, standalone: true, terms: ["particle separation", "cell separation", "deterministic lateral displacement", "inertial microfluidics", "circulating tumor cell"] },
  { label: "biomaterials", specificity: 1, standalone: false, broad: true, terms: ["biomaterial", "biomaterials", "tissue engineering", "scaffold", "regenerative medicine"] },
  { label: "micro/nanofabrication", specificity: 2, standalone: false, terms: ["microfabrication", "nanofabrication", "two photon polymerization", "soft lithography", "3d printing"] }
];

const nonResearchTitle = /^(author correction|correction|publisher correction|retraction|retraction note|editorial expression of concern|briefing|daily briefing|books? in brief|obituary|news and views|research highlight)/i;

function hasExact(text, value) {
  return (` ${clean(text)} `).includes(` ${clean(value)} `);
}

function frequentTerms(text, limit = 25) {
  const words = (clean(text).match(/[a-z][a-z0-9-]{2,}/g) || []).filter(word => word.length > 3 && !stopWords.has(word));
  const counts = {};
  words.forEach(word => { counts[word] = (counts[word] || 0) + 1; });
  return Object.entries(counts).sort((a, b) => b[1] - a[1]).slice(0, limit).map(([word]) => word);
}

function profileModel() {
  const interests = clean(state.profile.interests);
  const cv = clean((state.profile.cvText || "").slice(0, 30000));
  const explicitPhrases = String(state.profile.interests || "").split(/[,;\n]/).map(clean).filter(value => value.length >= 4);
  const explicitTerms = frequentTerms(interests || cv, 30);
  const activeFamilies = conceptFamilies.filter(family => family.terms.some(term => hasExact(`${interests} ${cv}`, term))).map(family => ({
    ...family,
    priority: family.terms.some(term => hasExact(interests, term)) ? 3 : 1
  }));
  return { interests, explicitPhrases, explicitTerms, activeFamilies };
}

function scorePaper(paper, model) {
  const title = clean(paper.title);
  const abstract = clean(paper.abstract || paper.summary);
  const text = `${title} ${abstract}`;
  const excluded = String(state.profile.excluded || "").split(/[,;\n]/).map(clean).filter(Boolean);
  if (excluded.some(term => hasExact(text, term))) return null;
  if (nonResearchTitle.test(title) || String(paper.doi || "").toLowerCase().includes("/d41586-")) return null;

  let raw = 0;
  let titleSignals = 0;
  let abstractSignals = 0;
  const evidence = [];

  model.activeFamilies.forEach(family => {
    const titleTerms = family.terms.filter(term => hasExact(title, term));
    const abstractTerms = family.terms.filter(term => hasExact(abstract, term));
    if (!titleTerms.length && !abstractTerms.length) return;
    const points = titleTerms.length
      ? 12 + family.specificity * 4 + (family.priority - 1) * 3
      : 3 + family.specificity + (family.priority - 1) * 2;
    raw += points + Math.min(4, titleTerms.length + abstractTerms.length - 1);
    if (titleTerms.length) titleSignals += 1;
    else abstractSignals += 1;
    evidence.push({ value: family.label, points, title: Boolean(titleTerms.length), family });
  });

  model.explicitPhrases.forEach(phrase => {
    if (phrase.split(" ").length < 2 || conceptFamilies.some(family => family.terms.some(term => hasExact(phrase, term)))) return;
    const inTitle = hasExact(title, phrase);
    const inAbstract = hasExact(abstract, phrase);
    if (!inTitle && !inAbstract) return;
    const points = inTitle ? 18 : 6;
    raw += points;
    if (inTitle) titleSignals += 1;
    else abstractSignals += 1;
    evidence.push({ value: phrase, points, title: inTitle, family: { specificity: 3, standalone: true } });
  });

  const uniqueEvidence = evidence.filter((item, index, list) => list.findIndex(other => other.value === item.value) === index);
  const directSpecificTitle = uniqueEvidence.some(item => item.title && item.family.standalone && item.family.specificity >= 2);
  const broadTitle = uniqueEvidence.some(item => item.title && item.family.broad);
  const multiConcept = uniqueEvidence.length >= 2 && (titleSignals >= 1 || abstractSignals >= 2);
  const supportedBroad = broadTitle && uniqueEvidence.some(item => item.value !== "hydrogels" && item.value !== "biomaterials");
  const broadOnly = uniqueEvidence.length === 1 && broadTitle;

  if (!directSpecificTitle && !multiConcept && !supportedBroad && !broadOnly) return null;

  const strong = directSpecificTitle || titleSignals >= 2 || uniqueEvidence.length >= 3;
  const hits = uniqueEvidence.sort((a, b) => b.points - a.points).slice(0, 5).map(item => item.value);
  const value = strong
    ? Math.min(98, 80 + Math.round(Math.max(0, raw - 20) * 0.45))
    : Math.min(79, 48 + Math.round(raw * 0.7));
  return {
    tier: strong ? "strong" : "candidate",
    value,
    hits,
    explanation: titleSignals
      ? `${titleSignals} title concept${titleSignals === 1 ? "" : "s"}${abstractSignals ? ` plus ${abstractSignals} abstract concept${abstractSignals === 1 ? "" : "s"}` : ""}`
      : `${abstractSignals} supporting concepts in the abstract`
  };
}

function saveProfile() {
  localStorage.setItem(STORAGE_KEY, JSON.stringify(state.profile));
}

function cloudProfile() {
  return {
    interests: state.profile.interests,
    excluded: state.profile.excluded,
    favorite_journal_ids: state.profile.favoriteJournals.map(journal => journal.id),
    saved_paper_ids: [...state.saved]
  };
}

async function syncProfileToAccount({ showStatus = false } = {}) {
  if (!window.paperFlareAuth?.isSignedIn()) return false;
  try {
    await window.paperFlareAuth.saveProfile(cloudProfile());
    if (showStatus) $("#save-status").textContent = "Profile synced to your account";
    return true;
  } catch (error) {
    if (showStatus) $("#save-status").textContent = `${error.message} Saved in this browser only.`;
    console.error(error);
    return false;
  }
}

async function syncProfileFromAccount() {
  if (!window.paperFlareAuth?.isSignedIn() || !state.journals.length) return;
  try {
    const remote = await window.paperFlareAuth.loadProfile();
    const remoteIsEmpty = remote && !remote.interests?.trim() && !(remote.favorite_journal_ids || []).length && !(remote.saved_paper_ids || []).length;
    if (!remote || remoteIsEmpty) {
      await syncProfileToAccount();
      return;
    }
    state.profile.interests = remote.interests || "";
    state.profile.setupComplete = Boolean(state.profile.interests || state.profile.cvText);
    state.profile.excluded = remote.excluded || "";
    const selected = new Set(remote.favorite_journal_ids || []);
    state.profile.favoriteJournals = state.journals.filter(journal => selected.has(journal.id));
    state.saved = new Set(remote.saved_paper_ids || []);
    saveProfile();
    localStorage.setItem("paper-radar-saved", JSON.stringify([...state.saved]));
    populateProfile();
    renderFavorites();
    if (!$("#journals-view").classList.contains("hidden")) searchJournals();
    renderStarredPapers();
    $("#feed-status").textContent = "Your CatchPapers profile is synced.";
  } catch (error) {
    console.error("Account profile sync failed", error);
  }
}

async function loadPublisherData(force = false) {
  const suffix = force ? `?t=${Date.now()}` : "";
  const [journalsResponse, papersResponse] = await Promise.all([
    fetch(`data/journals.json${suffix}`, { cache: "no-store" }),
    fetch(`data/papers.json${suffix}`, { cache: "no-store" })
  ]);
  if (!journalsResponse.ok || !papersResponse.ok) throw new Error("Publisher data is unavailable");
  state.journals = await journalsResponse.json();
  const snapshot = await papersResponse.json();
  state.papers = snapshot.papers || [];
  state.generatedAt = snapshot.generated_at || null;
  state.latestByJournal = snapshot.latest_by_journal || {};
  state.journalStatus = snapshot.journal_status || {};
  state.journalErrors = snapshot.errors || {};
  migrateFavorites();
  renderStarredPapers();
}

function migrateFavorites() {
  const names = new Set((state.profile.favoriteJournals || []).map(item => normalizeTitle(item.title || item.display_name)));
  state.profile.favoriteJournals = state.journals.filter(journal => names.has(normalizeTitle(journal.title)));
  saveProfile();
}

function updateSetupAction() {
  const ready = state.profile.setupComplete ?? Boolean(state.profile.interests);
  $("#catch-button").classList.toggle("hidden", ready);
  $("#refresh-button").classList.toggle("hidden", !ready);
  $("#edit-setup").classList.toggle("hidden", !ready);
}

function showView(name) {
  $$(".view").forEach(view => view.classList.toggle("hidden", view.id !== `${name}-view`));
  if (name === "journals") {
    renderFavorites();
    searchJournals();
  }
  $("#main-content").focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

$$("[data-view]").forEach(button => button.addEventListener("click", () => showView(button.dataset.view)));
$$("[data-go-profile]").forEach(button => button.addEventListener("click", () => showView("profile")));
$$("[data-go-journals]").forEach(button => button.addEventListener("click", () => showView("journals")));

function showPaperTab(name) {
  $$("[data-paper-tab]").forEach(button => {
    const selected = button.dataset.paperTab === name;
    button.classList.toggle("active", selected);
    button.setAttribute("aria-selected", String(selected));
  });
  $("#relevant-papers-panel").classList.toggle("hidden", name !== "relevant");
  $("#favorite-papers-panel").classList.toggle("hidden", name !== "favorites");
  if (name === "favorites") renderStarredPapers();
}

$$("[data-paper-tab]").forEach(button => button.addEventListener("click", () => showPaperTab(button.dataset.paperTab)));

function populateProfile() {
  $("#cv-text").value = state.profile.cvText;
  $("#interests").value = state.profile.interests;
  $("#excluded").value = state.profile.excluded;
  updateFavoriteSummaries();
  updateSetupAction();
}

function updateFavoriteSummaries() {
  const count = state.profile.favoriteJournals.length;
  $("#favorites-count").textContent = `${count} journal${count === 1 ? "" : "s"} selected`;
  const addAllButton = $("#add-all-journals");
  if (addAllButton) {
    const selectedIds = new Set(state.profile.favoriteJournals.map(journal => journal.id));
    addAllButton.disabled = state.journals.every(journal => selectedIds.has(journal.id));
  }
  $("#journal-warning").classList.toggle("hidden", !state.profile.setupComplete || count > 0);
}

function journalCard(journal, { favorite = false } = {}) {
  const latest = state.latestByJournal[journal.id];
  return `<article class="journal-card"><div><div class="journal-type">${escapeHtml(journal.publisher || "Publisher website")}</div><h3>${escapeHtml(journal.title)}</h3><p>${escapeHtml(journal.frequency || "Checked daily")} · Direct publisher source</p><small>${latest ? `Latest publisher item: ${escapeHtml(formatDate(latest))}` : "Awaiting first publisher-page update"}</small></div><button class="${favorite ? "remove-journal secondary" : "add-favorite primary"}" data-id="${escapeHtml(journal.id)}">${favorite ? "Remove" : "Add to favorites"}</button></article>`;
}

function saveJournalSelection() {
  saveProfile();
  syncProfileToAccount();
  renderFavorites();
  searchJournals();
}

function bindJournalButtons(container, journals) {
  container.querySelectorAll(".add-favorite").forEach(button => button.addEventListener("click", () => {
    const journal = journals.find(item => item.id === button.dataset.id);
    if (journal && !state.profile.favoriteJournals.some(item => item.id === journal.id)) {
      state.profile.favoriteJournals.push(journal);
      saveJournalSelection();
    }
  }));
  container.querySelectorAll(".remove-journal").forEach(button => button.addEventListener("click", () => {
    state.profile.favoriteJournals = state.profile.favoriteJournals.filter(item => item.id !== button.dataset.id);
    saveJournalSelection();
  }));
}

function renderFavorites() {
  const box = $("#favorite-journals");
  const favorites = state.profile.favoriteJournals;
  box.innerHTML = favorites.length ? favorites.map(journal => journalCard(journal, { favorite: true })).join("") : `<div class="empty compact"><h3>No favorite journals yet</h3><p>Search above and add journals to make your feed journal-specific.</p></div>`;
  bindJournalButtons(box, favorites);
  updateFavoriteSummaries();
  $("#last-checked").textContent = state.generatedAt ? `Publisher pages updated: ${formatDate(state.generatedAt)}` : "Publisher pages have not been indexed yet";
}

function searchJournals() {
  const terms = clean($("#journal-search").value).split(" ").filter(Boolean);
  const results = state.journals.filter(journal => {
    const issn = [journal.issn, journal.print_issn, journal.eissn].flat().filter(Boolean).join(" ");
    const searchable = clean(`${journal.title} ${journal.publisher} ${issn} ${issn.replaceAll("-", "")}`);
    return terms.every(term => searchable.includes(term));
  });
  const selectedIds = new Set(state.profile.favoriteJournals.map(journal => journal.id));
  $("#journal-results").innerHTML = results.length ? results.map(journal => journalCard(journal, { favorite: selectedIds.has(journal.id) })).join("") : `<div class="empty compact"><h3>No supported journal found</h3><p>Try a shorter journal title.</p></div>`;
  bindJournalButtons($("#journal-results"), results);
  $("#journal-search-status").textContent = `${results.length} direct publisher source${results.length === 1 ? "" : "s"}`;
}

$("#add-all-journals")?.addEventListener("click", () => {
  state.profile.favoriteJournals = [...state.journals];
  saveJournalSelection();
});
$("#journal-search-button").addEventListener("click", searchJournals);
$("#journal-search").addEventListener("input", searchJournals);
$("#journal-search").addEventListener("keydown", event => {
  if (event.key === "Enter") { event.preventDefault(); searchJournals(); }
});

async function extractPdf(file) {
  if (file.size > 10 * 1024 * 1024) throw new Error("CV files must be 10 MB or smaller.");
  const pdfjs = await import("./vendor/pdfjs/pdf.min.mjs");
  pdfjs.GlobalWorkerOptions.workerSrc = new URL("./vendor/pdfjs/pdf.worker.min.mjs", import.meta.url).href;
  const pdf = await pdfjs.getDocument({ data: await file.arrayBuffer() }).promise;
  if (pdf.numPages > 60) throw new Error("CV PDFs must contain 60 pages or fewer.");
  let text = "";
  for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber += 1) {
    const page = await pdf.getPage(pageNumber);
    const content = await page.getTextContent();
    text += `${content.items.map(item => item.str).join(" ")}\n`;
  }
  return text;
}

$("#cv-file").addEventListener("change", async event => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 10 * 1024 * 1024) {
    $("#file-label").textContent = "CV files must be 10 MB or smaller.";
    return;
  }
  $("#file-label").textContent = `Reading ${file.name}…`;
  try {
    const name = file.name.toLowerCase();
    let text;
    if (name.endsWith(".docx")) {
      const { extractDocx } = await import("./cv-docx.js");
      text = await extractDocx(file);
    } else {
      text = file.type === "application/pdf" || name.endsWith(".pdf") ? await extractPdf(file) : await file.text();
    }
    if (event.target.files[0] !== file) return;
    if (!text.trim()) throw new Error("No readable text found. Paste your CV text below.");
    $("#cv-text").value = text;
    $("#file-label").textContent = file.name;
  } catch (error) {
    if (event.target.files[0] !== file) return;
    $("#file-label").textContent = error.message || "Could not extract this file. Paste its text below.";
    console.error(error);
  }
});

$("#profile-form").addEventListener("submit", event => {
  event.preventDefault();
  state.profile.cvText = $("#cv-text").value.trim();
  state.profile.interests = $("#interests").value.trim();
  state.profile.excluded = $("#excluded").value.trim();
  if (!state.profile.interests && !state.profile.cvText) {
    $("#save-status").textContent = "Add your research interests or CV text to continue.";
    return;
  }
  $("#save-status").textContent = "";
  state.profile.setupComplete ??= !$("#edit-setup").classList.contains("hidden");
  saveProfile();
  showView("journals");
});

$("#finish-setup").addEventListener("click", () => {
  state.profile.setupComplete = true;
  saveProfile();
  syncProfileToAccount();
  updateFavoriteSummaries();
  updateSetupAction();
  $("#profile-warning").classList.add("hidden");
  $("#feed-status").textContent = "Research setup saved. Search for new papers when you are ready.";
  showView("feed");
});

const scanDialog = $("#search-progress");
const scanCancel = $("#scan-cancel");
const scanResults = $("#scan-results");
let activeSearch;

function openScan() {
  scanDialog.dataset.state = "running";
  $("#scan-title").textContent = "Searching for papers";
  scanCancel.textContent = "Cancel search";
  scanCancel.classList.remove("hidden");
  scanResults.classList.add("hidden");
  updateScan({ progress: 0, current: "Preparing journal index", journals: "0 / 0", candidates: 0, matches: 0 });
  scanDialog.showModal();
}

function updateScan({ progress, current, journals, candidates, matches }) {
  if (progress != null) {
    const value = Math.max(0, Math.min(100, Math.round(progress)));
    $("#scan-progress-bar").value = value;
    $("#scan-percent").textContent = `${value}%`;
  }
  if (current) $("#scan-current-value").textContent = current;
  if (journals) $("#scan-journals").textContent = journals;
  if (candidates != null) $("#scan-candidates").textContent = candidates.toLocaleString();
  if (matches != null) $("#scan-matches").textContent = matches.toLocaleString();
}

function endScan(status) {
  scanDialog.dataset.state = status;
  if (status === "complete") {
    $("#scan-title").textContent = "Search complete";
    updateScan({ progress: 100, current: "Ranking complete" });
    scanResults.classList.remove("hidden");
    scanCancel.classList.add("hidden");
    scanResults.focus();
  } else {
    $("#scan-title").textContent = "Search unavailable";
    updateScan({ current: "Publisher data could not be loaded. Please try again." });
    scanCancel.textContent = "Close";
    scanCancel.focus();
  }
}

function dismissScan() {
  if (scanDialog.dataset.state === "running") {
    activeSearch?.abort();
    $("#feed-status").textContent = "Search canceled.";
  }
  scanDialog.close();
}

scanCancel.addEventListener("click", dismissScan);
scanDialog.addEventListener("cancel", event => {
  event.preventDefault();
  dismissScan();
});
scanResults.addEventListener("click", () => {
  scanDialog.close();
  $("#search-results-title").focus();
});

function incompleteCoverage(journals) {
  const affected = journals.filter(journal => {
    const status = state.journalStatus[journal.id];
    return status ? status.status !== "ok" : Boolean(state.journalErrors[journal.id]);
  });
  if (!affected.length) return "";
  return ` Coverage incomplete for ${affected.length} of ${journals.length} selected journals; some results may be missing.`;
}

function renderPapers(ranked, coverageWarning = "") {
  $("#paper-list").innerHTML = ranked.map(({ paper, score }) => {
    const summary = paper.abstract || paper.summary || "Open the publisher page to read the abstract.";
    const id = paperKey(paper);
    return `<article class="paper-card">${paperPreview(paper)}<div class="score" style="--score:${score.value}"><strong>${score.value}</strong><small>RELEVANCE</small></div><div class="paper-content"><div class="paper-meta">${escapeHtml(paper.journal)} · ${escapeHtml(paper.published || "New")}${paper.stale ? " · Cached" : ""}</div><h3>${escapeHtml(paper.title)}</h3><p>${escapeHtml(summary.slice(0, 520))}</p><div class="why"><strong>Why it matches:</strong> ${escapeHtml(score.explanation)} · ${score.hits.map(escapeHtml).join(", ")}</div></div><div class="paper-actions"><button class="icon-button save-paper" data-id="${escapeHtml(id)}" title="${state.saved.has(id) ? "Remove from starred papers" : "Star paper"}" aria-label="${state.saved.has(id) ? "Remove from starred papers" : "Star paper"}">${state.saved.has(id) ? "★" : "☆"}</button><a class="icon-button" href="${escapeHtml(safeUrl(paper.url))}" target="_blank" rel="noopener noreferrer" title="Open publisher page" aria-label="Open publisher page">↗</a></div></article>`;
  }).join("");
  bindPreviewFallbacks($("#paper-list"));

  $("#empty-state").classList.toggle("hidden", ranked.length > 0);
  $("#empty-state h3").textContent = "No relevant papers found";
  $("#empty-state p").textContent = coverageWarning
    ? coverageWarning.trim() + " Try again after the affected journals refresh."
    : "Try a longer time window, more journals, or broader research interests.";
  $("#empty-state button").textContent = "Adjust my profile";
  const strongCount = ranked.filter(item => item.score.tier === "strong").length;
  $("#feed-status").textContent = (ranked.length ? `${ranked.length} relevant match${ranked.length === 1 ? "" : "es"} found (${strongCount} strong) from direct publisher data.` : "No papers passed the relevance threshold.") + coverageWarning;
  $$(".save-paper").forEach(button => button.addEventListener("click", () => {
    state.saved.has(button.dataset.id) ? state.saved.delete(button.dataset.id) : state.saved.add(button.dataset.id);
    localStorage.setItem("paper-radar-saved", JSON.stringify([...state.saved]));
    syncProfileToAccount();
    button.textContent = state.saved.has(button.dataset.id) ? "★" : "☆";
    button.title = state.saved.has(button.dataset.id) ? "Remove from starred papers" : "Star paper";
    button.setAttribute("aria-label", button.title);
    renderStarredPapers();
  }));
}

function renderStarredPapers() {
  const box = $("#favorite-paper-list");
  const count = $("#favorite-paper-count");
  const tabCount = $("#favorite-tab-count");
  if (!box || !count || !tabCount) return;
  const papersById = new Map(state.papers.map(paper => [paperKey(paper), paper]));
  const papers = [...state.saved].map(id => papersById.get(String(id))).filter(Boolean);
  const savedLabel = `${state.saved.size} saved paper${state.saved.size === 1 ? "" : "s"}`;
  count.textContent = savedLabel;
  tabCount.textContent = state.saved.size;
  if (!state.saved.size) {
    box.innerHTML = `<div class="empty favorite-empty"><div class="radar-icon">☆</div><h3>No favorite papers yet</h3><p>Use the star button on any paper in your personalized feed. It will be saved here and synchronized to your account.</p><button class="secondary" type="button" data-show-relevant>Browse new papers</button></div>`;
    box.querySelector("[data-show-relevant]")?.addEventListener("click", () => showPaperTab("relevant"));
    return;
  }
  box.innerHTML = papers.length ? papers.map(paper => {
    const id = paperKey(paper);
    const summary = paper.abstract || paper.summary || "Open the publisher page to read the abstract.";
    return `<article class="paper-card favorite-paper-card">${paperPreview(paper)}<div class="paper-content"><div class="paper-meta">${escapeHtml(paper.journal)} · ${escapeHtml(paper.published || "New")}${paper.stale ? " · Cached" : ""}</div><h3>${escapeHtml(paper.title)}</h3><p>${escapeHtml(summary.slice(0, 520))}</p></div><div class="paper-actions"><button class="icon-button unstar-paper" type="button" data-id="${escapeHtml(id)}" title="Remove from favorite papers" aria-label="Remove ${escapeHtml(paper.title)} from favorite papers">★</button><a class="icon-button" href="${escapeHtml(safeUrl(paper.url))}" target="_blank" rel="noopener noreferrer" title="Open publisher page" aria-label="Open publisher page">↗</a></div></article>`;
  }).join("") : `<div class="empty favorite-empty"><h3>Favorite papers are syncing</h3><p>Your saved-paper IDs are available, but their publisher metadata is not in the current 90-day index.</p></div>`;
  bindPreviewFallbacks(box);
  box.querySelectorAll(".unstar-paper").forEach(button => button.addEventListener("click", () => {
    state.saved.delete(button.dataset.id);
    localStorage.setItem("paper-radar-saved", JSON.stringify([...state.saved]));
    syncProfileToAccount();
    document.querySelectorAll(`.save-paper[data-id="${CSS.escape(button.dataset.id)}"]`).forEach(feedButton => {
      feedButton.textContent = "☆";
      feedButton.title = "Star paper";
      feedButton.setAttribute("aria-label", "Star paper");
    });
    renderStarredPapers();
  }));
}

async function searchPapers() {
  if (activeSearch) return;
  if (!state.profile.interests && !state.profile.cvText) {
    $("#profile-warning").classList.remove("hidden");
    return;
  }
  showPaperTab("relevant");
  activeSearch = new AbortController();
  const { signal } = activeSearch;
  $("#profile-warning").classList.add("hidden");
  $("#refresh-button").disabled = true;
  openScan();
  const minimumDisplay = wait(850);
  try {
    if (!state.journals.length) await publisherDataReady.catch(() => loadPublisherData(true));
    signal.throwIfAborted();
    if (!state.journals.length) throw new Error("The journal index is empty.");
    const days = Number($("#days-select").value);
    const cutoff = Date.now() - days * DAY;
    const journals = state.profile.favoriteJournals.length ? state.profile.favoriteJournals : state.journals;
    const journalIds = new Set(journals.map(journal => journal.id));
    const model = profileModel();
    const byJournal = new Map(journals.map(journal => [journal.id, []]));
    for (const paper of state.papers) {
      if (journalIds.has(paper.journal_id) && new Date(paper.published).getTime() >= cutoff) {
        byJournal.get(paper.journal_id).push(paper);
      }
    }
    const checked = new Map();
    let matches = 0;

    for (const [index, journal] of journals.entries()) {
      updateScan({ current: journal.title });
      await wait(70);
      signal.throwIfAborted();
      for (const paper of byJournal.get(journal.id)) {
        const key = paper.doi || paper.url || paper.id;
        const score = scorePaper(paper, model);
        if (checked.get(key)?.score) matches -= 1;
        if (score) matches += 1;
        checked.set(key, { paper, score });
      }
      updateScan({
        progress: (index + 1) * 92 / journals.length,
        journals: `${index + 1} / ${journals.length}`,
        candidates: checked.size,
        matches
      });
    }

    updateScan({ progress: 96, current: "Ranking matches" });
    const ranked = [...checked.values()].filter(item => item.score).sort((a, b) => (a.score.tier === "strong" ? 0 : 1) - (b.score.tier === "strong" ? 0 : 1) || b.score.value - a.score.value || String(b.paper.published).localeCompare(String(a.paper.published))).slice(0, 40);
    await minimumDisplay;
    signal.throwIfAborted();
    renderPapers(ranked, incompleteCoverage(journals));
    endScan("complete");
  } catch (error) {
    if (!signal.aborted) {
      $("#feed-status").textContent = "Publisher data could not be loaded. Try again shortly.";
      endScan("failed");
      console.error(error);
    }
  } finally {
    activeSearch = null;
    $("#refresh-button").disabled = false;
    if (!scanDialog.open && document.activeElement === document.body) $("#refresh-button").focus();
  }
}

$("#refresh-button").addEventListener("click", searchPapers);
$("#days-select").addEventListener("change", () => {
  $("#feed-status").textContent = "Time window changed. Check new papers to update the feed.";
});
$("#check-journals-button").addEventListener("click", async () => {
  $("#check-journals-button").disabled = true;
  $("#last-checked").textContent = "Reloading the latest publisher snapshot…";
  try {
    await loadPublisherData(true);
    renderFavorites();
    searchJournals();
    $("#feed-status").textContent = "Publisher data reloaded. Check new papers to update the feed.";
  } catch (error) {
    $("#last-checked").textContent = "Could not reload publisher data.";
  } finally {
    $("#check-journals-button").disabled = false;
  }
});

async function initialize() {
  populateProfile();
  try {
    await publisherDataReady;
    renderFavorites();
    if (!$("#journals-view").classList.contains("hidden")) searchJournals();
    await syncProfileFromAccount();
  } catch (error) {
    $("#feed-status").textContent = "Publisher index is being prepared. Try again shortly.";
    console.error(error);
  }
  updateSetupAction();
}

window.addEventListener("paperflare:session", event => {
  if (event.detail?.session?.user) syncProfileFromAccount();
  else renderStarredPapers();
});

const publisherDataReady = loadPublisherData();
initialize();
