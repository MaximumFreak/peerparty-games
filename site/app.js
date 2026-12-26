(() => {
  const PAGE_SIZE = 48;
  const REPO_URL = "https://github.com/MaximumFreak/peerparty-games";

  const state = {
    games: [],
    live: {},
    liveMeta: null,
    status: "compatible",
    modes: new Set(),
    liveOnly: false,
    sdk: "",
    minScore: 0,
    sort: "popular",
    query: "",
    shown: PAGE_SIZE,
    filtered: [],
  };

  const els = {
    grid: document.getElementById("gamesGrid"),
    search: document.getElementById("searchInput"),
    sort: document.getElementById("sortSelect"),
    sdk: document.getElementById("sdkSelect"),
    score: document.getElementById("scoreSelect"),
    liveOnly: document.getElementById("liveOnlyBtn"),
    statusTabs: document.getElementById("statusTabs"),
    modeChips: document.getElementById("modeChips"),
    resultCount: document.getElementById("resultCount"),
    updatedMeta: document.getElementById("updatedMeta"),
    loadMoreWrap: document.getElementById("loadMoreWrap"),
    loadMoreBtn: document.getElementById("loadMoreBtn"),
    statCompatible: document.getElementById("statCompatible"),
    statVerified: document.getElementById("statVerified"),
    statIncompatible: document.getElementById("statIncompatible"),
    statLive: document.getElementById("statLive"),
    statLiveLabel: document.getElementById("statLiveLabel"),
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(n) {
    if (n >= 1_000_000) return (n / 1_000_000).toFixed(1) + "M";
    if (n >= 1_000) return (n / 1_000).toFixed(n >= 10_000 ? 0 : 1) + "K";
    return String(n);
  }

  function timeAgo(iso) {
    if (!iso) return "";
    const diff = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diff < 60) return "just now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  }

  function statusBadge(status) {
    switch (status) {
      case "verified": return ['badge-verified', '✓ Verified'];
      case "tweaks": return ['badge-tweaks', '⚙ Works w/ Tweaks'];
      case "likely": return ['badge-likely', 'Likely P2P'];
      case "incompatible": return ['badge-incompatible', '✕ Incompatible'];
      default: return ['badge-unverified', 'Unverified'];
    }
  }

  function reportUrl(g) {
    const params = new URLSearchParams({
      template: "compatibility-report.yml",
      title: `[Report] ${g.title}`,
      appid: String(g.appid),
    });
    return `${REPO_URL}/issues/new?${params.toString()}`;
  }

  function cardHtml(g) {
    const [bCls, bText] = statusBadge(g.status);
    const liveCount = state.live[String(g.appid)] || 0;
    const imgUrl = `https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/${g.appid}/header.jpg`;
    const steamUrl = `https://store.steampowered.com/app/${g.appid}/`;

    let scoreHtml = "";
    if (g.review_pct !== null && g.review_pct !== undefined) {
      const sCls = g.review_pct >= 80 ? "score-good" : g.review_pct >= 65 ? "score-mid" : "score-low";
      scoreHtml = `<span class="${sCls}">${g.review_pct}%</span><span>(${fmtNum(g.review_count)})</span>`;
    }

    const metaParts = [];
    if (scoreHtml) metaParts.push(`<span>${scoreHtml}</span>`);
    if (g.max_players) metaParts.push(`<span>Up to ${g.max_players} players</span>`);
    if (g.year) metaParts.push(`<span>${g.year}</span>`);
    if (g.is_free) metaParts.push(`<span>Free</span>`);

    const modeTags = (g.modes || []).slice(0, 4).map((m) => `<span class="tag">${esc(m)}</span>`).join("");
    const sdkTags = (g.sdks || []).slice(0, 3).map((s) => `<span class="tag tag-sdk">${esc(s)}</span>`).join("");
    const acTags = (g.anticheat || []).slice(0, 2).map((a) => `<span class="tag tag-ac">⚠ ${esc(a)}</span>`).join("");

    const noteText = g.notes || (g.reasons && g.reasons[0]) || "";
    const pcgwLink = g.pcgw_url ? `<a href="${esc(g.pcgw_url)}" target="_blank" rel="noopener">PCGW</a>` : "";

    return `
      <article class="card">
        <div class="card-media">
          <img src="${imgUrl}" alt="${esc(g.title)}" loading="lazy" decoding="async" onerror="this.style.opacity='0.15'" />
          <div class="badge-row-top">
            <span class="badge ${bCls}">${bText}</span>
            ${liveCount > 0 ? `<span class="badge badge-live">● ${liveCount} online</span>` : ""}
          </div>
        </div>
        <div class="card-body">
          <h2 class="card-title"><a href="${steamUrl}" target="_blank" rel="noopener">${esc(g.title)}</a></h2>
          <div class="card-meta">${metaParts.join("")}</div>
          <div class="tags">${acTags}${modeTags}${sdkTags}</div>
          ${noteText ? `<p class="card-reason">${esc(noteText)}</p>` : ""}
          <div class="card-footer">
            <div class="card-links">
              <a href="${steamUrl}" target="_blank" rel="noopener">Steam</a>
              ${pcgwLink}
            </div>
            <a href="${reportUrl(g)}" target="_blank" rel="noopener">Report / Update</a>
          </div>
        </div>
      </article>
    `;
  }

  function applyFilters(resetPage = true) {
    if (resetPage) state.shown = PAGE_SIZE;
    const q = state.query.trim().toLowerCase();

    const out = state.games.filter((g) => {
      if (state.status === "compatible") {
        if (g.status !== "verified" && g.status !== "tweaks" && g.status !== "likely") return false;
      } else if (state.status === "verified") {
        if (g.status !== "verified" && g.status !== "tweaks") return false;
      } else if (state.status !== "all") {
        if (g.status !== state.status) return false;
      }

      if (state.liveOnly && !(state.live[String(g.appid)] > 0)) return false;

      if (state.modes.size > 0) {
        const gModes = new Set(g.modes || []);
        for (const m of state.modes) {
          if (!gModes.has(m)) return false;
        }
      }

      if (state.sdk && !(g.sdks || []).includes(state.sdk)) return false;

      if (state.minScore > 0 && ((g.review_pct ?? 0) < state.minScore)) return false;

      if (q) {
        const hay = `${g.title} ${g.appid} ${(g.sdks || []).join(" ")} ${(g.modes || []).join(" ")} ${g.notes || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });

    out.sort((a, b) => {
      const la = state.live[String(a.appid)] || 0;
      const lb = state.live[String(b.appid)] || 0;
      switch (state.sort) {
        case "live":
          return (lb - la) || (b.review_count - a.review_count);
        case "score":
          return ((b.review_pct ?? -1) - (a.review_pct ?? -1)) || (b.review_count - a.review_count);
        case "players":
          return ((b.max_players ?? 0) - (a.max_players ?? 0)) || (b.review_count - a.review_count);
        case "newest":
          return ((b.year ?? 0) - (a.year ?? 0)) || (b.review_count - a.review_count);
        case "title":
          return a.title.localeCompare(b.title);
        default: // popular (boost live & verified slightly? keep clean popularity)
          return (b.review_count - a.review_count);
      }
    });

    state.filtered = out;
    render();
  }

  function render() {
    const slice = state.filtered.slice(0, state.shown);
    els.resultCount.textContent = `Showing ${slice.length.toLocaleString()} of ${state.filtered.length.toLocaleString()} games`;

    if (slice.length === 0) {
      els.grid.innerHTML = `<div class="empty-state">No games match your current filters. Try clearing a filter or <a href="${REPO_URL}/issues/new?template=compatibility-report.yml" target="_blank" rel="noopener">submitting a report</a>.</div>`;
    } else {
      els.grid.innerHTML = slice.map(cardHtml).join("");
    }

    els.loadMoreWrap.hidden = state.shown >= state.filtered.length;
  }

  function populateSdks(games) {
    const counts = new Map();
    for (const g of games) {
      for (const s of g.sdks || []) counts.set(s, (counts.get(s) || 0) + 1);
    }
    const sorted = [...counts.entries()].sort((a, b) => b[1] - a[1]);
    for (const [sdk, cnt] of sorted) {
      const opt = document.createElement("option");
      opt.value = sdk;
      opt.textContent = `${sdk} (${cnt})`;
      els.sdk.appendChild(opt);
    }
  }

  async function loadLive(url) {
    if (!url) return;
    try {
      const res = await fetch(url + "?t=" + Math.floor(Date.now() / 60000), { cache: "no-store" });
      if (!res.ok) return;
      const data = await res.json();
      state.live = data.games || {};
      state.liveMeta = data;
      const total = data.total_peers || 0;
      els.statLive.textContent = total.toLocaleString();
      els.statLiveLabel.textContent = data.updated_at
        ? `Public Sessions online · ${timeAgo(data.updated_at)}`
        : "Public Sessions online";
      applyFilters(false);
    } catch {
      els.statLive.textContent = "0";
    }
  }

  function bindEvents() {
    let t = null;
    els.search.addEventListener("input", () => {
      clearTimeout(t);
      t = setTimeout(() => {
        state.query = els.search.value;
        applyFilters(true);
      }, 120);
    });

    els.sort.addEventListener("change", () => {
      state.sort = els.sort.value;
      applyFilters(true);
    });

    els.sdk.addEventListener("change", () => {
      state.sdk = els.sdk.value;
      applyFilters(true);
    });

    els.score.addEventListener("change", () => {
      state.minScore = Number(els.score.value) || 0;
      applyFilters(true);
    });

    els.statusTabs.addEventListener("click", (e) => {
      const btn = e.target.closest(".tab");
      if (!btn) return;
      els.statusTabs.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.status = btn.dataset.status;
      applyFilters(true);
    });

    els.modeChips.addEventListener("click", (e) => {
      const btn = e.target.closest(".chip");
      if (!btn) return;
      if (btn === els.liveOnly) {
        state.liveOnly = !state.liveOnly;
        btn.classList.toggle("active", state.liveOnly);
        if (state.liveOnly) {
          state.sort = "live";
          els.sort.value = "live";
        }
        applyFilters(true);
        return;
      }
      const mode = btn.dataset.mode;
      if (state.modes.has(mode)) {
        state.modes.delete(mode);
        btn.classList.remove("active");
      } else {
        state.modes.add(mode);
        btn.classList.add("active");
      }
      applyFilters(true);
    });

    els.loadMoreBtn.addEventListener("click", () => {
      state.shown += PAGE_SIZE;
      render();
    });
  }

  async function init() {
    bindEvents();
    try {
      const res = await fetch("data/games.json");
      const data = await res.json();
      state.games = data.games || [];
      const st = data.stats || {};
      els.statCompatible.textContent = ((st.verified || 0) + (st.tweaks || 0) + (st.likely || 0)).toLocaleString();
      els.statVerified.textContent = ((st.verified || 0) + (st.tweaks || 0)).toLocaleString();
      els.statIncompatible.textContent = (st.incompatible || 0).toLocaleString();
      if (data.generated_at) {
        els.updatedMeta.textContent = `Catalog updated ${timeAgo(data.generated_at)}`;
      }
      populateSdks(state.games);
      applyFilters(true);
      loadLive(data.live_gist_url);
    } catch (err) {
      els.resultCount.textContent = "Failed to load catalog.";
      console.error(err);
    }
  }

  init();
})();
