/* Ring Wizard: cast spells with the wrist gestures the ring's IMU detects.
 *
 * The BHI360 motion sensor in the ring recognizes three wrist gestures by
 * itself. senswear-mouse relays them through its local gesture bridge as
 * Server-Sent Events (GET /events):
 *
 *   flick in  -> fire spell        (keyboard: Left arrow)
 *   flick out -> ice spell         (keyboard: Right arrow)
 *   shake     -> lightning spell   (keyboard: Space or Up arrow)
 *
 * Monsters drift toward the ring. Each shows the gesture that banishes it, and
 * only the closest one can be hit. While a round or the practice screen is on,
 * the page asks senswear-mouse to hold the pointer still so flicks do not fling
 * it around (POST /api/hold). The hold ends when the page pauses, loses focus
 * or closes.
 */
(() => {
  "use strict";

  // ------------------------------------------------------------ elements --
  const canvas = document.getElementById("game");
  const ctx = canvas.getContext("2d");
  const overlay = document.getElementById("overlay");
  const card = document.getElementById("card");
  const toastEl = document.getElementById("toast");
  const flashEl = document.getElementById("flash");
  const practicePanel = document.getElementById("practice");
  const feedEl = document.getElementById("feed");
  const hud = {
    score: document.getElementById("score"),
    combo: document.getElementById("combo"),
    lives: document.getElementById("lives"),
    livesStat: document.getElementById("lives-stat"),
    banished: document.getElementById("banished"),
    best: document.getElementById("best"),
    lastGesture: document.getElementById("last-gesture"),
    conn: document.getElementById("conn"),
    connText: document.getElementById("conn-text"),
  };

  // ----------------------------------------------------------- constants --
  const SPELLS = {
    flick_in: { label: "Flick in", spell: "Fire", color: "#ff8a3d", how: "Twist your wrist quickly inward, then back" },
    flick_out: { label: "Flick out", spell: "Ice", color: "#7fe3ff", how: "Twist your wrist quickly outward, then back" },
    shake: { label: "Shake", spell: "Lightning", color: "#c792ff", how: "Give your hand a short, quick shake" },
  };
  const SPELL_IDS = Object.keys(SPELLS);
  const START_LIVES = 3;
  const MAX_COMBO = 5;
  const CARD_ARM_MS = 1200; // gestures right after a screen change are ignored
  const FEED_SIZE = 8;
  const BEST_KEY = "ringwizard.best";
  const ACCENT = "#5ad1ff";

  // --------------------------------------------------------------- state --
  const state = {
    mode: "menu", // menu | play | practice | over
    paused: false,
    width: 0,
    height: 0,
    R: 40,
    time: 0,
    playTime: 0,
    score: 0,
    best: readBest(),
    lives: START_LIVES,
    combo: 1,
    banished: 0,
    monsters: [],
    bolts: [],
    particles: [],
    texts: [],
    stars: [],
    spawnTimer: 0,
    recentSpells: [],
    ringPulse: null,
    gestureLabel: null,
    stats: newStats(),
    practiceCounts: { flick_in: 0, flick_out: 0, shake: 0 },
    practiceAllShown: false,
    feed: [],
    shake: 0,
    flash: 0,
    muted: false,
    nextId: 1,
    cardShownAt: 0,
  };

  const bridge = {
    mode: location.protocol === "file:" ? "file" : "connecting",
    online: false,
    client: null,
    status: null,
    holdSent: null,
    holdRetryAt: 0,
  };

  const eventLog = [];
  function logEvent(kind, detail) {
    eventLog.push({ t: Math.round(state.time * 1000) / 1000, kind, detail });
    if (eventLog.length > 150) eventLog.shift();
  }

  function newStats() {
    return { correct: 0, wrong: 0, bestCombo: 1, gestures: { flick_in: 0, flick_out: 0, shake: 0 } };
  }

  function readBest() {
    try {
      return Number(localStorage.getItem(BEST_KEY) || 0) || 0;
    } catch (e) {
      return 0;
    }
  }

  function writeBest(value) {
    try {
      localStorage.setItem(BEST_KEY, String(value));
    } catch (e) {
      // Storage unavailable; the best score lasts this visit.
    }
  }

  // ------------------------------------------------------------- helpers --
  const rand = (a, b) => a + Math.random() * (b - a);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const playing = () => state.mode === "play" && !state.paused;

  function showToast(message, ms = 2400) {
    toastEl.textContent = message;
    toastEl.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toastEl.classList.remove("show"), ms);
  }

  function ringPos() {
    return { x: state.width / 2, y: state.height - state.R * 2.2 };
  }

  // --------------------------------------------------------------- audio --
  let audio = null;
  function ensureAudio() {
    if (state.muted) return;
    try {
      if (!audio) audio = new (window.AudioContext || window.webkitAudioContext)();
      if (audio.state === "suspended") audio.resume().catch(() => {});
    } catch (e) {
      audio = null;
    }
  }
  const soundOn = () => audio !== null && !state.muted && audio.state === "running";

  function tone(freq, duration, type = "sine", gain = 0.15, slideTo = null, delay = 0) {
    if (!soundOn()) return;
    const t0 = audio.currentTime + delay;
    const osc = audio.createOscillator();
    const amp = audio.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freq, t0);
    if (slideTo) osc.frequency.exponentialRampToValueAtTime(slideTo, t0 + duration);
    amp.gain.setValueAtTime(0.0001, t0);
    amp.gain.exponentialRampToValueAtTime(gain, t0 + 0.01);
    amp.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);
    osc.connect(amp).connect(audio.destination);
    osc.start(t0);
    osc.stop(t0 + duration + 0.05);
  }

  function noise(duration, gain = 0.2, cutoff = 800) {
    if (!soundOn()) return;
    const length = Math.floor(audio.sampleRate * duration);
    const buffer = audio.createBuffer(1, length, audio.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < length; i++) data[i] = (Math.random() * 2 - 1) * (1 - i / length);
    const source = audio.createBufferSource();
    source.buffer = buffer;
    const filter = audio.createBiquadFilter();
    filter.type = "lowpass";
    filter.frequency.value = cutoff;
    const amp = audio.createGain();
    amp.gain.value = gain;
    source.connect(filter).connect(amp).connect(audio.destination);
    source.start();
  }

  const sfx = {
    flick_in: () => {
      noise(0.25, 0.25, 1200);
      tone(180, 0.25, "sawtooth", 0.08, 420);
    },
    flick_out: () => [1318, 1760, 2093].forEach((f, i) => tone(f, 0.12, "triangle", 0.09, null, i * 0.04)),
    shake: () => {
      noise(0.18, 0.35, 4000);
      tone(90, 0.2, "square", 0.08, 60);
    },
    banish: (combo) => tone(440 * Math.pow(1.12, combo - 1), 0.16, "sine", 0.15, 880 * Math.pow(1.12, combo - 1)),
    fizzle: () => tone(160, 0.2, "square", 0.07, 110),
    hurt: () => {
      noise(0.4, 0.4, 500);
      tone(120, 0.4, "sawtooth", 0.14, 50);
    },
    over: () => [523, 392, 330, 262].forEach((f, i) => tone(f, 0.28, "triangle", 0.13, null, i * 0.16)),
  };

  // -------------------------------------------------------------- layout --
  function resize() {
    const dpr = window.devicePixelRatio || 1;
    state.width = window.innerWidth;
    state.height = window.innerHeight;
    canvas.width = Math.round(state.width * dpr);
    canvas.height = Math.round(state.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    state.R = clamp(Math.min(state.width, state.height) * 0.05, 26, 64);
    for (const m of state.monsters) m.x0 = clamp(m.x0, m.r, Math.max(m.r, state.width - m.r));
    state.stars = [];
    const count = Math.round((state.width * state.height) / 9000);
    for (let i = 0; i < count; i++) {
      state.stars.push({ x: rand(0, state.width), y: rand(0, state.height * 0.75), r: rand(0.5, 1.8), phase: rand(0, 6.28), speed: rand(0.5, 2) });
    }
  }

  // ------------------------------------------------------------ monsters --
  function travelTime() {
    return Math.max(4.8, 9 - state.playTime * 0.045);
  }

  function spawnInterval() {
    return Math.max(1.6, 3.4 - state.playTime * 0.022);
  }

  function maxAlive() {
    return state.playTime < 30 ? 3 : state.playTime < 60 ? 4 : 5;
  }

  function pickSpell() {
    let spell = SPELL_IDS[Math.floor(Math.random() * SPELL_IDS.length)];
    const recent = state.recentSpells;
    if (recent.length >= 2 && recent[recent.length - 1] === spell && recent[recent.length - 2] === spell) {
      const others = SPELL_IDS.filter((s) => s !== spell);
      spell = others[Math.floor(Math.random() * others.length)];
    }
    recent.push(spell);
    if (recent.length > 4) recent.shift();
    return spell;
  }

  function spawnMonster(spell = pickSpell()) {
    const r = state.R * 0.72;
    const x0 = rand(state.width * 0.12, state.width * 0.88);
    const monster = {
      id: state.nextId++,
      spell,
      x0,
      y0: -r * 1.6,
      x: x0,
      y: -r * 1.6,
      r,
      progress: 0,
      travel: travelTime(),
      age: 0,
      phase: rand(0, Math.PI * 2),
      dying: false,
      removed: false,
      wobble: 0,
      deflect: 0,
      fade: 1,
    };
    state.monsters.push(monster);
    logEvent("spawn", `${spell}#${monster.id} travel=${monster.travel.toFixed(1)}s`);
    return monster;
  }

  function frontMonster() {
    let best = null;
    for (const m of state.monsters) {
      if (m.dying || m.removed) continue;
      if (!best || m.progress > best.progress) best = m;
    }
    return best;
  }

  function updateMonsters(dt) {
    const ring = ringPos();
    const targetY = ring.y - state.R * 1.15;
    for (const m of state.monsters) {
      m.age += dt;
      m.wobble = Math.max(0, m.wobble - dt * 2.5);
      m.deflect = Math.max(0, m.deflect - dt * 3);
      if (m.dying) {
        // Frozen until the spell arrives (see arrive()).
        continue;
      }
      m.progress += dt / m.travel;
      const p = Math.min(1, m.progress);
      m.x = m.x0 + (ring.x - m.x0) * p + Math.sin(m.age * 1.4 + m.phase) * state.R * 0.7 * (1 - p);
      m.y = m.y0 + (targetY - m.y0) * p;
      if (m.progress >= 1) monsterReachedRing(m);
      if (state.mode !== "play") break;
    }
    state.monsters = state.monsters.filter((m) => !m.removed);
  }

  function monsterReachedRing(m) {
    m.removed = true;
    state.lives -= 1;
    state.combo = 1;
    state.shake = 0.45;
    state.flash = 0.6;
    const ring = ringPos();
    burst(ring.x, ring.y - state.R, "#ff6b6b", 26, 1.4);
    burst(ring.x, ring.y - state.R, SPELLS[m.spell].color, 12, 1);
    floatText(ring.x, ring.y - state.R * 2, "Ouch!", "#ff6b6b");
    sfx.hurt();
    logEvent("hit", `${m.spell}#${m.id} reached the ring, lives=${state.lives}`);
    if (state.lives <= 0) endRound();
  }

  // --------------------------------------------------------------- bolts --
  function fireBolt(spell, target, outcome) {
    const ring = ringPos();
    const R = state.R;
    state.bolts.push({
      spell,
      x0: ring.x,
      y0: ring.y - R * 0.8,
      x: ring.x,
      y: ring.y - R * 0.8,
      tx: target ? target.x : ring.x + rand(-R * 3, R * 3),
      ty: target ? target.y : -R * 2,
      target,
      outcome, // hit | deflect | sky
      t: 0,
      duration: spell === "shake" ? 0.12 : target ? 0.3 : 0.7,
      done: false,
      linger: 0,
    });
  }

  function updateBolts(dt) {
    for (const b of state.bolts) {
      if (b.done) {
        b.linger += dt;
        continue;
      }
      b.t += dt;
      if (b.target && !b.target.removed) {
        b.tx = b.target.x;
        b.ty = b.target.y;
      }
      const k = Math.min(1, b.t / b.duration);
      b.x = b.x0 + (b.tx - b.x0) * k;
      b.y = b.y0 + (b.ty - b.y0) * k;
      if (b.spell !== "shake" && Math.random() < 0.8) {
        const color = SPELLS[b.spell].color;
        state.particles.push({ x: b.x, y: b.y, vx: rand(-30, 30), vy: rand(-30, 30), life: rand(0.2, 0.45), age: 0, r: rand(2, 4), color, gravity: 0 });
      }
      if (k >= 1) {
        b.done = true;
        arrive(b);
      }
    }
    state.bolts = state.bolts.filter((b) => !b.done || (b.spell === "shake" && b.linger < 0.18));
  }

  function arrive(bolt) {
    const color = SPELLS[bolt.spell].color;
    if (bolt.outcome === "hit" && bolt.target && !bolt.target.removed) {
      const m = bolt.target;
      m.removed = true;
      state.monsters = state.monsters.filter((x) => x !== m);
      burst(m.x, m.y, color, 26, 1.2);
      burst(m.x, m.y, "#ffffff", 8, 0.8);
      floatText(m.x, m.y - m.r * 1.6, `+${m.points}${m.comboAt > 1 ? "  x" + m.comboAt : ""}`, color);
      sfx.banish(m.comboAt || 1);
    } else if (bolt.outcome === "deflect" && bolt.target && !bolt.target.removed) {
      bolt.target.deflect = 1;
      burst(bolt.target.x, bolt.target.y - bolt.target.r * 0.6, color, 10, 0.6);
    } else if (bolt.outcome === "sky") {
      burst(bolt.x, Math.max(bolt.y, state.R * 2), color, 10, 0.7);
    }
  }

  // ------------------------------------------------------------- effects --
  function burst(x, y, color, count = 12, speed = 1) {
    for (let i = 0; i < count; i++) {
      const a = rand(0, Math.PI * 2);
      const v = rand(60, 240) * speed;
      state.particles.push({ x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v - 40, life: rand(0.4, 0.9), age: 0, r: rand(2, 5), color, gravity: 300 });
    }
  }

  function floatText(x, y, text, color) {
    state.texts.push({ x, y, text, color, age: 0, life: 1.1 });
  }

  function updateEffects(dt) {
    for (const p of state.particles) {
      p.age += dt;
      p.x += p.vx * dt;
      p.y += p.vy * dt;
      p.vy += p.gravity * dt;
    }
    state.particles = state.particles.filter((p) => p.age < p.life);
    for (const t of state.texts) {
      t.age += dt;
      t.y -= 40 * dt;
    }
    state.texts = state.texts.filter((t) => t.age < t.life);
  }

  // ------------------------------------------------------------ gestures --
  /** Entry point for every gesture, from the ring or the keyboard. */
  function onGesture(id, source) {
    if (!SPELLS[id]) return;
    logEvent("gesture", `${id} (${source})`);
    state.gestureLabel = { id, source, t: state.time };
    state.ringPulse = { color: SPELLS[id].color, t: state.time };
    setLastGesture(id, source);
    if (state.mode === "practice") {
      practiceGesture(id);
      return;
    }
    if (playing()) {
      castInPlay(id);
      return;
    }
    if (performance.now() - state.cardShownAt < CARD_ARM_MS) return;
    if (state.mode === "play" && state.paused) {
      // Never resume a round in a window the player is not looking at.
      if (!document.hasFocus() || document.hidden) {
        showToast("Click the game window first, then shake to resume", 2500);
        return;
      }
      if (id === "shake") resume();
      else if (id === "flick_in") showMenu();
    } else if (state.mode === "menu" || state.mode === "over") {
      if (id === "shake") startPlay();
      else if (id === "flick_out") startPractice();
    }
  }

  function castInPlay(id) {
    state.stats.gestures[id] += 1;
    sfx[id]();
    const target = frontMonster();
    if (!target) {
      fireBolt(id, null, "sky");
      return;
    }
    if (target.spell === id) {
      target.dying = true;
      target.points = 10 * state.combo;
      target.comboAt = state.combo;
      state.score += target.points;
      state.banished += 1;
      state.stats.correct += 1;
      state.combo = Math.min(MAX_COMBO, state.combo + 1);
      state.stats.bestCombo = Math.max(state.stats.bestCombo, state.combo);
      fireBolt(id, target, "hit");
      logEvent("banish", `${target.spell}#${target.id} +${target.points}`);
    } else {
      state.stats.wrong += 1;
      state.combo = 1;
      target.wobble = 1;
      fireBolt(id, target, "deflect");
      sfx.fizzle();
      floatText(target.x, target.y - target.r * 2.4, `Needs ${SPELLS[target.spell].label}`, SPELLS[target.spell].color);
      logEvent("wrong", `${id} on ${target.spell}#${target.id}`);
    }
  }

  function practiceGesture(id) {
    sfx[id]();
    fireBolt(id, null, "sky");
    state.practiceCounts[id] += 1;
    const tile = practicePanel.querySelector(`.tile[data-spell="${id}"]`);
    if (tile) {
      tile.querySelector(".count").textContent = String(state.practiceCounts[id]);
      tile.classList.add("hit");
      clearTimeout(tile.hitTimer);
      tile.hitTimer = setTimeout(() => tile.classList.remove("hit"), 450);
    }
    if (!state.practiceAllShown && SPELL_IDS.every((s) => state.practiceCounts[s] > 0)) {
      state.practiceAllShown = true;
      showToast("All three gestures work. Press Play when you are ready!", 3500);
    }
  }

  function setLastGesture(id, source) {
    const via = source === "ring" ? "" : ` (${source})`;
    hud.lastGesture.innerHTML = `Last: <b>${SPELLS[id].label}</b>${via}`;
  }

  // ------------------------------------------------------------- bridge --
  /** Events from the gesture bridge (senswear-mouse). */
  function onImuEvent(event) {
    addToFeed(event, "ring");
    if (event.kind === "gesture" && SPELLS[event.name]) onGesture(event.name, "ring");
  }

  function addToFeed(event, source) {
    state.feed.unshift({ at: performance.now(), kind: event.kind || "event", label: event.label || event.name || "?", source });
    if (state.feed.length > FEED_SIZE) state.feed.length = FEED_SIZE;
    if (state.mode === "practice") renderFeed();
  }

  function renderFeed() {
    if (!state.feed.length) {
      feedEl.innerHTML = '<li class="empty">Nothing yet. Move your hand or try a gesture.</li>';
      return;
    }
    const now = performance.now();
    feedEl.innerHTML = state.feed
      .map((e) => {
        const ago = ((now - e.at) / 1000).toFixed(1);
        return `<li class="${e.kind}"><span class="t">${ago} s ago</span><span class="k">${escapeHtml(e.kind)}</span><span>${escapeHtml(e.label)}</span><span class="src">${escapeHtml(e.source)}</span></li>`;
      })
      .join("");
  }

  function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  }

  function connectBridge() {
    if (bridge.mode === "file" || typeof EventSource === "undefined") {
      bridge.mode = "file";
      renderConnection();
      return;
    }
    const source = new EventSource("/events");
    source.addEventListener("hello", (e) => {
      const data = JSON.parse(e.data);
      bridge.client = data.client;
      bridge.online = true;
      bridge.holdSent = null;
      logEvent("bridge", `hello ${data.client}`);
      renderConnection();
    });
    source.addEventListener("status", (e) => {
      bridge.status = JSON.parse(e.data);
      bridge.online = true;
      renderConnection();
    });
    for (const kind of ["gesture", "motion", "activity", "event"]) {
      source.addEventListener(kind, (e) => onImuEvent(JSON.parse(e.data)));
    }
    source.onerror = () => {
      bridge.online = false;
      bridge.client = null;
      renderConnection();
    };
  }

  function renderConnection() {
    let text = "Waiting for the ring";
    let cls = "wait";
    if (bridge.mode === "file") {
      text = "Keyboard only: open it with senswear-mouse --game wizard";
      cls = "off";
    } else if (!bridge.online) {
      text = "senswear-mouse is not running";
      cls = "off";
    } else if (bridge.status && bridge.status.connected) {
      text = "Ring connected";
      cls = "on";
    } else if (bridge.status && bridge.status.scanning) {
      text = "Looking for the ring";
    }
    hud.conn.className = `pill ${cls}`;
    if (hud.connText.textContent !== text) hud.connText.textContent = text;
  }

  /** Ask senswear-mouse to keep the pointer still while gestures drive the game. */
  function syncHold() {
    if (!bridge.client || performance.now() < bridge.holdRetryAt) return;
    const want = !document.hidden && document.hasFocus() && (playing() || state.mode === "practice");
    if (want === bridge.holdSent) return;
    bridge.holdSent = want;
    fetch("/api/hold", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-SensWear-Bridge": "1" },
      body: JSON.stringify({ client: bridge.client, hold: want }),
    })
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        logEvent("hold", String(want));
      })
      .catch(() => {
        bridge.holdSent = null;
        bridge.holdRetryAt = performance.now() + 2000;
      });
  }

  // ------------------------------------------------------------- screens --
  const KEY_HELP = `<p class="note">No ring at hand? Keys: <kbd>&larr;</kbd> flick in, <kbd>&rarr;</kbd> flick out,
    <kbd>Space</kbd> shake. <kbd>Esc</kbd> pauses, <kbd>M</kbd> mutes, <kbd>F</kbd> fullscreen.
    Click or press any key once to turn on sound.</p>`;

  function actionButton(action, icon, gesture, text, secondary = false) {
    return `<button class="action${secondary ? " secondary" : ""}" data-action="${action}">
      <canvas class="icon" data-icon="${icon}"></canvas><span><b>${gesture}</b> ${text}</span></button>`;
  }

  function showCard(html) {
    card.innerHTML = html;
    overlay.classList.remove("hidden");
    state.cardShownAt = performance.now();
    drawIcons(card);
  }

  function hideCard() {
    overlay.classList.add("hidden");
  }

  function showMenu() {
    state.mode = "menu";
    state.paused = false;
    state.monsters = [];
    state.bolts = [];
    practicePanel.classList.add("hidden");
    showCard(`
      <h1><span class="ring"></span>Ring Wizard</h1>
      <p class="big">Your ring is the wand. Flick and shake your hand to banish the monsters.</p>
      <div class="spells">
        ${SPELL_IDS.map((id) => spellTile(id)).join("")}
      </div>
      <div class="actions">
        ${actionButton("play", "shake", "Shake", "to play")}
        ${actionButton("practice", "flick_out", "Flick out", "to practice", true)}
      </div>
      <p class="note">Each monster carries the gesture that banishes it. Hit the closest one first; a wrong spell resets your combo.
      While you play, the ring stops moving the pointer. It moves again when you pause.${state.best ? " Best score: " + state.best + "." : ""}</p>
      ${KEY_HELP}`);
    updateHud();
  }

  function spellTile(id) {
    const s = SPELLS[id];
    const cls = { flick_in: "fire", flick_out: "ice", shake: "storm" }[id];
    return `<div class="spell ${cls}"><canvas class="icon" data-icon="${id}"></canvas>
      <div><b>${s.label}</b><span>${s.spell}</span><small>${s.how}</small></div></div>`;
  }

  function startPlay() {
    state.mode = "play";
    state.paused = false;
    state.playTime = 0;
    state.score = 0;
    state.lives = START_LIVES;
    state.combo = 1;
    state.banished = 0;
    state.monsters = [];
    state.bolts = [];
    state.texts = [];
    state.recentSpells = [];
    state.stats = newStats();
    state.spawnTimer = 1.2;
    hideCard();
    practicePanel.classList.add("hidden");
    showToast("Banish each monster with the gesture it shows!", 2600);
    logEvent("start", "play");
    updateHud();
  }

  function startPractice() {
    state.mode = "practice";
    state.paused = false;
    state.monsters = [];
    state.practiceCounts = { flick_in: 0, flick_out: 0, shake: 0 };
    state.practiceAllShown = false;
    for (const tile of practicePanel.querySelectorAll(".tile")) tile.querySelector(".count").textContent = "0";
    hideCard();
    practicePanel.classList.remove("hidden");
    drawIcons(practicePanel);
    renderFeed();
    logEvent("start", "practice");
    updateHud();
  }

  function pause(reason) {
    if (!playing()) return;
    state.paused = true;
    logEvent("pause", reason);
    toastEl.classList.remove("show");
    showCard(`
      <h2>Paused</h2>
      <p class="big">${reason}</p>
      <p>The ring moves the pointer again while the game is paused.</p>
      <div class="actions">
        ${actionButton("resume", "shake", "Shake", "to resume")}
        ${actionButton("menu", "flick_in", "Flick in", "for the menu", true)}
      </div>
      ${KEY_HELP}`);
  }

  function resume() {
    if (state.mode !== "play" || !state.paused) return;
    state.paused = false;
    hideCard();
    logEvent("resume", "");
  }

  function endRound() {
    if (state.mode !== "play") return;
    state.mode = "over";
    state.paused = false;
    let newBest = false;
    if (state.score > state.best) {
      state.best = state.score;
      writeBest(state.best);
      newBest = true;
    }
    sfx.over();
    toastEl.classList.remove("show");
    const s = state.stats;
    const casts = s.correct + s.wrong;
    const accuracy = casts ? Math.round((100 * s.correct) / casts) + "%" : "--";
    logEvent("end", `score=${state.score} banished=${state.banished}`);
    showCard(`
      <h2>The monsters got through!</h2>
      <div class="score">${state.score}</div>
      <p>${newBest ? "New best score!" : "Best: " + state.best}</p>
      <div class="stats">
        <span>banished <b>${state.banished}</b></span>
        <span>accuracy <b>${accuracy}</b></span>
        <span>best combo <b>x${s.bestCombo}</b></span>
        <span>flick in <b>${s.gestures.flick_in}</b></span>
        <span>flick out <b>${s.gestures.flick_out}</b></span>
        <span>shake <b>${s.gestures.shake}</b></span>
      </div>
      <div class="actions">
        ${actionButton("play", "shake", "Shake", "to play again")}
        ${actionButton("practice", "flick_out", "Flick out", "to practice", true)}
      </div>
      ${KEY_HELP}`);
    updateHud();
  }

  const ACTIONS = {
    play: () => startPlay(),
    practice: () => startPractice(),
    resume: () => resume(),
    menu: () => showMenu(),
  };

  document.addEventListener("click", (e) => {
    const button = e.target.closest("button[data-action]");
    if (!button) return;
    ensureAudio();
    const action = ACTIONS[button.dataset.action];
    if (action) action();
  });

  // ----------------------------------------------------------------- HUD --
  function setText(el, value) {
    const text = String(value);
    if (el.textContent !== text) el.textContent = text;
  }

  function updateHud() {
    setText(hud.score, state.score);
    setText(hud.combo, "x" + state.combo);
    setText(hud.banished, state.banished);
    setText(hud.best, state.best);
    if (hud.lives.dataset.lives !== String(state.lives)) {
      hud.lives.dataset.lives = String(state.lives);
      const lost = Math.max(0, START_LIVES - Math.max(0, state.lives));
      hud.lives.innerHTML = "❤".repeat(Math.max(0, state.lives)) + (lost ? `<span class="lost">${"❤".repeat(lost)}</span>` : "");
    }
    hud.livesStat.style.display = state.mode === "play" ? "" : "none";
  }

  // ------------------------------------------------------------- drawing --
  function drawTwist(g, cx, cy, size, color, counterClockwise) {
    g.save();
    g.translate(cx, cy);
    if (counterClockwise) g.scale(-1, 1);
    const rr = size * 0.3;
    const a0 = Math.PI * 0.8;
    const a1 = Math.PI * 2.2;
    g.strokeStyle = color;
    g.fillStyle = color;
    g.lineWidth = Math.max(2, size * 0.1);
    g.lineCap = "round";
    g.beginPath();
    g.arc(0, 0, rr, a0, a1, false);
    g.stroke();
    const px = Math.cos(a1) * rr;
    const py = Math.sin(a1) * rr;
    const tx = -Math.sin(a1);
    const ty = Math.cos(a1);
    const nx = Math.cos(a1);
    const ny = Math.sin(a1);
    const head = size * 0.17;
    g.beginPath();
    g.moveTo(px + tx * head, py + ty * head);
    g.lineTo(px - tx * head * 0.35 + nx * head * 0.8, py - ty * head * 0.35 + ny * head * 0.8);
    g.lineTo(px - tx * head * 0.35 - nx * head * 0.8, py - ty * head * 0.35 - ny * head * 0.8);
    g.closePath();
    g.fill();
    g.beginPath();
    g.arc(0, 0, size * 0.07, 0, Math.PI * 2);
    g.fill();
    g.restore();
  }

  function drawShakeIcon(g, cx, cy, size, color) {
    g.save();
    g.strokeStyle = color;
    g.lineWidth = Math.max(2, size * 0.09);
    g.lineCap = "round";
    g.lineJoin = "round";
    const w = size * 0.56;
    const h = size * 0.2;
    g.beginPath();
    g.moveTo(cx - w / 2, cy);
    for (let i = 1; i <= 6; i++) {
      const x = cx - w / 2 + (w * i) / 6;
      const y = i === 6 ? cy : cy + (i % 2 ? -h : h);
      g.lineTo(x, y);
    }
    g.stroke();
    g.lineWidth = Math.max(1.5, size * 0.06);
    for (const side of [-1, 1]) {
      g.beginPath();
      g.arc(cx + side * size * 0.38, cy, size * 0.12, side < 0 ? Math.PI * 0.6 : -Math.PI * 0.4, side < 0 ? Math.PI * 1.4 : Math.PI * 0.4);
      g.stroke();
    }
    g.restore();
  }

  function drawGestureIcon(g, id, cx, cy, size, color) {
    const c = color || SPELLS[id].color;
    if (id === "flick_in") drawTwist(g, cx, cy, size, c, true);
    else if (id === "flick_out") drawTwist(g, cx, cy, size, c, false);
    else drawShakeIcon(g, cx, cy, size, c);
  }

  function drawIcons(root) {
    const dpr = window.devicePixelRatio || 1;
    for (const el of root.querySelectorAll("canvas.icon")) {
      const size = el.clientWidth || 44;
      el.width = Math.round(size * dpr);
      el.height = Math.round(size * dpr);
      const g = el.getContext("2d");
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.clearRect(0, 0, size, size);
      drawGestureIcon(g, el.dataset.icon, size / 2, size / 2, size);
    }
  }

  function drawBackground() {
    const w = state.width;
    const h = state.height;
    const grad = ctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "#0a1430");
    grad.addColorStop(1, "#050b18");
    ctx.fillStyle = grad;
    ctx.fillRect(0, 0, w, h);
    for (const s of state.stars) {
      ctx.globalAlpha = 0.35 + 0.45 * (0.5 + 0.5 * Math.sin(state.time * s.speed + s.phase));
      ctx.fillStyle = "#dce9ff";
      ctx.beginPath();
      ctx.arc(s.x, s.y, s.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    const hills = [
      { base: h - state.R * 2.6, amp: state.R * 0.9, freq: 0.004, color: "#0d1c3d" },
      { base: h - state.R * 1.5, amp: state.R * 0.5, freq: 0.007, color: "#0a1631" },
    ];
    for (const hill of hills) {
      ctx.fillStyle = hill.color;
      ctx.beginPath();
      ctx.moveTo(0, h);
      for (let x = 0; x <= w + 30; x += 30) {
        ctx.lineTo(x, hill.base - Math.sin(x * hill.freq + 1.3) * hill.amp - Math.sin(x * hill.freq * 2.7) * hill.amp * 0.35);
      }
      ctx.lineTo(w, h);
      ctx.closePath();
      ctx.fill();
    }
  }

  function drawRing() {
    const p = ringPos();
    const R = state.R;
    const pulse = state.ringPulse;
    const k = pulse ? Math.max(0, 1 - (state.time - pulse.t) / 0.6) : 0;
    ctx.save();
    if (k > 0) {
      ctx.strokeStyle = pulse.color;
      ctx.globalAlpha = k;
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.arc(p.x, p.y, R * (0.9 + (1 - k) * 1.8), 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    const color = k > 0 ? pulse.color : ACCENT;
    ctx.shadowColor = color;
    ctx.shadowBlur = 18 + 24 * k;
    ctx.strokeStyle = ACCENT;
    ctx.lineWidth = R * 0.22;
    ctx.beginPath();
    ctx.arc(p.x, p.y, R * 0.8, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = k > 0 ? color : "#e8f3ff";
    ctx.shadowBlur = 14;
    const gy = p.y - R * 0.8;
    const gs = R * 0.3;
    ctx.beginPath();
    ctx.moveTo(p.x, gy - gs);
    ctx.lineTo(p.x + gs * 0.8, gy);
    ctx.lineTo(p.x, gy + gs * 0.7);
    ctx.lineTo(p.x - gs * 0.8, gy);
    ctx.closePath();
    ctx.fill();
    ctx.restore();

    const label = state.gestureLabel;
    if (label) {
      const age = state.time - label.t;
      if (age < 1.1) {
        ctx.save();
        ctx.globalAlpha = clamp(1.1 - age, 0, 1);
        ctx.fillStyle = SPELLS[label.id].color;
        ctx.font = `800 ${Math.round(R * 0.62)}px Segoe UI, sans-serif`;
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(SPELLS[label.id].label.toUpperCase(), p.x, p.y - R * 2.1 - age * 18);
        ctx.font = `600 ${Math.round(R * 0.3)}px Segoe UI, sans-serif`;
        ctx.fillStyle = "#9fb3d6";
        ctx.fillText(label.source === "ring" ? "detected by the ring" : `from the ${label.source}`, p.x, p.y - R * 1.6 - age * 18);
        ctx.restore();
      }
    }
  }

  function drawMonster(m, isFront) {
    const s = SPELLS[m.spell];
    const r = m.r;
    const wob = Math.sin(m.age * 30) * m.wobble * 5;
    const x = m.x + wob;
    const y = m.y + Math.sin(m.age * 3 + m.phase) * 3;
    ctx.save();
    ctx.globalAlpha = m.fade;
    if (isFront && !m.dying) {
      ctx.save();
      ctx.strokeStyle = "#ffffff";
      ctx.globalAlpha = 0.55 + 0.3 * Math.sin(state.time * 6);
      ctx.lineWidth = 2;
      ctx.setLineDash([7, 6]);
      ctx.beginPath();
      ctx.arc(x, y, r * 1.45, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
    // Body: a ghostly wisp in the colour of the spell that banishes it.
    const body = ctx.createRadialGradient(x - r * 0.3, y - r * 0.4, r * 0.1, x, y, r * 1.1);
    body.addColorStop(0, "#ffffff");
    body.addColorStop(0.35, s.color);
    body.addColorStop(1, "rgba(20, 20, 50, 0.9)");
    ctx.fillStyle = body;
    ctx.shadowColor = s.color;
    ctx.shadowBlur = r * 0.8;
    ctx.beginPath();
    ctx.arc(x, y, r, Math.PI, 0);
    const waves = 4;
    for (let i = 0; i < waves; i++) {
      const x1 = x + r - ((i + 0.5) * 2 * r) / waves;
      const x2 = x + r - ((i + 1) * 2 * r) / waves;
      const sway = Math.sin(m.age * 6 + i) * r * 0.08;
      ctx.quadraticCurveTo(x1, y + r * 1.15 + sway, x2, y + r * 0.85);
    }
    ctx.closePath();
    ctx.fill();
    ctx.shadowBlur = 0;
    // Eyes look at the ring.
    const ring = ringPos();
    const dx = ring.x - x;
    const dy = ring.y - y;
    const d = Math.hypot(dx, dy) || 1;
    for (const side of [-1, 1]) {
      const ex = x + side * r * 0.34;
      const ey = y - r * 0.12;
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.ellipse(ex, ey, r * 0.2, r * 0.24, 0, 0, Math.PI * 2);
      ctx.fill();
      ctx.fillStyle = "#14102a";
      ctx.beginPath();
      ctx.arc(ex + (dx / d) * r * 0.07, ey + (dy / d) * r * 0.08, r * 0.1, 0, Math.PI * 2);
      ctx.fill();
    }
    // Badge with the gesture that banishes it.
    const by = y - r * 1.75;
    const br = r * 0.62;
    ctx.fillStyle = "rgba(6, 12, 30, 0.92)";
    ctx.strokeStyle = s.color;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(x, by, br, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    drawGestureIcon(ctx, m.spell, x, by, br * 1.9);
    ctx.fillStyle = s.color;
    ctx.font = `700 ${Math.max(11, Math.round(r * 0.36))}px Segoe UI, sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "top";
    ctx.fillText(s.label.toUpperCase(), x, y + r * 1.2);
    if (m.deflect > 0) {
      ctx.globalAlpha = m.deflect * m.fade;
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(x, y, r * 1.25, Math.PI * 0.1, Math.PI * 0.9);
      ctx.stroke();
    }
    ctx.restore();
  }

  function drawBolt(b) {
    const color = SPELLS[b.spell].color;
    const R = state.R;
    ctx.save();
    if (b.spell === "shake") {
      // Lightning: a jagged line from the ring to the target.
      ctx.globalAlpha = b.done ? clamp(1 - b.linger / 0.18, 0, 1) : 1;
      ctx.strokeStyle = color;
      ctx.shadowColor = color;
      ctx.shadowBlur = 18;
      ctx.lineWidth = 4;
      ctx.lineJoin = "round";
      const steps = 9;
      ctx.beginPath();
      ctx.moveTo(b.x0, b.y0);
      for (let i = 1; i < steps; i++) {
        const k = i / steps;
        ctx.lineTo(b.x0 + (b.x - b.x0) * k + rand(-R * 0.4, R * 0.4), b.y0 + (b.y - b.y0) * k + rand(-R * 0.15, R * 0.15));
      }
      ctx.lineTo(b.x, b.y);
      ctx.stroke();
      ctx.strokeStyle = "#ffffff";
      ctx.lineWidth = 1.5;
      ctx.stroke();
    } else if (b.spell === "flick_in") {
      // Fire: a glowing ball.
      const grad = ctx.createRadialGradient(b.x, b.y, 1, b.x, b.y, R * 0.36);
      grad.addColorStop(0, "#fff3c4");
      grad.addColorStop(0.45, color);
      grad.addColorStop(1, "rgba(255, 80, 20, 0)");
      ctx.fillStyle = grad;
      ctx.beginPath();
      ctx.arc(b.x, b.y, R * 0.36, 0, Math.PI * 2);
      ctx.fill();
    } else {
      // Ice: a shard pointing where it flies.
      const angle = Math.atan2(b.ty - b.y0, b.tx - b.x0);
      ctx.translate(b.x, b.y);
      ctx.rotate(angle);
      ctx.fillStyle = color;
      ctx.shadowColor = color;
      ctx.shadowBlur = 14;
      ctx.beginPath();
      ctx.moveTo(R * 0.45, 0);
      ctx.lineTo(0, R * 0.14);
      ctx.lineTo(-R * 0.3, 0);
      ctx.lineTo(0, -R * 0.14);
      ctx.closePath();
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.moveTo(R * 0.3, 0);
      ctx.lineTo(0, R * 0.05);
      ctx.lineTo(-R * 0.1, 0);
      ctx.lineTo(0, -R * 0.05);
      ctx.closePath();
      ctx.fill();
    }
    ctx.restore();
  }

  function draw() {
    ctx.save();
    if (state.shake > 0) {
      const s = state.shake * 10;
      ctx.translate(rand(-s, s), rand(-s, s));
    }
    drawBackground();
    const front = state.mode === "play" ? frontMonster() : null;
    for (const m of state.monsters) drawMonster(m, m === front);
    drawRing();
    for (const b of state.bolts) drawBolt(b);
    for (const p of state.particles) {
      ctx.globalAlpha = 1 - p.age / p.life;
      ctx.fillStyle = p.color;
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    for (const t of state.texts) {
      ctx.globalAlpha = 1 - t.age / t.life;
      ctx.fillStyle = t.color;
      ctx.font = "bold 22px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(t.text, t.x, t.y);
    }
    ctx.globalAlpha = 1;
    ctx.restore();
  }

  // -------------------------------------------------------------- update --
  let feedRefreshAt = 0;

  function update(dt) {
    state.time += dt;
    state.shake = Math.max(0, state.shake - dt);
    state.flash = Math.max(0, state.flash - dt * 1.5);
    flashEl.style.opacity = (state.flash * 0.45).toFixed(3);
    updateEffects(dt);
    updateBolts(dt);
    if (state.mode === "practice" && performance.now() > feedRefreshAt) {
      feedRefreshAt = performance.now() + 500;
      renderFeed();
    }
    if (playing()) {
      state.playTime += dt;
      state.spawnTimer -= dt;
      const alive = state.monsters.filter((m) => !m.dying && !m.removed).length;
      if (state.spawnTimer <= 0 && alive < maxAlive()) {
        spawnMonster();
        state.spawnTimer = spawnInterval();
      }
      updateMonsters(dt);
    }
    syncHold();
    updateHud();
  }

  // --------------------------------------------------------------- input --
  const KEY_GESTURES = { ArrowLeft: "flick_in", ArrowRight: "flick_out", ArrowUp: "shake", " ": "shake" };

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") ensureAudio();
    if (KEY_GESTURES[e.key]) {
      e.preventDefault();
      if (!e.repeat) {
        addToFeed({ kind: "gesture", label: SPELLS[KEY_GESTURES[e.key]].label }, "keyboard");
        onGesture(KEY_GESTURES[e.key], "keyboard");
      }
      return;
    }
    if (e.key === "Escape") {
      if (playing()) pause("Paused.");
      else if (state.mode === "play" && state.paused) resume();
      else if (state.mode === "practice" || state.mode === "over") showMenu();
    } else if (e.key === "Enter") {
      if (state.mode === "menu" || state.mode === "over") startPlay();
      else if (state.mode === "play" && state.paused) resume();
    } else if (e.key === "p" || e.key === "P") {
      if (state.mode === "menu" || state.mode === "over") startPractice();
    } else if (e.key === "m" || e.key === "M") {
      state.muted = !state.muted;
      if (!state.muted) ensureAudio();
      showToast(state.muted ? "Sound off" : "Sound on", 900);
    } else if (e.key === "f" || e.key === "F") {
      try {
        if (document.fullscreenElement) document.exitFullscreen();
        else document.documentElement.requestFullscreen().catch(() => {});
      } catch (err) {
        // Fullscreen unavailable.
      }
    }
  });
  window.addEventListener("pointerdown", ensureAudio);
  window.addEventListener("blur", () => pause("Paused while the window was in the background."));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pause("Paused while the game was hidden.");
  });
  window.addEventListener("resize", () => {
    resize();
    if (state.mode === "practice") drawIcons(practicePanel);
  });

  // ---------------------------------------------------------------- loop --
  window.Wizard = { state, bridge, log: eventLog, gesture: (id) => onGesture(id, "test"), spawnMonster };

  let last = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, Math.max(0, (now - last) / 1000));
    last = now;
    update(dt);
    draw();
    requestAnimationFrame(frame);
  }

  resize();
  showMenu();
  renderConnection();
  connectBridge();
  requestAnimationFrame(frame);
})();
