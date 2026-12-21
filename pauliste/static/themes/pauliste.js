"use strict";
// Pauliste: the screen in the guest and host pages' look. Quiet graphite, the cover as the one
// rich thing (large, and blurred far behind as the room's light), the jukebox token as the
// only accent, a calm spectrum in thin neutral bars.
(() => {
  registerTheme("pauliste", {
    queueLength: 3,
    css: `
      @font-face { font-family: "Figtree"; src: url(/static/fonts/figtree.woff2) format("woff2"); font-weight: 300 900; font-display: swap; }
      body { background: #141415; color: #ededed; font-family: "Figtree", system-ui, sans-serif; -webkit-font-smoothing: antialiased; }
      .bg { position: absolute; inset: -10vh; background: center / cover no-repeat; filter: blur(12vh) saturate(1.2);
        opacity: .22; transition: opacity 600ms cubic-bezier(.22, 1, .36, 1); }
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
      .cover { width: 58vh; height: 58vh; border-radius: 2vh; background: #232325 center / cover no-repeat;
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
      .viz { position: relative; height: 9vh; margin-top: 3vh; }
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
    html: `
      <div class="bg" data-f="bg"></div><div class="shade"></div>
      <div class="brand"><span class="token"></span>Pauliste</div>
      <div class="join"><div><b>Ajoute un titre</b><span>Scanne avec ton téléphone</span></div><img src="/qr.svg" alt="QR code de la soirée"></div>
      <div class="stage">
        <div class="cover" data-f="cover"></div>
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
    onState(s) {
      if (!s.now_playing) { // the engine shows the app name: already in the corner here
        document.querySelectorAll('.theme-pauliste [data-f="title"]').forEach((el) => { el.textContent = "Rien ne joue pour l'instant"; });
        document.querySelectorAll('.theme-pauliste [data-f="artist"]').forEach((el) => { el.textContent = "Scanne le code pour ajouter le premier titre"; });
      }
      // "ajouté par Yann" from the engine, in sentence case here
      document.querySelectorAll('.theme-pauliste [data-f="by"]').forEach((el) => {
        el.textContent = el.textContent.charAt(0).toUpperCase() + el.textContent.slice(1);
      });
    },
    draw(ctx, w, h, viz) {
      ctx.clearRect(0, 0, w, h);
      const n = 56, levels = bands(viz.levels, n), gap = w / n, bw = Math.max(1, gap * 0.38), mid = h / 2;
      ctx.fillStyle = "rgba(237,237,237,.42)";
      for (let i = 0; i < n; i++) {
        const v = Math.min(1, levels[i] * 1.1), bh = Math.max(bw, v * h * 0.92);
        const x = i * gap + (gap - bw) / 2, y = mid - bh / 2;
        ctx.beginPath();
        if (ctx.roundRect) ctx.roundRect(x, y, bw, bh, bw / 2); else ctx.rect(x, y, bw, bh);
        ctx.fill();
      }
    },
  });
})();
