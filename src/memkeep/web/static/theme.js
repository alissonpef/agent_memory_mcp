(() => {
  let saved;
  try { saved = localStorage.getItem('memkeep-theme'); } catch (_) { /* Storage is optional. */ }
  const dark = saved === 'dark' || (saved !== 'light' && window.matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
})();
