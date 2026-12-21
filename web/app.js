import {connectVoice} from './voice.js?v=4';

const isMax = document.documentElement.dataset.platform === 'max';
const platformName = isMax ? 'MAX' : 'Telegram';
const bridge = isMax ? window.WebApp : window.Telegram?.WebApp;
const apiRoot = new URL('../', import.meta.url);
const ui = Object.fromEntries([...document.querySelectorAll("[id]")].map(node => [node.id, node]));
const tabs = [...document.querySelectorAll('.tab')];
const stages = [...document.querySelectorAll('[data-stage]')];
const query = new URLSearchParams(location.search);
if (isMax) {
  const hint = bridge?.initDataUnsafe?.start_param || '';
  const [first, tab, kind] = hint.split('__');
  if (/^[a-f0-9]{12}$/.test(first)) {
    query.set('passage', first);
    if (tab) query.set('tab', tab);
    if (kind) query.set('kind', kind);
  } else if (first === 'dialog') {
    query.set('tab', first);
  }
}
let study = null;
let answers = {};
let questionBatches = {};
let questionStage = stages.find(tab => tab.dataset.stage === query.get('kind'))?.dataset.stage;
let questionLoading = false;
let dialogTurns = [];
let dialogPending = null;
let dialogRequest = null;
let dialogFailed = null;
let retryAudio = null;
let readingDialog = false;
let dialogVersion = 0;
let dialogRevision = null;
let dialogController = new AbortController();
let active = tabs.find(tab => tab.dataset.mode === query.get('tab'))?.dataset.mode || 'context';
let controller;
let loadingStudy = false;
let exportRequest = null;
let refreshStudy = false;

function appearance() {
  const dark = !isMax && bridge?.initData
    ? bridge.colorScheme === 'dark'
    : matchMedia('(prefers-color-scheme: dark)').matches;
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const color = dark ? '#14221c' : '#f5f2e9';
  document.querySelector('meta[name="theme-color"]').content = color;
  if (bridge?.isVersionAtLeast?.('6.9')) bridge.setHeaderColor(color);
  if (bridge?.isVersionAtLeast?.('6.1')) bridge.setBackgroundColor(color);
}

bridge?.ready?.();
bridge?.expand?.();
bridge?.onEvent?.('themeChanged', appearance);
appearance();

function closeApp(event) {
  voiceRecorder.pause();
  if (!bridge?.initData || !bridge.close) return;
  event.preventDefault();
  bridge.close();
}
ui.close.addEventListener('click', closeApp);
ui['return-chat'].addEventListener('click', closeApp);
ui['open-export-chat'].addEventListener('click', closeApp);

