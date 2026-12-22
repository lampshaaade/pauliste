"use strict";
// Minimal: big type, one thin line that breathes with the music.
(() => {
  registerTheme("minimal", {
    queueLength: 3,
    css: `
      body { background: #0d0d0f; color: #f2f2f2; }
      .page { height: 100%; display: flex; flex-direction: column; justify-content: center; padding: 0 8vw 14vh; }
      .cover { width: 16vh; height: 16vh; border-radius: 1vh; background: #1a1a1d url(/static/icon-512.png) center/cover; margin-bottom: 4vh; }
      .kicker { font-size: 1.8vh; letter-spacing: .35em; text-transform: uppercase; color: #77777f; }
      .title { font-size: 10vh; font-weight: 800; letter-spacing: -.03em; line-height: 1; margin-top: 2vh; max-width: 80vw; }
      .artist { font-size: 4vh; color: #a8a8b0; margin-top: 2vh; }
      .by { font-size: 2.2vh; color: #66666e; margin-top: 2vh; }
      .next { position: absolute; left: 8vw; right: 8vw; bottom: 6vh; display: flex; gap: 3vh; align-items: baseline;
        font-size: 2.2vh; color: #77777f; white-space: nowrap; overflow: hidden; }
      .next ol { list-style: none; margin: 0; padding: 0; display: flex; gap: 4vh; overflow: hidden; }
      .next li b { color: #c8c8cf; font-weight: 600; }
      .join { position: absolute; top: 6vh; right: 6vw; display: flex; gap: 2vh; align-items: center; color: #77777f; font-size: 1.9vh; text-align: right; }
      .join img { width: 13vh; height: 13vh; border-radius: .8vh; background: #fff; opacity: .9; }`,
    portrait: `
      .page { height: auto; padding: 6vh 8vw 0; } .cover { width: min(50vw, 24vh); height: min(50vw, 24vh); margin-bottom: 3vh; }
      .kicker { font-size: 3vw; letter-spacing: .25em; }
      .title { font-size: 10vw; line-height: 1.08; margin-top: 1vh; max-width: none; } .artist { font-size: 5vw; margin-top: 1vh; } .by { font-size: 3.8vw; margin-top: .8vh; }
      .next { bottom: 2vh; flex-direction: column; align-items: stretch; gap: 1vh; font-size: 3.9vw; }
      .next ol { flex-direction: column; gap: 1vh; } .next li { overflow: hidden; text-overflow: ellipsis; }`,
    html: `
      <div class="join"><span>Ajoute un titre<br>scanne ici</span><img src="/qr.svg" alt="QR code"></div>
      <div class="page">
        <div class="cover" data-f="cover"></div>
        <div class="kicker">En ce moment</div>
        <div class="title" data-f="title"></div>
        <div class="artist" data-f="artist"></div>
        <div class="by" data-f="by"></div>
      </div>
      <div class="next"><span class="kicker">Ensuite</span><ol data-f="queue"></ol><span data-f="empty">rien pour l'instant</span></div>`,
    item(q) { return `<li><b>${esc(q.title)}</b> · ${esc(q.artist)}${q.auto ? ` · ${esc(q.guest_name)}` : ""}</li>`; },
    draw(ctx, w, h, viz) {
      ctx.clearRect(0, 0, w, h);
      const pts = mirrored(viz.levels), y0 = h * (h > w ? 0.62 : 0.82), amp = h * 0.05, left = w * 0.08, span = w * 0.84;
      const step = span / (pts.length - 1);
      ctx.beginPath();
      ctx.moveTo(left, y0);
      for (let i = 0; i < pts.length - 1; i++) {
        const y = (k) => y0 - pts[k] * amp * (k % 2 ? 1 : -0.6); // alternate up/down: a waveform look
        ctx.quadraticCurveTo(left + i * step, y(i), left + (i + 0.5) * step, (y(i) + y(i + 1)) / 2);
      }
      ctx.lineTo(left + span, y0);
      ctx.strokeStyle = "rgba(255,255,255,.45)";
      ctx.lineWidth = 1.5 * viz.dpr;
      ctx.stroke();
    },
  });
})();
