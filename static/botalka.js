const drop = document.querySelector('#drop');
const picker = document.querySelector('#print-file');
const paper = drop.querySelector('.paper');
const fileStatus = document.querySelector('#file-status');
const emptyFileStatus = fileStatus.textContent;
let dragDepth = 0;

function showSelection(animate = false) {
  const file = picker.files[0];
  drop.toggleAttribute('data-selected', Boolean(file));
  fileStatus.textContent = file ? file.name : emptyFileStatus;
  if (animate && file) {
    paper.classList.remove('settle');
    requestAnimationFrame(() => requestAnimationFrame(() => paper.classList.add('settle')));
  }
}

picker.addEventListener('change', () => showSelection(true));
drop.addEventListener('dragenter', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  dragDepth += 1;
  drop.classList.add('is-dragging');
});
drop.addEventListener('dragover', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = 'copy';
});
drop.addEventListener('dragleave', () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) drop.classList.remove('is-dragging');
});
drop.addEventListener('drop', event => {
  event.preventDefault();
  dragDepth = 0;
  drop.classList.remove('is-dragging');
  const files = event.dataTransfer.files;
  if (files.length === 0) return;
  if (files.length !== 1) {
    picker.value = '';
    drop.removeAttribute('data-selected');
    fileStatus.textContent = 'Выберите один файл.';
    return;
  }
  picker.files = files;
  picker.dispatchEvent(new Event('change', { bubbles: true }));
});

const printForm = picker.form;
const printButton = printForm.querySelector('button[type="submit"]');
const maxImageBytes = 15 * 1024 * 1024;
const maxInputPixels = 36_000_000;
const maxOutputDimension = 4096;
let convertingPng = false;

async function convertPng(file) {
  if (file.size > maxImageBytes) {
    throw new Error('PNG больше 15 МиБ. Уменьшите файл и выберите его снова.');
  }
  const header = new DataView(await file.slice(0, 24).arrayBuffer());
  if (header.byteLength !== 24 || header.getUint32(0) !== 0x89504e47 ||
      header.getUint32(4) !== 0x0d0a1a0a || header.getUint32(12) !== 0x49484452) {
    throw new Error('Не удалось прочитать PNG. Проверьте файл или сохраните его как PDF.');
  }
  const width = header.getUint32(16);
  const height = header.getUint32(20);
  if (!width || !height || width * height > maxInputPixels) {
    throw new Error('Слишком большое разрешение PNG. Уменьшите изображение или сохраните его как PDF.');
  }

  const bitmap = await createImageBitmap(file);
  const canvas = document.createElement('canvas');
  try {
    const scale = Math.min(1, maxOutputDimension / Math.max(bitmap.width, bitmap.height));
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext('2d', { alpha: false });
    context.fillStyle = '#fff';
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const jpeg = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.96));
    if (!jpeg || jpeg.type !== 'image/jpeg' || jpeg.size > maxImageBytes) {
      throw new Error('Не удалось подготовить JPEG до 15 МиБ. Сохраните изображение как PDF.');
    }
    return new File([jpeg], file.name.replace(/\.png$/i, '') + '.jpg', { type: 'image/jpeg' });
  } finally {
    bitmap.close();
    canvas.width = 0;
    canvas.height = 0;
  }
}

printForm.addEventListener('submit', async event => {
  if (event.defaultPrevented) return;
  const file = picker.files[0];
  if (convertingPng) {
    event.preventDefault();
    return;
  }
  if (!file || (file.type !== 'image/png' && !/\.png$/i.test(file.name))) return;
  event.preventDefault();
  convertingPng = true;
  printButton.disabled = true;
  const label = printButton.textContent;
  printButton.textContent = 'Подготовка PNG…';
  fileStatus.textContent = 'Подготовка изображения в браузере…';

  let converted;
  try {
    converted = await convertPng(file);
  } catch (error) {
    if (picker.files[0] === file) {
      fileStatus.textContent = error instanceof Error && !(error instanceof DOMException)
        ? error.message
        : 'Не удалось подготовить PNG. Попробуйте сохранить его как PDF.';
    }
  } finally {
    convertingPng = false;
    printButton.disabled = false;
    printButton.textContent = label;
  }

  if (!converted || picker.files[0] !== file) return;
  const selection = new DataTransfer();
  selection.items.add(converted);
  picker.files = selection.files;
  fileStatus.textContent = file.name + ' · Подготовлено как JPEG';
  printForm.requestSubmit(printButton);
});

document.querySelectorAll('form.protected').forEach(form => {
  const button = form.querySelector('button[type="submit"]');
  const label = button.textContent;
  form.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    if (form.classList.contains('is-busy')) {
      event.preventDefault();
      return;
    }
    form.classList.add('is-busy');
    button.textContent = form.dataset.busyText;
    button.disabled = true;
  });
  window.addEventListener('pageshow', () => {
    form.classList.remove('is-busy');
    button.textContent = label;
    button.disabled = false;
  });
});
window.addEventListener('pageshow', () => showSelection());

const scannerStatus = document.querySelector('#scanner-status');
const printerStatus = document.querySelector('#printer-status');
const printQueue = document.querySelector('#print-queue');

async function refreshStatus() {
  try {
    const response = await fetch('/api/status', { cache: 'no-store', signal: AbortSignal.timeout(4500) });
    if (!response.ok || response.redirected) return;
    const status = await response.json();
    scannerStatus.textContent = status.scanner.status;
    scannerStatus.className = status.scanner.css;
    printerStatus.replaceChildren(...status.printer.map(printer => {
      const row = document.createElement('li');
      const name = document.createElement('strong');
      const state = document.createElement('span');
      name.textContent = printer.name;
      state.textContent = printer.status;
      state.className = printer.css;
      row.append(name, state);
      return row;
    }));
    printQueue.replaceChildren(...(status.queue.length ? status.queue : ['Очередь пуста.']).map(job => {
      const row = document.createElement('li');
      row.textContent = job;
      if (!status.queue.length) row.className = 'muted';
      return row;
    }));
  } catch {
    // Keep the last reading if the server is temporarily unreachable.
  }
}

setInterval(() => {
  if (!document.hidden) refreshStatus();
}, 5000);
