"use strict";
// Synthwave: striped sunset, spectrum as neon mountains, a grid rolling toward you.
(() => {
  let offset = 0;
  let stars = [];

  function ridge(ctx, values, w, horizon, height, fill, stroke, lw) {
    const pts = mirrored(values), step = w / (pts.length - 1);
    ctx.beginPath();
    ctx.moveTo(0, horizon);
    for (let i = 0; i < pts.length; i++) ctx.lineTo(i * step, horizon - (0.04 + pts[i]) * height);
    ctx.lineTo(w, horizon);
    ctx.closePath();
    ctx.fillStyle = fill;
    ctx.fill();
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lw; ctx.stroke(); }
  }

  registerTheme("synthwave", {
    queueLength: 4,
    css: `
      body { background: linear-gradient(#07011a 0%, #1d0640 35%, #5a0d5e 55%, #ff3d8b 62%, #07011a 62.2%); }
      .hud { position: relative; height: 100%; display: grid; grid-template-columns: 1fr 34vw; padding: 7vh 5vw; gap: 4vw; }
      .now { display: flex; gap: 3vh; align-items: flex-start; }
      .cover { flex: none; width: 22vh; height: 22vh; border-radius: .6vh; background: #1d0640 url(/static/icon-512.png) center/cover;
        box-shadow: 0 0 0 .3vh #ff5fd2, 0 0 4vh rgba(255,95,210,.6); }
      .kicker { font: 700 2vh/1 system-ui, sans-serif; letter-spacing: .5em; color: #7df9ff; text-shadow: 0 0 1vh #29f3ff; }
      .title { margin-top: 1.4vh; font: italic 900 6.6vh/1 system-ui, sans-serif; text-transform: uppercase; letter-spacing: .02em;
        background: linear-gradient(#ffffff 10%, #a8f6ff 45%, #ff5fd2 60%, #ffd36b 90%); -webkit-background-clip: text; background-clip: text;
        color: transparent; filter: drop-shadow(0 0 1.2vh rgba(255,95,210,.55)); }
      .artist { margin-top: 1.4vh; font: italic 600 3.4vh system-ui, sans-serif; color: #ffd0f0; }
      .by { margin-top: 1vh; font-size: 2.2vh; color: #b48ad6; }
      .panel { background: rgba(10, 0, 30, .62); border: .25vh solid #ff5fd2; border-radius: 1vh; padding: 2.2vh;
        box-shadow: 0 0 3vh rgba(255,95,210,.35), inset 0 0 2vh rgba(125,249,255,.08); backdrop-filter: blur(4px); }
      .side { display: flex; flex-direction: column; justify-content: space-between; gap: 3vh; }
      ol { list-style: none; margin: 1.6vh 0 0; padding: 0; }
      li { display: flex; gap: 1.4vh; padding: 1vh 0; font-size: 2.4vh; border-bottom: .15vh solid rgba(125,249,255,.18); }
      li:last-child { border-bottom: 0; }
      li .n { color: #7df9ff; font-weight: 800; } li .t { flex: 1; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
      li .who { color: #ff9ee6; font-size: 2vh; }
      .empty { color: #b48ad6; font-size: 2.2vh; margin-top: 1.6vh; }
      .join { display: flex; gap: 2vh; align-items: center; }
      .join img { width: 17vh; height: 17vh; border-radius: .6vh; background: #fff; }
      .join b { font: italic 800 2.8vh system-ui, sans-serif; color: #fff; text-transform: uppercase; }
      .join p { margin: .8vh 0 0; color: #ffd0f0; font-size: 1.8vh; }`,
    portrait: `
      .hud { display: flex; flex-direction: column; justify-content: space-between; padding: 4vh 6vw 2vh; gap: 2vh; }
      .now { flex-direction: column; gap: 2.4vh; } .now > div:last-child { width: 100%; }
      .cover { width: min(60vw, 28vh); height: min(60vw, 28vh); }
      .kicker { font-size: 3.2vw; letter-spacing: .35em; }
      .title { font-size: 8vw; line-height: 1.08; padding-right: .1em; } .artist { font-size: 4.8vw; margin-top: .8vh; } .by { font-size: 3.8vw; }
      .side { flex: none; } .panel { padding: 1.8vh 4vw; } ol { margin-top: .8vh; }
      li { font-size: 3.8vw; } li .who { font-size: 3.4vw; } .empty { font-size: 3.8vw; }`,
    html: `
      <div class="hud">
        <div class="now">
          <div class="cover" data-f="cover"></div>
          <div>
            <div class="kicker">NOW PLAYING</div>
            <div class="title" data-f="title"></div>
            <div class="artist" data-f="artist"></div>
            <div class="by" data-f="by"></div>
          </div>
        </div>
        <div class="side">
          <div class="panel">
            <div class="kicker">À SUIVRE</div>
            <ol data-f="queue"></ol>
            <div class="empty" data-f="empty">La file est vide — ajoute un titre !</div>
          </div>
          <div class="panel join"><img src="/qr.svg" alt="QR code">
            <div><b>Ajoute ta musique</b><p>Scanne, choisis un pseudo, puis cherche un titre ou partage-le depuis ton appli.</p></div></div>
        </div>
      </div>`,
    item(q, i) {
      return `<li><span class="n">${String(i + 1).padStart(2, "0")}</span><span class="t">${esc(q.title)} — ${esc(q.artist)}</span><span class="who">${esc(q.guest_name || "")}</span></li>`;
    },
    init() {
      stars = Array.from({ length: 120 }, () => ({ x: Math.random(), y: Math.random() * 0.55, r: Math.random() * 1.4 + 0.3, p: Math.random() * 6 }));
    },
    draw(ctx, w, h, viz, t) {
      const dpr = viz.dpr, horizon = h * 0.62;
      ctx.clearRect(0, 0, w, h);
      // stars
      for (const s of stars) {
        ctx.fillStyle = `rgba(255,255,255,${0.25 + 0.35 * Math.sin(t / 900 + s.p) ** 2})`;
        ctx.fillRect(s.x * w, s.y * h, s.r * dpr, s.r * dpr);
      }
      // sun with stripes cut out of its lower half
      const sr = h * 0.19, sx = w / 2, sy = horizon - h * 0.13;
      const g = ctx.createLinearGradient(0, sy - sr, 0, sy + sr);
      g.addColorStop(0, "#ffe36b"); g.addColorStop(0.55, "#ff6fa0"); g.addColorStop(1, "#c21d8f");
      ctx.fillStyle = g;
      ctx.beginPath(); ctx.arc(sx, sy, sr, 0, Math.PI * 2); ctx.fill();
      ctx.globalCompositeOperation = "destination-out";
      for (let k = 0; k < 7; k++) {
        const y = sy - sr * 0.1 + k * sr * 0.16 + ((t / 120) % (sr * 0.16));
        ctx.fillRect(sx - sr, y, sr * 2, (0.6 + k * 0.45) * dpr * 2);
      }
      ctx.globalCompositeOperation = "source-over";
      // mountains: a far ridge (slow) and the spectrum ridge
      ridge(ctx, viz.levels.map((v) => v * 0.6), w, horizon, h * 0.12, "rgba(60, 10, 90, .9)");
      ridge(ctx, viz.levels, w, horizon, h * 0.15, "rgba(14, 0, 34, .95)", "rgba(125, 249, 255, .9)", 2 * dpr);
      // ground + grid
      const ground = ctx.createLinearGradient(0, horizon, 0, h);
      ground.addColorStop(0, "#14002c"); ground.addColorStop(1, "#05000f");
      ctx.fillStyle = ground;
      ctx.fillRect(0, horizon, w, h - horizon);
      offset = (offset + 0.006 + viz.energy * 0.035) % 1;
      ctx.strokeStyle = "rgba(255, 43, 214, .75)";
      ctx.lineWidth = 1.4 * dpr;
      ctx.beginPath();
      for (let k = 0; k < 14; k++) {
        const z = (k + 1 - offset) / 14;                 // 0 (near) .. 1 (far)
        const y = horizon + (h - horizon) * Math.pow(1 - z, 2.6);
        ctx.moveTo(0, y); ctx.lineTo(w, y);
      }
      for (let i = -14; i <= 14; i++) {
        ctx.moveTo(w / 2 + i * w * 0.012, horizon);
        ctx.lineTo(w / 2 + i * w * 0.11, h);
      }
      ctx.stroke();
      const haze = ctx.createLinearGradient(0, horizon - h * 0.03, 0, horizon + h * 0.08);
      haze.addColorStop(0, "rgba(255, 61, 139, 0)"); haze.addColorStop(0.4, "rgba(255, 61, 139, .35)"); haze.addColorStop(1, "rgba(255, 61, 139, 0)");
      ctx.fillStyle = haze;
      ctx.fillRect(0, horizon - h * 0.03, w, h * 0.11);
    },
  });
})();
