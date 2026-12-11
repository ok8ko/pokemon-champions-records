(() => {
  "use strict";

  const FALLBACK_ICON =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 36 36">
        <circle cx="18" cy="18" r="15" fill="#1e293b" stroke="#64748b" stroke-width="2"/>
        <path d="M3 18 H33" stroke="#64748b" stroke-width="2"/>
        <circle cx="18" cy="18" r="4" fill="#0f172a" stroke="#94a3b8" stroke-width="2"/>
      </svg>`
    );

  const TYPE_ZH = {
    Normal: "一般", Fire: "火", Water: "水", Electric: "电", Grass: "草", Ice: "冰",
    Fighting: "格斗", Poison: "毒", Ground: "地面", Flying: "飞行", Psychic: "超能",
    Bug: "虫", Rock: "岩石", Ghost: "幽灵", Dragon: "龙", Dark: "恶", Steel: "钢", Fairy: "妖精"
  };
  const ALL_TYPES = Object.keys(TYPE_ZH);

  // 攻击属性 -> 防御属性倍率表 (仅列非 1x)
  const TYPE_CHART = {
    Normal: { Rock: 0.5, Ghost: 0, Steel: 0.5 },
    Fire: { Fire: 0.5, Water: 0.5, Grass: 2, Ice: 2, Bug: 2, Rock: 0.5, Dragon: 0.5, Steel: 2 },
    Water: { Fire: 2, Water: 0.5, Grass: 0.5, Ground: 2, Rock: 2, Dragon: 0.5 },
    Electric: { Water: 2, Electric: 0.5, Grass: 0.5, Ground: 0, Flying: 2, Dragon: 0.5 },
    Grass: { Fire: 0.5, Water: 2, Grass: 0.5, Poison: 0.5, Ground: 2, Flying: 0.5, Bug: 0.5, Rock: 2, Dragon: 0.5, Steel: 0.5 },
    Ice: { Fire: 0.5, Water: 0.5, Grass: 2, Ice: 0.5, Ground: 2, Flying: 2, Dragon: 2, Steel: 0.5 },
    Fighting: { Normal: 2, Ice: 2, Poison: 0.5, Flying: 0.5, Psychic: 0.5, Bug: 0.5, Rock: 2, Ghost: 0, Dark: 2, Steel: 2, Fairy: 0.5 },
    Poison: { Grass: 2, Poison: 0.5, Ground: 0.5, Rock: 0.5, Ghost: 0.5, Steel: 0, Fairy: 2 },
    Ground: { Fire: 2, Electric: 2, Grass: 0.5, Poison: 2, Flying: 0, Bug: 0.5, Rock: 2, Steel: 2 },
    Flying: { Electric: 0.5, Grass: 2, Fighting: 2, Bug: 2, Rock: 0.5, Steel: 0.5 },
    Psychic: { Fighting: 2, Poison: 2, Psychic: 0.5, Dark: 0, Steel: 0.5 },
    Bug: { Fire: 0.5, Grass: 2, Fighting: 0.5, Poison: 0.5, Flying: 0.5, Psychic: 2, Ghost: 0.5, Dark: 2, Steel: 0.5, Fairy: 0.5 },
    Rock: { Fire: 2, Ice: 2, Fighting: 0.5, Ground: 0.5, Flying: 2, Bug: 2, Steel: 0.5 },
    Ghost: { Normal: 0, Psychic: 2, Ghost: 2, Dark: 0.5 },
    Dragon: { Dragon: 2, Steel: 0.5, Fairy: 0 },
    Dark: { Fighting: 0.5, Psychic: 2, Ghost: 2, Dark: 0.5, Fairy: 0.5 },
    Steel: { Fire: 0.5, Water: 0.5, Electric: 0.5, Ice: 2, Rock: 2, Steel: 0.5, Fairy: 2 },
    Fairy: { Fire: 0.5, Fighting: 2, Poison: 0.5, Dragon: 2, Dark: 2, Steel: 0.5 }
  };

  const state = {
    view: "live",
    globalFormat: "",
    liveSources: { windows: [], monitors: [], cameras: [] },
    liveStatus: null,
    livePollTimer: null,
    liveRoi: null,
    analyticsData: null,
    oppPairMode: "team",
    pokedex: { pokemon: [], moves: [], abilities: [], items: [], natures: [] },
    pokeIndex: new Map(),
    moveIndex: new Map(),
    abilityIndex: new Map(),
    itemIndex: new Map(),
    natureIndex: new Map(),
    parties: [],
    battles: [],
    oppTeams: [],
    // Battle form working state
    bfYourTeam: ["", "", "", "", "", ""],
    bfYourSelected: [],
    bfOppTeam: ["", "", "", "", "", ""],
    bfOppSelected: [],
    bfOppRevealed: {},
    bfTurns: [],
    // Opponent team / Party build form working state
    otPokemon: [],
    mpPokemon: [],
    showdownTarget: "opp", // "opp" | "party"
  };

  const $ = (id) => document.getElementById(id);

  function normKey(s) {
    return (s || "")
      .normalize("NFKC")
      .toLowerCase()
      .replace(/[^a-z0-9\u4e00-\u9fff\u3040-\u30ff]/g, "");
  }

  function esc(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function toast(msg, type = "ok") {
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    $("toastStack").appendChild(el);
    setTimeout(() => el.remove(), 3200);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, {
      headers: { "Content-Type": "application/json" },
      ...opts,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `请求失败 (${res.status})`);
    return data;
  }

  // ---------- Pokedex Index ----------
  function buildIndexes(dex) {
    state.pokedex = dex;
    state.pokeIndex.clear();
    for (const p of dex.pokemon || []) {
      [p.id, p.name, p.nameZh, p.nameJa].forEach((k) => {
        const nk = normKey(k);
        if (nk && !state.pokeIndex.has(nk)) state.pokeIndex.set(nk, p);
      });
    }
    state.moveIndex.clear();
    for (const m of dex.moves || []) {
      [m.id, m.name, m.nameZh, m.nameJa].forEach((k) => {
        const nk = normKey(k);
        if (nk && !state.moveIndex.has(nk)) state.moveIndex.set(nk, m);
      });
    }
    state.abilityIndex.clear();
    for (const a of dex.abilities || []) {
      [a.id, a.name, a.nameZh, a.nameJa].forEach((k) => {
        const nk = normKey(k);
        if (nk && !state.abilityIndex.has(nk)) state.abilityIndex.set(nk, a);
      });
    }
    state.itemIndex.clear();
    for (const it of dex.items || []) {
      [it.id, it.name, it.nameZh, it.nameJa].forEach((k) => {
        const nk = normKey(k);
        if (nk && !state.itemIndex.has(nk)) state.itemIndex.set(nk, it);
      });
    }
    state.natureIndex.clear();
    for (const n of dex.natures || []) {
      [n.name, n.nameZh].forEach((k) => {
        const nk = normKey(k);
        if (nk && !state.natureIndex.has(nk)) state.natureIndex.set(nk, n);
      });
    }
  }

  function findPokemon(name) {
    return state.pokeIndex.get(normKey(name)) || null;
  }
  function getIcon(name) {
    const p = findPokemon(name);
    return (p && p.icon) || FALLBACK_ICON;
  }
  function toZhPokemon(name) {
    const p = findPokemon(name);
    return p ? p.nameZh : (name || "").trim();
  }
  function toEnPokemon(name) {
    const p = findPokemon(name);
    return p ? p.name : (name || "").trim();
  }
  function toZhMove(name) {
    const m = state.moveIndex.get(normKey(name));
    return m ? m.nameZh : (name || "").trim();
  }
  function toEnMove(name) {
    const m = state.moveIndex.get(normKey(name));
    return m ? m.name : (name || "").trim();
  }
  function toZhAbility(name) {
    const a = state.abilityIndex.get(normKey(name));
    return a ? a.nameZh : (name || "").trim();
  }
  function toEnAbility(name) {
    const a = state.abilityIndex.get(normKey(name));
    return a ? a.name : (name || "").trim();
  }
  function toZhItem(name) {
    const it = state.itemIndex.get(normKey(name));
    return it ? it.nameZh : (name || "").trim();
  }
  function toEnItem(name) {
    const it = state.itemIndex.get(normKey(name));
    return it ? it.name : (name || "").trim();
  }
  function toZhNature(name) {
    const n = state.natureIndex.get(normKey(name));
    return n ? n.nameZh : (name || "").trim();
  }
  function toEnNature(name) {
    const n = state.natureIndex.get(normKey(name));
    return n ? n.name : (name || "").trim();
  }
  function toZhType(t) {
    const clean = (t || "").trim();
    if (!clean) return "";
    for (const [en, zh] of Object.entries(TYPE_ZH)) {
      if (en.toLowerCase() === clean.toLowerCase() || zh === clean) return zh;
    }
    return clean;
  }
  function toEnType(t) {
    const clean = (t || "").trim();
    for (const [en, zh] of Object.entries(TYPE_ZH)) {
      if (en.toLowerCase() === clean.toLowerCase() || zh === clean) return en;
    }
    return clean;
  }

  function renderMonChip(species, opts = {}) {
    const icon = getIcon(species);
    const label = opts.label || species;
    const cls = ["mon-chip"];
    if (opts.lead) cls.push("lead");
    else if (opts.selected) cls.push("selected");
    const badge = opts.lead ? "★" : opts.order ? `${opts.order}` : "";
    return `<span class="${cls.join(" ")}" title="${esc(label)}">
      <img class="mon-avatar" src="${esc(icon)}" onerror="this.src='${FALLBACK_ICON}'" alt="" />
      <span>${esc(label)}</span>
      ${badge ? `<small style="opacity:.8">${badge}</small>` : ""}
    </span>`;
  }

  function resultBadge(r) {
    if (r === "win") return `<span class="tag tag-win">胜 WIN</span>`;
    if (r === "lose") return `<span class="tag tag-lose">负 LOSE</span>`;
    if (r === "draw") return `<span class="tag tag-draw">平 DRAW</span>`;
    return `<span class="tag">未知</span>`;
  }
  function formatBadge(f) {
    return f === "double"
      ? `<span class="tag tag-format">双打 6选4</span>`
      : `<span class="tag tag-format">单打 6选3</span>`;
  }
  function starsText(n) {
    const k = Math.max(1, Math.min(5, Number(n) || 3));
    return "★".repeat(k) + "☆".repeat(5 - k);
  }

  // ---------- Autocomplete ----------
  let acActiveInput = null;
  let acKind = "pokemon";
  let acMatches = [];
  let acIdx = -1;
  let acOnSelect = null;

  function hideAc() {
    $("acDropdown").classList.add("hidden");
    acActiveInput = null;
    acMatches = [];
    acIdx = -1;
  }

  function searchDict(kind, query) {
    const q = normKey(query);
    if (!q) return [];
    const list =
      kind === "pokemon" ? state.pokedex.pokemon :
      kind === "move" ? state.pokedex.moves :
      kind === "item" ? state.pokedex.items :
      kind === "ability" ? state.pokedex.abilities :
      state.pokedex.natures;
    const out = [];
    for (const item of list) {
      const kZh = normKey(item.nameZh);
      const kEn = normKey(item.name);
      const kJa = normKey(item.nameJa);
      let score = 0;
      if (kZh === q || kEn === q) score = 100;
      else if (kZh.startsWith(q) || kEn.startsWith(q) || kJa.startsWith(q)) score = 60;
      else if (kZh.includes(q) || kEn.includes(q) || kJa.includes(q)) score = 20;
      if (score > 0) out.push({ item, score });
    }
    out.sort((a, b) => b.score - a.score);
    return out.slice(0, 14).map((x) => x.item);
  }

  function showAc(input, kind, onSelect) {
    const matches = searchDict(kind, input.value);
    if (!matches.length) {
      hideAc();
      return;
    }
    acActiveInput = input;
    acKind = kind;
    acMatches = matches;
    acIdx = 0;
    acOnSelect = onSelect;

    const dd = $("acDropdown");
    const rect = input.getBoundingClientRect();
    dd.style.left = `${Math.min(rect.left, window.innerWidth - 270)}px`;
    dd.style.top = `${Math.min(rect.bottom + 4, window.innerHeight - 270)}px`;
    dd.style.width = `${Math.max(rect.width, 230)}px`;
    dd.innerHTML = matches
      .map((m, i) => {
        const iconHtml =
          kind === "pokemon"
            ? `<img class="mon-avatar" src="${esc(m.icon || FALLBACK_ICON)}" onerror="this.src='${FALLBACK_ICON}'" />`
            : "";
        return `<div class="ac-item ${i === 0 ? "active" : ""}" data-ac-idx="${i}">
          ${iconHtml}
          <span>${esc(m.nameZh)}</span>
          <span class="ac-sub">${esc(m.name)}</span>
        </div>`;
      })
      .join("");
    dd.classList.remove("hidden");
  }

  function pickAc(index) {
    if (!acActiveInput || !acMatches[index]) return;
    const chosen = acMatches[index];
    acActiveInput.value = chosen.nameZh;
    const cb = acOnSelect;
    const inp = acActiveInput;
    hideAc();
    if (cb) cb(chosen.nameZh, chosen);
    inp.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function bindAutocomplete(input, kind, onSelect) {
    input.addEventListener("input", () => showAc(input, kind, onSelect));
    input.addEventListener("focus", () => {
      if (input.value.trim()) showAc(input, kind, onSelect);
    });
    input.addEventListener("keydown", (e) => {
      if ($("acDropdown").classList.contains("hidden") || acActiveInput !== input) return;
      if (e.key === "ArrowDown") {
        e.preventDefault();
        acIdx = (acIdx + 1) % acMatches.length;
        updateAcHighlight();
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        acIdx = (acIdx - 1 + acMatches.length) % acMatches.length;
        updateAcHighlight();
      } else if (e.key === "Enter") {
        e.preventDefault();
        pickAc(Math.max(0, acIdx));
      } else if (e.key === "Escape") {
        hideAc();
      }
    });
  }

  function updateAcHighlight() {
    $("acDropdown")
      .querySelectorAll(".ac-item")
      .forEach((el, idx) => el.classList.toggle("active", idx === acIdx));
  }

  $("acDropdown").addEventListener("mousedown", (e) => {
    const item = e.target.closest(".ac-item");
    if (!item) return;
    e.preventDefault();
    pickAc(Number(item.dataset.acIdx));
  });
  document.addEventListener("mousedown", (e) => {
    if (e.target !== acActiveInput && !e.target.closest("#acDropdown")) hideAc();
  });

  // ---------- 18-Type Defensive Weakness Scanner ----------
  function computeTeamWeaknesses(pokemonList) {
    const resolved = pokemonList
      .map((m) => findPokemon(typeof m === "string" ? m : m.species))
      .filter(Boolean);
    if (!resolved.length) return [];

    return ALL_TYPES.map((atkType) => {
      let weak = 0;
      let resist = 0;
      let immune = 0;
      for (const mon of resolved) {
        let mult = 1;
        for (const defType of mon.types || []) {
          const row = TYPE_CHART[atkType] || {};
          if (row[defType] !== undefined) mult *= row[defType];
        }
        if (mult === 0) immune++;
        else if (mult < 1) resist++;
        else if (mult > 1) weak++;
      }
      return {
        type: atkType,
        zh: TYPE_ZH[atkType],
        weak,
        resist,
        immune,
        score: weak * 2 - (resist + immune * 1.5),
      };
    }).sort((a, b) => b.weak - a.weak || a.resist + a.immune - (b.resist + b.immune));
  }

  function renderWeaknessScanner(containerId, pokemonList) {
    const el = $(containerId);
    const items = computeTeamWeaknesses(pokemonList);
    if (!items.length) {
      el.innerHTML = `<span class="muted">填入对手宝可梦后将自动分析其 18 属性防御弱点与联防盲点...</span>`;
      return;
    }
    const highlights = items.filter((x) => x.weak >= 2 || (x.weak >= 1 && x.resist + x.immune === 0));
    const display = highlights.length ? highlights.slice(0, 10) : items.slice(0, 8);
    el.innerHTML = display
      .map((x) => {
        const blind = x.weak >= 2 && x.resist + x.immune === 0;
        const cls = blind || x.weak >= 3 ? "danger" : x.weak >= 2 ? "warn" : "safe";
        const tag = blind ? " · 盲点!" : "";
        return `<span class="weak-pill ${cls}" title="${x.zh}属性：对手 ${x.weak} 弱 / ${x.resist} 抗 / ${x.immune} 免">
          <strong>${x.zh}</strong>
          <span>${x.weak}弱 / ${x.resist + x.immune}抗免${tag}</span>
        </span>`;
      })
      .join("");
  }

  // ---------- Showdown Import / Export ----------
  function parseShowdownText(raw) {
    const blocks = (raw || "")
      .replace(/\r/g, "")
      .trim()
      .split(/\n\s*\n/)
      .filter((b) => b.trim());
    const mons = [];
    for (const block of blocks.slice(0, 6)) {
      const lines = block.split("\n").map((l) => l.trim()).filter(Boolean);
      if (!lines.length) continue;
      let first = lines[0];
      let item = "";
      if (first.includes("@")) {
        const parts = first.split("@");
        first = parts[0].trim();
        item = toZhItem(parts.slice(1).join("@").trim());
      }
      // Remove gender (M)/(F) and nickname "Nick (Species)"
      first = first.replace(/\s*\((M|F)\)\s*$/i, "").trim();
      const nickMatch = first.match(/\(([^()]+)\)\s*$/);
      if (nickMatch && findPokemon(nickMatch[1])) {
        first = nickMatch[1].trim();
      }
      const mon = {
        species: toZhPokemon(first),
        item,
        ability: "",
        nature: "",
        tera_type: "",
        evs: "",
        moves: [],
        notes: "",
      };
      for (const line of lines.slice(1)) {
        if (/^(Ability|特性)\s*[:：]/i.test(line)) {
          mon.ability = toZhAbility(line.replace(/^(Ability|特性)\s*[:：]\s*/i, ""));
        } else if (/^(Tera Type|太晶属性)\s*[:：]/i.test(line)) {
          mon.tera_type = toZhType(line.replace(/^(Tera Type|太晶属性)\s*[:：]\s*/i, ""));
        } else if (/^(EVs|努力值)\s*[:：]/i.test(line)) {
          mon.evs = line.replace(/^(EVs|努力值)\s*[:：]\s*/i, "").trim();
        } else if (/Nature$/i.test(line)) {
          mon.nature = toZhNature(line.replace(/\s*Nature$/i, "").trim());
        } else if (/^(性格)\s*[:：]/i.test(line)) {
          mon.nature = toZhNature(line.replace(/^(性格)\s*[:：]\s*/i, ""));
        } else if (/^[-•]\s*/.test(line)) {
          const mv = toZhMove(line.replace(/^[-•]\s*/, "").trim());
          if (mv && mon.moves.length < 4) mon.moves.push(mv);
        }
      }
      mons.push(mon);
    }
    return mons;
  }

  function exportShowdownText(mons) {
    return (mons || [])
      .filter((m) => m && m.species)
      .map((m) => {
        const lines = [];
        const sp = toEnPokemon(m.species);
        const it = m.item ? ` @ ${toEnItem(m.item)}` : "";
        lines.push(`${sp}${it}`);
        if (m.ability) lines.push(`Ability: ${toEnAbility(m.ability)}`);
        if (m.tera_type) lines.push(`Tera Type: ${toEnType(m.tera_type)}`);
        if (m.evs) lines.push(`EVs: ${m.evs}`);
        if (m.nature) lines.push(`${toEnNature(m.nature)} Nature`);
        for (const mv of m.moves || []) {
          if (mv) lines.push(`- ${toEnMove(mv)}`);
        }
        return lines.join("\n");
      })
      .join("\n\n");
  }

  // ---------- Views & Navigation ----------
  const VIEW_TITLES = {
    live: "实时 OCR 捕捉",
    dashboard: "数据总览",
    battles: "对战记录与录入",
    opponents: "对手队伍数据库",
    parties: "我的队伍",
    analytics: "环境与选出分析",
  };

  function switchView(view) {
    state.view = view;
    $("pageTitle").textContent = VIEW_TITLES[view] || "实时 OCR 捕捉";
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === `view-${view}`));
    refreshCurrentView();
  }

  async function refreshCurrentView() {
    try {
      await loadHeaderCounts();
      if (state.view === "live") await loadLiveView();
      else if (state.view === "dashboard") await loadDashboard();
      else if (state.view === "battles") await loadBattles();
      else if (state.view === "opponents") await loadOppTeams();
      else if (state.view === "parties") await loadParties();
      else if (state.view === "analytics") await loadAnalytics();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  async function loadHeaderCounts() {
    const q = state.globalFormat ? `?format=${state.globalFormat}` : "";
    const d = await api(`/api/dashboard${q}`);
    $("badgeBattles").textContent = d.total_battles;
    $("badgeOpponents").textContent = d.opponent_teams_count;
    $("badgeParties").textContent = d.my_parties_count;
    return d;
  }

  // ---------- Dashboard ----------
  async function loadDashboard() {
    const q = state.globalFormat ? `?format=${state.globalFormat}` : "";
    const d = await api(`/api/dashboard${q}`);
    $("kpiRating").textContent = d.current_rating !== null ? d.current_rating.toFixed(1) : "--";
    $("kpiStreak").textContent = d.streak_len
      ? `${d.streak_len} 连${d.streak_type === "win" ? "胜 🔥" : "败"}`
      : "暂无连胜记录";
    $("kpiWinRate").textContent = `${d.win_rate}%`;
    $("kpiRecord").textContent = `${d.wins} 胜 · ${d.losses} 负 · ${d.draws} 平`;
    $("kpiTotalBattles").textContent = d.total_battles;
    $("kpiOppCount").textContent = d.opponent_teams_count;
    $("kpiPartyCount").textContent = `我的队伍：${d.my_parties_count} 支`;
    $("badgeBattles").textContent = d.total_battles;
    $("badgeOpponents").textContent = d.opponent_teams_count;
    $("badgeParties").textContent = d.my_parties_count;

    drawRatingChart(d.rating_history || []);

    const list = $("recentBattlesList");
    if (!d.recent_battles.length) {
      list.innerHTML = `<div class="empty-state">还没有对战记录，点击右上角「记录新对战」开始吧！</div>`;
      return;
    }
    list.innerHTML = d.recent_battles
      .map(
        (b) => `<div class="compact-row" data-edit-battle="${b.id}">
          <div class="battle-meta">
            ${resultBadge(b.win_or_lose)}
            ${formatBadge(b.battle_format)}
            <strong>vs ${esc(b.opponent_name || "匿名对手")}</strong>
            <span class="muted">${esc(b.created_at)}</span>
          </div>
          <div class="mon-row">
            ${(b.opponent_team || []).slice(0, 4).map((sp) => `<img class="mon-avatar" src="${esc(getIcon(sp))}" onerror="this.src='${FALLBACK_ICON}'" title="${esc(sp)}" />`).join("")}
          </div>
        </div>`
      )
      .join("");
  }

  function drawRatingChart(history) {
    const canvas = $("ratingChart");
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(320, Math.floor(rect.width || 600));
    const h = 240;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    const isLight = document.documentElement.dataset.theme === "light";
    const gridColor = isLight ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.14)";
    const textColor = isLight ? "#64748b" : "#94a3b8";

    if (!history.length) {
      ctx.fillStyle = textColor;
      ctx.font = "13px Microsoft YaHei UI, sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("录入带 Rating 的对战后将自动绘制排位曲线", w / 2, h / 2);
      return;
    }

    const pad = { top: 20, right: 20, bottom: 28, left: 48 };
    const cw = w - pad.left - pad.right;
    const ch = h - pad.top - pad.bottom;

    const vals = history.map((x) => x.rating);
    let minV = Math.min(...vals);
    let maxV = Math.max(...vals);
    if (maxV - minV < 20) {
      minV -= 15;
      maxV += 15;
    } else {
      const m = (maxV - minV) * 0.12;
      minV -= m;
      maxV += m;
    }

    // Grid lines
    ctx.strokeStyle = gridColor;
    ctx.lineWidth = 1;
    ctx.fillStyle = textColor;
    ctx.font = "11px sans-serif";
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (ch / 4) * i;
      const v = maxV - ((maxV - minV) / 4) * i;
      ctx.beginPath();
      ctx.moveTo(pad.left, y);
      ctx.lineTo(w - pad.right, y);
      ctx.stroke();
      ctx.fillText(v.toFixed(0), pad.left - 8, y + 4);
    }

    const pts = history.map((item, i) => {
      const x = history.length === 1 ? pad.left + cw / 2 : pad.left + (cw / (history.length - 1)) * i;
      const y = pad.top + ((maxV - item.rating) / (maxV - minV)) * ch;
      return { x, y, item };
    });

    // Area gradient
    const grad = ctx.createLinearGradient(0, pad.top, 0, pad.top + ch);
    grad.addColorStop(0, "rgba(56, 189, 248, 0.28)");
    grad.addColorStop(1, "rgba(56, 189, 248, 0.0)");
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pad.top + ch);
    pts.forEach((p) => ctx.lineTo(p.x, p.y));
    ctx.lineTo(pts[pts.length - 1].x, pad.top + ch);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Line
    ctx.beginPath();
    pts.forEach((p, i) => (i === 0 ? ctx.moveTo(p.x, p.y) : ctx.lineTo(p.x, p.y)));
    ctx.strokeStyle = "#38bdf8";
    ctx.lineWidth = 2.5;
    ctx.stroke();

    // Dots
    pts.forEach((p) => {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = p.item.result === "win" ? "#22c55e" : p.item.result === "lose" ? "#ef4444" : "#94a3b8";
      ctx.fill();
      ctx.strokeStyle = isLight ? "#fff" : "#0b1120";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });
  }

  // ---------- Battles List ----------
  async function loadBattles() {
    const params = new URLSearchParams();
    if (state.globalFormat) params.set("format", state.globalFormat);
    const resFilter = $("battleResultFilter").value;
    if (resFilter) params.set("result", resFilter);
    const q = $("battleSearch").value.trim();
    if (q) params.set("q", q);

    const data = await api(`/api/battles?${params.toString()}`);
    state.battles = data.battles || [];
    const el = $("battlesList");
    if (!state.battles.length) {
      el.innerHTML = `<div class="empty-state">未找到符合条件的对战记录。</div>`;
      return;
    }

    el.innerHTML = state.battles
      .map((b) => {
        const leadN = b.battle_format === "double" ? 2 : 1;
        const yourChips = (b.your_team || []).map((sp) => {
          const idx = (b.your_selected || []).indexOf(sp);
          return renderMonChip(sp, { selected: idx >= 0, lead: idx >= 0 && idx < leadN, order: idx >= 0 ? idx + 1 : 0 });
        });
        const oppChips = (b.opponent_team || []).map((sp) => {
          const idx = (b.opponent_selected || []).indexOf(sp);
          return renderMonChip(sp, { selected: idx >= 0, lead: idx >= 0 && idx < leadN, order: idx >= 0 ? idx + 1 : 0 });
        });
        const ratingStr =
          b.player_start_rating != null || b.player_end_rating != null
            ? `<span class="tag">R: ${b.player_start_rating ?? "?"} → ${b.player_end_rating ?? "?"}</span>`
            : "";
        const oppRatingStr = b.opponent_rating != null ? `<span class="muted">(R ${b.opponent_rating})</span>` : "";
        const savedBtn = b.opponent_team_id
          ? `<button class="btn btn-ghost btn-xs" data-open-opp="${b.opponent_team_id}">🗃️ 查看已存对手库</button>`
          : `<button class="btn btn-accent btn-xs" data-save-opp-from-battle="${b.id}">＋ 存入对手库</button>`;

        return `<article class="battle-card">
          <div class="battle-card-top">
            <div class="battle-meta">
              ${resultBadge(b.win_or_lose)}
              ${formatBadge(b.battle_format)}
              <strong>vs ${esc(b.opponent_name || "匿名对手")}</strong>
              ${oppRatingStr}
              ${ratingStr}
              <span class="muted">${esc(b.created_at)}</span>
              ${(b.tags || []).map((t) => `<span class="tag">#${esc(t)}</span>`).join("")}
            </div>
            <div class="battle-actions">
              ${savedBtn}
              <button class="btn btn-ghost btn-xs" data-edit-battle="${b.id}">编辑 / 复盘</button>
              <button class="btn btn-danger btn-xs" data-del-battle="${b.id}">删除</button>
            </div>
          </div>
          <div class="battle-teams">
            <div>
              <div class="team-label">我方阵容（高亮为出战，★为首发）</div>
              <div class="mon-row">${yourChips.join("") || '<span class="muted">未填写</span>'}</div>
            </div>
            <div class="vs-badge">VS</div>
            <div>
              <div class="team-label">对手阵容</div>
              <div class="mon-row">${oppChips.join("") || '<span class="muted">未填写</span>'}</div>
            </div>
          </div>
          ${b.memo ? `<div class="battle-memo">📝 ${esc(b.memo)}</div>` : ""}
        </article>`;
      })
      .join("");
  }

  // ---------- Opponent Teams Database ----------
  async function loadOppTeams() {
    const params = new URLSearchParams();
    if (state.globalFormat) params.set("format", state.globalFormat);
    const arch = $("oppArchetypeFilter").value;
    if (arch) params.set("archetype", arch);
    if ($("oppStarredOnly").checked) params.set("starred", "1");
    const q = $("oppSearch").value.trim();
    if (q) params.set("q", q);

    const data = await api(`/api/opponent-teams?${params.toString()}`);
    state.oppTeams = data.teams || [];
    const el = $("oppTeamsGrid");
    if (!state.oppTeams.length) {
      el.innerHTML = `<div class="empty-state">对手队伍库暂无匹配记录。可在录入对战时勾选“保存对手队伍到数据库”，或点击右上角手动收藏。</div>`;
      return;
    }

    el.innerHTML = state.oppTeams
      .map((t) => {
        const st = t.battle_stats || { battles: 0, wins: 0, losses: 0 };
        const recText = st.battles ? `交手 ${st.battles} 场 (${st.wins}胜${st.losses}负)` : `遭遇 ${t.encounter_count} 次`;
        const monsHtml = (t.pokemon || [])
          .slice(0, 6)
          .map((m) => {
            const subParts = [m.item, (m.moves || []).slice(0, 2).join("/")].filter(Boolean);
            return `<div class="opp-mon-mini">
              <img class="mon-avatar-lg" src="${esc(getIcon(m.species))}" onerror="this.src='${FALLBACK_ICON}'" alt="" />
              <div class="opp-mon-mini-info">
                <div class="opp-mon-mini-name">${esc(m.species || "未知")}</div>
                <div class="opp-mon-mini-sub">${esc(subParts.join(" · ") || m.ability || "待补充配置")}</div>
              </div>
            </div>`;
          })
          .join("");

        return `<article class="opp-card ${t.is_starred ? "starred" : ""}">
          <div class="opp-card-head">
            <div>
              <div class="opp-card-title">${esc(t.name)}</div>
              <div class="opp-card-sub">
                ${t.opponent_name ? `对手：${esc(t.opponent_name)} · ` : ""}
                ${t.opponent_rating != null ? `R ${t.opponent_rating} · ` : ""}
                ${recText}
              </div>
            </div>
            <button class="btn btn-icon" data-toggle-star="${t.id}" title="${t.is_starred ? "取消标星" : "重点收藏"}">${t.is_starred ? "⭐" : "☆"}</button>
          </div>
          <div class="battle-meta">
            ${formatBadge(t.battle_format)}
            <span class="tag tag-archetype">${esc(t.archetype)}</span>
            <span class="stars" title="威胁等级 ${t.threat_level}/5">${starsText(t.threat_level)}</span>
            ${(t.tags || []).map((tg) => `<span class="tag">#${esc(tg)}</span>`).join("")}
          </div>
          <div class="opp-mon-grid">${monsHtml}</div>
          ${t.counter_notes ? `<div class="opp-notes-box">💡 对策：${esc(t.counter_notes)}</div>` : ""}
          <div class="opp-card-foot">
            <span class="muted">更新于 ${esc(t.updated_at)}</span>
            <div class="battle-actions">
              <button class="btn btn-ghost btn-xs" data-copy-opp-sd="${t.id}">复制 Showdown</button>
              <button class="btn btn-accent btn-xs" data-open-opp="${t.id}">查看 / 编辑配置</button>
            </div>
          </div>
        </article>`;
      })
      .join("");
  }

  // ---------- My Parties ----------
  async function loadParties() {
    const data = await api("/api/my-parties");
    state.parties = data.parties || [];
    const el = $("partiesGrid");
    if (!state.parties.length) {
      el.innerHTML = `<div class="empty-state">还没有保存自己的队伍，点击「新建我的队伍」创建一支吧！</div>`;
      return;
    }
    el.innerHTML = state.parties
      .map((p) => {
        const monsHtml = (p.pokemon || [])
          .slice(0, 6)
          .map(
            (m) => `<div class="opp-mon-mini">
              <img class="mon-avatar-lg" src="${esc(getIcon(m.species))}" onerror="this.src='${FALLBACK_ICON}'" alt="" />
              <div class="opp-mon-mini-info">
                <div class="opp-mon-mini-name">${esc(m.species || "未知")}</div>
                <div class="opp-mon-mini-sub">${esc([m.item, m.tera_type ? `太晶${m.tera_type}` : ""].filter(Boolean).join(" · ") || m.ability || "")}</div>
              </div>
            </div>`
          )
          .join("");
        return `<article class="opp-card ${p.is_active ? "active-party" : ""}">
          <div class="opp-card-head">
            <div>
              <div class="opp-card-title">${esc(p.name)}</div>
              <div class="opp-card-sub">${esc(p.season)} · ${esc(p.regulation)}</div>
            </div>
            ${p.is_active ? `<span class="tag tag-win">当前使用中</span>` : `<button class="btn btn-ghost btn-xs" data-activate-party="${p.id}">设为当前队伍</button>`}
          </div>
          <div class="battle-meta">${formatBadge(p.battle_format)}</div>
          <div class="opp-mon-grid">${monsHtml}</div>
          ${p.strategy_notes ? `<div class="opp-notes-box">📋 ${esc(p.strategy_notes)}</div>` : ""}
          <div class="opp-card-foot">
            <span class="muted">更新于 ${esc(p.updated_at)}</span>
            <button class="btn btn-primary btn-xs" data-edit-party="${p.id}">编辑队伍</button>
          </div>
        </article>`;
      })
      .join("");
  }

  // ---------- Analytics ----------
  function renderComboList(containerId, list, opts = {}) {
    const el = $(containerId);
    if (!list || !list.length) {
      el.innerHTML = `<div class="muted" style="padding:12px 4px">${esc(opts.emptyText || "暂无足够样本数据")}</div>`;
      return;
    }
    const winKey = opts.winKey || "wins";
    const loseKey = opts.loseKey || "losses";
    const rateKey = opts.rateKey || "pick_rate";
    const wrKey = opts.wrKey || "win_rate";
    const listKey = opts.listKey || "pokemon";
    const rateLabel = opts.rateLabel || "选出率";

    el.innerHTML = list
      .map((item, idx) => {
        const rankCls = idx === 0 ? "top1" : idx === 1 ? "top2" : idx === 2 ? "top3" : "";
        const mons = item[listKey] || [];
        const chips = mons.map((sp) => renderMonChip(sp)).join("");
        const w = item[winKey] || 0;
        const l = item[loseKey] || 0;
        const wr = item[wrKey] || 0;
        const dec = w + l;
        const wrColor = dec === 0 ? "var(--text-muted)" : wr >= 55 ? "var(--win)" : wr <= 45 ? "var(--lose)" : "var(--warn)";
        return `<div class="combo-row">
          <div class="combo-left">
            <span class="combo-rank ${rankCls}">${idx + 1}</span>
            <div class="mon-row">${chips}</div>
          </div>
          <div class="combo-stats">
            <div><strong>${item.count} 次</strong> <span class="muted">(${rateLabel} ${item[rateKey]}%)</span></div>
            <div style="color:${wrColor}"><strong>${dec ? `${wr}%` : "未分胜负"}</strong> <span class="muted">(${w}胜${l}负)</span></div>
            <div class="combo-wr-bar"><div class="combo-wr-fill" style="width:${dec ? wr : 0}%;background:${wrColor}"></div></div>
          </div>
        </div>`;
      })
      .join("");
  }

  function renderOppPairsSection() {
    const data = state.analyticsData;
    if (!data) return;
    const isSel = state.oppPairMode === "selected";
    renderComboList("oppTopPairsList", isSel ? data.opp_sel_pairs : data.opp_top_pairs, {
      winKey: "wins_vs",
      loseKey: "losses_vs",
      rateKey: "seen_rate",
      wrKey: "win_rate_vs",
      rateLabel: isSel ? "出战率" : "遭遇率",
      emptyText: isSel ? "暂无对手 2 只以上共同出战样本" : "暂无对手 2 只组合样本",
    });
  }

  async function loadAnalytics() {
    const q = state.globalFormat ? `?format=${state.globalFormat}` : "";
    const data = await api(`/api/analytics${q}`);
    state.analyticsData = data;

    // 1. Top 4 Insight KPI cards
    const topPair = (data.your_top_pairs || [])[0];
    if (topPair) {
      $("anKpiTopPair").innerHTML = topPair.pokemon.map((sp) => renderMonChip(sp)).join("");
      $("anKpiTopPairSub").textContent = `共选出 ${topPair.count} 场 (${topPair.pick_rate}%) · 胜率 ${topPair.win_rate}% (${topPair.wins}胜${topPair.losses}负)`;
    } else {
      $("anKpiTopPair").textContent = "--";
      $("anKpiTopPairSub").textContent = "记录选出 ≥2 只的对战后自动生成";
    }

    const topTrio = (data.your_top_trios || [])[0];
    if (topTrio) {
      $("anKpiTopTrio").innerHTML = topTrio.pokemon.map((sp) => renderMonChip(sp)).join("");
      $("anKpiTopTrioSub").textContent = `共选出 ${topTrio.count} 场 (${topTrio.pick_rate}%) · 胜率 ${topTrio.win_rate}% (${topTrio.wins}胜${topTrio.losses}负)`;
    } else {
      $("anKpiTopTrio").textContent = "--";
      $("anKpiTopTrioSub").textContent = "记录选出 ≥3 只的对战后自动生成";
    }

    const topLead = (data.your_leads || [])[0];
    if (topLead) {
      $("anKpiTopLead").innerHTML = topLead.lead.map((sp) => renderMonChip(sp, { lead: true })).join("");
      $("anKpiTopLeadSub").textContent = `首发 ${topLead.count} 场 (${topLead.lead_rate}%) · 胜率 ${topLead.win_rate}% (${topLead.wins}胜${topLead.losses}负)`;
    } else {
      $("anKpiTopLead").textContent = "--";
      $("anKpiTopLeadSub").textContent = "暂无首发统计";
    }

    const topNem = (data.nemesis_pokemon || [])[0];
    if (topNem) {
      $("anKpiNemesis").innerHTML = renderMonChip(topNem.species);
      $("anKpiNemesisSub").textContent = `遭遇 ${topNem.seen} 场 · 我方胜率仅 ${topNem.win_rate_vs}% (${topNem.wins_vs}胜${topNem.losses_vs}负)`;
    } else {
      $("anKpiNemesis").textContent = "--";
      $("anKpiNemesisSub").textContent = "暂无已分胜负的对战样本";
    }

    // 2. Core combo lists
    renderComboList("yourTopPairsList", data.your_top_pairs, { emptyText: "暂无己方 2 只共同选出记录" });
    renderComboList("yourTopTriosList", data.your_top_trios, { emptyText: "暂无己方 3 只共同选出记录" });
    renderComboList("yourLeadsList", data.your_leads, {
      listKey: "lead",
      rateKey: "lead_rate",
      rateLabel: "首发率",
      emptyText: "暂无己方首发记录",
    });
    renderOppPairsSection();

    // 3. Nemesis & Favorable matchups
    const renderMatchupMini = (list, isBad) =>
      (list || []).length
        ? list
            .map(
              (r) => `<div class="compact-row" style="cursor:default">
                <div class="mon-row">${renderMonChip(r.species)}</div>
                <div style="text-align:right;font-size:12px">
                  <strong style="color:${isBad ? "var(--lose)" : "var(--win)"}">${r.win_rate_vs}%</strong>
                  <div class="muted">${r.wins_vs}胜${r.losses_vs}负 · 遇${r.seen}次</div>
                </div>
              </div>`
            )
            .join("")
        : `<div class="muted">暂无样本</div>`;
    $("nemesisList").innerHTML = renderMatchupMini(data.nemesis_pokemon, true);
    $("favorableList").innerHTML = renderMatchupMini(data.favorable_pokemon, false);

    // 4. Revealed moves & items
    $("topMovesStrip").innerHTML = (data.top_revealed_moves || []).length
      ? data.top_revealed_moves
          .map(
            (m) => `<span class="meta-pill" title="常见使用者：${esc((m.users || []).join(" / "))}">
              <span>${esc(m.move)}</span><strong>×${m.count}</strong>
            </span>`
          )
          .join("")
      : `<span class="muted">对战中捕捉或对手库填写招式后自动汇总</span>`;

    $("topItemsStrip").innerHTML = (data.top_revealed_items || []).length
      ? data.top_revealed_items
          .map((it) => `<span class="meta-pill"><span>${esc(it.item)}</span><strong>×${it.count}</strong></span>`)
          .join("")
      : `<span class="muted">对战中捕捉或对手库填写道具后自动汇总</span>`;

    // 5. Individual tables & archetype bars
    $("yourStatsBody").innerHTML = (data.your_pokemon || []).length
      ? data.your_pokemon
          .map(
            (r) => `<tr>
              <td><div class="mon-row"><img class="mon-avatar" src="${esc(getIcon(r.species))}" onerror="this.src='${FALLBACK_ICON}'" /><strong>${esc(r.species)}</strong></div></td>
              <td>${r.in_team}</td>
              <td>${r.picked}</td>
              <td>${r.lead}</td>
              <td>${r.pick_rate}%</td>
              <td><strong style="color:${r.win_rate >= 50 ? "var(--win)" : "var(--lose)"}">${r.win_rate}%</strong> (${r.wins}胜${r.losses}负)</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="6" class="muted">暂无数据</td></tr>`;

    $("oppStatsBody").innerHTML = (data.opponent_pokemon || []).length
      ? data.opponent_pokemon
          .map(
            (r) => `<tr>
              <td><div class="mon-row"><img class="mon-avatar" src="${esc(getIcon(r.species))}" onerror="this.src='${FALLBACK_ICON}'" /><strong>${esc(r.species)}</strong></div></td>
              <td>${r.seen}</td>
              <td>${r.picked}</td>
              <td>${r.seen_rate}%</td>
              <td><strong style="color:${r.win_rate_vs >= 50 ? "var(--win)" : "var(--lose)"}">${r.win_rate_vs}%</strong> (${r.wins_vs}胜${r.losses_vs}负)</td>
            </tr>`
          )
          .join("")
      : `<tr><td colspan="5" class="muted">暂无数据</td></tr>`;

    $("analyticsSummaryMeta").textContent = `有效样本 ${data.total_battles} 场（含选出 ${data.battles_with_selection || 0} 场 · 平均记录 ${data.avg_turns || 0} 条回合事件）`;
    const maxArch = Math.max(1, ...(data.archetype_counts || []).map((x) => x.count));
    $("archetypeBars").innerHTML = (data.archetype_counts || []).length
      ? data.archetype_counts
          .map(
            (a) => `<div class="bar-row">
              <span>${esc(a.archetype)}</span>
              <div class="bar-track"><div class="bar-fill" style="width:${Math.round((a.count / maxArch) * 100)}%"></div></div>
              <strong>${a.count} 队</strong>
            </div>`
          )
          .join("")
      : `<div class="muted">暂无对手队伍流派统计</div>`;
  }

  // ---------- Battle Modal & Live Intelligence ----------
  function openModal(id) {
    $(id).classList.remove("hidden");
  }
  function closeModal(id) {
    $(id).classList.add("hidden");
    hideAc();
  }

  function renderBattleSlots(side) {
    const isYour = side === "your";
    const team = isYour ? state.bfYourTeam : state.bfOppTeam;
    const selected = isYour ? state.bfYourSelected : state.bfOppSelected;
    const leadN = $("bfFormat").value === "double" ? 2 : 1;
    const maxPick = $("bfFormat").value === "double" ? 4 : 3;
    const container = $(isYour ? "bfYourSlots" : "bfOppSlots");

    container.innerHTML = "";
    for (let i = 0; i < 6; i++) {
      const sp = team[i] || "";
      const selIdx = sp ? selected.indexOf(sp) : -1;
      const isLead = selIdx >= 0 && selIdx < leadN;

      const wrap = document.createElement("div");
      wrap.className = `slot-item ${selIdx >= 0 ? "is-selected" : ""} ${isLead ? "is-lead" : ""}`;

      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "slot-pick-btn";
      btn.title = "点击标记/取消出战（前位为首发）";
      btn.innerHTML = `<img class="mon-avatar" src="${esc(getIcon(sp))}" onerror="this.src='${FALLBACK_ICON}'" />
        ${selIdx >= 0 ? `<span class="slot-pick-order">${selIdx + 1}</span>` : ""}`;
      btn.addEventListener("click", () => {
        const cur = team[i].trim();
        if (!cur) return;
        const idx = selected.indexOf(cur);
        if (idx >= 0) selected.splice(idx, 1);
        else if (selected.length < maxPick) selected.push(cur);
        else toast(`当前规则最多选出 ${maxPick} 只`, "err");
        renderBattleSlots(side);
      });

      const inp = document.createElement("input");
      inp.type = "text";
      inp.placeholder = `${isYour ? "我方" : "对手"} #${i + 1}（中/英/日）`;
      inp.value = sp;
      inp.addEventListener("change", () => {
        const oldVal = team[i];
        const nextVal = toZhPokemon(inp.value);
        inp.value = nextVal;
        team[i] = nextVal;
        if (oldVal && oldVal !== nextVal) {
          const oldIdx = selected.indexOf(oldVal);
          if (oldIdx >= 0) selected.splice(oldIdx, 1);
        }
        btn.querySelector("img").src = getIcon(nextVal);
        if (!isYour) {
          renderRevealedEditor();
          scheduleLiveIntelMatch();
        }
      });
      bindAutocomplete(inp, "pokemon", (val) => {
        team[i] = val;
        btn.querySelector("img").src = getIcon(val);
        if (!isYour) {
          renderRevealedEditor();
          scheduleLiveIntelMatch();
        }
      });

      wrap.appendChild(btn);
      wrap.appendChild(inp);
      container.appendChild(wrap);
    }
  }

  function renderRevealedEditor() {
    const mons = state.bfOppTeam.filter((x) => x.trim());
    const box = $("bfRevealedContainer");
    if (!mons.length) {
      box.innerHTML = `<div class="muted">填入对手宝可梦后，可在此记录对局中暴露的道具与招式。</div>`;
      return;
    }
    box.innerHTML = "";
    for (const sp of mons) {
      const rev = state.bfOppRevealed[sp] || { item: "", moves: [] };
      const card = document.createElement("div");
      card.className = "revealed-card";
      card.innerHTML = `<div class="revealed-title">
        <img class="mon-avatar" src="${esc(getIcon(sp))}" onerror="this.src='${FALLBACK_ICON}'" />
        <span>${esc(sp)}</span>
      </div>`;
      const itemInp = document.createElement("input");
      itemInp.type = "text";
      itemInp.placeholder = "已暴露道具（如 气势披带）";
      itemInp.value = rev.item || "";
      itemInp.addEventListener("change", () => {
        state.bfOppRevealed[sp] = { ...(state.bfOppRevealed[sp] || {}), item: toZhItem(itemInp.value) };
        itemInp.value = state.bfOppRevealed[sp].item;
      });
      bindAutocomplete(itemInp, "item", (val) => {
        state.bfOppRevealed[sp] = { ...(state.bfOppRevealed[sp] || {}), item: val };
      });

      const movesInp = document.createElement("input");
      movesInp.type = "text";
      movesInp.placeholder = "已暴露招式（逗号分隔）";
      movesInp.value = (rev.moves || []).join(", ");
      movesInp.addEventListener("change", () => {
        const mvs = movesInp.value
          .split(/[,，/]/)
          .map((s) => toZhMove(s.trim()))
          .filter(Boolean)
          .slice(0, 4);
        state.bfOppRevealed[sp] = { ...(state.bfOppRevealed[sp] || {}), moves: mvs };
        movesInp.value = mvs.join(", ");
      });

      card.appendChild(itemInp);
      card.appendChild(movesInp);
      box.appendChild(card);
    }
  }

  function renderTurnsEditor() {
    const box = $("bfTurnsContainer");
    if (!state.bfTurns.length) {
      box.innerHTML = `<div class="muted">点击右上角「＋ 添加回合」可记录关键回合操作与换人。</div>`;
      return;
    }
    box.innerHTML = "";
    state.bfTurns.forEach((t, idx) => {
      const row = document.createElement("div");
      row.className = "turn-row";
      row.innerHTML = `
        <input type="number" min="1" value="${esc(t.turn || idx + 1)}" placeholder="T" />
        <input type="text" value="${esc(t.your_active || "")}" placeholder="我方场上" />
        <input type="text" value="${esc(t.opp_active || "")}" placeholder="对手场上" />
        <input type="text" value="${esc(t.action || "")}" placeholder="关键操作 / 胜负手描述" />
        <button type="button" class="btn btn-danger btn-xs">✕</button>
      `;
      const inputs = row.querySelectorAll("input");
      inputs[0].addEventListener("change", () => (t.turn = Number(inputs[0].value) || idx + 1));
      inputs[1].addEventListener("change", () => (t.your_active = inputs[1].value));
      inputs[2].addEventListener("change", () => (t.opp_active = inputs[2].value));
      inputs[3].addEventListener("change", () => (t.action = inputs[3].value));
      row.querySelector("button").addEventListener("click", () => {
        state.bfTurns.splice(idx, 1);
        renderTurnsEditor();
      });
      box.appendChild(row);
    });
  }

  let intelTimer = null;
  function scheduleLiveIntelMatch() {
    clearTimeout(intelTimer);
    intelTimer = setTimeout(runLiveIntelMatch, 220);
  }

  async function runLiveIntelMatch() {
    const oppMons = state.bfOppTeam.filter((x) => x.trim());
    const panel = $("liveIntelPanel");
    if (!oppMons.length) {
      panel.classList.add("hidden");
      return;
    }
    try {
      const res = await api("/api/opponent-teams/match", {
        method: "POST",
        body: JSON.stringify({ pokemon: oppMons, battle_format: $("bfFormat").value }),
      });
      const saved = res.saved_matches || [];
      const past = res.past_battles || [];
      if (!saved.length && !past.length) {
        panel.classList.add("hidden");
        return;
      }
      panel.classList.remove("hidden");
      $("liveIntelCount").textContent = `命中 ${saved.length} 套已存对手队 · ${past.length} 场历史交手`;
      const items = [];
      for (const s of saved.slice(0, 3)) {
        const st = s.battle_stats || { wins: 0, losses: 0 };
        items.push(`<div class="intel-item">
          <div class="intel-item-title">
            <span>🗃️ ${esc(s.name)}</span>
            <span class="tag tag-archetype">重合 ${s.overlap} 只</span>
          </div>
          <div class="muted mt-12" style="margin-top:4px">流派：${esc(s.archetype)} · 威胁 ${starsText(s.threat_level)} · 历史 ${st.wins}胜${st.losses}负</div>
          ${s.counter_notes ? `<div style="margin-top:5px">💡 ${esc(s.counter_notes)}</div>` : ""}
        </div>`);
      }
      for (const b of past.slice(0, 3)) {
        items.push(`<div class="intel-item">
          <div class="intel-item-title">
            <span>⚔️ 历史 vs ${esc(b.opponent_name || "匿名")}</span>
            ${resultBadge(b.win_or_lose)}
          </div>
          <div class="muted" style="margin-top:4px">重合 ${b.overlap} 只 · 我方曾选出：${esc((b.your_selected || []).join(" / ") || "未记")}</div>
          ${b.memo ? `<div style="margin-top:5px">📝 ${esc(b.memo)}</div>` : ""}
        </div>`);
      }
      $("liveIntelBody").innerHTML = items.join("");
    } catch (_) {
      panel.classList.add("hidden");
    }
  }

  async function openBattleModal(battleId = null) {
    if (!state.parties.length) {
      const pData = await api("/api/my-parties");
      state.parties = pData.parties || [];
    }
    if (battleId) {
      const b = await api(`/api/battles/${battleId}`);
      $("battleModalTitle").textContent = `编辑对战记录 #${b.id}`;
      $("bfId").value = b.id;
      $("bfFormat").value = b.battle_format || "single";
      $("bfResult").value = b.win_or_lose || "win";
      $("bfSeason").value = b.season || "Season 9";
      $("bfRegulation").value = b.regulation || "Regulation M-C";
      $("bfStartRating").value = b.player_start_rating ?? "";
      $("bfEndRating").value = b.player_end_rating ?? "";
      $("bfOppName").value = b.opponent_name || "";
      $("bfOppRating").value = b.opponent_rating ?? "";
      $("bfTags").value = (b.tags || []).join(", ");
      $("bfMemo").value = b.memo || "";
      $("bfSaveOppToDb").checked = false;
      state.bfYourTeam = Array.from({ length: 6 }, (_, i) => (b.your_team || [])[i] || "");
      state.bfYourSelected = [...(b.your_selected || [])];
      state.bfOppTeam = Array.from({ length: 6 }, (_, i) => (b.opponent_team || [])[i] || "");
      state.bfOppSelected = [...(b.opponent_selected || [])];
      state.bfOppRevealed = JSON.parse(JSON.stringify(b.opponent_revealed || {}));
      state.bfTurns = JSON.parse(JSON.stringify(b.turns || []));
    } else {
      $("battleModalTitle").textContent = "记录新对战";
      $("bfId").value = "";
      $("bfFormat").value = state.globalFormat || "single";
      $("bfResult").value = "win";
      $("bfSeason").value = "Season 9";
      $("bfRegulation").value = "Regulation M-C";
      $("bfStartRating").value = "";
      $("bfEndRating").value = "";
      $("bfOppName").value = "";
      $("bfOppRating").value = "";
      $("bfTags").value = "";
      $("bfMemo").value = "";
      $("bfSaveOppToDb").checked = true;
      const active = state.parties.find((p) => p.is_active) || state.parties[0];
      state.bfYourTeam = Array.from({ length: 6 }, (_, i) => (active && active.pokemon[i] ? active.pokemon[i].species : ""));
      state.bfYourSelected = [];
      state.bfOppTeam = ["", "", "", "", "", ""];
      state.bfOppSelected = [];
      state.bfOppRevealed = {};
      state.bfTurns = [];
    }
    renderBattleSlots("your");
    renderBattleSlots("opp");
    renderRevealedEditor();
    renderTurnsEditor();
    runLiveIntelMatch();
    openModal("battleModal");
  }

  async function saveBattleForm() {
    const id = $("bfId").value;
    const payload = {
      battle_format: $("bfFormat").value,
      win_or_lose: $("bfResult").value,
      season: $("bfSeason").value.trim() || "Season 9",
      regulation: $("bfRegulation").value.trim() || "Regulation M-C",
      player_start_rating: $("bfStartRating").value,
      player_end_rating: $("bfEndRating").value,
      opponent_name: $("bfOppName").value.trim(),
      opponent_rating: $("bfOppRating").value,
      your_team: state.bfYourTeam.map((x) => x.trim()).filter(Boolean),
      your_selected: state.bfYourSelected.filter(Boolean),
      opponent_team: state.bfOppTeam.map((x) => x.trim()).filter(Boolean),
      opponent_selected: state.bfOppSelected.filter(Boolean),
      opponent_revealed: state.bfOppRevealed,
      turns: state.bfTurns,
      tags: $("bfTags").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
      memo: $("bfMemo").value.trim(),
      archetype: $("bfOppArchetype").value,
      save_opponent_to_db: $("bfSaveOppToDb").checked,
    };

    try {
      if (id) {
        await api(`/api/battles/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        if (payload.save_opponent_to_db && payload.opponent_team.length) {
          await api(`/api/battles/${id}/save-opponent-team`, {
            method: "POST",
            body: JSON.stringify({ archetype: payload.archetype }),
          });
        }
        toast("对战记录已更新");
      } else {
        const res = await api("/api/battles", { method: "POST", body: JSON.stringify(payload) });
        toast(res.saved_opponent_team_id ? "对战已记录，并同步保存到对手队伍数据库！" : "对战记录已保存");
      }
      closeModal("battleModal");
      refreshCurrentView();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ---------- 6-Slot Build Editor (Shared by Opponent Team & My Party) ----------
  function emptyMon() {
    return { species: "", item: "", ability: "", nature: "", tera_type: "", evs: "", moves: ["", "", "", ""], notes: "" };
  }

  function renderBuildGrid(containerId, list, onChange) {
    const box = $(containerId);
    box.innerHTML = "";
    for (let i = 0; i < 6; i++) {
      if (!list[i]) list[i] = emptyMon();
      const m = list[i];
      if (!Array.isArray(m.moves)) m.moves = ["", "", "", ""];
      while (m.moves.length < 4) m.moves.push("");

      const card = document.createElement("div");
      card.className = "mon-build-card";

      const head = document.createElement("div");
      head.className = "mon-build-head";
      const img = document.createElement("img");
      img.className = "mon-avatar-lg";
      img.src = getIcon(m.species);
      img.onerror = () => (img.src = FALLBACK_ICON);

      const spInp = document.createElement("input");
      spInp.type = "text";
      spInp.placeholder = `宝可梦 #${i + 1}（中/英/日）`;
      spInp.value = m.species || "";
      spInp.addEventListener("change", () => {
        m.species = toZhPokemon(spInp.value);
        spInp.value = m.species;
        img.src = getIcon(m.species);
        if (onChange) onChange();
      });
      bindAutocomplete(spInp, "pokemon", (val) => {
        m.species = val;
        img.src = getIcon(val);
        if (onChange) onChange();
      });
      head.appendChild(img);
      head.appendChild(spInp);
      card.appendChild(head);

      const row1 = document.createElement("div");
      row1.className = "mon-build-row";
      const itemInp = document.createElement("input");
      itemInp.type = "text";
      itemInp.placeholder = "携带道具";
      itemInp.value = m.item || "";
      itemInp.addEventListener("change", () => {
        m.item = toZhItem(itemInp.value);
        itemInp.value = m.item;
      });
      bindAutocomplete(itemInp, "item", (val) => (m.item = val));

      const abilInp = document.createElement("input");
      abilInp.type = "text";
      abilInp.placeholder = "特性";
      abilInp.value = m.ability || "";
      abilInp.addEventListener("change", () => {
        m.ability = toZhAbility(abilInp.value);
        abilInp.value = m.ability;
      });
      bindAutocomplete(abilInp, "ability", (val) => (m.ability = val));
      row1.appendChild(itemInp);
      row1.appendChild(abilInp);
      card.appendChild(row1);

      const row2 = document.createElement("div");
      row2.className = "mon-build-row";
      const teraSel = document.createElement("select");
      teraSel.innerHTML =
        `<option value="">太晶属性（可选）</option>` +
        Object.values(TYPE_ZH)
          .map((zh) => `<option value="${zh}" ${m.tera_type === zh ? "selected" : ""}>太晶·${zh}</option>`)
          .join("");
      teraSel.addEventListener("change", () => (m.tera_type = teraSel.value));

      const natInp = document.createElement("input");
      natInp.type = "text";
      natInp.placeholder = "性格（如 爽朗）";
      natInp.value = m.nature || "";
      natInp.addEventListener("change", () => {
        m.nature = toZhNature(natInp.value);
        natInp.value = m.nature;
      });
      bindAutocomplete(natInp, "nature", (val) => (m.nature = val));
      row2.appendChild(teraSel);
      row2.appendChild(natInp);
      card.appendChild(row2);

      const evInp = document.createElement("input");
      evInp.type = "text";
      evInp.placeholder = "努力值（如 A252 / S252 / H4）";
      evInp.value = m.evs || "";
      evInp.addEventListener("change", () => (m.evs = evInp.value.trim()));
      card.appendChild(evInp);

      const mvGrid = document.createElement("div");
      mvGrid.className = "mon-moves-grid";
      for (let k = 0; k < 4; k++) {
        const mvInp = document.createElement("input");
        mvInp.type = "text";
        mvInp.placeholder = `招式 ${k + 1}`;
        mvInp.value = m.moves[k] || "";
        mvInp.addEventListener("change", () => {
          m.moves[k] = toZhMove(mvInp.value);
          mvInp.value = m.moves[k];
        });
        bindAutocomplete(mvInp, "move", (val) => (m.moves[k] = val));
        mvGrid.appendChild(mvInp);
      }
      card.appendChild(mvGrid);

      const noteInp = document.createElement("input");
      noteInp.type = "text";
      noteInp.placeholder = "单只备注（如：首发撒钉、防太晶妖）";
      noteInp.value = m.notes || "";
      noteInp.addEventListener("change", () => (m.notes = noteInp.value.trim()));
      card.appendChild(noteInp);

      box.appendChild(card);
    }
  }

  // ---------- Opponent Team Modal ----------
  async function openOppTeamModal(oid = null) {
    if (oid) {
      const t = await api(`/api/opponent-teams/${oid}`);
      $("oppModalTitle").textContent = `对手队伍详情 #${t.id}`;
      $("otId").value = t.id;
      $("otName").value = t.name || "";
      $("otOppName").value = t.opponent_name || "";
      $("otFormat").value = t.battle_format || "single";
      $("otArchetype").value = t.archetype || "平衡";
      $("otRating").value = t.opponent_rating ?? "";
      $("otThreat").value = String(t.threat_level || 3);
      $("otEncounter").value = String(t.encounter_count || 1);
      $("otStarred").checked = Boolean(t.is_starred);
      $("otTags").value = (t.tags || []).join(", ");
      $("otSeason").value = t.season || "Season 9";
      $("otCounterNotes").value = t.counter_notes || "";
      state.otPokemon = Array.from({ length: 6 }, (_, i) => {
        const src = (t.pokemon || [])[i];
        return src ? { ...emptyMon(), ...src, moves: [...(src.moves || []), "", "", "", ""].slice(0, 4) } : emptyMon();
      });
      $("btnDeleteOppTeam").classList.remove("hidden");

      const rel = t.related_battles || [];
      if (rel.length) {
        $("otRelatedBattlesBox").classList.remove("hidden");
        $("otRelatedBattlesList").innerHTML = rel
          .map(
            (b) => `<div class="compact-row" data-edit-battle="${b.id}">
              <div class="battle-meta">
                ${resultBadge(b.win_or_lose)}
                <span>${esc(b.created_at)}</span>
                <span class="muted">我方选出：${esc((b.your_selected || []).join(" / ") || "未记")}</span>
              </div>
              <span class="muted">${esc((b.memo || "").slice(0, 42))}</span>
            </div>`
          )
          .join("");
      } else {
        $("otRelatedBattlesBox").classList.add("hidden");
      }
    } else {
      $("oppModalTitle").textContent = "新建 / 收藏对手队伍";
      $("otId").value = "";
      $("otName").value = "";
      $("otOppName").value = "";
      $("otFormat").value = state.globalFormat || "single";
      $("otArchetype").value = "平衡";
      $("otRating").value = "";
      $("otThreat").value = "3";
      $("otEncounter").value = "1";
      $("otStarred").checked = false;
      $("otTags").value = "";
      $("otSeason").value = "Season 9";
      $("otCounterNotes").value = "";
      state.otPokemon = Array.from({ length: 6 }, () => emptyMon());
      $("btnDeleteOppTeam").classList.add("hidden");
      $("otRelatedBattlesBox").classList.add("hidden");
    }

    renderBuildGrid("otSlotsGrid", state.otPokemon, () => renderWeaknessScanner("otWeaknessScan", state.otPokemon));
    renderWeaknessScanner("otWeaknessScan", state.otPokemon);
    openModal("oppTeamModal");
  }

  async function saveOppTeamForm() {
    const id = $("otId").value;
    const cleanedMons = state.otPokemon
      .filter((m) => m.species && m.species.trim())
      .map((m) => ({ ...m, moves: (m.moves || []).filter(Boolean) }));
    const payload = {
      name: $("otName").value.trim(),
      opponent_name: $("otOppName").value.trim(),
      battle_format: $("otFormat").value,
      archetype: $("otArchetype").value,
      opponent_rating: $("otRating").value,
      threat_level: Number($("otThreat").value) || 3,
      encounter_count: Number($("otEncounter").value) || 1,
      is_starred: $("otStarred").checked,
      season: $("otSeason").value.trim() || "Season 9",
      tags: $("otTags").value.split(/[,，]/).map((x) => x.trim()).filter(Boolean),
      counter_notes: $("otCounterNotes").value.trim(),
      pokemon: cleanedMons,
    };

    try {
      if (id) {
        await api(`/api/opponent-teams/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        toast("对手队伍已更新");
      } else {
        await api("/api/opponent-teams", { method: "POST", body: JSON.stringify(payload) });
        toast("对手队伍已存入数据库！");
      }
      closeModal("oppTeamModal");
      refreshCurrentView();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ---------- My Party Modal ----------
  async function openPartyModal(pid = null) {
    const p = pid ? state.parties.find((x) => x.id === pid) : null;
    if (p) {
      $("partyModalTitle").textContent = `编辑我的队伍：${p.name}`;
      $("mpId").value = p.id;
      $("mpName").value = p.name || "";
      $("mpFormat").value = p.battle_format || "single";
      $("mpSeason").value = p.season || "Season 9";
      $("mpActive").checked = Boolean(p.is_active);
      $("mpNotes").value = p.strategy_notes || "";
      state.mpPokemon = Array.from({ length: 6 }, (_, i) => {
        const src = (p.pokemon || [])[i];
        return src ? { ...emptyMon(), ...src, moves: [...(src.moves || []), "", "", "", ""].slice(0, 4) } : emptyMon();
      });
      $("btnDeleteParty").classList.remove("hidden");
    } else {
      $("partyModalTitle").textContent = "新建我的队伍";
      $("mpId").value = "";
      $("mpName").value = "";
      $("mpFormat").value = state.globalFormat || "single";
      $("mpSeason").value = "Season 9";
      $("mpActive").checked = true;
      $("mpNotes").value = "";
      state.mpPokemon = Array.from({ length: 6 }, () => emptyMon());
      $("btnDeleteParty").classList.add("hidden");
    }
    renderBuildGrid("mpSlotsGrid", state.mpPokemon);
    openModal("partyModal");
  }

  async function savePartyForm() {
    const id = $("mpId").value;
    const cleanedMons = state.mpPokemon
      .filter((m) => m.species && m.species.trim())
      .map((m) => ({ ...m, moves: (m.moves || []).filter(Boolean) }));
    const payload = {
      name: $("mpName").value.trim() || "我的队伍",
      battle_format: $("mpFormat").value,
      season: $("mpSeason").value.trim() || "Season 9",
      is_active: $("mpActive").checked,
      strategy_notes: $("mpNotes").value.trim(),
      pokemon: cleanedMons,
    };
    try {
      if (id) {
        await api(`/api/my-parties/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        toast("队伍已更新");
      } else {
        await api("/api/my-parties", { method: "POST", body: JSON.stringify(payload) });
        toast("新队伍已创建");
      }
      closeModal("partyModal");
      refreshCurrentView();
    } catch (err) {
      toast(err.message, "err");
    }
  }

  // ---------- Event Wiring ----------
  function wireEvents() {
    $("navList").addEventListener("click", (e) => {
      const btn = e.target.closest(".nav-item");
      if (btn) switchView(btn.dataset.view);
    });

    document.querySelectorAll("[data-jump]").forEach((el) => {
      el.addEventListener("click", () => switchView(el.dataset.jump));
    });

    $("globalFormatFilter").addEventListener("click", (e) => {
      const pill = e.target.closest(".pill");
      if (!pill) return;
      state.globalFormat = pill.dataset.format;
      $("globalFormatFilter").querySelectorAll(".pill").forEach((p) => p.classList.toggle("active", p === pill));
      refreshCurrentView();
    });

    $("oppPairModeToggle").addEventListener("click", (e) => {
      const pill = e.target.closest(".pill");
      if (!pill) return;
      state.oppPairMode = pill.dataset.oppPairMode;
      $("oppPairModeToggle").querySelectorAll(".pill").forEach((p) => p.classList.toggle("active", p === pill));
      renderOppPairsSection();
    });

    $("btnThemeToggle").addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      document.documentElement.dataset.theme = next;
      localStorage.setItem("pcl_theme", next);
      if (state.view === "dashboard") loadDashboard();
    });

    // Quick buttons
    $("btnQuickLogBattle").addEventListener("click", () => openBattleModal());
    $("btnNewBattleInView").addEventListener("click", () => openBattleModal());
    $("btnQuickNewOpp").addEventListener("click", () => openOppTeamModal());
    $("btnNewOppInView").addEventListener("click", () => openOppTeamModal());
    $("btnNewParty").addEventListener("click", () => openPartyModal());

    // Close modals
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((bg) => {
      bg.addEventListener("click", (e) => {
        if (e.target === bg) closeModal(bg.id);
      });
    });

    // Battle modal controls
    $("bfFormat").addEventListener("change", () => {
      renderBattleSlots("your");
      renderBattleSlots("opp");
      scheduleLiveIntelMatch();
    });
    $("btnLoadActiveParty").addEventListener("click", async () => {
      const pData = await api("/api/my-parties");
      state.parties = pData.parties || [];
      const active = state.parties.find((p) => p.is_active) || state.parties[0];
      if (!active) return toast("请先在「我的队伍」中创建一支队伍", "err");
      state.bfYourTeam = Array.from({ length: 6 }, (_, i) => (active.pokemon[i] ? active.pokemon[i].species : ""));
      state.bfYourSelected = [];
      renderBattleSlots("your");
      toast(`已载入队伍：${active.name}`);
    });
    $("btnClearOppSlots").addEventListener("click", () => {
      state.bfOppTeam = ["", "", "", "", "", ""];
      state.bfOppSelected = [];
      state.bfOppRevealed = {};
      renderBattleSlots("opp");
      renderRevealedEditor();
      $("liveIntelPanel").classList.add("hidden");
    });
    $("btnAddTurnRow").addEventListener("click", () => {
      state.bfTurns.push({ turn: state.bfTurns.length + 1, your_active: "", opp_active: "", action: "" });
      renderTurnsEditor();
    });
    $("btnSaveBattle").addEventListener("click", saveBattleForm);

    // Opponent team modal controls
    $("btnSaveOppTeam").addEventListener("click", saveOppTeamForm);
    $("btnDeleteOppTeam").addEventListener("click", async () => {
      const id = $("otId").value;
      if (!id || !confirm("确定从数据库中删除这套对手队伍吗？")) return;
      await api(`/api/opponent-teams/${id}`, { method: "DELETE" });
      toast("已删除对手队伍");
      closeModal("oppTeamModal");
      refreshCurrentView();
    });

    // Party modal controls
    $("btnSaveParty").addEventListener("click", savePartyForm);
    $("btnDeleteParty").addEventListener("click", async () => {
      const id = $("mpId").value;
      if (!id || !confirm("确定删除这支队伍吗？")) return;
      await api(`/api/my-parties/${id}`, { method: "DELETE" });
      toast("已删除队伍");
      closeModal("partyModal");
      refreshCurrentView();
    });

    // Showdown import / export
    $("btnOppImportShowdown").addEventListener("click", () => {
      state.showdownTarget = "opp";
      $("showdownTextarea").value = "";
      openModal("showdownModal");
    });
    $("btnPartyImportShowdown").addEventListener("click", () => {
      state.showdownTarget = "party";
      $("showdownTextarea").value = "";
      openModal("showdownModal");
    });
    $("btnApplyShowdown").addEventListener("click", () => {
      const parsed = parseShowdownText($("showdownTextarea").value);
      if (!parsed.length) return toast("未能识别有效的 Showdown 队伍文本", "err");
      const padded = Array.from({ length: 6 }, (_, i) => parsed[i] || emptyMon());
      if (state.showdownTarget === "opp") {
        state.otPokemon = padded;
        renderBuildGrid("otSlotsGrid", state.otPokemon, () => renderWeaknessScanner("otWeaknessScan", state.otPokemon));
        renderWeaknessScanner("otWeaknessScan", state.otPokemon);
      } else {
        state.mpPokemon = padded;
        renderBuildGrid("mpSlotsGrid", state.mpPokemon);
      }
      closeModal("showdownModal");
      toast(`已解析填入 ${parsed.length} 只宝可梦配置`);
    });

    $("btnOppExportShowdown").addEventListener("click", () => copyText(exportShowdownText(state.otPokemon), "已复制 Showdown 文本"));
    $("btnPartyExportShowdown").addEventListener("click", () => copyText(exportShowdownText(state.mpPokemon), "已复制 Showdown 文本"));

    // Filters
    $("battleSearch").addEventListener("input", loadBattles);
    $("battleResultFilter").addEventListener("change", loadBattles);
    $("oppSearch").addEventListener("input", loadOppTeams);
    $("oppArchetypeFilter").addEventListener("change", loadOppTeams);
    $("oppStarredOnly").addEventListener("change", loadOppTeams);

    // Delegated clicks across lists
    document.body.addEventListener("click", async (e) => {
      const editBattle = e.target.closest("[data-edit-battle]");
      if (editBattle) {
        closeModal("oppTeamModal");
        return openBattleModal(Number(editBattle.dataset.editBattle));
      }
      const delBattle = e.target.closest("[data-del-battle]");
      if (delBattle) {
        const id = Number(delBattle.dataset.delBattle);
        if (!confirm("确定删除这条对战记录吗？")) return;
        await api(`/api/battles/${id}`, { method: "DELETE" });
        toast("对战记录已删除");
        return refreshCurrentView();
      }
      const saveOppBtn = e.target.closest("[data-save-opp-from-battle]");
      if (saveOppBtn) {
        const id = Number(saveOppBtn.dataset.saveOppFromBattle);
        try {
          const saved = await api(`/api/battles/${id}/save-opponent-team`, { method: "POST", body: "{}" });
          toast(`已存入对手队伍库：${saved.name}`);
          refreshCurrentView();
        } catch (err) {
          toast(err.message, "err");
        }
        return;
      }
      const openOpp = e.target.closest("[data-open-opp]");
      if (openOpp) return openOppTeamModal(Number(openOpp.dataset.openOpp));

      const starBtn = e.target.closest("[data-toggle-star]");
      if (starBtn) {
        const id = Number(starBtn.dataset.toggleStar);
        const target = state.oppTeams.find((t) => t.id === id);
        if (!target) return;
        await api(`/api/opponent-teams/${id}`, {
          method: "PUT",
          body: JSON.stringify({ is_starred: !target.is_starred }),
        });
        loadOppTeams();
        return;
      }
      const copyOppSd = e.target.closest("[data-copy-opp-sd]");
      if (copyOppSd) {
        const id = Number(copyOppSd.dataset.copyOppSd);
        const target = state.oppTeams.find((t) => t.id === id);
        if (target) copyText(exportShowdownText(target.pokemon), "已复制该对手队伍的 Showdown 文本");
        return;
      }
      const actParty = e.target.closest("[data-activate-party]");
      if (actParty) {
        await api(`/api/my-parties/${Number(actParty.dataset.activateParty)}/activate`, { method: "POST", body: "{}" });
        toast("已切换当前使用队伍");
        return loadParties();
      }
      const editParty = e.target.closest("[data-edit-party]");
      if (editParty) return openPartyModal(Number(editParty.dataset.editParty));
    });

    // Export / Import JSON
    $("btnExportJson").addEventListener("click", async () => {
      try {
        const data = await api("/api/export");
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json" });
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = `宝可梦对战记录备份_${new Date().toISOString().slice(0, 10)}.json`;
        a.click();
        URL.revokeObjectURL(url);
        toast("数据库备份已导出");
      } catch (err) {
        toast(err.message, "err");
      }
    });
    $("btnImportJson").addEventListener("click", () => $("importFileInput").click());
    $("importFileInput").addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      try {
        const text = await file.text();
        const json = JSON.parse(text);
        const res = await api("/api/import", { method: "POST", body: JSON.stringify(json) });
        const im = res.imported || {};
        toast(`导入成功：对战 ${im.battles || 0} 场、对手队伍 ${im.opponent_teams || 0} 套、我的队伍 ${im.my_parties || 0} 支`);
        refreshCurrentView();
      } catch (err) {
        toast(`导入失败：${err.message}`, "err");
      } finally {
        e.target.value = "";
      }
    });
  }

  async function copyText(text, okMsg) {
    if (!text) return toast("当前没有可复制的宝可梦配置", "err");
    try {
      await navigator.clipboard.writeText(text);
      toast(okMsg);
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      toast(okMsg);
    }
  }

  // ---------- Live OCR Capture Workbench ----------
  async function loadLiveSources(probeCameras = false) {
    const data = await api(`/api/live/sources?probe_cameras=${probeCameras ? "1" : "0"}`);
    state.liveSources = data;
    renderLiveSourceOptions();
    const eng = data.engine || {};
    const vit = eng.vit_model || {};
    const jaText = eng.japanese_ocr_available ? " + 日文名识别" : "";
    const vitText = vit.safetensors_exists || vit.onnx_ready ? " + 本地 ViT-1025 模型已启用" : "";
    $("liveEngineInfo").textContent = eng.rapidocr_available
      ? `RapidOCR 中英${jaText}${vitText}`
      : "⚠️ RapidOCR 未安装";
  }

  function renderLiveSourceOptions() {
    const kind = $("liveSourceType").value;
    const sel = $("liveSourceId");
    const prevVal = sel.value;
    let items = [];
    if (kind === "window") {
      items = (state.liveSources.windows || []).map((w) => ({
        value: String(w.hwnd),
        label: `${w.title} (${w.width}×${w.height})`,
      }));
    } else if (kind === "monitor") {
      items = (state.liveSources.monitors || []).map((m) => ({
        value: String(m.index),
        label: m.label,
      }));
    } else if (kind === "camera" || kind === "virtual") {
      const allCams = state.liveSources.cameras || [];
      const filtered = kind === "virtual" ? allCams.filter((c) => c.is_virtual) : allCams;
      items = filtered.map((c) => ({
        value: String(c.index),
        label: c.label,
      }));
      if (!items.length) {
        items =
          kind === "virtual"
            ? [{ value: "1", label: "未检测到虚拟摄像头（请先安装/启动 OBS 虚拟摄像机并点刷新源）" }]
            : [
                { value: "0", label: "视频设备 / 采集卡 #0" },
                { value: "1", label: "[虚拟设备] #1 · OBS 虚拟摄像头" },
              ];
      }
    }
    sel.innerHTML = items.length
      ? items.map((it) => `<option value="${esc(it.value)}">${esc(it.label)}</option>`).join("")
      : `<option value="1">未检测到可用目标，请点击刷新源</option>`;
    if (prevVal && items.some((x) => x.value === prevVal)) sel.value = prevVal;
  }

  async function loadLiveView() {
    if (!state.liveSources.windows.length && !state.liveSources.monitors.length) {
      await loadLiveSources(false);
    }
    const st = await api("/api/live/status");
    renderLiveStatus(st);
    ensureLivePolling(st.running);
  }

  function ensureLivePolling(active) {
    if (state.livePollTimer) {
      clearInterval(state.livePollTimer);
      state.livePollTimer = null;
    }
    if (active) {
      state.livePollTimer = setInterval(async () => {
        try {
          const st = await api("/api/live/status");
          renderLiveStatus(st);
          if (!st.running) ensureLivePolling(false);
        } catch (_) {}
      }, 900);
    }
  }

  function getLiveFormConfig() {
    const resMode = $("liveResolution").value;
    const is1080 = resMode === "1920x1080";
    const uiKind = $("liveSourceType").value;
    return {
      source_type: uiKind === "virtual" ? "camera" : uiKind,
      source_id: Number($("liveSourceId").value) || 0,
      battle_format: $("liveFormat").value,
      interval_sec: Number($("liveInterval").value) || 0.0333,
      layout_split_x: (Number($("liveSplitX").value) || 50) / 100,
      capture_width: 1920,
      capture_height: 1080,
      force_resize: is1080,
      roi: state.liveRoi,
      auto_commit: $("liveAutoCommit").checked,
      auto_save_opponent_db: $("liveAutoSaveOpp").checked,
    };
  }

  let lastPreviewFrameCount = -1;
  let liveStreamActive = false;

  function renderLiveStatus(st) {
    if (!st) return;
    const prevCommittedId = state.liveStatus && state.liveStatus.last_committed && state.liveStatus.last_committed.battle_id;
    state.liveStatus = st;
    state.liveRoi = st.roi || null;

    // Sidebar badge & start/stop buttons
    const badge = $("badgeLiveState");
    badge.textContent = st.running ? "捕捉中" : "待机";
    badge.classList.toggle("live-on", Boolean(st.running));
    $("btnLiveStart").classList.toggle("hidden", Boolean(st.running));
    $("btnLiveStop").classList.toggle("hidden", !st.running);

    // Stage bar
    const order = ["WAITING_FOR_MATCH", "TEAM_PREVIEW", "IN_BATTLE", "BATTLE_ENDING", "COMMITTED"];
    const curIdx = order.indexOf(st.state);
    $("liveStageBar")
      .querySelectorAll(".stage-step")
      .forEach((el) => {
        const i = order.indexOf(el.dataset.stage);
        el.classList.toggle("active", el.dataset.stage === st.state);
        el.classList.toggle("done", curIdx > i && i >= 0);
      });
    const fsz = st.last_frame_size || [1920, 1080];
    $("liveMetrics").textContent = `状态：${st.state_label} · 分辨率 ${fsz[0]}×${fsz[1]} · 已分析 ${st.frame_count} 帧 · OCR ${st.last_ocr_ms}ms`;
    $("liveLastTime").textContent = st.last_frame_at || "--:--:--";

    // ROI badge
    $("liveRoiTag").classList.toggle("hidden", !st.roi);
    $("btnClearRoi").classList.toggle("hidden", !st.roi);
    if (st.roi) {
      $("liveRoiTag").textContent = `选区 ${Math.round(st.roi[2] * 100)}%×${Math.round(st.roi[3] * 100)}%`;
    }

    // Preview image: use silky-smooth 30 FPS MJPEG stream while running, static frame.jpg when stopped
    if (st.running) {
      $("livePreviewEmpty").classList.add("hidden");
      $("livePreviewImg").classList.remove("hidden");
      if (!liveStreamActive) {
        liveStreamActive = true;
        $("livePreviewImg").src = `/api/live/stream.mjpg?t=${Date.now()}`;
      }
    } else {
      if (liveStreamActive) {
        liveStreamActive = false;
        if (st.has_preview) {
          $("livePreviewImg").src = `/api/live/frame.jpg?f=${st.frame_count}&t=${Date.now()}`;
        }
      } else if (st.has_preview) {
        $("livePreviewEmpty").classList.add("hidden");
        $("livePreviewImg").classList.remove("hidden");
        if (st.frame_count !== lastPreviewFrameCount) {
          lastPreviewFrameCount = st.frame_count;
          $("livePreviewImg").src = `/api/live/frame.jpg?f=${st.frame_count}&t=${Date.now()}`;
        }
      }
    }

    // Error & last committed banner
    const errBox = $("liveErrorBanner");
    if (st.last_error) {
      errBox.textContent = `⚠️ ${st.last_error}`;
      errBox.classList.remove("hidden");
    } else {
      errBox.classList.add("hidden");
    }

    const comBox = $("liveCommittedBanner");
    if (st.last_committed) {
      const c = st.last_committed;
      comBox.innerHTML = `<span>✅ 最近自动入库 (${esc(c.committed_at)})：对战 #${c.battle_id} ${c.opponent_name ? `vs ${esc(c.opponent_name)}` : ""} ${c.opponent_team_id ? `· 对手队伍已存库 #${c.opponent_team_id}` : ""}</span>
        <div class="battle-actions">
          ${c.opponent_team_id ? `<button class="btn btn-accent btn-xs" data-open-opp="${c.opponent_team_id}">查看已存对手库</button>` : ""}
          <button class="btn btn-ghost btn-xs" data-edit-battle="${c.battle_id}">查看对战</button>
        </div>`;
      comBox.classList.remove("hidden");
      if (prevCommittedId !== c.battle_id) loadHeaderCounts();
    } else {
      comBox.classList.add("hidden");
    }

    // Current captured battle details
    const cur = st.current || {};
    $("liveResultPill").innerHTML = cur.win_or_lose && cur.win_or_lose !== "unknown" ? resultBadge(cur.win_or_lose) : formatBadge(st.battle_format);
    const metaPills = [];
    if (cur.opponent_name) metaPills.push(`<span class="tag">对手：${esc(cur.opponent_name)}</span>`);
    if (cur.start_rating != null) metaPills.push(`<span class="tag">战前 R：${cur.start_rating}</span>`);
    if (cur.end_rating != null) metaPills.push(`<span class="tag">战后 R：${cur.end_rating}</span>`);
    if (cur.opponent_rating != null) metaPills.push(`<span class="tag">对手 R：${cur.opponent_rating}</span>`);
    $("liveMetaPills").innerHTML = metaPills.join("") || `<span class="muted">等待 OCR 捕获对手 ID 与 Rating...</span>`;

    const leadN = st.battle_format === "double" ? 2 : 1;
    const yourItems = cur.your_items || {};
    $("liveYourTeam").innerHTML = (cur.your_team || []).length
      ? cur.your_team
          .map((sp) => {
            const idx = (cur.your_selected || []).indexOf(sp);
            const it = yourItems[sp] ? ` · ${yourItems[sp]}` : "";
            return renderMonChip(sp, { label: `${sp}${it}`, selected: idx >= 0, lead: idx >= 0 && idx < leadN, order: idx >= 0 ? idx + 1 : 0 });
          })
          .join("")
      : `<span class="muted">暂未识别到我方宝可梦（进入选人预览或对战后自动锁定）</span>`;

    $("liveOppTeam").innerHTML = (cur.opponent_team || []).length
      ? cur.opponent_team
          .map((sp) => {
            const idx = (cur.opponent_selected || []).indexOf(sp);
            return renderMonChip(sp, { selected: idx >= 0, lead: idx >= 0 && idx < leadN, order: idx >= 0 ? idx + 1 : 0 });
          })
          .join("")
      : `<span class="muted">暂未识别到对手宝可梦（红卡无文字，可由下方模板自动识别或点选记忆）</span>`;

    // Render 6 opponent crimson card crops + 1-click self-learning inputs
    const oppSlots = cur.opponent_slots || [];
    const cardsBox = $("liveOppCardsBox");
    if (oppSlots.length) {
      cardsBox.classList.remove("hidden");
      $("liveLearnedCount").textContent = `已学习 ${st.learned_templates || 0} 个 1080p 红卡模板 · 点选确认即自动记忆`;
      const grid = $("liveOppCardsGrid");
      // Avoid resetting focused input while user is typing
      const focusedSlot = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.learnSlot;
      if (!focusedSlot) {
        grid.innerHTML = "";
        for (const s of oppSlots) {
          const card = document.createElement("div");
          card.className = `opp-card-slot ${s.species ? "confirmed" : ""}`;
          const srcLabel =
            s.source === "manual" ? "已确认" :
            s.source === "learned" ? `ViT模板 ${Math.round((s.score || 0) * 100)}%` :
            s.source === "vit_model" ? `ViT模型 ${Math.round((s.score || 0) * 100)}%` :
            s.source === "vit_low" ? `ViT候选 ${Math.round((s.score || 0) * 100)}%` :
            s.source === "sprite" ? `候选 ${Math.round((s.score || 0) * 100)}%` : "待点选";
          card.innerHTML = `
            <img class="opp-card-thumb" src="${esc(s.thumb || FALLBACK_ICON)}" alt="对手#${s.slot}" />
            <div class="opp-card-slot-body">
              <div class="opp-card-slot-head"><strong>对手 #${s.slot}</strong><span>${esc(srcLabel)}</span></div>
            </div>`;
          const inp = document.createElement("input");
          inp.type = "text";
          inp.dataset.learnSlot = String(s.slot);
          inp.placeholder = (s.candidates && s.candidates[0]) ? `候选: ${s.candidates[0].species}` : "输入宝可梦名回车记忆";
          inp.value = s.species || "";
          const commitSlot = async (val) => {
            const zh = toZhPokemon(val);
            if (!zh) return;
            inp.value = zh;
            try {
              const res = await api("/api/live/learn-slot", {
                method: "POST",
                body: JSON.stringify({ slot: s.slot, species: zh }),
              });
              toast(`已确认对手 #${s.slot}：${zh}（红卡模板已保存，下次自动识别）`);
              renderLiveStatus(res.status);
            } catch (err) {
              toast(err.message, "err");
            }
          };
          inp.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter" && $("acDropdown").classList.contains("hidden")) {
              ev.preventDefault();
              commitSlot(inp.value);
            }
          });
          bindAutocomplete(inp, "pokemon", (val) => commitSlot(val));
          card.querySelector(".opp-card-slot-body").appendChild(inp);
          grid.appendChild(card);
        }
      }
    } else {
      cardsBox.classList.add("hidden");
    }

    // Revealed opponent items / abilities / moves / tera
    const revEntries = Object.entries(cur.opponent_revealed || {});
    $("liveOppRevealed").innerHTML = revEntries.length
      ? revEntries
          .map(([sp, info]) => {
            const parts = [];
            if (info.item) parts.push(`道具: ${info.item}`);
            if (info.ability) parts.push(`特性: ${info.ability}`);
            if (info.tera_type) parts.push(`太晶: ${info.tera_type}`);
            if (info.moves && info.moves.length) parts.push(`招式: ${info.moves.join(" / ")}`);
            return `<div class="revealed-mini-row">
              <img class="mon-avatar" src="${esc(getIcon(sp))}" onerror="this.src='${FALLBACK_ICON}'" />
              <strong>${esc(sp)}</strong>
              <span class="muted">${esc(parts.join(" · ") || "已出战")}</span>
            </div>`;
          })
          .join("")
      : `<span class="muted">战斗中从底部消息框自动提取对手招式、道具、特性与太晶...</span>`;

    // Turns log
    const turns = cur.turns || [];
    $("liveTurnsList").innerHTML = turns.length
      ? turns
          .slice()
          .reverse()
          .map((t) => `<div class="live-turn-item"><strong>#${t.turn}</strong> ${esc(t.action)}</div>`)
          .join("")
      : `<span class="muted">等待战斗消息框 OCR 事件...</span>`;

    // Opponent Intelligence Radar
    const intel = st.intel_match || { saved_matches: [], past_battles: [] };
    const sm = intel.saved_matches || [];
    const pb = intel.past_battles || [];
    if (sm.length || pb.length) {
      $("liveRadarBadge").textContent = `命中 ${sm.length} 套库中构筑 · ${pb.length} 场历史`;
      const cards = [];
      for (const s of sm.slice(0, 3)) {
        const bs = s.battle_stats || { wins: 0, losses: 0 };
        cards.push(`<div class="intel-item">
          <div class="intel-item-title">
            <span>🗃️ ${esc(s.name)}</span>
            <button class="btn btn-accent btn-xs" data-open-opp="${s.id}">详情 (重合${s.overlap}只)</button>
          </div>
          <div class="muted" style="margin-top:4px">${esc(s.archetype)} · ${starsText(s.threat_level)} · 历史 ${bs.wins}胜${bs.losses}负</div>
          ${s.counter_notes ? `<div style="margin-top:5px">💡 ${esc(s.counter_notes)}</div>` : ""}
        </div>`);
      }
      for (const b of pb.slice(0, 2)) {
        cards.push(`<div class="intel-item">
          <div class="intel-item-title">
            <span>⚔️ 历史 vs ${esc(b.opponent_name || "匿名")}</span>
            ${resultBadge(b.win_or_lose)}
          </div>
          <div class="muted" style="margin-top:4px">重合 ${b.overlap} 只 · 我方曾选出：${esc((b.your_selected || []).join(" / ") || "未记")}</div>
        </div>`);
      }
      $("liveRadarBody").innerHTML = cards.join("");
    } else {
      $("liveRadarBadge").textContent = (cur.opponent_team || []).length ? "新遭遇构筑（尚未入库）" : "等待识别对手";
      $("liveRadarBody").innerHTML = `<div class="muted">${
        (cur.opponent_team || []).length
          ? "当前对手队伍尚未命中历史档案，本局结束后将自动保存到【对手队伍数据库】！"
          : "识别到对手 2 只以上宝可梦后，自动检索本地【对手队伍数据库】与历史交手胜率、已知配招及对策笔记。"
      }</div>`;
    }

    // Event log & raw OCR text
    $("liveEventLog").innerHTML = (st.live_log || []).length
      ? st.live_log
          .map((l) => `<div class="log-entry ${esc(l.level)}"><span class="muted">${esc(l.time)}</span><span>${esc(l.text)}</span></div>`)
          .join("")
      : `<div class="muted">等待状态机日志...</div>`;

    $("liveOcrRaw").innerHTML = (st.ocr_items || []).length
      ? st.ocr_items
          .map((o) => `<span class="ocr-chip" title="置信度 ${o.score} (${Math.round(o.cx * 100)}%, ${Math.round(o.cy * 100)}%)">${esc(o.text)}</span>`)
          .join("")
      : `<div class="muted">OCR 原始识别文本将显示在此处...</div>`;
  }

  function bindLiveEvents() {
    $("liveSourceType").addEventListener("change", async () => {
      if (($("liveSourceType").value === "camera" || $("liveSourceType").value === "virtual") && !(state.liveSources.cameras || []).length) {
        await loadLiveSources(true);
      } else {
        renderLiveSourceOptions();
      }
    });

    $("btnRefreshSources").addEventListener("click", async () => {
      try {
        await loadLiveSources(true);
        toast("已刷新可用窗口、采集卡与虚拟设备列表");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnLiveStart").addEventListener("click", async () => {
      try {
        const st = await api("/api/live/start", { method: "POST", body: JSON.stringify(getLiveFormConfig()) });
        renderLiveStatus(st);
        ensureLivePolling(true);
        toast("已开启实时 OCR 对战捕捉！");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnLiveStop").addEventListener("click", async () => {
      try {
        const st = await api("/api/live/stop", { method: "POST", body: "{}" });
        renderLiveStatus(st);
        ensureLivePolling(false);
        toast("已停止实时捕捉");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnLiveCaptureOnce").addEventListener("click", async () => {
      try {
        toast("正在抓取当前画面并执行中文 OCR...");
        const st = await api("/api/live/capture-once", { method: "POST", body: JSON.stringify(getLiveFormConfig()) });
        renderLiveStatus(st);
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnLiveUploadImg").addEventListener("click", () => $("liveImageInput").click());
    $("liveImageInput").addEventListener("change", async (e) => {
      const f = e.target.files[0];
      if (!f) return;
      await sendImageFileToLiveOcr(f);
      e.target.value = "";
    });

    // Global Ctrl+V clipboard screenshot paste when on Live OCR view
    document.addEventListener("paste", async (e) => {
      if (state.view !== "live") return;
      const items = (e.clipboardData && e.clipboardData.items) || [];
      for (const it of items) {
        if (it.type && it.type.startsWith("image/")) {
          const blob = it.getAsFile();
          if (blob) {
            e.preventDefault();
            await sendImageFileToLiveOcr(blob);
          }
          break;
        }
      }
    });

    async function sendImageFileToLiveOcr(fileOrBlob) {
      try {
        const b64 = await new Promise((resolve, reject) => {
          const r = new FileReader();
          r.onload = () => resolve(r.result);
          r.onerror = reject;
          r.readAsDataURL(fileOrBlob);
        });
        toast("正在对截图执行 RapidOCR 识别...");
        const st = await api("/api/live/upload-frame", {
          method: "POST",
          body: JSON.stringify({
            image_base64: b64,
            layout_split_x: (Number($("liveSplitX").value) || 50) / 100,
          }),
        });
        renderLiveStatus(st);
        toast(`识别完成：共检出 ${(st.ocr_items || []).length} 段文本`);
      } catch (err) {
        toast(`截图识别失败：${err.message}`, "err");
      }
    }

    // Live config updates
    $("liveSplitX").addEventListener("input", () => {
      $("liveSplitXVal").textContent = `${$("liveSplitX").value}%`;
    });
    $("liveSplitX").addEventListener("change", () =>
      api("/api/live/config", { method: "POST", body: JSON.stringify({ layout_split_x: Number($("liveSplitX").value) / 100 }) }).catch(() => {})
    );
    $("liveAutoCommit").addEventListener("change", () =>
      api("/api/live/config", { method: "POST", body: JSON.stringify({ auto_commit: $("liveAutoCommit").checked }) }).catch(() => {})
    );
    $("liveAutoSaveOpp").addEventListener("change", () =>
      api("/api/live/config", { method: "POST", body: JSON.stringify({ auto_save_opponent_db: $("liveAutoSaveOpp").checked }) }).catch(() => {})
    );
    $("liveFormat").addEventListener("change", () =>
      api("/api/live/config", { method: "POST", body: JSON.stringify({ battle_format: $("liveFormat").value }) }).catch(() => {})
    );
    $("liveInterval").addEventListener("change", () =>
      api("/api/live/config", { method: "POST", body: JSON.stringify({ interval_sec: Number($("liveInterval").value) || 0.0333 }) }).catch(() => {})
    );
    $("liveResolution").addEventListener("change", () => {
      const is1080 = $("liveResolution").value === "1920x1080";
      api("/api/live/config", {
        method: "POST",
        body: JSON.stringify({ capture_width: 1920, capture_height: 1080, force_resize: is1080 }),
      }).catch(() => {});
    });

    // Manual stage switching by clicking stage pills
    $("liveStageBar").addEventListener("click", async (e) => {
      const step = e.target.closest(".stage-step");
      if (!step || step.dataset.stage === "COMMITTED") return;
      const st = await api("/api/live/stage", { method: "POST", body: JSON.stringify({ stage: step.dataset.stage }) });
      renderLiveStatus(st);
    });

    // Commit now / Reset / Bring to manual modal
    $("btnLiveCommitNow").addEventListener("click", async () => {
      try {
        const res = await api("/api/live/commit", {
          method: "POST",
          body: JSON.stringify({ save_opponent_to_db: $("liveAutoSaveOpp").checked }),
        });
        renderLiveStatus(res.status);
        loadHeaderCounts();
        toast("已将实时捕捉的对战与对手队伍写入数据库！");
      } catch (err) {
        toast(err.message, "err");
      }
    });

    $("btnLiveReset").addEventListener("click", async () => {
      const st = await api("/api/live/reset", { method: "POST", body: "{}" });
      renderLiveStatus(st);
      toast("已清空本局缓存");
    });

    $("btnLiveToManual").addEventListener("click", async () => {
      const cur = (state.liveStatus && state.liveStatus.current) || {};
      await openBattleModal(null);
      $("bfFormat").value = (state.liveStatus && state.liveStatus.battle_format) || "single";
      $("bfResult").value = cur.win_or_lose && cur.win_or_lose !== "unknown" ? cur.win_or_lose : "win";
      $("bfOppName").value = cur.opponent_name || "";
      $("bfStartRating").value = cur.start_rating ?? "";
      $("bfEndRating").value = cur.end_rating ?? "";
      $("bfOppRating").value = cur.opponent_rating ?? "";
      if ((cur.your_team || []).length) {
        state.bfYourTeam = Array.from({ length: 6 }, (_, i) => cur.your_team[i] || "");
      }
      state.bfYourSelected = [...(cur.your_selected || [])];
      state.bfOppTeam = Array.from({ length: 6 }, (_, i) => (cur.opponent_team || [])[i] || "");
      state.bfOppSelected = [...(cur.opponent_selected || [])];
      state.bfOppRevealed = JSON.parse(JSON.stringify(cur.opponent_revealed || {}));
      state.bfTurns = JSON.parse(JSON.stringify(cur.turns || []));
      renderBattleSlots("your");
      renderBattleSlots("opp");
      renderRevealedEditor();
      renderTurnsEditor();
      runLiveIntelMatch();
    });

    // Interactive ROI drag on preview stage
    const stage = $("livePreviewStage");
    const roiBox = $("liveRoiDrawBox");
    let dragStart = null;
    stage.addEventListener("mousedown", (e) => {
      if ($("livePreviewImg").classList.contains("hidden")) return;
      const rect = $("livePreviewImg").getBoundingClientRect();
      if (e.clientX < rect.left || e.clientX > rect.right || e.clientY < rect.top || e.clientY > rect.bottom) return;
      dragStart = { x: e.clientX - rect.left, y: e.clientY - rect.top, rect };
      roiBox.classList.remove("hidden");
      roiBox.style.left = `${dragStart.x}px`;
      roiBox.style.top = `${dragStart.y}px`;
      roiBox.style.width = "0px";
      roiBox.style.height = "0px";
    });
    window.addEventListener("mousemove", (e) => {
      if (!dragStart) return;
      const r = dragStart.rect;
      const cx = Math.max(0, Math.min(r.width, e.clientX - r.left));
      const cy = Math.max(0, Math.min(r.height, e.clientY - r.top));
      const x = Math.min(dragStart.x, cx);
      const y = Math.min(dragStart.y, cy);
      const w = Math.abs(cx - dragStart.x);
      const h = Math.abs(cy - dragStart.y);
      roiBox.style.left = `${x}px`;
      roiBox.style.top = `${y}px`;
      roiBox.style.width = `${w}px`;
      roiBox.style.height = `${h}px`;
    });
    window.addEventListener("mouseup", async (e) => {
      if (!dragStart) return;
      const r = dragStart.rect;
      const cx = Math.max(0, Math.min(r.width, e.clientX - r.left));
      const cy = Math.max(0, Math.min(r.height, e.clientY - r.top));
      const x = Math.min(dragStart.x, cx) / r.width;
      const y = Math.min(dragStart.y, cy) / r.height;
      const w = Math.abs(cx - dragStart.x) / r.width;
      const h = Math.abs(cy - dragStart.y) / r.height;
      dragStart = null;
      roiBox.classList.add("hidden");
      if (w > 0.08 && h > 0.08) {
        // Compose relative to existing ROI if already cropped
        const base = state.liveRoi || [0, 0, 1, 1];
        const nextRoi = [
          Number((base[0] + x * base[2]).toFixed(4)),
          Number((base[1] + y * base[3]).toFixed(4)),
          Number((w * base[2]).toFixed(4)),
          Number((h * base[3]).toFixed(4)),
        ];
        state.liveRoi = nextRoi;
        const st = await api("/api/live/config", { method: "POST", body: JSON.stringify({ roi: nextRoi }) });
        renderLiveStatus(st);
        toast("已锁定自定义捕捉选区！下次抓帧仅识别选区内画面");
      }
    });

    $("btnClearRoi").addEventListener("click", async () => {
      state.liveRoi = null;
      const st = await api("/api/live/config", { method: "POST", body: JSON.stringify({ roi: null }) });
      renderLiveStatus(st);
      toast("已恢复全画面识别");
    });
  }

  // ---------- Boot ----------
  async function init() {
    const savedTheme = localStorage.getItem("pcl_theme");
    if (savedTheme === "light" || savedTheme === "dark") {
      document.documentElement.dataset.theme = savedTheme;
    }
    wireEvents();
    bindLiveEvents();
    try {
      const dex = await api("/api/pokedex");
      buildIndexes(dex);
    } catch (err) {
      toast(`图鉴数据加载失败：${err.message}`, "err");
    }
    await refreshCurrentView();
  }

  init();
})();
