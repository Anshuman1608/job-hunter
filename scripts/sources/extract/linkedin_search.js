() => {
  // Reads the job cards on a LinkedIn jobs search page, signed in or not. Read-only: it changes nothing.
  const text = (el) => (el ? (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim() : "");
  const first = (root, sels) => {
    for (const s of sels) { const el = root.querySelector(s); if (el && text(el)) return el; }
    return null;
  };
  const cards = new Map();
  const links = Array.from(document.querySelectorAll('a[href*="/jobs/view/"], a[href*="currentJobId="]'));
  for (const a of links) {
    const m = a.href.match(/\/jobs\/view\/(?:[^\/?#]*?-)?(\d{6,})|currentJobId=(\d{6,})/);
    if (!m) continue;
    const id = m[1] || m[2];
    if (cards.has(id)) continue;
    const card = a.closest('li, [data-job-id], [data-occludable-job-id], .job-card-container, .base-card') || a.parentElement;
    if (!card) continue;
    const titleEl = first(card, ['.job-card-list__title--link strong', '.job-card-list__title', '.base-search-card__title',
      'a.job-card-container__link strong', 'a.job-card-container__link', 'h3']) || a;
    let title = text(titleEl) || (a.getAttribute('aria-label') || '').trim();
    title = title.replace(/\s+with verification$/i, '').trim();
    const companyEl = first(card, ['.artdeco-entity-lockup__subtitle', '.job-card-container__primary-description',
      '.job-card-container__company-name', '.base-search-card__subtitle', 'h4']);
    const placeEl = first(card, ['.job-card-container__metadata-wrapper li', '.job-card-container__metadata-item',
      '.artdeco-entity-lockup__caption li', '.artdeco-entity-lockup__caption', '.job-search-card__location']);
    const timeEl = card.querySelector('time');
    const footer = text(card);
    cards.set(id, {
      job_id: id,
      url: 'https://www.linkedin.com/jobs/view/' + id + '/',
      title: title,
      company: text(companyEl),
      location: text(placeEl),
      posted: timeEl ? (timeEl.getAttribute('datetime') || text(timeEl)) : '',
      salary: text(first(card, ['.job-card-container__metadata-item--salary', '.job-search-card__salary-info'])),
      easy_apply: /easy apply/i.test(footer),
      already_applied: /\bapplied\b/i.test(text(first(card, ['.job-card-container__footer-job-state', '.job-card-container__footer-item']))),
      description: ''
    });
  }
  return Array.from(cards.values()).filter((c) => c.title && c.company);
}