function api(path, options = {}) {
  return fetch(new URL(path.replace(/^\//, ''), apiRoot), {
    ...options,
    headers: {[isMax ? 'X-MAX-Init-Data' : 'X-Telegram-Init-Data']: bridge?.initData || '',...options.headers},
    cache: 'no-store',
  });
}

function setup(title, message, action = 'chat') {
  voiceRecorder.pause();
  controller?.abort();
  showExport(null);
  ui.workspace.hidden = true;
  ui.notes.hidden = true;
  ui.setup.hidden = false;
  ui['setup-title'].textContent = title;
  ui['setup-text'].textContent = message;
  ui.current.hidden = action !== 'current';
  ui['return-chat'].hidden = action !== 'chat';
  if (!study) {
    ui['passage-title'].textContent = 'Подготовка к встрече';
    ui.edition.hidden = true;
    ui.scripture.hidden = true;
  }
}

function showStudy(data) {
  controller?.abort();
  showExport(data.passage);
  study = data.passage;
  if (dialogRevision !== data.dialog_revision) resetDialog(data.dialog_revision);
  answers = data.materials || {};
  questionBatches = data.question_batches || {};
  for (const tab of tabs) tab.disabled = !study && tab.dataset.mode !== 'dialog';
  ui['passage-title'].textContent = study?.title || 'Подготовка к встрече';
  ui.edition.textContent = study?.edition || '';
  ui.edition.hidden = !study;
  ui.preview.replaceChildren();
  const verses = study?.preview || [];
  const spansChapters = new Set(verses.map(verse => verse.chapter)).size > 1;
  for (const verse of verses) {
    const row = document.createElement('p');
    const number = document.createElement('sup');
    number.className = 'verse';
    number.textContent = spansChapters ? `${verse.chapter}:${verse.verse}` : verse.verse;
    row.append(number, document.createTextNode(verse.text));
    ui.preview.append(row);
  }
  ui.scripture.hidden = !verses.length;
  const partial = study?.verse_count > verses.length;
  ui['preview-note'].hidden = !partial;
  ui['preview-note'].textContent = partial
    ? `Первые ${verses.length} из ${study.verse_count} стихов. В анализ входит весь отрывок.` : '';
  ui.notes.hidden = !study?.notes;
  ui['note-text'].textContent = study?.notes || '';
  ui.setup.hidden = true;
  ui.workspace.hidden = false;
  openTab(study ? active : 'dialog');
}

async function loadStudy(useLatest = false, quiet = false) {
  if (loadingStudy) {
    if (useLatest) refreshStudy = true;
    return;
  }
  loadingStudy = true;
  if (!bridge?.initData) {
    setup(`Откройте панель в ${platformName}`, 'Перейдите в чат с ботом и выберите «Панель изучения».');
    loadingStudy = false;
    return;
  }
  const id = useLatest || quiet ? null : (study?.id || query.get('passage'));
  try {
    let response = await api('/api/study' + (id ? '?' + new URLSearchParams({passage: id}) : ''));
    if (response.status === 409 && id) {
      query.delete('passage');
      response = await api('/api/study');
    }
    if (response.status === 401) {
      setup('Откройте панель заново', 'Вернитесь в чат и снова откройте «Панель изучения».');
      return;
    }
    if (!response.ok) throw new Error('study');
    const data = await response.json();
    if (refreshStudy) return;
    if (useLatest) query.delete('passage');
    if (quiet && ui.workspace.hidden === false && study?.id === data.passage?.id
        && study?.revision === data.passage?.revision && dialogRevision === data.dialog_revision) {
      for (const [mode,text] of Object.entries(data.materials || {})) {
        const batch = data.question_batches?.[mode];
        if (batch && batch <= (questionBatches[mode] || 0)) continue;
        if (batch) questionBatches[mode] = batch;
        answers[mode] = text;
        if (active === 'questions' && mode === questionStage && !questionLoading) renderAnswer(text);
      }
      if (active === 'dialog') loadDialog();
      return;
    }
    showStudy(data);
  } catch {
    if (!quiet) setup('Не удалось открыть панель', 'Проверьте соединение и попробуйте ещё раз.', 'current');
  } finally {
    loadingStudy = false;
    if (refreshStudy) {
      refreshStudy = false;
      loadStudy(true);
    }
  }
}

function renderAnswer(text) {
  ui.content.replaceChildren();
  if (active === 'weekly-practice') renderWeeklyPractices(text);
  else renderText(text);
  ui['material-status'].textContent = '';
  ui['material-status'].dataset.busy = 'false';
  ui['material-panel'].setAttribute('aria-busy','false');
  ui.copy.hidden = false;
  ui['question-actions'].hidden = active !== 'questions';
  const batch = questionBatches[questionStage];
  ui['batch-label'].textContent = batch > 1 ? 'Подборка ' + batch : '';
}

function renderWeeklyPractices(text) {
  const [instruction,...options] = text.split('\n\n');
  const intro = document.createElement('p');
  intro.textContent = instruction;
  const list = document.createElement('ol');
  list.className = 'weekly-practices';
  for (const option of options) {
    const [heading,...steps] = option.split('\n');
    const item = document.createElement('li');
    const title = document.createElement('h3');
    title.textContent = heading.replace(/^\d+\.\s+/, '');
    item.append(title);
    for (const step of steps) {
      const line = document.createElement('p');
      const colon = step.indexOf(':');
      const label = document.createElement('strong');
      label.textContent = step.slice(0,colon + 1);
      line.append(label,document.createTextNode(step.slice(colon + 1)));
      item.append(line);
    }
    list.append(item);
  }
  ui.content.append(intro,list);
}

function renderText(text) {
  let block = [];
  function flush() {
    if (!block.length) return;
    const element = document.createElement('p');
    element.textContent = block.join('\n');
    ui.content.append(element);
    block = [];
  }
  for (const raw of text.split('\n')) {
    const line = raw.trim().replace(/^#{1,4}\s+/, '').replace(/\*\*/g, '');
    const leader = /^Ответ для руководителя:\s*/i.exec(line);
    if (!line) {
      flush();
    } else if (active === 'questions' && leader) {
      flush();
      const p = document.createElement('p');
      p.className = 'leader';
      const title = document.createElement('strong');
      title.textContent = leader[0];
      p.append(title,document.createTextNode(line.slice(leader[0].length)));
      ui.content.append(p);
    } else if (active === 'questions' && /^\d+[.)]\s/.test(line)) {
      flush();
      const p = document.createElement('p');
      p.className = 'question';
      p.textContent = line;
      ui.content.append(p);
    } else if (active === 'direction' && /^(?:\d+[.)]\s*)?(Наблюдение|Толкование|Применение)(?:\s*[:—(—-].*|\s*)$/i.test(line) && line.length < 85) {
      flush();
      const heading = document.createElement('h3');
      heading.textContent = line;
      ui.content.append(heading);
    } else {
      block.push(line);
    }
  }
  flush();
}

function status(message, busy = false) {
  ui['material-status'].textContent = message;
  ui['material-status'].dataset.busy = String(busy);
  ui['material-panel'].setAttribute('aria-busy',String(busy));
}

function wait(ms, signal) {
  return new Promise((resolve,reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted','AbortError'));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort',abort);
      resolve();
    },ms);
    signal.addEventListener('abort',abort,{once:true});
    if (signal.aborted) abort();
  });
}

