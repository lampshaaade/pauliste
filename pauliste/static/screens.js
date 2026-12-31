"use strict";
/* The visualizer beyond this page: in a window of its own, copied on another computer, and its options.
 * What does the work (scenes/show.mjs) is only loaded once the visualizer is on. */
const SCREENS = (() => {
  const query = new URLSearchParams(location.search), copy = query.has("copie");
  const mb = (n) => (n >= 1e9 ? (n / 1e9).toLocaleString(LOCALE, { maximumFractionDigits: 1 }) + " " + tr("Go") : Math.round(n / 1e6) + " " + tr("Mo"));
  if (copy) document.documentElement.classList.add("copy");
  const safe = (name) => ({ // a browser may refuse its storage
    getItem(k) { try { return window[name].getItem(k); } catch { return null; } },
    setItem(k, v) { try { window[name].setItem(k, v); } catch { /* until the page is closed */ } },
  });
  const kept = safe("localStorage"), page = safe("sessionStorage");
  let allowed = false, on = false, shown = false, show = null, loading = false, last = null, heard = null, own = null, beeps = null;
  let line = null, delay = 0, watching = 0, seen = -Infinity, test = false, said = null;
  let theme = copy && page.getItem("copy-theme") === "1"; // this copy keeps the theme
  const OFFSET = copy ? "visu-offset-copy" : "visu-offset"; // the window beside this page has the same storage
  let offset = Number(kept.getItem(OFFSET) ?? kept.getItem("visu-offset")) || 0; // s; the picture earlier (+) or later (-)
  const playing = () => (sound && sound.status === "playing" ? sound : null);

  // ---- the line between the screens: open once the PIN is known, the visualizer on or not ----------------
  async function connect() {
    if (line || connect.busy) return;
    connect.busy = true;
    try {
      const { Link } = await import("/static/scenes/link.mjs");
      line = new Link({
        guess: () => clockOffset,
        onLead: () => { said = null; show?.roles(); tick(); },
        onOrder: (o) => show?.obey(o),
        onRefused: () => { allowed = false; line.close(); line = null; watching = 0; stop(); },
        onWord,
      });
      tick();
      chooseBars();
      start();
    } catch (e) { console.error(e); } finally { connect.busy = false; options(); }
  }
  function onWord(m) {
    if (m.type === "watching") { watching = m.n; if (m.n) seen = performance.now(); if (state) renderVisu(state); }
    else if (m.type === "sound" && !line.leading) { delay = m.delay || 0; setTest(!!m.test); }
    else if (m.type === "ask" && line.leading) { setTest(!!m.test); tick(); }
  }
  function tick() { // what the others need to know of this page
    if (own && own.closed) attach();
    if (!line) return;
    if (watching) seen = performance.now();
    line.role_(!copy, !!playing(), copy && shown);
    if (!line.leading) return;
    const now = playing() ? Math.round(playing().delayS() * 1000) / 1000 : 0;
    if (line.open && (!said || said.test !== test || Math.abs(said.delay - now) > .01)) line.say("sound", said = { delay: now, test });
    if (line.open === false) said = null;
  }
  setInterval(() => { tick(); if (line && state && !!on !== wants(state.visualizer).on) renderVisu(state); }, 1000);

  // ---- which screen shows what: each one its own choice --------------------------------------------------
  function wants(v) { // on: it runs here; shown: it is on this screen
    if (copy) return { on: v.on && !theme, shown: v.on && !theme };
    return { on: v.on && (!v.copies || performance.now() - seen < 15000), shown: v.on && !v.copies };
  }
  function choose(want, v) { // what to tell the server, if anything
    if (!copy) return want ? { on: true, copies: false } : { on: watching > 0, copies: watching > 0 };
    theme = !want;
    page.setItem("copy-theme", theme ? "1" : "0");
    return want && !v.on ? { on: true, copies: true } : null;
  }

  // ---- on and off ----------------------------------------------------------
  async function start() {
    if (show || loading || !on || !allowed || !line) return;
    loading = true;
    try {
      const { Show } = await import("/static/scenes/show.mjs");
      if (!on || show || !line) return;
      show = new Show($("visu"), { copy, link: line, page: { visu: VISU, sound: playing, delay: soundDelay, offset: () => offset, changed: options } });
      show.hide(!shown);
      if (last) { show.update(last); show.decide(heard || last); }
    } catch (e) { console.error(e); } finally { loading = false; options(); }
  }
  function stop() { show?.close(); show = null; $("visu").classList.remove("scenes"); options(); }

  function set(wanted, visible, s) {
    last = s;
    if (visible !== shown) { shown = visible; show?.hide(!shown); tick(); }
    if (wanted !== on) { on = wanted; if (on) start(); else stop(); }
    show?.update(s);
    $("visu").style.visibility = shown ? "" : "hidden";
    options();
  }
  function decide(s) { heard = s; show?.decide(s); }
  /** Draws the scenes when it is their turn. */
  function frame(viz, t) {
    if (!show) return false;
    const scenes = show.frame(viz.target, t) && shown;
    $("visu").classList.toggle("scenes", scenes);
    if (!shown) VISU.on && show.mode === "clip" && VISU.draw(viz, t); // still decides, for the window
    return scenes;
  }

  // ---- a window of its own ---------------------------------------------------
  async function detach() {
    if (own && !own.closed) { own.focus(); return; }
    let place = "width=1280,height=720";
    try { // Chrome alone knows the other screens
      const all = "getScreenDetails" in window && screen.isExtended ? await window.getScreenDetails() : null, other = all?.screens.find((x) => x !== all.currentScreen);
      if (other) place = `left=${other.availLeft},top=${other.availTop},width=${other.availWidth},height=${other.availHeight}`;
    } catch { /* refused: the window is moved by hand */ }
    own = window.open("/screen?copie", "pauliste-visu", "popup," + place);
    if (!own) return;
    $("visu-more").hidden = true;
    if (shown) { seen = performance.now(); setVisu({ on: true, copies: true }); } // it goes there, the theme comes back here
  }
  function attach() { // closed: what it showed comes back here
    own = null;
    if (state && state.visualizer.on && state.visualizer.copies && performance.now() - seen < 5000) setVisu({ on: true, copies: false });
  }

  // ---- the copy ------------------------------------------------------------------
  function full() { (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen())?.catch?.(() => {}); }
  async function offerCopy() {
    document.title = "Pauliste, " + tr("copie");
    const r = await fetch("/api/player/status").catch(() => null), status = r && r.ok ? await r.json() : {};
    document.addEventListener("dblclick", full);
    document.addEventListener("mousemove", quiet);
    quiet();
    if (status.authorized) { known(); return; }
    $("sound-text").textContent = tr("Cet écran copie le visualizer.");
    $("sound-go").textContent = tr("Afficher");
    $("sound-pin").hidden = false;
    $("sound").hidden = false;
    $("sound-no").hidden = true;
    $("sound").querySelector("form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const answer = await fetch("/api/player/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ pin: $("sound-pin").value }) }).catch(() => null);
      if (answer && answer.ok) { $("sound").hidden = true; $("sound-pin").value = ""; known(); return; }
      $("sound-error").textContent = !answer ? tr("Le serveur ne répond pas.") : answer.status === 429 ? tr("Trop d'essais, attends une minute.") : tr("Mauvais PIN.");
      $("sound-error").hidden = false;
    });
  }
  function quiet() {
    document.body.classList.remove("quiet");
    clearTimeout(quiet.t);
    quiet.t = setTimeout(() => { if ($("sound").hidden) document.body.classList.add("quiet"); }, 3000);
  }
  function known() { allowed = true; connect(); }

  // ---- test card: the server's seconds, the same on every screen; the beep where the music is ----------
  const clock = () => (line ? line.now() : Date.now() / 1000 + clockOffset);
  function setTest(wanted) { if (wanted === test) return; test = wanted; if (test) openTest(); else closeTest(); }
  function openTest() {
    $("test").hidden = false;
    const ctx = !copy && playing()?.ctx; // the page with the sound is the only one heard
    if (ctx) {
      let next = Math.ceil(clock() + .3);
      beeps = setInterval(() => {
        while (next < clock() + 1) {
          const at = ctx.currentTime + next - clock() - (ctx.outputLatency || 0), o = new OscillatorNode(ctx, { frequency: next % 10 ? 880 : 1320 }), g = new GainNode(ctx, { gain: 0 });
          if (at > ctx.currentTime) { g.gain.setValueAtTime(.5, at); g.gain.exponentialRampToValueAtTime(.001, at + .09); o.connect(g).connect(ctx.destination); o.start(at); o.stop(at + .1); }
          next++;
        }
      }, 200);
    }
    requestAnimationFrame(drawTest);
  }
  function closeTest() { $("test").hidden = true; clearInterval(beeps); beeps = null; }
  function drawTest() {
    if (!test) return;
    const t = clock() + offset, n = Math.floor(t), f = t - n;
    $("test").querySelector("b").textContent = n % 10 + 1;
    $("test").querySelector("time").textContent = new Date(t * 1000).toLocaleTimeString("fr-FR") + "." + String(Math.floor(f * 100)).padStart(2, "0");
    $("test").classList.toggle("flash", f < .1);
    $("test").querySelector("i").style.left = (f < .5 ? 50 + f * 100 : (f - .5) * 100) + "%"; // in the middle on the beep
    requestAnimationFrame(drawTest);
  }
  function toggleTest() { // on every screen at once
    setTest(!test);
    if (line && !line.leading) line.say("ask", { test }); else tick();
  }
  function setOffset(s) { offset = Math.max(-3, Math.min(3, Math.round(s * 1000) / 1000)); kept.setItem(OFFSET, offset); chooseBars(); }

  // ---- options -------------------------------------------------------------------
  function options() {
    $("visu-open").hidden = !line;
    if (!line) { $("visu-more").hidden = true; return; }
    $("visu-open").style.setProperty("--go", $("visu-go").offsetWidth + 10 + "px");
    $("more-window").hidden = copy;
    $("visu-copy").textContent = location.host + "/screen?copie";
    const ms = Math.round(offset * 1000);
    $("offset-text").textContent = !ms ? tr("Image et son : aucun décalage") : ms > 0 ? tr("Image avancée de {n} ms", { n: ms }) : tr("Image retardée de {n} ms", { n: -ms });
    const films = show?.films;
    $("more-films").hidden = !films || !films.possible;
    if (!films) return;
    const done = films.here >= films.total;
    $("films-text").textContent = done ? tr("Tous les films sont sur cet appareil ({size}).", { size: mb(films.total) })
      : films.keepAll ? tr("Copie sur cet appareil : {here} sur {size}", { here: mb(films.here), size: mb(films.total) })
      : tr("Films lus au fur et à mesure ({here} gardés ici).", { here: mb(films.here) });
    $("films-bar").hidden = !films.keepAll || done;
    $("films-bar").value = films.total ? films.here / films.total : 0;
    $("films-all").hidden = done;
    $("films-all").textContent = films.keepAll ? tr("Arrêter") : tr("Tout garder sur cet appareil ({size})", { size: mb(films.total) });
    $("films-erase").hidden = !films.here;
  }
  function offer() {
    const near = () => { $("visu-open").classList.remove("away"); clearTimeout(near.t); near.t = setTimeout(() => { if ($("visu-more").hidden) $("visu-open").classList.add("away"); }, 3000); };
    document.addEventListener("mousemove", near);
    document.addEventListener("touchstart", near, { passive: true });
    $("visu-open").addEventListener("click", () => { $("visu-more").hidden = !$("visu-more").hidden; $("visu-open").setAttribute("aria-expanded", String(!$("visu-more").hidden)); options(); });
    $("visu-detach").addEventListener("click", detach);
    $("offset-test").addEventListener("click", (e) => { toggleTest(); e.target.blur(); });
    for (const b of document.querySelectorAll("#visu-more [data-ms]")) b.addEventListener("click", () => { setOffset(offset + b.dataset.ms / 1000); options(); });
    $("films-all").addEventListener("click", async () => {
      const ok = await show.films.all(!show.films.keepAll);
      $("films-problem").hidden = ok;
      $("films-problem").textContent = ok ? "" : tr("Pas assez de place sur cet appareil.");
      options();
    });
    $("films-erase").addEventListener("click", () => show.films.erase());
    document.addEventListener("keydown", (e) => {
      if (!line || e.ctrlKey || e.metaKey || e.altKey || e.target.tagName === "INPUT") return;
      const key = e.key.toLowerCase(), step = e.shiftKey ? .1 : .01;
      if (key === "s") toggleTest();
      else if (key === "f" && copy) full();
      else if (!test) return;
      else if (key === "arrowright") setOffset(offset + step);
      else if (key === "arrowleft") setOffset(offset - step);
      else if (key === "escape" || key === "enter") toggleTest();
      else return;
      e.preventDefault();
      options();
    });
  }

  return { set, decide, frame, offer, offerCopy, known, copy, wants, choose, get behind() { return on && !shown; }, get delay() { return line && !line.leading ? delay : 0; }, get offset() { return line ? offset : 0; },
           get show() { return show; }, get line() { return line; } };
})();
