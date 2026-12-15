() => {
  // Reads one open job posting on LinkedIn or Naukri: title, company, place and the full description.
  // Read-only: it changes nothing on the page.
  const text = (el) => (el ? (el.innerText || el.textContent || "").replace(/[ \t]+/g, " ").replace(/\n\s*\n+/g, "\n").trim() : "");
  const first = (sels) => {
    for (const s of sels) { const el = document.querySelector(s); if (el && text(el)) return el; }
    return null;
  };
  const descEl = first(['.jobs-description__content', '#job-details', '.jobs-box__html-content', '.description__text',
    '.show-more-less-html__markup', '[class*="dang-inner-html"]', '[class*="job-desc-container"]',
    'section[class*="job-desc"]', '.job-desc', '.JDC', 'main article', 'main']);
  const buttons = Array.from(document.querySelectorAll('button, a[role="button"], a.apply-button'))
    .map((b) => text(b)).filter((t) => /appl(y|ied)/i.test(t)).slice(0, 5);
  return {
    url: String(document.URL).split('?')[0],
    title: text(first(['.job-details-jobs-unified-top-card__job-title', '.top-card-layout__title', 'h1'])),
    company: text(first(['.job-details-jobs-unified-top-card__company-name', '.topcard__org-name-link',
      '[class*="jd-header-comp-name"] a', '[class*="jd-header-comp-name"]', 'a[href*="/company/"]'])),
    location: text(first(['.job-details-jobs-unified-top-card__primary-description-container',
      '.topcard__flavor--bullet', '[class*="jhc__location"]', '[class*="location"]'])),
    apply_buttons: buttons,
    already_applied: buttons.some((t) => /^applied\b/i.test(t)),
    description: text(descEl).slice(0, 15000)
  };
}