function showExport(nextStudy) {
  if (!nextStudy || study?.id !== nextStudy.id || study?.revision !== nextStudy.revision) {
    exportRequest?.controller?.abort();
    exportRequest = null;
    ui['send-export'].disabled = false;
    ui['open-export-chat'].hidden = true;
    exportStatus('');
  }
  ui['export-bar'].hidden = !nextStudy;
}

function exportStatus(text, busy = false) {
  ui['export-status'].textContent = text;
  ui['export-status'].dataset.busy = String(busy);
}

async function sendExport() {
  if (!study || ui['send-export'].disabled) return;
  const pending = exportRequest ??= {id:crypto.randomUUID()};
  pending.controller = new AbortController();
  const {signal} = pending.controller;
  const params = new URLSearchParams({passage:study.id,revision:study.revision,id:pending.id});
  ui['send-export'].disabled = true;
  ui['open-export-chat'].hidden = true;
  exportStatus('Собираем материалы встречи и готовим два файла.',true);
  let method = 'POST';
  try {
    for (let attempt = 0; attempt < 110; attempt++) {
      const response = await api('/api/export?' + params,{method,signal});
      if (signal.aborted) return;
      if (response.status === 202) {
        method = 'GET';
        await wait(attempt < 16 ? 1700 : 3200,signal);
        continue;
      }
      if (response.status === 401) {
        setup('Откройте панель заново','Вернитесь в чат и снова откройте «Панель изучения».');
        return;
      }
      if (response.status === 409) {
        await loadStudy(true);
        if (!ui['export-bar'].hidden) exportStatus('Материалы изменились. Отправьте файлы ещё раз.');
        return;
      }
      if (!response.ok) {
        if (response.status === 503) exportRequest = null;
        throw new Error('export');
      }
      exportRequest = null;
      exportStatus('Markdown и PDF отправлены в чат с ботом.');
      ui['open-export-chat'].hidden = false;
      return;
    }
    exportStatus('Файлы ещё готовятся. Можно снова проверить отправку.');
  } catch {
    if (!signal.aborted) exportStatus('Проверьте чат. Если файлов нет, попробуйте ещё раз.');
  } finally {
    if (!signal.aborted) ui['send-export'].disabled = false;
  }
}

