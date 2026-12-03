document.addEventListener("submit", (e) => {
  const msg = e.submitter && e.submitter.dataset.confirm;
  if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
  const b = e.submitter;
  if (b) setTimeout(() => { b.disabled = true; b.textContent = "Working…"; }, 0);
});
window.addEventListener("pageshow", (e) => { if (e.persisted) location.reload(); });
// Dynamic widths are set here because the Content-Security-Policy keeps markup static.
document.querySelectorAll("[data-w]").forEach((el) => (el.style.width = el.dataset.w + "%"));
document.querySelectorAll("[data-score]").forEach((el) => el.style.setProperty("--v", el.dataset.score));
