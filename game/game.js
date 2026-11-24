/* Ring Bay: a small arcade game that exercises every SensWear mouse gesture.
 *
 * The game only listens to ordinary mouse events, so it works with the ring
 * (through the senswear-mouse application) as well as with a normal mouse:
 *
 *   click        -> pop a bubble
 *   dblclick     -> pop a golden twin bubble
 *   wheel up     -> inflate a balloon (three notches)
 *   wheel down   -> sink an anchor (three notches)
 *   mousedown/move/up -> drag a gem into the chest
 *   contextmenu  -> defuse a bomb
 */
(() => {
  "use strict";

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
    best: document.getElementById("best"),
    lastInput: document.getElementById("last-input"),
  };

  const ARCADE_SECONDS = 60;
  const START_LIVES = 3;
  const SCROLL_STEPS = 3;
  const BEST_KEY = "ringbay.best";

  // --------------------------------------------------------------- types --
  const TYPES = {
    bubble: { icon: "", points: 10, hint: "Tap to pop the bubble", ttl: 9 },
    twin: { icon: "", points: 25, hint: "Double tap the golden bubble", ttl: 9 },
    balloon: { icon: "\u{1F388}", points: 30, hint: "Point at the balloon and swipe right (scroll up) three times", ttl: 11 },
    anchor: { icon: "⚓", points: 30, hint: "Point at the anchor and swipe left (scroll down) three times", ttl: 11 },
    gem: { icon: "\u{1F48E}", points: 60, hint: "Tap and hold the gem, move it into the chest, then lift your finger", ttl: 16 },
    bomb: { icon: "\u{1F4A3}", points: 45, hint: "Double tap and hold (right click) to defuse the bomb. A tap sets it off!", ttl: 7 },
  };
  const SPAWN_WEIGHTS = [
    ["bubble", 30], ["twin", 16], ["balloon", 13], ["anchor", 13], ["gem", 12], ["bomb", 16],
  ];
  const TUTORIAL_STEPS = ["bubble", "twin", "balloon", "anchor", "gem", "bomb"];

  // --------------------------------------------------------------- state --
  const state = {
    mode: "menu", // menu | tutorial | arcade | over
    paused: false,
    width: 0,
    height: 0,
    R: 40,
    time: 0,
    timeLeft: ARCADE_SECONDS,
    score: 0,
    best: Number(localStorage.getItem(BEST_KEY) || 0),
    lives: START_LIVES,
    combo: 1,
    lastSuccess: -10,
    spawnTimer: 0,
    nextId: 1,
    targets: [],
    particles: [],
    texts: [],
    ripples: [],
    cursor: { x: -100, y: -100, inside: false, pressed: false, right: 0, pulse: 0 },
    drag: null,
    tutorialStep: 0,
    stats: null,
    shake: 0,
    flash: 0,
    muted: false,
    pressPos: null,
    suppressClickUntil: 0,
    lastWheel: 0,
    maxDt: 0,
  };
  // Bounded trace of inputs and game events; handy when checking what the
  // ring actually sent (open the console and read RingBay.log).
  const eventLog = [];
  function logEvent(kind, detail) {
    eventLog.push({ t: Math.round(state.time * 1000) / 1000, kind, detail });
    if (eventLog.length > 100) eventLog.shift();
  }
  window.RingBay = { state, TYPES, log: eventLog, spawn: (...args) => spawn(...args) };

  // --------------------------------------------------------------- audio --
  let audio = null;
  function ensureAudio() {
    if (audio || state.muted) return;
    try {
      audio = new (window.AudioContext || window.webkitAudioContext)();
    } catch (e) {
      audio = null;
    }
  }
  function tone(freq, duration, type = "sine", gain = 0.18, slideTo = null, delay = 0) {
    if (!audio || state.muted) return;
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
  function noise(duration, gain = 0.25) {
    if (!audio || state.muted) return;
    const length = Math.floor(audio.sampleRate * duration);
    const buffer = audio.createBuffer(1, length, audio.sampleRate);
    const data = buffer.getChannelData(0);
    for (let i = 0; i < length; i++) data[i] = (Math.random() * 2 - 1) * (1 - i / length);
    const source = audio.createBufferSource();
    source.buffer = buffer;
    const filter = audio.createBiquadFilter();
    filter.type = "lowpass";
    filter.frequency.value = 500;
    const amp = audio.createGain();
    amp.gain.value = gain;
    source.connect(filter).connect(amp).connect(audio.destination);
    source.start();
  }
  const sfx = {
    pop: () => tone(620, 0.12, "sine", 0.2, 220),
    twin: () => { tone(660, 0.1, "triangle", 0.18); tone(990, 0.16, "triangle", 0.18, null, 0.08); },
    tick: () => tone(440, 0.05, "square", 0.08),
    balloon: () => { tone(300, 0.08, "sine", 0.2, 900); noise(0.12, 0.15); },
    splash: () => { tone(220, 0.25, "sine", 0.2, 110); noise(0.2, 0.12); },
    gem: () => { [523, 659, 784, 1046].forEach((f, i) => tone(f, 0.18, "triangle", 0.16, null, i * 0.07)); },
    defuse: () => { tone(200, 0.3, "sawtooth", 0.12, 80); tone(880, 0.2, "sine", 0.14, null, 0.25); },
    boom: () => { noise(0.5, 0.5); tone(90, 0.5, "sawtooth", 0.25, 40); },
    nope: () => tone(160, 0.15, "square", 0.08, 120),
    grab: () => tone(500, 0.08, "sine", 0.12, 700),
    over: () => { [392, 330, 262].forEach((f, i) => tone(f, 0.3, "triangle", 0.16, null, i * 0.18)); },
  };

  // ------------------------------------------------------------- helpers --
  const rand = (a, b) => a + Math.random() * (b - a);
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const dist = (ax, ay, bx, by) => Math.hypot(ax - bx, ay - by);

  function showToast(message, ms = 1800) {
    toastEl.textContent = message;
    toastEl.classList.add("show");
    clearTimeout(showToast.timer);
    showToast.timer = setTimeout(() => toastEl.classList.remove("show"), ms);
  }

  function setLastInput(label) {
    logEvent("input", label);
    hud.lastInput.textContent = label;
    clearTimeout(setLastInput.timer);
    setLastInput.timer = setTimeout(() => { hud.lastInput.innerHTML = "&nbsp;"; }, 1500);
  }

  function chestPosition() {
    return { x: state.width - state.R * 1.9, y: state.height - state.R * 2.3, r: state.R * 1.25 };
  }

  function resize() {
    const dpr = window.devicePixelRatio || 1;
    state.width = window.innerWidth;
    state.height = window.innerHeight;
    canvas.width = Math.round(state.width * dpr);
    canvas.height = Math.round(state.height * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    state.R = clamp(Math.min(state.width, state.height) * 0.048, 26, 64);
  }

  // ------------------------------------------------------------- targets --
  function spawn(type, x, y) {
    const R = state.R;
    const sizes = { bubble: 1.0, twin: 1.15, balloon: 1.1, anchor: 1.0, gem: 0.95, bomb: 1.05 };
    const t = {
      id: state.nextId++,
      type,
      x, y,
      r: R * sizes[type],
      vx: rand(-R * 0.12, R * 0.12),
      vy: 0,
      age: 0,
      ttl: state.mode === "tutorial" ? Infinity : TYPES[type].ttl,
      progress: 0,
      wobble: 0,
      grabbed: false,
      dead: false,
      phase: rand(0, Math.PI * 2),
    };
    if (type === "bubble" || type === "twin") t.vy = -R * rand(0.25, 0.45);
    if (type === "balloon") t.vy = -R * 0.12;
    if (type === "anchor") t.vy = R * 0.05;
    state.targets.push(t);
    logEvent("spawn", `${type}#${t.id} at ${Math.round(x)},${Math.round(y)}`);
    return t;
  }

  function randomSpawnPosition(r) {
    const chest = chestPosition();
    for (let attempt = 0; attempt < 20; attempt++) {
      const x = rand(r * 1.6, state.width - r * 1.6);
      const y = rand(r * 2.6, state.height - r * 2.2);
      if (dist(x, y, chest.x, chest.y) < chest.r + r * 2.2) continue;
      if (state.targets.some((t) => dist(x, y, t.x, t.y) < (t.r + r) * 1.3)) continue;
      return { x, y };
    }
    return { x: rand(r * 2, state.width - r * 2), y: rand(r * 3, state.height - r * 3) };
  }

  function pickType() {
    const total = SPAWN_WEIGHTS.reduce((s, [, w]) => s + w, 0);
    let roll = Math.random() * total;
    for (const [type, weight] of SPAWN_WEIGHTS) {
      roll -= weight;
      if (roll <= 0) return type;
    }
    return "bubble";
  }

  function targetAt(x, y, extra = 14) {
    let best = null;
    let bestD = Infinity;
    for (const t of state.targets) {
      if (t.dead) continue;
      const d = dist(x, y, t.x, t.y);
      if (d <= t.r + extra && d < bestD) {
        best = t;
        bestD = d;
      }
    }
    return best;
  }

  function burst(x, y, color, count = 12, speed = 1) {
    for (let i = 0; i < count; i++) {
      const a = rand(0, Math.PI * 2);
      const v = rand(60, 260) * speed;
      state.particles.push({ x, y, vx: Math.cos(a) * v, vy: Math.sin(a) * v - 40, life: rand(0.4, 0.9), age: 0, r: rand(2, 6), color });
    }
  }

  function floatText(x, y, text, color = "#fff") {
    state.texts.push({ x, y, text, color, age: 0, life: 1.1 });
  }

  function ripple(x, y, color) {
    state.ripples.push({ x, y, color, age: 0, life: 0.5 });
  }

  // --------------------------------------------------------------- score --
  function success(t, color, sound) {
    const now = state.time;
    if (now - state.lastSuccess < 3.5) state.combo = Math.min(5, state.combo + 1);
    else state.combo = 1;
    state.lastSuccess = now;
    const points = TYPES[t.type].points * state.combo;
    state.score += points;
    floatText(t.x, t.y - t.r, `+${points}${state.combo > 1 ? "  x" + state.combo : ""}`, color);
    burst(t.x, t.y, color);
    sound();
    t.dead = true;
    if (state.stats) state.stats[t.type] = (state.stats[t.type] || 0) + 1;
    if (state.mode === "tutorial") advanceTutorial();
    updateHud();
  }

  function mistake(message) {
    state.combo = 1;
    if (state.stats) state.stats.mistakes = (state.stats.mistakes || 0) + 1;
    showToast(message);
    updateHud();
  }

  function explode(t, why) {
    logEvent("explode", `${t.type}#${t.id} age=${t.age.toFixed(2)} ttl=${t.ttl} at ${Math.round(t.x)},${Math.round(t.y)}: ${why} (lives ${state.lives})`);
    t.dead = true;
    burst(t.x, t.y, "#ff6b6b", 26, 1.6);
    burst(t.x, t.y, "#ffb347", 14, 1.2);
    floatText(t.x, t.y - t.r, "BOOM", "#ff6b6b");
    sfx.boom();
    state.shake = 0.45;
    state.flash = 0.6;
    if (state.mode === "arcade") {
      state.lives -= 1;
      mistake(why);
      if (state.lives <= 0) gameOver();
    } else {
      mistake(why + " Try a double tap and hold.");
      spawnTutorialTarget();
    }
  }

  function wrongGesture(t, message) {
    t.wobble = 1;
    sfx.nope();
    showToast(message, 1400);
  }

  function updateHud() {
    hud.score.textContent = state.score;
    hud.combo.textContent = "x" + state.combo;
    hud.time.textContent = Math.max(0, Math.ceil(state.timeLeft));
    hud.lives.innerHTML = "&#10084;".repeat(Math.max(0, state.lives)) + "<span style=\"opacity:.25\">" + "&#10084;".repeat(Math.max(0, START_LIVES - state.lives)) + "</span>";
    hud.best.textContent = state.best;
    hud.timeStat.style.visibility = state.mode === "arcade" ? "visible" : "hidden";
  }

  // ---------------------------------------------------------------- modes --
  function resetRound() {
    state.targets = [];
    state.particles = [];
    state.texts = [];
    state.ripples = [];
    state.drag = null;
    state.score = 0;
    state.combo = 1;
    state.lastSuccess = -10;
    state.lives = START_LIVES;
    state.timeLeft = ARCADE_SECONDS;
    state.spawnTimer = 0.4;
    state.stats = { mistakes: 0 };
    state.paused = false;
  }

  function startArcade() {
    resetRound();
    state.mode = "arcade";
    overlay.classList.add("hidden");
    showToast("Go! 60 seconds.", 1500);
    updateHud();
  }

  function startTutorial() {
    resetRound();
    state.mode = "tutorial";
    state.tutorialStep = 0;
    overlay.classList.add("hidden");
    spawnTutorialTarget();
    updateHud();
  }

  function spawnTutorialTarget() {
    state.targets = state.targets.filter((t) => !t.dead && t.type !== TUTORIAL_STEPS[state.tutorialStep]);
    const type = TUTORIAL_STEPS[state.tutorialStep];
    let x = state.width * 0.5;
    let y = state.height * 0.5;
    if (type === "gem") { x = state.width * 0.25; y = state.height * 0.55; }
    if (type === "balloon") y = state.height * 0.6;
    if (type === "anchor") y = state.height * 0.4;
    const t = spawn(type, x, y);
    t.vx = 0;
    t.vy = type === "balloon" ? -state.R * 0.05 : 0;
    showToast(`Step ${state.tutorialStep + 1} of ${TUTORIAL_STEPS.length}: ${TYPES[type].hint}`, 6000);
  }

  function advanceTutorial() {
    state.tutorialStep += 1;
    if (state.tutorialStep >= TUTORIAL_STEPS.length) {
      setTimeout(() => {
        state.mode = "menu";
        showMenu("All gestures mastered! Ready for the arcade?");
      }, 700);
      return;
    }
    setTimeout(spawnTutorialTarget, 500);
  }

  function gameOver() {
    state.mode = "over";
    state.drag = null;
    if (state.score > state.best) {
      state.best = state.score;
      localStorage.setItem(BEST_KEY, String(state.best));
    }
    sfx.over();
    updateHud();
    toastEl.classList.remove("show");
    const s = state.stats || {};
    card.innerHTML = `
      <h2>${state.lives > 0 ? "Time's up!" : "Out of lives!"}</h2>
      <div class="score">${state.score}</div>
      <p>${state.score >= state.best && state.score > 0 ? "New best score!" : "Best: " + state.best}</p>
      <div class="stats">
        <span>&#x1FAE7; pops <b>${s.bubble || 0}</b></span>
        <span>&#x2728; doubles <b>${s.twin || 0}</b></span>
        <span>&#x1F388; balloons <b>${s.balloon || 0}</b></span>
        <span>&#x2693; anchors <b>${s.anchor || 0}</b></span>
        <span>&#x1F48E; gems <b>${s.gem || 0}</b></span>
        <span>&#x1F4A3; defused <b>${s.bomb || 0}</b></span>
        <span>mistakes <b>${s.mistakes || 0}</b></span>
      </div>
      <div class="buttons">
        <button id="btn-arcade">Play again</button>
        <button id="btn-tutorial" class="secondary">Tutorial</button>
      </div>`;
    overlay.classList.remove("hidden");
    bindButtons();
  }

  function showMenu(subtitle) {
    state.mode = "menu";
    toastEl.classList.remove("show");
    card.innerHTML = `
      <h1><span class="ring"></span>Ring Bay</h1>
      <p class="big">${subtitle || "Pop, scroll, drag and defuse with your SensWear ring."}</p>
      <div class="gestures">
        <div><span class="icon">&#x1FAE7;</span>Bubble<b>tap to pop</b></div>
        <div><span class="icon">&#x2728;</span>Golden twin<b>double tap</b></div>
        <div><span class="icon">&#x1F388;</span>Balloon<b>swipe right (scroll up) &times;3</b></div>
        <div><span class="icon">&#x2693;</span>Anchor<b>swipe left (scroll down) &times;3</b></div>
        <div><span class="icon">&#x1F48E;</span>Gem<b>tap &amp; hold, drag into the chest</b></div>
        <div><span class="icon">&#x1F4A3;</span>Bomb<b>double tap &amp; hold (right click)</b></div>
      </div>
      <div class="buttons">
        <button id="btn-tutorial">Tutorial</button>
        <button id="btn-arcade">Arcade (60 s)</button>
      </div>
      <p class="note">No touch gestures on your ring? Play <a href="glide.html" style="color: var(--accent)">Ring Bay Glide</a>, which only needs pointer movement.</p>
      <p class="note">Run <kbd>senswear-mouse</kbd> so the ring moves the cursor. A regular mouse works too.
      <kbd>Esc</kbd> pauses, <kbd>M</kbd> mutes.${state.best ? " Best score: " + state.best + "." : ""}</p>`;
    overlay.classList.remove("hidden");
    bindButtons();
    updateHud();
  }

  function showPause() {
    card.innerHTML = `
      <h2>Paused</h2>
      <p>Score ${state.score}</p>
      <div class="buttons">
        <button id="btn-resume">Resume</button>
        <button id="btn-menu" class="secondary">Quit to menu</button>
      </div>`;
    overlay.classList.remove("hidden");
    bindButtons();
  }

  function bindButtons() {
    const bind = (id, fn) => { const el = document.getElementById(id); if (el) el.addEventListener("click", (e) => { e.stopPropagation(); ensureAudio(); fn(); }); };
    bind("btn-arcade", startArcade);
    bind("btn-tutorial", startTutorial);
    bind("btn-resume", () => { state.paused = false; overlay.classList.add("hidden"); });
    bind("btn-menu", () => { state.paused = false; showMenu(); });
  }

  function togglePause() {
    if (state.mode !== "arcade" && state.mode !== "tutorial") return;
    state.paused = !state.paused;
    if (state.paused) showPause();
    else overlay.classList.add("hidden");
  }

  // --------------------------------------------------------------- input --
  function cursorFromEvent(e) {
    const rect = canvas.getBoundingClientRect();
    return { x: e.clientX - rect.left, y: e.clientY - rect.top };
  }
  const playing = () => (state.mode === "arcade" || state.mode === "tutorial") && !state.paused;

  canvas.addEventListener("mousemove", (e) => {
    const p = cursorFromEvent(e);
    state.cursor.x = p.x;
    state.cursor.y = p.y;
    state.cursor.inside = true;
    if (state.drag) {
      state.drag.x = p.x;
      state.drag.y = p.y;
    }
  });
  canvas.addEventListener("mouseleave", () => { state.cursor.inside = false; });
  canvas.addEventListener("mouseenter", () => { state.cursor.inside = true; });

  canvas.addEventListener("mousedown", (e) => {
    ensureAudio();
    if (e.button !== 0) return;
    const p = cursorFromEvent(e);
    state.cursor.pressed = true;
    state.pressPos = p;
    if (!playing()) return;
    const t = targetAt(p.x, p.y);
    if (t && t.type === "gem") {
      state.drag = t;
      t.grabbed = true;
      t.x = p.x;
      t.y = p.y;
      sfx.grab();
      setLastInput("hold: grabbed gem");
    }
  });

  canvas.addEventListener("mouseup", (e) => {
    if (e.button !== 0) return;
    state.cursor.pressed = false;
    const p = cursorFromEvent(e);
    const moved = state.pressPos ? dist(p.x, p.y, state.pressPos.x, state.pressPos.y) : 0;
    if (state.drag) {
      const gem = state.drag;
      state.drag = null;
      gem.grabbed = false;
      const chest = chestPosition();
      if (dist(gem.x, gem.y, chest.x, chest.y) <= chest.r + gem.r * 0.6) {
        setLastInput("release: gem in chest");
        success(gem, "#b388ff", sfx.gem);
        ripple(chest.x, chest.y, "#b388ff");
      } else {
        setLastInput("release: gem dropped");
        showToast("Drop the gem into the chest", 1200);
      }
      state.suppressClickUntil = performance.now() + 120;
    } else if (moved > 10) {
      state.suppressClickUntil = performance.now() + 120;
    }
  });

  canvas.addEventListener("click", (e) => {
    if (performance.now() < state.suppressClickUntil) return;
    const p = cursorFromEvent(e);
    state.cursor.pulse = 1;
    ripple(p.x, p.y, "#5ad1ff");
    setLastInput("tap");
    if (!playing()) return;
    const t = targetAt(p.x, p.y);
    if (!t) return;
    switch (t.type) {
      case "bubble": success(t, "#5ad1ff", sfx.pop); break;
      case "twin": t.wobble = 1; break; // the double click completes it
      case "bomb": explode(t, "A tap set off the bomb!"); break;
      case "gem": wrongGesture(t, "Tap and HOLD the gem, then move it"); break;
      case "balloon": wrongGesture(t, "Swipe right to inflate the balloon"); break;
      case "anchor": wrongGesture(t, "Swipe left to sink the anchor"); break;
    }
  });

  canvas.addEventListener("dblclick", (e) => {
    e.preventDefault();
    const p = cursorFromEvent(e);
    setLastInput("double tap");
    if (!playing()) return;
    const t = targetAt(p.x, p.y);
    if (!t) return;
    if (t.type === "twin") success(t, "#ffd166", sfx.twin);
    else if (t.type !== "bomb" && t.type !== "bubble") wrongGesture(t, "Not this one: " + TYPES[t.type].hint);
  });

  canvas.addEventListener("contextmenu", (e) => {
    e.preventDefault();
    const p = cursorFromEvent(e);
    state.cursor.right = 1;
    ripple(p.x, p.y, "#ff6b6b");
    setLastInput("right click");
    if (!playing()) return;
    const t = targetAt(p.x, p.y);
    if (!t) return;
    if (t.type === "bomb") {
      success(t, "#8fd3a5", sfx.defuse);
      floatText(t.x, t.y + t.r, "defused", "#8fd3a5");
    } else {
      wrongGesture(t, "Right click only defuses bombs");
    }
  });

  canvas.addEventListener("wheel", (e) => {
    e.preventDefault();
    const now = performance.now();
    if (now - state.lastWheel < 60) return; // smooth-scrolling mice send bursts
    state.lastWheel = now;
    const up = e.deltaY < 0;
    setLastInput(up ? "swipe right (scroll up)" : "swipe left (scroll down)");
    if (!playing()) return;
    const p = cursorFromEvent(e);
    const t = targetAt(p.x, p.y, state.R * 0.8);
    if (!t) return;
    if (t.type === "balloon" && up) {
      t.progress += 1;
      t.r *= 1.18;
      sfx.tick();
      if (t.progress >= SCROLL_STEPS) success(t, "#ff9ecd", sfx.balloon);
    } else if (t.type === "anchor" && !up) {
      t.progress += 1;
      t.y += state.R * 0.6;
      sfx.tick();
      if (t.progress >= SCROLL_STEPS) {
        success(t, "#8fd3a5", sfx.splash);
        floatText(t.x, t.y + t.r, "splash!", "#8fd3a5");
      }
    } else if (t.type === "balloon") {
      wrongGesture(t, "Other way: swipe right to inflate");
    } else if (t.type === "anchor") {
      wrongGesture(t, "Other way: swipe left to sink");
    }
  }, { passive: false });

  overlay.addEventListener("contextmenu", (e) => e.preventDefault());
  overlay.addEventListener("wheel", (e) => e.preventDefault(), { passive: false });
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") togglePause();
    if (e.key.toLowerCase() === "m") { state.muted = !state.muted; showToast(state.muted ? "Muted" : "Sound on", 900); }
  });
  window.addEventListener("resize", resize);

  // -------------------------------------------------------------- update --
  function update(dt) {
    state.time += dt;
    state.cursor.pulse = Math.max(0, state.cursor.pulse - dt * 4);
    state.cursor.right = Math.max(0, state.cursor.right - dt * 3);
    state.shake = Math.max(0, state.shake - dt);
    state.flash = Math.max(0, state.flash - dt * 1.5);
    flashEl.style.opacity = (state.flash * 0.45).toFixed(3);

    for (const p of state.particles) {
      p.age += dt;
      p.x += p.vx * dt;
      p.y += p.vy * dt;
      p.vy += 300 * dt;
    }
    state.particles = state.particles.filter((p) => p.age < p.life);
    for (const t of state.texts) { t.age += dt; t.y -= 40 * dt; }
    state.texts = state.texts.filter((t) => t.age < t.life);
    for (const r of state.ripples) r.age += dt;
    state.ripples = state.ripples.filter((r) => r.age < r.life);

    if (!playing()) return;

    if (state.mode === "arcade") {
      state.timeLeft -= dt;
      if (state.timeLeft <= 0) {
        state.timeLeft = 0;
        gameOver();
        return;
      }
      state.spawnTimer -= dt;
      const elapsed = ARCADE_SECONDS - state.timeLeft;
      const interval = Math.max(0.75, 1.5 - elapsed / 60);
      const maxTargets = elapsed < 20 ? 4 : elapsed < 40 ? 5 : 6;
      const alive = state.targets.filter((t) => !t.dead).length;
      if (state.spawnTimer <= 0 && alive < maxTargets) {
        const type = pickType();
        const r = state.R;
        const pos = randomSpawnPosition(r);
        spawn(type, pos.x, pos.y);
        state.spawnTimer = interval;
      }
    }

    for (const t of state.targets) {
      if (t.dead) continue;
      t.age += dt;
      t.wobble = Math.max(0, t.wobble - dt * 2.5);
      if (t.grabbed) continue;
      t.x += t.vx * dt + Math.sin(state.time * 1.3 + t.phase) * 12 * dt;
      t.y += t.vy * dt;
      if (t.type === "gem" || t.type === "bomb") t.y += Math.sin(state.time * 2 + t.phase) * 8 * dt;
      if (t.x < t.r) { t.x = t.r; t.vx = Math.abs(t.vx); }
      if (t.x > state.width - t.r) { t.x = state.width - t.r; t.vx = -Math.abs(t.vx); }
      if (state.mode === "tutorial") {
        t.y = clamp(t.y, state.R * 2.5, state.height - state.R * 2.5);
      }
      if (t.y < -t.r * 1.5 || t.y > state.height + t.r * 1.5 || t.age > t.ttl) {
        if (t.type === "bomb" && state.mode === "arcade") {
          explode(t, "The fuse ran out!");
        } else {
          t.dead = true;
          if (state.mode === "arcade" && state.combo > 1) {
            state.combo = 1;
            updateHud();
          }
        }
      }
    }
    state.targets = state.targets.filter((t) => !t.dead);
    updateHud();
  }

  // ---------------------------------------------------------------- draw --
  function drawBackground() {
    const g = ctx.createLinearGradient(0, 0, 0, state.height);
    g.addColorStop(0, "#0b1d3a");
    g.addColorStop(1, "#06101f");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, state.width, state.height);
    // light rays
    ctx.save();
    ctx.globalAlpha = 0.035;
    for (let i = 0; i < 5; i++) {
      const x = ((state.time * 12 + i * 230) % (state.width + 300)) - 150;
      ctx.fillStyle = "#9bd8ff";
      ctx.beginPath();
      ctx.moveTo(x, 0);
      ctx.lineTo(x + 40, 0);
      ctx.lineTo(x + 170, state.height);
      ctx.lineTo(x + 90, state.height);
      ctx.closePath();
      ctx.fill();
    }
    ctx.restore();
    // sea floor
    ctx.save();
    ctx.globalAlpha = 0.35;
    ctx.fillStyle = "#13305a";
    ctx.beginPath();
    ctx.moveTo(0, state.height);
    for (let x = 0; x <= state.width; x += 40) {
      ctx.lineTo(x, state.height - 30 - Math.sin(x / 90 + state.time * 0.4) * 10);
    }
    ctx.lineTo(state.width, state.height);
    ctx.closePath();
    ctx.fill();
    ctx.restore();
  }

  function roundedRect(x, y, w, h, r) {
    ctx.beginPath();
    if (ctx.roundRect) ctx.roundRect(x, y, w, h, r);
    else ctx.rect(x, y, w, h);
  }

  function drawChest() {
    const c = chestPosition();
    const active = !!state.drag;
    const w = c.r * 1.5;
    const h = c.r * 1.1;
    ctx.save();
    ctx.translate(c.x, c.y);
    if (active) {
      ctx.shadowColor = "#b388ff";
      ctx.shadowBlur = 30;
    }
    // landing zone
    ctx.fillStyle = active ? "rgba(179, 136, 255, 0.25)" : "rgba(255, 255, 255, 0.06)";
    ctx.strokeStyle = active ? "#b388ff" : "rgba(255, 255, 255, 0.25)";
    ctx.lineWidth = 3;
    ctx.setLineDash(active ? [] : [8, 8]);
    ctx.beginPath();
    ctx.arc(0, 0, c.r, 0, Math.PI * 2);
    ctx.fill();
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.shadowBlur = 0;
    // treasure chest: body, lid, gold band and lock
    ctx.translate(0, Math.sin(state.time * 2) * 2);
    ctx.lineWidth = 2;
    ctx.strokeStyle = "#4a2d12";
    ctx.fillStyle = "#8a5a2b";
    roundedRect(-w / 2, -h * 0.12, w, h * 0.58, 6);
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#a86f3f";
    ctx.beginPath();
    ctx.ellipse(0, -h * 0.12, w / 2, h * 0.34, 0, Math.PI, 0);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.fillStyle = "#ffd166";
    ctx.fillRect(-w * 0.07, -h * 0.46, w * 0.14, h * 0.92);
    ctx.fillRect(-w / 2, -h * 0.14, w, h * 0.08);
    ctx.fillStyle = "#e0a93a";
    roundedRect(-w * 0.11, -h * 0.2, w * 0.22, h * 0.22, 3);
    ctx.fill();
    ctx.fillStyle = "#4a2d12";
    ctx.beginPath();
    ctx.arc(0, -h * 0.1, h * 0.04, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
    ctx.save();
    ctx.font = "13px Segoe UI, sans-serif";
    ctx.fillStyle = "#9bb7d4";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(active ? "drop here" : "chest", c.x, c.y + c.r + 14);
    ctx.restore();
  }

  function drawBubble(t, golden) {
    const wob = Math.sin(t.age * 30) * t.wobble * 4;
    const r = t.r + wob;
    const g = ctx.createRadialGradient(t.x - r * 0.3, t.y - r * 0.35, r * 0.1, t.x, t.y, r);
    if (golden) {
      g.addColorStop(0, "rgba(255, 240, 180, 0.9)");
      g.addColorStop(0.6, "rgba(255, 209, 102, 0.35)");
      g.addColorStop(1, "rgba(255, 180, 60, 0.15)");
    } else {
      g.addColorStop(0, "rgba(220, 245, 255, 0.85)");
      g.addColorStop(0.6, "rgba(90, 209, 255, 0.28)");
      g.addColorStop(1, "rgba(90, 209, 255, 0.12)");
    }
    ctx.fillStyle = g;
    ctx.beginPath();
    ctx.arc(t.x, t.y, r, 0, Math.PI * 2);
    ctx.fill();
    ctx.strokeStyle = golden ? "rgba(255, 220, 130, 0.9)" : "rgba(200, 235, 255, 0.8)";
    ctx.lineWidth = 2;
    ctx.stroke();
    if (golden) {
      ctx.beginPath();
      ctx.arc(t.x, t.y, r * 0.62, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = "rgba(255, 240, 200, 0.95)";
      ctx.font = `bold ${Math.round(r * 0.5)}px Segoe UI, sans-serif`;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillText("x2", t.x, t.y + 1);
    }
    // highlight
    ctx.fillStyle = "rgba(255, 255, 255, 0.7)";
    ctx.beginPath();
    ctx.ellipse(t.x - r * 0.35, t.y - r * 0.4, r * 0.18, r * 0.1, -0.6, 0, Math.PI * 2);
    ctx.fill();
  }

  function drawEmojiTarget(t, color) {
    const wob = Math.sin(t.age * 30) * t.wobble * 5;
    ctx.save();
    ctx.translate(t.x + wob, t.y);
    if (t.grabbed) ctx.scale(1.15, 1.15);
    ctx.fillStyle = color;
    ctx.globalAlpha = t.grabbed ? 0.5 : 0.22;
    ctx.beginPath();
    ctx.arc(0, 0, t.r, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.strokeStyle = color;
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.font = `${Math.round(t.r * 1.25)}px Segoe UI Emoji, Apple Color Emoji, sans-serif`;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(TYPES[t.type].icon, 0, 3);
    ctx.restore();
  }

  function drawProgressRing(t, color, fraction) {
    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 5;
    ctx.lineCap = "round";
    ctx.beginPath();
    ctx.arc(t.x, t.y, t.r + 9, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * fraction);
    ctx.stroke();
    ctx.restore();
  }

  function drawTarget(t) {
    switch (t.type) {
      case "bubble": drawBubble(t, false); break;
      case "twin": drawBubble(t, true); break;
      case "balloon":
        drawEmojiTarget(t, "#ff9ecd");
        drawProgressRing(t, "#ff9ecd", t.progress / SCROLL_STEPS);
        break;
      case "anchor":
        drawEmojiTarget(t, "#8fd3a5");
        drawProgressRing(t, "#8fd3a5", t.progress / SCROLL_STEPS);
        break;
      case "gem": drawEmojiTarget(t, "#b388ff"); break;
      case "bomb": {
        drawEmojiTarget(t, "#ff6b6b");
        if (state.mode === "arcade") {
          const left = 1 - t.age / t.ttl;
          drawProgressRing(t, left < 0.3 && Math.sin(t.age * 20) > 0 ? "#fff" : "#ff6b6b", left);
        }
        break;
      }
    }
    if (state.mode === "tutorial" || t.age < 1.2) {
      ctx.save();
      ctx.globalAlpha = state.mode === "tutorial" ? 0.9 : clamp(1.2 - t.age, 0, 1);
      ctx.fillStyle = "#e8f3ff";
      ctx.font = "600 14px Segoe UI, sans-serif";
      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      const labels = { bubble: "tap", twin: "double tap", balloon: "swipe right x3", anchor: "swipe left x3", gem: "hold & drag", bomb: "double tap & hold" };
      ctx.fillText(labels[t.type], t.x, t.y + t.r + 14);
      ctx.restore();
    }
  }

  function drawReticle() {
    if (!state.cursor.inside || !overlay.classList.contains("hidden")) return;
    const c = state.cursor;
    const base = 16 + c.pulse * 10;
    ctx.save();
    ctx.translate(c.x, c.y);
    ctx.lineWidth = 3;
    const color = c.right > 0 ? "#ff6b6b" : c.pressed ? "#b388ff" : "#5ad1ff";
    ctx.strokeStyle = color;
    ctx.shadowColor = color;
    ctx.shadowBlur = 14;
    ctx.beginPath();
    ctx.arc(0, 0, c.pressed ? base * 0.7 : base, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(0, 0, 3, 0, Math.PI * 2);
    ctx.fill();
    if (c.pressed) {
      ctx.beginPath();
      ctx.arc(0, 0, base * 1.3, 0, Math.PI * 2);
      ctx.globalAlpha = 0.5;
      ctx.stroke();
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
    if (playing() || state.mode === "over") drawChest();
    for (const r of state.ripples) {
      const k = r.age / r.life;
      ctx.strokeStyle = r.color;
      ctx.globalAlpha = 1 - k;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(r.x, r.y, 10 + k * 50, 0, Math.PI * 2);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }
    for (const t of state.targets) if (!t.grabbed) drawTarget(t);
    for (const t of state.targets) if (t.grabbed) drawTarget(t);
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
    drawReticle();
    ctx.restore();
  }

  // ---------------------------------------------------------------- loop --
  let last = performance.now();
  function frame(now) {
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    if (dt > state.maxDt) state.maxDt = dt;
    update(dt);
    draw();
    requestAnimationFrame(frame);
  }

  resize();
  showMenu();
  requestAnimationFrame(frame);
})();
