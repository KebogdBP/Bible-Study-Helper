const RECORDING_TYPES = ['audio/webm;codecs=opus','audio/mp4','audio/ogg;codecs=opus','audio/webm'];
const UPLOAD_TYPES = {
  webm:'audio/webm', mp4:'audio/mp4', m4a:'audio/mp4', ogg:'audio/ogg', oga:'audio/ogg',
  wav:'audio/wav', mp3:'audio/mpeg', flac:'audio/flac',
};
const MAX_BYTES = 20_000_000;
const MIC_WAIT_MS = 15_000;
const MAX_RECORDING_MS = 120_000;

export function connectVoice({record,cancel,file,upload,chat,send,announce,permissions}) {
  const hasRecorder = Boolean(navigator.mediaDevices?.getUserMedia && typeof MediaRecorder !== 'undefined');
  let session;
  let opening = false;
  let openingTimeout;
  let epoch = 0;
  let blocked = false;

  function fallback() {
    upload.hidden = false;
    chat.hidden = false;
  }

  function display() {
    record.textContent = session ? 'Отправить запись' : 'Записать вопрос';
    record.setAttribute('aria-pressed',String(Boolean(session)));
    record.disabled = blocked || opening;
    record.hidden = !hasRecorder;
    cancel.hidden = !session && !opening;
    file.disabled = blocked || Boolean(session) || opening;
  }

  function release(active) {
    clearTimeout(active.timeout);
    for (const track of active.stream.getTracks()) track.stop();
  }

  function stop(discard = true) {
    ++epoch;
    clearTimeout(openingTimeout);
    opening = false;
    const active = session;
    if (active) {
      session = null;
      active.sendEpoch = discard ? null : epoch;
      if (active.recorder.state !== 'inactive') active.recorder.stop();
      release(active);
    }
    display();
  }

  async function start() {
    if (session) {
      if (!session.parts.length && Date.now() - session.started < 450) {
        stop();
        announce('Запись слишком короткая. Нажмите и надиктуйте вопрос.');
      } else {
        stop(false);
      }
      return;
    }
    if (blocked || opening) return;
    const request = ++epoch;
    let stream;
    opening = true;
    display();
    announce('Открываем микрофон. Подтвердите доступ, если появится запрос.');
    openingTimeout = setTimeout(() => {
      stop();
      fallback();
      announce('Микрофон не открылся. Если приложение предлагает перезагрузить панель, повторите запись после перезагрузки. Можно также записать в чате.');
    },MIC_WAIT_MS);
    try {
      if (permissions && !permissions.isMicAppAccessGranted) {
        await permissions.init();
        await permissions.requestAccess(['mic']);
        if (request !== epoch || blocked) return;
      }
      stream = await navigator.mediaDevices.getUserMedia({audio:true});
      if (request !== epoch || blocked) {
        for (const track of stream.getTracks()) track.stop();
        return;
      }
      const mimeType = RECORDING_TYPES.find(type => MediaRecorder.isTypeSupported?.(type));
      const recorder = new MediaRecorder(stream,mimeType ? {mimeType,audioBitsPerSecond:64000} : {});
      const active = {stream,recorder,parts:[],started:Date.now(),sendEpoch:null};
      recorder.addEventListener('dataavailable',event => {
        if (event.data.size) active.parts.push(event.data);
      });
      recorder.addEventListener('stop', () => {
        release(active);
        if (session === active) {
          session = null;
          display();
        }
        if (active.sendEpoch !== epoch) return;
        const type = recorder.mimeType || active.parts[0]?.type || 'audio/webm';
        const audio = new Blob(active.parts,{type});
        if (!audio.size) {
          announce('Запись пуста. Попробуйте ещё раз.');
        } else if (audio.size > MAX_BYTES) {
          announce('Запись превышает 20 МБ. Запишите вопрос короче.');
        } else {
          send(audio);
        }
      },{once:true});
      recorder.addEventListener('error', () => {
        if (session !== active) return;
        stop();
        fallback();
        announce('Не удалось записать вопрос. Можно выбрать аудиофайл или записать в чате.');
      },{once:true});
      recorder.start(250);
      session = active;
      active.timeout = setTimeout(() => {
        if (session !== active) return;
        stop();
        announce('Запись достигла двух минут. Запишите вопрос короче или выберите аудиофайл.');
        fallback();
      },MAX_RECORDING_MS);
      announce('Идёт запись. Нажмите «Отправить запись», когда закончите.');
    } catch {
      for (const track of stream?.getTracks() || []) track.stop();
      if (request !== epoch) return;
      announce('Микрофон недоступен. Можно выбрать аудиофайл или записать в чате.');
      fallback();
    } finally {
      if (request === epoch) {
        clearTimeout(openingTimeout);
        opening = false;
        display();
      }
    }
  }

  record.addEventListener('click',start);
  cancel.addEventListener('click', () => {
    stop();
    announce('Запись отменена.');
  });
  file.addEventListener('change', () => {
    const original = file.files?.[0];
    file.value = '';
    if (!original || blocked || session || opening) return;
    if (!original.size || original.size > MAX_BYTES) {
      announce('Выберите непустой аудиофайл до 20 МБ.');
      return;
    }
    const ext = original.name.split('.').pop().toLowerCase();
    const type = UPLOAD_TYPES[ext] || original.type;
    if (!type || !(type.startsWith('audio/') || /^(video\/(mp4|webm)|application\/ogg)$/.test(type))) {
      announce('Выберите аудиофайл. Подойдут, например, M4A, MP3, OGG или WAV.');
      return;
    }
    send(original.type === type ? original : new Blob([original],{type}));
  });

  display();
  if (!hasRecorder) fallback();
  return {
    busy(value) {
      blocked = value;
      if (blocked && (session || opening)) stop();
      display();
    },
    pause() {
      if (session || opening) {
        stop();
        announce('Запись остановлена. Можно записать вопрос заново.');
      }
    },
    reset() { stop(); },
    recording() { return opening || Boolean(session); },
    fallback,
  };
}
