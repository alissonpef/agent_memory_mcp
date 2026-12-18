(() => {
  const themeToggle = document.querySelector('[data-theme-toggle]');
  if (themeToggle) {
    const updateThemeToggle = () => {
      const dark = document.documentElement.dataset.theme === 'dark';
      themeToggle.setAttribute('aria-pressed', String(dark));
      themeToggle.querySelector('[data-theme-label]').textContent = dark ? 'Tema claro' : 'Tema escuro';
    };
    updateThemeToggle();
    themeToggle.hidden = false;
    themeToggle.addEventListener('click', () => {
      const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = theme;
      try { localStorage.setItem('memkeep-theme', theme); } catch (_) { /* Keep the current selection. */ }
      updateThemeToggle();
    });
  }

  document.querySelectorAll('time[data-local-time]').forEach((item) => {
    const date = new Date(item.dateTime);
    if (!Number.isNaN(date.valueOf())) item.textContent = date.toLocaleString('pt-BR');
  });

  const form = document.querySelector('[data-search-form]');
  const progress = document.getElementById('search-progress');
  if (!form || !progress) return;

  const setLoading = (loading) => {
    progress.hidden = !loading;
    form.setAttribute('aria-busy', String(loading));
    const results = document.getElementById('results');
    if (results) results.classList.toggle('is-searching', loading);
  };

  if (!form.hasAttribute('data-stream-search')) {
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      const params = new URLSearchParams(new FormData(form));
      params.set('start', '1');
      location.assign('/search?' + params.toString());
    });
    return;
  }

  const bar = progress.querySelector('[role=progressbar]');
  const label = progress.querySelector('[data-progress-label]');
  const count = progress.querySelector('[data-progress-count]');
  const button = form.querySelector('button[type=submit]');
  let running = false;
  const showProgress = (completed, message) => {
    bar.setAttribute('aria-valuenow', String(completed));
    bar.querySelector('span').style.width = (completed * 25) + '%';
    label.textContent = message;
    count.textContent = completed + ' de 4 etapas concluídas';
  };
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (running) return;
    running = true;
    button.disabled = true;
    setLoading(true);
    showProgress(0, 'Preparando a busca.');
    const params = new URLSearchParams(new FormData(form));
    const results = document.getElementById('results');
    results.classList.remove('search-error');
    try {
      const response = await fetch('/ui/search-progress?' + params, {headers: {'HX-Request': 'true'}});
      if (!response.ok || !response.body) throw new Error('search failed');
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = '', finished = false;
      while (true) {
        const chunk = await reader.read();
        buffer += decoder.decode(chunk.value || new Uint8Array(), {stream: !chunk.done});
        let boundary;
        while ((boundary = buffer.indexOf('\n\n')) !== -1) {
          const block = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          if (!block.startsWith('data: ')) continue;
          const data = JSON.parse(block.slice(6));
          if (data.error) throw new Error('search failed');
          if (data.html !== undefined) {
            showProgress(4, 'Busca concluída.');
            results.innerHTML = data.html;
            history.pushState(null, '', '/search?' + params);
            finished = true;
          } else showProgress(data.completed, data.label);
        }
        if (chunk.done) break;
      }
      if (!finished) throw new Error('incomplete response');
    } catch (_) {
      results.textContent = 'Não foi possível concluir a busca. Confira a conexão com o serviço e tente novamente.';
      results.classList.add('search-error');
    } finally {
      running = false;
      button.disabled = false;
      setLoading(false);
    }
  });
  if (form.dataset.start === 'true') form.requestSubmit();
})();