async function openTab(mode, fresh = false, stage = questionStage) {
  if (!study && mode !== 'dialog') return;
  const questions = mode === 'questions';
  const wasActive = active === mode && (!questions || stage === questionStage);
  if (questions && wasActive && questionLoading && !controller?.signal.aborted) return;
  if (active !== mode && ui.reading.getBoundingClientRect().top < 0) {
    const nav = tabs[0].parentElement;
    const inset = matchMedia('(max-width: 720px)').matches ? nav.offsetHeight + 12 : 12;
    window.scrollBy(0,ui.reading.getBoundingClientRect().top - inset);
  }
  if (mode !== 'dialog') voiceRecorder.pause();
  active = mode;
  for (const tab of tabs) {
    const selected = tab.dataset.mode === mode;
    tab.setAttribute('aria-selected',String(selected));
    tab.tabIndex = selected ? 0 : -1;
    if (selected) {
      ui['mode-title'].textContent = tab.lastElementChild.textContent;
      ui.reading.setAttribute('aria-labelledby',tab.id);
    }
  }
  controller?.abort();
  controller = new AbortController();
  const {signal} = controller;
  const targetMode = questions ? stage : mode;
  const previous = answers[targetMode];
  ui.content.replaceChildren();
  ui.copy.hidden = true;
  ui.retry.hidden = true;
  ui['question-actions'].hidden = true;
  ui['question-tabs'].hidden = !questions;
  if (questions) questionStage = stage;
  const selectedStage = questions && stages.find(tab => tab.dataset.stage === stage);
  for (const tab of stages) {
    tab.setAttribute('aria-selected',String(tab === selectedStage));
    tab.tabIndex = tab === (selectedStage || stages[0]) ? 0 : -1;
  }
  const panel = ui['material-panel'];
  panel.hidden = mode === 'dialog';
  panel.removeAttribute('role');
  panel.removeAttribute('aria-labelledby');
  panel.removeAttribute('tabindex');
  if (selectedStage) {
    panel.setAttribute('role','tabpanel');
    panel.setAttribute('aria-labelledby',selectedStage.id);
    panel.tabIndex = 0;
  }
  ui.dialog.hidden = mode !== 'dialog';
  if (mode === 'dialog') {
    status('');
    await loadDialog();
    return;
  }
  if (questions && !stage) {
    status('Выберите этап, чтобы получить пять вопросов.');
    return;
  }
  if (previous && (!fresh || wasActive)) {
    renderAnswer(previous);
    if (!fresh) return;
  }
  status(questions ? (fresh ? 'Готовим пять новых вопросов.' : 'Готовим пять вопросов по отрывку.') :
    mode === 'weekly-practice' ? 'Готовим пять вариантов практики на семь дней.' :
      'Готовим материал по этому отрывку. Можно открыть соседнюю вкладку.',true);
  const params = new URLSearchParams({passage: study.id, revision: study.revision});
  if (fresh && questions) params.set('after',String(questionBatches[stage] || 0));
  const target = '/api/material/' + targetMode + '?' + params;
  let method = 'POST';
  if (questions) {
    questionLoading = true;
    ui['more-questions'].disabled = true;
    signal.addEventListener('abort', () => {
      questionLoading = false;
      ui['more-questions'].disabled = false;
    },{once:true});
  }
  try {
    for (let attempt = 0; attempt < 110; attempt++) {
      const response = await api(target,{method,signal});
      if (signal.aborted) return;
      if (response.status === 409) {
        const {changed} = await response.json();
        if (changed === 'passage') {
          await loadStudy(true);
        } else {
          signal.throwIfAborted();
          questionLoading = false;
          await loadStudy();
        }
        return;
      }
      if (response.status === 401) {
        setup('Откройте панель заново','Вернитесь в чат и снова откройте «Панель изучения».');
        return;
      }
      if (response.status === 202) {
        method = 'GET';
        await wait(attempt < 16 ? 1700 : 3200,signal);
        continue;
      }
      if (!response.ok) throw new Error('material');
      const data = await response.json();
      if (signal.aborted) return;
      answers[targetMode] = data.text;
      if (questions && data.question_batch) questionBatches[stage] = data.question_batch;
      renderAnswer(data.text);
      if (fresh) {
        const nav = tabs[0].parentElement;
        const inset = matchMedia('(max-width: 720px)').matches ? nav.offsetHeight + 12 : 12;
        if (ui.reading.getBoundingClientRect().top < inset) {
          window.scrollBy(0,ui.reading.getBoundingClientRect().top - inset);
        }
      }
      return;
    }
    throw new Error('timeout');
  } catch {
    if (!signal.aborted) {
      if (fresh && previous && !wasActive) renderAnswer(previous);
      status(fresh ? 'Новую подборку пока не удалось подготовить.' : 'Материал пока недоступен. Попробуйте ещё раз.');
      ui.retry.hidden = false;
      ui.retry.dataset.fresh = String(fresh);
    }
  } finally {
    if (questions && !signal.aborted) {
      questionLoading = false;
      ui['more-questions'].disabled = false;
    }
  }
}

function addDialogMessage(message, own, voice = false) {
  const article = document.createElement('article');
  article.className = 'dialog-message' + (own ? ' mine' : '');
  const author = document.createElement('strong');
  author.textContent = own ? (voice ? '🎙️ Вы' : 'Вы') : 'Ответ ИИ';
  const text = document.createElement('p');
  text.textContent = message;
  article.append(author,text);
  ui['dialog-turns'].append(article);
}

