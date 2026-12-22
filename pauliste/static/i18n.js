// Texts of the pages in the instance's language. The server puts PAULISTE_I18N before this (see i18n.py).
(() => {
  const { lang = "fr", locale = "fr-FR", texts = {} } = globalThis.PAULISTE_I18N || {};
  const plural = new Intl.PluralRules(locale);

  /** French text -> interface language; {name} is replaced by values.name. */
  const tr = (fr, values = {}) =>
    (Object.hasOwn(texts, fr) ? texts[fr] : fr).replace(/\{(\w+)\}/g, (m, k) => (k in values ? String(values[k]) : m));

  /** One or several, by the language's own rule (0 is singular in French, plural in English). {n} is the number. */
  const trn = (n, one, many, values = {}) => tr(plural.select(n) === "one" ? one : many, { n, ...values });

  /** Markup written in French: texts between tags and a few attributes. */
  const trHtml = (html) => html
    .replace(/>([^<>]+)</g, (m, s) => { const k = s.trim().replace(/\s+/g, " "); return Object.hasOwn(texts, k) ? m.replace(s.trim(), () => texts[k]) : m; })
    .replace(/\b(alt|title|aria-label|placeholder)="([^"]+)"/g, (_, name, s) => `${name}="${tr(s)}"`);

  Object.assign(globalThis, { tr, trn, trHtml, LOCALE: locale, UI_LANG: lang });
})();
