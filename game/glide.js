/* Ring Bay Glide: the move-only edition of Ring Bay.
 *
 * Everything is driven by where the pointer is, so the SensWear IMU pointer
 * alone is enough (no taps, clicks, wheel or drags):
 *
 *   glide over a pearl          -> collect it (+10 x combo)
 *   glide over a golden pearl   -> +50 x combo, but it vanishes quickly
 *   touch a jellyfish or urchin -> lose a life (arcade mode only)
 *   hover over a menu button    -> choose it after a short dwell
 *
 * Pearls are collected along the pointer's whole path between frames, so a
 * fast sweep still counts. Hazards only test the current position, which
 * keeps quick motions forgiving. A regular mouse works too.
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
  const hud = {
    score: document.getElementById("score"),
    combo: document.getElementById("combo"),
    time: document.getElementById("time"),
    timeStat: document.getElementById("time-stat"),
    lives: document.getElementById("lives"),
    livesStat: document.getElementById("lives-stat"),
    pearls: document.getElementById("pearls"),
    best: document.getElementById("best"),
    hint: document.getElementById("mode-hint"),
  };

  // ----------------------------------------------------------- constants --
  const ROUND_SECONDS = 60;
  const START_LIVES = 3;
  const DWELL_SECONDS = 1.0; // hovering this long chooses a button
  const ARM_DELAY_MS = 600; // new buttons ignore the pointer this long
  const COMBO_WINDOW = 2.0; // seconds between pearls that keep the combo
  const MAX_COMBO = 5;
  const INVULNERABLE_SECONDS = 1.6;
  const RESUME_GRACE_SECONDS = 1.0;
  const TRAIL_SECONDS = 0.35;
  const HUD_HEIGHT = 64;
  const BEST_KEY = "ringbay.glide.best";
  const COLORS = { accent: "#5ad1ff", gold: "#ffd166", danger: "#ff6b6b", text: "#e8f3ff" };

  // --------------------------------------------------------------- state --
  const state = {
    mode: "menu", // menu | arcade | practice | over
    paused: false,
    width: 0,
    height: 0,
    R: 40,
    time: 0, // wall-clock seconds, drives animation
    playTime: 0, // seconds played in the current round
    timeLeft: ROUND_SECONDS,
    score: 0,
    best: readBest(),
    lives: START_LIVES,
    combo: 1,
    lastCollect: -10,
    pearls: [],
    hazards: [],
    particles: [],
    texts: [],
    trail: [],
    bubbles: [],
    cursor: { x: 0, y: 0, px: 0, py: 0, inside: false },
    invulnerableUntil: 0,
    pearlTimer: 0,
    hazardTimer: 0,
    decorTimer: 0,
    stats: newStats(),
    shake: 0,
    flash: 0,
    muted: false,
    nextId: 1,
  };

  // Bounded trace of what happened, for checking how the ring behaves:
  // open the browser console and read Glide.log.
  const eventLog = [];
  function logEvent(kind, detail) {
    eventLog.push({ t: Math.round(state.time * 1000) / 1000, kind, detail });
    if (eventLog.length > 150) eventLog.shift();
  }

  function newStats() {
    return { pearls: 0, golden: 0, hits: 0, bestCombo: 1 };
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
      // Storage unavailable (private window); the best score lasts this visit.
    }
  }

  // ------------------------------------------------------------- helpers --
  const rand = (a, b) => a + Math.random() * (b - a);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const dist = (ax, ay, bx, by) => Math.hypot(ax - bx, ay - by);
  const playing = () => (state.mode === "arcade" || state.mode === "practice") && !state.paused;
  const avatarRadius = () => state.R * 0.42;

  /** Distance from point P to the segment AB. */
  function segDist(px, py, ax, ay, bx, by) {
    const dx = bx - ax;
    const dy = by - ay;
    const len2 = dx * dx + dy * dy;
    const t = len2 > 0 ? clamp(((px - ax) * dx + (py - ay) * dy) / len2, 0, 1) : 0;
    return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
  }

  function showToast(message, ms = 2200) {
    toastEl.textContent = message;
    toastEl.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toastEl.classList.remove("show"), ms);
  }

  // --------------------------------------------------------------- audio --
  // Browsers only start audio after a key press or click; moving the pointer
  // does not count, so sound stays off until a key is pressed once.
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

  function tone(freq, duration, type = "sine", gain = 0.16, slideTo = null, delay = 0) {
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

  function noise(duration, gain = 0.2) {
    if (!soundOn()) return;
    const length = Math.floor(audio.sampleRate * duration);
    const buffer = audio.createBuffer(1, length, audio.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < length; i++) data[i] = (Math.random() * 2 - 1) * (1 - i / length);
    const source = audio.createBufferSource();
    source.buffer = buffer;
    const filter = audio.createBiquadFilter();
    filter.type = "lowpass";
    filter.frequency.value = 600;
    const amp = audio.createGain();
    amp.gain.value = gain;
    source.connect(filter).connect(amp).connect(audio.destination);
    source.start();
  }

  const sfx = {
    pearl: (combo) => {
      const k = Math.pow(1.12, combo - 1);
      tone(520 * k, 0.12, "sine", 0.16, 880 * k);
    },
    golden: () => [784, 988, 1175, 1568].forEach((f, i) => tone(f, 0.16, "triangle", 0.13, null, i * 0.06)),
    goldenSpawn: () => tone(1320, 0.08, "triangle", 0.05),
    hit: () => {
      noise(0.3, 0.35);
      tone(140, 0.35, "sawtooth", 0.15, 60);
    },
    select: () => tone(660, 0.1, "triangle", 0.12, 990),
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
    state.R = clamp(Math.min(state.width, state.height) * 0.045, 24, 60);
    for (const p of state.pearls) {
      p.x = clamp(p.x, p.r, Math.max(p.r, state.width - p.r));
      p.y = clamp(p.y, HUD_HEIGHT + p.r, Math.max(HUD_HEIGHT + p.r, state.height - p.r));
    }
    makeBubbles();
  }

  function makeBubbles() {
    state.bubbles = [];
    const count = Math.round((state.width * state.height) / 60000);
    for (let i = 0; i < count; i++) {
      state.bubbles.push({
        x: rand(0, state.width),
        y: rand(0, state.height),
        r: rand(1.5, 4),
        v: rand(12, 40),
        phase: rand(0, Math.PI * 2),
      });
    }
  }

  // ------------------------------------------------------------ spawning --
  function spawnPearl(golden) {
    const R = state.R;
    const r = R * (golden ? 0.6 : 0.62);
    const c = state.cursor;
    const xMin = r + R * 0.6;
    const xMax = Math.max(xMin, state.width - r - R * 0.6);
    const yMin = HUD_HEIGHT + r;
    const yMax = Math.max(yMin, state.height - r - R * 0.8);
    let pos = null;
    for (let attempt = 0; attempt < 40 && !pos; attempt++) {
      const x = rand(xMin, xMax);
      const y = rand(yMin, yMax);
      if (c.inside && dist(x, y, c.x, c.y) < R * 3.5) continue;
      if (state.pearls.some((p) => dist(x, y, p.x, p.y) < p.r + r + R * 1.2)) continue;
      if (state.hazards.some((h) => !h.decorative && dist(x, y, h.x, h.y) < h.r + r + R)) continue;
      pos = { x, y };
    }
    if (!pos) pos = { x: rand(xMin, xMax), y: rand(yMin, yMax) };
    const practice = state.mode === "practice";
    const angle = rand(0, Math.PI * 2);
    const speed = golden ? R * 0.9 : 0;
    const pearl = {
      id: state.nextId++,
      golden,
      x: pos.x,
      y: pos.y,
      r,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed,
      age: 0,
      ttl: golden ? (practice ? 5 : 3.5) : practice ? 12 : 7.5,
      phase: rand(0, Math.PI * 2),
    };
    state.pearls.push(pearl);
    if (golden) sfx.goldenSpawn();
    logEvent("spawn", `${golden ? "golden" : "pearl"}#${pearl.id} at ${Math.round(pearl.x)},${Math.round(pearl.y)}`);
    return pearl;
  }

  function spawnJelly(decorative = false) {
    const R = state.R;
    const r = R * 0.85;
    const c = state.cursor;
    const dir = Math.random() < 0.5 ? 1 : -1;
    const difficulty = 1 + (Math.min(state.playTime, ROUND_SECONDS) / ROUND_SECONDS) * 0.6;
    const entryX = dir > 0 ? -r * 1.5 : state.width + r * 1.5;
    const yMin = HUD_HEIGHT + r * 1.2;
    const yMax = Math.max(yMin, state.height - r * 2);
    let baseY = rand(yMin, yMax);
    // Never enter right on top of a pointer resting at that edge.
    const nearEdge = c.inside && Math.abs(c.x - entryX) < R * 6;
    for (let attempt = 0; nearEdge && attempt < 20 && Math.abs(baseY - c.y) < R * 3; attempt++) {
      baseY = rand(yMin, yMax);
    }
    const jelly = {
      id: state.nextId++,
      kind: "jelly",
      x: entryX,
      y: baseY,
      baseY,
      r,
      vx: dir * R * rand(1.3, 2.1) * (decorative ? 0.45 : difficulty),
      age: 0,
      phase: rand(0, Math.PI * 2),
      decorative,
    };
    state.hazards.push(jelly);
    if (!decorative) logEvent("spawn", `jelly#${jelly.id} y=${Math.round(baseY)} vx=${Math.round(jelly.vx)}`);
    return jelly;
  }

  function spawnUrchin() {
    const R = state.R;
    const r = R * 0.8;
    const c = state.cursor;
    let pos = null;
    for (let attempt = 0; attempt < 40 && !pos; attempt++) {
      const x = rand(r + R, Math.max(r + R, state.width - r - R));
      const y = rand(HUD_HEIGHT + r + R * 0.5, Math.max(HUD_HEIGHT + r + R * 0.5, state.height - r - R));
      if (c.inside && dist(x, y, c.x, c.y) < R * 5) continue;
      if (state.pearls.some((p) => dist(x, y, p.x, p.y) < p.r + r + R)) continue;
      if (state.hazards.some((h) => !h.decorative && dist(x, y, h.x, h.y) < h.r + r + R * 2)) continue;
      pos = { x, y };
    }
    if (!pos) return null;
    const urchin = {
      id: state.nextId++,
      kind: "urchin",
      x: pos.x,
      y: pos.y,
      r,
      age: 0,
      warn: 1.3, // harmless while the spikes grow
      life: rand(5, 7.5),
      fade: 0.6,
      phase: rand(0, Math.PI * 2),
      decorative: false,
    };
    state.hazards.push(urchin);
    logEvent("spawn", `urchin#${urchin.id} at ${Math.round(pos.x)},${Math.round(pos.y)}`);
    return urchin;
  }

  function urchinPhase(h) {
    if (h.age < h.warn) return "warn";
    if (h.age < h.warn + h.life) return "active";
    if (h.age < h.warn + h.life + h.fade) return "fade";
    return "gone";
  }

  function harmful(h) {
    if (h.decorative) return false;
    return h.kind === "jelly" || urchinPhase(h) === "active";
  }

  function hitCircle(h) {
    // The jellyfish bell sits above its anchor point, its tentacles below.
    if (h.kind === "jelly") return { x: h.x, y: h.y - h.r * 0.1, r: h.r * 0.7 };
    return { x: h.x, y: h.y, r: h.r * 0.7 };
  }

  // ------------------------------------------------------------- effects --
  function burst(x, y, color, count = 12, speed = 1) {
    for (let i = 0; i < count; i++) {
      const a = rand(0, Math.PI * 2);
      const v = rand(60, 240) * speed;
      state.particles.push({ x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v - 40, life: rand(0.4, 0.9), age: 0, r: rand(2, 5), color });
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
      p.vy += 300 * dt;
    }
    state.particles = state.particles.filter((p) => p.age < p.life);
    for (const t of state.texts) {
      t.age += dt;
      t.y -= 40 * dt;
    }
    state.texts = state.texts.filter((t) => t.age < t.life);
    for (const b of state.bubbles) {
      b.y -= b.v * dt;
      b.x += Math.sin(state.time + b.phase) * 6 * dt;
      if (b.y < -10) {
        b.y = state.height + 10;
        b.x = rand(0, state.width);
      }
    }
  }

  // ------------------------------------------------------------ gameplay --
  function collect(p) {
    p.dead = true;
    const now = state.playTime;
    state.combo = now - state.lastCollect <= COMBO_WINDOW ? Math.min(MAX_COMBO, state.combo + 1) : 1;
    state.lastCollect = now;
    const points = (p.golden ? 50 : 10) * state.combo;
    state.score += points;
    if (p.golden) state.stats.golden += 1;
    else state.stats.pearls += 1;
    state.stats.bestCombo = Math.max(state.stats.bestCombo, state.combo);
    state.pearlTimer = Math.max(state.pearlTimer, 0.2);
    floatText(p.x, p.y - p.r, `+${points}${state.combo > 1 ? "  x" + state.combo : ""}`, p.golden ? COLORS.gold : "#ffffff");
    burst(p.x, p.y, p.golden ? COLORS.gold : "#d8ecff", p.golden ? 22 : 12);
    if (p.golden) sfx.golden();
    else sfx.pearl(state.combo);
    logEvent("collect", `${p.golden ? "golden" : "pearl"}#${p.id} +${points} combo x${state.combo}`);
  }

  function hit(h) {
    const c = state.cursor;
    state.invulnerableUntil = state.playTime + INVULNERABLE_SECONDS;
    state.lives -= 1;
    state.stats.hits += 1;
    state.combo = 1;
    state.lastCollect = -10;
    state.shake = 0.4;
    state.flash = 0.6;
    sfx.hit();
    floatText(c.x, c.y - state.R, h.kind === "jelly" ? "Stung!" : "Ouch!", COLORS.danger);
    burst(c.x, c.y, COLORS.danger, 18, 1.3);
    logEvent("hit", `${h.kind}#${h.id} lives=${state.lives}`);
    if (state.lives <= 0) endRound("Out of lives!");
  }

  function updatePearls(dt) {
    for (const p of state.pearls) {
      p.age += dt;
      if (p.golden) {
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        if (p.x < p.r + 10 || p.x > state.width - p.r - 10) p.vx = -p.vx;
        if (p.y < HUD_HEIGHT + p.r || p.y > state.height - p.r - 10) p.vy = -p.vy;
        p.x = clamp(p.x, p.r + 10, Math.max(p.r + 10, state.width - p.r - 10));
        p.y = clamp(p.y, HUD_HEIGHT + p.r, Math.max(HUD_HEIGHT + p.r, state.height - p.r - 10));
      }
      if (p.age >= p.ttl) {
        p.dead = true;
        burst(p.x, p.y, "rgba(200, 230, 255, 0.5)", 6, 0.5);
        logEvent("expire", `${p.golden ? "golden" : "pearl"}#${p.id}`);
      }
    }
    state.pearls = state.pearls.filter((p) => !p.dead);
  }

  function updateHazards(dt) {
    for (const h of state.hazards) {
      h.age += dt;
      if (h.kind === "jelly") {
        h.x += h.vx * dt;
        h.y = h.baseY + Math.sin(h.age * 1.7 + h.phase) * state.R * 0.55;
      }
    }
    state.hazards = state.hazards.filter((h) => {
      if (h.kind === "jelly") return h.vx > 0 ? h.x < state.width + h.r * 2 : h.x > -h.r * 2;
      return urchinPhase(h) !== "gone";
    });
  }

  function spawnThings(dt) {
    const wantedPearls = state.mode === "practice" || state.playTime < 20 ? 3 : 4;
    state.pearlTimer -= dt;
    if (state.pearlTimer <= 0 && state.pearls.length < wantedPearls) {
      const golden = state.playTime > 4 && !state.pearls.some((p) => p.golden) && Math.random() < 0.2;
      spawnPearl(golden);
      state.pearlTimer = rand(0.25, 0.7);
    }
    if (state.mode !== "arcade") return;
    const t = state.playTime;
    const wantedHazards = t < 4 ? 0 : Math.min(4, 1 + Math.floor((t - 4) / 14));
    state.hazardTimer -= dt;
    if (state.hazardTimer <= 0 && state.hazards.length < wantedHazards) {
      const spawned = Math.random() < 0.5 ? spawnJelly(false) : spawnUrchin();
      state.hazardTimer = spawned ? rand(1.2, 2.4) : 0.3;
    }
  }

  function collideCursor() {
    const c = state.cursor;
    const ar = avatarRadius();
    for (const p of state.pearls) {
      if (p.dead || p.age < 0.15) continue;
      if (segDist(p.x, p.y, c.px, c.py, c.x, c.y) <= p.r + ar * 0.6) collect(p);
    }
    state.pearls = state.pearls.filter((p) => !p.dead);
    if (state.mode !== "arcade" || state.playTime < state.invulnerableUntil) return;
    for (const h of state.hazards) {
      if (!harmful(h)) continue;
      const hc = hitCircle(h);
      if (dist(c.x, c.y, hc.x, hc.y) < hc.r + ar * 0.35) {
        hit(h);
        return;
      }
    }
  }

  function syncCursor() {
    state.cursor.px = state.cursor.x;
    state.cursor.py = state.cursor.y;
  }

  function updateTrail() {
    const c = state.cursor;
    state.trail.push({ x: c.x, y: c.y, t: state.time });
    while (state.trail.length && state.time - state.trail[0].t > TRAIL_SECONDS) state.trail.shift();
  }

  /** Menu and game-over screens: a lone jellyfish drifts by in the background. */
  function updateDecor(dt) {
    updateHazards(dt);
    for (const p of state.pearls) p.age += dt;
    state.pearls = state.pearls.filter((p) => p.age < p.ttl);
    if (!state.hazards.some((h) => h.decorative)) {
      state.decorTimer -= dt;
      if (state.decorTimer <= 0) {
        spawnJelly(true);
        state.decorTimer = rand(2, 5);
      }
    }
  }

  function update(dt) {
    state.time += dt;
    state.shake = Math.max(0, state.shake - dt);
    state.flash = Math.max(0, state.flash - dt * 1.5);
    flashEl.style.opacity = (state.flash * 0.45).toFixed(3);
    updateEffects(dt);

    if (state.mode === "menu" || state.mode === "over") {
      updateDecor(dt);
      syncCursor();
      return;
    }
    if (state.paused) {
      syncCursor();
      return;
    }
    if (!state.cursor.inside) {
      pause("The pointer left the game area. Bring it back and hover over Resume.");
      return;
    }

    state.playTime += dt;
    if (state.mode === "arcade") {
      state.timeLeft -= dt;
      if (state.timeLeft <= 0) {
        state.timeLeft = 0;
        endRound("Time's up!");
        return;
      }
    }
    if (state.combo > 1 && state.playTime - state.lastCollect > COMBO_WINDOW) state.combo = 1;
    updateTrail();
    updatePearls(dt);
    updateHazards(dt);
    spawnThings(dt);
    collideCursor();
    syncCursor();
    updateHud();
  }

  // ------------------------------------------------------------- screens --
  const HOW_TO = `<p class="note">Move onto a button and hold still for a moment to choose it, no click needed.
    <kbd>F</kbd> fullscreen &middot; <kbd>Esc</kbd> pause &middot; <kbd>M</kbd> mute &middot; press any key once to turn on sound.</p>`;

  function choiceButtons() {
    return `<div class="buttons">
        <button class="dwell" data-action="arcade"><span>Play (60 s)</span></button>
        <button class="dwell secondary" data-action="practice"><span>Practice</span></button>
      </div>`;
  }

  function showCard(html) {
    card.innerHTML = html;
    overlay.classList.remove("hidden");
    resetDwell();
    dwell.armedAt = performance.now() + ARM_DELAY_MS;
    dwell.needsExit = true;
    drawIcons();
  }

  function hideCard() {
    overlay.classList.add("hidden");
    resetDwell();
  }

  function showMenu() {
    state.mode = "menu";
    state.paused = false;
    state.pearls = [];
    state.hazards = state.hazards.filter((h) => h.decorative);
    showCard(`
      <h1><span class="ring"></span>Ring Bay <span class="glide">Glide</span></h1>
      <p class="big">No taps needed: steer the ring with your hand.</p>
      <div class="legend">
        <div><canvas class="icon" data-icon="pearl"></canvas><span>Pearl<b>glide over it: +10</b></span></div>
        <div><canvas class="icon" data-icon="golden"></canvas><span>Golden pearl<b>+50, catch it fast</b></span></div>
        <div><canvas class="icon" data-icon="jelly"></canvas><span>Jellyfish<b>avoid</b></span></div>
        <div><canvas class="icon" data-icon="urchin"></canvas><span>Urchin<b>avoid once its spikes are out</b></span></div>
      </div>
      ${choiceButtons()}
      ${HOW_TO}
      <p class="note">Collect pearls in quick succession for a combo of up to x5.${state.best ? " Best score: " + state.best + "." : ""}
      Have touch gestures? Try the full <a href="index.html">Ring Bay</a>.</p>`);
    updateHud();
  }

  function startRound(mode) {
    state.mode = mode;
    state.paused = false;
    state.playTime = 0;
    state.timeLeft = ROUND_SECONDS;
    state.score = 0;
    state.lives = START_LIVES;
    state.combo = 1;
    state.lastCollect = -10;
    state.pearls = [];
    state.hazards = [];
    state.particles = [];
    state.texts = [];
    state.trail = [];
    state.stats = newStats();
    state.pearlTimer = 0.6;
    state.hazardTimer = 1.0;
    state.invulnerableUntil = 1.0;
    hideCard();
    syncCursor();
    spawnPearl(false);
    spawnPearl(false);
    showToast(
      mode === "arcade"
        ? "Glide over pearls for 60 seconds. Dodge jellyfish and urchins!"
        : "Practice: no hazards, no timer. Press Esc to finish.",
      3000,
    );
    logEvent("start", mode);
    updateHud();
  }

  function endRound(title) {
    const mode = state.mode;
    if (mode !== "arcade" && mode !== "practice") return;
    state.mode = "over";
    state.paused = false;
    let newBest = false;
    if (mode === "arcade" && state.score > state.best) {
      state.best = state.score;
      writeBest(state.best);
      newBest = true;
    }
    sfx.over();
    toastEl.classList.remove("show");
    const s = state.stats;
    const collected = s.pearls + s.golden;
    const perMinute = state.playTime >= 5 ? Math.round((collected * 60) / state.playTime) : "--";
    logEvent("end", `${mode} score=${state.score} pearls=${collected}`);
    showCard(`
      <h2>${title}</h2>
      <div class="score">${state.score}</div>
      <p>${newBest ? "New best score!" : mode === "arcade" ? "Best: " + state.best : "Practice round"}</p>
      <div class="stats">
        <span>pearls <b>${s.pearls}</b></span>
        <span>golden <b>${s.golden}</b></span>
        <span>best combo <b>x${s.bestCombo}</b></span>
        ${mode === "arcade" ? `<span>hits <b>${s.hits}</b></span>` : ""}
        <span>pearls per minute <b>${perMinute}</b></span>
      </div>
      ${choiceButtons()}
      ${HOW_TO}`);
    updateHud();
  }

  function pause(reason) {
    if (!playing()) return;
    state.paused = true;
    toastEl.classList.remove("show");
    logEvent("pause", reason);
    const left = state.mode === "arcade" ? ` &middot; ${Math.ceil(state.timeLeft)} s left` : "";
    showCard(`
      <h2>Paused</h2>
      <p class="big">${reason}</p>
      <p>Score ${state.score}${left}</p>
      <div class="buttons">
        <button class="dwell" data-action="resume"><span>Resume</span></button>
        <button class="dwell secondary" data-action="end"><span>${state.mode === "practice" ? "Finish practice" : "End round"}</span></button>
      </div>
      ${HOW_TO}`);
  }

  function resume() {
    if (!state.paused) return;
    state.paused = false;
    hideCard();
    syncCursor();
    state.trail = [];
    // A short grace period: the pointer may rest on a hazard hidden by the card.
    state.invulnerableUntil = Math.max(state.invulnerableUntil, state.playTime + RESUME_GRACE_SECONDS);
    logEvent("resume", "");
  }

  const ACTIONS = {
    arcade: () => startRound("arcade"),
    practice: () => startRound("practice"),
    resume: () => resume(),
    end: () => endRound(state.mode === "practice" ? "Practice finished" : "Round ended"),
    menu: () => showMenu(),
  };

  card.addEventListener("click", (e) => {
    const button = e.target.closest("button[data-action]");
    if (!button) return;
    ensureAudio();
    const action = ACTIONS[button.dataset.action];
    if (action) action();
  });

  // --------------------------------------------------------------- dwell --
  // needsExit: a card that appears under a resting pointer must not choose
  // the button below it on its own. The pointer has to be seen off every
  // button first and then move onto one.
  const dwell = { button: null, progress: 0, armedAt: 0, needsExit: false };

  function resetDwell() {
    if (dwell.button) {
      dwell.button.style.setProperty("--p", "0");
      dwell.button.classList.remove("hovering");
    }
    dwell.button = null;
    dwell.progress = 0;
  }

  function updateDwell(dt) {
    const c = state.cursor;
    if (overlay.classList.contains("hidden") || !c.inside) {
      resetDwell();
      return;
    }
    // Hit-test every frame: a button that appears under a resting pointer
    // receives no hover event until the pointer moves.
    const el = document.elementFromPoint(c.x, c.y);
    const button = el ? el.closest("button[data-action]") : null;
    if (dwell.needsExit) {
      if (!button) dwell.needsExit = false;
      resetDwell();
      return;
    }
    if (performance.now() < dwell.armedAt) {
      resetDwell();
      return;
    }
    if (button !== dwell.button) {
      resetDwell();
      dwell.button = button;
      if (button) button.classList.add("hovering");
    }
    if (!button) return;
    dwell.progress = Math.min(1, dwell.progress + dt / DWELL_SECONDS);
    button.style.setProperty("--p", dwell.progress.toFixed(3));
    if (dwell.progress >= 1) {
      resetDwell();
      logEvent("dwell", button.dataset.action);
      sfx.select();
      button.click();
    }
  }

  // ----------------------------------------------------------------- HUD --
  function setText(el, value) {
    const text = String(value);
    if (el.textContent !== text) el.textContent = text;
  }

  function updateHud() {
    const practice = state.mode === "practice";
    const arcade = state.mode === "arcade";
    setText(hud.score, state.score);
    setText(hud.combo, "x" + state.combo);
    setText(hud.time, Math.max(0, Math.ceil(state.timeLeft)));
    setText(hud.pearls, state.stats.pearls + state.stats.golden);
    setText(hud.best, state.best);
    if (hud.lives.dataset.lives !== String(state.lives)) {
      hud.lives.dataset.lives = String(state.lives);
      const lost = Math.max(0, START_LIVES - Math.max(0, state.lives));
      hud.lives.innerHTML = "❤".repeat(Math.max(0, state.lives)) + (lost ? `<span class="lost">${"❤".repeat(lost)}</span>` : "");
    }
    hud.timeStat.style.display = arcade ? "" : "none";
    hud.livesStat.style.display = arcade ? "" : "none";
    setText(
      hud.hint,
      practice ? "Practice: no hazards, no timer. Esc to finish" : arcade ? "Glide over pearls, dodge jellyfish and urchins" : "",
    );
  }

  // ------------------------------------------------------------- drawing --
  function drawBackground(g) {
    const w = state.width;
    const h = state.height;
    const grad = g.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "#0b1d3a");
    grad.addColorStop(1, "#06101f");
    g.fillStyle = grad;
    g.fillRect(0, 0, w, h);
    g.save();
    g.globalAlpha = 0.035;
    g.fillStyle = "#9bd8ff";
    for (let i = 0; i < 5; i++) {
      const x = ((state.time * 12 + i * 230) % (w + 300)) - 150;
      g.beginPath();
      g.moveTo(x, 0);
      g.lineTo(x + 40, 0);
      g.lineTo(x + 170, h);
      g.lineTo(x + 90, h);
      g.closePath();
      g.fill();
    }
    g.restore();
    g.save();
    g.strokeStyle = "rgba(180, 225, 255, 0.16)";
    g.lineWidth = 1;
    for (const b of state.bubbles) {
      g.beginPath();
      g.arc(b.x, b.y, b.r, 0, Math.PI * 2);
      g.stroke();
    }
    g.restore();
    g.save();
    g.globalAlpha = 0.35;
    g.fillStyle = "#13305a";
    g.beginPath();
    g.moveTo(0, h);
    for (let x = 0; x <= w + 40; x += 40) g.lineTo(x, h - 30 - Math.sin(x / 90 + state.time * 0.4) * 10);
    g.lineTo(w, h);
    g.closePath();
    g.fill();
    g.restore();
  }

  function drawSparkle(g, x, y, s) {
    g.beginPath();
    g.moveTo(x, y - s);
    g.lineTo(x + s * 0.22, y - s * 0.22);
    g.lineTo(x + s, y);
    g.lineTo(x + s * 0.22, y + s * 0.22);
    g.lineTo(x, y + s);
    g.lineTo(x - s * 0.22, y + s * 0.22);
    g.lineTo(x - s, y);
    g.lineTo(x - s * 0.22, y - s * 0.22);
    g.closePath();
    g.fill();
  }

  function drawPearl(g, x, y, r, golden, t, alpha) {
    if (r <= 0.5) return;
    g.save();
    g.globalAlpha = alpha;
    g.shadowColor = golden ? "rgba(255, 209, 102, 0.9)" : "rgba(200, 235, 255, 0.7)";
    g.shadowBlur = r * 0.8;
    const grad = g.createRadialGradient(x - r * 0.35, y - r * 0.4, r * 0.1, x, y, r);
    if (golden) {
      grad.addColorStop(0, "#fff8dc");
      grad.addColorStop(0.45, "#ffd166");
      grad.addColorStop(1, "#c98a16");
    } else {
      grad.addColorStop(0, "#ffffff");
      grad.addColorStop(0.5, "#e6eefc");
      grad.addColorStop(1, "#9fb6d8");
    }
    g.fillStyle = grad;
    g.beginPath();
    g.arc(x, y, r, 0, Math.PI * 2);
    g.fill();
    g.shadowBlur = 0;
    g.globalAlpha = alpha * 0.35;
    g.fillStyle = golden ? "#fff3b0" : "#ffc6e8";
    g.beginPath();
    g.ellipse(x + r * 0.2, y + r * 0.25, r * 0.55, r * 0.35, -0.5, 0, Math.PI * 2);
    g.fill();
    g.globalAlpha = alpha * 0.9;
    g.fillStyle = "#ffffff";
    g.beginPath();
    g.ellipse(x - r * 0.35, y - r * 0.38, r * 0.22, r * 0.13, -0.6, 0, Math.PI * 2);
    g.fill();
    if (golden) {
      g.fillStyle = "#fffbe6";
      drawSparkle(g, x + r * 0.62, y - r * 0.62, r * (0.32 + 0.12 * Math.sin(t * 8)));
    }
    g.restore();
  }

  function drawJelly(g, x, y, r, t, alpha) {
    g.save();
    g.translate(x, y);
    g.globalAlpha = alpha;
    g.strokeStyle = "rgba(255, 140, 200, 0.75)";
    g.lineWidth = Math.max(1.5, r * 0.08);
    g.lineCap = "round";
    for (let i = 0; i < 5; i++) {
      const tx = (i - 2) * r * 0.3;
      g.beginPath();
      g.moveTo(tx, r * 0.15);
      for (let k = 1; k <= 6; k++) {
        g.lineTo(tx + Math.sin(t * 4 + i + k * 0.8) * r * 0.12, r * 0.15 + k * r * 0.18);
      }
      g.stroke();
    }
    const grad = g.createRadialGradient(0, -r * 0.3, r * 0.1, 0, 0, r);
    grad.addColorStop(0, "rgba(255, 215, 242, 0.95)");
    grad.addColorStop(1, "rgba(220, 90, 190, 0.88)");
    g.fillStyle = grad;
    g.shadowColor = "rgba(255, 120, 210, 0.8)";
    g.shadowBlur = r * 0.6;
    g.beginPath();
    g.moveTo(-r, r * 0.15);
    g.bezierCurveTo(-r, -r * 0.95, r, -r * 0.95, r, r * 0.15);
    for (let i = 0; i < 4; i++) {
      const x0 = r - i * r * 0.5;
      g.quadraticCurveTo(x0 - r * 0.25, r * 0.38, x0 - r * 0.5, r * 0.15);
    }
    g.closePath();
    g.fill();
    g.shadowBlur = 0;
    g.fillStyle = "#3a0d34";
    for (const sx of [-1, 1]) {
      g.beginPath();
      g.arc(sx * r * 0.28, -r * 0.18, r * 0.08, 0, Math.PI * 2);
      g.fill();
    }
    g.restore();
  }

  function drawUrchin(g, x, y, r, t, spikeScale, alpha) {
    g.save();
    g.translate(x, y);
    g.globalAlpha = alpha;
    const inner = r * 0.48;
    const len = r * 0.52 * spikeScale * (1 + 0.06 * Math.sin(t * 6));
    g.strokeStyle = "#ff9a6b";
    g.lineWidth = Math.max(1.5, r * 0.085);
    g.lineCap = "round";
    const spikes = 18;
    for (let i = 0; i < spikes; i++) {
      const a = (i / spikes) * Math.PI * 2 + t * 0.25;
      const l = len * (i % 2 ? 0.8 : 1);
      g.beginPath();
      g.moveTo(Math.cos(a) * inner * 0.8, Math.sin(a) * inner * 0.8);
      g.lineTo(Math.cos(a) * (inner + l), Math.sin(a) * (inner + l));
      g.stroke();
    }
    const body = g.createRadialGradient(-inner * 0.3, -inner * 0.3, inner * 0.1, 0, 0, inner);
    body.addColorStop(0, "#9b5de5");
    body.addColorStop(1, "#3c1361");
    g.fillStyle = body;
    g.beginPath();
    g.arc(0, 0, inner, 0, Math.PI * 2);
    g.fill();
    for (const sx of [-1, 1]) {
      g.fillStyle = "#ffe8f0";
      g.beginPath();
      g.arc(sx * inner * 0.35, -inner * 0.05, inner * 0.16, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "#1b0630";
      g.beginPath();
      g.arc(sx * inner * 0.33, -inner * 0.02, inner * 0.08, 0, Math.PI * 2);
      g.fill();
      g.strokeStyle = "#1b0630";
      g.lineWidth = Math.max(1, inner * 0.08);
      g.beginPath();
      g.moveTo(sx * inner * 0.58, -inner * 0.36);
      g.lineTo(sx * inner * 0.14, -inner * 0.22);
      g.stroke();
    }
    g.restore();
  }

  function drawPearlEntity(p) {
    const pop = Math.min(1, p.age / 0.25);
    const scale = 1 - Math.pow(1 - pop, 3);
    const remaining = p.ttl - p.age;
    const alpha = remaining < 1.5 && Math.sin(remaining * 20) < 0 ? 0.35 : 1;
    const bob = Math.sin(state.time * 2 + p.phase) * 3;
    drawPearl(ctx, p.x, p.y + bob, p.r * scale, p.golden, state.time + p.phase, alpha);
    if (p.golden) {
      const frac = clamp(remaining / p.ttl, 0, 1);
      ctx.save();
      ctx.strokeStyle = COLORS.gold;
      ctx.globalAlpha = 0.8;
      ctx.lineWidth = 3;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.arc(p.x, p.y + bob, p.r + 8, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * frac);
      ctx.stroke();
      ctx.restore();
    }
  }

  function drawUrchinEntity(h) {
    const phase = urchinPhase(h);
    let alpha = 1;
    let spikes = 1;
    if (phase === "warn") {
      alpha = 0.45 + 0.2 * Math.sin(h.age * 10);
      spikes = 0.15 + 0.35 * (h.age / h.warn);
    } else if (phase === "fade") {
      alpha = clamp(1 - (h.age - h.warn - h.life) / h.fade, 0, 1);
    }
    drawUrchin(ctx, h.x, h.y, h.r, state.time + h.phase, spikes, alpha);
    if (phase === "warn") {
      ctx.save();
      ctx.strokeStyle = COLORS.danger;
      ctx.globalAlpha = 0.6;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 6]);
      ctx.beginPath();
      ctx.arc(h.x, h.y, h.r * 1.1, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }
  }

  function drawAvatar() {
    const c = state.cursor;
    if (!c.inside) return;
    const ar = avatarRadius();
    ctx.save();
    for (const p of state.trail) {
      const k = 1 - (state.time - p.t) / TRAIL_SECONDS;
      if (k <= 0) continue;
      ctx.globalAlpha = k * 0.3;
      ctx.fillStyle = COLORS.accent;
      ctx.beginPath();
      ctx.arc(p.x, p.y, ar * 0.45 * k + 1, 0, Math.PI * 2);
      ctx.fill();
    }
    const invulnerable = state.mode === "arcade" && state.playTime < state.invulnerableUntil;
    ctx.globalAlpha = invulnerable && Math.floor(state.time * 12) % 2 === 0 ? 0.3 : 1;
    ctx.strokeStyle = COLORS.accent;
    ctx.shadowColor = COLORS.accent;
    ctx.shadowBlur = 16;
    ctx.lineWidth = Math.max(3, ar * 0.24);
    ctx.beginPath();
    ctx.arc(c.x, c.y, ar, 0, Math.PI * 2);
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.fillStyle = "#ffffff";
    ctx.beginPath();
    ctx.arc(c.x, c.y, 3, 0, Math.PI * 2);
    ctx.fill();
    if (state.combo > 1) {
      const left = clamp(1 - (state.playTime - state.lastCollect) / COMBO_WINDOW, 0, 1);
      ctx.globalAlpha = 0.9;
      ctx.strokeStyle = COLORS.gold;
      ctx.lineWidth = 3;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.arc(c.x, c.y, ar + 8, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * left);
      ctx.stroke();
      ctx.fillStyle = COLORS.gold;
      ctx.font = "bold 15px Segoe UI, sans-serif";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText("x" + state.combo, c.x + ar + 12, c.y - ar - 4);
    }
    ctx.restore();
  }

  function drawIcons() {
    const dpr = window.devicePixelRatio || 1;
    for (const el of card.querySelectorAll("canvas.icon")) {
      const size = 48;
      el.width = size * dpr;
      el.height = size * dpr;
      const g = el.getContext("2d");
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      const kind = el.dataset.icon;
      if (kind === "pearl") drawPearl(g, 24, 24, 15, false, 0, 1);
      else if (kind === "golden") drawPearl(g, 24, 24, 15, true, 0.3, 1);
      else if (kind === "jelly") drawJelly(g, 24, 19, 16, 0.5, 1);
      else if (kind === "urchin") drawUrchin(g, 24, 24, 21, 0.5, 1, 1);
    }
  }

  function draw() {
    ctx.save();
    if (state.shake > 0) {
      const s = state.shake * 10;
      ctx.translate(rand(-s, s), rand(-s, s));
    }
    drawBackground(ctx);
    for (const h of state.hazards) if (h.kind === "urchin") drawUrchinEntity(h);
    for (const p of state.pearls) drawPearlEntity(p);
    for (const h of state.hazards) {
      if (h.kind === "jelly") drawJelly(ctx, h.x, h.y, h.r, state.time + h.phase, h.decorative ? 0.4 : 1);
    }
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
      ctx.font = "bold 24px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText(t.text, t.x, t.y);
    }
    ctx.globalAlpha = 1;
    if (state.mode === "arcade" || state.mode === "practice") drawAvatar();
    ctx.restore();
  }

  // --------------------------------------------------------------- input --
  window.addEventListener("mousemove", (e) => {
    const c = state.cursor;
    if (!c.inside) {
      // Re-entering: do not sweep a collection path from the exit point.
      c.px = e.clientX;
      c.py = e.clientY;
    }
    c.x = e.clientX;
    c.y = e.clientY;
    c.inside = true;
  });
  document.addEventListener("mouseout", (e) => {
    if (!e.relatedTarget) state.cursor.inside = false;
  });
  window.addEventListener("blur", () => pause("Paused while the window was in the background."));
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) pause("Paused while the game was hidden.");
  });
  window.addEventListener("pointerdown", ensureAudio);
  window.addEventListener("contextmenu", (e) => e.preventDefault());
  window.addEventListener("wheel", (e) => e.preventDefault(), { passive: false });
  window.addEventListener("resize", resize);

  function toggleFullscreen() {
    try {
      if (document.fullscreenElement) document.exitFullscreen();
      else document.documentElement.requestFullscreen().catch(() => showToast("Fullscreen is not available here", 1500));
    } catch (e) {
      showToast("Fullscreen is not available here", 1500);
    }
  }

  document.addEventListener("keydown", (e) => {
    const key = e.key;
    if (key !== "Escape") ensureAudio();
    if (key === "Escape") {
      if (playing()) pause("Paused.");
      else if (state.paused) resume();
    } else if (key === "m" || key === "M") {
      state.muted = !state.muted;
      if (!state.muted) ensureAudio();
      showToast(state.muted ? "Sound off" : "Sound on", 900);
    } else if (key === "f" || key === "F") {
      toggleFullscreen();
    } else if ((key === "Enter" || key === " ") && !overlay.classList.contains("hidden")) {
      e.preventDefault();
      const button = card.querySelector("button[data-action]");
      if (button) button.click();
    }
  });

  // ---------------------------------------------------------------- loop --
  window.Glide = { state, log: eventLog, spawnPearl, spawnJelly, spawnUrchin };

  let last = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, Math.max(0, (now - last) / 1000));
    last = now;
    update(dt);
    updateDwell(dt);
    draw();
    requestAnimationFrame(frame);
  }

  resize();
  showMenu();
  requestAnimationFrame(frame);
})();