function displayDialog(announcement) {
  ui['dialog-turns'].replaceChildren();
  for (const turn of dialogTurns) {
    addDialogMessage(turn.question,true,turn.voice);
    addDialogMessage(turn.answer,false);
  }
  const outstanding = dialogPending || dialogFailed;
  if (outstanding && !dialogTurns.some(turn => turn.id === outstanding.id)) {
    addDialogMessage(outstanding.question || 'Голосовой вопрос',true,outstanding.voice);
  }
  ui['dialog-help'].hidden = Boolean(dialogTurns.length || outstanding);
  const blocked = !dialogRevision || Boolean(dialogPending);
  ui['send-dialog'].disabled = blocked;
  voiceRecorder.busy(blocked);
  ui['retry-dialog'].hidden = !dialogFailed || (dialogFailed.voice && !retryAudio);
  ui['dialog-status'].dataset.busy = String(Boolean(dialogPending));
  ui['dialog-status'].textContent = announcement ?? (
    dialogPending ? (dialogPending.voice && !dialogPending.question ? 'Распознаём голосовой вопрос…' : 'Готовим ответ…')
      : dialogFailed?.voice && !retryAudio ? 'Запишите вопрос ещё раз.'
      : dialogFailed ? 'Ответ пока недоступен. Можно повторить запрос.' : '');
}

function resetDialog(revision) {
  dialogController.abort();
  dialogController = new AbortController();
  dialogRevision = revision;
  dialogVersion = 0;
  dialogTurns = [];
  dialogPending = null;
  dialogRequest = null;
  dialogFailed = null;
  retryAudio = null;
  readingDialog = false;
  voiceRecorder.reset();
  ui['dialog-input'].value = '';
  displayDialog();
}

async function syncDialogRevision() {
  resetDialog(null);
  await loadStudy(true);
}

async function loadDialog() {
  if (!dialogRevision || readingDialog) return;
  readingDialog = true;
  const signal = dialogController.signal;
  const version = dialogVersion;
  try {
    const params = new URLSearchParams({revision:dialogRevision});
    const response = await api('/api/dialog?' + params,{signal});
    if (signal.aborted) return;
    if (response.status === 409) {
      await syncDialogRevision();
      return;
    }
    if (response.status === 401) {
      setup('Откройте панель заново','Вернитесь в чат и снова откройте «Панель изучения».');
      return;
    }
    if (!response.ok) throw new Error('dialog');
    const data = await response.json();
    if (signal.aborted || version !== dialogVersion) return;
    dialogTurns = data.turns;
    if (dialogFailed && dialogTurns.some(turn => turn.id === dialogFailed.id)) dialogFailed = null;
    if (data.pending && !dialogRequest && !dialogTurns.some(turn => turn.id === data.pending.id)) {
      followDialog(data.pending,false);
    } else {
      displayDialog();
    }
  } catch {
    if (!signal.aborted) displayDialog('Не удалось загрузить диалог. Попробуйте открыть вкладку ещё раз.');
  } finally {
    if (!signal.aborted) readingDialog = false;
  }
}

async function followDialog(turn, submit, audio = null) {
  if (!dialogRevision || dialogRequest) return;
  dialogRequest = turn.id;
  dialogPending = turn;
  dialogFailed = null;
  retryAudio = null;
  displayDialog();
  const signal = dialogController.signal;
  const id = new URLSearchParams({id:turn.id,revision:dialogRevision});
  let method = submit ? 'POST' : 'GET';
  let sync = false;
  try {
    for (let attempt = 0; attempt < 120; attempt++) {
      const response = method === 'GET'
        ? await api('/api/dialog?' + id,{signal})
        : audio
          ? await api('/api/dialog/voice?' + id,{method,signal,headers:{'Content-Type':audio.type},body:audio})
          : await api('/api/dialog?' + id,{method,signal,headers:{'Content-Type':'application/json'},body:JSON.stringify(turn)});
      if (signal.aborted) return;
      if (response.status === 202) {
        const {pending} = await response.json();
        if (signal.aborted) return;
        if (pending?.question && pending.question !== dialogPending.question) {
          dialogPending = pending;
          displayDialog();
        }
        method = 'GET';
        await wait(attempt < 20 ? 1500 : 3000,signal);
        continue;
      }
      if (response.status === 409) {
        const data = await response.json();
        if (signal.aborted) return;
        if (data.changed === 'dialog') {
          await syncDialogRevision();
          return;
        }
        if (data.pending) {
          if (turn.question) ui['dialog-input'].value = turn.question;
          sync = true;
          return;
        }
      }
      if (response.status === 401) {
        setup('Откройте панель заново','Вернитесь в чат и снова откройте «Панель изучения».');
        return;
      }
      if (audio && response.status === 415) {
        voiceRecorder.fallback();
        throw new Error('audio format');
      }
      if (!response.ok) throw new Error('dialog response');
      const data = await response.json();
      if (signal.aborted) return;
      if (!dialogTurns.some(item => item.id === turn.id)) dialogTurns.push(data.turn);
      dialogVersion++;
      return;
    }
    throw new Error('timeout');
  } catch {
    if (!signal.aborted) {
      dialogFailed = turn;
      retryAudio = audio;
    }
  } finally {
    if (!signal.aborted) {
      dialogRequest = null;
      dialogPending = null;
      displayDialog();
      if (sync) await loadDialog();
    }
  }
}

