"use strict";
// Rétro 2000: tribute to late-90s desktop MP3 players — bevelled windows, green LCD,
// pixel spectrum with falling caps, scrolling title, green-on-black playlist.
(() => {
  let peaks = [];
  let speed = [];
  const BARS = 19;

  registerTheme("retro", {
    pixel: 3,
    queueLength: 12,
    css: `
      body { background: #0c0f14 repeating-linear-gradient(0deg, rgba(255,255,255,.015) 0 1px, transparent 1px 3px);
        font-family: "Lucida Console", "Courier New", monospace; }
      .desk { height: 100%; display: grid; grid-template-columns: 58vw 34vw; gap: 3vw; padding: 6vh 2.5vw; align-items: start; align-content: center; }
      .col { display: flex; flex-direction: column; gap: 3vh; }
      .win { background: #2b2b3b; border: .45vh solid; border-color: #74748c #0d0d14 #0d0d14 #74748c; box-shadow: 0 2vh 5vh #000; }
      .bar { height: 3.4vh; display: flex; align-items: center; gap: 1.2vh; padding: 0 1vh;
        background: linear-gradient(#34347a, #1b1b4a); color: #e8e8ff; font-size: 1.6vh; font-weight: bold; letter-spacing: .4em; }
      .grip { flex: 1; height: 1.1vh; background: repeating-linear-gradient(#c9a548 0 1px, transparent 1px 3px); opacity: .8; }
      .btns { letter-spacing: .5vh; color: #c9c9e0; }
      .main .body { display: grid; grid-template-columns: 22vw 1fr; gap: 1.6vh; padding: 1.6vh; }
      .lcd { position: relative; background: #000; border: .35vh solid; border-color: #0d0d14 #74748c #74748c #0d0d14;
        height: 19vh; color: #00e000; text-shadow: 0 0 .6vh rgba(0,255,0,.45); }
      .lcd .state { position: absolute; left: 1.4vh; top: 1.4vh; font-size: 2.6vh; }
      .lcd .time { position: absolute; right: 1.6vh; top: .8vh; font-size: 6.5vh; letter-spacing: .3vh; font-weight: bold; }
      .lcd .viz { position: absolute; left: 1.4vh; right: 1.4vh; bottom: 1.2vh; height: 8vh; }
      .info { display: flex; flex-direction: column; gap: 1.3vh; min-width: 0; }
      .marquee { background: #000; border: .35vh solid; border-color: #0d0d14 #74748c #74748c #0d0d14; height: 5vh;
        overflow: hidden; white-space: nowrap; color: #00e000; font-size: 3vh; line-height: 4.4vh; text-shadow: 0 0 .6vh rgba(0,255,0,.45); }
      .marquee span { display: inline-block; padding-left: 100%; animation: scroll 18s linear infinite; }
      @keyframes scroll { to { transform: translateX(-100%); } }
      .meta { display: flex; gap: 1vh; align-items: center; color: #c9c9e0; font-size: 1.8vh; }
      .meta .box { background: #000; color: #00e000; padding: .2vh .8vh; border: .25vh solid; border-color: #0d0d14 #74748c #74748c #0d0d14; }
      .meta .on { color: #00e000; } .meta .off { color: #44445a; }
      .seek { height: 1.8vh; background: #15151f; border: .25vh solid; border-color: #0d0d14 #74748c #74748c #0d0d14; position: relative; }
      .seek .fill { position: absolute; inset: 0 auto 0 0; background: linear-gradient(#d8b860, #8a6b1c); }
      .transport { display: flex; gap: .8vh; }
      .transport span { flex: 1; text-align: center; background: #3e3e52; color: #e8e8ff; font-size: 2.2vh; padding: .7vh 0;
        border: .3vh solid; border-color: #74748c #0d0d14 #0d0d14 #74748c; }
      .by { color: #c9c9e0; font-size: 1.8vh; }
      .list { background: #000; padding: 1vh 0; min-height: 52vh; color: #00e000; font-size: 2.3vh; }
      .list ol { list-style: none; margin: 0; padding: 0; }
      .list li { display: flex; gap: 1vh; padding: .35vh 1.4vh; white-space: nowrap; }
      .list li .t { overflow: hidden; text-overflow: ellipsis; flex: 1; }
      .list li .d { color: #00a000; }
      .list li.cur { background: #0000c8; color: #fff; }
      .list .empty { padding: .35vh 1.4vh; color: #00a000; }
      .list-foot { display: flex; justify-content: space-between; padding: .8vh 1.4vh; color: #c9c9e0; font-size: 1.6vh; }
      .join .body { display: flex; gap: 2vh; padding: 1.6vh; align-items: center; color: #00e000; font-size: 2vh; }
      .join img { width: 17vh; height: 17vh; background: #fff; border: .35vh solid; border-color: #0d0d14 #74748c #74748c #0d0d14; }
      .join p { margin: .8vh 0 0; color: #c9c9e0; font-size: 1.7vh; }`,
    portrait: `
      .desk { grid-template-columns: minmax(0, 1fr); gap: 2vh; padding: 2vh 4vw; }
      .bar { font-size: 3vw; height: 3.6vh; } .main .body { grid-template-columns: minmax(0, 1fr); }
      .lcd { height: 21vh; } .marquee { font-size: 4.6vw; }
      .meta, .by { font-size: 3.4vw; } .transport span { font-size: 4vw; }
      .list { min-height: 0; font-size: 3.6vw; } .list li { padding: .7vh 3vw; gap: 2vw; } .list-foot { font-size: 3.2vw; }`,
    html: `
      <div class="desk">
        <div class="col">
          <div class="win main">
            <div class="bar"><span class="grip"></span><span>PAULISTE</span><span class="grip"></span><span class="btns">_ ▫ ×</span></div>
            <div class="body">
              <div class="lcd">
                <div class="state" id="retro-state">■</div>
                <div class="time" data-f="time">0:00</div>
                <div class="viz" data-viz></div>
              </div>
              <div class="info">
                <div class="marquee"><span id="retro-marquee"></span></div>
                <div class="meta"><span class="box">320</span>kbps <span class="box">44</span>kHz
                  <span class="off">mono</span> <span class="on">stéréo</span></div>
                <div class="seek"><div class="fill" data-f="progress"></div></div>
                <div class="transport"><span>⏮</span><span>▶</span><span>⏸</span><span>⏹</span><span>⏭</span><span>⏏</span></div>
                <div class="by" data-f="by"></div>
              </div>
            </div>
          </div>
          <div class="win join">
            <div class="bar"><span class="grip"></span><span>AJOUTE TA MUSIQUE</span><span class="grip"></span></div>
            <div class="body"><img src="/qr.svg" alt="QR code">
              <div>Scanne le code ↵<p>Choisis un pseudo, puis cherche un titre ou partage-le depuis Spotify, Deezer ou YouTube.</p></div></div>
          </div>
        </div>
        <div class="win">
          <div class="bar"><span class="grip"></span><span>PLAYLIST</span><span class="grip"></span></div>
          <div class="list">
            <ol><li class="cur" id="retro-cur"></li></ol>
            <ol data-f="queue"></ol>
            <div class="empty" data-f="empty">-- file vide : ajoute un titre ! --</div>
          </div>
          <div class="list-foot"><span id="retro-count"></span><span data-f="duration"></span></div>
        </div>
      </div>`,
    item(q, i) {
      const d = q.duration_ms ? mmss(q.duration_ms / 1000) : "";
      return `<li><span>${i + 2}.</span><span class="t">${esc(q.artist)} - ${esc(q.title)}${q.guest_name ? ` [${esc(q.guest_name)}]` : ""}</span><span class="d">${d}</span></li>`;
    },
    onState(s) {
      const t = s.now_playing;
      const text = t ? `${t.artist} - ${t.title} (${mmss((t.duration_ms || 0) / 1000)})` : "PAULISTE - en attente d'un titre";
      const m = $("retro-marquee");
      if (m.dataset.text !== text) { m.dataset.text = text; m.textContent = `${text}  ***  ${text}  ***  `; }
      $("retro-state").textContent = t ? "▶" : "■";
      $("retro-cur").innerHTML = t ? `<span>1.</span><span class="t">${esc(t.artist)} - ${esc(t.title)}</span><span class="d">${mmss((t.duration_ms || 0) / 1000)}</span>` : "";
      $("retro-cur").style.display = t ? "" : "none";
      $("retro-count").textContent = tr("{n} titre(s)", { n: (t ? 1 : 0) + s.queue.length });
    },
    init() { peaks = new Array(BARS).fill(0); speed = new Array(BARS).fill(0); },
    draw(ctx, w, h, viz) {
      ctx.fillStyle = "#000";
      ctx.fillRect(0, 0, w, h);
      const values = bands(viz.levels, BARS);
      const slot = w / BARS, bw = Math.max(1, Math.floor(slot) - 1);
      const g = ctx.createLinearGradient(0, h, 0, 0);
      g.addColorStop(0, "#00b400"); g.addColorStop(0.45, "#00e000"); g.addColorStop(0.7, "#e8e000");
      g.addColorStop(0.88, "#ff8a00"); g.addColorStop(1, "#ff2000");
      for (let i = 0; i < BARS; i++) {
        const v = Math.min(1, values[i] * 1.1);
        const bh = Math.round(v * (h - 2));
        const x = Math.floor(i * slot);
        ctx.fillStyle = g;
        for (let y = h - bh; y < h; y += 2) ctx.fillRect(x, y, bw, 1); // scanline segments
        if (v * (h - 2) >= peaks[i]) { peaks[i] = v * (h - 2); speed[i] = 0; }
        else { speed[i] += 0.04; peaks[i] = Math.max(0, peaks[i] - speed[i]); }
        ctx.fillStyle = "#c8c8d8";
        ctx.fillRect(x, Math.round(h - 2 - peaks[i]), bw, 1);
      }
    },
  });
})();
