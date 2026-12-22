"use strict";
// Néon: blurred cover background, mirrored wave with echo and rising particles.
(() => {
  let echo = [];
  let particles = [];
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const hue = (x, t) => 268 + (1 - Math.abs(x - 0.5) * 2) * 62 + Math.sin(t / 4000) * 14;

  function wavePath(ctx, values, w, baseY, height) {
    const pts = mirrored(values), step = w / (pts.length - 1);
    const y = (v) => baseY - Math.max(0.02, v) * height;
    ctx.beginPath();
    ctx.moveTo(0, baseY);
    ctx.lineTo(0, y(pts[0]));
    for (let i = 0; i < pts.length - 1; i++) {
      ctx.quadraticCurveTo(i * step, y(pts[i]), (i + 0.5) * step, (y(pts[i]) + y(pts[i + 1])) / 2);
    }
    ctx.lineTo(w, y(pts[pts.length - 1]));
    ctx.lineTo(w, baseY);
    ctx.closePath();
  }

  function gradient(ctx, w, t, alpha) {
    const g = ctx.createLinearGradient(0, 0, w, 0);
    for (let k = 0; k <= 6; k++) g.addColorStop(k / 6, `hsla(${hue(k / 6, t)}, 95%, 62%, ${alpha})`);
    return g;
  }

  registerTheme("neon", {
    css: `
      body { background: #14101f; }
      #bg { position: fixed; inset: -10%; background: center/cover; transition: background-image 1s;
        filter: blur(60px) brightness(calc(.33 + var(--pulse, 0) * .07)); }
      .wave { position: absolute; inset: 0; } /* above the cover's blur, which would hide it */
      .wrap { position: relative; display: grid; grid-template-columns: 1.2fr 1fr; gap: 4vw; height: 100%; padding: 5vh 5vw 24vh; }
      .now { display: flex; flex-direction: column; justify-content: center; }
      .cover { width: 34vh; height: 34vh; border-radius: 2vh; background: #0a0810 url(/static/icon-512.png) center/cover;
        box-shadow: 0 2vh 6vh rgba(0,0,0,.5); }
      .label { color: #ff4f9a; text-transform: uppercase; letter-spacing: .15em; font-weight: 700; font-size: 2vh; margin: 4vh 0 1vh; }
      .title { font-size: 6vh; font-weight: 800; line-height: 1.1; }
      .artist { font-size: 3.5vh; color: #ddd; margin-top: 1vh; }
      .by { font-size: 2.8vh; color: #a49cc4; margin-top: 2vh; }
      .side { display: flex; flex-direction: column; justify-content: space-between; }
      ol { list-style: none; margin: 0; padding: 0; counter-reset: n; }
      li { counter-increment: n; display: flex; gap: 1.5vh; padding: 1.6vh 0; border-bottom: 1px solid rgba(255,255,255,.1); font-size: 2.6vh; }
      li::before { content: counter(n); color: #7c5cff; font-weight: 800; width: 3vh; }
      li .who { margin-left: auto; color: #a49cc4; white-space: nowrap; }
      .join { display: flex; gap: 2vh; align-items: center; background: rgba(255,255,255,.06); border-radius: 2vh; padding: 2vh; }
      .join img { width: 22vh; height: 22vh; border-radius: 1vh; background: #fff; }
      .join b { font-size: 3vh; } .join p { font-size: 2.2vh; color: #a49cc4; margin: 1vh 0 0; }
      .empty { color: #a49cc4; font-size: 2.4vh; }`,
    portrait: `
      .wrap { display: flex; flex-direction: column; gap: 2.5vh; padding: 4vh 6vw 1vh; }
      .now { flex: none; }
      .cover { width: min(74vw, 34vh); height: min(74vw, 34vh); align-self: center; }
      .label { font-size: 3.2vw; margin: 2.6vh 0 .6vh; }
      .title { font-size: 7vw; line-height: 1.15; } .artist { font-size: 4.8vw; margin-top: .6vh; } .by { font-size: 3.8vw; margin-top: .6vh; }
      .side { justify-content: flex-start; }
      li { font-size: 3.9vw; gap: 2.5vw; padding: 1vh 0; white-space: nowrap; } li::before { width: 4vw; flex: none; }
      li .t { min-width: 0; overflow: hidden; text-overflow: ellipsis; } .empty { font-size: 3.9vw; }`,
    html: `
      <div id="bg" data-f="bg"></div>
      <div class="wave" data-viz></div>
      <div class="wrap">
        <div class="now">
          <div class="cover" data-f="cover"></div>
          <div class="label">En ce moment</div>
          <div class="title" data-f="title"></div>
          <div class="artist" data-f="artist"></div>
          <div class="by" data-f="by"></div>
        </div>
        <div class="side">
          <div>
            <div class="label" style="margin-top:0">À suivre</div>
            <ol data-f="queue"></ol>
            <div class="empty" data-f="empty">La file est vide — ajoute un titre !</div>
          </div>
          <div class="join">
            <img src="/qr.svg" alt="QR code">
            <div><b>Ajoute ta musique 🎶</b>
              <p>Scanne, choisis un pseudo, puis cherche un titre ou partage-le depuis Spotify, Deezer ou YouTube.</p></div>
          </div>
        </div>
      </div>`,
    init() { echo = []; particles = []; },
    draw(ctx, w, h, viz, t) {
      const dpr = viz.dpr, levels = viz.levels;
      if (echo.length !== levels.length) echo = levels.map(() => 0);
      for (let i = 0; i < levels.length; i++) echo[i] += (levels[i] - echo[i]) * 0.1;
      ctx.clearRect(0, 0, w, h);
      const baseY = h, waveH = h * 0.26;

      if (!reduceMotion) {
        const spawn = viz.energy * 3.2;
        for (let k = 0; k < Math.floor(spawn + Math.random()) && particles.length < 160; k++) {
          const x = Math.random();
          particles.push({ x: x * w, y: baseY - waveH * (0.3 + Math.random() * 0.5), vx: (Math.random() - 0.5) * 0.6 * dpr,
            vy: -(0.6 + Math.random() * 1.8 + viz.bass * 3) * dpr, r: (1 + Math.random() * 2.4) * dpr, life: 1, hue: hue(x, t) });
        }
        ctx.globalCompositeOperation = "lighter";
        particles = particles.filter((p) => p.life > 0);
        for (const p of particles) {
          p.x += p.vx; p.y += p.vy * (1 + viz.bass); p.life -= 0.006;
          ctx.fillStyle = `hsla(${p.hue}, 95%, 70%, ${p.life * 0.55})`;
          ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2); ctx.fill();
        }
        ctx.globalCompositeOperation = "source-over";
      }

      wavePath(ctx, echo, w, baseY, waveH * 1.15);
      ctx.fillStyle = gradient(ctx, w, t + 3000, 0.1);
      ctx.fill();

      wavePath(ctx, levels, w, baseY, waveH);
      ctx.save();
      ctx.clip();
      ctx.fillStyle = gradient(ctx, w, t, 0.4);
      ctx.fillRect(0, 0, w, h);
      const fade = ctx.createLinearGradient(0, baseY - waveH, 0, baseY);
      fade.addColorStop(0, "rgba(20,16,31,0)");
      fade.addColorStop(1, "rgba(20,16,31,.9)");
      ctx.fillStyle = fade;
      ctx.fillRect(0, 0, w, h);
      ctx.restore();
    },
  });
})();
