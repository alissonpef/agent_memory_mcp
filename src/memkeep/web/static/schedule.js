(() => {
  const form = document.getElementById('schedule-form');
  const config = JSON.parse(document.getElementById('schedule-data').textContent);
  const project = form.elements.project;
  const agent = form.elements.agent;
  const conversation = form.elements.session_id;
  const model = form.elements.model;
  const effort = form.elements.effort;
  const permission = form.elements.permission;
  const submit = form.querySelector('button[type=submit]');
  const sourceNote = document.getElementById('schedule-source-note');
  const agyNote = document.getElementById('schedule-agy-note');
  const modelNote = document.getElementById('schedule-model-note');
  const permissionNote = document.getElementById('schedule-permission-note');
  let pending;
  let models = [];
  let permissions = [];

  function setOptions(field, choices, selected = '') {
    field.replaceChildren(...choices.map(({value, label, disabled}) => {
      const option = new Option(label, value);
      option.disabled = Boolean(disabled);
      return option;
    }));
    if ([...field.options].some(option => option.value === selected && !option.disabled)) {
      field.value = selected;
    }
  }

  function updateEffort(selected = '') {
    const levels = models.find(entry => entry.value === model.value)?.efforts || [];
    effort.disabled = levels.length === 0;
    setOptions(effort, [
      {value: '', label: 'Padrão do modelo'},
      ...levels.map(value => ({value, label: config.efforts[value]})),
    ], selected);
  }

  function updatePermissionNote() {
    permissionNote.textContent = permissions.find(mode => mode.value === permission.value)
      ?.description || '';
  }

  function updateSubmit() {
    submit.disabled = form.dataset.available !== 'yes' || !conversation.value || model.disabled;
  }

  function fillAgents(selected = '') {
    const counts = config.projects[project.value]?.agents || {};
    const choices = Object.keys(config.agents).filter(value => counts[value] || config.projects[project.value]?.can_create).map(value => ({
      value,
      label: config.available[value]
        ? config.agents[value] + (counts[value] ? ' · ' + counts[value] : '')
        : config.agents[value] + ' · CLI indisponível',
      disabled: !config.available[value],
    }));
    setOptions(agent, [{value: '', label: 'Selecione o agente'}, ...choices], selected);
    agent.disabled = choices.every(choice => choice.disabled);
  }

  async function getJSON(path, signal) {
    const response = await fetch(path, {signal});
    if (!response.ok) throw new Error('Falha na consulta');
    return response.json();
  }

  function conversationLabel(item) {
    const date = new Date(item.started_at);
    const time = Number.isNaN(date.valueOf()) ? '' : date.toLocaleString('pt-BR', {
      dateStyle: 'short', timeStyle: 'short',
    });
    const title = item.title?.replace(/\s+/g, ' ').trim().slice(0, 110);
    const name = title || 'Sem título (' + item.session_id.split(':').at(-1).slice(-8) + ')';
    return [name, item.git_branch, time].filter(Boolean).join(' · ');
  }

  async function loadAgent(draft = {}) {
    pending?.abort();
    const request = new AbortController();
    pending = request;
    models = [];
    permissions = [];
    agyNote.hidden = agent.value !== 'antigravity';
    sourceNote.textContent = '';
    modelNote.textContent = '';
    setOptions(conversation, [{value: '', label: 'Selecione o agente primeiro'}]);
    setOptions(model, [{value: '', label: 'Padrão da conversa'}]);
    setOptions(permission, [{value: 'default', label: 'Configuração do agente'}]);
    conversation.disabled = model.disabled = permission.disabled = true;
    updateEffort();
    updatePermissionNote();
    updateSubmit();
    if (!agent.value) {
      if (project.value && agent.disabled) sourceNote.textContent = 'Nenhuma CLI está disponível para este projeto.';
      return;
    }
    const params = new URLSearchParams({project: project.value, agent: agent.value});
    sourceNote.textContent = 'Carregando conversas…';
    modelNote.textContent = 'Consultando modelos…';
    const [sessionsResult, optionsResult] = await Promise.allSettled([
      getJSON('/schedule/conversations?' + params, request.signal),
      getJSON('/schedule/options/' + encodeURIComponent(agent.value), request.signal),
    ]);
    if (request.signal.aborted) return;

    if (sessionsResult.status === 'fulfilled') {
      const sessions = sessionsResult.value;
      setOptions(conversation, [
        {value: '', label: 'Selecione a conversa'},
        ...(config.projects[project.value]?.can_create ? [{value: '__new__', label: '＋ Nova conversa neste projeto'}] : []),
        ...sessions.map(item => ({value: item.session_id, label: conversationLabel(item)})),
      ], draft.session_id);
      conversation.disabled = !sessions.length && !config.projects[project.value]?.can_create;
      sourceNote.textContent = !sessions.length && !conversation.disabled ? 'Nenhuma conversa anterior. Você pode iniciar uma nova.' : '';
    } else {
      sourceNote.textContent = 'Não foi possível carregar as conversas. Selecione o agente novamente.';
    }

    if (optionsResult.status === 'fulfilled') {
      ({models, permissions} = optionsResult.value);
      setOptions(permission, permissions, draft.permission);
      permission.disabled = false;
      updatePermissionNote();
    }
    setOptions(model, [{value: '', label: 'Padrão da conversa'}, ...models], draft.model);
    model.disabled = false;
    modelNote.textContent = models.length ? '' : 'Catálogo indisponível. Você pode usar o modelo da conversa.';
    updateEffort(draft.effort);
    updateSubmit();
  }

  project.addEventListener('change', () => { fillAgents(); loadAgent(); });
  agent.addEventListener('change', () => loadAgent());
  conversation.addEventListener('change', updateSubmit);
  model.addEventListener('change', () => updateEffort());
  permission.addEventListener('change', updatePermissionNote);
  project.value = config.draft.project || '';
  fillAgents(config.draft.agent);
  loadAgent(config.draft);
})();
