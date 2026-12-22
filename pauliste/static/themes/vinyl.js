"use strict";
// Vinyle: a turntable at 33 rpm, the cover as the record label, a tonearm that moves
// across the record with the track, and a ring of spectrum around it.
(() => {
  let record = null;
  let rect = null;
  const measure = () => { rect = record ? record.getBoundingClientRect() : null; };

  registerTheme("vinyl", {
    queueLength: 6,
    overlay: true, // the ring is drawn over the turntable
    css: `
      body { background: radial-gradient(ellipse at 30% 50%, #3a2616 0%, #1c120b 55%, #0b0705 100%); color: #f3e6cf; }
      .room { height: 100%; display: grid; grid-template-columns: 52vw minmax(0, 1fr); align-items: center; padding: 0 5vw 0 4vw; gap: 4vw; }
      .deck { position: relative; width: 74vh; height: 74vh; justify-self: center; border-radius: 3vh;
        background: linear-gradient(145deg, #2b2b2b, #151515); box-shadow: 0 3vh 8vh rgba(0,0,0,.7), inset 0 0 0 .3vh #3a3a3a; }
      .platter { position: absolute; left: 6vh; top: 6vh; width: 62vh; height: 62vh; border-radius: 50%;
        background: #0e0e0e; box-shadow: 0 0 0 .8vh #2a2a2a, 0 1vh 3vh rgba(0,0,0,.6); }
      .record { position: absolute; inset: 1.5vh; border-radius: 50%;
        background: repeating-radial-gradient(circle, #111 0 .25vh, #1b1b1b .25vh .5vh),
                    conic-gradient(from 30deg, rgba(255,255,255,.08), transparent 15%, rgba(255,255,255,.06) 50%, transparent 65%);
        background-blend-mode: screen; animation: spin 1.8s linear infinite; animation-play-state: paused; }
      body.playing .record { animation-play-state: running; }
      @keyframes spin { to { transform: rotate(360deg); } }
      .label { position: absolute; inset: 35%; border-radius: 50%; background: #c2492e url(/static/icon-512.png) center/cover;
        box-shadow: 0 0 0 .4vh rgba(0,0,0,.5); }
      .label::after { content: ""; position: absolute; left: 50%; top: 50%; width: 1.4vh; height: 1.4vh; margin: -.7vh;
        border-radius: 50%; background: #d8d8d8; box-shadow: inset 0 0 .3vh #000; }
      .arm { position: absolute; right: 4vh; top: 4vh; width: 6vh; height: 6vh; border-radius: 50%;
        background: radial-gradient(#9a9a9a, #4a4a4a); box-shadow: 0 .5vh 1.5vh rgba(0,0,0,.6); transform-origin: 50% 50%; }
      .arm .rod { position: absolute; left: 2.6vh; top: 3vh; width: .8vh; height: 40vh; border-radius: .4vh;
        background: linear-gradient(90deg, #8d8d8d, #e0e0e0, #8d8d8d); transform-origin: 50% 0; }
      .arm .head { position: absolute; left: -1vh; bottom: -3vh; width: 2.8vh; height: 4.2vh; border-radius: .5vh; background: #262626; }
      .sleeve { display: flex; flex-direction: column; gap: 3.5vh; min-width: 0; }
      .kicker { font: 600 1.9vh/1 Georgia, serif; letter-spacing: .4em; text-transform: uppercase; color: #d9a861; }
      .title { font: italic 700 6.4vh/1.05 Georgia, "Times New Roman", serif; margin-top: 1.2vh; }
      .artist { font: 400 3.4vh Georgia, serif; color: #e9d6b4; margin-top: 1vh; }
      .by { font-size: 2.2vh; color: #b49a78; margin-top: 1.4vh; }
      .face { border-top: .2vh solid rgba(217,168,97,.4); padding-top: 2vh; }
      .face ol { list-style: none; margin: 1.4vh 0 0; padding: 0; }
      .face li { display: flex; gap: 1.6vh; font: 2.5vh Georgia, serif; padding: .6vh 0; }
      .face li .n { color: #d9a861; width: 4vh; }
      .face li .t { flex: 1; overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
      .face li .who { color: #b49a78; font-size: 2vh; }
      .empty { color: #b49a78; font: italic 2.4vh Georgia, serif; margin-top: 1.4vh; }
      .card { display: flex; gap: 2vh; align-items: center; background: #efe4cc; color: #2a1d12; border-radius: .6vh;
        padding: 1.8vh; box-shadow: 0 1.5vh 4vh rgba(0,0,0,.5); width: fit-content; }
      .card img { width: 16vh; height: 16vh; }
      .card b { font: italic 700 2.8vh Georgia, serif; } .card p { margin: .8vh 0 0; font-size: 1.8vh; max-width: 30vh; }`,
    portrait: `
      .room { grid-template-columns: minmax(0, 1fr); align-content: start; padding: 3vh 6vw 0; gap: 3vh; }
      .deck { zoom: .53; }
      .sleeve { gap: 2vh; min-width: 0; } .kicker { font-size: 3vw; letter-spacing: .25em; }
      .title { font-size: 7.4vw; line-height: 1.12; } .artist { font-size: 4.8vw; margin-top: .6vh; } .by { font-size: 3.8vw; margin-top: .6vh; }
      .face { padding-top: 1.6vh; } .face ol { margin-top: .8vh; } .face li { font-size: 4.2vw; gap: 2vw; }
      .face li .n { width: 7vw; } .face li .who { font-size: 3.5vw; } .empty { font-size: 4.2vw; }`,
    html: `
      <div class="room">
        <div class="deck">
          <div class="platter"><div class="record" id="vinyl-record"><div class="label" data-f="cover"></div></div></div>
          <div class="arm" id="vinyl-arm"><div class="rod"><div class="head"></div></div></div>
        </div>
        <div class="sleeve">
          <div>
            <div class="kicker">Sur la platine</div>
            <div class="title" data-f="title"></div>
            <div class="artist" data-f="artist"></div>
            <div class="by" data-f="by"></div>
          </div>
          <div class="face">
            <div class="kicker">Face A — à suivre</div>
            <ol data-f="queue"></ol>
            <div class="empty" data-f="empty">Le bac est vide… ajoute un disque !</div>
          </div>
          <div class="card"><img src="/qr.svg" alt="QR code">
            <div><b>Ajoute ton disque</b><p>Scanne, choisis un pseudo, puis cherche un titre ou partage-le depuis ton appli.</p></div></div>
        </div>
      </div>`,
    item(q, i) {
      return `<li><span class="n">A${i + 1}</span><span class="t">${esc(q.title)} — ${esc(q.artist)}</span><span class="who">${esc(q.guest_name || "")}</span></li>`;
    },
    init() {
      record = $("vinyl-record");
      setTimeout(measure, 50);
      window.addEventListener("resize", measure);
    },
    draw(ctx, w, h, viz, t) {
      ctx.clearRect(0, 0, w, h);
      // tonearm: rests outside when idle, moves from the edge toward the label over the track
      const p = viz.playing && viz.duration ? Math.min(1, viz.elapsed / viz.duration) : 0;
      const angle = viz.playing ? 20 + p * 16 : 2;
      const arm = $("vinyl-arm");
      if (arm) arm.style.transform = `rotate(${angle.toFixed(2)}deg)`;
      if (!rect || !rect.width) { measure(); return; }
      const dpr = viz.dpr;
      const cx = (rect.left + rect.width / 2) * dpr, cy = (rect.top + rect.height / 2) * dpr;
      const r0 = rect.width / 2 * dpr * 1.06, len = rect.width / 2 * dpr * 0.13;
      const pts = mirrored(viz.levels), n = pts.length * 2;
      ctx.lineCap = "round";
      ctx.lineWidth = 2.2 * dpr;
      for (let i = 0; i < n; i++) {
        const v = pts[i % pts.length];
        const a = (i / n) * Math.PI * 2 - Math.PI / 2 + t / 20000;
        const l = 0.04 * len + v * len;
        ctx.strokeStyle = `rgba(226, 178, 104, ${0.25 + v * 0.45})`;
        ctx.beginPath();
        ctx.moveTo(cx + Math.cos(a) * r0, cy + Math.sin(a) * r0);
        ctx.lineTo(cx + Math.cos(a) * (r0 + l), cy + Math.sin(a) * (r0 + l));
        ctx.stroke();
      }
    },
  });
})();
