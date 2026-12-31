"use strict";
/* The visualizer beyond this page: in a window of its own, copied on another computer, and its options.
 * What does the work (scenes/show.mjs) is only loaded once the visualizer is on. */
const SCREENS = (() => {
  const query = new URLSearchParams(location.search), copy = query.has("copie");
  const mb = (n) => (n >= 1e9 ? (n / 1e9).toLocaleString(LOCALE, { maximumFractionDigits: 1 }) + " " + tr("Go") : Math.round(n / 1e6) + " " + tr("Mo"));
  let allowed = false, on = false, show = null, loading = false, last = null, own = null, beeps = null;

  // ---- on and off ----------------------------------------------------------
  async function start() {
    if (show || loading || !on || !allowed) return;
    loading = true;
    try {
      const { Show } = await import("/static/scenes/show.mjs");
      if (!on || show) return;
      show = new Show($("visu"), { copy, page: {
        visu: VISU, sound: () => (sound && sound.status === "playing" ? sound : null), delay: () => (copy ? 0 : soundDelay()), guess: () => clockOffset,
        refused: () => { allowed = false; stop(); }, changed: options,
      } });
      show.hide(!!own);
      if (last) show.update(last);
    } catch (e) { console.error(e); } finally { loading = false; options(); }
  }
  function stop() { show?.close(); show = null; $("visu").classList.remove("scenes"); closeTest(); options(); }

  function set(wanted, s) {
    last = s;
    if (wanted !== on) { on = wanted; if (on) start(); else { own?.close(); stop(); $("visu-more").hidden = true; } }
    show?.update(s);
    $("visu").style.visibility = own ? "hidden" : "";
    options();
  }
  /** Draws the scenes when it is their turn. */
  function frame(viz, t) {
    if (own && own.closed) attach();
    if (!show) return false;
    const scenes = show.frame(viz.target, t) && !own;
    $("visu").classList.toggle("scenes", scenes);
    if (own) VISU.on && show.mode === "clip" && VISU.draw(viz, t); // still decides, for the window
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
    show?.hide(true);
    if (state) renderVisu(state);
  }
  function attach() {
    own = null;
    show?.hide(false);
    if (state) renderVisu(state);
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
  function known() { allowed = true; start(); }

  // ---- test card: the server's seconds, the same on every screen; the beep where the music is ----------
  function openTest() {
    if (!show || !$("test").hidden) return;
    $("test").hidden = false;
    const ctx = !copy && sound && sound.ctx;
    if (ctx) {
      let next = Math.ceil(show.now + .3);
      beeps = setInterval(() => {
        while (next < show.now + 1) {
          const at = ctx.currentTime + next - show.now - (ctx.outputLatency || 0), o = new OscillatorNode(ctx, { frequency: next % 10 ? 880 : 1320 }), g = new GainNode(ctx, { gain: 0 });
          if (at > ctx.currentTime) { g.gain.setValueAtTime(.5, at); g.gain.exponentialRampToValueAtTime(.001, at + .09); o.connect(g).connect(ctx.destination); o.start(at); o.stop(at + .1); }
          next++;
        }
      }, 200);
    }
    requestAnimationFrame(drawTest);
  }
  function closeTest() { $("test").hidden = true; clearInterval(beeps); beeps = null; }
  function drawTest() {
    if ($("test").hidden || !show) return;
    const t = show.now + show.offset, n = Math.floor(t), f = t - n;
    $("test").querySelector("b").textContent = n % 10 + 1;
    $("test").classList.toggle("flash", f < .1);
    $("test").querySelector("i").style.left = (f < .5 ? 50 + f * 100 : (f - .5) * 100) + "%"; // in the middle on the beep
    requestAnimationFrame(drawTest);
  }
  const toggleTest = () => ($("test").hidden ? openTest() : closeTest());

  // ---- options -------------------------------------------------------------------
  function options() {
    $("visu-open").hidden = !show;
    if (!show) { $("visu-more").hidden = true; return; }
    $("visu-open").style.setProperty("--go", copy ? "0px" : $("visu-go").offsetWidth + 10 + "px");
    $("more-window").hidden = copy;
    $("visu-copy").textContent = location.host + "/screen?copie";
    const ms = Math.round(show.offset * 1000);
    $("offset-text").textContent = !ms ? tr("Image et son : aucun décalage") : ms > 0 ? tr("Image avancée de {n} ms", { n: ms }) : tr("Image retardée de {n} ms", { n: -ms });
    const films = show.films;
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
    for (const b of document.querySelectorAll("#visu-more [data-ms]")) b.addEventListener("click", () => { show?.setOffset(show.offset + b.dataset.ms / 1000); options(); });
    $("films-all").addEventListener("click", async () => {
      const ok = await show.films.all(!show.films.keepAll);
      $("films-problem").hidden = ok;
      $("films-problem").textContent = ok ? "" : tr("Pas assez de place sur cet appareil.");
      options();
    });
    $("films-erase").addEventListener("click", () => show.films.erase());
    if (copy) $("visu-go").remove();
    document.addEventListener("keydown", (e) => {
      if (!show || e.ctrlKey || e.metaKey || e.altKey || e.target.tagName === "INPUT") return;
      const key = e.key.toLowerCase(), step = e.shiftKey ? .1 : .01;
      if (key === "s") toggleTest();
      else if (key === "f" && copy) full();
      else if ($("test").hidden) return;
      else if (key === "arrowright") show.setOffset(show.offset + step);
      else if (key === "arrowleft") show.setOffset(show.offset - step);
      else if (key === "escape" || key === "enter") closeTest();
      else return;
      e.preventDefault();
      options();
    });
  }

  return { set, frame, offer, offerCopy, known, copy, get apart() { return !!own && !own.closed; }, get delay() { return show && !show.deciding ? show.delay : 0; }, get show() { return show; } };
})();
