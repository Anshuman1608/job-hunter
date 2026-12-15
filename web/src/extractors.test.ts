// The read-only scripts Claude runs in the user's browser on LinkedIn and Naukri pages
// (scripts/sources/extract/*.js), checked against small copies of those pages' markup.
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const DIR = resolve(__dirname, "../../scripts/sources/extract");

function load(name: string): () => any { // eslint-disable-line @typescript-eslint/no-explicit-any
  const source = readFileSync(resolve(DIR, name), "utf8");
  return new Function(`return (${source});`)();
}

describe("linkedin_search.js", () => {
  it("reads signed-in search cards", () => {
    document.body.innerHTML = `
      <ul>
        <li data-occludable-job-id="4012345678">
          <div class="job-card-container">
            <a class="job-card-container__link job-card-list__title--link" href="https://www.linkedin.com/jobs/view/4012345678/?refId=abc">
              <strong>Senior Data Engineer</strong>
            </a>
            <div class="artdeco-entity-lockup__subtitle">Acme Analytics</div>
            <div class="artdeco-entity-lockup__caption"><ul><li>Bengaluru, Karnataka, India (Hybrid)</li></ul></div>
            <ul><li class="job-card-container__footer-item">Easy Apply</li></ul>
            <time datetime="2026-12-10">5 days ago</time>
          </div>
        </li>
        <li data-occludable-job-id="4012345679">
          <div class="job-card-container">
            <a class="job-card-list__title--link" href="/jobs/view/4012345679/"><strong>Data Platform Engineer with verification</strong></a>
            <div class="artdeco-entity-lockup__subtitle">Beta Corp</div>
            <div class="artdeco-entity-lockup__caption"><ul><li>Remote</li></ul></div>
            <ul><li class="job-card-container__footer-job-state">Applied</li></ul>
          </div>
        </li>
        <li><a href="/jobs/view/4012345678/">duplicate link to the first card</a></li>
      </ul>`;
    const cards = load("linkedin_search.js")();
    expect(cards).toHaveLength(2);
    expect(cards[0]).toMatchObject({
      job_id: "4012345678",
      url: "https://www.linkedin.com/jobs/view/4012345678/",
      title: "Senior Data Engineer",
      company: "Acme Analytics",
      location: "Bengaluru, Karnataka, India (Hybrid)",
      posted: "2026-12-10",
      easy_apply: true,
      already_applied: false,
    });
    expect(cards[1]).toMatchObject({ title: "Data Platform Engineer", company: "Beta Corp", already_applied: true, easy_apply: false });
  });

  it("reads the public (signed-out) search layout", () => {
    document.body.innerHTML = `
      <ul class="jobs-search__results-list">
        <li>
          <div class="base-card">
            <a class="base-card__full-link" href="https://in.linkedin.com/jobs/view/analytics-engineer-at-gamma-4099999999?trk=public"></a>
            <h3 class="base-search-card__title">Analytics Engineer</h3>
            <h4 class="base-search-card__subtitle">Gamma</h4>
            <span class="job-search-card__location">Pune, Maharashtra, India</span>
            <time datetime="2026-12-12">3 days ago</time>
          </div>
        </li>
      </ul>`;
    const cards = load("linkedin_search.js")();
    expect(cards).toEqual([
      expect.objectContaining({ job_id: "4099999999", title: "Analytics Engineer", company: "Gamma", location: "Pune, Maharashtra, India" }),
    ]);
  });

  it("returns nothing on a page without job cards", () => {
    document.body.innerHTML = `<main><h1>Sign in</h1><a href="/login">Sign in</a></main>`;
    expect(load("linkedin_search.js")()).toEqual([]);
  });
});

describe("naukri_search.js", () => {
  it("reads search result tuples", () => {
    document.body.innerHTML = `
      <div class="srp-jobtuple-wrapper" data-job-id="121224001234">
        <div class="cust-job-tuple">
          <h2><a class="title" title="Senior Data Engineer"
            href="https://www.naukri.com/job-listings-senior-data-engineer-acme-bengaluru-5-to-8-years-121224001234?src=srp">Senior Data Engineer</a></h2>
          <a class="comp-name" href="/acme-jobs">Acme Analytics</a>
          <span class="expwdth">5-8 Yrs</span>
          <span class="sal-wrap"><span>25-35 Lacs PA</span></span>
          <span class="locWdth">Bengaluru, Pune</span>
          <span class="job-desc">Build batch and streaming pipelines.</span>
          <ul class="tags-gt"><li>Spark</li><li>Airflow</li><li>Python</li></ul>
          <span class="job-post-day">3 Days Ago</span>
        </div>
      </div>`;
    const cards = load("naukri_search.js")();
    expect(cards).toHaveLength(1);
    expect(cards[0]).toMatchObject({
      job_id: "121224001234",
      url: "https://www.naukri.com/job-listings-senior-data-engineer-acme-bengaluru-5-to-8-years-121224001234",
      title: "Senior Data Engineer",
      company: "Acme Analytics",
      location: "Bengaluru, Pune",
      experience: "5-8 Yrs",
      salary: "25-35 Lacs PA",
      posted: "3 Days Ago",
      skills: ["Spark", "Airflow", "Python"],
      description: "Build batch and streaming pipelines.",
    });
  });
});

describe("job_page.js", () => {
  it("reads a full posting and its apply buttons", () => {
    document.body.innerHTML = `
      <main>
        <h1 class="job-details-jobs-unified-top-card__job-title">Senior Data Engineer</h1>
        <div class="job-details-jobs-unified-top-card__company-name"><a href="/company/acme/">Acme Analytics</a></div>
        <div class="job-details-jobs-unified-top-card__primary-description-container">Bengaluru · 2 days ago</div>
        <button class="jobs-apply-button">Easy Apply</button>
        <button>Save</button>
        <div id="job-details">About the job
          We need 5+ years with Spark and Airflow.</div>
      </main>`;
    const job = load("job_page.js")();
    expect(job).toMatchObject({ title: "Senior Data Engineer", company: "Acme Analytics", apply_buttons: ["Easy Apply"], already_applied: false });
    expect(job.description).toContain("Spark and Airflow");
  });

  it("notices a job that was already applied to", () => {
    document.body.innerHTML = `<main><h1>Data Engineer</h1><button>Applied</button><section class="job-desc">Text</section></main>`;
    expect(load("job_page.js")().already_applied).toBe(true);
  });
});
