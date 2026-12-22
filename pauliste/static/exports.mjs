// The list as a message: prefilled mail or the phone's share menu. Nothing is sent by the server.

/** One line per track, the playlist links first. Whole lines are left out past `max` encoded characters. */
export function messageText(heading, tracks, links, max = Infinity) {
  const head = [heading, ""];
  links.forEach((l, i) => head.push(tr("Playlist YouTube{part} : {url}", { part: links.length > 1 ? ` ${i + 1}/${links.length}` : "", url: l.url })));
  if (links.length) head.push("");
  const size = (s) => encodeURIComponent(s).length;
  let text = head.join("\r\n") + "\r\n", used = size(text), n = 0;
  for (const t of tracks) {
    const line = `${n + 1}. ${[t.artist, t.title].filter(Boolean).join(" – ")}\r\n`;
    if (used + size(line) + 60 > max) break; // room for the last line
    text += line;
    used += size(line);
    n++;
  }
  const rest = tracks.length - n;
  return rest ? text + trn(rest, "… et {n} autre", "… et {n} autres") + "\r\n" : text;
}

export function mailto(subject, body) {
  return `mailto:?subject=${encodeURIComponent(subject)}&body=${encodeURIComponent(body)}`;
}
