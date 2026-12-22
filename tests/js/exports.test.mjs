import assert from "node:assert/strict";
import test from "node:test";
import "../../pauliste/static/i18n.js"; // French, as without a server
import { mailto, messageText } from "../../pauliste/static/exports.mjs";

const T = Array.from({ length: 80 }, (_, i) => ({ artist: "Éric & Cie", title: `Été ${i}` }));

test("lists every track after the playlist link", () => {
  const text = messageText("Soirée", T.slice(0, 2), [{ url: "https://y/1" }]);
  assert.equal(text, "Soirée\r\n\r\nPlaylist YouTube : https://y/1\r\n\r\n1. Éric & Cie – Été 0\r\n2. Éric & Cie – Été 1\r\n");
});

test("a long list is cut at a whole line and says how many are left", () => {
  const text = messageText("Soirée", T, [], 1800);
  assert.ok(encodeURIComponent(text).length <= 1800);
  const shown = text.match(/^\d+\. /gm).length;
  assert.match(text, new RegExp(`… et ${80 - shown} autres\\r\\n$`));
});

test("the mail address keeps & and accents inside the body", () => {
  const u = new URL(mailto("Soirée", "A & B\r\nC"));
  assert.equal(u.searchParams.get("body"), "A & B\r\nC");
});
