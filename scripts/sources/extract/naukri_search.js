() => {
  // Reads the job cards on a Naukri search results page. Read-only: it changes nothing.
  const text = (el) => (el ? (el.innerText || el.textContent || "").replace(/\s+/g, " ").trim() : "");
  const first = (root, sels) => {
    for (const s of sels) { const el = root.querySelector(s); if (el && text(el)) return el; }
    return null;
  };
  const cards = new Map();
  const links = Array.from(document.querySelectorAll('a[href*="job-listings-"]'));
  for (const a of links) {
    const href = a.href.split('?')[0].split('#')[0];
    if (cards.has(href)) continue;
    const card = a.closest('.srp-jobtuple-wrapper, .cust-job-tuple, article.jobTuple, article, [data-job-id], li') || a.parentElement;
    if (!card) continue;
    const titleEl = first(card, ['a.title', '.title', 'h2', 'h3']) || a;
    const skills = Array.from(card.querySelectorAll('ul.tags-gt li, ul.tags li, .tags-gt li')).map(text).filter(Boolean);
    cards.set(href, {
      job_id: (a.closest('[data-job-id]') || card).getAttribute('data-job-id') || (href.match(/-(\d{9,})$/) || [])[1] || '',
      url: href,
      title: text(titleEl) || (a.getAttribute('title') || '').trim(),
      company: text(first(card, ['a.comp-name', '.comp-name', 'a.subTitle', '.subTitle', '.companyInfo a'])),
      location: text(first(card, ['.locWdth', '.loc-wrap', '.loc span', 'li.location span', '.location'])),
      experience: text(first(card, ['.expwdth', '.exp-wrap', '.exp span', 'li.experience span', '.experience'])),
      salary: text(first(card, ['.sal-wrap', '.sal span', 'li.salary span', '.salary'])),
      posted: text(first(card, ['.job-post-day', '.type br + span', '.jobTupleFooter .type span', '.freshness'])),
      skills: skills,
      description: text(first(card, ['.job-desc', '.job-description', '.ellipsis.job-desc'])),
      easy_apply: false
    });
  }
  return Array.from(cards.values()).filter((c) => c.title && c.company);
}
