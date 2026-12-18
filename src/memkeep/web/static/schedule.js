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
      {value: '', label: 'Model default'},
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
        : config.agents[value] + ' · CLI unavailable',
      disabled: !config.available[value],
    }));
    setOptions(agent, [{value: '', label: 'Select agent'}, ...choices], selected);
    agent.disabled = choices.every(choice => choice.disabled);
  }

  async function getJSON(path, signal) {
    const response = await fetch(path, {signal});
    if (!response.ok) throw new Error('Request failed');
    return response.json();
  }

  function conversationLabel(item) {
    const date = new Date(item.started_at);
    const time = Number.isNaN(date.valueOf()) ? '' : date.toLocaleString('en-US', {
      dateStyle: 'short', timeStyle: 'short',
    });
    const title = item.title?.replace(/\s+/g, ' ').trim().slice(0, 110);
    const name = title || 'Untitled (' + item.session_id.split(':').at(-1).slice(-8) + ')';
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
    setOptions(conversation, [{value: '', label: 'Select agent first'}]);
    setOptions(model, [{value: '', label: 'Conversation default'}]);
    setOptions(permission, [{value: 'default', label: 'Agent default'}]);
    conversation.disabled = model.disabled = permission.disabled = true;
    updateEffort();
    updatePermissionNote();
    updateSubmit();
    if (!agent.value) {
      if (project.value && agent.disabled) sourceNote.textContent = 'No CLI is available for this project.';
      return;
    }
    const params = new URLSearchParams({project: project.value, agent: agent.value});
    sourceNote.textContent = 'Loading conversations…';
    modelNote.textContent = 'Querying models…';
    const [sessionsResult, optionsResult] = await Promise.allSettled([
      getJSON('/schedule/conversations?' + params, request.signal),
      getJSON('/schedule/options/' + encodeURIComponent(agent.value), request.signal),
    ]);
    if (request.signal.aborted) return;

    if (sessionsResult.status === 'fulfilled') {
      const sessions = sessionsResult.value;
      setOptions(conversation, [
        {value: '', label: 'Select conversation'},
        ...(config.projects[project.value]?.can_create ? [{value: '__new__', label: '+ New conversation in this project'}] : []),
        ...sessions.map(item => ({value: item.session_id, label: conversationLabel(item)})),
      ], draft.session_id);
      conversation.disabled = !sessions.length && !config.projects[project.value]?.can_create;
      sourceNote.textContent = !sessions.length && !conversation.disabled ? 'No previous conversations. You can start a new one.' : '';
    } else {
      sourceNote.textContent = 'Could not load conversations. Select the agent again.';
    }

    if (optionsResult.status === 'fulfilled') {
      ({models, permissions} = optionsResult.value);
      setOptions(permission, permissions, draft.permission);
      permission.disabled = false;
      updatePermissionNote();
    }
    setOptions(model, [{value: '', label: 'Conversation default'}, ...models], draft.model);
    model.disabled = false;
    modelNote.textContent = models.length ? '' : 'Catalog unavailable. You can use the conversation default model.';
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