for (const tab of tabs) {
  tab.addEventListener('click', () => {
    if (active === tab.dataset.mode && active === 'dialog') loadDialog();
    if (active !== tab.dataset.mode) openTab(tab.dataset.mode);
  });
  tab.addEventListener('keydown', event => {
    const enabled = tabs.filter(item => !item.disabled);
    const index = enabled.indexOf(tab);
    const targets = {ArrowRight: index + 1, ArrowDown: index + 1, ArrowLeft: index - 1, ArrowUp: index - 1, Home: 0, End: enabled.length - 1};
    if (!(event.key in targets)) return;
    event.preventDefault();
    const next = enabled[(targets[event.key] + enabled.length) % enabled.length];
    next.focus();
    openTab(next.dataset.mode);
  });
}
for (const tab of stages) {
  tab.addEventListener('click', () => {
    const stage = tab.dataset.stage;
    openTab('questions',stage === questionStage && Boolean(answers[stage]),stage);
  });
  tab.addEventListener('keydown', event => {
    const index = stages.indexOf(tab);
    const targets = {ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: stages.length - 1};
    if (!(event.key in targets)) return;
    event.preventDefault();
    const next = stages[(targets[event.key] + stages.length) % stages.length];
    tab.tabIndex = -1;
    next.tabIndex = 0;
    next.focus();
  });
}
ui.copy.addEventListener('click', async () => {
  try {
    await navigator.clipboard.writeText(answers[active === 'questions' ? questionStage : active]);
    status('Скопировано');
  } catch {
    status('Выделите текст, чтобы скопировать его.');
  }
});
ui['send-export'].addEventListener('click',sendExport);
ui.retry.addEventListener('click', () => openTab(active,ui.retry.dataset.fresh === 'true'));
ui['more-questions'].addEventListener('click', () => openTab('questions',true));
const voiceRecorder = connectVoice({
  record: ui['record-dialog'],
  cancel: ui['cancel-recording'],
  file: ui['dialog-audio-file'],
  upload: ui['upload-dialog'],
  chat: ui['chat-recording'],
  announce: message => { ui['dialog-status'].textContent = message; },
  permissions: isMax ? bridge?.PermissionsManager : undefined,
  send: audio => followDialog({id:crypto.randomUUID(),question:'',voice:true},true,audio),
});
ui['chat-recording'].addEventListener('click', event => {
  const open = isMax ? bridge?.openMaxLink : bridge?.openTelegramLink;
  if (!open) return;
  event.preventDefault();
  voiceRecorder.pause();
  open.call(bridge, ui['chat-recording'].href);
});
ui['dialog-form'].addEventListener('submit', event => {
  event.preventDefault();
  const question = ui['dialog-input'].value.trim();
  if (!question || !dialogRevision || dialogRequest || voiceRecorder.recording()) return;
  ui['dialog-input'].value = '';
  followDialog({id:crypto.randomUUID(),question},true);
});
ui['retry-dialog'].addEventListener('click', () => {
  if (dialogFailed) followDialog(dialogFailed,true,retryAudio);
});
ui.current.addEventListener('click', () => loadStudy(true));
const resume = () => {
  if (!document.hidden && bridge?.initData) loadStudy(false,true);
};
bridge?.onEvent?.('activated',resume);
bridge?.onEvent?.('deactivated',() => voiceRecorder.pause());
window.addEventListener('pagehide',() => voiceRecorder.pause());
document.addEventListener('visibilitychange',() => {
  if (document.hidden) voiceRecorder.pause();
  else resume();
});
loadStudy();
