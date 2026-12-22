"use strict";
// Pauliste: the screen in the guest and host pages' look. Quiet graphite, the cover as the one
// rich thing (large, and blurred far behind as the room's light), the jukebox token as the
// only accent, a detailed spectrum in thin neutral bars with peak marks.
(() => {
  registerTheme("pauliste", {
    queueLength: 3,
    css: `
      @font-face { font-family: "Figtree"; src: url(/static/fonts/figtree.woff2) format("woff2"); font-weight: 300 900; font-display: swap; }
      body { background: #141415; color: #ededed; font-family: "Figtree", system-ui, sans-serif; -webkit-font-smoothing: antialiased; }
      /* the cover, blurred far behind: two layers for a cross-dissolve, drifting slowly */
      .bg { position: absolute; inset: -14vh; filter: blur(11vh) saturate(1.3); opacity: .32;
        animation: drift 44s ease-in-out infinite alternate; will-change: transform; }
      .bg i, .cover i, .glow i { position: absolute; inset: 0; border-radius: inherit; background: center / cover no-repeat;
        opacity: 0; transition: opacity 1100ms cubic-bezier(.22, 1, .36, 1); }
      .bg i.on, .cover i.on, .glow i.on { opacity: 1; }
      @keyframes drift { 0% { transform: scale(1.1) translate(-4%, -3%) rotate(-3deg); }
                         50% { transform: scale(1.28) translate(3%, -1%) rotate(1deg); }
                         100% { transform: scale(1.16) translate(1%, 3.5%) rotate(4deg); } }
      /* a faint halo of the cover's own colours around it */
      .art { position: relative; width: 58vh; height: 58vh; }
      .glow { position: absolute; inset: -1.5vh; border-radius: 4vh; filter: blur(5vh) saturate(1.4); opacity: .38; z-index: 0; }
      .art .cover { position: relative; z-index: 1; }
      /* the logo's token: breathes with the bass, and flips like a coin now and then */
      .brand .token { scale: calc(1 + var(--pulse, 0) * .08); animation: coin 18s cubic-bezier(.45, 0, .2, 1) infinite; }
      @keyframes coin { 0%, 90% { transform: perspective(20vh) rotateY(0); } 100% { transform: perspective(20vh) rotateY(360deg); } }
      /* a new track: its words come in softly */
      .swap-in { animation: swap-in 700ms cubic-bezier(.22, 1, .36, 1) both; }
      .artist.swap-in { animation-delay: 70ms; } .who.swap-in { animation-delay: 140ms; }
      @keyframes swap-in { from { opacity: 0; transform: translateY(1vh); } to { opacity: 1; transform: none; } }
      @media (prefers-reduced-motion: reduce) { .bg, .brand .token, .swap-in { animation: none; } }
      .shade { position: absolute; inset: 0; background: radial-gradient(ellipse at 30% 50%, rgba(20,20,21,0) 0%, rgba(20,20,21,.7) 70%, #141415 100%); }
      .token { display: inline-block; flex: none; width: 2.4vh; height: 2.4vh; border-radius: 50%;
        background: radial-gradient(circle, transparent 0 30%, rgba(0,0,0,.28) 31% 36%, transparent 37%),
                    radial-gradient(circle at 35% 30%, rgba(255,255,255,.28), transparent 60%), #ff4f9a;
        box-shadow: inset 0 0 0 .2vh rgba(0,0,0,.14), inset 0 .1vh 0 rgba(255,255,255,.4); }
      .brand { position: absolute; top: 6vh; left: 7vw; display: flex; align-items: center; gap: 1.2vh;
        font-size: 2.6vh; font-weight: 600; }
      .join { position: absolute; top: 5vh; right: 5vw; display: flex; align-items: center; gap: 2.4vh;
        padding: 1.6vh 1.6vh 1.6vh 2.8vh; border-radius: 2vh; background: rgba(25,25,27,.86);
        box-shadow: inset 0 0 0 .1vh rgba(237,237,237,.1); }
      .join b { display: block; font-size: 2.4vh; font-weight: 500; }
      .join span { display: block; margin-top: .6vh; font-size: 1.9vh; color: #a1a1a6; }
      .join img { width: 14vh; height: 14vh; border-radius: 1.2vh; background: #fff; padding: .8vh; }
      .stage { position: relative; height: 100%; display: grid; grid-template-columns: 58vh minmax(0, 1fr); gap: 7vh;
        align-items: center; padding: 14vh 7vw 8vh; }
      .cover { position: relative; overflow: hidden; width: 58vh; height: 58vh; border-radius: 2vh; background: #232325 center / cover no-repeat;
        box-shadow: 0 4vh 10vh rgba(0,0,0,.5), inset 0 0 0 .1vh rgba(237,237,237,.08); }
      .cover.no-image { background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='24' height='24' viewBox='0 0 24 24' fill='none' stroke='%2385858b' stroke-width='1' stroke-linecap='round'%3E%3Ccircle cx='12' cy='12' r='10'/%3E%3Ccircle cx='12' cy='12' r='2'/%3E%3C/svg%3E") !important;
        background-size: 12vh; }
      .info { min-width: 0; }
      .kicker { font-size: 2.2vh; font-weight: 500; color: #a1a1a6; }
      .title { margin-top: 1.6vh; font-size: 8vh; line-height: 1.06; font-weight: 500; letter-spacing: -.02em;
        display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; }
      .artist { margin-top: 1.6vh; font-size: 3.6vh; line-height: 1.2; color: #a1a1a6; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .who { display: flex; align-items: center; gap: 1.2vh; margin-top: 2.4vh; font-size: 2.4vh; color: #85858b; }
      body:not(.playing) .who { visibility: hidden; }
      .progress { margin-top: 5vh; }
      .bar { height: .4vh; border-radius: .2vh; background: rgba(237,237,237,.12); overflow: hidden; }
      .bar i { display: block; height: 100%; width: 0; background: #ededed; border-radius: .2vh; }
      .times { display: flex; justify-content: space-between; margin-top: 1.2vh; font-size: 1.9vh; color: #85858b; font-variant-numeric: tabular-nums; }
      .viz { position: relative; height: 12vh; margin-top: 3vh; }
      .next { margin-top: 5vh; padding-top: 3vh; border-top: .1vh solid rgba(237,237,237,.08); }
      .next ol { list-style: none; margin: 1.6vh 0 0; padding: 0; }
      .next li { display: flex; align-items: baseline; gap: 2vh; padding: .8vh 0; font-size: 2.5vh; }
      .next li .n { width: 2.4vh; color: #85858b; font-size: 2vh; font-variant-numeric: tabular-nums; }
      .next li .t { flex: 1; min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
      .next li .t span { color: #a1a1a6; }
      .next li .g { color: #85858b; font-size: 2vh; white-space: nowrap; }
      .empty { margin-top: 1.6vh; font-size: 2.4vh; color: #85858b; }
      /* the shared sound dialog, in the same look */
      #sound { background: rgba(15,15,16,.86); }
      #sound form { background: #19191b; border-radius: 2vh; box-shadow: inset 0 0 0 1px rgba(237,237,237,.08); font-family: "Figtree", system-ui, sans-serif; }
      #sound input { background: #0f0f10; border: 1px solid rgba(237,237,237,.14); border-radius: 10px; }
      #sound button { background: #ededed; color: #141415; font-weight: 500; border-radius: 10px; }
      #sound button.link { background: none; color: #a1a1a6; }
      #sound .err { color: #e5484d; }
      #offline, #sound-open { background: rgba(25,25,27,.9); box-shadow: inset 0 0 0 1px rgba(237,237,237,.1); }`,
    portrait: `
      .brand { top: 2.6vh; left: 7vw; font-size: 4.4vw; gap: 2vw; } .token { width: 4vw; height: 4vw; }
      .stage { grid-template-columns: minmax(0, 1fr); align-content: start; gap: 2.6vh; padding: 8vh 7vw 0; }
      .art, .cover { width: min(80vw, 34vh); height: min(80vw, 34vh); } .art { justify-self: center; }
      .kicker { font-size: 3.6vw; } .info > .kicker { display: none; }
      .title { margin-top: 0; font-size: 6.8vw; line-height: 1.15; } .artist { margin-top: .6vh; font-size: 4.6vw; }
      .who { margin-top: 1vh; font-size: 3.7vw; gap: 2vw; }
      .progress { margin-top: 1.8vh; } .bar { height: 3px; } .times { margin-top: .6vh; font-size: 3.2vw; }
      .viz { height: 7vh; margin-top: .6vh; }
      .next { margin-top: 1vh; padding-top: 1.4vh; } .next ol { margin-top: .4vh; }
      .next li { font-size: 3.8vw; gap: 2.5vw; } .next li .n, .next li .g { font-size: 3.4vw; } .next li .n { width: 3vw; } .empty { font-size: 3.8vw; }`,
    html: `
      <div class="bg"><i></i><i></i></div><div class="shade"></div>
      <div class="brand"><span class="token"></span>Pauliste</div>
      <div class="join"><div><b>Ajoute un titre</b><span>Scanne avec ton téléphone</span></div><img src="/qr.svg" alt="QR code de la soirée"></div>
      <div class="stage">
        <div class="art"><div class="glow"><i></i><i></i></div><div class="cover no-image"><i></i><i></i></div></div>
        <div class="info">
          <div class="kicker">En ce moment</div>
          <div class="title" data-f="title"></div>
          <div class="artist" data-f="artist"></div>
          <div class="who"><span class="token"></span><span data-f="by"></span></div>
          <div class="progress">
            <div class="bar"><i data-f="progress"></i></div>
            <div class="times"><span data-f="time">0:00</span><span data-f="duration">0:00</span></div>
          </div>
          <div class="viz" data-viz></div>
          <div class="next">
            <div class="kicker">Ensuite</div>
            <ol data-f="queue"></ol>
            <div class="empty" data-f="empty">La file est vide : scanne le code pour ajouter un titre</div>
          </div>
        </div>
      </div>`,
    item(q, i) {
      return `<li><span class="n">${i + 1}</span><span class="t">${esc(q.title)} <span>· ${esc(q.artist)}</span></span>` +
        `<span class="g">${esc(q.guest_name || "")}</span></li>`;
    },
    init() { this._shown = undefined; this._layer = 0; this._seq = 0; },
    // A new track: its cover is loaded first, then dissolves over the old one (no empty frame),
    // and its title, artist and guest come in softly.
    _swap(s) {
      const t = s.now_playing, id = t ? t.id : null;
      if (id === this._shown) return;
      this._shown = id;
      document.querySelectorAll('.theme-pauliste .title, .theme-pauliste .artist, .theme-pauliste .who').forEach((el) => {
        el.classList.remove("swap-in");
        void el.offsetWidth; // restart the animation
        el.classList.add("swap-in");
      });
      const seq = ++this._seq, show = (url) => {
        if (seq !== this._seq) return; // a newer track came meanwhile
        this._layer ^= 1;
        document.querySelectorAll(".theme-pauliste .cover, .theme-pauliste .bg, .theme-pauliste .glow").forEach((box) => {
          const [a, b] = box.querySelectorAll("i"), next = this._layer ? b : a, prev = this._layer ? a : b;
          next.style.backgroundImage = url ? cssUrl(url) : "none";
          next.classList.toggle("on", !!url);
          prev.classList.remove("on");
          if (box.classList.contains("cover")) box.classList.toggle("no-image", !url);
        });
      };
      const url = t && t.image;
      if (!url) return show(null);
      const pic = new Image();
      pic.onload = () => show(url);
      pic.onerror = () => show(null);
      pic.src = url;
    },
    onState(s) {
      this._swap(s);
      if (!s.now_playing) { // the engine shows the app name: already in the corner here
        document.querySelectorAll('.theme-pauliste [data-f="title"]').forEach((el) => { el.textContent = tr("Rien ne joue pour l'instant"); });
        document.querySelectorAll('.theme-pauliste [data-f="artist"]').forEach((el) => { el.textContent = tr("Scanne le code pour ajouter le premier titre"); });
      }
      // "ajouté par Yann" from the engine, in sentence case here
      document.querySelectorAll('.theme-pauliste [data-f="by"]').forEach((el) => {
        el.textContent = el.textContent.charAt(0).toUpperCase() + el.textContent.slice(1);
      });
    },
    // Spectrum: many thin bars mirrored around a hairline, with their own ballistics (quick
    // rise, slow fall) and a peak mark that holds, then drops. Neutral, the cover stays the colour.
    bands: 120,
    draw(ctx, w, h, viz, t) {
      ctx.clearRect(0, 0, w, h);
      const n = 120, src = bands(viz.target, n), st = this._spec || (this._spec = { v: new Float32Array(n), pk: new Float32Array(n), hold: new Float32Array(n), t });
      const dt = Math.min(0.1, Math.max(0, (t - st.t) / 1000)); st.t = t;
      const gap = w / n, bw = Math.max(1, gap * 0.46), mid = h / 2, cap = Math.max(1, Math.round(viz.dpr)), half = mid - cap * 3;
      const grad = ctx.createLinearGradient(0, 0, 0, h); // one tone, brighter at the centre line
      grad.addColorStop(0, "rgba(237,237,237,.14)"); grad.addColorStop(0.5, "rgba(237,237,237,.62)"); grad.addColorStop(1, "rgba(237,237,237,.14)");
      ctx.fillStyle = "rgba(237,237,237,.07)";
      ctx.fillRect(0, mid - cap / 2, w, cap);
      for (let i = 0; i < n; i++) {
        // gentle tilt: music has less energy up high, this keeps the right side alive (about 2 dB per octave)
        const tilt = 0.035 * Math.log2(1 + (i / n) * 8);
        const smooth = 0.25 * (src[Math.max(0, i - 1)] + src[Math.min(n - 1, i + 1)]) + 0.5 * src[i];
        // the loudest 75 % of the range fills the height: music rarely goes below, so no grey floor
        const target = viz.playing ? Math.min(1, Math.max(0, (smooth + tilt - 0.22) / 0.75)) : 0;
        const v = st.v[i] += (target - st.v[i]) * (target > st.v[i] ? 1 - Math.exp(-dt * 38) : 1 - Math.exp(-dt * 7));
        if (v >= st.pk[i]) { st.pk[i] = v; st.hold[i] = 0.45; }
        else if ((st.hold[i] -= dt) < 0) st.pk[i] = Math.max(v, st.pk[i] - dt * 0.9);
        const bh = Math.max(cap, Math.pow(v, 1.1) * half), x = i * gap + (gap - bw) / 2;
        ctx.fillStyle = grad;
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(x, mid - bh, bw, bh * 2, Math.min(bw / 2, bh)); else ctx.rect(x, mid - bh, bw, bh * 2);
        ctx.fill();
        if (st.pk[i] > 0.1 && st.pk[i] - v > 0.04) { // peak marks, above and below, once clear of their bar
          const py = Math.pow(st.pk[i], 1.1) * half + cap * 2;
          ctx.fillStyle = `rgba(237,237,237,${(0.35 + 0.5 * st.pk[i]).toFixed(3)})`;
          ctx.fillRect(x, mid - py - cap, bw, cap);
          ctx.fillRect(x, mid + py, bw, cap);
        }
      }
      // the logo's token breathes with the bass (the first tenth of the bands), slowly settling
      let bass = 0;
      for (let i = 0; i < 12; i++) bass += st.v[i] / 12;
      st.pulse = (st.pulse || 0) + (bass - (st.pulse || 0)) * (1 - Math.exp(-dt * (bass > (st.pulse || 0) ? 14 : 3)));
      const logo = this._logo && this._logo.isConnected ? this._logo : (this._logo = document.querySelector(".theme-pauliste .brand .token"));
      if (logo) logo.style.setProperty("--pulse", st.pulse.toFixed(3));
    },
  });
})();
